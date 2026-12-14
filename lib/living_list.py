"""The living shopping list: ``Shopping Lists/Next 7 Days.md`` (list key ``rolling``).

It always covers today + 6 days and is rebuilt as plans change and days pass.
The merge below decides, on every rebuild, what happens to each existing row
and its tick (tick rules 1-5). No row is ever locked (the weekly note's
``conflict`` marker is never written here).

What is guaranteed:

- a grown need always reopens: a ticked row whose need is now larger than
  what was bought comes back unticked, showing the extra (rule 2);
- a rebuild is never stopped by the note itself: a hand-damaged note is
  salvaged, and the page still opens it;
- nothing unticked is removed by a failure: a failed build writes nothing,
  and a use that cannot be measured only forgets purchases (``ALL_USED``).

Stored state, beyond the weekly note's format: a top-level ``window_start``,
a top-level ``counted`` record (below) and, on each generated row's snapshot,

- ``amount``: the to-buy quantity at the last rebuild, ``{"value", "unit"}`` in
  the bucket's base unit, or None when the bucket has no computable amount;
- ``full_text``: the generated full-amount text at the last rebuild (the row's
  visible text may carry an "extra" or "ticked earlier" note instead);
- ``bought`` / ``bought_text``: what the user has already ticked for;
- ``reopened``: true while the row shows an extra amount after rule 2;
- ``used_up``: true while a row reopened at a day roll shows "ticked earlier"
  because the purchase could not be measured against what was cooked.

Fallback (below-par staple) rows may carry ``shortfall`` (the staple text the
row stands for, when the visible text differs), ``ticked_earlier`` and
``ticked_on`` (when a ticked staple's 7 days start; see ``_living_fallbacks``).

``counted`` remembers what each build counted: the needs (recipe demand,
before pantry) of every ledger cook and every markdown day with meals in the
window, and each cook's date, ISO week and whether it was made. "Made" is
``cook_history.food_was_made``: ``cooked_at`` set, a verdict given, or
servings in the freezer or the trash. Cooking a recipe through ``POST
/api/cook``, the connector's ``cook_recipe`` or the command bar's "I cooked
..." only spends inventory and does not mark any planned cook, so it does
not count. How use is decided, that much of a remembered purchase no longer
counting as bought:

- a recorded cook that today's build no longer counts, and that is gone
  from the ledger, never made and not yet due, was moved or cancelled, not
  eaten: on any rebuild, same day or roll, it leaves the record and uses
  nothing (unless that roll forgets every purchase, below). "Not yet due" means dated today or later, or undated in an ISO
  week that ends today or later, wherever its servings are placed. The
  caller reports which recorded cooks exist and their details now; the
  merge has no ledger access, and a cook it was told nothing about counts as
  existing. A cook recorded before these details were kept counts as past
  due;
- any other recorded cook that today's build no longer counts (it still
  exists and left the window, or it is gone and was made or past due) is
  used at the next roll; until then a same-day rebuild keeps it in the
  record, its details refreshed from the ledger while it exists;
- a recorded markdown day is used by its date, at the first roll after it,
  whatever its week's plan says by then;
- days that left without ever being in a recorded window (a gap of more
  than a week) are read from today's plan (``dropped_needs``, from the
  caller): the cooks they count that are not recorded and not counted
  today, and their markdown days;
- at a roll, no record (a note written before it existed, or a damaged note
  whose metadata is lost or malformed), a gap over 30 days or a failed
  gap lookup forget every remembered purchase (``ALL_USED``). A failed
  lookup of the recorded cooks does not: it leaves every dropped cook
  counted as existing, so each is used rather than cancelled. On a same-day
  rebuild a missing or malformed record only restarts the record from
  today's build: purchases are kept, and the meals it carried are dropped.

Known limits, each a way the list can be wrong:

- a meal eaten early, or on its own day, and then deleted without being
  marked made is treated as cancelled, so its purchase stays remembered and
  can hide a later need for the same ingredient. That includes a meal cooked
  through ``POST /api/cook``, ``cook_recipe`` or the command bar's "I cooked
  ...", then deleted; and, rarely, a meal marked made (cooked, judged,
  frozen or binned) and deleted before the rebuild that change triggers
  has run;
- servings can be frozen or binned from a cook that was only planned; such
  a cook then counts as made, so deleting it uses its purchase (the list
  may ask again);
- undoing a delete after the meal's date has passed restores a cook that no
  window counts again, so it is never used and its purchase stays
  remembered; undone before then, it is simply counted again;
- a cooked meal removed from a hand-written day that still has other meals
  is not counted as used: the day's record is replaced by its new contents;
- a scale changed while the cook is still counted is recorded at the new
  amount, so a scale lowered after cooking is used at the edited amount; one
  changed after the last rebuild before the cook leaves is used at the
  recorded (shopped-for) amount;
- a hand-written week re-entered as ledger cooks can be used twice, once as
  the recorded day and once as the cook;
- a meal that leaves the window and comes back is used twice;
- daily-use ingredients reopen daily, since each day's use is taken off what
  was bought;
- a tick toggled by editing the file directly (in Obsidian) between two
  rebuilds cannot be told apart from no change. An untick through the
  completion route clears the remembered purchase at once (see
  ``shopping_note.set_completed``); an untick typed into the file only
  reaches the merge as "unticked" at the next rebuild, and a tick removed and
  put back by hand in between is invisible.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
import json
import os
import re
import tempfile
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
from lib.note_mutation import content_hash, mutate_note, mutation_lock
from lib.safe_paths import ROLLING, shopping_list_path
from lib.shopping_note import (
    _CHECK,
    _MARKER,
    _METADATA,
    FALLBACK_TAG,
    ShoppingDocument,
    ShoppingRow,
    _decode,
    _encode,
    _id,
    _single_line,
    _text_identity,
    covered_staples,
    generated_identity,
    parse_document,
    read_shopping_note,
)

class _AllUsed:
    """The ``dropped_needs`` value for "the day rolled and its use is unknown"."""

    def __repr__(self):
        return "ALL_USED"


#: Pass as ``dropped_needs`` when the day rolled but what the dates that left
#: needed could not be computed: every remembered purchase is forgotten.
ALL_USED = _AllUsed()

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


def _bought_text(value: float, plan: dict) -> str:
    """A remembered purchase as row text, once the user's own words no longer fit."""
    amount, unit = _display(value, plan["bucket"], plan["unit"])
    return format_ingredient({"amount": amount, "unit": unit, "item": plan["item"]})


