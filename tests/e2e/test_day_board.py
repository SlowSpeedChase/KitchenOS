"""The day board in a real browser at iPad size, driven by a finger."""
from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from tests.e2e._board import (IPAD_LANDSCAPE, IPAD_PORTRAIT, add_cook, cook_row,
                              finger_drag, freezer_count, open_board, pill,
                              placements, row, tile, window)
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e


@covers("/meal-planner", "/api/day-board")
def test_the_board_shows_seven_days_and_where_each_serving_is(
        board_server, page, page_errors):
    days = window(0)
    chili = add_cook(board_server, "Board Chili", days[1])                 # a meal
    cookies = add_cook(board_server, "Board Cookies", days[0], meal="snack",
                       servings=12)                                        # counter food
    open_board(page, board_server, days[0])

    shown = [r.get_attribute("data-date")
             for r in page.locator(".db-row[data-date]").all()]
    assert shown == days
    expect(tile(page, chili["id"], days[1])).to_contain_text("Board Chili")
    expect(tile(page, chili["id"], days[1])).to_contain_text("dinner")
    expect(pill(page, chili["id"])).to_have_text("+5 left")
    expect(page.locator(f'[data-freeze="{chili["id"]}"]')).to_be_visible()
    expect(pill(page, cookies["id"])).to_have_text("11 on hand")
    expect(page.locator(f'[data-freeze="{cookies["id"]}"]')).to_have_count(0)
    assert page_errors == []


@covers("/meal-planner", "/api/day-board")
def test_the_arrows_move_the_window_a_week(board_server, page):
    days = window(1)
    open_board(page, board_server, days[0])
    page.click("#db-next")
    expect(row(page, days[0])).to_have_count(0)
    shown = [r.get_attribute("data-date")
             for r in page.locator(".db-row[data-date]").all()]
    assert len(shown) == 7 and shown[0] > days[6]
    page.click("#db-prev")
    expect(row(page, days[0])).to_be_visible()
    page.click("#db-today")
    expect(page.locator(".db-row.is-today")).to_be_visible()
