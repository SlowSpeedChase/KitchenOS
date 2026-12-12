"""Golden flow, track B: planning a week by hand on the iPad planner."""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from tests.e2e import _golden_ui as ui
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


@golden_step("GF-B1", "GF-B2", "GF-B3", "GF-B4")
@covers("/meal-planner", "/api/cooks", "/api/cooks/<int:cook_id>/move")
def test_a_week_is_planned_and_rearranged_by_tapping(live_server, page, page_errors):
    week, _ = unique_week(42)
    thursday = date.fromisocalendar(2099, 43, 4).isoformat()
    friday = date.fromisocalendar(2099, 43, 5).isoformat()
    page.set_viewport_size(ui.IPAD_PORTRAIT)
    page.goto(live_server.url(f"{ui.PLANNER}?touch=1&week={week}"),
              wait_until="domcontentloaded")
    page.wait_for_selector(ui.GRID, timeout=15_000)

    # GF-B1: an empty week shows no cards and no day totals.
    assert page.locator(ui.CARD).count() == 0, "the fresh week is not empty"
    for day in DAYS:
        assert page.locator(ui.totals(day)).inner_text().strip() == "—", \
            f"{day} shows a total on an empty week"

    # GF-B1: the library is searchable and shows what a meal costs in macros.
    page.fill(ui.LIBRARY_SEARCH, "garlic tofu")
    card = page.locator(ui.LIBRARY_CARD).first
    card.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in card.inner_text()
    assert card.locator(ui.LIBRARY_CARD_MACROS).inner_text().strip(), \
        "the library card shows no macros to choose by"

    # GF-B2: tap the recipe, then tap the slot.
    card.click()
    page.wait_for_selector(ui.ASSIGN_BAR_OPEN)
    page.locator(ui.cell("Thursday", "dinner")).click()

    # GF-B3: it lands on the plan, on screen, in the day's totals and in the ledger.
    placed = page.locator(f'{ui.cell("Thursday", "dinner")} {ui.COOK_CARD}')
    placed.first.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in placed.first.inner_text()
    thu_total = page.locator(f'{ui.totals("Thursday")} {ui.TOTALS_KCAL}')
    assert "kcal" in thu_total.inner_text() and thu_total.inner_text().strip() != "—", \
        "placing a meal did not move Thursday's totals"
    thu_kcal = thu_total.inner_text().strip()

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ?", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", thursday, "dinner")]

    # GF-B4: tap the card (touch mode hides the corner menu), move it to Friday lunch.
    # The name link is pointer-events:none under touch, so the tap lands on the card
    # at the name's own position.
    box = placed.first.locator(".grid-card-name").bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.get_by_role("button", name=ui.SHEET_MOVE).click()
    page.wait_for_selector(ui.ASSIGN_BAR_OPEN)
    with page.expect_response(
            lambda r: r.url.endswith("/move") and r.request.method == "POST") as resp:
        page.locator(ui.cell("Friday", "lunch")).click()
    assert resp.value.ok

    page.locator(f'{ui.cell("Friday", "lunch")} {ui.COOK_CARD}').first.wait_for(timeout=10_000)
    assert page.locator(f'{ui.cell("Thursday", "dinner")} {ui.COOK_CARD}').count() == 0
    fri_total = page.locator(f'{ui.totals("Friday")} {ui.TOTALS_KCAL}')
    assert fri_total.inner_text().strip() == thu_kcal, \
        "the move did not show in Friday's total"
    assert page.locator(ui.totals("Thursday")).inner_text().strip() == "—", \
        "the move did not clear Thursday's total"

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ?", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", friday, "lunch")]
    assert page_errors == [], f"planner raised: {page_errors}"