def _merge_row(plan: dict, prior: ShoppingRow | None, snap: dict, dropped=None):
    """(completed, visible text, extra snapshot keys) for one generated row.

    ``dropped`` is given only on the rebuild that rolls the day: what the dates
    that left the window needed of this row (``{"value", "unit"}``; a None
    value means "needed, amount unknown"), or ``ALL_USED`` when that cannot
    be known, which forgets the purchase.
    """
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
    used_up = bool(snap.get("used_up")) and not prior.completed
    if dropped is ALL_USED:
        if bought is not None:
            return False, full, {}  # forgotten: a fresh row at the full amount
        used_up = True  # an uncomputable tick can no longer be trusted
    elif dropped is not None:
        if _comparable(bought, dropped):
            if dropped["value"] > 0:
                left = bought["value"] - dropped["value"]
                if left <= bought["value"] * TOLERANCE:
                    return False, full, {}  # all of it was used: a fresh row
                bought = {"value": left, "unit": bought["unit"]}
                bought_text = _bought_text(left, plan)
        elif dropped.get("value") is None or dropped["value"] > 0:
            used_up = True  # something was used, and how much cannot be told
    if used_up:
        return (
            False,
            _ticked_earlier_text(full, bought_text),
            {"bought_text": bought_text, "reopened": True, "used_up": True},
        )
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


