"""Pairings set through the connector show on the recipe page and plan together."""
from __future__ import annotations

import json
import sqlite3

import pytest

from tests.e2e._connector import run_tools
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

MAIN, SIDE = "Creamy Garlic Tofu", "10-Minute Chili Garlic Noodles"


@pytest.fixture
def paired(live_server):
    """MAIN pairs with SIDE for one test, then its note is put back."""
    note = live_server.vault / "Recipes" / f"{MAIN}.md"
    before = note.read_text(encoding="utf-8")
    out, detail = run_tools(live_server, [
        ("set_pairings", {"recipe": MAIN, "pairs_with": [SIDE]}), ("get_recipe", {"name": MAIN})])
    assert out == f"{MAIN} pairs with: {SIDE}"
    assert json.loads(detail)["pairs_with"] == [SIDE]
    yield
    note.write_text(before, encoding="utf-8")


@covers("/api/recipes/<name>/pairings", "/recipe/<name>", "/api/recipes/<name>")
def test_pairing_is_a_working_link_on_the_recipe_page(live_server, page, page_errors, paired):
    page.goto(live_server.url(f"/recipe/{MAIN}"), wait_until="networkidle")
    link = page.locator("#pairings a")
    assert link.all_inner_texts() == [SIDE]
    link.click()
    page.wait_for_function("name => document.getElementById('recipe-title').textContent !== 'Loading…'"
                           " && decodeURIComponent(location.pathname).endsWith(name)", arg=SIDE)
    assert page.locator("#pairings").is_hidden(), "a recipe with no pairings shows an empty row"
    assert page_errors == []


@covers("/api/cooks")
def test_include_pairings_plans_both_in_one_slot(live_server, paired):
    week, wednesday = unique_week(47)
    out, = run_tools(live_server, [("add_meal_to_plan", {
        "recipe": MAIN, "date": wednesday, "meal": "dinner", "include_pairings": True})])
    assert out.startswith("Added:") and f"- side {SIDE}: added" in out, out
    conn = sqlite3.connect(live_server.db)
    rows = conn.execute("SELECT recipe, date, meal FROM cooks WHERE week = ? ORDER BY id", (week,)).fetchall()
    conn.close()
    assert rows == [(MAIN, wednesday, "dinner"), (SIDE, wednesday, "dinner")]
