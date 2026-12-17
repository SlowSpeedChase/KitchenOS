"""Pantry view of the unified inventory: 'what you have on hand'.

Storage is the DB-backed inventory table (`lib.inventory` /
`lib.inventory_db`) — the former `config/pantry.json` file is retired.
`load_pantry()` / `save_pantry()` adapt the inventory rows to the
`[{item, amount, unit}]` shape the shopping-list split logic expects.

This module remains the single source of truth for splitting recipe demand
against pantry stock and decrementing inventory after a shopping list is
confirmed.

It is intentionally separate from `config/pantry_staples.json` (used by
`lib.seasonality` for seasonal scoring) — the staples list is a flat,
opinionated set of "ingredients to ignore for seasonal matching", whereas
pantry inventory tracks actual quantities in the user's kitchen.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

from lib.ingredient_aggregator import (
    GENERIC_COUNT,
    convert_from_base_unit,
    convert_to_base_unit,
    format_amount,
    get_unit_family,
    parse_amount_to_float,
    unit_compatibility,
)
from lib.ingredient_normalizer import normalize_name
from lib.shopping_identity import shopping_identity
from lib.use_it_up import _covers, _ingredient_phrase, _phrase


def _normalize(name: str) -> str:
    return (name or "").lower().strip()


def _is_expired(expires: Optional[str]) -> bool:
    """Whether a valid ISO expiry is before today; malformed values stay visible."""
    if not expires:
        return False
    try:
        return date.fromisoformat(expires) < date.today()
    except ValueError:
        return False


_PARENTHETICAL_RE = re.compile(r"\([^)]*\)")
_ALTERNATIVE_RE = re.compile(r"\b(?:or|sub|subs|substitute|substitutes)\b", re.IGNORECASE)


def _match_text(item_name: str) -> str:
    """Ingredient text with prep-note parentheticals removed.

    A parenthetical is kept when it offers alternatives — "almond butter (or
    peanut, walnut, or cashew butter)" must still match a Peanut butter row,
    and so must "maple syrup (sub 2 tbsp honey)" — and dropped otherwise,
    because prep notes inject tokens that produce wrong matches: "cooking oil
    (for enchilada red sauce)" was matching an enchilada sauce row. The same
    recipe library writes substitutions both as "or" and as "sub", so both
    are recognized. This is why `ingredient_normalizer.normalize_name` is not
    used here: it strips every parenthetical, alternatives included.
    """
    def keep(m):
        return m.group(0) if _ALTERNATIVE_RE.search(m.group(0)) else " "
    return _PARENTHETICAL_RE.sub(keep, item_name or "").strip()


def load_pantry() -> list[dict]:
    """Pantry view of current stock: [{item, amount, unit}, ...].

    Sourced from the DB inventory table. Rows sharing (name, unit) across
    locations are summed — the shopping-list split doesn't care where an
    item lives.
    """
    from lib.inventory import read_inventory

    totals: dict[tuple[str, str], dict] = {}
    for it in read_inventory():
        if _is_expired(it.expires):
            continue
        key = (it.name.lower().strip(), it.unit.lower().strip())
        if key in totals:
            prev = parse_amount_to_float(totals[key]["amount"]) or 0.0
            totals[key]["amount"] = format_amount(prev + it.quantity)
        else:
            totals[key] = {
                "item": it.name,
                "amount": format_amount(it.quantity),
                "unit": it.unit,
            }
    return list(totals.values())


def save_pantry(items: list[dict]) -> None:
    """Reconcile a pantry list (post apply_decisions) into the inventory table.

    - (name, unit) present here and in DB → quantity updated. If the same
      (name, unit) exists in several locations, the first row absorbs the
      new total and the duplicates are dropped — acceptable loss of
      location detail for the rare duplicate case.
    - (name, unit) missing here but in DB → row deleted (used up).
    - new (name, unit) → inserted with defaults (pantry/manual).
    """
    from lib.inventory import InventoryItem, mutate_inventory

    new_by_key: dict[tuple[str, str], dict] = {}
    for entry in items:
        name = (entry.get("item") or "").strip()
        if not name:
            continue
        key = (name.lower(), (entry.get("unit") or "").lower().strip())
        new_by_key[key] = entry

    def reconcile(current: list[InventoryItem]) -> tuple[None, bool]:
        before = [item.to_dict() for item in current]
        kept: list[InventoryItem] = []
        seen: set[tuple[str, str]] = set()
        usable_keys = {
            (item.name.lower().strip(), item.unit.lower().strip())
            for item in current if not _is_expired(item.expires)
        }
        for item in current:
            key = (item.name.lower().strip(), item.unit.lower().strip())
            # Expired rows are intentionally absent from load_pantry's usable
            # view. Preserve them as history instead of interpreting that
            # omission as an instruction to delete them. If an explicit pantry
            # save restocks the same key and no usable row exists, revive this
            # row so the DB's (name, unit, location) uniqueness remains valid.
            if _is_expired(item.expires):
                if key in new_by_key and key not in usable_keys and key not in seen:
                    amount = parse_amount_to_float(new_by_key[key].get("amount"))
                    item.quantity = amount if amount is not None else item.quantity
                    item.expires = None
                    seen.add(key)
                kept.append(item)
                continue
            if key not in new_by_key:
                continue  # used up → drop row
            if key in seen:
                continue  # duplicate location row collapsed
            seen.add(key)
            amount = parse_amount_to_float(new_by_key[key].get("amount"))
            item.quantity = amount if amount is not None else item.quantity
            kept.append(item)

        for key, entry in new_by_key.items():
            if key not in seen:
                amount = parse_amount_to_float(entry.get("amount"))
                kept.append(InventoryItem(
                    name=entry["item"].strip(),
                    quantity=amount if amount is not None else 1.0,
                    unit=(entry.get("unit") or "ct").strip() or "ct",
                ))

        current[:] = kept
        changed = [item.to_dict() for item in current] != before
        return None, changed

    mutate_inventory(reconcile)


# Carton wording that does not make it a different egg, so "eggs" finds the
# dozen "Brown jumbo eggs" and not the placeholder "egg" staple row.
_EGG_GRADES = {"brown", "jumbo", "cage", "free", "range", "pasture", "raised"}


def _distance(row, phrase) -> int:
    """How many words separate an inventory row from an ingredient."""
    extra = row.tokens ^ phrase.tokens
    return len(extra - _EGG_GRADES if row.head == "egg" else extra)


def find_match(item_name: str, pantry: list[dict]) -> Optional[dict]:
    """The pantry entry naming the same food as `item_name`, or None.

    Exact name first, then the head-noun matcher shared with Cook Now and Use
    It Up. The old character-substring fallback is gone: it matched "lemon" to
    "Lemon pepper seasoning" and every peanut-butter line to the "butter"
    staple row, and 436597d already replaced it everywhere else. The
    head-noun matcher runs on `_match_text(item_name)` rather than the fully
    raw string: prep-note parentheticals inject noise tokens that produce
    wrong matches ("cooking oil (for enchilada red sauce)" was matching an
    enchilada sauce row), but a parenthetical carrying alternatives
    ("almond butter (or peanut ...)") is kept, since dropping it loses a real
    match. The exact-name check above still runs on the untouched
    `item_name` — only the fuzzy match is affected.

    Of several rows naming the food, the closest one wins: the one differing
    from the ingredient by the fewest words, then inventory order. Taking the
    first instead answered "milk" with Chocolate milk and "milk yogurt" with
    Whole milk while the yogurt sat further down the list.
    """
    target = _normalize(item_name)
    if not target:
        return None
    for entry in pantry:
        if _normalize(entry.get("item")) == target:
            return entry

    phrase = _ingredient_phrase(_match_text(item_name))
    if not phrase.tokens:
        return None
    best, best_distance = None, None
    for entry in pantry:
        row = _phrase(entry.get("item") or "")
        if not _covers(row, phrase):
            continue
        distance = _distance(row, phrase)
        if best is None or distance < best_distance:
            best, best_distance = entry, distance
    return best


# A matched row whose head is one of these is a different product made from
# the demand's food (garlic -> garlic powder, dill -> dill pickles).
_DERIVED_FORM_HEADS = {"powder", "salt", "pickle", "extract", "flake", "seasoning"}


def _different_food(item: str, matched: str) -> bool:
    """Whether a broad match names a different food, so it's a plain buy."""
    from lib.fdc_local import query_head
    d_head, d_qual = query_head(_match_text(item))
    m_head, m_qual = query_head(matched)
    if not d_head or not m_head or d_head == m_head:
        return False
    if m_head in _DERIVED_FORM_HEADS or d_head in _DERIVED_FORM_HEADS:
        return True
    # One side's head named in the other's qualifier: same food, other wording
    # ("parmesan" / "parmesan cheese", "cheddar cheese" / "sharp cheddar").
    return not (d_head == m_qual or m_head == d_qual)


