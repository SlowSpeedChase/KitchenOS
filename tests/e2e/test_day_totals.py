"""Track T slice T1: the one source over HTTP, the week board, the planner day row.

Expected values are hand-computed from the fixture (conftest TOTALS_*), never by
calling the code under test.
"""
from __future__ import annotations

import pytest
import requests

from tests.e2e._totals import (MACROS, assert_same_totals, read_day_macros,
                               read_rendered_days, surface_from_records)
from tests.e2e._window import window_dates
from tests.e2e.conftest import TOTALS_TARGETS, WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

#: date -> (totals, (protein_low, calories_over), rough, meals_planned, [(excluded, reason)])
EXPECTED = {
    # W50 (ledger). Wed: Oats + Wrap + Chili = 301+450+1150 / 21+30+60 / 31+40+90 /
    # 11+15+40. A full day; protein 111 < 0.9 x 150 = 135 -> low.
    "2026-12-09": ((1901, 111, 161, 66), (True, False), False, 3, []),
    # Thu: Stew (rough, counted) + Batch (no serving count, not counted).
    "2026-12-10": ((500, 30, 50, 15), (False, False), True, 2,
                   [("Total Batch", "servings_unknown")]),
    # Sat: Chili x2 = 2300 > 1.1 x 2000 -> over. Protein 120 < 135, but dinner only: no flag.
    "2026-12-12": ((2300, 120, 180, 80), (False, True), False, 1, []),
    # W51 (markdown). Mon: Oats x1.5 | Wrap | Plate (Wrap x1 + Oats x1.5):
    # 451.5 + 450 + 901.5 = 1803; 31.5 + 30 + 61.5 = 123 < 135 -> low (full day).
    "2026-12-14": ((1803, 123, 173, 63), (True, False), False, 3, []),
    # Tue: Oats x0.5 = 150.5 / 10.5 / 15.5 / 5.5 -> halves go up.
    "2026-12-15": ((151, 11, 16, 6), (False, False), False, 1, []),
    # Wed: Stew (rough) | Batch (not counted) + Ghost Recipe (no file).
    "2026-12-16": ((500, 30, 50, 15), (False, False), True, 2,
                   [("Total Batch", "servings_unknown"), ("Ghost Recipe", "missing")]),
}


def _expected(iso: str) -> dict:
    if iso not in EXPECTED:
        return {"planned": False, "totals": None}
    totals, (low, over), rough, meals, excluded = EXPECTED[iso]
    return {"planned": True, "totals": dict(zip(MACROS, totals)), "targets": TOTALS_TARGETS,
            "flags": {"protein_low": low, "calories_over": over}, "rough": rough,
            "meals_planned": meals,
            "excluded": [{"recipe": r, "reason": c} for r, c in excluded]}


@covers("/api/day-macros")
def test_the_source_matches_the_hand_computed_plan(totals_server):
    for query, first in (("week=2026-W50", "2026-12-07"), ("week=2026-W51", "2026-12-14"),
                         ("start=today", WINDOW_TODAY)):
        body = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30).json()
        assert body["dates"] == window_dates(first), query
        assert body["targets"] == TOTALS_TARGETS, query
        for iso in body["dates"]:
            want, got = _expected(iso), body["days"][iso]
            assert got["planned"] is want["planned"], (query, iso)
            assert got["totals"] == want["totals"], (query, iso)
            if not want["planned"]:
                continue
            for field in ("targets", "flags", "rough", "meals_planned"):
                assert got[field] == want[field], (query, iso, field)
            assert [{"recipe": e["recipe"], "reason": e["reason"]}
                    for e in got["excluded"]] == want["excluded"], (query, iso)
            assert got["incomplete"] is bool(want["excluded"]), (query, iso)
    for query in ("start=today&week=2026-W50", "start=tomorrow", "week=2026-W99"):
        bad = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30)
        assert bad.status_code == 400 and "error" in bad.json(), query