# --- What each build counted ---------------------------------------------------
#
# The note's top-level ``counted`` key records what the last build counted:
# ``{"cooks": {cook id: needs}, "days": {ISO date: needs}, "meta": {cook id:
# {"date", "week", "cooked"}}}``, one entry per ledger cook counted and per
# markdown day with meals; ``meta`` is each cook's date (None if undated), ISO
# week and whether it was cooked, at that build. Stored, each row identity is
# written once in a sorted ``ids`` table, each need is ``[index, value, base
# unit]`` (value rounded to 4 places; value and unit null when the amount
# cannot be compared), sorted, and each cook's meta is ``[date, week, 0|1]``.
# A record written before ``meta`` existed has none: its cooks read as "date
# unknown, not cooked". In memory needs are the ``dropped_needs`` form,
# ``{identity: {"value", "unit"}}``.

_RECORD_KEY = "counted"
_GROUPS = ("cooks", "days")


def _sum_needs(parts) -> dict:
    out: dict[str, dict] = {}
    for needs in parts:
        for identity, entry in needs.items():
            prior = out.get(identity)
            if prior is None:
                out[identity] = dict(entry)
            elif _comparable(prior, entry):
                out[identity] = {"value": prior["value"] + entry["value"], "unit": prior["unit"]}
            else:
                out[identity] = {"value": None, "unit": None}
    return out


def record_from_contributions(contributions) -> dict:
    """The ``counted`` record of a build, from the generator's ``contributions``."""
    contributions = contributions or {}
    record = {
        group: {str(key): dropped_needs_for_lines(lines)
                for key, lines in contributions.get(group, {}).items()}
        for group in _GROUPS
    }
    record["meta"] = {
        str(key): {"date": m.get("date"), "week": m.get("week"), "cooked": bool(m.get("cooked"))}
        for key, m in contributions.get("meta", {}).items()
    }
    return record


def _encode_record(record: dict) -> dict:
    ids = sorted({i for group in _GROUPS for n in record[group].values() for i in n})
    at = {identity: n for n, identity in enumerate(ids)}

    def needs(n):
        return sorted([at[i], None, None] if e["value"] is None
                      else [at[i], round(e["value"], 4), e["unit"]] for i, e in n.items())

    return {"ids": ids, **{group: {key: needs(n) for key, n in record[group].items()}
                           for group in _GROUPS},
            "meta": {key: [m["date"], m["week"], int(m["cooked"])]
                     for key, m in record.get("meta", {}).items()}}


