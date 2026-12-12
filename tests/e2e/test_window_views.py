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


def _calendar_cards(page):
    cards = page.locator("article.day[data-date]")
    cards.first.wait_for(timeout=10_000)
    return cards


@covers("/meal-calendar")
def test_meal_calendar_arrows_survive_a_failed_window_fetch(window_server, page):
    page.route("**/api/window*", lambda route: route.abort())
    page.goto(window_server.url("/meal-calendar?start=2026-12-11"), wait_until="networkidle")

    page.locator("#days .error").wait_for(timeout=10_000)
    assert "load" in page.locator("#days .error").inner_text()
    assert page.locator("#prev-week").get_attribute("href") == "/meal-calendar?start=2026-12-04"
    assert page.locator("#next-week").get_attribute("href") == "/meal-calendar?start=2026-12-18"
    assert page.locator("#this-week").get_attribute("href") == "/meal-calendar?start=today"


@covers("/meal-calendar")
def test_meal_calendar_start_shows_the_window(window_server, page, page_errors):
    page.goto(window_server.url("/meal-calendar?start=today"), wait_until="networkidle")
    cards = _calendar_cards(page)

    on_screen = [cards.nth(i).get_attribute("data-date") for i in range(cards.count())]
    meal_dates: dict[str, str] = {}
    for i in range(cards.count()):
        card = cards.nth(i)
        for a in card.locator("a.recipe").all():
            meal_dates[a.inner_text().strip()] = card.get_attribute("data-date")

    window = set(window_dates(WINDOW_TODAY))
    in_data = saved_dates_in_window(window_server, window)
    assert in_data, "the fixture saved nothing inside the window"
    derived = sorted(set(meal_dates.values()))
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)
    assert set(derived) == in_data

    assert meal_dates.get("Window Chili") == "2026-12-12"
    assert meal_dates.get("Window Tacos") == "2026-12-15"  # markdown-owned week
    assert "Past Stew" not in meal_dates and "Later Curry" not in meal_dates

    assert page.locator("article.day.today").get_attribute("data-date") == WINDOW_TODAY
    assert page.locator("#week-label").inner_text().strip() == "Dec 11 - Dec 17, 2026"
    assert not re.search(r"\d{4}-W\d{2}", page.locator("body").inner_text())

    assert page.locator("#edit-link").get_attribute("href") == "/meal-planner?week=2026-W50"
    assert page.locator("#whole-week").get_attribute("href") == "/meal-calendar?week=2026-W50"
    assert page.locator("#this-week").get_attribute("href") == "/meal-calendar?start=today"
    assert page.locator("#next-week").get_attribute("href") == "/meal-calendar?start=2026-12-18"
    assert page.locator("#prev-week").get_attribute("href") == "/meal-calendar?start=2026-12-04"
    assert page_errors == [], f"meal calendar raised: {page_errors}"


@covers("/meal-calendar")
def test_meal_calendar_window_ignores_the_browser_clock(window_server, browser):
    context = browser.new_context()
    page = context.new_page()
    try:
        page.clock.install(time="2030-03-05T10:00:00")
        page.goto(window_server.url("/meal-calendar?start=today"), wait_until="networkidle")
        cards = _calendar_cards(page)
        on_screen = [cards.nth(i).get_attribute("data-date") for i in range(cards.count())]
        assert on_screen == window_dates(WINDOW_TODAY)
        assert page.locator("article.day.today").get_attribute("data-date") == WINDOW_TODAY
    finally:
        context.close()


@covers("/meal-calendar")
def test_meal_calendar_week_view_links_to_the_window(window_server, page, page_errors):
    page.goto(window_server.url("/meal-calendar?week=2026-W50"), wait_until="networkidle")
    link = page.get_by_text("Next 7 days")
    link.wait_for(timeout=10_000)
    assert link.get_attribute("href") == "/meal-calendar?start=today"


@covers("/current/meal-plan")
def test_current_meal_plan_start_shows_the_window(window_server, page, page_errors):
    page.goto(window_server.url("/current/meal-plan?start=today"), wait_until="networkidle")
    days = page.locator("[data-date]")
    days.first.wait_for(timeout=10_000)

    on_screen = [days.nth(i).get_attribute("data-date") for i in range(days.count())]
    meal_dates: dict[str, str] = {}
    for i in range(days.count()):
        day = days.nth(i)
        for a in day.locator("a.wl").all():
            meal_dates[a.inner_text().strip()] = day.get_attribute("data-date")

    window = set(window_dates(WINDOW_TODAY))
    in_data = saved_dates_in_window(window_server, window)
    assert in_data, "the fixture saved nothing inside the window"
    derived = sorted(set(meal_dates.values()))
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)
    assert set(derived) == in_data

    assert meal_dates.get("Window Chili") == "2026-12-12"
    assert meal_dates.get("Window Tacos") == "2026-12-15"
    assert "Past Stew" not in meal_dates and "Later Curry" not in meal_dates

    assert page.locator(".sub").inner_text().strip() == "Dec 11 - Dec 17, 2026"
    assert not re.search(r"\d{4}-W\d{2}", page.locator("body").inner_text())
    assert page.get_by_text("Next 7 days →").get_attribute("href") == \
        "/current/meal-plan?start=2026-12-18"
    assert page.get_by_text("Whole week").get_attribute("href") == \
        "/current/meal-plan?week=2026-W50"
    assert page.get_by_text("Today", exact=True).get_attribute("href") == \
        "/current/meal-plan?start=today"

    # No button posts to the shopping-list generator from the window page.
    assert page.locator("button.gen, [data-week], a[href*='generate-shopping-list']").count() == 0
    assert page_errors == [], f"meal plan raised: {page_errors}"