# Units that mean "one container exists", not a measured amount.
_PACKAGE_UNITS = {"ct", "ea", "each", "pkg", "package", "jar", "bottle",
                  "can", "bag", "box", "container", "tub", "tin"}
_TRACE_UNITS = {"pinch", "pinches", "dash", "dashes", "smidgen"}
# The most a recipe line may ask of an owned container before a person
# should look: three tablespoons, or thirty grams.
_SMALL_VOLUME_BASE = convert_to_base_unit(3, "tbsp", "volume")
_SMALL_WEIGHT_BASE = convert_to_base_unit(30, "g", "weight")


def _is_small_ask(amount, unit: str) -> bool:
    """Whether a demand is small enough that an owned container covers it."""
    unit = (unit or "").lower().strip()
    if unit in _TRACE_UNITS:
        return True
    n = parse_amount_to_float(amount)
    if n is None:
        return False
    family = get_unit_family(unit)
    if family == "volume":
        return convert_to_base_unit(n, unit, family) <= _SMALL_VOLUME_BASE
    if family == "weight":
        return convert_to_base_unit(n, unit, family) <= _SMALL_WEIGHT_BASE
    return False


def split_against_pantry(item: str, amount, unit: str, pantry: list[dict]) -> dict:
    """Split a recipe-demand line against the pantry.

    Returns a dict with keys:
        from_pantry: {"amount": str, "unit": str} | None
        to_buy:     {"amount": str, "unit": str} | None
        warning:    str | None — set when the candidate cannot be credited
        status:     "buy" | "credited" | "review" | "on_hand"
        matched_inventory: the candidate inventory row, if any

    The pantry inventory is NOT mutated. Use `apply_decisions()` for that.
    """
    needed = {"amount": amount, "unit": unit}
    item_identity = shopping_identity(item)
    # Two passes so the result never depends on row order: an exact-name row
    # wins over an identity sibling ("salt" over "Celtic sea salt").
    item_exact = normalize_name(item)
    pantry_entry = next(
        (entry for entry in pantry
         if normalize_name(entry.get("item") or "") == item_exact),
        None,
    ) or next(
        (entry for entry in pantry
         if shopping_identity(entry.get("item") or "") == item_identity),
        None,
    )
    if pantry_entry is None:
        pantry_entry = find_match(item, pantry)
    buy = {
        "from_pantry": None,
        "to_buy": needed,
        "warning": None,
        "status": "buy",
        "matched_inventory": None,
    }
    if pantry_entry is None:
        return buy

    matched = pantry_entry.get("item") or "inventory item"
    p_unit = pantry_entry.get("unit") or ""
    p_amount = pantry_entry.get("amount")
    p_label = " ".join(str(part) for part in (p_amount, p_unit) if part not in (None, ""))
    match_label = f"{matched} ({p_label})" if p_label else matched

    # Discovery matching deliberately accepts broader food relationships. A
    # shopping credit has the opposite risk profile: a merely-related product
    # may be useful for suggestions, but must not remove the ingredient needed
    # to execute the plan.
    if shopping_identity(item) != shopping_identity(matched):
        # Broad match (shopping identity differs). If the head noun also
        # differs it names a different food (garlic -> Garlic powder, black
        # beans -> Kosher salt): listing it under "verify" was a third of every
        # list, so it is simply a purchase. Otherwise it is a related item to
        # verify, never a credit.
        if _different_food(item, matched):
            return buy
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": f"inventory has {match_label}, a related item; not credited",
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    p_unit_norm = p_unit.lower().strip()
    unit_norm = (unit or "").lower().strip()
    # A pinch of salt against a box of salt: the box covers it. Assumed, not
    # credited. from_pantry stays None so neither apply_decisions nor the
    # cooking packet's pull allocation ever treats a container as spendable
    # by the teaspoon.
    if p_unit_norm in _PACKAGE_UNITS and _is_small_ask(amount, unit_norm):
        return {
            "from_pantry": None,
            "to_buy": None,
            "warning": None,
            "status": "on_hand",
            "matched_inventory": pantry_entry,
        }

    # An identity-only match ("freshly squeezed lemon juice" vs "lemon juice")
    # is the same food under another name. It may be assumed on hand (above,
    # where nothing is spent) but must never be credited: credit is what the
    # planner's confirm turns into a deleted inventory row.
    exact = normalize_name(item) == normalize_name(matched)
    if not exact:
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": (
                f"inventory has {match_label}, the same food under another "
                "name; not credited"
            ),
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    # Receipt and conversational ingest use `ct` as “one package exists.” It
    # cannot prove the number of eggs, cloves, leaves, grams, or tablespoons
    # left inside that package.
    if p_unit_norm == "ct" and unit_norm != "ct":
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": (
                f"inventory has {match_label}, but the package quantity is unknown; "
                "not credited"
            ),
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    compatibility = unit_compatibility(p_unit_norm, unit_norm)
    if compatibility is None:
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": (
                f"inventory has {match_label}, but its units cannot be compared "
                f"with {amount} {unit} (different units); not credited"
            ),
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    p_amt = parse_amount_to_float(pantry_entry.get("amount"))
    n_amt = parse_amount_to_float(amount)
    # get_unit_family/convert_to_base_unit only lowercase, they don't strip —
    # unit_compatibility does both. Normalize once here so family lookups and
    # base-unit math agree with what unit_compatibility already decided.
    p_family = get_unit_family(p_unit_norm)
    n_family = get_unit_family(unit_norm)

    if p_amt is None or n_amt is None:
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": (
                f"inventory has {match_label}, but a usable quantity is unknown; "
                "not credited"
            ),
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    # Cross-family mismatch → flag and don't subtract automatically.
    if p_family != n_family and p_family != "other" and n_family != "other":
        return {
            "from_pantry": None,
            "to_buy": needed,
            "warning": f"pantry has {format_amount(p_amt)} {p_unit}, recipe asks {amount} {unit} (different units)",
            "status": "review",
            "matched_inventory": pantry_entry,
        }

    if p_family in ("volume", "weight"):
        n_base = convert_to_base_unit(n_amt, unit_norm, n_family)
        p_base = convert_to_base_unit(p_amt, p_unit_norm, p_family)
        if p_base >= n_base:
            return {
                "from_pantry": needed,
                "to_buy": None,
                "warning": None,
                "status": "credited",
                "matched_inventory": pantry_entry,
            }
        # partial cover: pantry has p_base, need n_base; buy the rest in recipe's unit
        remaining_base = n_base - p_base
        remaining_in_recipe_unit = convert_from_base_unit(remaining_base, unit_norm, n_family)
        pantry_in_recipe_unit = convert_from_base_unit(p_base, unit_norm, n_family)
        return {
            "from_pantry": {"amount": format_amount(pantry_in_recipe_unit), "unit": unit},
            "to_buy": {"amount": format_amount(remaining_in_recipe_unit), "unit": unit},
            "warning": None,
            "status": "credited",
            "matched_inventory": pantry_entry,
        }

    # count / other: 1:1 when the units are the same or either side is generic.
    # This treats "6 cloves garlic" as covering "10 whole garlic" 1:1, which is
    # correct for almost every count ingredient (cloves, lemons, eggs, onions).
    # The rule lives in unit_compatibility so apply_decisions applies the same
    # one — they used to disagree.
    # Stripped as well as lowered: a padded " whole " would otherwise fall out
    # of GENERIC_COUNT and pick the pantry's unit for display instead of the
    # recipe's. Same normalization unit_compatibility applies.
    n_unit_lower = (unit or "").lower().strip()
    if unit_compatibility(p_unit, unit) == "one_to_one":
        # Display in the recipe's unit if specified, else the pantry's.
        out_unit = unit if n_unit_lower not in GENERIC_COUNT else (p_unit or unit)
        if p_amt >= n_amt:
            return {
                "from_pantry": needed,
                "to_buy": None,
                "warning": None,
                "status": "credited",
                "matched_inventory": pantry_entry,
            }
        return {
            "from_pantry": {"amount": format_amount(p_amt), "unit": out_unit},
            "to_buy": {"amount": format_amount(n_amt - p_amt), "unit": out_unit},
            "warning": None,
            "status": "credited",
            "matched_inventory": pantry_entry,
        }

    # Different "count" units (e.g. recipe wants "slices", pantry has "loaves") → warn.
    return {
        "from_pantry": None,
        "to_buy": needed,
        "warning": f"pantry has {format_amount(p_amt)} {p_unit}, recipe asks {amount} {unit}",
        "status": "review",
        "matched_inventory": pantry_entry,
    }


