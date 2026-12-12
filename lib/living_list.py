"""The living shopping list: ``Shopping Lists/Next 7 Days.md`` (list key ``rolling``).

It always covers today + 6 days and is rebuilt as plans change and days pass.
The merge below decides, on every rebuild, what happens to each existing row
and its tick (tick rules 1-5). Its one priority: a new need is never hidden
behind an old tick, and no row is ever locked (the weekly note's ``conflict``
marker is never written here).

Stored state, beyond the weekly note's format: a top-level ``window_start``
and, on each generated row's snapshot,

- ``amount``: the to-buy quantity at the last rebuild, ``{"value", "unit"}`` in
  the bucket's base unit, or None when the bucket has no computable amount;
- ``full_text``: the generated full-amount text at the last rebuild (the row's
  visible text may carry an "extra" or "ticked earlier" note instead);
- ``bought`` / ``bought_text``: what the user has already ticked for;
- ``reopened``: true while the row shows an extra amount after rule 2.
"""

from __future__ import annotations

from datetime import date
import json
from uuid import uuid4

from lib import paths
from lib.apple_integration.models import RevisionConflict
from lib.ingredient_aggregator import (
    COUNT_UNITS,
    GENERIC_COUNT,
    convert_from_base_unit,
    convert_to_base_unit,
    format_amount,
    format_ingredient,
    get_unit_family,
    parse_amount_to_float,
)
from lib.note_mutation import content_hash, mutate_note
from lib.safe_paths import ROLLING, shopping_list_path
from lib.shopping_note import (
    FALLBACK_TAG,
    ShoppingDocument,
    ShoppingRow,
    _encode,
    _id,
    _reconcile_fallbacks,
    _single_line,
    _text_identity,
    generated_identity,
    parse_document,
    read_shopping_note,
)

#: Relative slack when comparing a new need with what was bought. Unit tables
#: are rounded (2 cups is 96.0001 tsp, 32 tbsp is 96.0003 tsp), and a tick must
#: not reopen over that. 0.1% is the same slack par_staples uses.
TOLERANCE = 1e-3

# The base unit each bucket's amounts are stored in: the aggregator's own
# conversion base (factor 1.0 in VOLUME_UNITS / WEIGHT_UNITS).
_BASE_UNIT = {"volume": "tsp", "weight": "oz"}
# Where a small extra is shown instead of, say, "0.06 cup".
_SMALLER = {
    "volume": ("tbsp", "tsp"),
    "weight": ("oz",),
}
_METRIC_SMALLER = {"volume": ("ml",), "weight": ("g",)}
_METRIC = {"ml", "l", "g", "kg", "mg"}


def living_meta(doc: ShoppingDocument) -> dict:
    """{"window_start": "YYYY-MM-DD" | None}"""
    value = doc.metadata.get("window_start")
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        value = None
    return {"window_start": value}


def _window_label(today: date) -> str:
    from lib.print_week import format_window_label, window_dates

    return format_window_label(window_dates(today))


# --- Amounts --------------------------------------------------------------------


def _count_unit(unit: str) -> str:
    """One spelling per count unit: "cloves" and "clove" are the same unit."""
    u = unit.strip().lower()
    if u in GENERIC_COUNT:
        return "whole"
    for suffix in ("es", "s"):
        if u.endswith(suffix) and u[: -len(suffix)] in COUNT_UNITS:
            return u[: -len(suffix)]
    return u


def _quantity(qty: dict | None, bucket: str) -> dict | None:
    """``qty`` in the bucket's base unit, or None when it cannot be compared."""
    if not qty or bucket == "no_amount":
        return None
    value = parse_amount_to_float(qty.get("amount"))
    if value is None:
        return None
    unit = (qty.get("unit") or "").strip()
    family = get_unit_family(unit)
    if bucket in _BASE_UNIT:
        if family != bucket:
            return None
        return {
            "value": convert_to_base_unit(value, unit, family),
            "unit": _BASE_UNIT[bucket],
        }
    if bucket == "count":
        # Count units are not interchangeable (a clove is not a head), so
        # the unit itself is the base and a different unit is not comparable.
        return {"value": float(value), "unit": _count_unit(unit)} if family == "count" else None
    if bucket.startswith("other:") and unit.lower() == bucket[len("other:"):]:
        return {"value": float(value), "unit": unit.lower()}
    return None


