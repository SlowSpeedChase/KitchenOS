"""One day of the plan, in the terms the cook actually asked about.

"What am I eating, and what am I missing?" — answered from the placed servings:

- the estimate for what is planned (``~`` when any of it is rough);
- the target for **the slots that are planned**, not the whole day — a day with
  only dinner on it is compared to dinner's share (35% by default), so it no
  longer reads as 600 of 2300;
- how far short of that target the plan is;
- which slots have nothing planned;
- which recipes are rough and why, and which have no number at all.

Built from ``serving_ledger.day_totals`` rows so every surface — planner cell,
week note, print page, connector — says the same thing.
"""

from __future__ import annotations

import logging
import math
import re
import sqlite3
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Optional

from lib import macro_targets, nutrition_quality, serving_ledger

logger = logging.getLogger(__name__)

SLOTS = ("breakfast", "lunch", "snack", "dinner")


def day_summary(row: Optional[dict], targets, shares: dict) -> dict:
    """Summarise one ``day_totals`` row against the planned slots' targets.

    Args:
        row: a ``serving_ledger.day_totals`` value, or None for an empty day.
        targets: a ``NutritionData`` daily target, or None when none is set.
        shares: ``{slot: fraction}`` from ``macro_targets.load_slot_shares``.

    Returns ``{"calories", "protein", "rough": bool, "rough_recipes": [...],
    "excluded": [{recipe, reason}], "planned": [...], "unplanned": [...],
    "target": {...} | None, "short": {...} | None, "text": str}``.
    """
    row = row or {}
    planned = [s for s in SLOTS if s in set(row.get("slots") or [])]
    unplanned = [s for s in SLOTS if s not in planned]
    calories = round(row.get("calories") or 0)
    protein = round(row.get("protein") or 0)
    rough_recipes = list(row.get("rough") or [])
    why = row.get("excluded_reasons") or {}
    excluded = [{"recipe": n, "reason": why.get(n, "")} for n in row.get("excluded") or []]

    target = short = None
    if targets is not None and planned:
        share = sum(float(shares.get(s, 0)) for s in planned)
        target = {"calories": round(targets.calories * share),
                  "protein": round(targets.protein * share)}
        short = {"calories": max(0, target["calories"] - calories),
                 "protein": max(0, target["protein"] - protein)}

    summary = {
        "calories": calories, "protein": protein,
        "rough": bool(rough_recipes or excluded),
        "rough_recipes": rough_recipes, "excluded": excluded,
        "planned": planned, "unplanned": unplanned,
        "target": target, "short": short,
    }
    summary["text"] = text(summary)
    return summary


def headline(summary: dict) -> str:
    """``"~610 kcal · 45 g protein"`` — empty when nothing planned has a number."""
    if not summary["planned"] or not (summary["calories"] or summary["protein"]):
        return ""
    mark = "~" if summary["rough"] else ""
    return f"{mark}{summary['calories']} kcal · {summary['protein']} g protein"


def notes(summary: dict) -> list[str]:
    """Everything after the headline, one plain-word fact per item."""
    out = []
    target, short = summary["target"], summary["short"]
    if target and headline(summary):
        slots = " + ".join(summary["planned"])
        line = f"{slots} target {target['calories']} kcal · {target['protein']} g"
        gaps = [f"{short[k]} {unit}" for k, unit in
                (("calories", "kcal"), ("protein", "g protein")) if short[k]]
        out.append(line + (f" — short {', '.join(gaps)}" if gaps else " — on target"))
    for r in summary["rough_recipes"]:
        out.append(f"rough: {r['recipe']}" + (f" ({r['reason']})" if r.get("reason") else ""))
    for r in summary["excluded"]:
        out.append(f"not counted: {r['recipe']}" + (f" ({r['reason']})" if r.get("reason") else ""))
    if summary["planned"] and summary["unplanned"]:
        out.append("not planned: " + ", ".join(summary["unplanned"]))
    return out


def text(summary: dict) -> str:
    """The whole summary on one line, for the connector and plain-text notes."""
    return " · ".join(p for p in [headline(summary)] + notes(summary) if p)


def for_week(week: str, recipes_dir, vault_path=None) -> dict:
    """``{date: summary}`` for every day of ``week`` that has something placed."""
    from lib import macro_targets, paths, serving_ledger

    vault = vault_path or paths.vault_root()
    targets = macro_targets.load_macro_targets(vault)
    shares = macro_targets.load_slot_shares(vault).shares
    totals = serving_ledger.day_totals(week, recipes_dir)
    return {date: day_summary(row, targets, shares) for date, row in totals.items()}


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
                   cache: dict) -> dict:
    """A markdown-owned week: every entry in every slot, bundles flattened,
    per-serving macros x the entry's servings, same label rule as the ledger."""
    from lib.meal_plan_parser import flatten_to_recipes, parse_meal_plan

    content = (vault_path / "Meal Plans" / f"{week}.md").read_text(encoding="utf-8")
    out = {}
    for day in parse_meal_plan(content, int(week[:4]), int(week[6:]), all_entries=True):
        iso = day["date"].isoformat()
        if iso not in wanted:
            continue
        acc = _acc()
        for slot in SLOTS:
            entries = flatten_to_recipes(day[slot], meals_dir=vault_path / "Meals")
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

    Each ISO week the dates touch is classed by ``serving_ledger.week_owner``
    (the shopping list's rule): ledger-owned weeks come from
    ``serving_ledger.day_totals``, markdown-owned weeks from their plan file.
    A week that cannot be read gives its days ``"error": "unreadable"`` and is
    logged; the other weeks are unaffected.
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
            owner = serving_ledger.week_owner(week, vault_path / "Meal Plans")
            if owner == "ledger":
                accs.update(_ledger_days(week, wanted, recipes_dir, cache))
            elif owner == "links":
                accs.update(_markdown_days(week, wanted, vault_path, recipes_dir, cache))
        except _UNREADABLE:
            logger.exception("day_summary: could not read week %s", week)
            broken |= wanted

    days = {}
    for d in dates:
        iso = d.isoformat()
        days[iso] = _day(iso, None if iso in broken else accs.get(iso), targets,
                         error=iso in broken)
    return {"targets": dict(targets), "days": days}
