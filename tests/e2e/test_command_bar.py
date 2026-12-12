"""The tell-it bar, driven in a real browser against a throwaway server.

These cover what unit tests can't: the button is on the page, the sheet draws
each status, Undo really reverses, and the planner refreshes without a reload.
The server runs with KITCHENOS_NO_LLM=1 on copies of the vault and DB, so every
write here is throwaway — but tests still delete what they create, because the
server is shared by the whole e2e session.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import quote

import pytest
import requests
from playwright.sync_api import expect
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e


def _iso_week(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _next(weekday: int) -> date:
    """Next occurrence of weekday (Mon=0) starting today — the engine's rule."""
    today = date.today()
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def _board(live_server, week: str) -> list[dict]:
    return requests.get(live_server.url(f"/api/week-board/{week}"), timeout=30).json()["cooks"]


def _cooks(live_server, recipe, day):
    return [c for c in _board(live_server, _iso_week(day))
            if c["recipe"] == recipe and c.get("date") == day.isoformat()]


def _a_recipe(live_server) -> str:
    """A recipe the engine will resolve by name without asking anything.

    The copied DB is real data, so the first recipe may already be planned —
    and "put this on Wednesday" for a planned recipe is a plan-or-move ask,
    not a done. Pick one that isn't planned in the weeks the engine loads, and
    whose name is plain words no other recipe name contains.
    """
    resp = requests.get(live_server.url("/api/recipes"), timeout=60).json()
    names = [r["name"] for r in (resp if isinstance(resp, list) else resp["recipes"])]
    today = date.today()
    planned = {c["recipe"]
               for d in (today, today + timedelta(days=7))
               for c in _board(live_server, _iso_week(d))}
    lowered = [n.lower() for n in names]
    for name in names:
        low = name.lower()
        if name in planned or not re.fullmatch(r"[A-Za-z]+( [A-Za-z]+){1,3}", name):
            continue
        if sum(low in other for other in lowered) == 1:
            return name
    pytest.skip("no unplanned, unambiguous recipe in the corpus copy")


def _tell(page, text):
    page.click("#ko-tell-button")
    expect(page.locator("#ko-tell-sheet")).to_be_visible()
    page.fill("#ko-tell-input", text)
    page.click("#ko-tell-send")


def _cook_ids(live_server, day: date) -> set[int]:
    return {c["id"] for c in _board(live_server, _iso_week(day))}


def _delete_new_cooks(live_server, day: date, before: set[int]) -> None:
    """Undo is the test's own cleanup; this catches a test that failed before it."""
    for cook_id in _cook_ids(live_server, day) - before:
        requests.delete(live_server.url(f"/api/cooks/{cook_id}"), timeout=30)


@covers("/api/command", "/api/command/<int:command_id>/undo")
def test_plan_from_recipe_page_then_undo(live_server, page, page_errors):
    name = _a_recipe(live_server)
    wednesday = _next(2)
    before = _cook_ids(live_server, wednesday)
    try:
        page.goto(live_server.url(f"/recipe/{quote(name)}"), wait_until="networkidle")
        _tell(page, "put this on wednesday")
        page.wait_for_selector("#ko-tell-undo")
        assert wednesday.strftime("%a") in page.inner_text("#ko-tell-result")
        assert _cooks(live_server, name, wednesday)

        # The recipe page has no in-place refresh, so the reload waits for close:
        # Undo must still be on screen and must still work.
        page.click("#ko-tell-undo")
        expect(page.locator("#ko-tell-result")).to_contain_text("Undone.")
        assert not _cooks(live_server, name, wednesday)
        with page.expect_navigation():
            page.click("#ko-tell-close")
    finally:
        _delete_new_cooks(live_server, wednesday, before)
    assert page_errors == []


