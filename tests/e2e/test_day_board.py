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


@covers("/meal-planner", "/api/day-board/move")
def test_freeze_banks_every_extra_serving_in_one_tap(board_server, page):
    days = window(7)
    chili = add_cook(board_server, "Board Chili", days[1])
    open_board(page, board_server, days[0])
    frozen = freezer_count(page)

    page.click(f'[data-freeze="{chili["id"]}"]')

    expect(pill(page, chili["id"])).to_have_count(0)
    expect(page.locator("#db-freezer-count")).to_have_text(f"{frozen + 5:g}")
    assert placements(board_server, chili["id"])[("freezer", None, None)] == 5.0


@covers("/meal-planner", "/api/day-board/move")
def test_a_pill_asks_how_many_and_defaults_to_one_on_a_day(board_server, page):
    days = window(8)
    chili = add_cook(board_server, "Board Chili", days[0])
    open_board(page, board_server, days[0])

    finger_drag(page, pill(page, chili["id"]), row(page, days[3]))

    bubble = page.locator("#db-bubble")
    expect(bubble).to_be_visible()
    expect(bubble.locator(".is-default")).to_have_text("1")
    bubble.get_by_role("button", name="2", exact=True).click()

    expect(tile(page, chili["id"], days[3])).to_contain_text("×2")
    expect(pill(page, chili["id"])).to_have_text("+3 left")
    assert placements(board_server, chili["id"])[("slot", days[3], "dinner")] == 2.0


@covers("/meal-planner", "/api/day-board/move")
def test_one_a_day_spreads_to_the_end_of_the_window(board_server, page):
    days = window(9)
    cookies = add_cook(board_server, "Board Cookies", days[0], meal="snack", servings=12)
    open_board(page, board_server, days[0])

    finger_drag(page, pill(page, cookies["id"]), row(page, days[2]))
    page.locator("#db-bubble").get_by_role("button", name="1 a day · 5 days").click()

    for day in days[2:]:
        expect(tile(page, cookies["id"], day)).to_be_visible()
    saved = placements(board_server, cookies["id"])
    assert all(saved[("slot", day, "snack")] == 1.0 for day in days[2:])
    expect(pill(page, cookies["id"])).to_have_text("6 on hand")


@covers("/meal-planner", "/api/day-board/move")
def test_on_the_freezer_the_bubble_defaults_to_all(board_server, page):
    days = window(10)
    cookies = add_cook(board_server, "Board Cookies", days[0], meal="snack", servings=12)
    open_board(page, board_server, days[0])

    finger_drag(page, pill(page, cookies["id"]), page.locator('[data-drop="freezer"]'))

    bubble = page.locator("#db-bubble")
    expect(bubble.locator(".is-default")).to_have_text("All · 11")
    expect(bubble.get_by_role("button", name="Half · 5")).to_be_visible()
    expect(bubble.get_by_text("1 a day")).to_have_count(0)
    bubble.get_by_role("button", name="Cancel").click()
    expect(bubble).to_have_count(0)
    assert ("freezer", None, None) not in placements(board_server, cookies["id"])


@covers("/meal-planner", "/api/day-board", "/api/day-board/move")
def test_food_from_before_today_waits_in_the_on_hand_row(board_server, page):
    days = window(11)
    earlier = (date.fromisoformat(days[0]) - timedelta(days=2)).isoformat()
    stew = add_cook(board_server, "Board Stew", earlier)
    open_board(page, board_server, days[0])

    on_hand = page.locator(".db-onhand")
    expect(on_hand).to_contain_text("Board Stew")
    expect(pill(page, stew["id"])).to_have_text("+5 left")

    finger_drag(page, pill(page, stew["id"]), row(page, days[1]))
    page.locator("#db-bubble").get_by_role("button", name="1", exact=True).click()

    expect(tile(page, stew["id"], days[1])).to_be_visible()
    expect(page.locator(".db-onhand")).to_have_count(0)     # its pill moved to the tile
    expect(pill(page, stew["id"])).to_have_text("+4 left")


def _sheet(page):
    return page.locator("#db-sheet")