@covers("/api/day-macros", "/api/week-board/<week>")
@pytest.mark.parametrize("week", ["2026-W50", "2026-W51"])
def test_the_week_board_carries_the_source_days(totals_server, week):
    source = read_day_macros(totals_server, week=week)
    board = requests.get(totals_server.url(f"/api/week-board/{week}"), timeout=30).json()
    assert board["day_macros"]["targets"] == TOTALS_TARGETS
    assert_same_totals(source, on_surface=surface_from_records(board["day_macros"]["days"]))
    assert board["day_macros"]["days"] == source


_ROW = ".totals-cell[data-date]"
_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _open_planner(page, server, week, *, planned=True):
    page.goto(server.url(f"/meal-planner?week={week}"), wait_until="domcontentloaded")
    page.wait_for_function(
        "document.querySelectorAll('.totals-cell[data-date]').length === 7"
        + (" && document.querySelector('.totals-cell .day-macros-line')" if planned else ""),
        timeout=15_000)


def _cell_text(page, iso):
    return page.locator(f'.totals-cell[data-date="{iso}"]').inner_text()


@covers("/meal-planner", "/api/day-macros", "/api/week-board/<week>")
@pytest.mark.parametrize("week", ["2026-W50", "2026-W51"])
def test_the_planner_day_row_prints_the_source(totals_server, page, page_errors, week):
    source = read_day_macros(totals_server, week=week)
    _open_planner(page, totals_server, week)
    assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
    # Each cell sits in its own day's column and says that day's date.
    pairs = page.evaluate("[...document.querySelectorAll('.totals-cell[data-date]')]"
                          ".map(c => [c.dataset.day, c.dataset.date])")
    assert pairs == [list(p) for p in zip(_DAY_NAMES, sorted(source))]
    if week == "2026-W50":
        thu = _cell_text(page, "2026-12-10")
        for words in ("not counted: Total Batch", "⚠ incomplete", "rough: Total Stew",
                      "no target set: carbs", "2 of 4 meals planned"):
            assert words in thu, (words, thu)
        assert "over" in _cell_text(page, "2026-12-12")
    else:  # markdown-owned: real numbers, not "—"
        mon = _cell_text(page, "2026-12-14")
        assert "1803 / 2000" in mon and "low" in mon and "3 of 4 meals planned" in mon
        assert "Ghost Recipe" in _cell_text(page, "2026-12-16")
    # The row fits: nothing pushes the grid sideways.
    assert page.evaluate(
        "[...document.querySelectorAll('.totals-cell')].every(c => c.scrollWidth <= c.clientWidth + 1)")
    assert page_errors == []


@covers("/meal-planner", "/api/week-board/<week>")
def test_a_board_without_day_records_says_it_could_not_read_the_plan(totals_server, page, page_errors):
    def without_records(route):
        response = route.fetch()
        body = response.json()
        body["day_macros"] = None
        route.fulfill(response=response, json=body)

    page.route("**/api/week-board/**", without_records)
    _open_planner(page, totals_server, "2026-W50", planned=False)
    page.wait_for_selector(".totals-cell[data-date='2026-12-09'] .day-macros-unreadable",
                           timeout=15_000)
    assert page.locator(".totals-cell .day-macros-line").count() == 0
    assert page_errors == []


@covers("/meal-planner", "/api/week-board/<week>")
def test_a_failed_board_fetch_says_it_could_not_read_the_plan(totals_server, page):
    page.route("**/api/week-board/**", lambda route: route.abort())
    page.goto(totals_server.url("/meal-planner?week=2026-W50"), wait_until="domcontentloaded")
    page.wait_for_selector(".totals-cell[data-date='2026-12-09'] .day-macros-unreadable",
                           timeout=15_000)
    assert page.locator(".totals-cell .day-macros-empty").count() == 0


