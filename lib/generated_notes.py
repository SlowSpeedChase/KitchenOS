"""Put right the generated notes that no longer show what is true.

Obsidian cannot lock a note, so a meal typed into a week note on the iPad syncs back here
and looks planned, though the website, the shopping list and the totals never see it. The
plan is the serving ledger: this restores the note to what the ledger says, after copying
the typed version to ``.history``. Notes that went stale by themselves (an expiry date
passed, a recipe's nutrition was corrected) are refreshed by the same comparison.

``scripts/vault_sync.py check`` calls it every 15 minutes.
"""
from __future__ import annotations

import os
import re
import time
from datetime import timedelta
from pathlib import Path
from typing import Optional

from lib import day_summary, inventory, paths, serving_ledger, week_view
from lib.backup import create_backup
from lib.note_mutation import mutation_lock
from lib.today import today

#: Someone may still be typing, and a rewrite under them makes a sync conflict.
GRACE_S = 600
_WEEK = re.compile(r"\d{4}-W\d{2}")


def _settled(note: Path, now: float) -> bool:
    return now - note.stat().st_mtime >= GRACE_S


def _misleads(week: str, text: str, render: str) -> bool:
    """Whether the note shows a different plan. Added words that change no meal are the
    user's to keep until the plan next changes."""
    if week_view.real_links(text) != week_view.real_links(render):
        # A week with no cooks of its own can hold meals the ledger never saw
        # (week_view.write_week_markdown): those are a plan, not a stray edit.
        return day_summary.has_own_cooks(week)
    return not set(render.splitlines()) <= set(text.splitlines())


def _restore_week(note: Path) -> bool:
    week = note.stem
    with mutation_lock(note):
        if not (serving_ledger.cooks_for_week(week)
                or serving_ledger.placements_for_week(week)):
            return False  # not the ledger's week; the file is the plan
        text = note.read_text(encoding="utf-8")
        if not _misleads(week, text, week_view.render_week_markdown(week, paths.recipes_dir())):
            return False
        tasks = note.with_suffix(".tasks.json")
        fresh = tasks.exists() and tasks.stat().st_mtime >= note.stat().st_mtime
        create_backup(note)
        week_view.write_week_markdown(week, backup=False)
        if fresh:
            os.utime(tasks)
    return True


def restore_edited(now: Optional[float] = None) -> list[str]:
    """Restore this week's, last week's and later plan notes, and Inventory.md.

    Returns the names restored. One bad note does not stop the rest.
    """
    now = time.time() if now is None else now
    first = (today() - timedelta(days=7)).strftime("%G-W%V")
    restored = []
    for note in sorted(paths.meal_plans_dir().glob("*.md")):
        if not _WEEK.fullmatch(note.stem) or note.stem < first:
            continue
        try:
            if _settled(note, now) and _restore_week(note):
                restored.append(note.name)
        except Exception as e:  # noqa: BLE001 - unattended
            print(f"Warning: {note.name} could not be checked: {e}")
    stock = inventory.inventory_path()
    if stock.exists() and _settled(stock, now) and (
            stock.read_text(encoding="utf-8")
            != inventory.render_inventory_md(inventory.read_inventory())):
        inventory.refresh_inventory_views()
        restored.append(stock.name)
    return restored
