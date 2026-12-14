"""One owner per week, in the planner: a leftover placed into an unplanned week.

Week A is the totals fixture's ledger week 2026-W50; its Total Wrap cook made 2
servings and placed 1 (conftest TOTALS_LEDGER), so one spare serving can be
placed. Week B is 2026-W53 (Mon Dec 28 .. Sun Jan 3), which has no plan. Per
serving (conftest TOTALS_RECIPES): Total Wrap 450 / 30 / 40 / 15, Total Oats
301 / 21 / 31 / 11; every fixture recipe lists "rice" as its one ingredient.
Expected numbers are worked out by hand beside each assertion.
"""
from __future__ import annotations

import pytest
import requests

from tests.e2e._golden_ui import IPAD_PORTRAIT
from tests.e2e._totals import MACROS, assert_same_totals, read_day_macros, read_rendered_days
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

WEEK_B = "2026-W53"
TUE, WED = "2026-12-29", "2026-12-30"
_ROW = ".totals-cell[data-date]"


def _wrap_cook(server):
    cooks = requests.get(server.url("/api/week-board/2026-W50"), timeout=30).json()["cooks"]
    return next(c for c in cooks if c["recipe"] == "Total Wrap")


def _place_leftover(server, cook_id):
    made = requests.post(server.url("/api/placements"), timeout=30, json={
        "cook_id": cook_id, "destination": "slot", "count": 1,
        "date": TUE, "meal": "lunch"})
    assert made.status_code == 201, made.text
    return made.json()


def _cleanup(server, placement_id):
    """Week B's own cooks, then the leftover, then the file: leaves the module's
    server as it found it."""
    for cook in requests.get(server.url(f"/api/week-board/{WEEK_B}"), timeout=30).json()["cooks"]:
        requests.delete(server.url(f"/api/cooks/{cook['id']}"), timeout=30)
    if placement_id is not None:
        requests.delete(server.url(f"/api/placements/{placement_id}"), timeout=30)
    (server.vault / "Meal Plans" / f"{WEEK_B}.md").unlink(missing_ok=True)


def _open(page, server):
    page.set_viewport_size(IPAD_PORTRAIT)
    page.goto(server.url(f"/meal-planner?touch=1&week={WEEK_B}"), wait_until="domcontentloaded")
    page.wait_for_selector("#recipe-list .recipe-card")
    page.wait_for_function("document.querySelectorAll('.totals-cell[data-date]').length === 7",
                           timeout=15_000)


@covers("/meal-planner", "/api/placements", "/api/cooks", "/api/week-board/<week>",
        "/api/day-macros", "/api/shopping-list/preview")
def test_a_leftover_in_an_unplanned_week_opens_the_board(totals_server, page, page_errors):
    placement = _place_leftover(totals_server, _wrap_cook(totals_server)["id"])
    plan_puts: list[str] = []
    page.on("request", lambda r: r.method == "PUT" and "/api/meal-plan/" in r.url
            and plan_puts.append(r.url))
    try:
        _open(page, totals_server)
        lunch = page.locator('.grid-cell[data-day="Tuesday"][data-meal="lunch"]')
        chip = lunch.locator(".chip-tray .serving-chip")
        chip.wait_for(timeout=15_000)
        assert page.evaluate("document.body.classList.contains('board-mode')")
        assert chip.count() == 1 and "Total Wrap" in chip.inner_text()
        assert chip.get_attribute("data-placement-id") == str(placement["id"])
        assert lunch.locator(".grid-card").count() == 0, "the leftover drew as a plan card"

        # Add a recipe through the UI: tap it in the library, then a slot.
        page.locator('#recipe-list .recipe-card[data-name="Total Oats"]').click()
        page.wait_for_selector("#assign-bar:not([hidden])")
        dinner = page.locator('.grid-cell[data-day="Wednesday"][data-meal="dinner"]')
        with page.expect_request(lambda r: r.method == "POST"
                                 and r.url.endswith("/api/cooks")) as posted:
            dinner.click()
        assert posted.value.post_data_json["week"] == WEEK_B
        dinner.locator(".cook-card").wait_for(timeout=15_000)
        page.wait_for_timeout(700)      # a debounced grid save would have fired by now
        assert plan_puts == [], "the add went through the markdown PUT"
        assert chip.count() == 1, "the leftover chip survives the add"

        listed = requests.post(totals_server.url("/api/shopping-list/preview"), timeout=30,
                               json={"week": WEEK_B, "use_pantry": False}).json()
        assert any("rice" in item for item in listed["items"]), listed

        source = read_day_macros(totals_server, week=WEEK_B)
        # Tue: the Total Wrap leftover x1 = 450 / 30 / 40 / 15
        assert source[TUE]["totals"] == dict(zip(MACROS, (450, 30, 40, 15)))
        # Wed: Total Oats, one serving placed by the add = 301 / 21 / 31 / 11
        assert source[WED]["totals"] == dict(zip(MACROS, (301, 21, 31, 11)))
        page.wait_for_function(
            f"!!document.querySelector('.totals-cell[data-date=\"{WED}\"] .day-macros-line')",
            timeout=10_000)
        assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
        assert page_errors == []
    finally:
        _cleanup(totals_server, placement["id"])


