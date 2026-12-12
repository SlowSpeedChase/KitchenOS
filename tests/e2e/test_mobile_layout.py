"""iPhone layout: every tab's page at iPhone 14 size (390x844, touch, DPR 3).

Each page is checked for the phone contract, and a screenshot of it is written
to ``test-results/iphone14/`` so a human can look at what the assertions
passed. The screenshots are a record, not a pixel baseline: the vault copy's
week changes with the calendar, so a golden image would fail every Monday.

The contract (static/mobile.css, below 640px):
  * a viewport meta with width=device-width — and no sideways scrolling;
  * the bottom tab bar (Plan, List, Inventory, Recipes), current tab marked;
  * every visible control at least 44x44;
  * no text field under 16px, so iOS doesn't zoom on focus;
  * the planner's week is one column, a day at a time, top to bottom.

Desktop must be unchanged, so the last tests re-open pages at 1280px and
check the tab bar is gone and the planner is still a 7-column grid.

Run:  .venv/bin/pytest tests/e2e/test_mobile_layout.py -m e2e -v
"""
from __future__ import annotations

from pathlib import Path

import pytest
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

SHOTS = Path(__file__).resolve().parents[2] / "test-results" / "iphone14"

#: (page, which tab should be current, screenshot name)
TAB_PAGES = [
    ("/meal-planner", "Plan", "plan"),
    ("/current/shopping-list", "List", "shopping-list"),
    ("/review", "Inventory", "inventory"),
    ("/cook-now", "Recipes", "recipes"),
]

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

#: Visible controls under 44px on either side. pointer-events:none elements are
#: not targets (the planner's recipe titles pass taps through to their card).
_SMALL_TARGETS_JS = """() => {
  const sel = 'button, select, summary, [role=button], input:not([type=hidden]), a.ko-tab, label.tick';
  return [...document.querySelectorAll(sel)].filter(e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    if (r.width === 0 || r.height === 0 || s.visibility === 'hidden') return false;
    if (s.pointerEvents === 'none' || e.closest('[popover]:not(:popover-open)')) return false;
    // Off-screen controls (a collapsed shelf, a closed sheet) aren't tappable.
    if (r.bottom <= 0 || r.top >= innerHeight) return false;
    return r.width < 44 || r.height < 44;
  }).map(e => `${e.tagName.toLowerCase()}.${e.className} ${Math.round(e.getBoundingClientRect().width)}x${Math.round(e.getBoundingClientRect().height)}`);
}"""

_SMALL_FIELDS_JS = """() => [...document.querySelectorAll('input, select, textarea')]
  .filter(e => !['checkbox', 'radio', 'range', 'hidden'].includes(e.type))
  .filter(e => e.getBoundingClientRect().width > 0)
  .filter(e => parseFloat(getComputedStyle(e).fontSize) < 16)
  .map(e => `${e.tagName.toLowerCase()}#${e.id} ${getComputedStyle(e).fontSize}`)"""


@pytest.fixture
def iphone(browser, playwright):
    device = {k: v for k, v in playwright.devices["iPhone 14"].items()
              if k != "default_browser_type"}
    context = browser.new_context(**device)
    yield context
    context.close()


