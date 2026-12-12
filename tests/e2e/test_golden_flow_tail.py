"""Golden flow, the tail both tracks share: shop, tick, cook, put away, judge.

Rows GF-T1..T5 of docs/GOLDEN-FLOW.md. The planner builds the shopping list
by itself whenever a cook is planned, so the shopping test never presses
"Generate"; it waits for the list the way a person opening the page would find it.
"""
from __future__ import annotations

import re
import sqlite3
import time

import pytest
import requests
from playwright.sync_api import expect

from tests.e2e import _golden_ui as ui
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e


def _plan(server, *, week, when, recipe, produced):
    resp = requests.post(
        server.url("/api/cooks"),
        json={"recipe": recipe, "week": week, "scale": 1.0, "servings_produced": produced,
              "date": when, "meal": "dinner", "initial_placement_count": 1},
        timeout=30)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _wait_until(predicate, *, timeout=60.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.25)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")


def _make_again_count(note) -> int:
    match = re.search(r"^make_again_count:\s*(\d+)\s*$", note.read_text(encoding="utf-8"), re.M)
    return int(match.group(1)) if match else 0


@golden_step("GF-T1", "GF-T2")
@covers("/current/shopping-list", "/api/shopping-list/saved/<week>/completion")
def test_the_shopping_list_is_ready_and_ticked_from_its_page(live_server, page, page_errors):
    week, when = unique_week(43)
    recipe = "Creamy Garlic Tofu"
    stocked = "onion"  # "1 onion" is a real recipe line and not a pantry basic (dijon, salt are)
    added = requests.post(
        live_server.url("/api/inventory/add"),
        json={"items": [{"name": stocked, "quantity": 3, "unit": "ct",
                         "category": "produce", "location": "pantry"}], "match_plan": False},
        timeout=30)
    assert added.ok, added.text
    try:
        _plan(live_server, week=week, when=when, recipe=recipe, produced=2)

        note = live_server.vault / "Shopping Lists" / f"{week}.md"
        _wait_until(lambda: note.exists() and "- [ ]" in note.read_text(encoding="utf-8"),
                    what=f"the list for {week} to build itself after planning")

        page.goto(live_server.url(f"{ui.SHOPPING}?week={week}"), wait_until="domcontentloaded")
        assert page.locator(ui.SHOPPING_GENERATE).count() == 0, \
            "a planned week still offers to generate"

        rows = page.locator(ui.SHOPPING_ROW)
        expect(rows.first).to_be_visible()
        # GF-T1: the list says which recipe each item is for.
        mine = rows.filter(has=page.locator(".src-link", has_text=recipe))
        assert mine.count() > 0, f"no shopping row is attributed to {recipe!r}"

        # GF-T1: what the kitchen already has is listed as such and not asked for.
        expect(page.locator(".inv-h")).to_have_text("Already in your kitchen")
        in_stock = [t.lower() for t in page.locator(".inv .inv-what").all_inner_texts()]
        assert any(stocked in t for t in in_stock), \
            f"{stocked!r} is in inventory but not under 'Already in your kitchen': {in_stock}"
        to_buy = [t.lower() for t in rows.locator(".what").all_inner_texts()]
        assert not any(stocked in t for t in to_buy), \
            f"{stocked!r} is in stock yet still on the purchase list: {to_buy}"

        # GF-T2: tick one row; the screen and the saved note both change.
        row = mine.first
        row_id = row.get_attribute("data-row-id")
        assert row_id
        with page.expect_response(lambda r: r.url.endswith("/completion")) as ticked:
            row.locator(ui.SHOPPING_TICK).check()
        assert ticked.value.ok, ticked.value.status
        expect(row).to_have_class(re.compile(r"\bdone\b"))

        def ticked_line():
            lines = [ln for ln in note.read_text(encoding="utf-8").splitlines() if row_id in ln]
            return lines and lines[0].lstrip().startswith("- [x]")
        assert _wait_until(ticked_line, timeout=10, what="the tick to reach the note"), \
            "the tick showed on screen but never reached the note"
        assert page_errors == [], f"shopping list raised: {page_errors}"
    finally:
        requests.post(live_server.url("/api/inventory/remove"),
                      json={"name": stocked, "location": "pantry"}, timeout=30)


