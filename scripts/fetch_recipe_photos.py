#!/usr/bin/env python3
"""Attach a photo to each recipe that lacks one: from its source link, or from a
<recipe name>.jpg already in Recipes/Images/.

    .venv/bin/python scripts/fetch_recipe_photos.py            # list what would be tried
    .venv/bin/python scripts/fetch_recipe_photos.py --apply    # download and attach

Recipes are backed up to Recipes/.history/ first. Run it again any time: recipes that have
a photo are skipped.
"""
import argparse
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import paths, recipe_cards, recipe_photos  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="download and write")
    ap.add_argument("--limit", type=int, help="stop after this many recipes")
    args = ap.parse_args()

    images = paths.recipes_dir() / "Images"
    todo = sorted(n for n, fm in recipe_cards.without_photo().items()
                  if str(fm.get("source_url") or "").startswith("http")
                  or (images / f"{n}.jpg").exists())[:args.limit]
    if not args.apply:
        print("\n".join(todo))
        print(f"\n{len(todo)} recipes could get a photo. Add --apply to fetch them.")
        return
    results = Counter()
    for name in todo:
        outcome = recipe_photos.add_photo(paths.recipes_dir() / f"{name}.md")
        results[outcome] += 1
        print(f"{outcome}: {name}", flush=True)
        time.sleep(0.5)  # One polite request at a time; many recipes share a site.
    print("\n" + ", ".join(f"{n} {what}" for what, n in results.most_common()))


if __name__ == "__main__":
    main()