def _decode_meta(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out = {}
    for key, entry in raw.items():
        if not (isinstance(entry, list) and len(entry) == 3
                and (entry[0] is None or isinstance(entry[0], str))
                and isinstance(entry[1], str) and entry[2] in (0, 1)
                and not isinstance(entry[2], bool)):
            return None
        out[key] = {"date": entry[0], "week": entry[1], "cooked": bool(entry[2])}
    return out


def _decode_record(raw) -> dict | None:
    """The stored record in memory form, or None when absent or unreadable."""
    if not isinstance(raw, dict) or set(raw) not in (
        {"ids", "cooks", "days"}, {"ids", "cooks", "days", "meta"}
    ):
        return None
    ids = raw["ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return None
    out = {}
    for group in _GROUPS:
        entries = raw[group]
        if not isinstance(entries, dict):
            return None
        out[group] = {}
        for key, needs in entries.items():
            if not isinstance(needs, list):
                return None
            decoded = {}
            for entry in needs:
                if not (isinstance(entry, list) and len(entry) == 3
                        and isinstance(entry[0], int) and not isinstance(entry[0], bool)
                        and 0 <= entry[0] < len(ids)):
                    return None
                index, value, unit = entry
                if value is None and unit is None:
                    decoded[ids[index]] = {"value": None, "unit": None}
                elif (isinstance(value, (int, float)) and not isinstance(value, bool)
                      and isinstance(unit, str)):
                    decoded[ids[index]] = {"value": float(value), "unit": unit}
                else:
                    return None
            out[group][key] = decoded
    meta = _decode_meta(raw.get("meta", {}))
    if meta is None:
        return None
    out["meta"] = meta
    return out


def _valid_record(record) -> bool:
    if not isinstance(record, dict) or set(record) not in (
        {"cooks", "days"}, {"cooks", "days", "meta"}
    ):
        return False
    for group in _GROUPS:
        if not isinstance(record[group], dict):
            return False
        for needs in record[group].values():
            if not isinstance(needs, dict) or any(
                not isinstance(v, dict) or set(v) != {"value", "unit"} for v in needs.values()
            ):
                return False
    meta = record.get("meta", {})
    return isinstance(meta, dict) and all(
        isinstance(m, dict) and set(m) == {"date", "week", "cooked"}
        and (m["date"] is None or isinstance(m["date"], str))
        and isinstance(m["week"], str) and isinstance(m["cooked"], bool)
        for m in meta.values()
    )


def _not_yet_due(meta: dict, today: date) -> bool:
    """A cook dated today or later, or undated in a week that has not ended."""
    try:
        if meta["date"]:
            return date.fromisoformat(meta["date"]) >= today
        year, week = meta["week"].split("-W")
        return date.fromisocalendar(int(year), int(week), 7) >= today
    except (TypeError, ValueError, KeyError):
        return False  # unreadable: the past-due branch, used


def _cancelled(meta: dict | None, today: date) -> bool:
    """A gone cook that was never made and is not yet due: moved or cancelled.

    The planner moves a meal across weeks as delete + create. A gone cook
    recorded as made, past due, or recorded without details (before they were
    kept) is not cancelled: it counts as used.
    """
    return meta is not None and not meta["cooked"] and _not_yet_due(meta, today)


def _roll_record(stored, counted, today: date, rolled: bool, forget: bool, ledger=None):
    """``(stored needs used at this rebuild, the record to write)``.

    ``ledger`` is what the caller found for the recorded cooks: ``{id:
    details}`` for one that exists (its date, week and whether it was made,
    now), ``{id: None}`` for one that is gone; an id missing from it counts
    as existing, with its recorded details.

    A recorded cook today's build no longer counts is cancelled when it is
    gone, never made and not yet due by its last recorded details
    (``_cancelled``): it leaves the record and uses nothing, on any rebuild.
    Any other such cook is used at a roll; on a same-day rebuild it stays in
    the record, its details refreshed from the ledger while it exists, to be
    used at the next roll. Recorded markdown days are used by date: at a roll
    every one before today; one from today on that today's build has no meals
    for is kept. The new record is today's build plus what is kept; when the
    purchases are forgotten it is today's build alone.
    """
    ledger = ledger or {}
    today_iso = today.isoformat()
    used = []
    record = {"cooks": dict(counted["cooks"]), "days": dict(counted["days"]),
              "meta": dict(counted.get("meta", {}))}
    if stored is None or forget:
        return used, record
    for key, needs in stored["cooks"].items():
        if key in record["cooks"]:
            continue
        recorded = stored.get("meta", {}).get(key)
        if key in ledger and ledger[key] is None and _cancelled(recorded, today):
            continue
        if rolled:
            used.append(needs)
        else:
            record["cooks"][key] = needs
            details = ledger.get(key) or recorded
            if details is not None:
                record["meta"][key] = details
    for key, needs in stored["days"].items():
        if key < today_iso:
            if rolled:
                used.append(needs)
        elif key not in record["days"]:
            record["days"][key] = needs
    return used, record


def stored_counted_cook_ids():
    """The cook ids in the living note's stored record, or None without one.

    Read with the merge's tolerant reader; the merge checks the stored start
    again under the note lock (``dropped_for``).
    """
    path = shopping_list_path(paths.shopping_lists_dir(), ROLLING)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    record = _decode_record(_read_prior(raw.decode("utf-8", "replace")).metadata.get(_RECORD_KEY))
    return None if record is None else set(record["cooks"])


# --- Reading a damaged living note ---------------------------------------------

_CHECKBOXISH = re.compile(r"^\s*[-*+] \[(.)\](?: (.*))?$")
_BULLET = re.compile(r"^\s*[-*+] (.*)$")
_COMMENT = re.compile(r"<!--.*?-->")
_FRAGMENT = re.compile(r"kitchenos-(?:item|shopping-v3):\S*|<!-+|-+->")
_PURCHASE = "## Need to purchase"


def _clean(text: str) -> str:
    """Visible row text with no comment, marker fragment or comment delimiter.

    A broken marker left in a row's text would be written back next to a new
    marker, and the strict parser refuses that line forever.
    """
    text = _FRAGMENT.sub(" ", _COMMENT.sub(" ", text))
    return " ".join(text.split())


def _salvage(content: str) -> ShoppingDocument:
    """Read a living note the strict parser refuses, keeping every visible row.

    A row keeps its own identity only when the strict parser would trust it
    (a plain checkbox, a unique id, a matching snapshot). Anything else keeps
    its visible text, and its tick when it has a plain [x], as a manual row:
    a duplicated line, an indented row, a custom task status, a row whose
    snapshot is missing or edited. Plain bullets count as rows only under
    "Need to purchase" (or when the note has no sections at all); the other
    sections are regenerated. The previous bytes stay in the note journal.
    """
    metadata = {}
    for match in _METADATA.finditer(content):
        try:
            decoded = _decode(match[1])
        except (ValueError, UnicodeError, TypeError):
            continue
        if isinstance(decoded, dict) and isinstance(decoded.get("rows"), dict):
            metadata = decoded
            break
    snaps = metadata.get("rows", {})
    has_sections = any(l.startswith("## ") for l in content.splitlines())
    rows, seen, section = [], set(), None
    for line in content.splitlines():
        if line.strip().startswith("#"):
            section = line.strip()
            continue
        check = _CHECKBOXISH.match(line)
        bullet = _BULLET.match(line)
        if check:
            raw, completed = check[2] or "", check[1] in "xX"
        elif "kitchenos-item:" in line:
            raw, completed = (bullet[1] if bullet else line), False
        elif bullet and (section == _PURCHASE or not has_sections):
            raw, completed = bullet[1], False
        else:
            continue
        text = _clean(raw)
        if not _single_line(text):
            continue
        marker = _MARKER.search(raw) if raw.count("kitchenos-item:") == 1 else None
        ident = marker[1] if marker else ""
        snap = snaps.get(ident)
        trusted, identity, tag = False, None, None
        if (
            _CHECK.fullmatch(line)
            and ident
            and ident not in seen
            and isinstance(snap, dict)
            and "conflict" not in snap
        ):
            if ident.startswith("gen:"):
                identity = snap.get("identity")
                trusted = (
                    isinstance(identity, str)
                    and _id(identity) == ident
                    and text == snap.get("text")
                    and _text_identity(text) == snap.get("text_identity")
                )
            else:
                tag = snap.get("tag")
                trusted = tag in (None, FALLBACK_TAG)
        if trusted:
            seen.add(ident)
            kind = ident.split(":", 1)[0]
            rows.append(ShoppingRow(ident, kind, text, completed, identity, tag))
        else:
            rows.append(
                ShoppingRow("manual:" + uuid4().hex, "manual", text, completed, None)
            )
    return ShoppingDocument(rows, content_hash(content), metadata, {})


def _read_prior(content: str) -> ShoppingDocument:
    try:
        return parse_document(content)
    except RevisionConflict:
        return _salvage(content)


def stored_window_start():
    """The living note's stored ``window_start`` as written, or None.

    Read with the same tolerant reader the merge uses, so a note the strict
    parser refuses still reports the day it was built for. The value is not
    validated: an unparseable one is the caller's "day rolled, use unknown".
    """
    path = shopping_list_path(paths.shopping_lists_dir(), ROLLING)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    return _read_prior(raw.decode("utf-8", "replace")).metadata.get("window_start")


def _set_aside_undecodable(path) -> None:
    """A note that is not UTF-8 cannot be journaled; keep its bytes beside it.

    The raw bytes go to a hidden ``.Next 7 Days.md.<time>.undecodable`` file
    and the note becomes their lossy decoding, which the merge then salvages.
    """
    with mutation_lock(path):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return
        try:
            raw.decode("utf-8")
            return
        except UnicodeDecodeError:
            pass
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
        side = path.parent / f".{path.name}.{stamp}-{uuid4().hex[:8]}.undecodable"
        with open(side, "xb") as handle:  # exclusive: never overwrites a side file
            handle.write(raw)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="." + path.name + ".", suffix=".tmp", dir=path.parent, delete=False
            ) as handle:
                temporary = handle.name
                handle.write(raw.decode("utf-8", "replace").encode("utf-8"))
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)


