#!/usr/bin/env python3
"""Give frozen inventory its freezer date where it was stored with a fresh one.

Until ``lib.expiry`` learned that frozen wins, a name containing "chicken" or
"milk" took the fresh-food window wherever it was kept, so frozen rows expired
days after purchase and the daily prune then deleted them.

A row qualifies when it is frozen, still in stock, and dated within two weeks of
purchase: no freezer window is that short. Goes through ``mutate_inventory``, so
it is one locked transaction and safe while the API is running.

Usage:
    .venv/bin/python scripts/repair_frozen_expiry.py           # dry run
    .venv/bin/python scripts/repair_frozen_expiry.py --apply
"""
import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

load_dotenv()

from lib.expiry import compute_expires, is_frozen
from lib.inventory import mutate_inventory

FRESH_WINDOW_DAYS = 14


def corrected(item) -> str | None:
    """The date ``item`` should have, or None when it is fine as it is."""
    if not (is_frozen(item.category, item.location) and item.quantity > 0):
        return None
    try:
        kept = date.fromisoformat(item.expires) - date.fromisoformat(item.purchased)
    except (TypeError, ValueError):
        return None
    if kept.days > FRESH_WINDOW_DAYS:
        return None
    return compute_expires(item.purchased, item.name, item.category, location=item.location)


def repair(apply: bool = False) -> list[tuple[str, str, str]]:
    """``[(name, old date, new date)]`` for every row that needs it."""
    def fix(items):
        changes = []
        for item in items:
            new = corrected(item)
            if new and new != item.expires:
                changes.append((item.name, item.expires, new))
                if apply:
                    item.expires = new
        return changes, apply and bool(changes)

    return mutate_inventory(fix)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true", help="write the corrected dates")
    args = ap.parse_args()
    for name, old, new in (changes := repair(args.apply)):
        print(f"{name}: {old} -> {new}")
    print(f"{len(changes)} row(s) {'repaired' if args.apply else 'would change (dry run)'}")
