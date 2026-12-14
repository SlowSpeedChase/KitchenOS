"""Slice 3 of the rolling window: the living shopping list page."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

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


def _dates_the_page_states(page):
    """The seven dates the page's window label names, read from the page."""
    label = page.locator(".sub").inner_text()
    m = re.fullmatch(r"\s*(\w{3}) (\d{1,2}) - (\w{3}) (\d{1,2}), (\d{4})\s*", label)
    assert m, f"unreadable window label: {label!r}"
    end = datetime.strptime(f"{m[3]} {m[4]} {m[5]}", "%b %d %Y").date()
    first = end - timedelta(days=6)
    assert (first.strftime("%b"), str(first.day)) == (m[1], m[2]), label
    return [(first + timedelta(days=i)).isoformat() for i in range(7)]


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
    # The page states the window it covers; read the dates from what it shows.
    assert_same_window(WINDOW_TODAY, on_screen=_dates_the_page_states(page),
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
    try:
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
        # Window Chili needs 1 cup; the second cook makes it 2, so 1 cup is extra
        # and the 1 cup already ticked is named as bought.
        assert "extra" in text, text
        assert re.search(r"1 cup kidney beans already bought", text), text
        assert page_errors == [], f"living page raised: {page_errors}"
    finally:
        # The server is module-scoped: later tests must not see this cook.
        cook_id = made.json()["id"]
        gone = requests.delete(window_server.url(f"/api/cooks/{cook_id}"), timeout=30)
        assert gone.status_code in (200, 204), gone.text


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


def _damage_by_duplicating_a_row(server):
    path = _note_path(server)
    lines = path.read_text(encoding="utf-8").splitlines()
    at = next(i for i, line in enumerate(lines) if "kitchenos-item:" in line)
    lines.insert(at, lines[at])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _visible_rows(page):
    return sorted(_rows(page).nth(i).inner_text().strip() for i in range(_rows(page).count()))


def _count_posts(page):
    posts = []
    page.on("request", lambda r: posts.append(r.url)
            if r.method == "POST" and r.url.endswith("/generate-shopping-list") else None)
    return posts


@covers("/current/shopping-list", "/generate-shopping-list")
def test_a_damaged_note_opens_and_repairs_itself_once(window_server, page, page_errors):
    _build(window_server, page)
    original = _visible_rows(page)
    assert original
    _damage_by_duplicating_a_row(window_server)

    # The page as served (no script runs, the GET writes nothing): read here, not
    # in the live DOM, which the page's own repair may already have reloaded.
    served = page.request.get(window_server.url(PAGE)).text()
    assert 'data-stale="true"' in served
    assert "needs repairing" in served

    posts = _count_posts(page)
    page.goto(window_server.url(PAGE))
    page.wait_for_function("() => document.querySelector('#living')"
                           ".dataset.stale === 'false'", timeout=15_000)
    page.wait_for_load_state("networkidle")
    assert len(posts) == 1, posts
    assert "needs repairing" not in page.locator("body").inner_text()
    healthy = _visible_rows(page)
    for line in original:
        assert line in healthy, f"{line!r} was lost in the repair: {healthy}"
    assert _saved(window_server)["window_start"] == WINDOW_TODAY
    # The damaged note's one expected console line: the tick script's first read
    # of the saved list is refused (409) until the repair has run.
    assert all("409" in e for e in page_errors), page_errors


def _stale_note_and_stub(server, page, stub):
    """Build, make the note stale, stub the rebuild POST, open the page."""
    _build(server, page)
    _set_window_start(server, "2026-12-10")
    posts = _count_posts(page)
    page.route("**/generate-shopping-list", stub)
    page.goto(server.url(PAGE))
    return posts


def _assert_error_stays_visible(page, posts):
    page.wait_for_function(
        "() => /Couldn.t update it/.test(document.querySelector('#stale-note').innerText)",
        timeout=15_000)
    page.wait_for_timeout(500)
    message = page.locator("#stale-note").inner_text()
    assert "Dec 10" in message, message          # the day the note was built for
    assert _row(page, "kidney beans").count() == 1   # the stale note stays visible
    assert page.locator("#living").get_attribute("data-stale") == "true"
    assert len(posts) == 1, posts                 # no retry


@covers("/current/shopping-list", "/generate-shopping-list")
def test_a_rebuild_that_reports_failure_keeps_the_stale_note_and_names_its_day(
        window_server, page, page_errors):
    posts = _stale_note_and_stub(window_server, page, lambda route: route.fulfill(
        status=200, content_type="application/json",
        body='{"success": false, "error": "the generator is down"}'))
    _assert_error_stays_visible(page, posts)
    assert "the generator is down" in page.locator("#stale-note").inner_text()


@covers("/current/shopping-list", "/generate-shopping-list")
def test_a_rebuild_that_returns_500_keeps_the_stale_note_and_names_its_day(
        window_server, page, page_errors):
    posts = _stale_note_and_stub(window_server, page, lambda route: route.fulfill(
        status=500, content_type="application/json", body='{"error": "boom"}'))
    _assert_error_stays_visible(page, posts)


@covers("/current/shopping-list", "/generate-shopping-list", "/api/shopping-list/saved/<week>")
def test_a_failed_rebuild_reloads_when_another_tab_already_rebuilt_it(
        window_server, page, page_errors):
    _build(window_server, page)
    # The page is served stale; then another tab rebuilds before this page's POST fails.
    _set_window_start(window_server, "2026-12-10")
    served = []

    def stale_page_then_fresh_note(route):
        route.fulfill(response=route.fetch())
        served.append(1)

    page.route("**/current/shopping-list*", stale_page_then_fresh_note)
    posts = _count_posts(page)

    def fail_after_a_peer_rebuilt(route):
        r = requests.post(window_server.url("/generate-shopping-list"),
                          json={"week": "rolling"}, timeout=60)
        assert r.ok and r.json()["success"] is True
        route.fulfill(status=500, content_type="application/json", body='{"error": "lost the race"}')

    page.route("**/generate-shopping-list", fail_after_a_peer_rebuilt)
    page.goto(window_server.url(PAGE))
    page.wait_for_function("() => document.querySelector('#living').dataset.stale === 'false'",
                           timeout=15_000)
    page.wait_for_load_state("networkidle")
    assert len(served) == 2, "the page should have been reloaded once"
    assert len(posts) == 1, posts
    assert "Couldn't update it" not in page.locator("body").inner_text()
    assert _row(page, "kidney beans").count() == 1
    # The stubbed 500 is the only console noise expected.
    assert all("500" in e for e in page_errors), page_errors


@covers("/generate-shopping-list", "/api/shopping-list/saved/<week>",
        "/api/shopping-list/saved/<week>/completion")
def test_the_connector_builds_reads_and_ticks_the_next_7_days_list(window_server):
    from tests.e2e._connector import run_tools

    _reset(window_server)
    (built, first) = run_tools(window_server, [
        ["generate_shopping_list", {"week": "rolling"}],
        ["get_shopping_list", {"week": "rolling"}],
    ])
    assert built.startswith("Shopping list generated:") and "Dec 11 - Dec 17, 2026" in built, built
    low = first.lower()
    assert "kidney beans" in low and "corn tortillas" in low, first
    assert "parsnips" not in low and "coconut milk" not in low, first
    assert re.search(r"\[ \] .*kidney beans", low)

    (ticked, again) = run_tools(window_server, [
        ["check_off_shopping_item", {"item": "kidney beans", "week": "rolling"}],
        ["get_shopping_list", {"week": "rolling"}],
    ])
    assert ticked.startswith("Checked off:") and "kidney beans" in ticked.lower(), ticked
    assert re.search(r"\[x\] .*kidney beans", again.lower()), again
    assert re.search(r"\[ \] .*corn tortillas", again.lower()), again
    assert _kidney(window_server)["completed"] is True


@covers("/generate-shopping-list", "/api/shopping-list/saved/<week>",
        "/api/shopping-list/saved/<week>/items", "/api/shopping-list/saved/<week>/completion")
def test_the_connector_ticks_one_of_two_rows_with_the_same_text_by_handle(window_server):
    """The W51 report: a staple fallback row and a plain row both read "frozen potstickers"."""
    from tests.e2e._connector import run_tools

    _reset(window_server)
    # The scratch inventory is short of the potstickers staple, so the build
    # has a fallback row; the one-off add lands beside it (no rebuild yet).
    run_tools(window_server, [["generate_shopping_list", {"week": "rolling"}]])
    run_tools(window_server, [
        ["add_shopping_item", {"item": "frozen potstickers", "week": "rolling"}]])
    (listing,) = run_tools(window_server, [["get_shopping_list", {"week": "rolling"}]])
    fb = re.search(r"- \[ \] (#\d+) frozen potstickers \(fallback\)", listing)
    plain = re.search(r"- \[ \] (#\d+) frozen potstickers$", listing, re.M)
    assert fb and plain, listing

    (ambiguous,) = run_tools(window_server, [
        ["check_off_shopping_item", {"item": "frozen potstickers", "week": "rolling"}]])
    assert "matches 2 rows" in ambiguous, ambiguous
    assert f"- {fb.group(1)} frozen potstickers (fallback) [unchecked]" in ambiguous, ambiguous
    assert f"- {plain.group(1)} frozen potstickers [unchecked]" in ambiguous, ambiguous

    (ticked, after) = run_tools(window_server, [
        ["check_off_shopping_item", {"item": f"{plain.group(1)} frozen potstickers", "week": "rolling"}],
        ["get_shopping_list", {"week": "rolling"}],
    ])
    assert ticked.startswith("Checked off: frozen potstickers"), ticked
    assert f"[x] {plain.group(1)} frozen potstickers\n" in after + "\n", after
    assert f"[ ] {fb.group(1)} frozen potstickers (fallback)" in after, after

    (by_tag, after_tag) = run_tools(window_server, [
        ["check_off_shopping_item", {"item": "frozen potstickers (fallback)", "week": "rolling"}],
        ["get_shopping_list", {"week": "rolling"}],
    ])
    assert by_tag.startswith("Checked off: frozen potstickers"), by_tag
    assert f"[x] {fb.group(1)} frozen potstickers (fallback)" in after_tag, after_tag

    # Rebuilding does not ask for the item twice: the plain row covers the
    # staple, and the ticked fallback row is never removed.
    run_tools(window_server, [["generate_shopping_list", {"week": "rolling"}]])
    pots = [r for r in _saved(window_server)["rows"] if "potstickers" in r["text"]]
    assert sorted((r["tag"], r["completed"]) for r in pots if r["tag"]) == [("fallback", True)]
    assert len(pots) == 2


@covers("/generate-shopping-list", "/api/shopping-list/saved/<week>")
def test_the_connector_rebuilds_a_stale_list_before_reading_it(window_server):
    from tests.e2e._connector import run_tools

    _reset(window_server)
    (built,) = run_tools(window_server, [["generate_shopping_list", {"week": "rolling"}]])
    assert built.startswith("Shopping list generated:"), built
    _set_window_start(window_server, "2026-12-10")
    assert _saved(window_server)["stale"] is True

    (read,) = run_tools(window_server, [["get_shopping_list", {"week": "rolling"}]])
    assert "could not update" not in read, read
    assert "kidney beans" in read.lower(), read
    saved = _saved(window_server)
    assert saved["window_start"] == WINDOW_TODAY and saved["stale"] is False
