#!/usr/bin/env python3
"""Settle open ingredient lines across the vault, one cheap Claude call per recipe.

For each recipe the deterministic engine cannot fully settle, this asks Claude
to pick a USDA food and a gram weight for the open lines (and a serving count if
the recipe has none). Code checks every answer; what passes is saved to the
``ingredient_match`` table and is never asked about again. No calorie or macro
ever comes from the model. See ``lib/line_matcher.py``.

**Dry-run by default** — it counts what would be sent and calls nothing:

    .venv/bin/python scripts/match_recipes.py                    # preview
    .venv/bin/python scripts/match_recipes.py --show-prompts --limit 3
    .venv/bin/python scripts/match_recipes.py --apply            # calls Claude
    .venv/bin/python scripts/match_recipes.py --apply --recipe "Arayes"

Run it from the main checkout (it needs the real food store), then recompute:

    .venv/bin/python backfill_nutrition.py --force
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402
load_dotenv()

from backfill_nutrition import extract_ingredients, require_food_store  # noqa: E402
from lib import frontmatter, line_matcher, paths  # noqa: E402
from lib.backup import create_backup  # noqa: E402
from lib.recipe_parser import parse_recipe_file  # noqa: E402

_SERVINGS_KEYS = ("servings", "servings_inferred", "servings_needs_review")


def write_servings(filepath: Path, servings: int) -> None:
    """Record a model-suggested serving count, flagged as an estimate."""
    content = filepath.read_text(encoding="utf-8")
    new = frontmatter.apply(content, {"servings": servings,
                                      "servings_inferred": "true",
                                      "servings_needs_review": "true"},
                            _SERVINGS_KEYS, ())
    if new is not None and new != content:
        create_backup(filepath)
        filepath.write_text(new, encoding="utf-8")


def match_file(filepath: Path, *, apply: bool, ask=None,
               servings_to_file: bool = True) -> dict | None:
    """Run the matcher on one recipe file. None when it has no ingredients."""
    parsed = parse_recipe_file(filepath.read_text(encoding="utf-8"))
    ingredients = extract_ingredients(parsed["body"])
    if not ingredients:
        return None
    fm = parsed["frontmatter"]
    report = line_matcher.match_recipe(
        str(fm.get("title") or filepath.stem), ingredients, fm.get("servings"),
        ask=ask, dry_run=not apply)
    if apply and report["servings"] and servings_to_file:
        write_servings(filepath, report["servings"])
    return report


def run(recipes_dir: Path, *, apply: bool, limit=None, only=(), show_prompts=False,
        ask=None, out=print, servings_to_file: bool = True) -> dict:
    files = sorted(recipes_dir.glob("*.md"))
    if only:
        by_stem = {p.stem: p for p in files}
        missing = [n for n in only if n not in by_stem]
        if missing:
            raise SystemExit(f"--recipe: no such recipe(s): {', '.join(missing)}")
        files = [by_stem[n] for n in dict.fromkeys(only)]

    totals = {"recipes": 0, "calls": 0, "lines": 0, "accepted": 0,
              "rejected": 0, "servings": 0, "prompt_chars": 0}
    for filepath in files:
        if limit and totals["calls"] >= limit:
            break
        try:
            report = match_file(filepath, apply=apply, ask=ask,
                                servings_to_file=servings_to_file)
        except Exception as e:                      # one bad file never stops the run
            out(f"  {filepath.name}: ERROR {e}")
            continue
        if report is None:
            continue
        totals["recipes"] += 1
        if not report["prompt"]:
            continue                                # nothing open — no call needed
        totals["calls"] += 1
        totals["lines"] += report["sent"]
        totals["prompt_chars"] += len(report["prompt"])
        totals["accepted"] += report["accepted"]
        totals["rejected"] += len(report["rejected"])
        totals["servings"] += 1 if report["servings"] else 0
        if apply:
            out(f"  {filepath.stem}: {report['accepted']}/{report['sent']} lines saved"
                + (f", servings → {report['servings']}" if report["servings"] else ""))
            for why in report["rejected"]:
                out(f"      rejected — {why}")
        else:
            out(f"  {filepath.stem}: would ask about {report['sent']} line(s)")
            if show_prompts:
                out(report["prompt"])
    return totals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true",
                        help="call Claude and save accepted answers (default: preview)")
    parser.add_argument("--limit", type=int, help="stop after N recipes that need a call")
    parser.add_argument("--recipe", action="append", default=[], metavar="NAME",
                        help="only this recipe (filename stem); repeatable")
    parser.add_argument("--no-servings-write", action="store_true",
                        help="report suggested serving counts but leave recipe files alone")
    parser.add_argument("--show-prompts", action="store_true",
                        help="print each prompt in preview mode")
    args = parser.parse_args(argv)

    recipes_dir = paths.recipes_dir()
    print(f"Scanning: {recipes_dir}")
    require_food_store()
    if not args.apply:
        print("PREVIEW — no model is called and nothing is saved\n")

    t = run(recipes_dir, apply=args.apply, limit=args.limit, only=args.recipe,
            show_prompts=args.show_prompts,
            servings_to_file=not args.no_servings_write)
    print(f"\n{t['recipes']} recipes read; {t['calls']} need a call "
          f"({t['lines']} open lines, ~{t['prompt_chars'] // 4:,} input tokens).")
    if args.apply:
        print(f"Saved {t['accepted']} line matches, rejected {t['rejected']}, "
              f"set servings on {t['servings']} recipe(s).")
        print("Next: .venv/bin/python backfill_nutrition.py --force")
    else:
        print("Re-run with --apply to call Claude.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
