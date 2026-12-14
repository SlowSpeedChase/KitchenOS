"""My Macros.md: the user's daily targets and how a day splits across slots.

``read_targets`` is the one reader. A target that is absent, empty, zero,
negative or not a plain number is None: an unreadable number is "not set",
never guessed, and no number is ever filled in for a target the user did not set.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import NamedTuple, Optional

from lib.nutrition import NutritionData
from lib.serving_ledger import MEALS

#: How a day's target splits across the four slots when My Macros.md is silent.
#: Used only by the planner's meal editor (a plate against its slot's share).
DEFAULT_SLOT_SHARES = {
    "breakfast": 0.25,
    "lunch": 0.30,
    "dinner": 0.35,
    "snack": 0.10,
}

#: Tolerance on "the four shares sum to 1.0" before we rescale them.
SHARE_SUM_TOLERANCE = 0.01

#: The four macros every daily target covers.
DAILY_KEYS = ("calories", "protein", "carbs", "fat")

_DELIM = re.compile(r"^---[ \t]*$")
_KEY_LINE = re.compile(r"^(\w+):[ \t]*(.*)$")
_QUOTED = re.compile(r"""^(["'])(.*?)\1[ \t]*(?:#.*)?$""")
_COMMENT = re.compile(r"[ \t]+#.*$")
_NUMBER = re.compile(r"^(?:\d+\.?\d*|\.\d+)$")


def read_frontmatter(vault_path: Path) -> dict[str, str]:
    """The top-level ``key: value`` lines of My Macros.md's frontmatter, as strings.

    The note is hand-edited, so this is a tolerant per-line scan, not a YAML
    load: one odd line never costs a good key. The frontmatter is the span
    between a first line and the next line that are each exactly ``---``
    (trailing spaces/tabs allowed). Indented lines, comments and lines that are
    not ``key: value`` are skipped; inline ``# comments`` and one pair of
    surrounding quotes are removed; a repeated key keeps its last value.
    Missing, unreadable or frontmatter-less file: {}. Never raises.
    """
    try:
        text = (Path(vault_path) / "My Macros.md").read_text(encoding="utf-8")
        lines = text.lstrip("\ufeff").splitlines()
        if not lines or not _DELIM.match(lines[0]):
            return {}
        end = next((i for i in range(1, len(lines)) if _DELIM.match(lines[i])), None)
        if end is None:
            return {}
        out: dict[str, str] = {}
        for line in lines[1:end]:
            m = _KEY_LINE.match(line)
            if not m:
                continue
            raw = m.group(2).strip()
            q = _QUOTED.match(raw)
            out[m.group(1)] = q.group(2).strip() if q else _COMMENT.sub("", raw).strip()
        return out
    except Exception:
        return {}


def _target_value(raw: str | None) -> int | float | None:
    """A positive plain decimal ("2200", "64.5", "2200.0"); anything else is None."""
    if raw is None or not _NUMBER.match(raw):
        return None
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        return None
    return int(value) if value == int(value) else value


def read_targets(vault_path: Path,
                 keys: tuple[str, ...] = DAILY_KEYS) -> dict[str, int | float | None]:
    """The one reader for My Macros.md. Each key is read on its own; a key that
    is absent, empty, zero, negative or not a plain number (``160g``,
    ``2,200``, ``true``) is None. Never raises."""
    fm = read_frontmatter(vault_path)
    return {k: _target_value(fm.get(k)) for k in keys}


def load_macro_targets(vault_path: Path) -> Optional[NutritionData]:
    """Daily targets as ``NutritionData``, or None when My Macros.md does not exist.

    A thin caller of :func:`read_targets`. It still reports an unset key as 0
    because its callers (print_week, nutrition_dashboard, cook_now,
    /api/suggest-meal, /api/macro-targets) do arithmetic on it; that zero goes
    when those callers move to lib/day_summary in Track T slices T2/T3. New
    code reads :func:`read_targets`.
    """
    if not (Path(vault_path) / "My Macros.md").exists():
        return None
    t = read_targets(vault_path)
    return NutritionData(**{k: int(t[k] or 0) for k in DAILY_KEYS})


class SlotShares(NamedTuple):
    """A day's target split across the four meal slots.

    ``normalized`` is True when the file's own numbers didn't sum to 1.0 and were
    rescaled — surfaced to the UI so it can say so out loud rather than quietly
    reinterpreting what the user wrote.
    """
    shares: dict[str, float]
    normalized: bool


def load_slot_shares(vault_path: Path) -> SlotShares:
    """Load per-slot target shares from My Macros.md.

    Read from four *flat* keys — ``share_breakfast``, ``share_lunch``,
    ``share_dinner``, ``share_snack`` — through :func:`read_frontmatter`, which
    only takes top-level (unindented) lines, so a nested block's children are
    ignored. Only the planner's meal editor uses these; a day's totals are
    compared to the whole-day target.

    Missing file, missing keys and unparseable values all fall back to
    :data:`DEFAULT_SLOT_SHARES` per slot. When the four don't sum to 1.0 within
    :data:`SHARE_SUM_TOLERANCE` they are rescaled proportionally and
    ``normalized`` is True.
    """
    frontmatter = read_frontmatter(vault_path)

    shares: dict[str, float] = {}
    for slot in MEALS:
        raw = frontmatter.get(f"share_{slot}")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = DEFAULT_SLOT_SHARES[slot]
        if value <= 0:
            value = DEFAULT_SLOT_SHARES[slot]
        shares[slot] = value

    total = sum(shares.values())
    if abs(total - 1.0) > SHARE_SUM_TOLERANCE:
        shares = {slot: value / total for slot, value in shares.items()}
        return SlotShares(shares=shares, normalized=True)

    return SlotShares(shares=shares, normalized=False)
