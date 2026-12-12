"""Slice 3 of the rolling window: the living shopping list page."""
from __future__ import annotations

import re
import time

import pytest
import requests

from lib.shopping_note import _METADATA, _decode, _encode
from tests.e2e._window import assert_same_window, saved_dates_in_window, window_dates
from tests.e2e.conftest import WINDOW_FACTS, WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

PAGE = "/current/shopping-list?start=today"
NOTE = "Shopping Lists/Next 7 Days.md"
API = "/api/shopping-list/saved/rolling"


def _note_path(server):
    return server.vault / NOTE


def _reset(server):
    _note_path(server).unlink(missing_ok=True)


def _rows(page):
    return page.locator(".note li[data-row-id]")


def _row(page, ingredient):
    return _rows(page).filter(has_text=ingredient)


def _saved(server):
    r = requests.get(server.url(API), timeout=30)
    r.raise_for_status()
    return r.json()


def _set_window_start(server, day):
    """Rewrite the stored window_start with the note format's own helpers."""
    path = _note_path(server)
    text = path.read_text(encoding="utf-8")
    meta = _decode(_METADATA.search(text).group(1))
    meta["window_start"] = day
    path.write_text(_METADATA.sub(lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->",
                                  text, count=1), encoding="utf-8")


def _build(server, page):
    """Press "Build the list"; returns the build response's JSON body.

    The page reloads on success, which discards the response body, so the body
    is read inside a route handler before it reaches the page.
    """
    _reset(server)
    seen = []

    def capture(route):
        response = route.fetch()
        seen.append(response.json())
        route.fulfill(response=response)

    page.route("**/generate-shopping-list", capture)
    try:
        page.goto(server.url(PAGE), wait_until="networkidle")
        page.get_by_role("button", name="Build the list").click()
        _rows(page).first.wait_for(timeout=15_000)
        page.wait_for_load_state("networkidle")
    finally:
        page.unroute("**/generate-shopping-list", capture)
    assert len(seen) == 1, seen
    return seen[0]


@covers("/current/shopping-list", "/generate-shopping-list", "/api/shopping-list/saved/<week>")
def test_build_the_list_from_the_empty_state(window_server, page, page_errors):
    body = _build(window_server, page)
    assert body["success"] is True and body["item_count"] > 0
    assert body["window_start"] == WINDOW_TODAY

    texts = [_rows(page).nth(i).inner_text().lower() for i in range(_rows(page).count())]
    assert texts, "the built list is empty"
    joined = "\n".join(texts)
    assert "kidney beans" in joined and "corn tortillas" in joined
    assert "parsnips" not in joined and "coconut milk" not in joined

    # Each row's ingredient maps to the date of the recipe that needs it.
    derived = sorted({when for _, (when, ingredient) in WINDOW_FACTS.items()
                      if ingredient in joined})
    in_data = saved_dates_in_window(window_server, set(window_dates(WINDOW_TODAY)))
    assert in_data
    assert set(derived) <= in_data
    on_screen = re.search(r"Dec 11 - Dec 17, 2026", page.locator(".sub").inner_text())
    assert on_screen
    # The page states the window it covers; check it against the dates it names.
    assert_same_window(WINDOW_TODAY, on_screen=window_dates(WINDOW_TODAY),
                       in_data=in_data, derived=derived)
    assert page.locator("h1").inner_text().strip() == "Next 7 days"
    assert page.locator("#living").get_attribute("data-window-start") == WINDOW_TODAY
    assert not re.search(r"\d{4}-W\d{2}", page.locator("body").inner_text())
    assert page.get_by_text("Whole week").get_attribute("href") == "/current/shopping-list"
    assert page_errors == [], f"living page raised: {page_errors}"


@covers("/current/shopping-list", "/api/shopping-list/saved/<week>/completion")
def test_a_tick_survives_a_reload_and_leaves_the_weekly_note_alone(window_server, page, page_errors):
    _build(window_server, page)
    weekly = window_server.vault / "Shopping Lists" / "2026-W50.md"
    before = weekly.read_bytes() if weekly.exists() else None

    row = _row(page, "kidney beans")
    row.locator("input.tick-box").check()
    page.wait_for_function(
        "() => [...document.querySelectorAll('li')].some(li => /kidney beans/i.test(li.innerText)"
        " && li.classList.contains('done') && !li.classList.contains('saving'))")
    page.reload(wait_until="networkidle")
    assert _row(page, "kidney beans").locator("input.tick-box").is_checked()
    assert not _row(page, "corn tortillas").locator("input.tick-box").is_checked()
    after = weekly.read_bytes() if weekly.exists() else None
    assert after == before
    assert page_errors == [], f"living page raised: {page_errors}"


def _kidney(server):
    return next(r for r in _saved(server)["rows"] if "kidney beans" in r["text"].lower())


@covers("/current/shopping-list", "/api/shopping-list/saved/<week>", "/api/cooks")
def test_a_bigger_need_after_a_tick_comes_back_unticked(window_server, page, page_errors):
    _build(window_server, page)
    _row(page, "kidney beans").locator("input.tick-box").check()
    page.wait_for_function(
        "() => [...document.querySelectorAll('li')].some(li => /kidney beans/i.test(li.innerText)"
        " && li.classList.contains('done') && !li.classList.contains('saving'))")
    ticked = _kidney(window_server)
    assert ticked["completed"] is True

    made = requests.post(window_server.url("/api/cooks"), timeout=30, json={
        "recipe": "Window Chili", "week": "2026-W50", "scale": 1.0, "servings_produced": 2,
        "date": "2026-12-13", "meal": "dinner", "initial_placement_count": 1})
    assert made.status_code == 201, made.text

    # Deterministic wait: poll the saved list until the row's state changes.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        row = _kidney(window_server)
        if row["completed"] is False:
            break
        time.sleep(0.2)
    else:
        pytest.fail("the rolling rebuild never reopened the kidney beans row")

    page.reload(wait_until="networkidle")
    row = _row(page, "kidney beans")
    assert not row.locator("input.tick-box").is_checked()
    text = row.inner_text().lower()
    assert "already bought" in text or "ticked earlier" in text, text
    assert page_errors == [], f"living page raised: {page_errors}"


@covers("/current/shopping-list", "/generate-shopping-list")
def test_a_stale_note_rebuilds_exactly_once(window_server, page, page_errors):
    _build(window_server, page)
    _set_window_start(window_server, "2026-12-10")
    assert _saved(window_server)["window_start"] == "2026-12-10"

    posts = []
    page.on("request", lambda r: posts.append(r.url)
            if r.method == "POST" and r.url.endswith("/generate-shopping-list") else None)
    with page.expect_navigation(wait_until="networkidle"):
        page.goto(window_server.url(PAGE))
    page.wait_for_function(
        "() => document.querySelector('#living').dataset.windowStart === '2026-12-11'",
        timeout=15_000)
    page.wait_for_load_state("networkidle")
    assert len(posts) == 1, posts
    assert page.locator("#living").get_attribute("data-stale") == "false"
    assert _saved(window_server)["window_start"] == WINDOW_TODAY
    assert page_errors == [], f"living page raised: {page_errors}"
