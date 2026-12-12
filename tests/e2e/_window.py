"""The window rule, stated once: screen, saved data and derived content agree.

Every rolling-window slice calls assert_same_window from its browser test.
"""
from __future__ import annotations

from datetime import date, timedelta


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
