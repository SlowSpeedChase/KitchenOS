"""Slice 1 of the rolling window: "print the next 7 days" obeys the window rule."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

import pytest
import requests

from tests.e2e._window import assert_same_window, window_dates
from tests.e2e.conftest import WINDOW_FACTS, WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

IN_WINDOW = {r: f for r, f in WINDOW_FACTS.items() if r in ("Window Chili", "Window Tacos")}
OUTSIDE = {r: f[1] for r, f in WINDOW_FACTS.items() if r not in IN_WINDOW}
#: ingredient -> the date its recipe is planned
INGREDIENT_DATE = {ing: when for when, ing in WINDOW_FACTS.values()}


def _saved_dates_in_window(server, window: set[str]) -> set[str]:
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


def test_the_fixture_clock_is_pinned(window_server):
    health = requests.get(window_server.url("/health"), timeout=10).json()
    assert health.get("pinned_today") == WINDOW_TODAY


@covers("/print/week")
def test_print_covers_today_and_the_next_six_days(window_server, page, page_errors):
    page.goto(window_server.url("/print/week?recipes=0"), wait_until="networkidle")

    assert page.locator("h1").first.inner_text().strip() == "Dec 11 - Dec 17, 2026"

    rows = page.locator("table.week-grid tbody tr")
    on_screen = [rows.nth(i).get_attribute("data-date") for i in range(rows.count())]

    # What the page shows: each meal link and the row (date) it sits in.
    links = page.locator("table.week-grid a")
    placed = [(links.nth(i).inner_text().strip(),
               links.nth(i).locator("xpath=ancestor::tr").get_attribute("data-date"))
              for i in range(links.count())]
    assert dict(placed) == {r: when for r, (when, _) in IN_WINDOW.items()}
    assert len(placed) == len(IN_WINDOW), f"a meal is printed twice: {placed}"
    grid = page.locator("table.week-grid").inner_text()
    for recipe in OUTSIDE:
        assert recipe not in grid, f"{recipe} is outside the window but printed"

    # Saved data, read from storage: the ledger (SQLite) for W50 plus the
    # markdown plan file for W51, restricted to the window.
    window = set(window_dates(WINDOW_TODAY))
    in_data = _saved_dates_in_window(window_server, window)
    assert in_data, "the fixture saved nothing inside the window"
    assert {when for _, when in placed} == in_data, \
        f"the page shows meals on {sorted({w for _, w in placed})}, saved data has {sorted(in_data)}"

    # Derived: every fixture ingredient on the shopping list, mapped to its recipe's date.
    shopping = page.locator("section.shopping-page").inner_text().lower()
    derived = [when for ing, when in INGREDIENT_DATE.items() if ing in shopping]
    for recipe, (when, ingredient) in IN_WINDOW.items():
        assert ingredient in shopping, f"the list is missing {ingredient} for {recipe}"
    for recipe, ingredient in OUTSIDE.items():
        assert ingredient not in shopping, \
            f"the list buys {ingredient} for {recipe}, a day the grid does not show"

    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)

    assert page_errors == [], f"print page raised: {page_errors}"


@covers("/print/week")
def test_start_moves_the_window_and_week_still_prints_a_whole_week(window_server, page):
    page.goto(window_server.url("/print/week?start=2026-12-14&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert [rows.nth(i).get_attribute("data-date") for i in range(rows.count())] \
        == window_dates("2026-12-14")
    assert "Later Curry" in page.locator("table.week-grid").inner_text()
    shopping = page.locator("section.shopping-page").inner_text().lower()
    assert "coconut milk" in shopping, "Later Curry is inside this window: it must be bought"
    assert "kidney beans" not in shopping, "Window Chili is before this window"

    page.goto(window_server.url("/print/week?start=2026-12-09&recipes=0"),
              wait_until="networkidle")
    shopping = page.locator("section.shopping-page").inner_text().lower()
    assert "parsnips" in shopping, "Past Stew is inside this window: it must be bought"

    page.goto(window_server.url("/print/week?week=2026-W51&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert [rows.nth(i).get_attribute("data-date") for i in range(rows.count())] \
        == window_dates("2026-12-14")

    assert page.goto(window_server.url("/print/week?start=tomorrow")).status == 400


@covers("/api/window")
def test_api_window_matches_saved_data(window_server):
    body = requests.get(window_server.url("/api/window?start=today"), timeout=10).json()
    on_screen = [d["date"] for d in body["days"]]
    window = set(window_dates(WINDOW_TODAY))
    in_data = _saved_dates_in_window(window_server, window)
    derived = [d["date"] for d in body["days"] if d["meals"]]
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)

    placed = {m["name"]: d["date"] for d in body["days"] for m in d["meals"]}
    assert placed == {"Window Chili": "2026-12-12", "Window Tacos": "2026-12-15"}
    assert body["planned"] is True
    assert body["week_sources"] == {"2026-W50": "ledger", "2026-W51": "links"}
