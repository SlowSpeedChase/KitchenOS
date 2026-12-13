from __future__ import annotations

from datetime import date
from pathlib import Path
import re


_ISO_WEEK = re.compile(r"^(\d{4})-W(\d{2})$")

ROLLING = "rolling"
ROLLING_FILENAME = "Next 7 Days.md"


def contained_markdown(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("invalid Markdown filename")
    relative = Path(value)
    if relative.is_absolute() or relative.suffix.lower() != ".md":
        raise ValueError("invalid Markdown filename")
    resolved_root = Path(root).resolve()
    candidate = (resolved_root / relative).resolve(strict=False)
    if not candidate.is_relative_to(resolved_root):
        raise ValueError("Markdown path escapes its configured directory")
    return candidate


def parse_iso_week(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("week required (YYYY-WNN)")
    match = _ISO_WEEK.fullmatch(value)
    if match is None:
        raise ValueError("week required (YYYY-WNN)")
    year, week = map(int, match.groups())
    try:
        date.fromisocalendar(year, week, 1)
    except ValueError as exc:
        raise ValueError("week required (YYYY-WNN)") from exc
    return f"{year:04d}-W{week:02d}"


def parse_list_key(value) -> str:
    """Return ``"rolling"`` or a canonical ISO week id; anything else is a ValueError."""
    if value == ROLLING:
        return ROLLING
    try:
        return parse_iso_week(value)
    except ValueError as exc:
        raise ValueError("list key must be 'rolling' or an ISO week (YYYY-WNN)") from exc


def shopping_list_path(root: Path, key: str) -> Path:
    key = parse_list_key(key)
    filename = ROLLING_FILENAME if key == ROLLING else f"{key}.md"
    return contained_markdown(root, filename)
