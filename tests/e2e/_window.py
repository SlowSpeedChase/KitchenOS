"""The window rule, stated once: screen, saved data and derived content agree.

Every rolling-window slice calls assert_same_window from its browser test.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta


def window_dates(start: str) -> list[str]:
    first = date.fromisoformat(start)
    return [(first + timedelta(days=i)).isoformat() for i in range(7)]


def assert_same_window(start: str, *, on_screen, in_data, derived) -> None:
    want = window_dates(start)
    shown = list(on_screen)
    assert shown == want, f"dates on screen {shown} are not the window {want}"
    for label, dates in (("saved data", list(in_data)), ("derived content", list(derived))):
        assert dates, f"nothing to check for {label}: the test would pass on an empty page"
        outside = sorted(set(dates) - set(want))
        assert not outside, f"{label} reaches outside the window: {outside}"


def saved_dates_in_window(server, window: set[str]) -> set[str]:
    """Dates with a meal in saved data: DB slot placements + markdown dinners."""
    conn = sqlite3.connect(server.db)
    try:
        rows = conn.execute(
            "SELECT DISTINCT date FROM placements WHERE destination = 'slot'").fetchall()
    finally:
        conn.close()
    dates = {r[0] for r in rows if r[0] in window}

    # "## Monday (Dec 14)" heading followed by a non-empty "### Dinner" section.
    plan = (server.vault / "Meal Plans" / "2026-W51.md").read_text()
    for section in re.split(r"^## ", plan, flags=re.M)[1:]:
        heading = re.match(r"\w+ \(([A-Za-z]+) (\d+)\)", section)
        dinner = re.search(r"^### Dinner\n(.*?)(?=^### |\Z)", section, re.M | re.S)
        if heading and dinner and dinner.group(1).strip():
            day = datetime.strptime(f"{heading[1]} {heading[2]} 2026", "%b %d %Y").date()
            if day.isoformat() in window:
                dates.add(day.isoformat())
    return dates
