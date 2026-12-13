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

from typing import Optional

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