@covers("/meal-planner", "/api/week-board/<week>", "/api/day-macros")
def test_editing_a_plate_refreshes_the_day_row(totals_server, page, page_errors):
    """Monday of W51 plans Total Plate (Wrap x1 + Oats x1.5). Raising the Oats share
    in the meal editor changes Monday's numbers; the row must follow the source."""
    plate = totals_server.vault / "Meals" / "Total Plate.meal.md"
    original = plate.read_text()
    try:
        before = read_day_macros(totals_server, week="2026-W51")
        _open_planner(page, totals_server, "2026-W51")
        page.click("#tab-meals")
        page.locator('.meal-card[data-name="Total Plate"] .meal-edit-btn').click()
        page.wait_for_selector("#meal-modal.visible")
        row = next(r for r in page.locator(".sub-recipe-row").all()
                   if r.locator("select").input_value() == "Total Oats")
        row.locator("input").fill("3")
        row.locator("input").dispatch_event("input")
        with page.expect_response(lambda r: r.request.method == "PUT"
                                  and "/api/meals/" in r.url) as saved:
            page.click("#meal-modal-save")
        assert saved.value.ok
        source = read_day_macros(totals_server, week="2026-W51")
        assert source["2026-12-14"]["totals"] != before["2026-12-14"]["totals"]
        page.wait_for_function(
            "(want) => { const l = document.querySelector("
            "'.totals-cell[data-date=\"2026-12-14\"] .day-macros-line[data-macro=\"calories\"]');"
            " return !!l && Number(l.dataset.total) === want; }",
            arg=source["2026-12-14"]["totals"]["calories"], timeout=10_000)
        assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
        assert page_errors == []
    finally:
        plate.write_text(original)


@covers("/meal-planner", "/api/meal-plan/<week>", "/api/week-board/<week>", "/api/day-macros")
def test_a_slow_refresh_cannot_overwrite_a_newer_one(totals_server, page, page_errors):
    """Two saves, two refreshes. The first refresh's response is held back until the
    second has been answered; the row must still end on the newer numbers."""
    plan = totals_server.vault / "Meal Plans" / "2026-W51.md"
    original = plan.read_text()
    held = []

    def answer(route):
        response = route.fetch()          # the server answers now, in request order
        if not held:
            held.append((route, response))   # refresh A: delivered late
            return
        route.fulfill(response=response)
        late_route, late = held[0]
        late_route.fulfill(response=late)
        held.append(None)

    try:
        _open_planner(page, totals_server, "2026-W51")
        page.route("**/api/week-board/**", answer)
        for day, meal in (("Tuesday", "dinner"), ("Wednesday", "lunch")):
            card = page.locator(f'.grid-cell[data-day="{day}"][data-meal="{meal}"] .grid-card')
            assert card.count() == 1
            card.hover()
            with page.expect_response(lambda r: r.request.method == "PUT"
                                      and "/api/meal-plan/2026-W51" in r.url):
                card.locator(".remove-btn").click()
            if day == "Tuesday":
                deadline = 0
                while not held and deadline < 100:
                    page.wait_for_timeout(100)
                    deadline += 1
                assert held, "the first refresh never asked for the board"
        deadline = 0
        while len(held) < 2 and deadline < 100:
            page.wait_for_timeout(100)
            deadline += 1
        assert len(held) == 2, "the second refresh never completed"
        page.wait_for_timeout(500)
        source = read_day_macros(totals_server, week="2026-W51")
        assert source["2026-12-15"]["planned"] is False
        assert source["2026-12-16"]["totals"]["calories"] != 500   # Stew is gone
        assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
        assert page_errors == []
    finally:
        page.unroute("**/api/week-board/**")
        plan.write_text(original)