#: A ticked staple row is trusted this many days, then asked for again.
STAPLE_TICK_DAYS = 7


def _staple_tick_expired(ticked_on, today: date | None) -> bool:
    if today is None or not ticked_on:
        return False
    try:
        return (today - date.fromisoformat(ticked_on)).days >= STAPLE_TICK_DAYS
    except (TypeError, ValueError):
        return True  # an unreadable date cannot vouch for the tick


def _living_fallbacks(manual, staple_of, rows_meta, wanted, today=None, rolled=False,
                      forget=False, last_start=None, others=()):
    """``_reconcile_fallbacks`` for a list that never ends.

    Differences from the weekly rule, each so an old tick cannot hide a need:
    a ticked row goes once its staple is back at par (the next shortfall gets
    a fresh row); a ticked row whose shortfall text changed, larger or
    smaller, comes back unticked with "(ticked earlier for X)"; and a ticked
    row lives at most STAPLE_TICK_DAYS, counted from ``ticked_on``, because
    without a logged receipt the shortfall text never changes. At a day roll
    an expired tick, or any tick when the roll's use is unknown (``forget``),
    becomes a fresh unticked row for the current shortfall.

    ``ticked_on`` is stamped by the first rebuild that sees the tick: today on
    a same-day rebuild; on a day roll, the previous ``window_start``
    (``last_start``), the earliest day the tick can have been made since the
    last rebuild. Counting from it can only ask again early, never late. A
    tick saved before this field existed is stamped the same way, and a tick
    already STAPLE_TICK_DAYS old when first seen expires at that roll.

    A staple that a non-fallback row (``others`` are the generated rows, plus
    the manual ones) already names gets no new fallback row, and an unchecked
    fallback row for it is dropped; a ticked one is left to the rules above.

    Returns ``(rows, staple_of, extra snapshot keys by row id)``.
    """
    covered = covered_staples(wanted, [*others, *manual])
    kept, seen, extra = [], set(), {}
    for row in manual:
        if row.tag != FALLBACK_TAG:
            kept.append(row)
            continue
        key = staple_of.get(row.id)
        snap = rows_meta.get(row.id, {})
        shortfall = snap.get("shortfall") or row.text
        if key not in wanted:
            continue  # back at par or no longer a staple, ticked or not
        if key in covered and not row.completed:
            continue  # a plain row names it now
        if key in seen:
            if row.completed:
                kept.append(row)  # as the weekly rule: a ticked duplicate stays
            continue
        seen.add(key)
        now = wanted[key]
        if row.completed and now == shortfall:
            first_seen = last_start if rolled else (today.isoformat() if today else None)
            stamp = snap.get("ticked_on") or first_seen
            if rolled and (forget or _staple_tick_expired(stamp, today)):
                kept.append(replace(row, text=now, completed=False))
            else:
                kept.append(replace(row, text=now))
                if stamp:
                    extra[row.id] = {"ticked_on": stamp}
        elif row.completed:
            text = _ticked_earlier_text(now, shortfall)
            kept.append(replace(row, text=text, completed=False))
            extra[row.id] = {"shortfall": now, "ticked_earlier": shortfall}
        elif snap.get("ticked_earlier") and now == shortfall:
            kept.append(row)
            extra[row.id] = {"shortfall": now, "ticked_earlier": snap["ticked_earlier"]}
        else:
            kept.append(replace(row, text=now))
    for key, text in wanted.items():
        if key not in seen and key not in covered:
            row = ShoppingRow(
                "manual:" + uuid4().hex, "manual", text, False, None, FALLBACK_TAG
            )
            kept.append(row)
            staple_of[row.id] = key
    return kept, staple_of, extra


