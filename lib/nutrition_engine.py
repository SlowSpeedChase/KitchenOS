"""Deterministic, gram-based recipe nutrition engine.

Replaces the old "search an API and trust whatever number comes back" cascade.
Every macro is computed as ``per_100g * grams / 100``:

    for each ingredient:
        food   = resolve to a USDA/OFF record (cache → search → LLM pick → OFF)
        grams  = units.to_grams(...)            (density / piece weight / portion / LLM)
        line   = food.per_100g * grams / 100    (kept as floats)
    total      = sum(lines)                      (no per-ingredient rounding)
    per_serving= round(total / servings)          (rounded once, at the end)

The LLM is confined to two narrow, validated jobs (food pick + portion grams) via
``lib/food_resolver``. Results are cached in ``inventory_db`` so an ingredient is
resolved once across all recipes. Every line carries an audit trail (grams,
source, per-100g, contribution) so any stored macro can be re-derived.

The public :func:`calculate_recipe_nutrition` returns a
:class:`RecipeNutritionResult` whose ``.nutrition`` / ``.source`` properties keep
the previous call sites (``extract_recipe``, ``backfill_nutrition``) working.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

from lib import (fdc_local, food_db, food_resolver, gram_equivalent,
                 ingredient_match, inventory_db, resolution_guard, units)
from lib.ingredient_text import (apply_aliases, clean_for_matching,
                                 recover_range_remnant)
from lib.nutrition import NutritionData

# Below this line confidence, a recipe is flagged needs_review.
REVIEW_CONFIDENCE = 0.5

# Below this resolved-fraction, a recipe is flagged needs_review. Must match
# lib.serving_ledger.COVERAGE_REVIEW_THRESHOLD.
COVERAGE_REVIEW_THRESHOLD = 0.8
# Per-serving calorie range outside of which a recipe is almost certainly a
# parse/resolution error (e.g. a single-ingredient recipe resolving to an
# implausible energy density).
KCAL_SANITY_RANGE = (50, 2500)          # per serving
# One ingredient line contributing more than this fraction of total recipe
# grams is flagged for review (only when there is more than one resolved line).
CONFIDENCE_LEDGER = 0.6                 # portion-ledger grams estimate confidence
CONFIDENCE_STATED = 0.98                # the recipe stated the weight outright
CONFIDENCE_CAN_SIZE = 0.9               # net weight printed on the stated can
CONFIDENCE_DRAINED = 0.6                # ...minus an assumed drained-liquid share
# Drained solids as a share of a can's net weight. A 15 oz (425 g) can of beans
# or chickpeas drains to ~240-260 g (USDA/FDA drained-weight figures; roughly
# 1.5 cups). The FDC record for "canned, drained" is per 100 g of solids, so
# charging the full 425 g overcounts the line by ~65%.
DRAINED_FRACTION = 0.6
_CONTAINER_UNITS = {"can", "tin", "jar"}
_CAN_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*-?\s*(?:ounce|oz)\b", re.I)
_DRAINED = re.compile(r"\b(drained|rinsed)\b", re.I)
DOMINANT_LINE_FRACTION = 0.5            # one line > 50% of recipe grams
CONFIDENCE_SAVED_HUMAN = 1.0            # a person settled this line
CONFIDENCE_SAVED_MODEL = 0.9            # the matcher did, and it passed validation

CONFIDENCE_SIZED_UNIT = 0.95            # the unit itself states a weight
CONFIDENCE_CAN_DEFAULT = 0.5            # an assumed retail can size
_CAN_UNITS = {"can", "tin"}             # a jar has no standard size
_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

# A unit that *is* a weight: "6 oz fillet", "8-ounce", "200 g pack". The
# extractor writes the whole phrase into the unit column, and units.to_grams
# reads it as an unknown unit — which zeroed the salmon in a salmon dinner.
_SIZED_UNIT = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*-?\s*"
    r"(oz|ounces?|g|grams?|kg|lbs?|pounds?)\b(?!\s*\d)", re.I)
_SIZED_UNIT_KEY = {"ounce": "oz", "ounces": "oz", "gram": "g", "grams": "g",
                   "lbs": "lb", "pound": "lb", "pounds": "lb"}

# Below this protein density a food is not a cut of meat, so a bone-in rule
# has nothing to remove ("bone-in wing sauce").
_MEAT_PROTEIN_100G = 10.0
_BONELESS = re.compile(r"\bboneless\b", re.I)


@lru_cache(maxsize=None)
def _config(name: str) -> dict:
    try:
        return json.loads((_CONFIG_DIR / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _sized_unit_grams(amount, unit) -> Optional[units.GramResult]:
    """Weight from a unit that states one: ``2 x "6 oz fillet"`` is 12 oz.

    Declines on a bare mass unit ("oz" — units.to_grams already handles it) and
    on anything that is not a leading number followed by a mass unit.
    """
    m = _SIZED_UNIT.match(unit or "")
    if not m:
        return None
    key = m.group(2).lower()
    key = _SIZED_UNIT_KEY.get(key, key)
    per_unit = float(m.group(1)) * units.MASS_G[key]
    qty = units.parse_amount_to_float(amount) or 1.0
    return units.GramResult(qty * per_unit, "stated_weight", CONFIDENCE_SIZED_UNIT,
                            False, note="weight stated in the unit")


def _default_can_oz(item: str) -> float:
    """Usual retail net ounces for a can of ``item`` (config/can_sizes.json)."""
    table = _config("can_sizes.json")
    text = (item or "").lower()
    hits = [k for k in table if not k.startswith("_") and k != "default" and k in text]
    if hits:
        return float(table[max(hits, key=len)])
    return float(table.get("default", 15))


def edible_fraction(item: str, record: dict) -> Optional[tuple[float, str]]:
    """Share of a bone-in cut that is eaten, or None when no rule applies.

    A recipe weighs meat as bought; the FDC record is per 100 g of meat. Counting
    3 lb of beef shank as 3 lb of beef put 77 g of protein in a serving of
    birria. The table is an approximation (config/yield_factors.json), so the
    caller marks the line for review rather than presenting it as measured.
    """
    if _BONELESS.search(item or ""):
        return None
    protein = float(((record or {}).get("per_100g") or {}).get("protein") or 0)
    if protein < _MEAT_PROTEIN_100G:
        return None
    for rule in _config("yield_factors.json").get("rules", []):
        if re.search(rule["pattern"], item or "", re.I):
            return float(rule["edible"]), str(rule.get("why", "bone in"))
    return None

# A single ingredient line over this many grams (~24 lb) is almost certainly a
# parse error (e.g. a stray oven temperature parsed as an ingredient). Treat it
# as unresolved rather than letting an absurd weight pollute the recipe.
MAX_INGREDIENT_GRAMS = 11000.0

# A line that resolved to a food at or above this energy density but got no
# gram weight is a *blocking* gap: the recipe's total is missing real calories,
# and no line-count coverage figure can say how many. Salmon With Baby Broccoli
# And Rice scored 0.88 coverage with its salmon at 0 g. 40 kcal/100 g admits
# every meat, grain, dairy, oil and legume while letting water, broth, vinegar,
# leafy herbs and most raw vegetables stay a mere coverage ding.
BLOCKING_KCAL_100G = 40.0

# Frying medium: oil a recipe fries in is mostly left in the pan, not eaten.
# Counting all of it made Chick-Fil-A-style nuggets 4,556 kcal a serving (8 cups
# of peanut oil, 16,128 kcal) and Tofu 65 7,017 kcal of deep-frying oil. A line
# is a frying medium when it says so, or when it is a vat no recipe eats (2 cups
# of oil is ~435 g). What fried food keeps is an estimate — USDA retention work
# puts it at roughly a tenth of the oil for battered/breaded foods — so the line
# is marked for review rather than presented as measured.
FRYING_ABSORBED_FRACTION = 0.10
FRYING_VAT_GRAMS = 400.0
_FRYING_TEXT = re.compile(r"\b(deep[- ]?fr\w*|frying|for fry\w*|shallow[- ]?fry\w*)\b", re.I)
_FAT_WORDS = re.compile(r"\b(oil|shortening|lard|tallow|ghee)\b", re.I)


def _is_frying_medium(item: str, record: dict, grams: float) -> bool:
    desc = str((record or {}).get("description", ""))
    if not (_FAT_WORDS.search(item or "") or _FAT_WORDS.search(desc)):
        return False
    return bool(_FRYING_TEXT.search(item or "")) or grams >= FRYING_VAT_GRAMS


@dataclass
class IngredientNutrition:
    """Per-ingredient audit line."""
    item: str
    amount: object
    unit: str
    grams: float
    grams_method: str
    food_source: str          # usda | off | "" (unresolved)
    food_id: str
    per_100g: dict
    contribution: dict        # {calories, protein, carbs, fat} as floats
    confidence: float
    needs_review: bool
    note: str = ""


@dataclass
class RecipeNutritionResult:
    """Recipe-level result with a backward-compatible adapter."""
    per_serving: NutritionData
    total: NutritionData
    source: str
    servings_used: int
    servings_inferred: bool
    needs_review: bool
    confidence: float
    line_items: list = field(default_factory=list)
    coverage: float = 1.0
    unmatched: list = field(default_factory=list)
    sanity_flags: list = field(default_factory=list)
    # Items of caloric lines that contributed nothing (see BLOCKING_KCAL_100G).
    blocking: list = field(default_factory=list)
    # Eaten grams of every resolved line, per serving.
    serving_grams: float = 0.0

    # --- backward-compat: old call sites use .nutrition and .source ---
    @property
    def nutrition(self) -> NutritionData:
        return self.per_serving


_EMPTY_CONTRIB = {"calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0}


def _words(text: str) -> set:
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def _prefer_caloric_match(item_norm: str, chosen_idx: int, candidates: list) -> int:
    """Rescue a 0-kcal pick by switching to a caloric candidate that still matches.

    Some USDA Foundation records carry no summary energy (oils, butter, some
    produce), so the best *name* match can resolve to 0 kcal -- a silent calorie
    leak. When that happens, prefer a candidate with calories > 0, ranked by
    Jaccard word similarity to the item. Jaccard (intersection / union), not raw
    overlap, penalizes candidates padded with unrelated words -- so "olive oil"
    prefers "Oil, olive, salad or cooking" over "Anchovies, canned in olive oil".
    Only switches on a reasonably specific match (>= 0.3) so we never force a bad
    match just to get a number.
    """
    if candidates[chosen_idx].per_100g.calories > 0:
        return chosen_idx
    item_words = _words(item_norm)
    if not item_words:
        return chosen_idx
    best = None
    for i, c in enumerate(candidates):
        if c.per_100g.calories <= 0:
            continue
        cw = _words(c.description)
        if not cw:
            continue
        jaccard = len(item_words & cw) / len(item_words | cw)
        if best is None or jaccard > best[0]:
            best = (jaccard, i)
    if best and best[0] >= 0.3:
        return best[1]
    return chosen_idx


def _deterministic_pick(item_norm: str, candidates: list) -> Optional[int]:
    """Pick the candidate with the most word overlap with the item.

    Returns an index when there is a clear best match, else None (→ let the LLM
    decide). Keeps common, unambiguous ingredients fully offline.
    """
    item_words = _words(item_norm)
    if not item_words:
        return None
    scored = [(len(item_words & _words(c.description)), i) for i, c in enumerate(candidates)]
    scored.sort(reverse=True)
    best_score, best_idx = scored[0]
    if best_score == 0:
        return None
    # Unique winner that covers at least half the item's words → confident.
    runner_up = scored[1][0] if len(scored) > 1 else -1
    if best_score > runner_up and best_score >= max(1, len(item_words) // 2):
        return best_idx
    return None


def normalize_ingredient_key(item: str) -> str:
    """Canonical normalization for an ingredient name used as a cache/lookup key.

    Shared by ``_resolve_food`` and the nutrition-review API (pinning a human
    match / recompute) so both sides of a resolution cache entry line up on
    exactly the same key.
    """
    return units._normalize_item(apply_aliases(clean_for_matching(item)))


def _resolve_food(item: str, *, use_cache: bool, resolution_provider: str,
                  offline: bool = False):
    """Resolve an ingredient to a FoodRecord-like object + (confidence, resolver).

    Returns (record_dict, confidence, resolver) or (None, 0.0, "unresolved").
    record_dict has keys: source, source_id, description, per_100g(dict),
    portions(list), density_g_per_ml.
    """
    norm = normalize_ingredient_key(item)
    if not norm:
        return None, 0.0, "unresolved"

    # 1. Human overrides always win.
    res = inventory_db.get_food_resolution(norm) if use_cache else None
    if res and res.get("resolver") == "human-negligible":
        record = {"query_norm": norm, "source": "none", "source_id": "0",
                  "description": "negligible (human)", "per_100g":
                  {"calories": 0, "protein": 0, "carbs": 0, "fat": 0},
                  "portions": [], "density_g_per_ml": None}
        return record, 1.0, "human-negligible"
    if res and str(res.get("resolver", "")).startswith("human"):
        cached = inventory_db.get_food_cache(norm, res["source"])
        if cached:
            return cached, res["confidence"], "cache-human"

    # 2. Local FDC store (Component B) — deterministic, no network, full provenance.
    #    Primary resolver: overrides stale/mismatched legacy cache entries. Gated on
    #    use_cache (it is persistent state; use_cache=False means resolve fresh).
    if use_cache:
        try:
            conn = inventory_db.read_conn()
            if fdc_local.has_data(conn):
                local = fdc_local.resolve_local(conn, item)
                if local:
                    # The local store is a ranker too and can latch onto a
                    # modifier just like the LLM did ("cherry tomatoes" ->
                    # cherries); it gets the same vetting, not a free pass.
                    conf, resolver, note = resolution_guard.vet(
                        norm, local.get("description", ""), 0.85, "fdc-local")
                    if note:
                        local["guard_note"] = note
                    return local, conf, resolver
        except Exception:
            pass  # never let the local store break resolution

    # 3. Legacy cache (pre-FDC OFF/LLM resolutions) as fallback.
    if res and res.get("resolver") != "llm-portion":
        cached = inventory_db.get_food_cache(norm, res["source"])
        if cached:
            return cached, res["confidence"], "cache"

    # Offline: never touch the network.
    if offline:
        return None, 0.0, "unresolved"

    # 2. USDA candidates.
    candidates = food_db.usda_search(norm)
    chosen_idx = None
    confidence = 0.4
    resolver = "fallback"
    if candidates:
        idx = _deterministic_pick(norm, candidates)
        if idx is not None:
            chosen_idx, confidence, resolver = idx, 0.8, "match"
        elif resolution_provider != "none":
            picked = food_resolver.resolve_food(norm, candidates, resolution_provider)
            if picked is not None:
                chosen_idx, confidence, resolver = picked[0], picked[1], f"llm-{resolution_provider}"
        if chosen_idx is None:
            chosen_idx, confidence, resolver = 0, 0.4, "fallback"

        # Rescue 0-kcal Foundation picks (oils/butter/etc.) with a caloric sibling.
        chosen_idx = _prefer_caloric_match(norm, chosen_idx, candidates)

        fdc_id = candidates[chosen_idx].source_id
        detail = food_db.usda_food_detail(fdc_id)
        rec_obj = detail or candidates[chosen_idx]
        record = {
            "query_norm": norm,
            "source": "usda",
            "source_id": rec_obj.source_id,
            "description": rec_obj.description,
            "per_100g": rec_obj.per_100g.to_dict(),
            "portions": rec_obj.portions,
            "density_g_per_ml": rec_obj.density_g_per_ml,
        }
    else:
        # 3. Open Food Facts fallback (branded/packaged).
        off = food_db.off_search(norm)
        if not off:
            return None, 0.0, "unresolved"
        rec_obj = off[0]
        confidence, resolver = 0.6, "off"
        record = {
            "query_norm": norm,
            "source": "off",
            "source_id": rec_obj.source_id,
            "description": rec_obj.description,
            "per_100g": rec_obj.per_100g.to_dict(),
            "portions": rec_obj.portions,
            "density_g_per_ml": rec_obj.density_g_per_ml,
        }

    # Vet the match before it is cached. The LLM resolver latches onto a shared
    # modifier — "blueberries, fresh" -> "Basil, fresh" at confidence 1.0 — and a
    # high-confidence cache entry is never re-examined, so the error is permanent
    # and silent. Downgraded rather than discarded: an ingredient may have no USDA
    # equivalent, and a weak number can beat none; it just must not pose as settled.
    confidence, resolver, guard_note = resolution_guard.vet(
        norm, record.get("description", ""), confidence, resolver)
    if guard_note:
        record["guard_note"] = guard_note

    if use_cache:
        inventory_db.put_food_cache(record)
        inventory_db.put_food_resolution(
            norm, record["source"], record["source_id"], confidence, resolver
        )
    return record, confidence, resolver


_NEGLIGIBLE_RECORD = {"source": "none", "source_id": "0",
                      "description": "negligible (saved)",
                      "per_100g": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0},
                      "portions": [], "density_g_per_ml": None}


def _saved_match(amount, unit, item):
    """A line's saved answer as ``(record, confidence, resolver, GramResult)``.

    Returns None when nothing is saved — or when the saved food id is no longer
    in the local store, in which case the line is re-derived rather than counted
    against a food that cannot be looked up. Never raises: a saved match is an
    optimisation over the deterministic path, not a dependency of it.
    """
    try:
        saved = ingredient_match.get(amount, unit, item)
        if saved is None:
            return None
        if saved["fdc_id"] is None:
            return dict(_NEGLIGIBLE_RECORD), 1.0, "human-negligible", None
        conn = inventory_db.read_conn()
        record = fdc_local.record_by_id(conn, saved["fdc_id"])
    except Exception:
        return None
    if record is None:
        return None
    conf = (CONFIDENCE_SAVED_HUMAN if saved["source"] == "human"
            else CONFIDENCE_SAVED_MODEL)
    gr = units.GramResult(
        saved["grams"], "saved_match", conf, saved["basis"] == "guess",
        note=f"saved match ({saved['source']}, {saved['basis']})")
    return record, conf, "saved-match", gr


def _can_size_grams(amount, unit, item) -> Optional[units.GramResult]:
    """Weight from a container size stated in the line: "1 can chickpeas
    (15-ounce)". The ounces are per container, so they multiply by the amount.
    Declines on anything but a can/tin/jar unit (on a cup line the aside is not
    a per-unit weight) and on two different sizes in one line."""
    if units.normalize_unit(unit or "").lower() not in _CONTAINER_UNITS:
        return None
    sizes = {float(m) for m in _CAN_SIZE.findall(item or "")}
    if len(sizes) > 1:
        return None
    qty = units.parse_amount_to_float(amount) or 1.0
    if not sizes:
        # "1 can enchilada sauce": no size stated. A can is a standard retail
        # object, so assume the usual one rather than count the line as nothing
        # (or as one *piece* of corn) — but say so, and flag it.
        if units.normalize_unit(unit or "").lower() not in _CAN_UNITS:
            return None
        oz = _default_can_oz(item)
        grams = qty * oz * units.MASS_G["oz"]
        note = f"assumed {oz:g} oz can"
        if _DRAINED.search(item or ""):
            grams *= DRAINED_FRACTION
            note += f", drained ~{DRAINED_FRACTION:.0%} of net"
        return units.GramResult(grams, "can_default", CONFIDENCE_CAN_DEFAULT, True,
                                note=note)
    grams = qty * sizes.pop() * units.MASS_G["oz"]
    if _DRAINED.search(item or ""):
        return units.GramResult(grams * DRAINED_FRACTION, "can_size", CONFIDENCE_DRAINED,
                                True, note=f"can size, drained ~{DRAINED_FRACTION:.0%} of net")
    return units.GramResult(grams, "can_size", CONFIDENCE_CAN_SIZE, False,
                            note="can size stated in the recipe")


def _resolve_grams(amount, unit, item, record, *, use_cache: bool, portion_provider: str):
    """Convert to grams, falling back to a cached/LLM portion estimate."""
    # An author-supplied metric aside — "light brown sugar (165 g)" — outranks
    # every method below it, because it is stated fact rather than inference.
    # Checked first for that reason: 60 corpus lines currently carry an exact
    # weight that is discarded in favour of a density estimate. The value is
    # absolute (it restates the whole line), so the amount is NOT re-applied.
    # A container size ("1 can chickpeas (15-ounce)") is checked before the
    # stated-weight path, which reads any aside as the weight of the whole line:
    # on "2 cans (15 oz)" that halves the line.
    sized = _sized_unit_grams(amount, unit)
    if sized is not None:
        return sized

    can_g = _can_size_grams(amount, unit, item)
    if can_g is not None:
        return can_g

    _, explicit_g = gram_equivalent.extract(item or "")
    if explicit_g:
        return units.GramResult(explicit_g, "stated_weight", CONFIDENCE_STATED, False,
                                note="weight stated in the recipe")

    density = (record or {}).get("density_g_per_ml")
    portions = (record or {}).get("portions") or []
    # A spice has no piece weight. The table matches by substring, so "1 whole
    # onion powder" was weighed as an onion (110 g) — harmless while it also
    # resolved to an onion, ~375 kcal of phantom once it resolves to the spice.
    # 0 (not None) disables the table lookup; FDC portions still apply.
    is_spice = str((record or {}).get("description", "")).startswith("Spices,")
    gr = units.to_grams(
        amount, unit, item,
        density_g_per_ml=density,
        piece_weight_g=0.0 if is_spice else None,
        usda_portions=portions,
    )
    if gr.method != "unresolved":
        return gr

    # Portion ledger (Component C): band-validated, pre-built grams-per-unit
    # estimates. Deterministic and provider-independent — used even with
    # portion_provider="none" so no LLM runs at resolve time. Gated on use_cache.
    if use_cache:
        try:
            conn = inventory_db.read_conn()
            g_per = fdc_local.ledger_grams(conn, units._normalize_item(item), unit)
            # The band is checked when a row is written, so a row written before
            # the band tightened would otherwise count forever. Re-check on read,
            # with this record's kcal: a stale row is skipped, not trusted.
            if g_per and not fdc_local.validate_portion_grams(
                    item, unit, g_per, (record or {}).get("per_100g") or {})[0]:
                g_per = None
            if g_per:
                qty = units.parse_amount_to_float(amount) or 1.0
                return units.GramResult(qty * g_per, "ledger", CONFIDENCE_LEDGER, True,
                                        note="portion ledger")
        except Exception:
            pass

    # Deterministic conversion failed. If a portion provider is configured, try a
    # cached (provider-keyed) estimate, then a live one. With provider "none" we
    # leave it unresolved rather than returning a stale estimate — keeping the
    # cache read gated avoids one provider's bad estimate polluting another run.
    if portion_provider == "none":
        return gr

    qty = units.parse_amount_to_float(amount) or 1.0
    norm_key = f"{units._normalize_item(item)}|{(unit or '').lower()}|{portion_provider}"
    if use_cache:
        cached = inventory_db.get_food_resolution(norm_key)
        if cached and cached.get("resolver") == "llm-portion":
            try:
                grams_per_unit = float(cached["source_id"])
                return units.GramResult(
                    qty * grams_per_unit, "llm", cached["confidence"], True,
                    note=f"cached {portion_provider} portion estimate",
                )
            except (ValueError, KeyError):
                pass

    labels = [p.get("label") for p in portions if p.get("label")]
    est = food_resolver.estimate_portion_grams(unit, item, labels or None, portion_provider)
    if est is not None:
        grams_per_unit, conf = est
        if use_cache:
            inventory_db.put_food_resolution(
                norm_key, "llm", str(grams_per_unit), conf, "llm-portion"
            )
        return units.GramResult(
            qty * grams_per_unit, "llm", units.CONFIDENCE["llm"], True,
            note=f"{portion_provider} portion estimate",
        )
    return gr  # still unresolved


def _parse_servings(servings) -> int:
    """Coerce a frontmatter ``servings`` value to a positive int, else 0.

    Extraction frequently writes ranges ("6-8") or prose ("Serves 4", "about 2
    servings") into this field. A bare ``int()`` rejected all of those and fell
    back to 1, which silently published whole-recipe totals as per-serving
    macros. Ranges collapse to their midpoint; prose yields its first integer.
    Returns 0 when nothing numeric is present, so the caller flags the recipe.
    """
    if isinstance(servings, bool):  # bool is an int subclass — not a serving count
        return 0
    if isinstance(servings, (int, float)):
        return int(servings) if servings >= 1 else 0
    if not isinstance(servings, str):
        return 0

    # Range first ("6-8", "6 to 8") so we take the midpoint, not the low end.
    rng = re.search(r"(\d+)\s*(?:-|–|—|to)\s*(\d+)", servings)
    if rng:
        lo, hi = int(rng.group(1)), int(rng.group(2))
        if lo >= 1 and hi >= lo:
            return round((lo + hi) / 2)

    single = re.search(r"\d+", servings)
    if single:
        n = int(single.group())
        if n >= 1:
            return n
    return 0


def calculate_recipe_nutrition(
    ingredients: list[dict],
    servings,
    *,
    use_cache: bool = True,
    use_llm: bool = True,
    resolution_provider: Optional[str] = None,
    portion_provider: Optional[str] = None,
    offline: bool = False,
) -> Optional[RecipeNutritionResult]:
    """Compute per-serving nutrition for a recipe, gram-based and auditable.

    The two LLM jobs are selected independently via ``resolution_provider`` and
    ``portion_provider`` ("ollama" | "claude" | "none"). Both default from
    ``use_llm`` to "ollama"/"none" for backward compatibility. Validation showed
    Ollama food-resolution is reliable (~100%) but Ollama portion estimation is
    not (~52% error), so callers should prefer portion_provider="claude" or
    "none".

    Returns None when no ingredient could be resolved at all (matching the old
    contract so backfill skips). Otherwise returns a RecipeNutritionResult; a
    partially-resolved recipe is returned with ``needs_review=True``.
    """
    if resolution_provider is None:
        resolution_provider = "ollama" if use_llm else "none"
    if portion_provider is None:
        # Portion estimation defaults OFF. On real recipes the rows that need it
        # are usually unquantified in the source ("1 whole maple syrup" = a
        # drizzle), where an LLM estimates a full serving and overshoots
        # catastrophically (700–1700 kcal blowups). Curated piece-weight tables +
        # USDA portions cover legitimate count items; the rest stay unresolved and
        # flagged (a modest undercount beats a wild overcount). Opt in explicitly
        # with portion_provider="claude" for well-posed count items.
        portion_provider = "none"
    total = dict(_EMPTY_CONTRIB)
    line_items: list[IngredientNutrition] = []
    sources: set = set()
    confidences: list[float] = []
    any_resolved = False

    # Coverage/sanity bookkeeping. "to taste" (and similarly negligible informal
    # amounts) are excluded from the denominator — they legitimately carry no
    # meaningful macro contribution, so failing to resolve them shouldn't ding
    # coverage.
    countable = 0
    resolved_count = 0
    resolved_confs: list[float] = []
    unmatched: list[str] = []
    grams_list: list[float] = []
    blocking: list[str] = []
    eaten_total = 0.0

    for ing in ingredients:
        item = (ing.get("item") or "").strip()
        amount = ing.get("amount", "1")
        unit = ing.get("unit", "") or ""
        if not item:
            continue

        # A saved match is keyed by the line as the recipe wrote it, so it is
        # looked up before any repair below rewrites the text.
        saved = _saved_match(amount, unit, item) if use_cache else None

        # "1 1/2 to 2 teaspoons dijon mustard" reaches us as (1.5, "whole",
        # "to 2 teaspoons dijon mustard") — the real unit stranded in the name.
        # Repair before both resolution and gram conversion, since the stray
        # leading number also derails the food match.
        amount, unit, item = recover_range_remnant(amount, unit, item)

        # "onion powder, to taste" arrives as amount "to taste", unit "whole":
        # the unit is the parser's fabricated default, so move the phrase into
        # the unit, or the line is weighed as one whole onion (110 g).
        if str(amount or "").strip().lower() == "to taste":
            unit = "to taste"
        is_negligible = (unit or "").strip().lower() == "to taste"
        if not is_negligible:
            countable += 1

        saved_gr = None
        if saved is not None:
            record, food_conf, resolver, saved_gr = saved
        else:
            record, food_conf, resolver = _resolve_food(
                item, use_cache=use_cache, resolution_provider=resolution_provider,
                offline=offline)

        if resolver == "human-negligible":
            # A human explicitly pinned this line as contributing nothing (e.g.
            # a joke/garnish ingredient with no meaningful macros). Treat it as
            # fully resolved with a zero contribution rather than routing it
            # through grams resolution, where a volume/count unit with no
            # density/piece-weight would fall into "unresolved" and keep
            # dragging coverage down even after a human confirmed it.
            confidences.append(1.0)
            line_items.append(IngredientNutrition(
                item=item, amount=amount, unit=unit,
                grams=0.0, grams_method="negligible",
                food_source=record["source"], food_id=str(record["source_id"]),
                per_100g=record["per_100g"], contribution=dict(_EMPTY_CONTRIB),
                confidence=1.0, needs_review=False, note="human-confirmed negligible",
            ))
            any_resolved = True
            if not is_negligible:
                resolved_count += 1
                resolved_confs.append(1.0)
            continue

        if record is None:
            line_items.append(IngredientNutrition(
                item, amount, unit, 0.0, "unresolved", "", "",
                {}, dict(_EMPTY_CONTRIB), 0.0, True, note="food not found",
            ))
            confidences.append(0.0)
            if not is_negligible:
                unmatched.append(item)
            continue

        # Saved grams are the weight as eaten: no conversion, and no frying or
        # bone-in adjustment on top.
        gr = saved_gr or _resolve_grams(amount, unit, item, record,
                                        use_cache=use_cache,
                                        portion_provider=portion_provider)
        per_100g = record["per_100g"]
        if gr.method == "unresolved" or gr.grams <= 0 or gr.grams > MAX_INGREDIENT_GRAMS:
            contribution = dict(_EMPTY_CONTRIB)
            line_review = True
            line_conf = 0.0
            if gr.grams > MAX_INGREDIENT_GRAMS:
                note = f"implausible weight {gr.grams:.0f}g — skipped"
            else:
                note = gr.note
            if not is_negligible:
                unmatched.append(item)
                if float(per_100g.get("calories") or 0) >= BLOCKING_KCAL_100G:
                    blocking.append(item)
        else:
            eaten_g = gr.grams
            frying = saved_gr is None and _is_frying_medium(item, record, gr.grams)
            if frying:
                eaten_g = gr.grams * FRYING_ABSORBED_FRACTION
            edible = (None if frying or saved_gr is not None
                      else edible_fraction(item, record))
            if edible:
                eaten_g = gr.grams * edible[0]
            factor = eaten_g / 100.0
            contribution = {k: float(per_100g.get(k, 0) or 0) * factor for k in _EMPTY_CONTRIB}
            for k in total:
                total[k] += contribution[k]
            eaten_total += eaten_g
            line_review = (gr.needs_review or food_conf < REVIEW_CONFIDENCE
                           or frying or bool(edible))
            line_conf = min(food_conf, gr.confidence)
            note = gr.note
            if frying:
                note = (f"frying medium — {FRYING_ABSORBED_FRACTION:.0%} of "
                        f"{gr.grams:.0f} g counted as absorbed")
            elif edible:
                note = (f"{edible[1]} — {edible[0]:.0%} of {gr.grams:.0f} g "
                        f"counted as edible")
            any_resolved = True
            sources.add(record["source"])
            if not is_negligible:
                resolved_count += 1
                resolved_confs.append(line_conf)
                grams_list.append(gr.grams)

        confidences.append(line_conf)
        line_items.append(IngredientNutrition(
            item=item, amount=amount, unit=unit,
            grams=round(gr.grams, 1), grams_method=gr.method,
            food_source=record["source"], food_id=str(record["source_id"]),
            per_100g=per_100g, contribution=contribution,
            confidence=round(line_conf, 2), needs_review=line_review, note=note,
        ))

    if not any_resolved:
        return None

    # Servings: None/0/unparseable → default 1 but flag (stops the 1639-cal
    # "serving" bug).
    servings_inferred = False
    servings_used = _parse_servings(servings)
    if servings_used < 1:
        servings_used = 1
        servings_inferred = True

    total_nd = NutritionData(
        calories=round(total["calories"]),
        protein=round(total["protein"]),
        carbs=round(total["carbs"]),
        fat=round(total["fat"]),
    )
    per_serving = NutritionData(
        calories=round(total["calories"] / servings_used),
        protein=round(total["protein"] / servings_used),
        carbs=round(total["carbs"] / servings_used),
        fat=round(total["fat"] / servings_used),
    )

    source = next(iter(sources)) if len(sources) == 1 else "mixed"
    coverage = round(resolved_count / countable, 2) if countable else 0.0
    confidence = round(sum(resolved_confs) / len(resolved_confs), 2) \
        if resolved_confs else 0.0

    sanity_flags: list[str] = []
    lo, hi = KCAL_SANITY_RANGE
    if not (lo <= per_serving.calories <= hi):
        sanity_flags.append("kcal_out_of_range")
    total_grams = sum(grams_list)
    if total_grams and max(grams_list) / total_grams > DOMINANT_LINE_FRACTION \
            and len(grams_list) > 1:
        sanity_flags.append("dominant_line")

    needs_review = (
        servings_inferred
        or coverage < COVERAGE_REVIEW_THRESHOLD
        or bool(sanity_flags)
        or confidence < REVIEW_CONFIDENCE
        or bool(blocking)
    )

    return RecipeNutritionResult(
        per_serving=per_serving,
        total=total_nd,
        source=source,
        servings_used=servings_used,
        servings_inferred=servings_inferred,
        needs_review=needs_review,
        confidence=confidence,
        line_items=line_items,
        coverage=coverage,
        unmatched=unmatched,
        sanity_flags=sanity_flags,
        blocking=blocking,
        serving_grams=round(eaten_total / servings_used, 1),
    )