@covers("/meal-planner", "/api/day-board/move")
def test_everything_a_drag_does_can_be_done_by_tapping(board_server, page, page_errors):
    days = window(12)
    chili = add_cook(board_server, "Board Chili", days[1])
    open_board(page, board_server, days[0], IPAD_PORTRAIT)
    frozen = freezer_count(page)

    # Tile to another day.
    tile(page, chili["id"], days[1]).click()
    expect(_sheet(page)).to_contain_text("Board Chili")
    _sheet(page).get_by_role("button", name="Later (next week)").click()
    expect(tile(page, chili["id"], days[1])).to_have_count(0)
    page.click("#db-undo")
    expect(tile(page, chili["id"], days[1])).to_be_visible()

    # Change its meal.
    tile(page, chili["id"], days[1]).click()
    _sheet(page).get_by_role("button", name="lunch", exact=True).click()
    expect(tile(page, chili["id"], days[1])).to_contain_text("lunch")
    assert cook_row(board_server, chili["id"])[2] == "lunch"

    # A pill to the Freezer, by tapping.
    pill(page, chili["id"]).click()
    _sheet(page).get_by_role("button", name="Freezer", exact=True).click()
    page.locator("#db-bubble .is-default").click()
    expect(page.locator("#db-freezer-count")).to_have_text(f"{frozen + 5:g}")

    # Take the tile off its day: the food goes back to the pill.
    tile(page, chili["id"], days[1]).click()
    _sheet(page).get_by_role("button", name="Take off this day").click()
    expect(pill(page, chili["id"])).to_have_text("+1 left")
    assert page_errors == []


@covers("/meal-planner", "/api/cooks/<int:cook_id>")
def test_the_sheet_changes_the_batch_marks_cooked_and_deletes(board_server, page):
    days = window(13)
    stew = add_cook(board_server, "Board Stew", days[2])
    open_board(page, board_server, days[0])

    tile(page, stew["id"], days[2]).click()
    _sheet(page).get_by_role("button", name="Batch +").click()
    expect(page.locator("#db-status-text")).to_contain_text("1.5×")
    expect(pill(page, stew["id"])).to_have_text("+8 left")
    assert cook_row(board_server, stew["id"])[4] == 1.5

    tile(page, stew["id"], days[2]).click()
    _sheet(page).get_by_role("button", name="Mark cooked").click()
    expect(tile(page, stew["id"], days[2])).to_have_class(re.compile("is-cooked"))
    assert cook_row(board_server, stew["id"])[3]

    # A cooked meal's cook day is fixed: dragging it moves only the serving.
    finger_drag(page, tile(page, stew["id"], days[2]), row(page, days[4]))
    expect(tile(page, stew["id"], days[4])).to_be_visible()
    assert cook_row(board_server, stew["id"])[1] == days[2]

    page.once("dialog", lambda dialog: dialog.accept())
    tile(page, stew["id"], days[4]).click()
    _sheet(page).get_by_role("button", name="Delete meal").click()
    expect(page.locator(f'.db-tile[data-cook="{stew["id"]}"]')).to_have_count(0)
    assert cook_row(board_server, stew["id"]) is None


@covers("/meal-planner", "/api/day-board/move")
def test_a_frozen_serving_goes_back_on_a_day(board_server, page):
    days = window(14)
    # Tacos, because no other test freezes them: the Freezer list is shared.
    tacos = add_cook(board_server, "Board Tacos", days[0])
    open_board(page, board_server, days[0])
    page.click(f'[data-freeze="{tacos["id"]}"]')
    expect(pill(page, tacos["id"])).to_have_count(0)

    page.click("#db-freezer")
    line = _sheet(page).locator(".db-choices", has_text="Board Tacos")
    line.get_by_role("button", name="Put on a day").click()
    expect(page.locator("#db-banner")).to_contain_text("Tap a day for Board Tacos")
    row(page, days[3]).click()

    expect(tile(page, tacos["id"], days[3])).to_be_visible()
    expect(page.locator("#db-banner")).to_be_hidden()
    saved = placements(board_server, tacos["id"])
    assert (saved[("slot", days[3], "dinner")], saved[("freezer", None, None)]) == (1.0, 4.0)


