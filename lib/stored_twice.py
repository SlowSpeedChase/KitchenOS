"""A leftover stored twice: a ledger placement written back as a plain ``[[X]]`` line.

The old grid save rewrote ``week_view``'s ``[[X]] (leftover xN)`` line as a plain
``[[X]]``, so a serving placed from another week's cook could sit in a week's
markdown AND in the ledger, same date and slot. Two readers meet that state and
must agree on which markdown line is the placement:

- ``lib/day_summary`` (read side): the line is skipped and the placement counts;
- ``lib/week_view.import_legacy_week`` (the migration): the line is not
  imported as a new cook, which would place the whole batch a second time.

The rule, in one place: a markdown *recipe* entry (``kind == "recipe"``) whose
name equals a placement's recipe — case-insensitive, surrounding whitespace
ignored, nothing fuzzier — on the same date and slot is that placement. One
line per placement at most: a further ``[[X]]`` in the slot is a real extra
serving. A ``[[Meal: P]]`` plate is never matched: it stands for the whole
plate, and a placement is one member's cook.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable


def same_recipe(name) -> str:
    """The recipe identity a placement and a ``[[link]]`` are compared on."""
    return str(name).strip().casefold()


def placed(placements: Iterable[dict]) -> Counter:
    """``(date, meal, recipe identity)`` -> number of placement rows there.

    Takes ``serving_ledger.placements_for_week`` rows (each carries ``recipe``).
    The result is consumed by ``drop_written_back``; pass a fresh one per read.
    """
    return Counter((p["date"], p["meal"], same_recipe(p["recipe"])) for p in placements)


def drop_written_back(entries: list, date_iso: str, slot: str, unmatched: Counter) -> list:
    """``entries`` of one slot minus the lines that are a placement written back.

    ``unmatched`` (from ``placed``) is decremented for each line it explains, so
    across a whole week each placement explains at most one line.
    """
    kept = []
    for entry in entries:
        key = (date_iso, slot, same_recipe(entry.name))
        if entry.kind == "recipe" and unmatched.get(key, 0) > 0:
            unmatched[key] -= 1
            continue
        kept.append(entry)
    return kept
