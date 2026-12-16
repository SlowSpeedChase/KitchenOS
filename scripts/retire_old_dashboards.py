#!/usr/bin/env python3
"""One-time tidy of the vault when Home replaces the old dashboards.

    .venv/bin/python scripts/retire_old_dashboards.py            # say what would change
    .venv/bin/python scripts/retire_old_dashboards.py --apply

Moves the old dashboards to _Archive/dashboards/ (nothing is deleted) and gives existing
plan and shopping notes working buttons at the current address (each is backed up to .history/ first).
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import note_buttons, paths  # noqa: E402
from lib.backup import write_note  # noqa: E402

OLD = ["Home.canvas", "Dashboards/Dashboard.md", "Dashboards/Discover.md",
       "Dashboards/Weekly Grid.md", "Dashboards/Recipes by Cuisine.base",
       "Dashboards/KitchenOS Dashboard.canvas"]
#: The Homepage plugin opens this path at startup, and its setting lives on each device
#: where the server cannot change it. So the path stays, showing Home.
POINTER = "Dashboards/KitchenOS Dashboard.canvas"
POINTER_CANVAS = {"nodes": [{"id": "home", "type": "file", "file": "Home.md",
                             "x": 0, "y": 0, "width": 1000, "height": 1400}], "edges": []}


def retire(vault: Path, apply: bool) -> list[str]:
    done = []
    archive = vault / "_Archive" / "dashboards"
    for rel in OLD:
        src, dest = vault / rel, archive / Path(rel).name
        if not src.exists() or dest.exists():
            continue  # Already retired; never overwrite the archived original.
        done.append(f"archive {rel}")
        if apply:
            archive.mkdir(parents=True, exist_ok=True)
            src.rename(dest)
            if rel == POINTER:
                src.write_text(json.dumps(POINTER_CANVAS, indent=2) + "\n", encoding="utf-8")
    for folder in ("Meal Plans", "Shopping Lists"):
        for note in sorted((vault / folder).glob("*.md")):
            text = note.read_text(encoding="utf-8")
            new = note_buttons.modernize(text)
            if new == text:
                continue
            done.append(f"fix buttons in {folder}/{note.name}")
            if apply:
                _rewrite(note, new)
    return done


def _rewrite(note: Path, text: str) -> None:
    """Keep a fresh tasks sidecar fresh: only a button changed, not the plan."""
    tasks = note.with_suffix(".tasks.json")
    fresh = tasks.exists() and tasks.stat().st_mtime >= note.stat().st_mtime
    write_note(note, text)
    if fresh:
        os.utime(tasks)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    changes = retire(paths.vault_root(), args.apply)
    print("\n".join(changes) or "Nothing to do.")
    if changes and not args.apply:
        print(f"\n{len(changes)} changes. Add --apply to make them.")


if __name__ == "__main__":
    main()