@pytest.fixture
def desktop(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    yield context
    context.close()


def _open(context, live_server, path):
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(live_server.url(path), wait_until="networkidle")
    page.wait_for_timeout(300)  # let render-after-fetch settle
    return page, errors


@covers("/meal-planner", "/current/shopping-list", "/review", "/cook-now")
@pytest.mark.parametrize("path,tab,name", TAB_PAGES, ids=[n for _, _, n in TAB_PAGES])
def test_page_meets_the_phone_contract(iphone, live_server, path, tab, name):
    page, errors = _open(iphone, live_server, path)
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"))

    viewport = page.get_attribute('meta[name="viewport"]', "content") or ""
    assert "width=device-width" in viewport and "initial-scale=1" in viewport

    widths = page.evaluate("[document.documentElement.scrollWidth, innerWidth]")
    assert widths[0] <= widths[1], f"{path} scrolls sideways: {widths}"

    bar = page.locator("nav.ko-tabbar")
    assert bar.is_visible()
    labels = bar.locator(".ko-tab-label")
    assert labels.all_inner_texts() == ["Plan", "List", "Inventory", "Recipes"]
    assert bar.locator('a[aria-current="page"] .ko-tab-label').inner_text() == tab
    box = bar.bounding_box()
    assert box["y"] + box["height"] == pytest.approx(page.evaluate("innerHeight"), abs=1), \
        "tab bar not on the bottom edge"

    assert page.evaluate(_SMALL_TARGETS_JS) == []
    assert page.evaluate(_SMALL_FIELDS_JS) == []
    assert errors == []


@covers("/meal-planner")
def test_planner_week_is_a_vertical_day_list(iphone, live_server):
    page, _ = _open(iphone, live_server, "/meal-planner")
    columns = page.evaluate(
        "getComputedStyle(document.getElementById('grid')).gridTemplateColumns.split(' ').length")
    assert columns == 1

    # Each day's header sits above that day's four meals and its totals, and
    # every day sits below the one before it. Measured from the top of the
    # list: the headers are sticky, so a scrolled list pins one over its meals.
    page.evaluate("document.querySelector('.grid-container').scrollTop = 0")
    tops = page.evaluate("""(days) => days.map(d => {
        const y = sel => document.querySelector(sel).getBoundingClientRect().top;
        return {header: y(`.day-header[data-day="${d}"]`),
                meals: ['breakfast','lunch','snack','dinner'].map(
                    m => y(`.grid-cell[data-day="${d}"][data-meal="${m}"]`)),
                totals: y(`.totals-cell[data-day="${d}"]`)};
    })""", DAYS)
    for day, t in zip(DAYS, tops):
        assert t["header"] < t["meals"][0] < t["meals"][1] < t["meals"][2] \
            < t["meals"][3] < t["totals"], day
    for before, after in zip(tops, tops[1:]):
        assert before["totals"] < after["header"]

    # Slots span the phone, not a seventh of it.
    width = page.evaluate(
        "document.querySelector('.grid-cell[data-meal=\"dinner\"]').getBoundingClientRect().width")
    assert width > 300

    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "plan-monday.png"))


@covers("/current/shopping-list", "/api/shopping-list/saved/<week>/completion")
def test_shopping_list_has_large_checkboxes_that_write_to_the_note(iphone, live_server):
    page, _ = _open(iphone, live_server, "/current/shopping-list")
    boxes = page.locator(".note li[data-row-id] input.tick-box")
    if boxes.count() == 0:
        pytest.skip("no saved shopping list with item ids for this week in the vault copy")

    first = boxes.first
    size = first.bounding_box()
    assert size["width"] >= 44 and size["height"] >= 44
    row = page.locator(".note li[data-row-id]").first
    assert row.bounding_box()["height"] >= 44

    week = page.evaluate("window.kitchenosContext().week")
    note = live_server.vault / "Shopping Lists" / f"{week}.md"
    row_id = row.get_attribute("data-row-id")
    was = first.is_checked()

    def note_line():
        return next(l for l in note.read_text().splitlines() if row_id in l)

    # Tap the row's text, not the box: the whole row is the label.
    with page.expect_response(lambda r: r.url.endswith("/completion")) as resp:
        row.locator("label.tick span").click()
    assert resp.value.ok
    assert first.is_checked() is (not was)
    assert ("- [x]" in note_line()) is (not was)

    with page.expect_response(lambda r: r.url.endswith("/completion")):
        first.click()
    assert first.is_checked() is was
    assert ("- [x]" in note_line()) is was


@covers("/meal-planner", "/current/shopping-list", "/review", "/cook-now")
@pytest.mark.parametrize("path", [p for p, _, _ in TAB_PAGES])
def test_desktop_has_no_tab_bar(desktop, live_server, path):
    page, _ = _open(desktop, live_server, path)
    assert not page.locator("nav.ko-tabbar").is_visible()


@covers("/meal-planner")
def test_desktop_planner_is_still_a_week_grid(desktop, live_server):
    page, _ = _open(desktop, live_server, "/meal-planner")
    columns = page.evaluate(
        "getComputedStyle(document.getElementById('grid')).gridTemplateColumns.split(' ').length")
    assert columns == 7
    mon = page.locator('.day-header[data-day="Monday"]').bounding_box()
    tue = page.locator('.day-header[data-day="Tuesday"]').bounding_box()
    assert mon["y"] == pytest.approx(tue["y"]) and tue["x"] > mon["x"]
