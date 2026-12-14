"""The weekly shopping list follows the meal planner without a Regenerate tap."""

import threading

import pytest

import lib.shopping_list_generator as slg
from api_server import _sync_shopping_list_async as _REAL_SYNC
from api_server import app
from lib import paths
from lib import serving_ledger as sl
from lib.safe_paths import shopping_list_path

WEEK = "2026-W28"

CHILI = """---
title: Chili
servings: 4
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 2 | cup | dried beans |
| 1 | lb | ground beef |
"""

SALMON = """---
title: Salmon Bowl
servings: 2
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 2 | fillet | atlantic salmon |
"""


@pytest.fixture
def vault(tmp_db, tmp_vault, monkeypatch):
    recipes = tmp_vault / "Recipes"
    plans = tmp_vault / "Meal Plans"
    recipes.mkdir(parents=True)
    plans.mkdir(parents=True)
    (recipes / "Chili.md").write_text(CHILI, encoding="utf-8")
    (recipes / "Salmon Bowl.md").write_text(SALMON, encoding="utf-8")
    monkeypatch.setattr(slg, "RECIPES_PATH", recipes)
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plans)
    monkeypatch.setattr("lib.pantry.load_pantry", lambda: [])
    return tmp_vault


def _sync_now(week=WEEK):
    _REAL_SYNC(week)
    for t in threading.enumerate():
        if t.name == f"shopping-sync-{week}":
            t.join(timeout=10)


def _list_text(week=WEEK):
    path = shopping_list_path(paths.shopping_lists_dir(), week)
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _cook(recipe, date="2026-07-07"):
    return sl.create_cook(recipe=recipe, week=WEEK, scale=1.0,
                          servings_produced=4.0, date=date, meal="dinner")


def test_planner_change_rebuilds_list(vault):
    _cook("Salmon Bowl")
    _sync_now()
    assert "atlantic salmon" in _list_text()

    salmon = sl.cooks_for_week(WEEK)[0]
    sl.delete_cook(salmon["id"])
    _cook("Chili")
    _sync_now()
    text = _list_text()
    assert "dried beans" in text
    assert "atlantic salmon" not in text


def test_manual_rows_survive_auto_sync(vault):
    _cook("Chili")
    _sync_now()
    # A row typed into the note by hand.
    path = shopping_list_path(paths.shopping_lists_dir(), WEEK)
    path.write_text(_list_text() + "- [ ] paper towels\n", encoding="utf-8")

    _cook("Salmon Bowl", date="2026-07-08")
    _sync_now()
    text = _list_text()
    assert "paper towels" in text
    assert "atlantic salmon" in text


def test_emptied_plan_clears_generated_rows(vault):
    from lib import week_view
    cook = _cook("Salmon Bowl")
    week_view.write_week_markdown(WEEK)
    _sync_now()
    assert "atlantic salmon" in _list_text()

    sl.delete_cook(cook["id"])
    # As DELETE /api/cooks/<id> does it: the import hook ran for the week first.
    week_view.write_week_markdown(WEEK, links_imported=True)
    _sync_now()
    assert "atlantic salmon" not in _list_text()


def test_no_plan_and_no_list_creates_nothing(vault):
    _sync_now("2026-W30")
    assert _list_text("2026-W30") == ""


def test_failure_is_swallowed(vault, monkeypatch):
    import api_server

    def boom(week, use_pantry=True):
        raise RuntimeError("generator exploded")

    monkeypatch.setattr(api_server, "_rebuild_shopping_list", boom)
    _sync_now()  # must not raise


def test_burst_coalesces_but_reflects_last_change(vault, monkeypatch):
    import api_server
    runs = []
    gate = threading.Event()
    real = api_server._sync_shopping_list_once

    def slow_once(week):
        runs.append(week)
        if len(runs) == 1:
            gate.wait(timeout=5)
        real(week)

    monkeypatch.setattr(api_server, "_sync_shopping_list_once", slow_once)
    _cook("Chili")
    _REAL_SYNC(WEEK)            # starts run 1, blocked
    _cook("Salmon Bowl", date="2026-07-08")
    for _ in range(5):          # five more planner changes mid-run
        _REAL_SYNC(WEEK)
    gate.set()
    _sync_now()
    assert len(runs) == 2, f"expected one follow-up pass, got {runs}"
    assert "atlantic salmon" in _list_text()


def test_ledger_routes_trigger_sync(vault, monkeypatch):
    import api_server
    seen = []
    monkeypatch.setattr(api_server, "_sync_shopping_list_async", seen.append)
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.post("/api/cooks", json=dict(
            recipe="Chili", week=WEEK, scale=1.0, servings_produced=4.0,
            date="2026-07-07", meal="dinner"))
        assert resp.status_code == 201
        cook_id = resp.get_json()["id"]
        assert client.delete(f"/api/cooks/{cook_id}").status_code in (200, 204)
    assert seen == [WEEK, WEEK]


def test_auto_sync_adds_below_par_staples(vault, monkeypatch):
    monkeypatch.setattr("lib.par_staples.fallback_items",
                        lambda pantry: [{"key": "milk", "text": "1 gal milk"}])
    _cook("Chili")
    _sync_now()
    text = _list_text()
    assert "dried beans" in text
    assert "1 gal milk" in text