def apply_decisions(decisions: list[dict], pantry: list[dict]) -> list[dict]:
    """Subtract user-confirmed pantry usage from the inventory.

    Each decision is `{item, amount, unit}` describing how much of the
    pantry's stock the user actually used. Items whose remaining amount
    drops to zero (or below) are removed from the inventory.

    Returns a new list; the input is not mutated.
    """
    updated: list[dict] = [dict(entry) for entry in pantry]
    for decision in decisions:
        used_item = _normalize(decision.get("item"))
        used_amt = parse_amount_to_float(decision.get("amount"))
        used_unit = decision.get("unit") or ""
        if not used_item or used_amt is None or used_amt <= 0:
            continue

        for idx, entry in enumerate(updated):
            if _normalize(entry.get("item")) != used_item:
                continue
            p_amt = parse_amount_to_float(entry.get("amount"))
            p_unit = entry.get("unit") or ""
            if p_amt is None:
                # Pantry had no amount; assume the decision empties it.
                updated.pop(idx)
                break

            mode = unit_compatibility(p_unit, used_unit)
            if mode == "convert":
                # Same normalization as unit_compatibility (lower + strip) —
                # get_unit_family/convert_to_base_unit only lowercase, so a
                # padded unit ("10 lb " decremented by "1 g") would otherwise
                # resolve to family "other" here and silently skip the base-
                # unit conversion, subtracting raw amounts across mismatched
                # units instead.
                p_unit_norm = p_unit.lower().strip()
                used_unit_norm = used_unit.lower().strip()
                p_family = get_unit_family(p_unit_norm)
                p_base = convert_to_base_unit(p_amt, p_unit_norm, p_family)
                u_base = convert_to_base_unit(used_amt, used_unit_norm, p_family)
                remaining_base = max(0.0, p_base - u_base)
                if remaining_base <= 1e-9:
                    updated.pop(idx)
                else:
                    remaining_native = convert_from_base_unit(remaining_base, p_unit_norm, p_family)
                    entry["amount"] = format_amount(remaining_native)
            elif mode == "one_to_one":
                remaining = max(0.0, p_amt - used_amt)
                if remaining <= 1e-9:
                    updated.pop(idx)
                else:
                    entry["amount"] = format_amount(remaining)
            # If units don't match family, do nothing — caller should have warned.
            break
    return updated


def stock_for_ingredients(
    items: list[str],
    pantry: Optional[list[dict]] = None,
) -> list[Optional[dict]]:
    """For each ingredient name, the pantry row covering it — or None.

    Answers **presence, not sufficiency**: "is this food in the kitchen at all",
    not "is there enough". Sufficiency depends on the recipe's scale, which the
    reader changes on the fly (`/recipe/<name>` has a 1x-4x selector), so a
    server-side "enough" would be a lie the moment they scale it up — and
    deciding it client-side would mean a second copy of the unit-conversion
    rules that `unit_compatibility` is meant to own. Presence is the honest
    answer to "what would I have to go buy".

    Matching is delegated to :func:`find_match`, so this and the shopping list
    can never disagree about whether you own something.

    Returns a list positionally aligned with ``items`` — an entry is the matched
    ``{item, amount, unit}`` pantry row, or None. ``pantry=None`` loads the
    current inventory.
    """
    if pantry is None:
        pantry = load_pantry()
    return [find_match(name or "", pantry) for name in items]
