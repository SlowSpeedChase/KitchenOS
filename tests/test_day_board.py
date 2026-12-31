"""The day board: what it shows, and what a move does."""
from datetime import date

import pytest

from lib import day_board
from lib import serving_ledger as sl

START = date(2026, 7, 8)        # a Wednesday: the window is Jul 8-14, W28 then W29


def _recipe(vault, name, **fm):
    recipes = vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    extra = "".join(f"{key}: {value}\n" for key, value in fm.items())
    (recipes / f"{name}.md").write_text(
        f"---\ntitle: {name}\nservings: 4\n{extra}---\n\n# {name}\n", encoding="utf-8")
    return recipes


def _cook(**over):
    kw = dict(recipe="Chili", week="2026-W28", scale=1.0,
              servings_produced=6.0, date="2026-07-09", meal="dinner")
    kw.update(over)
    return sl.create_cook(**kw)


# --- which pills offer a Freeze button -------------------------------------

@pytest.mark.parametrize("fm, want", [
    ({"freezes_well": "true", "dish_type": "dessert"}, "freeze"),    # the flag wins
    ({"freezes_well": "false", "dish_type": "main"}, "counter"),
    ({"dish_type": "main"}, "freeze"),
    ({"dish_type": '"dessert"'}, "counter"),
    ({"dish_type": "Sauce or Dressing"}, "counter"),
    ({"dish_type": "salad"}, "counter"),
    ({"dish_type": "soup"}, "freeze"),
    ({}, "freeze"),                                                   # no type: a meal
])
def test_keeps_rule(tmp_vault, fm, want):
    recipes = _recipe(tmp_vault, "Thing", **fm)
    assert day_board.keeps("Thing", recipes) == want


def test_a_recipe_with_no_file_counts_as_a_meal(tmp_vault):
    assert day_board.keeps("Gone", tmp_vault / "Recipes") == "freeze"


# --- the payload -----------------------------------------------------------

def test_board_lists_seven_days_across_two_weeks(tmp_db, tmp_vault, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")
    recipes = _recipe(tmp_vault, "Chili", dish_type="main")
    chili = _cook()                                                # Thu Jul 9, W28
    sl.add_placement(chili["id"], "slot", 1.0, date="2026-07-13", meal="dinner")

    board = day_board.board(START, recipes)

    assert (board["start"], board["today"]) == ("2026-07-08", "2026-07-08")
    assert board["dates"] == ["2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11",
                              "2026-07-12", "2026-07-13", "2026-07-14"]
    assert (board["prev"], board["next"]) == ("2026-07-01", "2026-07-15")
    assert [d["week"] for d in board["days"]] == ["2026-W28"] * 5 + ["2026-W29"] * 2
    assert board["days"][1]["day"] == "Thursday"
    assert board["days"][1]["tiles"] == [{
        "cook_id": chili["id"], "recipe": "Chili", "date": "2026-07-09",
        "meal": "dinner", "count": 1.0, "cook_day": True, "cooked": False,
        "pile": True}]
    monday = board["days"][5]["tiles"][0]
    assert (monday["cook_day"], monday["pile"], monday["count"]) == (False, False, 1.0)
    cook = board["cooks"][str(chili["id"])]
    assert (cook["left"], cook["keeps"], cook["week"]) == (4.0, "freeze", "2026-W28")
    assert board["on_hand"] == []


def test_a_cook_with_nothing_left_has_no_pile(tmp_db, tmp_vault):
    _cook(servings_produced=1.0)
    board = day_board.board(START, tmp_vault / "Recipes")
    assert board["days"][1]["tiles"][0]["pile"] is False


def test_on_hand_row_holds_food_from_before_the_window(tmp_db, tmp_vault):
    stew = _cook(recipe="Stew", date="2026-07-06")                  # Mon, 5 left
    prior = _cook(recipe="Prior", week="2026-W27", date="2026-07-03")
    loose = _cook(recipe="Loose", date=None, meal=None)             # no cook day
    _cook(recipe="Old", week="2026-W26", date="2026-06-23")         # aged out
    _cook(recipe="Eaten", date="2026-07-06", servings_produced=1.0)  # nothing left
    _cook(recipe="Ahead", week="2026-W29", date="2026-07-16")       # after the window

    board = day_board.board(START, tmp_vault / "Recipes")

    assert board["on_hand"] == [loose["id"], prior["id"], stew["id"]]
    assert board["cooks"][str(stew["id"])]["left"] == 5.0


def test_food_with_a_tile_in_the_window_is_not_in_the_on_hand_row(tmp_db, tmp_vault):
    stew = _cook(recipe="Stew", date="2026-07-06")
    sl.add_placement(stew["id"], "slot", 1.0, date="2026-07-10", meal="lunch")
    board = day_board.board(START, tmp_vault / "Recipes")
    assert board["on_hand"] == []
    assert board["days"][2]["tiles"][0]["pile"] is True


def test_a_markdown_week_shows_its_meals_as_legacy(tmp_db, tmp_vault):
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    (plans / "2026-W29.md").write_text(
        "# Meal Plan - Week 29\n\n## Monday (Jul 13)\n"
        "### Breakfast\n### Lunch\n### Snack\n### Dinner\n[[Tacos]]\n### Notes\n\n",
        encoding="utf-8")
    board = day_board.board(START, tmp_vault / "Recipes")
    legacy = board["days"][5]["legacy_meals"]
    assert [(m["meal"], m["name"]) for m in legacy] == [("dinner", "Tacos")]
    assert board["days"][0]["legacy_meals"] == []


def test_freezer_counts_every_frozen_serving(tmp_db, tmp_vault):
    chili = _cook()
    sl.add_placement(chili["id"], "freezer", 3.0)
    board = day_board.board(START, tmp_vault / "Recipes")
    assert board["freezer"] == {"count": 3.0, "items": [
        {"cook_id": chili["id"], "recipe": "Chili", "count": 3.0}]}