@covers("/meal-planner", "/api/day-macros", "/api/week-board/<week>")
@pytest.mark.parametrize("lunch", ["", "[[Total Oats]]\n"], ids=["placed-only", "stored-twice"])
def test_a_markdown_week_with_a_leftover_from_another_week(totals_server, page, page_errors,
                                                          lunch):
    """W52 has no cooks of its own and a plan file (breakfast + dinner on Mon Dec 21);
    the spare W50 Total Oats serving is placed on its lunch through the ledger API.
    The day counts both: Oats 301/21/31/11 (md) + Wrap 450/30/40/15 (md)
    + Oats 301/21/31/11 (placed) = 1052 / 72 / 102 / 37, 3 of 4 meals; protein
    72 < 0.9 x 150 = 135 with breakfast, lunch and dinner planned -> low.
    "stored-twice" was the normal-use state: the grid save wrote the leftover back as
    a plain [[Total Oats]] on that lunch too; it is the same serving, counted once.
    The app can no longer produce this mixed week (one owner per week: the grid PUT
    409s once a leftover is placed), so the file is written by hand here and the
    test now pins the read-side safety net, lib/day_summary.week_parts. The week has
    a placement, so the planner opens it on the board."""
    plan = totals_server.vault / "Meal Plans" / "2026-W52.md"
    cooks = requests.get(totals_server.url("/api/week-board/2026-W50"), timeout=30).json()["cooks"]
    oats = next(c for c in cooks if c["recipe"] == "Total Oats")   # 2 made, 1 placed
    made = requests.post(totals_server.url("/api/placements"), timeout=30, json={
        "cook_id": oats["id"], "destination": "slot", "count": 1,
        "date": "2026-12-21", "meal": "lunch"})
    assert made.status_code == 201, made.text
    try:
        plan.write_text("# Meal Plan - Week 52\n\n## Monday (Dec 21)\n### Breakfast\n"
                        "[[Total Oats]]\n### Lunch\n" + lunch + "\n### Snack\n\n### Dinner\n[[Total Wrap]]\n"
                        "### Notes\n\n")
        source = read_day_macros(totals_server, week="2026-W52")
        mon = source["2026-12-21"]
        assert mon["totals"] == dict(zip(MACROS, (1052, 72, 102, 37)))
        assert mon["meals_planned"] == 3 and mon["flags"]["protein_low"] is True
        _open_planner(page, totals_server, "2026-W52")
        assert page.evaluate("document.body.classList.contains('board-mode')")
        assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
        assert "1052 / 2000" in _cell_text(page, "2026-12-21")
        assert "3 of 4 meals planned" in _cell_text(page, "2026-12-21")
        assert page_errors == []
    finally:
        # File first: with it still there, the delete would import its meals as
        # W52 cooks before removing the placement (no wipe) and leave them behind.
        plan.unlink(missing_ok=True)
        requests.delete(totals_server.url(f"/api/placements/{made.json()['id']}"), timeout=30)


@covers("/meal-planner", "/api/meal-plan/<week>", "/api/week-board/<week>", "/api/day-macros")
def test_a_save_in_a_markdown_week_refreshes_the_day_row(totals_server, page, page_errors):
    """Keep this LAST in the module: it rewrites W51 (restored afterwards)."""
    plan = totals_server.vault / "Meal Plans" / "2026-W51.md"
    original = plan.read_text()
    try:
        _open_planner(page, totals_server, "2026-W51")
        card = page.locator('.grid-cell[data-day="Tuesday"][data-meal="dinner"] .grid-card')
        assert card.count() == 1
        card.hover()
        with page.expect_response(lambda r: r.request.method == "PUT"
                                  and "/api/meal-plan/2026-W51" in r.url) as saved:
            card.locator(".remove-btn").click()
        assert saved.value.ok
        source = read_day_macros(totals_server, week="2026-W51")
        assert source["2026-12-15"]["planned"] is False        # the removal emptied Tuesday
        page.wait_for_function("""() => {
            const c = document.querySelector('.totals-cell[data-date="2026-12-15"]');
            return !!c && !c.querySelector('.day-macros-line') && c.innerText.trim() === '\\u2014';
        }""", timeout=10_000)
        assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
        assert not page.evaluate("document.body.classList.contains('board-mode')")
        assert page_errors == []
    finally:
        plan.write_text(original)
