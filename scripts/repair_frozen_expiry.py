#!/usr/bin/env python3
"""Give every freezer row its six months.

Rows added before ``lib.expiry`` learned that frozen wins kept a fresh-food date
(and the daily prune then deleted them), a guessed short one, or none at all.

A row qualifies when it is frozen, in stock, not a pantry staple, and either has
no date or was given less than the frozen window. It counts from the purchase
date when the old date can be checked against one; otherwise from today, so a
row nobody has looked at is not suddenly due. Goes through ``mutate_inventory``,
so it is one locked transaction and safe while the API is running.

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

#: With no purchase date to measure from, a row is short when it is due this soon.
DUE_SOON_DAYS = 30


def _day(iso) -> date | None:
    try:
        return date.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def corrected(item, today: date) -> str | None:
    """The date ``item`` should have, or None when it is fine as it is."""
    if (not is_frozen(item.category, item.location) or item.quantity <= 0
            or item.source == "staple"):
        return None

    def six_months_from(day: date) -> str:
        return compute_expires(day.isoformat(), item.name, item.category,
                               location=item.location)

    bought, due = _day(item.purchased), _day(item.expires)
    if due is None:
        return six_months_from(today)
    if bought is None:
        return six_months_from(today) if (due - today).days <= DUE_SOON_DAYS else None
    full = six_months_from(bought)
    if item.expires >= full:
        return None
    return full if full > today.isoformat() else six_months_from(today)


def repair(apply: bool = False, today: date | None = None) -> list[tuple[str, str, str]]:
    """``[(name, old date, new date)]`` for every row that needs it."""
    today = today or date.today()

    def fix(items):
        changes = []
        for item in items:
            new = corrected(item, today)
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
        print(f"{name}: {old or 'no date'} -> {new}")
    print(f"{len(changes)} row(s) {'repaired' if args.apply else 'would change (dry run)'}")