@covers("/api/command", "/api/command/<int:command_id>/undo")
def test_undo_on_the_planner_reverses_without_reload(live_server, page, page_errors):
    name = _a_recipe(live_server)
    friday = _next(4)
    before = _cook_ids(live_server, friday)
    # The board's own card for this recipe in Friday's column — proof the
    # refetch drew the change, not just that the API holds it.
    card = page.locator(
        f'.grid-cell[data-day="{friday.strftime("%A")}"] .cook-card[data-name="{name}"]')
    try:
        page.goto(live_server.url(f"/meal-planner?week={_iso_week(friday)}"),
                  wait_until="networkidle")
        expect(card).to_have_count(0)
        page.evaluate("window.__noReload = true")
        _tell(page, f"put {name} on friday")
        page.wait_for_selector("#ko-tell-undo")
        assert _cooks(live_server, name, friday)
        expect(card).to_be_visible()
        assert page.evaluate("window.__noReload") is True, "planner reloaded instead of refetching"

        page.click("#ko-tell-undo")
        expect(page.locator("#ko-tell-result")).to_contain_text("Undone.")
        assert not _cooks(live_server, name, friday)
        expect(card).to_have_count(0)
        assert page.evaluate("window.__noReload") is True, "planner reloaded on undo"
    finally:
        _delete_new_cooks(live_server, friday, before)
    assert page_errors == []


def _unplan(live_server, prefix: str) -> None:
    """Delete every dated cook of a recipe starting with ``prefix`` in the weeks
    the engine loads (this week and next).

    The DB is a copy of live data, so whether such a recipe is already planned
    depends on what was planned when the suite started. When one is, "put X on
    <day>" is a plan-or-move tie the engine rightly asks about first, and the
    test would be exercising a different flow. Deleting from the throwaway copy
    pins the state this test is about.
    """
    today = date.today()
    for d in (today, today + timedelta(days=7)):
        for c in _board(live_server, _iso_week(d)):
            if c["recipe"].startswith(prefix) and c.get("date"):
                resp = requests.delete(live_server.url(f"/api/cooks/{c['id']}"), timeout=30)
                assert resp.status_code == 200, resp.text


def test_ambiguous_recipe_asks_with_buttons(live_server, page, page_errors):
    resp = requests.get(live_server.url("/api/recipes"), timeout=60).json()
    names = [r["name"] for r in (resp if isinstance(resp, list) else resp["recipes"])]
    if sum(n.startswith("Chicken Caldo") for n in names) < 2:
        pytest.skip("corpus copy has fewer than two Chicken Caldo recipes")
    _unplan(live_server, "Chicken Caldo")
    saturday = _next(5)

    def caldos():
        return sorted(c["id"] for c in _board(live_server, _iso_week(saturday))
                      if c["recipe"].startswith("Chicken Caldo")
                      and c.get("date") == saturday.isoformat())

    before_ids = _cook_ids(live_server, saturday)
    before = caldos()
    try:
        page.goto(live_server.url("/"), wait_until="networkidle")
        _tell(page, "put chicken caldo on saturday")
        page.wait_for_selector(".ko-tell-option")
        # The recipe question, not the plan-or-move one: the first option must plan.
        expect(page.locator("#ko-tell-result p")).to_have_text("Which one?")
        labels = page.locator(".ko-tell-option").all_inner_texts()
        assert len(labels) >= 2
        page.locator(".ko-tell-option").first.click()
        page.wait_for_selector("#ko-tell-undo")
        assert len(caldos()) == len(before) + 1
        page.click("#ko-tell-undo")
        expect(page.locator("#ko-tell-result")).to_contain_text("Undone.")
        assert caldos() == before
    finally:
        _delete_new_cooks(live_server, saturday, before_ids)
    assert page_errors == []


@covers("/api/command")
def test_remove_asks_first_and_cancel_keeps_the_cook(live_server, page, page_errors):
    name = _a_recipe(live_server)
    sunday = _next(6)
    resp = requests.post(live_server.url("/api/cooks"), timeout=30, json={
        "recipe": name, "week": _iso_week(sunday), "date": sunday.isoformat(), "meal": "dinner",
        "servings_produced": 4})
    assert resp.status_code in (200, 201), resp.text
    cook_id = resp.json()["id"]
    try:
        page.goto(live_server.url(f"/recipe/{quote(name)}"), wait_until="networkidle")
        _tell(page, "take this off sunday")
        page.wait_for_selector("#ko-tell-confirm")
        page.click("#ko-tell-cancel")
        expect(page.locator("#ko-tell-sheet")).to_be_hidden()
        assert _cooks(live_server, name, sunday)
    finally:
        requests.delete(live_server.url(f"/api/cooks/{cook_id}"), timeout=30)
    assert page_errors == []


