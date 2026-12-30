"""Food made for other people: marked in the planner, tagged everywhere, not eaten."""
from __future__ import annotations

import re

import pytest
import requests
from playwright.sync_api import expect

from tests.e2e._golden_ui import IPAD_PORTRAIT
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

# The totals fixture pins the server's clock to Friday 2026-12-11. Saturday's
# snack is empty there, and Total Oats is 301 kcal a serving.
WEEK, DAY = "2026-W50", "2026-12-12"
CARD = '.grid-cell[data-day="Saturday"][data-meal="snack"] .cook-card'


def _board(server):
    return requests.get(server.url(f"/api/week-board/{WEEK}"), timeout=30).json()


def _cook(server, cook_id):
    return next(c for c in _board(server)["cooks"] if c["id"] == cook_id)


@pytest.fixture
def oats(totals_server):
    made = requests.post(totals_server.url("/api/cooks"), timeout=30, json={
        "recipe": "Total Oats", "week": WEEK, "date": DAY, "meal": "snack",
        "scale": 1.0, "servings_produced": 24, "initial_placement_count": 1})
    assert made.status_code == 201, made.text
    yield made.json()["id"]
    requests.delete(totals_server.url(f"/api/cooks/{made.json()['id']}"), timeout=30)


def _saves(page):
    return page.expect_response(
        lambda r: r.request.method == "PATCH" and "/api/cooks/" in r.url)


@covers("/meal-planner", "/api/cooks/<int:cook_id>", "/api/week-board/<week>")
def test_mark_a_cook_for_others_in_the_planner(totals_server, oats, page, page_errors):
    before = _board(totals_server)["day_totals"][DAY]["calories"]
    page.set_viewport_size(IPAD_PORTRAIT)
    page.goto(totals_server.url(f"/meal-planner?week={WEEK}"), wait_until="domcontentloaded")
    card = page.locator(CARD)
    card.locator(".card-menu-btn").click()
    with _saves(page):
        page.get_by_role("button", name="Making this for others", exact=True).click()
    expect(card.locator(".for-others-tag")).to_have_text("For others")
    assert _cook(totals_server, oats)["placements"] == []
    assert _board(totals_server)["day_totals"][DAY]["calories"] == before - 301
    cell = page.locator('.grid-cell[data-day="Saturday"][data-meal="snack"]')
    expect(cell.locator(".serving-chip")).to_have_count(0)

    card.locator(".card-menu-btn").click()
    more = page.get_by_role("button", name="Eat one more serving", exact=True)
    for n in (1, 2):
        with _saves(page):
            more.click()
        expect(page.locator(".for-others-count")).to_have_text(str(n))
    assert _board(totals_server)["day_totals"][DAY]["calories"] == before + 301
    assert _cook(totals_server, oats)["for_others_servings"] == 22

    with _saves(page):
        page.get_by_role("button", name="Put back on my plan", exact=True).click()
    expect(card.locator(".for-others-tag")).to_have_count(0)
    assert _cook(totals_server, oats)["unassigned"] == 23
    assert page_errors == []


@covers("/", "/meal-calendar", "/print/week")
def test_every_page_tags_it(totals_server, oats, page, page_errors):
    marked = requests.patch(totals_server.url(f"/api/cooks/{oats}"), timeout=30,
                            json={"for_others": True})
    assert marked.status_code == 200, marked.text

    page.goto(totals_server.url(f"/meal-calendar?week={WEEK}"), wait_until="networkidle")
    day = page.locator(f'.day[data-date="{DAY}"]')
    expect(day.locator(".meal", has_text="Total Oats").locator(".tag")).to_have_text("for others")

    page.goto(totals_server.url("/meal-calendar?start=2026-12-11"), wait_until="networkidle")
    window_day = page.locator(f'[data-date="{DAY}"]')
    expect(window_day.locator(".tag", has_text="for others")).to_have_count(1)

    page.goto(totals_server.url(f"/meal-planner?week={WEEK}&view=calendar"),
              wait_until="networkidle")
    expect(page.locator(".pc-planned-meal", has_text="Total Oats · snack · for others")) \
        .to_have_count(1)

    page.goto(totals_server.url(f"/?week={WEEK}"), wait_until="networkidle")
    row = page.locator(f'#meals-body .day[data-date="{DAY}"] button.meal', has_text="Total Oats")
    expect(row.locator(".tag")).to_contain_text("for others")

    # The month view shows dinners only.
    moved = requests.patch(totals_server.url(f"/api/cooks/{oats}"), timeout=30,
                           json={"meal": "dinner"})
    assert moved.status_code == 200, moved.text
    page.goto(totals_server.url(f"/?week={WEEK}"), wait_until="networkidle")
    page.locator("#view-month").click()
    cell = page.locator('.month .cell[aria-label^="Saturday, December 12"]')
    expect(cell.locator(".dish", has_text="Total Oats")).to_have_text("Total Oats (for others)")
    expect(cell).to_have_attribute("aria-label", re.compile(r"Total Oats \(for others\)"))

    page.goto(totals_server.url("/print/week?start=2026-12-11"), wait_until="networkidle")
    expect(page.locator(f'tr[data-date="{DAY}"]')).to_contain_text("Total Oats (for others)")
    assert page_errors == []


