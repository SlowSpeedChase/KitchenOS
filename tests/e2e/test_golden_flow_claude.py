# tests/e2e/test_golden_flow_claude.py
"""Golden flow, track A: planning a week with Claude chat through the connector."""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta

import pytest
import requests

from tests.e2e import _golden_ui as ui
from tests.e2e._connector import run_tools
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e


@golden_step("GF-A1", "GF-A2")
@covers("/api/macro-targets", "/api/meal-plan/<week>", "/meal-planner")
def test_claude_reads_the_goals_and_an_empty_week(live_server, page, page_errors):
    week, _ = unique_week(40)
    targets, schedule, plan, found = run_tools(live_server, [
        ("get_nutrition_targets", {}),
        ("get_schedule", {}),
        ("get_meal_plan", {"week": week}),
        ("search_recipes", {"query": "garlic tofu"}),
    ])

    assert targets.startswith("Daily targets"), targets
    shown = requests.get(live_server.url("/api/macro-targets"), timeout=30).json()
    said = re.search(r"calories: ([\d.]+)", targets)
    assert said, f"Claude was given no calorie target: {targets}"
    assert float(said.group(1)) == float(shown["daily"]["calories"]), \
        "Claude and the planner disagree about the calorie target"

    assert schedule and not schedule.startswith("Error"), schedule
    assert "start_date must be" not in schedule, schedule
    assert "Creamy Garlic Tofu" in found, found
    assert not plan.startswith("Error"), plan

    with page.expect_response(lambda r: f"/api/week-board/{week}" in r.url, timeout=15_000):
        page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.GRID, timeout=15_000)
    page.wait_for_function(
        "document.querySelectorAll('.totals-cell').length === 7", timeout=15_000)
    page.wait_for_selector("#loading.hidden", state="attached", timeout=30_000)
    assert page.locator(ui.CARD).count() == 0, "a week nobody planned shows meals"
    assert page_errors == [], f"planner raised: {page_errors}"


@golden_step("GF-A3", "GF-A4")
@covers("/api/cooks", "/api/week-board/<week>", "/meal-planner")
def test_meals_claude_adds_show_on_the_planner(live_server, page, page_errors):
    week, wednesday = unique_week(41)
    friday = (date.fromisoformat(wednesday) + timedelta(days=2)).isoformat()
    # servings_made is explicit (Tofu makes 4, Noodles 2) because the default is broken: see the xfail test below.
    added = run_tools(live_server, [
        ("add_meal_to_plan", {"recipe": "Creamy Garlic Tofu", "date": wednesday,
                              "meal": "dinner", "servings_made": 4}),
        ("add_meal_to_plan", {"recipe": "10-Minute Chili Garlic Noodles", "date": friday,
                              "meal": "lunch", "servings_made": 2}),
    ])
    assert all(a.startswith("Added:") for a in added), added

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ? ORDER BY date", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", wednesday, "dinner"),
                    ("10-Minute Chili Garlic Noodles", friday, "lunch")]
    plan_file = live_server.vault / "Meal Plans" / f"{week}.md"
    assert plan_file.exists(), "adding meals did not write the week's plan file"
    plan_text = plan_file.read_text()
    for name in ("Creamy Garlic Tofu", "10-Minute Chili Garlic Noodles"):
        assert name in plan_text, f"the plan file does not list {name}"

    page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.COOK_CARD, timeout=15_000)
    wed = page.locator(f'{ui.cell("Wednesday", "dinner")} {ui.COOK_CARD}')
    fri = page.locator(f'{ui.cell("Friday", "lunch")} {ui.COOK_CARD}')
    assert "Creamy Garlic Tofu" in wed.first.inner_text(), "Wednesday dinner lost Claude's meal"
    assert "10-Minute Chili Garlic Noodles" in fri.first.inner_text(), "Friday lunch lost Claude's meal"
    for day in ("Wednesday", "Friday"):
        kcal = page.locator(f'{ui.totals(day)} {ui.TOTALS_KCAL}').first
        kcal.wait_for(timeout=10_000)
        shown = re.search(r"\d+", kcal.inner_text().replace(",", ""))
        assert shown and int(shown.group()) > 0, \
            f"{day}'s day total shows no calories: {kcal.inner_text()!r}"
    assert page_errors == [], f"planner raised: {page_errors}"


@pytest.mark.xfail(strict=True, reason="connector bug: add_meal_to_plan without servings_made is refused ('servings_produced is required'); lib/mcp_tools.plan_cook omits it and POST /api/cooks does not default it to the recipe's servings")
@covers("/api/cooks")
def test_claude_can_plan_a_meal_without_naming_servings(live_server):
    week, wednesday = unique_week(45)
    (result,) = run_tools(live_server, [
        ("add_meal_to_plan", {"recipe": "Creamy Garlic Tofu", "date": wednesday, "meal": "dinner"}),
    ])
    assert result.startswith("Added:"), result

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT servings_produced FROM cooks WHERE week = ? AND recipe = ?",
        (week, "Creamy Garlic Tofu")).fetchall()
    conn.close()
    assert rows == [(4.0,)]