def _merge(
    content: str, planned, inventory_texts, today: date | None, wanted, label,
    counted=None,
    dropped_needs=None,
    dropped_for=None,
    recorded_cooks=None,
):
    old = _read_prior(content)
    rows_meta = old.metadata.get("rows", {})
    # The day rolled only when the note says which day it was built for and
    # that day is not today. A note with no known window (a first manual add,
    # damaged metadata) removes nothing: keeping a ticked row one more day
    # never hides a need.
    window_start = old.metadata.get("window_start")
    rolled = (
        today is not None
        and isinstance(window_start, str)
        and window_start != today.isoformat()
    )
    same_day = not rolled
    # At a roll the use is the stored record's (read here, under the note
    # lock) plus the gap-day needs the caller computed for the start seen
    # here. Anything else (no record, no build record for today, gap needs
    # missing or for another start after a racing rebuild, ALL_USED) forgets.
    stored = _decode_record(old.metadata.get(_RECORD_KEY))
    if rolled and (
        not isinstance(dropped_needs, dict) or dropped_for != window_start
        or stored is None or counted is None
    ):
        dropped_needs = ALL_USED
    record = None
    if counted is not None:
        used, record = _roll_record(stored, counted, today, rolled,
                                    forget=rolled and dropped_needs is ALL_USED,
                                    ledger=recorded_cooks)
        if rolled and dropped_needs is not ALL_USED:
            dropped_needs = _sum_needs([*used, dropped_needs])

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
            text = _clean(row.text)
            if _single_line(text):
                manual.append(
                    ShoppingRow("manual:" + uuid4().hex, "manual", text, row.completed, None)
                )

    result, snapshots = [], {}
    for plan in planned:
        prior = prior_gen.pop(plan["id"], None)
        snap = rows_meta.get(plan["id"], {}) if prior else {}
        if not rolled:
            dropped = None
        elif dropped_needs is ALL_USED:
            dropped = ALL_USED
        else:
            dropped = dropped_needs.get(plan["identity"])
        completed, text, extra = _merge_row(plan, prior, snap, dropped)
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
    # Rule 5: fallback rows are exempt and follow _living_fallbacks.
    manual = [
        r for r in manual if r.tag == FALLBACK_TAG or not r.completed or same_day
    ]
    staple_of = {
        r.id: rows_meta.get(r.id, {}).get("staple") for r in manual if r.tag == FALLBACK_TAG
    }
    if wanted is not None:
        manual, staple_of, fallback_extra = _living_fallbacks(
            manual, staple_of, rows_meta, wanted, today=today, rolled=rolled,
            forget=rolled and dropped_needs is ALL_USED,
            last_start=window_start if rolled else None, others=result,
        )
    else:  # pantry unavailable: fallback rows stay exactly as they are
        fallback_extra = {
            r.id: {
                k: rows_meta[r.id][k]
                for k in ("shortfall", "ticked_earlier", "ticked_on")
                if k in rows_meta.get(r.id, {})
            }
            for r in manual
            if r.tag == FALLBACK_TAG
        }
    for row in manual:
        result.append(row)
        snapshots[row.id] = {"identity": None, "text": row.text}
        if row.tag == FALLBACK_TAG:
            snapshots[row.id].update(
                tag=row.tag, staple=staple_of.get(row.id), **fallback_extra.get(row.id, {})
            )

    metadata = {
        **{k: v for k, v in old.metadata.items() if k != _RECORD_KEY},
        "rows": snapshots,
        "window_start": today.isoformat() if today is not None else None,
    }
    if record is not None:
        metadata[_RECORD_KEY] = _encode_record(record)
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