@covers("/meal-planner", "/api/planning-calendar/<week>", "/api/cooks/<int:cook_id>/schedule")
def test_scheduling_a_for_others_cook_eats_nothing(totals_server, oats, page, page_errors):
    # A new cook always gets a day, so take it away to reach the scheduling form.
    for change in ({"for_others": True}, {"date": None, "meal": None}):
        changed = requests.patch(totals_server.url(f"/api/cooks/{oats}"), timeout=30,
                                 json=change)
        assert changed.status_code == 200, changed.text
    assert _cook(totals_server, oats)["placements"] == []

    page.goto(totals_server.url(f"/meal-planner?week={WEEK}&view=calendar"),
              wait_until="networkidle")
    tray = page.locator(".pc-meal", has_text="Total Oats")
    tray.get_by_role("button", name="Choose cooking time", exact=True).click()
    expect(page.get_by_label("Servings to eat", exact=True)).to_have_value("0")
    page.get_by_label("Timezone", exact=True).fill("America/Chicago")
    page.get_by_role("button", name="Schedule meal", exact=True).click()
    expect(page.get_by_text("Meal scheduled.", exact=True)).to_be_visible()

    cook = _cook(totals_server, oats)
    assert (cook["date"], cook["meal"]) == ("2026-12-07", "dinner")
    assert cook["placements"] == []
    assert page_errors == []


@covers("/meal-planner")
def test_phone_menu_is_not_covered_by_the_tab_bar(totals_server, oats, page, page_errors):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(totals_server.url(f"/meal-planner?week={WEEK}&touch=1"), wait_until="networkidle")
    page.locator(CARD).click(position={"x": 8, "y": 8})
    # Each click fails if another element sits on top of the button.
    page.get_by_role("button", name="Not again", exact=True).click(trial=True)
    page.locator("#card-sheet-cancel").click(timeout=5000)
    expect(page.locator("#card-sheet-backdrop")).not_to_be_visible()
    assert page_errors == []


@covers("/meal-planner")
def test_tag_fits_on_a_photo_card(totals_server, oats, page, page_errors):
    marked = requests.patch(totals_server.url(f"/api/cooks/{oats}"), timeout=30,
                            # Eating some puts a serving chip under the card,
                            # which competes with it for the cell's room.
                            json={"for_others": True, "servings_to_eat": 2})
    assert marked.status_code == 200, marked.text

    # The photo itself doesn't matter, only the layout a card with one gets. The
    # server caches its recipe list, so say so on the way to the page.
    def with_photo(route):
        reply = route.fetch()
        recipes = reply.json()
        for recipe in recipes:
            if recipe["name"] == "Total Oats":
                recipe["image"] = "Total Oats.jpg"
        route.fulfill(response=reply, json=recipes)

    page.route("**/api/recipes*", with_photo)
    page.route("**/images/**", lambda route: route.fulfill(
        content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg"/>'))
    for width, height, query in ((390, 844, "&touch=1"), (820, 1180, "")):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(totals_server.url(f"/meal-planner?week={WEEK}{query}"),
                  wait_until="networkidle")
        card = page.locator(f"{CARD}.has-image")
        box = card.bounding_box()
        name = card.locator(".grid-card-name").bounding_box()
        assert name["y"] >= box["y"], f"name clipped at {width}px: {name} in {box}"
        # Squashed to its minimum height, the card hides part of its contents.
        assert card.evaluate("c => c.scrollHeight <= c.clientHeight + 1"), box
        tag = card.locator(".for-others-tag").bounding_box()
        assert tag["height"] < 24, f"tag wrapped at {width}px: {tag}"
    assert page_errors == []