@covers("/meal-planner", "/api/meal-plan/<week>", "/api/placements", "/api/week-board/<week>")
def test_a_grid_save_refused_by_the_server_reloads_the_board(totals_server, page, page_errors):
    """The planner opened B as a markdown week; a leftover lands there behind its
    back (another tab, the connector). The next grid save gets 409 and the page
    reloads onto the board instead of failing silently."""
    plan = totals_server.vault / "Meal Plans" / f"{WEEK_B}.md"
    plan.write_text("# Meal Plan\n\n## Monday (Dec 28)\n### Breakfast\n### Lunch\n### Snack\n"
                    "### Dinner\n[[Total Oats]]\n### Notes\n\n")
    placement = None
    try:
        _open(page, totals_server)
        card = page.locator('.grid-cell[data-day="Monday"][data-meal="dinner"] .grid-card')
        card.wait_for(timeout=15_000)
        assert not page.evaluate("document.body.classList.contains('board-mode')")

        # The placement imports B's markdown first (its Oats becomes a cook).
        placement = _place_leftover(totals_server, _wrap_cook(totals_server)["id"])

        with page.expect_response(lambda r: r.request.method == "PUT"
                                  and f"/api/meal-plan/{WEEK_B}" in r.url) as refused:
            page.evaluate("cycleCardServings(document.querySelector("
                          "'.grid-cell[data-day=\"Monday\"][data-meal=\"dinner\"] .grid-card'))")
        assert refused.value.status == 409
        page.wait_for_function("document.body.classList.contains('board-mode')", timeout=10_000)
        page.locator('.grid-cell[data-day="Monday"][data-meal="dinner"] .cook-card').wait_for(
            timeout=10_000)
        page.locator('.grid-cell[data-day="Tuesday"][data-meal="lunch"] .serving-chip').wait_for(
            timeout=10_000)
        assert "board" in page.locator("#toast").inner_text().lower()
        assert "[[Total Oats]] x1" in plan.read_text(), "the refused save wrote the file"
        # The browser logs the refused PUT itself; nothing else may fail.
        assert [e for e in page_errors if "409 (CONFLICT)" not in e] == []
    finally:
        _cleanup(totals_server, placement["id"] if placement else None)


def _drag(page, source, to_x, to_y):
    """SortableJS runs with forceFallback: synthesise the pointer gesture past
    its hold delay and threshold (as test_weekly_loop's card drag does)."""
    box = source.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.wait_for_timeout(400)
    for i in range(1, 13):
        page.mouse.move(box["x"] + (to_x - box["x"]) * i / 12,
                        box["y"] + (to_y - box["y"]) * i / 12)
        page.wait_for_timeout(30)
    page.mouse.up()


@covers("/meal-planner", "/api/placements/<int:pid>/move", "/api/week-board/<week>")
def test_the_leftover_chip_moves_and_bins_on_a_board_with_no_cards(totals_server, page,
                                                                    page_errors):
    placement = _place_leftover(totals_server, _wrap_cook(totals_server)["id"])
    plan_puts: list[str] = []
    page.on("request", lambda r: r.method == "PUT" and "/api/meal-plan/" in r.url
            and plan_puts.append(r.url))
    try:
        _open(page, totals_server)
        chip = page.locator('.grid-cell[data-day="Tuesday"][data-meal="lunch"] .serving-chip')
        chip.wait_for(timeout=15_000)
        # A serving drops into a cell's chip tray (kept droppable when empty).
        dest = page.locator('.grid-cell[data-day="Thursday"][data-meal="dinner"] .chip-tray'
                            ).bounding_box()
        with page.expect_response(lambda r: f"/api/placements/{placement['id']}/move" in r.url) as moved:
            _drag(page, chip, dest["x"] + dest["width"] / 2, dest["y"] + dest["height"] / 2)
        assert moved.value.ok, moved.value.text()
        assert moved.value.request.post_data_json["destination"] == "slot"
        thu = page.locator('.grid-cell[data-day="Thursday"][data-meal="dinner"] .serving-chip')
        thu.wait_for(timeout=10_000)
        assert "Total Wrap" in thu.inner_text()

        # The bin shows while a serving is dragged (position: fixed, bottom right).
        view = page.viewport_size
        bin_x, bin_y = view["width"] - 24 - 36, view["height"] - 96 - 36
        with page.expect_response(lambda r: "/api/placements/" in r.url
                                  and r.url.endswith("/move")) as binned:
            _drag(page, thu, bin_x, bin_y)
        assert binned.value.ok and binned.value.request.post_data_json["destination"] == "trash"
        # No serving is placed in B any more: it is an unplanned week again.
        page.wait_for_function("!document.body.classList.contains('board-mode')", timeout=10_000)
        assert page.locator(".serving-chip").count() == 0
        assert plan_puts == []
        assert page_errors == []
    finally:
        _cleanup(totals_server, None)
