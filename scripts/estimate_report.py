#!/usr/bin/env python3
"""Read-only report: how many recipes and planned meals have a usable estimate.

    .venv/bin/python scripts/estimate_report.py                  # stored values
    .venv/bin/python scripts/estimate_report.py --recompute      # what a backfill would give
    .venv/bin/python scripts/estimate_report.py --since 2026-11-01

Writes nothing: ``--recompute`` runs the engine in memory (offline, no model)
and labels the result without touching any recipe file.
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402
load_dotenv()

from backfill_nutrition import extract_ingredients  # noqa: E402
from lib import inventory_db, nutrition_quality, nutrition_store, paths  # noqa: E402
from lib.nutrition_engine import calculate_recipe_nutrition  # noqa: E402
from lib.recipe_parser import parse_recipe_file  # noqa: E402


def recipe_view(path, recompute: bool) -> dict:
    """The index-shaped dict ``estimate_label`` reads, stored or recomputed."""
    parsed = parse_recipe_file(path.read_text(encoding="utf-8"))
    fm = parsed["frontmatter"]
    view = {k: fm.get(k) for k in (
        "nutrition_calories", "nutrition_protein", "nutrition_coverage",
        "nutrition_gaps", "nutrition_serving_g", "servings", "servings_inferred")}
    view["servings"] = view["servings"] or None      # as recipe_index reads it
    if recompute:
        ingredients = extract_ingredients(parsed["body"])
        result = calculate_recipe_nutrition(
            ingredients, fm.get("servings"), offline=True,
            resolution_provider="none") if ingredients else None
        fresh = nutrition_store.fields(result) if result else {}
        for k in ("nutrition_calories", "nutrition_protein", "nutrition_coverage",
                  "nutrition_gaps", "nutrition_serving_g"):
            view[k] = fresh.get(k)
    return view


def report(recipes_dir, since: str, recompute: bool, out=print) -> dict:
    labels, reasons, by_name = Counter(), Counter(), {}
    for path in sorted(recipes_dir.glob("*.md")):
        try:
            label, why = nutrition_quality.estimate_label(recipe_view(path, recompute))
        except Exception:
            label, why = "none", ["unreadable"]
        labels[label] += 1
        reasons.update(why[:1])
        by_name[path.stem] = (label, why)

    conn = inventory_db.read_conn()
    rows = conn.execute(
        "SELECT p.date, p.meal, c.recipe FROM placements p JOIN cooks c ON c.id = p.cook_id"
        " WHERE p.destination = 'slot' AND p.date >= ? ORDER BY p.date", (since,)).fetchall()
    placed = Counter(by_name.get(r["recipe"], ("none", ["missing"]))[0] for r in rows)
    days = {}
    for r in rows:
        days.setdefault(r["date"], []).append(by_name.get(r["recipe"], ("none",))[0])
    days_with_number = sum(1 for v in days.values() if any(l != "none" for l in v))

    total = sum(labels.values())
    out(f"{'RECOMPUTED (in memory)' if recompute else 'STORED'} — {total} recipes")
    for label in ("solid", "rough", "none"):
        out(f"  {label:6} {labels[label]:4}  ({labels[label] / max(total, 1):.0%})")
    out("  first reason: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common()))
    out(f"Placed meals since {since}: {len(rows)} — "
        + ", ".join(f"{placed[l]} {l}" for l in ("solid", "rough", "none")))
    out(f"Planned days with a number: {days_with_number} of {len(days)}")
    return {"labels": dict(labels), "placed": dict(placed),
            "days": len(days), "days_with_number": days_with_number}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="2026-11-01")
    parser.add_argument("--recompute", action="store_true")
    args = parser.parse_args(argv)
    report(paths.recipes_dir(), args.since, args.recompute)
    return 0


if __name__ == "__main__":
    sys.exit(main())