def _write(
    planned, inventory_texts, today: date | None, wanted, label, *,
    only_if_missing=False, counted=None, dropped_needs=None, dropped_for=None,
    recorded_cooks=None,
) -> ShoppingDocument:
    """One mutate_note per attempt; a tick that lands mid-rebuild gets one retry.

    The merge runs under the note lock first: a result byte-identical to the
    note writes nothing and adds no journal row (the plan-change trigger
    rebuilds often). ``only_if_missing`` leaves a note that already has
    content exactly as it is (a first manual add racing a first rebuild must
    not wipe the rebuild).
    """
    path = shopping_list_path(paths.shopping_lists_dir(), ROLLING)
    _set_aside_undecodable(path)

    def transform(content):
        if only_if_missing and content.strip():
            return content
        return _merge(
            content, planned, inventory_texts, today, wanted, label,
            counted, dropped_needs, dropped_for, recorded_cooks,
        )

    for attempt in range(2):
        try:
            with mutation_lock(path):
                try:
                    before = path.read_bytes().decode("utf-8")
                except FileNotFoundError:
                    before = ""
                after = transform(before)
                if after == before:
                    break  # nothing changed: no write, no journal row
                mutate_note(
                    path,
                    content_hash(before),
                    lambda content: after if content == before else transform(content),
                    str(uuid4()),
                )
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
    counted: dict | None = None,
    dropped_needs: dict | _AllUsed | None = None,
    dropped_for: str | None = None,
    recorded_cooks: dict | None = None,
) -> ShoppingDocument:
    """Rebuild Shopping Lists/Next 7 Days.md for the window starting `today`.

    ``generated_lines`` empty is a valid build (nothing to buy); the caller
    decides what a failed build means and must not call this for one.
    ``fallback_items`` is as for ``save_shopping_note``: None leaves the
    below-par staple rows exactly as they are.

    ``counted`` is this build's record (``record_from_contributions``): what
    today's window counted, per ledger cook and per markdown day. It is stored
    in the note; None stores no record, so the next roll forgets.
    ``recorded_cooks`` is what the ledger says now about the recorded cooks
    (``{id: details}`` if it exists, ``{id: None}`` if gone; see
    ``_roll_record``); an id not in it counts as existing.

    At a roll (the stored ``window_start`` is not today) the use is the stored
    record's entries that left (``_roll_record``) plus ``dropped_needs``: the
    needs (see ``dropped_needs_for_lines``) of gap days that were in no
    stored window, computed for the stored start ``dropped_for`` (``{}`` when
    there are none). That much of a remembered purchase stops counting as
    bought, once per roll. ``ALL_USED``, None, needs for another start than
    the one under the note lock, or no stored record all forget every
    remembered purchase. ``dropped_needs`` is ignored on a day that did not
    roll.
    """
    if not isinstance(today, date):
        raise ValueError("today must be a date")
    if dropped_needs is not None and dropped_needs is not ALL_USED and (
        not isinstance(dropped_needs, dict)
        or any(
            not isinstance(v, dict) or set(v) != {"value", "unit"}
            for v in dropped_needs.values()
        )
    ):
        raise ValueError("dropped_needs maps an identity to {value, unit}")
    if counted is not None and not _valid_record(counted):
        raise ValueError("counted is {cooks: {id: needs}, days: {date: needs}}")
    if counted is not None:
        counted = {g: {str(k): v for k, v in counted.get(g, {}).items()}
                   for g in ("cooks", "days", "meta")}
    return _write(
        _plan(generated_lines),
        _inventory_texts(inventory_matches),
        today,
        _wanted(fallback_items),
        _window_label(today),
        counted=counted,
        dropped_needs=dropped_needs,
        dropped_for=dropped_for,
        recorded_cooks={str(k): v for k, v in (recorded_cooks or {}).items()},
    )


def dropped_needs_for_lines(lines: list[dict]) -> dict:
    """``dropped_needs`` from generator lines for the dates that left the window.

    Each line's ``needed`` amount (recipe demand, before pantry) in its
    bucket's base unit; ``{"value": None, "unit": None}`` when it was needed
    but has no amount that can be compared.
    """
    out: dict[str, dict] = {}
    for line in lines:
        identity = generated_identity(line)
        bucket = json.loads(identity)[1]
        need = _quantity(line.get("needed") or line.get("to_buy"), bucket)
        entry = need or {"value": None, "unit": None}
        prior = out.get(identity)
        if prior is None:
            out[identity] = entry
        elif _comparable(prior, entry):
            out[identity] = {"value": prior["value"] + entry["value"], "unit": prior["unit"]}
        else:
            out[identity] = {"value": None, "unit": None}
    return out


def create_empty_living_note() -> ShoppingDocument:
    """A living note with no rows and no ``window_start``, for a first manual add.

    It claims no rebuild: with ``window_start`` None the page still sees the
    note as stale and asks for one. That rebuild does not treat the day as
    rolled, so a manual row added and ticked today stays until the real
    next day.
    """
    from lib.today import today

    return _write([], [], None, None, _window_label(today()), only_if_missing=True)
