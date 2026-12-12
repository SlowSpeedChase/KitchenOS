"""The window read model: seven days from a start date, JSON-safe."""
import json
from datetime import date

import pytest

from lib import serving_ledger as sl
from lib import window_view


class TestParseStart:
    def test_iso_date(self):
        assert window_view.parse_start("2026-12-11") == date(2026, 12, 11)

    def test_today_uses_the_pinned_clock(self, monkeypatch):
        monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
        assert window_view.parse_start("today") == date(2026, 12, 11)

    @pytest.mark.parametrize("raw", [None, ""])
    def test_missing_is_today(self, raw, monkeypatch):
        monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
        assert window_view.parse_start(raw) == date(2026, 12, 11)

    @pytest.mark.parametrize("raw", ["tomorrow", "2026-13-01", "9999-12-31"])
    def test_anything_else_is_value_error(self, raw):
        with pytest.raises(ValueError):
            window_view.parse_start(raw)


def _full(recipes, name, item):
    (recipes / f"{name}.md").write_text(
        f'---\ntitle: "{name}"\nservings: 2\nnutrition_calories: 400\n'
        f'nutrition_protein: 20\nnutrition_carbs: 60\nnutrition_fat: 10\n'
        f'nutrition_coverage: 0.95\n---\n\n# {name}\n\n## Ingredients\n\n'
        f"| Amount | Unit | Ingredient |\n|---|---|---|\n| 1 | cup | {item} |\n\n"
        "## Instructions\n\n1. Cook it.\n")


START = date(2026, 12, 11)  # Friday of 2026-W50


@pytest.fixture
def kitchen(tmp_vault, tmp_db):
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    for name, item in (("Window Chili", "kidney beans"), ("Past Stew", "parsnips"),
                       ("Window Tacos", "tortillas"), ("Later Curry", "coconut milk")):
        _full(recipes, name, item)
    # W50 is ledger-owned: one dinner inside the window, one before it.
    sl.create_cook(recipe="Window Chili", week="2026-W50", servings_produced=2.0,
                   date="2026-12-12", meal="dinner")
    sl.create_cook(recipe="Past Stew", week="2026-W50", servings_produced=2.0,
                   date="2026-12-09", meal="dinner")
    # W51 is markdown-owned: Tuesday inside, Saturday after the window.
    (plans / "2026-W51.md").write_text(
        "## Tuesday (Dec 15)\n\n### dinner\n[[Window Tacos]] x2\n\n"
        "## Saturday (Dec 19)\n\n### dinner\n[[Later Curry]]\n\n")
    return tmp_vault, recipes


def test_seven_days_in_order_with_the_right_meals(kitchen):
    vault, recipes = kitchen
    p = window_view.window_payload(START, vault, recipes)
    assert p["start"] == "2026-12-11"
    assert p["label"] == "Dec 11 - Dec 17, 2026"
    assert p["dates"] == [f"2026-12-{d}" for d in range(11, 18)]
    assert [d["date"] for d in p["days"]] == p["dates"]
    assert p["planned"] is True
    assert p["week_sources"] == {"2026-W50": "ledger", "2026-W51": "links"}
    by_date = {d["date"]: d for d in p["days"]}
    assert by_date["2026-12-12"]["meals"][0]["name"] == "Window Chili"
    assert by_date["2026-12-12"]["meals"][0]["meal"] == "dinner"
    tacos = by_date["2026-12-15"]["meals"][0]
    assert (tacos["name"], tacos["servings"]) == ("Window Tacos", 2.0)
    names = [m["name"] for d in p["days"] for m in d["meals"]]
    assert sorted(names) == ["Window Chili", "Window Tacos"]
    assert by_date["2026-12-11"]["day"] == "Friday"


def test_week_is_the_iso_week_of_each_date(kitchen):
    vault, recipes = kitchen
    p = window_view.window_payload(START, vault, recipes)
    weeks = {d["date"]: d["week"] for d in p["days"]}
    assert weeks["2026-12-13"] == "2026-W50"   # Sunday
    assert weeks["2026-12-14"] == "2026-W51"   # Monday


def test_today_comes_from_the_one_clock(kitchen, monkeypatch):
    vault, recipes = kitchen
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-13")
    assert window_view.window_payload(START, vault, recipes)["today"] == "2026-12-13"


def test_totals_for_days_with_meals_and_none_otherwise(kitchen):
    vault, recipes = kitchen
    p = window_view.window_payload(START, vault, recipes)
    by_date = {d["date"]: d for d in p["days"]}
    assert by_date["2026-12-12"]["totals"]["calories"] > 0
    assert by_date["2026-12-11"]["totals"] is None
    assert set(p["targets"]) >= {"calories", "protein"}


def test_nothing_planned_is_seven_empty_days(tmp_vault, tmp_db):
    (tmp_vault / "Recipes").mkdir(parents=True, exist_ok=True)
    p = window_view.window_payload(START, tmp_vault, tmp_vault / "Recipes")
    assert p["planned"] is False
    assert p["week_sources"] == {}
    assert len(p["days"]) == 7
    assert all(d["meals"] == [] and d["totals"] is None for d in p["days"])
    assert [d["week"] for d in p["days"]][0] == "2026-W50"


def test_payload_is_json_safe(kitchen):
    vault, recipes = kitchen
    json.dumps(window_view.window_payload(START, vault, recipes))
