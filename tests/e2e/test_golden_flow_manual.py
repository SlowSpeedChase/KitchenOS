"""Golden flow, track B: planning a week by hand on the iPad planner."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from tests.e2e import _golden_ui as ui
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


@golden_step("GF-B1", "GF-B2", "GF-B3", "GF-B4")
@covers("/meal-planner", "/api/cooks", "/api/cooks/<int:cook_id>/move")
def test_a_week_is_planned_and_rearranged_by_tapping(live_server, page, page_errors):
    week, wednesday = unique_week(42)
    thursday = (date.fromisoformat(wednesday) + timedelta(days=1)).isoformat()
    friday = (date.fromisoformat(wednesday) + timedelta(days=2)).isoformat()
    page.set_viewport_size(ui.IPAD_PORTRAIT)
    page.goto(live_server.url(f"{ui.PLANNER}?touch=1&week={week}"),
              wait_until="domcontentloaded")
    page.wait_for_selector(ui.GRID, timeout=15_000)
    # buildGrid() paints "—" placeholders before init() has fetched anything.
    page.wait_for_selector("#loading.hidden", state="attached", timeout=30_000)

    # GF-B1: an empty week shows no cards and no day totals.
    assert page.locator(ui.CARD).count() == 0, "the fresh week is not empty"
    for day in DAYS:
        expect(page.locator(ui.totals(day)),
               f"{day} shows a total on an empty week").to_have_text("—")

    # GF-B2: the library is searchable and shows what a meal costs in macros.
    page.fill(ui.LIBRARY_SEARCH, "garlic tofu")
    card = page.locator(ui.LIBRARY_CARD).first
    card.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in card.inner_text()
    assert card.locator(ui.LIBRARY_CARD_MACROS).inner_text().strip(), \
        "the library card shows no macros to choose by"

    # GF-B3: tap the recipe, then tap the slot.
    card.click()
    page.wait_for_selector(ui.ASSIGN_BAR_OPEN)
    page.locator(ui.cell("Thursday", "dinner")).click()

    # GF-B3: it lands on the plan, on screen, in the day's totals and in the ledger.
    placed = page.locator(f'{ui.cell("Thursday", "dinner")} {ui.COOK_CARD}')
    placed.first.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in placed.first.inner_text()
    thu_total = page.locator(f'{ui.totals("Thursday")} {ui.TOTALS_KCAL}')
    expect(thu_total, "placing a meal did not move Thursday's totals") \
        .to_contain_text("kcal")
    thu_kcal = thu_total.inner_text().strip()
    assert int(re.search(r"\d+", thu_kcal).group()) > 0, \
        f"Thursday's total is not a real number: {thu_kcal!r}"

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ?", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", thursday, "dinner")]
    plan_file = live_server.vault / "Meal Plans" / f"{week}.md"
    assert plan_file.exists() and "Creamy Garlic Tofu" in plan_file.read_text(), \
        "placing the meal did not rewrite the week's plan file"

    # GF-B4: tap the card (touch mode hides the corner menu), move it to Friday lunch.
    # The name link is pointer-events:none under touch, so the tap lands on the card
    # at the name's own position.
    name = placed.first.locator(".grid-card-name")
    name.scroll_into_view_if_needed()
    box = name.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    move_btn = page.get_by_role("button", name=ui.SHEET_MOVE)
    expect(move_btn, "tapping the card did not open its sheet").to_be_visible()
    move_btn.click()
    page.wait_for_selector(ui.ASSIGN_BAR_OPEN)
    with page.expect_response(
            lambda r: r.url.endswith("/move") and r.request.method == "POST") as resp:
        page.locator(ui.cell("Friday", "lunch")).click()
    assert resp.value.ok

    page.locator(f'{ui.cell("Friday", "lunch")} {ui.COOK_CARD}').first.wait_for(timeout=10_000)
    assert page.locator(f'{ui.cell("Thursday", "dinner")} {ui.COOK_CARD}').count() == 0
    fri_total = page.locator(f'{ui.totals("Friday")} {ui.TOTALS_KCAL}')
    expect(fri_total, "the move did not show in Friday's total") \
        .to_have_text(thu_kcal)
    expect(page.locator(ui.totals("Thursday")),
           "the move did not clear Thursday's total").to_have_text("—")

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ?", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", friday, "lunch")]
    assert page_errors == [], f"planner raised: {page_errors}"
