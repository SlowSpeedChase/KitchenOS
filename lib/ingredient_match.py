"""Saved per-line ingredient matches: which food a line is, and how much it weighs.

The nutrition engine used to re-derive both answers for every ingredient on
every calculation — fuzzy-match the text to a food, then convert the amount to
grams — and a failed guess counted as zero. A salmon dinner lost its salmon
that way. This is the fix the big recipe apps use: settle the match once, save
it, and from then on do arithmetic.

A row is keyed by the *line* (amount, unit, item), not by the recipe:

- the same line in two recipes is matched once;
- editing a line in Obsidian produces a different key, so a saved match can
  never silently describe text that has since changed — no staleness tracking.

``fdc_id`` NULL means "this line counts as nothing" (a bay leaf, a garnish).
``grams`` is the weight of the whole line *as eaten* — the frying-oil and
bone-in adjustments are not applied on top of a saved match.

Rows are written by a person (``source="human"``, from the review page) or by
the matcher (``source="claude"``, ``lib/line_matcher.py``). A human row is never
overwritten by a model row.
"""

from __future__ import annotations

import re
from typing import Optional

from lib import inventory_db, units

#: How the gram weight was arrived at, strongest first. ``guess`` is the only
#: one the engine flags for review.
BASES = ("stated", "converted", "package", "typical", "guess")
SOURCES = ("human", "claude")


def _squash(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def line_key(amount, unit, item) -> str:
    """Canonical key for one ingredient line.

    The amount is compared as a number where it is one ("1/2" and 0.5 are the
    same line); anything else ("to taste") is kept as text.
    """
    # parse_amount_to_float answers 1.0 for text with no number in it ("to
    # taste"), which would file "salt, to taste" under the same key as "1 salt".
    text = _squash(amount)
    has_number = isinstance(amount, (int, float)) or bool(re.search(r"[\d½¼¾⅓⅔⅛]", text))
    qty = units.parse_amount_to_float(amount) if has_number else None
    amount_part = f"{qty:g}" if qty is not None else text
    return f"{amount_part}|{_squash(unit)}|{_squash(item)}"


def get(amount, unit, item) -> Optional[dict]:
    """The saved match for a line, or None."""
    conn = inventory_db.connect()
    try:
        row = conn.execute(
            "SELECT fdc_id, grams, basis, source FROM ingredient_match"
            " WHERE line_key = ?", (line_key(amount, unit, item),)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"fdc_id": row["fdc_id"], "grams": float(row["grams"]),
            "basis": row["basis"], "source": row["source"]}


def put(amount, unit, item, *, fdc_id: Optional[int], grams: float, basis: str,
        source: str, model: str = "", prompt_version: str = "") -> bool:
    """Save a match. Returns False when a human row was left in place."""
    if basis not in BASES:
        raise ValueError(f"basis must be one of {BASES} (got {basis!r})")
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES} (got {source!r})")
    key = line_key(amount, unit, item)
    conn = inventory_db.connect()
    try:
        with conn:
            existing = conn.execute(
                "SELECT source FROM ingredient_match WHERE line_key = ?",
                (key,)).fetchone()
            if existing and existing["source"] == "human" and source != "human":
                return False
            conn.execute(
                "INSERT INTO ingredient_match"
                " (line_key, fdc_id, grams, basis, source, model, prompt_version)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(line_key) DO UPDATE SET"
                "  fdc_id=excluded.fdc_id, grams=excluded.grams, basis=excluded.basis,"
                "  source=excluded.source, model=excluded.model,"
                "  prompt_version=excluded.prompt_version, created_at=datetime('now')",
                (key, fdc_id, float(grams), basis, source, model, prompt_version))
    finally:
        conn.close()
    return True