@covers("/api/command")
def test_escape_closes_the_sheet_and_returns_focus(live_server, page, page_errors):
    page.goto(live_server.url("/"), wait_until="networkidle")
    _tell(page, "zzzz qqqq")
    # A sentence it can't use draws a reason, keeps the sheet open, changes nothing.
    expect(page.locator("#ko-tell-result p")).not_to_be_empty()
    expect(page.locator("#ko-tell-undo")).to_have_count(0)
    expect(page.locator("#ko-tell-sheet")).to_be_visible()

    page.keyboard.press("Escape")
    expect(page.locator("#ko-tell-sheet")).to_be_hidden()
    expect(page.locator("#ko-tell-button")).to_be_focused()
    expect(page.locator("#ko-tell-button")).to_have_attribute("aria-expanded", "false")
    assert page_errors == []


@covers("/api/command")
def test_open_the_planner_navigates(live_server, page, page_errors):
    page.goto(live_server.url("/"), wait_until="networkidle")
    _tell(page, "open the planner")
    page.wait_for_url("**/meal-planner*")
    assert page_errors == []


@covers("/print/week")
def test_print_page_has_no_button(live_server, page):
    resp = page.goto(live_server.url("/print/week"), wait_until="networkidle")
    assert resp is not None and resp.status == 200, "print page did not load"
    assert page.locator("#ko-tell-button").count() == 0


@covers("/review")
def test_button_stays_clear_of_the_inventory_bulk_bar(live_server, page, page_errors):
    """The floating button once sat on /review's bulk ⋮ and swallowed its taps."""
    page.goto(live_server.url("/review"), wait_until="domcontentloaded")
    page.wait_for_selector("#list li .pick", timeout=15_000)
    page.locator("#list li .pick").first.check()
    expect(page.locator("#bulkbar")).to_be_visible()
    expect(page.locator("#bulkkebab")).to_be_visible()

    fab = page.locator("#ko-tell-button").bounding_box()
    kebab = page.locator("#bulkkebab").bounding_box()
    bar = page.locator("#bulkbar").bounding_box()
    assert fab and kebab and bar
    overlaps = (fab["x"] < kebab["x"] + kebab["width"] and kebab["x"] < fab["x"] + fab["width"]
                and fab["y"] < kebab["y"] + kebab["height"] and kebab["y"] < fab["y"] + fab["height"])
    assert not overlaps, f"button {fab} overlaps the bulk menu {kebab}"
    assert fab["y"] + fab["height"] <= bar["y"], f"button {fab} is not above the bulk bar {bar}"
    # And the kebab is really clickable — nothing intercepts it.
    page.locator("#bulkkebab").click(trial=True, timeout=5_000)
    assert page_errors == []


@covers("/api/command")
def test_a_change_that_also_opens_a_page_keeps_undo_until_close(live_server, page, page_errors):
    """A done with Undo and an href waits for the sheet to close before it goes."""
    name = _a_recipe(live_server)
    friday = _next(4)
    before = _cook_ids(live_server, friday)
    try:
        url = live_server.url(f"/recipe/{quote(name)}")
        page.goto(url, wait_until="networkidle")
        _tell(page, "put this on friday and open the planner")
        page.wait_for_selector("#ko-tell-undo")
        assert _cooks(live_server, name, friday)
        # Still here, with Undo reachable.
        page.wait_for_timeout(500)
        assert page.url == url
        expect(page.locator("#ko-tell-undo")).to_be_visible()

        page.click("#ko-tell-close")
        page.wait_for_url("**/meal-planner*")
    finally:
        _delete_new_cooks(live_server, friday, before)
    assert page_errors == []


def test_server_error_says_nothing_changed_and_keeps_the_sentence(live_server, page, page_errors):
    page.route("**/api/command", lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": "boom"}'))
    page.goto(live_server.url("/"), wait_until="networkidle")
    _tell(page, "put tacos on monday")
    expect(page.locator("#ko-tell-result")).to_contain_text(
        "Couldn't reach KitchenOS — nothing was changed.")
    expect(page.locator("#ko-tell-input")).to_have_value("put tacos on monday")
    # The browser logs the faked 500 itself; anything else is a real error.
    assert [e for e in page_errors if "status of 500" not in e] == []


def test_server_reason_is_drawn_as_text_never_html(live_server, page, page_errors):
    page.route("**/api/command", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body='{"status": "failed", "reason": "<b>x</b>"}'))
    page.goto(live_server.url("/"), wait_until="networkidle")
    _tell(page, "anything")
    expect(page.locator("#ko-tell-result")).to_contain_text("<b>x</b>")
    assert page.locator("#ko-tell-result b").count() == 0
    assert page_errors == []