@covers("/meal-planner", "/api/recipes", "/api/cooks", "/api/day-board")
def test_add_meal_puts_a_recipe_on_the_tapped_day(board_server, page, page_errors):
    days = window(15)
    open_board(page, board_server, days[0], IPAD_PORTRAIT)

    page.click("#db-add")
    page.fill("#db-search", "tacos")
    expect(page.locator("#db-recipes li")).to_have_count(1)
    page.locator("#db-recipes").get_by_role("button", name="Board Tacos").click()
    expect(page.locator("#db-panel")).to_be_hidden()
    expect(page.locator("#db-banner")).to_contain_text("Tap a day for Board Tacos")
    row(page, days[2]).click()

    added = page.locator(f'.db-row[data-date="{days[2]}"] .db-tile', has_text="Board Tacos")
    expect(added).to_be_visible()
    expect(added).to_contain_text("dinner")

    page.click("#db-add")
    page.fill("#db-search", "oats")
    page.locator("#db-recipes").get_by_role("button", name="Board Oats").click()
    row(page, days[3]).click()
    oats = page.locator(f'.db-row[data-date="{days[3]}"] .db-tile', has_text="Board Oats")
    expect(oats).to_contain_text("breakfast")
    assert page_errors == []


@covers("/meal-planner")
def test_cancel_disarms_add_meal(board_server, page):
    days = window(16)
    open_board(page, board_server, days[0])
    page.click("#db-add")
    page.locator("#db-recipes").get_by_role("button", name="Board Stew").click()
    page.click("#db-banner-cancel")
    row(page, days[1]).click()
    expect(page.locator(f'.db-row[data-date="{days[1]}"] .db-tile')).to_have_count(0)


SIZES = [
    (IPAD_LANDSCAPE, "air-11-landscape"),
    (IPAD_PORTRAIT, "air-11-portrait"),
    ({"width": 768, "height": 1024}, "mini-portrait"),
    ({"width": 1024, "height": 768}, "mini-landscape"),
]

SMALL_JS = """
() => [...document.querySelectorAll('#board button, #board a, #board .db-zone')].filter(node => {
  if (!node.checkVisibility({checkVisibilityCSS: true})) return false;
  const box = node.getBoundingClientRect();
  return box.width > 0 && box.height > 0 && Math.min(box.width, box.height) < 44;
}).map(node => (node.id || node.className) + ' ' +
              Math.round(node.getBoundingClientRect().width) + 'x' +
              Math.round(node.getBoundingClientRect().height))
"""


@covers("/meal-planner", "/api/day-board")
@pytest.mark.parametrize("viewport", [size for size, _ in SIZES],
                         ids=[name for _, name in SIZES])
def test_a_full_board_fits_the_screen_and_the_finger(board_server, page, viewport):
    # One window for all four sizes: add the cooks once.
    days = window(17)
    existing = page.request.get(board_server.url(f"/api/day-board?start={days[0]}")).json()
    if not any(day["tiles"] for day in existing["days"]):
        for index, recipe in enumerate(
                ["Board Chili", "Board Stew", "Board Tacos", "Board Oats"]):
            add_cook(board_server, recipe, days[index % 3])
        add_cook(board_server, "Board Cookies", days[0], meal="snack", servings=12)
    open_board(page, board_server, days[0], viewport)

    sideways = page.evaluate(
        "() => document.documentElement.scrollWidth - window.innerWidth")
    assert sideways <= 0, f"the page scrolls sideways by {sideways}px"
    assert page.evaluate(SMALL_JS) == []
    for zone in ("later", "freezer", "bin"):
        expect(page.locator(f'[data-drop="{zone}"]')).to_be_in_viewport()


@covers("/meal-planner")
def test_the_grid_links_to_the_board(live_server, page):
    page.goto(live_server.url("/meal-planner"), wait_until="domcontentloaded")
    link = page.locator("#board-link")
    expect(link).to_be_visible()
    assert link.get_attribute("href") == "/meal-planner?view=board"
