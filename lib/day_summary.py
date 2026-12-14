"""One day of the plan: calories, protein, carbs and fat against the whole-day targets.

``for_dates`` is the one source (Track T). For any list of dates it returns one
Day record per date: whole-number totals (rounded once, half up), the user's
whole-day targets (None when not set — never invented), the two flags, whether a
rough estimate was counted, how many of the four meals are planned, and which
recipes were not counted and why. Every surface — the planner row, the week note,
the connector, and (from T2/T3) every other page — prints these records and adds
nothing of its own. Pure reads: no model call, no write.
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Optional

from lib import macro_targets, nutrition_quality, serving_ledger

logger = logging.getLogger(__name__)

SLOTS = ("breakfast", "lunch", "snack", "dinner")


# ---------------------------------------------------------------------------
# The one source (Track T). Every surface that shows a day's calories, protein,
# carbs and fat prints a Day record from for_dates; none adds or rounds its own.
# Pure reads: no model call, no write, and bad data never raises out of it.

MACROS = ("calories", "protein", "carbs", "fat")
MAIN_MEALS = ("breakfast", "lunch", "dinner")
PROTEIN_LOW_RATIO = 0.9
CALORIES_OVER_RATIO = 1.1
UNITS = {"calories": "kcal", "protein": "g protein", "carbs": "g carbs", "fat": "g fat"}
_WEEK_ID = re.compile(r"^\d{4}-W\d{2}$")
#: What bad data or I/O raises while one week is read. A KeyError or TypeError
#: is a bug in this module and is let out, not hidden as "unreadable".
_UNREADABLE = (OSError, ValueError, sqlite3.Error)


def round_half_up(value: float) -> int:
    """Whole number, halves up (2.5 -> 3, not banker's 2). The only rounding step.

    Float noise is removed first (0.7 x 45 is 31.499999999999996, not 31.5) by
    rounding to 9 places: far below any real macro, far above float error.
    """
    if not math.isfinite(value):
        raise ValueError(f"not a finite number: {value!r}")
    return int(Decimal(str(round(value, 9))).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def week_dates(week: str) -> list[date]:
    """The seven dates of ISO ``week`` (``YYYY-Www``), Monday first. ValueError if not a week."""
    if not isinstance(week, str) or not _WEEK_ID.match(week):
        raise ValueError(f"invalid week (expected YYYY-Www): {week!r}")
    try:
        first = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
        return [first + timedelta(days=i) for i in range(7)]
    except OverflowError as exc:  # 9999-W52: the week runs past the calendar
        raise ValueError(f"invalid week (out of range): {week!r}") from exc


def _week_id(d: date) -> str:
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"


def _acc() -> dict:
    return {"sums": {k: 0.0 for k in MACROS}, "slots": set(), "rough": [], "excluded": {}}


def _check_finite(acc: dict) -> dict:
    """An absurd servings value can sum to infinity; that week is unreadable."""
    if not all(math.isfinite(v) for v in acc["sums"].values()):
        raise ValueError("non-finite macro total")
    return acc


def _label(name: str, recipes_dir: Path, cache: dict) -> tuple:
    """``(label, reason codes, macros)`` for a recipe, through the one label rule."""
    if name not in cache:
        macros = serving_ledger.recipe_macros(name, recipes_dir)
        label, codes = nutrition_quality.label_macros(macros)
        cache[name] = (label, codes, macros)
    return cache[name]


def _ledger_days(week: str, wanted: set, recipes_dir: Path, cache: dict) -> dict:
    """A ledger-owned week: ``serving_ledger.day_totals``, unchanged. Reason codes
    for what it left out come from the same label rule it applied."""
    out = {}
    for iso, row in serving_ledger.day_totals(week, recipes_dir).items():
        if iso not in wanted:
            continue
        acc = _acc()
        acc["sums"] = {k: float(row[k]) for k in MACROS}
        acc["slots"] = set(row.get("slots") or [])
        acc["rough"] = [r["recipe"] for r in row.get("rough") or []]
        acc["excluded"] = {name: _label(name, recipes_dir, cache)[1]
                           for name in row.get("excluded") or []}
        out[iso] = _check_finite(acc)
    return out


def _markdown_days(week: str, wanted: set, vault_path: Path, recipes_dir: Path,
                   cache: dict, *, drop_leftover_lines: bool = False,
                   placed: Optional[Counter] = None) -> dict:
    """A markdown week: every entry in every slot, bundles flattened,
    per-serving macros x the entry's servings, same label rule as the ledger.

    ``drop_leftover_lines``: when the ledger part of the same week is counted
    too, a ``[[X]] (leftover xN)`` line is ``week_view``'s rendering of a ledger
    placement the ledger part already counts, so it is skipped (the rule
    ``week_view.import_legacy_week`` uses for the same reason).

    ``placed``: how many ledger placements sit at each ``(date, slot, recipe)``
    of this week (only when the ledger part is counted too; recipe through
    ``_same_recipe``). A plain ``[[X]]`` recipe entry with the same date, slot
    and name is that placement written back as a link (the legacy grid save
    drops the ``(leftover`` marker), so ONE such line per placement is skipped
    and the placement's servings count; a further ``[[X]]`` line in the slot
    is a real extra serving and is counted. Judgment call: if the line says ``x2`` and
    the placement holds 1, the placement still wins, because the ledger is
    where servings are tracked. A ``[[Meal: P]]`` entry is never matched: it
    stands for the whole plate, and a placement is one member's cook.
    """
    from lib.meal_plan_parser import flatten_to_recipes, parse_meal_plan

    content = (vault_path / "Meal Plans" / f"{week}.md").read_text(encoding="utf-8")
    if drop_leftover_lines:
        content = "\n".join(line for line in content.splitlines()
                            if "(leftover" not in line)
    unmatched = Counter(placed)      # one markdown line per placement, at most
    out = {}
    for day in parse_meal_plan(content, int(week[:4]), int(week[6:]), all_entries=True):
        iso = day["date"].isoformat()
        if iso not in wanted:
            continue
        acc = _acc()
        for slot in SLOTS:
            kept = []
            for e in day[slot]:
                key = (iso, slot, _same_recipe(e.name))
                if e.kind == "recipe" and unmatched.get(key, 0) > 0:
                    unmatched[key] -= 1      # this line is that placement written back
                    continue
                kept.append(e)
            entries = flatten_to_recipes(kept, meals_dir=vault_path / "Meals")
            if entries:
                acc["slots"].add(slot)
            for entry in entries:
                label, codes, macros = _label(entry.name, recipes_dir, cache)
                if label == "none":
                    acc["excluded"].setdefault(entry.name, codes)
                    continue
                if label == "rough" and entry.name not in acc["rough"]:
                    acc["rough"].append(entry.name)
                for k in MACROS:
                    acc["sums"][k] += macros[k] * float(entry.servings)
        if acc["slots"]:
            out[iso] = _check_finite(acc)
    return out


def week_parts(week: str, plans_dir: Path) -> tuple[bool, bool]:
    """``(markdown, ledger)``: which parts of ISO ``week`` its day totals count.

    - the week has cooks of its own (``cooks.week`` is this week): the ledger
      only. Its markdown file is the ledger's generated view; reading it too
      would count every meal twice.
    - no cooks of its own, plan file exists: the markdown, plus the ledger
      when servings from other weeks' cooks are placed on its dates. That is
      the week the planner draws from markdown (``board.cooks`` is empty), so
      dropping its markdown meals because a leftover landed there would print
      a smaller day than the one on screen.
    - no cooks, no plan file: the ledger when it has placements there.
    - nothing: neither (not planned).

    "Its own cooks" is ``_has_own_cooks``: by ``cooks.week`` OR ``cooks.date``.

    This is deliberately not ``serving_ledger.week_owner`` (one owner per week,
    which the shopping list keeps): a day total has to add both halves.
    """
    if _has_own_cooks(week):
        return False, True
    has_plan = (Path(plans_dir) / f"{week}.md").exists()
    return has_plan, bool(serving_ledger.placements_for_week(week))


def _has_own_cooks(week: str) -> bool:
    """Whether any cook belongs to ``week``: its ``week`` column is this week, OR
    its ``date`` (ISO ``YYYY-MM-DD``, validated on write) falls inside it.

    The date matters because nothing checks that a cook's date lies in its
    week: a W51 cook dated Mon Dec 21 is drawn by ``week_view`` as a plain
    ``[[X]] xN`` anchor line in W52's file, so W52's markdown is a generated
    view and must not be read as a plan. One existence query.
    """
    from lib import inventory_db
    dates = [d.isoformat() for d in week_dates(week)]
    conn = inventory_db.connect()
    try:
        return conn.execute(
            "SELECT 1 FROM cooks WHERE week = ? OR date IN (?, ?, ?, ?, ?, ?, ?) LIMIT 1",
            (week, *dates)).fetchone() is not None
    finally:
        conn.close()


def _same_recipe(name: str) -> str:
    """The recipe identity a placement and a ``[[link]]`` are compared on:
    case-insensitive, surrounding whitespace ignored, nothing fuzzier."""
    return str(name).strip().casefold()


def _merge(into: dict, more: dict) -> dict:
    """Add one part's day to another's: raw sums (rounded later, once), slots
    as a set (a slot with a markdown entry and a placement counts once), each
    rough or left-out recipe named once, first appearance first."""
    for k in MACROS:
        into["sums"][k] += more["sums"][k]
    into["slots"] |= more["slots"]
    into["rough"] += [name for name in more["rough"] if name not in into["rough"]]
    for name, codes in more["excluded"].items():
        into["excluded"].setdefault(name, codes)
    return _check_finite(into)


def flags(totals: Optional[dict], targets: dict, slots) -> dict:
    """The two flags, on the rounded totals the user sees.

    ``protein_low``: protein target set, breakfast + lunch + dinner all planned,
    and total < 0.9 x target. ``calories_over``: calorie target set, day
    planned, and total > 1.1 x target. An incomplete or rough day still gets them.
    """
    planned = totals is not None
    protein, calories = targets.get("protein"), targets.get("calories")
    full = all(slot in slots for slot in MAIN_MEALS)
    return {
        "protein_low": bool(planned and protein and full
                            and totals["protein"] < PROTEIN_LOW_RATIO * protein),
        "calories_over": bool(planned and calories
                              and totals["calories"] > CALORIES_OVER_RATIO * calories),
    }


def day_text(day: dict) -> str:
    """The Day as one plain sentence, for the connector and the week note."""
    if day.get("error"):
        return "couldn't read this day's plan"
    if not day["planned"]:
        return ""
    parts = []
    for k in MACROS:
        total, target = day["totals"][k], day["targets"][k]
        parts.append(f"{total} / {target} {UNITS[k]}" if target is not None
                     else f"{total} {UNITS[k]}")
    if day["rough"]:
        parts[0] = "~" + parts[0]
    if day["flags"]["protein_low"]:
        parts.append("protein low")
    if day["flags"]["calories_over"]:
        parts.append("calories over")
    unset = [k for k in MACROS if day["targets"][k] is None]
    if unset:
        parts.append("no target set: " + ", ".join(unset))
    if day["meals_planned"] < day["meals_total"]:
        parts.append(f"{day['meals_planned']} of {day['meals_total']} meals planned")
    if day["rough_recipes"]:
        parts.append("rough: " + ", ".join(day["rough_recipes"]))
    parts += [f"not counted: {e['recipe']} ({e['why']})" for e in day["excluded"]]
    return " · ".join(parts)


def _day(iso: str, acc: Optional[dict], targets: dict, *, error: bool = False) -> dict:
    planned = acc is not None
    slots = acc["slots"] if planned else set()
    totals = {k: round_half_up(acc["sums"][k]) for k in MACROS} if planned else None
    excluded = [{"recipe": name, "reason": codes[0],
                 "why": nutrition_quality.reason_text(codes)}
                for name, codes in acc["excluded"].items()] if planned else []
    day = {
        "date": iso,
        "planned": planned,
        "totals": totals,
        "targets": dict(targets),
        "flags": flags(totals, targets, slots),
        "rough": bool(planned and acc["rough"]),
        "rough_recipes": list(acc["rough"]) if planned else [],
        "incomplete": bool(excluded),
        "excluded": excluded,
        "meals_planned": sum(1 for slot in SLOTS if slot in slots),
        "meals_total": len(SLOTS),
    }
    if error:
        day["error"] = "unreadable"
    day["text"] = day_text(day)
    return day


def for_dates(dates: list[date], vault_path: Path, recipes_dir: Path) -> dict:
    """``{"targets": {...}, "days": {"YYYY-MM-DD": Day}}`` for exactly these dates,
    in the order given, planned or not.

    ``week_parts`` says, per ISO week the dates touch, whether its plan file,
    its ledger placements (``serving_ledger.day_totals``) or both are counted;
    both parts are summed raw and rounded once. A week that cannot be read
    gives its days ``"error": "unreadable"`` and is logged; the other weeks are
    unaffected.
    """
    vault_path, recipes_dir = Path(vault_path), Path(recipes_dir)
    targets = macro_targets.read_targets(vault_path)
    by_week: dict[str, set] = {}
    for d in dates:
        by_week.setdefault(_week_id(d), set()).add(d.isoformat())

    cache: dict = {}
    accs: dict = {}
    broken: set = set()
    for week, wanted in by_week.items():
        try:
            markdown, ledger = week_parts(week, vault_path / "Meal Plans")
            placed: Counter = Counter()
            if markdown and ledger:
                placed = Counter((p["date"], p["meal"], _same_recipe(p["recipe"]))
                                 for p in serving_ledger.placements_for_week(week))
            week_accs = (_markdown_days(week, wanted, vault_path, recipes_dir, cache,
                                        drop_leftover_lines=ledger, placed=placed)
                         if markdown else {})
            if ledger:
                for iso, acc in _ledger_days(week, wanted, recipes_dir, cache).items():
                    week_accs[iso] = _merge(week_accs[iso], acc) if iso in week_accs else acc
            accs.update(week_accs)
        except _UNREADABLE:
            logger.exception("day_summary: could not read week %s", week)
            broken |= wanted

    days = {}
    for d in dates:
        iso = d.isoformat()
        days[iso] = _day(iso, None if iso in broken else accs.get(iso), targets,
                         error=iso in broken)
    return {"targets": dict(targets), "days": days}


def for_week(week: str, recipes_dir, vault_path=None) -> dict:
    """``for_dates`` for the seven days of ISO ``week``, Monday first."""
    from lib import paths
    return for_dates(week_dates(week), vault_path or paths.vault_root(), recipes_dir)