def _prep_rows(page):
    rows = page.locator(".task[data-date]")
    return [(rows.nth(i).get_attribute("data-task-id"),
             rows.nth(i).get_attribute("data-week"),
             rows.nth(i).get_attribute("data-date"),
             rows.nth(i).locator(".meta").inner_text()) for i in range(rows.count())]


@covers("/prep")
def test_prep_start_shows_the_window(window_server, page, page_errors):
    page.goto(window_server.url("/prep?start=today"), wait_until="networkidle")
    page.locator(".task").first.wait_for(timeout=10_000)

    on_screen = page.locator("#window").get_attribute("data-dates").split(",")
    rows = _prep_rows(page)
    window = set(window_dates(WINDOW_TODAY))
    in_data = saved_dates_in_window(window_server, window)
    assert in_data, "the fixture saved nothing inside the window"
    derived = sorted({date for _, _, date, _ in rows})
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)
    assert set(derived) == in_data

    by_recipe = {meta.split(" · ")[0]: (week, date) for _, week, date, meta in rows}
    assert by_recipe.get("Window Chili") == ("2026-W50", "2026-12-12")
    assert by_recipe.get("Window Tacos") == ("2026-W51", "2026-12-15")
    assert "Past Stew" not in by_recipe and "Later Curry" not in by_recipe

    assert page.locator(".sub").inner_text().strip() == "Dec 11 - Dec 17, 2026"
    assert page.locator("#send-reminders").count() == 0
    assert not re.search(r"\d{4}-W\d{2}", page.locator("body").inner_text())
    assert page.get_by_text("Next 7 days →").get_attribute("href") == \
        "/prep?start=2026-12-18"
    assert page.get_by_text("Today", exact=True).get_attribute("href") == \
        "/prep?start=today"
    assert page_errors == []


@covers("/prep")
def test_prep_week_view_links_to_the_window(window_server, page, page_errors):
    page.goto(window_server.url("/prep"), wait_until="networkidle")
    assert page.get_by_text("Next 7 days").get_attribute("href") == "/prep?start=today"
    assert page_errors == []


@covers("/prep", "/api/tasks/<week>/<task_id>/done")
def test_prep_tick_goes_to_the_week_that_owns_the_task(window_server, page, page_errors):
    w50 = window_server.vault / "Meal Plans" / "2026-W50.tasks.json"
    w51 = window_server.vault / "Meal Plans" / "2026-W51.tasks.json"
    w50_before = w50.read_bytes()
    assert not w51.exists(), "the markdown-owned week starts with no sidecar"

    page.goto(window_server.url("/prep?start=today"), wait_until="networkidle")
    # W51 has meals but no saved tasks: the page says its steps are a draft.
    assert "built yet" in page.locator("#window").inner_text()
    row = page.locator(".task[data-week='2026-W51']", has_text="Window Tacos")
    task_id = row.get_attribute("data-task-id")
    assert "done" not in (row.get_attribute("class") or "")

    with page.expect_request(
            lambda r: r.method == "POST" and "/done" in r.url) as sent:
        row.click()
    assert sent.value.url.endswith(f"/api/tasks/2026-W51/{task_id}/done")
    sent.value.response()  # the write has been answered before we reload
    page.wait_for_timeout(300)

    page.reload(wait_until="networkidle")
    after = page.locator(f".task[data-week='2026-W51'][data-task-id='{task_id}']")
    assert "done" in (after.get_attribute("class") or ""), "the tick did not persist"
    assert after.locator("input").is_checked()
    assert w51.exists() and w50.read_bytes() == w50_before, "only the owning week changed"
    assert "built yet" not in page.locator("#window").inner_text()
    # The other week's row is untouched.
    chili = page.locator(".task[data-week='2026-W50']", has_text="Window Chili")
    assert "done" not in (chili.get_attribute("class") or "")
    assert page_errors == []


def test_connector_get_meal_plan_start_today_returns_the_window(window_server):
    from tests.e2e._connector import run_tools
    (out,) = run_tools(window_server, [("get_meal_plan", {"start": "today"})])
    assert not out.startswith("Error"), out
    import json
    payload = json.loads(out)

    on_screen = payload["dates"]
    by_date = {d["date"]: [m["name"] for m in d["meals"]] for d in payload["days"]}
    assert on_screen == window_dates(WINDOW_TODAY)
    assert "Window Chili" in by_date["2026-12-12"]
    assert "Window Tacos" in by_date["2026-12-15"]
    everything = {n for names in by_date.values() for n in names}
    assert "Past Stew" not in everything and "Later Curry" not in everything

    in_data = saved_dates_in_window(window_server, set(window_dates(WINDOW_TODAY)))
    derived = [d for d, names in by_date.items() if names]
    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)
