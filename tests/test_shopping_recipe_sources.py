"""Each shopping row names, and links, the recipes it is for."""

import pytest

import lib.shopping_list_generator as slg
from lib import note_view, paths
from lib import serving_ledger as sl
from lib.safe_paths import shopping_list_path
from lib.shopping_note import row_recipe_sources, save_shopping_note

WEEK = "2026-W28"

TACOS = """---
title: Fish Tacos
servings: 4
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 8 | | corn tortillas |
| 2 | | limes |
| 1 | lb | cod |
"""

SALAD = """---
title: Corn Salad
servings: 4
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 1 | | lime |
| 1 | can | black beans |
"""


@pytest.fixture
def week(tmp_db, tmp_vault, monkeypatch):
    recipes = tmp_vault / "Recipes"
    plans = tmp_vault / "Meal Plans"
    recipes.mkdir(parents=True)
    plans.mkdir(parents=True)
    (recipes / "Fish Tacos.md").write_text(TACOS, encoding="utf-8")
    (recipes / "Corn Salad.md").write_text(SALAD, encoding="utf-8")
    monkeypatch.setattr(slg, "RECIPES_PATH", recipes)
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plans)
    for recipe, date in (("Fish Tacos", "2026-07-07"), ("Corn Salad", "2026-07-08")):
        sl.create_cook(recipe=recipe, week=WEEK, scale=1.0, servings_produced=4.0,
                       date=date, meal="dinner")
    result = slg.generate_shopping_list(WEEK, pantry=[])
    save_shopping_note(WEEK, result["lines"], [], selected_items=None)
    return shopping_list_path(paths.shopping_lists_dir(), WEEK).read_text(encoding="utf-8")


def _by_text(content, mapping):
    from lib.shopping_note import parse_document
    return {r.text: mapping.get(r.id) for r in parse_document(content).rows}


def test_shared_ingredient_names_every_recipe(week):
    got = _by_text(week, row_recipe_sources(week, slg.recipe_sources_for_week(WEEK)))
    lime = next(v for k, v in got.items() if "lime" in k)
    assert lime == ["Fish Tacos", "Corn Salad"]
    cod = next(v for k, v in got.items() if "cod" in k)
    assert cod == ["Fish Tacos"]


def test_manual_row_matching_a_recipe_ingredient_is_linked(week):
    path = shopping_list_path(paths.shopping_lists_dir(), WEEK)
    path.write_text(week + "- [ ] black beans\n", encoding="utf-8")
    # The next regeneration adopts the hand-typed line as a manual row.
    result = slg.generate_shopping_list(WEEK, pantry=[])
    save_shopping_note(WEEK, result["lines"], [], selected_items=None)
    content = path.read_text(encoding="utf-8")
    got = row_recipe_sources(content, slg.recipe_sources_for_week(WEEK))
    from lib.shopping_note import parse_document
    manual = [r for r in parse_document(content).rows if r.kind == "manual"]
    assert manual and got.get(manual[0].id) == ["Corn Salad"]


def test_unparseable_note_yields_no_links():
    assert row_recipe_sources("- [ ] x <!-- kitchenos-item:gen:bogus -->\n", {"x": ["A"]}) == {}


def test_render_puts_links_after_the_item_text(week):
    sources = row_recipe_sources(week, slg.recipe_sources_for_week(WEEK))
    html = note_view.render(week, WEEK, row_sources=sources)
    li = next(l for l in html.splitlines() if "cod" in l)
    assert li.index('class="what"') < li.index('class="src"')
    assert 'href="/recipe/Fish%20Tacos"' in li


def test_render_without_sources_has_no_link_column(week):
    assert 'class="src"' not in note_view.render(week, WEEK)


def test_recipe_names_cannot_inject_markup():
    html = note_view._recipe_links(['<img src=x onerror=alert(1)>'])
    assert "<img" not in html


def test_shopping_page_shows_recipe_links(week):
    from api_server import app
    app.config["TESTING"] = True
    with app.test_client() as client:
        page = client.get(f"/current/shopping-list?week={WEEK}").get_data(as_text=True)
    assert 'href="/recipe/Corn%20Salad"' in page
    assert 'data-row-id="gen:' in page


def test_a_failing_lookup_never_breaks_the_page(week, monkeypatch):
    from api_server import app
    def boom(week):
        raise RuntimeError("recipes unreadable")
    monkeypatch.setattr(slg, "recipe_sources_for_week", boom)
    app.config["TESTING"] = True
    with app.test_client() as client:
        resp = client.get(f"/current/shopping-list?week={WEEK}")
    assert resp.status_code == 200
    assert "cod" in resp.get_data(as_text=True)
