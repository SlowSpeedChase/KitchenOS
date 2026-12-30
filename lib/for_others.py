"""The one wording for a dish made for other people (serving_ledger for_others).

The web pages mirror this text in their own scripts: "for others", plus what the
user eats when that isn't nothing. A bare "x2" there would read as two for them.
"""
from __future__ import annotations

from lib.meal_plan_parser import fmt_mult


def tag(servings) -> str:
    """``for others``, or ``for others, you eat 2``."""
    eaten = float(servings or 0)
    return f"for others, you eat {fmt_mult(eaten)}" if eaten else "for others"