def _comparable(a, b) -> bool:
    return (
        isinstance(a, dict)
        and isinstance(b, dict)
        and a.get("unit") == b.get("unit")
        and isinstance(a.get("value"), (int, float))
        and isinstance(b.get("value"), (int, float))
    )


def _display(value: float, bucket: str, unit: str) -> tuple[str, str]:
    """(amount, unit) for a base-unit value, in the line's own unit if sensible."""
    if bucket not in _BASE_UNIT:
        return format_amount(value), unit
    smaller = (_METRIC_SMALLER if unit.lower() in _METRIC else _SMALLER)[bucket]
    candidates = [unit, *(u for u in smaller if u != unit.lower())]
    for candidate in candidates:
        shown = convert_from_base_unit(value, candidate, bucket)
        if shown >= 0.25 or candidate == candidates[-1]:
            return format_amount(shown), candidate
    raise AssertionError("unreachable")


# --- The visible wording: one helper per note, so every case reads the same ------


def _extra_text(item: str, extra: str, unit: str, bought_text: str) -> str:
    """"1 cup flour (extra; 2 cups flour already bought)"."""
    shown = format_ingredient({"amount": extra, "unit": unit, "item": item})
    return f"{shown} (extra; {bought_text} already bought)"


def _ticked_earlier_text(full_text: str, bought_text: str) -> str:
    """"1 head garlic (ticked earlier for 2 cloves garlic)"."""
    return f"{full_text} (ticked earlier for {bought_text})"


# --- The merge ------------------------------------------------------------------


def _plan(generated_lines):
    """One entry per purchase row the generator asked for, in its order."""
    from lib.shopping_list_generator import shopping_sections

    planned, seen = [], set()
    for line in generated_lines:
        texts = shopping_sections([line])["purchase"]
        if not texts:
            continue  # inventory-matched, assumed on hand or excluded
        identity = generated_identity(line)
        ident = _id(identity)
        if ident in seen:
            raise ValueError("Ambiguous duplicate generated ingredient bucket")
        seen.add(ident)
        to_buy = line.get("to_buy") or {}
        bucket = json.loads(identity)[1]
        planned.append(
            {
                "id": ident,
                "identity": identity,
                "bucket": bucket,
                "text": texts[0],
                "item": line.get("item", ""),
                "unit": (to_buy.get("unit") or "").strip(),
                "amount": _quantity(to_buy, bucket),
            }
        )
    return planned


def _merge_row(plan: dict, prior: ShoppingRow | None, snap: dict):
    """(completed, visible text, extra snapshot keys) for one generated row."""
    full = plan["text"]
    need = plan["amount"]
    if prior is None or (not prior.completed and not snap.get("reopened")):
        return False, full, {}
    old_text = snap.get("full_text") or snap.get("text") or ""
    if prior.completed:
        if snap.get("bought") is not None and not snap.get("reopened"):
            bought, bought_text = snap["bought"], snap.get("bought_text") or old_text
        else:
            # Re-ticked after a reopen means the full amount shown was bought.
            bought, bought_text = snap.get("amount"), old_text
    else:  # unticked and reopened: the user has not bought the extra yet
        bought = snap.get("bought")
        bought_text = snap.get("bought_text") or old_text
    kept = {"bought_text": bought_text}
    if bought is not None:
        kept["bought"] = bought
    if _comparable(need, bought):
        extra = need["value"] - bought["value"]
        if extra <= bought["value"] * TOLERANCE:
            return True, full, kept  # rule 1
        amount, unit = _display(extra, plan["bucket"], plan["unit"])
        if parse_amount_to_float(amount) == 0:
            return True, full, kept  # too small to show is too small to buy
        text = _extra_text(plan["item"], amount, unit, bought_text)
        return False, text, {**kept, "reopened": True}  # rule 2
    if full == bought_text:
        return True, full, kept
    return False, _ticked_earlier_text(full, bought_text), {**kept, "reopened": True}