@golden_step("GF-T3", "GF-T4", "GF-T5")
@covers("/meal-planner", "/api/cooks/<int:cook_id>", "/api/cooks/<int:cook_id>/freeze-rest")
def test_a_meal_is_cooked_put_away_and_judged(live_server, page, page_errors):
    week, when = unique_week(44)
    recipe = "Basic Baked Tofu"  # a real note, used by no other browser test
    cook = _plan(live_server, week=week, when=when, recipe=recipe, produced=4)
    note = live_server.vault / "Recipes" / f"{recipe}.md"
    assert note.exists(), "fixture recipe missing from the vault copy"

    dialogs: list[str] = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.COOK_CARD, timeout=15_000)

    # GF-T3 + GF-T4: Mark cooked offers to freeze the rest; accepting both does both.
    page.locator(f"{ui.COOK_CARD} {ui.CARD_MENU}").first.click()
    with page.expect_response(
            lambda r: r.url.endswith(f"/api/cooks/{cook['id']}/freeze-rest")
            and r.request.method == "POST") as froze:
        page.get_by_role("button", name=ui.SHEET_COOKED).click()
    assert froze.value.ok, froze.value.status
    assert len(dialogs) == 2, dialogs
    assert ui.CONFIRM_COOKED in dialogs[0], dialogs[0]
    assert dialogs[1].startswith(ui.CONFIRM_FREEZE_REST), dialogs[1]

    conn = sqlite3.connect(live_server.db)
    try:
        cooked_at = conn.execute(
            "SELECT cooked_at, servings_produced FROM cooks WHERE id = ?",
            (cook["id"],)).fetchone()
        placed = dict(conn.execute(
            "SELECT destination, SUM(count) FROM placements WHERE cook_id = ?"
            " GROUP BY destination", (cook["id"],)).fetchall())
    finally:
        conn.close()
    cooked_at, produced = cooked_at
    assert produced == 4, produced
    assert cooked_at, "Mark cooked did not reach the ledger"
    assert placed == {"slot": 1.0, "freezer": 3.0}, placed

    # The card shows no "cooked" marker (known product gap, GF-T3); what is
    # visible is that nothing is left unplaced, so the sheet drops the freeze action.
    # The board reloads after the freeze response; wait for it before the sheet
    # is built from it (the "+3 unplaced" chip is what goes away).
    expect(page.locator(".unassigned-chip")).to_have_count(0)
    page.locator(f"{ui.COOK_CARD} {ui.CARD_MENU}").first.click()
    expect(page.get_by_role("button", name=ui.SHEET_MAKE_AGAIN)).to_be_visible()
    expect(page.get_by_role("button", name=ui.SHEET_FREEZE_REST)).to_have_count(0)

    page.locator("#card-sheet").get_by_role("button", name="Cancel").click()
    page.locator(ui.FREEZER_TAB).click()
    chip = page.locator(ui.FREEZER_CHIP).filter(has_text=recipe)
    expect(chip).to_have_count(1)

    # GF-T5: one tap on "Make again" lands on the ledger, the card and the note.
    before = _make_again_count(note)
    page.locator(f"{ui.COOK_CARD} {ui.CARD_MENU}").first.click()
    with page.expect_response(
            lambda r: r.url.endswith(f"/api/cooks/{cook['id']}")
            and r.request.method == "PATCH") as verdict:
        page.get_by_role("button", name=ui.SHEET_MAKE_AGAIN).click()
    assert verdict.value.ok, verdict.value.status

    conn = sqlite3.connect(live_server.db)
    try:
        make_again = conn.execute(
            "SELECT make_again FROM cooks WHERE id = ?", (cook["id"],)).fetchone()[0]
    finally:
        conn.close()
    assert make_again == 1, "tapping 'Make again' did not reach the ledger"
    expect(page.locator(f'{ui.COOK_CARD}[data-make-again="true"]')).to_have_count(1)
    assert _wait_until(lambda: _make_again_count(note) == before + 1, timeout=10,
                       what="make_again_count to go up on the recipe note"), \
        f"recipe note make_again_count stayed {_make_again_count(note)} (was {before})"
    assert page_errors == [], f"planner raised: {page_errors}"
