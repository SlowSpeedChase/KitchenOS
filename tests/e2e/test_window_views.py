"""Slice 2 of the rolling window: plan-week status and /nutrition show the next 7 days."""
from __future__ import annotations

import re

import pytest

from tests.e2e._window import assert_same_window, saved_dates_in_window, window_dates
from tests.e2e.conftest import WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e


@covers("/plan-week", "/nutrition")
def test_nutrition_start_lands_on_the_plan_week_window(window_server, page, page_errors):
    page.goto(window_server.url("/nutrition?start=today"), wait_until="networkidle")
    assert page.url.endswith("/plan-week?start=today")

    assert page.locator("span.cur").inner_text().strip() == "Dec 11 - Dec 17, 2026"

    rows = page.locator("table.status tbody tr[data-date]")
    on_screen = [rows.nth(i).get_attribute("data-date") for i in range(rows.count())]

    window = set(window_dates(WINDOW_TODAY))
    in_data = saved_dates_in_window(window_server, window)
    assert in_data, "the fixture saved nothing inside the window"

    # Derived: rows that show a protein figure (a planned meal).
    derived = [rows.nth(i).get_attribute("data-date") for i in range(rows.count())
               if "protein" in rows.nth(i).locator("td.macro").inner_text()]
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)
    assert set(derived) == in_data

    text = page.locator("body").inner_text()
    assert not re.search(r"\d{4}-W\d{2}", text), "a week id is visible"

    # Moving seven days lands on the next window.
    page.get_by_text("Next 7 days →").click()
    page.wait_for_load_state("networkidle")
    assert page.url.endswith("/plan-week?start=2026-12-18")

    assert page_errors == [], f"plan-week raised: {page_errors}"
