"""The one clock for anything that works out "today + 6 days".

Window code calls `today()` and never `date.today()`, so a test can pin the day
with KITCHENOS_TODAY=YYYY-MM-DD and get the same window every run. Production
never sets it: /health reports a pinned clock and the deploy probe refuses one.
"""
from __future__ import annotations

import os
from datetime import date

ENV = "KITCHENOS_TODAY"


def pinned() -> str | None:
    """The pinned day as written, or None when the real clock is in use."""
    return os.environ.get(ENV, "").strip() or None


def today() -> date:
    raw = pinned()
    if raw is None:
        return date.today()
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{ENV} must be YYYY-MM-DD, got {raw!r}") from None
