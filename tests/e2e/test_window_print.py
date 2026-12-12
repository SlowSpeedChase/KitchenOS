"""Slice 1 of the rolling window: "print the next 7 days" obeys the window rule."""
from __future__ import annotations

import sqlite3

import pytest
import requests

from tests.e2e._window import assert_same_window, window_dates
from tests.e2e.conftest import WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

IN_WINDOW = {"Window Chili": ("2026-12-12", "kidney beans"),
             "Window Tacos": ("2026-12-15", "corn tortillas")}
OUTSIDE = {"Past Stew": "parsnips", "Later Curry": "coconut milk"}


def test_the_fixture_clock_is_pinned(window_server):
    health = requests.get(window_server.url("/health"), timeout=10).json()
    assert health.get("pinned_today") == WINDOW_TODAY


@covers("/print/week")
def test_print_covers_today_and_the_next_six_days(window_server, page, page_errors):
    page.goto(window_server.url("/print/week?recipes=0"), wait_until="networkidle")

    assert page.locator("h1").first.inner_text().strip() == "Dec 11 - Dec 17, 2026"

    rows = page.locator("table.week-grid tbody tr")
    on_screen = [rows.nth(i).get_attribute("data-date") for i in range(rows.count())]

    # Saved data: each planned meal is in the row for its own date, and nowhere else.
    in_data = []
    for recipe, (when, _) in IN_WINDOW.items():
        row = page.locator(f"table.week-grid tr[data-date='{when}']")
        assert recipe in row.inner_text(), f"{recipe} is not on {when}"
        # Count the meal links: the macros cell may also mention the name ("excludes X").
        assert page.locator("table.week-grid a", has_text=recipe).count() == 1
        in_data.append(when)
    grid = page.locator("table.week-grid").inner_text()
    for recipe in OUTSIDE:
        assert recipe not in grid, f"{recipe} is outside the window but printed"

    # Derived: the shopping list buys for the window's meals and only those.
    shopping = page.locator("section.shopping-page").inner_text().lower()
    derived = []
    for recipe, (when, ingredient) in IN_WINDOW.items():
        assert ingredient in shopping, f"the list is missing {ingredient} for {recipe}"
        derived.append(when)
    for recipe, ingredient in OUTSIDE.items():
        assert ingredient not in shopping, \
            f"the list buys {ingredient} for {recipe}, a day the grid does not show"

    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)

    # The ledger agrees with what was printed for its week.
    conn = sqlite3.connect(window_server.db)
    cooks = dict(conn.execute("SELECT recipe, date FROM cooks WHERE week = '2026-W50'").fetchall())
    conn.close()
    assert cooks == {"Window Chili": "2026-12-12", "Past Stew": "2026-12-09"}
    assert page_errors == [], f"print page raised: {page_errors}"


@covers("/print/week")
def test_start_moves_the_window_and_week_still_prints_a_whole_week(window_server, page):
    page.goto(window_server.url("/print/week?start=2026-12-14&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert [rows.nth(i).get_attribute("data-date") for i in range(rows.count())] \
        == window_dates("2026-12-14")
    assert "Later Curry" in page.locator("table.week-grid").inner_text()

    page.goto(window_server.url("/print/week?week=2026-W51&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert rows.first.get_attribute("data-date") == "2026-12-14"
    assert rows.count() == 7

    assert page.goto(window_server.url("/print/week?start=tomorrow")).status == 400
