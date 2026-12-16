#!/usr/bin/env python3
"""Give every recipe note the Plan it button, and repair old website addresses in its tools.

    .venv/bin/python scripts/add_plan_buttons.py            # say what would change
    .venv/bin/python scripts/add_plan_buttons.py --apply

New and refreshed recipes already get both from the template. Each changed note is copied to
.history/ first. Safe to run again: a current note is left alone.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import paths  # noqa: E402
from lib.backup import write_note  # noqa: E402
from lib.note_buttons import with_plan_button  # noqa: E402
from lib.web_origin import web_origin  # noqa: E402
from migrate_recipes import _LEGACY_ORIGIN  # noqa: E402


def updated(text: str, filename: str) -> str:
    """Only button lines get a new address; the recipe's own text is never touched."""
    lines = [_LEGACY_ORIGIN.sub(lambda _: web_origin(), line)
             if line.startswith("> action ") else line
             for line in text.split("\n")]
    return with_plan_button("\n".join(lines), filename)


def run(apply: bool) -> tuple[list[str], list[str]]:
    """(changed, skipped for having no frontmatter)."""
    changed, skipped = [], []
    for note in sorted(paths.recipes_dir().glob("*.md")):
        text = note.read_text(encoding="utf-8")
        new = updated(text, note.name)
        if "kitchenos-plan" not in new:
            skipped.append(note.name)
        if new == text:
            continue
        changed.append(note.name)
        if apply:
            grid = note.with_suffix(".grid.json")
            fresh = grid.exists() and grid.stat().st_mtime >= note.stat().st_mtime
            write_note(note, new)
            if fresh:  # the recipe itself did not change, so its card layout still holds
                os.utime(grid)
    return changed, skipped


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    changed, skipped = run(args.apply)
    print(f"{len(changed)} recipe notes {'updated' if args.apply else 'would change'}.")
    for name in skipped:
        print(f"  no frontmatter, left alone: {name}")
    if changed and not args.apply:
        print("Add --apply to make the changes.")


if __name__ == "__main__":
    main()