def _merge(content: str, planned, inventory_texts, today: date | None, wanted, label):
    old = parse_document(content)
    rows_meta = old.metadata.get("rows", {})
    same_day = today is not None and old.metadata.get("window_start") == today.isoformat()

    prior_gen, manual = {}, []
    for row in old.rows:
        if row.kind == "gen" and row.id not in old.issues:
            prior_gen[row.id] = row
        elif row.kind == "manual":
            manual.append(row)
        else:
            # A hand-edited generated row, or an unmarked line typed into the
            # note: keep the words and the tick as a manual row. The weekly
            # note raises here; the living list must never get stuck.
            manual.append(
                ShoppingRow("manual:" + uuid4().hex, "manual", row.text, row.completed, None)
            )

    result, snapshots = [], {}
    for plan in planned:
        prior = prior_gen.pop(plan["id"], None)
        snap = rows_meta.get(plan["id"], {}) if prior else {}
        completed, text, extra = _merge_row(plan, prior, snap)
        result.append(ShoppingRow(plan["id"], "gen", text, completed, plan["identity"]))
        snapshots[plan["id"]] = {
            "identity": plan["identity"],
            "text": text,
            "text_identity": _text_identity(text),
            "full_text": plan["text"],
            "amount": plan["amount"],
            **extra,
        }
    # Rule 3: a ticked row no longer needed stays, ticked, until the day rolls.
    for row in prior_gen.values():
        if row.completed and same_day:
            result.append(row)
            snapshots[row.id] = dict(rows_meta[row.id])

    # Rule 4: a manual row stays until ticked; ticked, it goes at the day roll.
    # Rule 5: fallback rows are exempt and follow _reconcile_fallbacks.
    manual = [
        r for r in manual if r.tag == FALLBACK_TAG or not r.completed or same_day
    ]
    staple_of = {
        r.id: rows_meta.get(r.id, {}).get("staple") for r in manual if r.tag == FALLBACK_TAG
    }
    if wanted is not None:
        manual, staple_of = _reconcile_fallbacks(manual, staple_of, wanted)
    for row in manual:
        result.append(row)
        snapshots[row.id] = {"identity": None, "text": row.text}
        if row.tag == FALLBACK_TAG:
            snapshots[row.id].update(tag=row.tag, staple=staple_of.get(row.id))

    metadata = {
        **old.metadata,
        "rows": snapshots,
        "window_start": today.isoformat() if today is not None else None,
    }
    from templates.shopping_list_template import generate_living_list_markdown

    return generate_living_list_markdown(
        label, result, _encode(metadata), inventory_texts
    )


def _inventory_texts(inventory_matches) -> list[str]:
    from lib.shopping_list_generator import shopping_sections

    dicts = [m for m in inventory_matches if isinstance(m, dict)]
    texts = [m for m in inventory_matches if not isinstance(m, dict)]
    if dicts:
        texts += shopping_sections(dicts)["inventory_matches"]
    if any(not isinstance(x, str) or "\n" in x for x in texts):
        raise ValueError("Inventory matches must be single-line text")
    return texts


def _wanted(fallback_items):
    if fallback_items is None:
        return None
    wanted = {}
    for f in fallback_items:
        key, text = (f.get("key"), f.get("text")) if isinstance(f, dict) else (None, None)
        if not isinstance(key, str) or not key or not _single_line(text):
            raise ValueError("Fallback items need a key and single-line text")
        wanted.setdefault(key, text)
    return wanted


def _write(planned, inventory_texts, today: date | None, wanted, label) -> ShoppingDocument:
    """One mutate_note per attempt; a tick that lands mid-rebuild gets one retry."""
    path = shopping_list_path(paths.shopping_lists_dir(), ROLLING)

    def transform(content):
        return _merge(content, planned, inventory_texts, today, wanted, label)

    for attempt in range(2):
        try:
            before = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            before = ""
        try:
            mutate_note(path, content_hash(before), transform, str(uuid4()))
            break
        except RevisionConflict:
            if attempt:
                raise
    return read_shopping_note(ROLLING)


def save_living_note(
    generated_lines: list[dict],
    inventory_matches: list,
    *,
    today: date,
    fallback_items: list | None,
) -> ShoppingDocument:
    """Rebuild Shopping Lists/Next 7 Days.md for the window starting `today`.

    ``generated_lines`` empty is a valid build (nothing to buy); the caller
    decides what a failed build means and must not call this for one.
    ``fallback_items`` is as for ``save_shopping_note``: None leaves the
    below-par staple rows exactly as they are.
    """
    if not isinstance(today, date):
        raise ValueError("today must be a date")
    return _write(
        _plan(generated_lines),
        _inventory_texts(inventory_matches),
        today,
        _wanted(fallback_items),
        _window_label(today),
    )


def create_empty_living_note() -> ShoppingDocument:
    """A living note with no rows and no ``window_start``, for a first manual add.

    It claims no rebuild: with ``window_start`` None the page still asks for
    one, and that rebuild treats the day as rolled (only ticked manual rows,
    of which there are none yet, would go).
    """
    from lib.today import today

    return _write([], [], None, None, _window_label(today()))
