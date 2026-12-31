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


@covers("/meal-planner", "/api/day-board", "/api/day-board/move")
def test_a_finger_drags_a_meal_to_another_day(board_server, page, page_errors):
    days = window(2)
    chili = add_cook(board_server, "Board Chili", days[1])
    open_board(page, board_server, days[0])

    finger_drag(page, tile(page, chili["id"], days[1]), row(page, days[4]))

    expect(tile(page, chili["id"], days[4])).to_be_visible()
    expect(tile(page, chili["id"], days[1])).to_have_count(0)
    expect(page.locator("#db-status-text")).to_contain_text("Moved Board Chili to")
    assert cook_row(board_server, chili["id"])[1] == days[4]
    assert placements(board_server, chili["id"]) == {("slot", days[4], "dinner"): 1.0}
    assert page_errors == []


@covers("/meal-planner", "/api/day-board", "/api/day-board/move")
def test_later_sends_the_meal_to_the_same_day_next_week(board_server, page):
    days = window(3)
    chili = add_cook(board_server, "Board Chili", days[1])
    open_board(page, board_server, days[0])
    week_before = cook_row(board_server, chili["id"])[0]
    next_week = (date.fromisoformat(days[1]) + timedelta(days=7)).isoformat()

    finger_drag(page, tile(page, chili["id"], days[1]), page.locator('[data-drop="later"]'))

    expect(tile(page, chili["id"], days[1])).to_have_count(0)
    page.click("#db-next")
    expect(tile(page, chili["id"], next_week)).to_be_visible()
    week, day, _meal, _cooked, _scale = cook_row(board_server, chili["id"])
    assert day == next_week and week != week_before
    plans = board_server.vault / "Meal Plans"
    assert "[[Board Chili]]" in (plans / f"{week}.md").read_text()
    assert "[[Board Chili]]" not in (plans / f"{week_before}.md").read_text()


@covers("/meal-planner", "/api/day-board/move")
def test_a_leftover_goes_to_the_freezer_and_another_to_the_bin(board_server, page):
    days = window(4)
    chili = add_cook(board_server, "Board Chili", days[0])
    stew = add_cook(board_server, "Board Stew", days[2])
    open_board(page, board_server, days[0])
    frozen = freezer_count(page)

    finger_drag(page, tile(page, chili["id"], days[0]), page.locator('[data-drop="freezer"]'))
    expect(page.locator("#db-freezer-count")).to_have_text(f"{frozen + 1:g}")
    finger_drag(page, tile(page, stew["id"], days[2]), page.locator('[data-drop="bin"]'))
    expect(page.locator("#db-status-text")).to_contain_text("Binned")

    assert placements(board_server, chili["id"]) == {("freezer", None, None): 1.0}
    assert placements(board_server, stew["id"]) == {("trash", None, None): 1.0}
    # The meals themselves stay planned.
    expect(tile(page, chili["id"], days[0])).to_be_visible()


@covers("/meal-planner", "/api/day-board/move", "/api/command/<int:command_id>/undo")
def test_undo_puts_the_meal_back(board_server, page):
    days = window(5)
    chili = add_cook(board_server, "Board Chili", days[1])
    open_board(page, board_server, days[0])

    finger_drag(page, tile(page, chili["id"], days[1]), row(page, days[5]))
    expect(tile(page, chili["id"], days[5])).to_be_visible()
    page.click("#db-undo")

    expect(tile(page, chili["id"], days[1])).to_be_visible()
    expect(page.locator("#db-status-text")).to_have_text("Undone.")
    expect(page.locator("#db-undo")).to_be_hidden()
    assert cook_row(board_server, chili["id"])[1] == days[1]


@covers("/meal-planner", "/api/day-board/move")
def test_a_mouse_can_drag_too(board_server, page):
    days = window(6)
    chili = add_cook(board_server, "Board Chili", days[0])
    open_board(page, board_server, days[0])
    tile(page, chili["id"], days[0]).drag_to(row(page, days[2]))
    expect(tile(page, chili["id"], days[2])).to_be_visible()
