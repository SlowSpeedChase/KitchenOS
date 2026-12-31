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


# --- moves -----------------------------------------------------------------

def _tile(cook, day=None, meal=None):
    return {"kind": "tile", "cook_id": cook["id"],
            "date": day or cook["date"], "meal": meal or cook["meal"]}


def _pile(cook):
    return {"kind": "pile", "cook_id": cook["id"]}


def _slots(cook_id):
    return {(p["destination"], p["date"], p["meal"]): p["count"]
            for p in sl.get_cook(cook_id)["placements"]}


def test_cook_day_tile_takes_the_cook_into_another_week(tmp_db):
    chili = _cook()                                           # Thu Jul 9, W28
    result = day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-16"})
    after = sl.get_cook(chili["id"])
    assert (after["week"], after["date"], after["meal"]) == \
        ("2026-W29", "2026-07-16", "dinner")
    assert _slots(chili["id"]) == {("slot", "2026-07-16", "dinner"): 1.0}
    assert result["weeks"] == {"2026-W28", "2026-W29"}
    assert result["label"] == "Moved Chili to Thu Jul 16"
    assert result["recipe"] == "Chili"


def test_leftover_tile_moves_only_its_servings(tmp_db):
    chili = _cook()
    sl.add_placement(chili["id"], "slot", 2.0, date="2026-07-10", meal="lunch")
    result = day_board.move(_tile(chili, "2026-07-10", "lunch"),
                            {"kind": "day", "date": "2026-07-12"})
    assert sl.get_cook(chili["id"])["date"] == "2026-07-09"
    assert _slots(chili["id"]) == {("slot", "2026-07-09", "dinner"): 1.0,
                                   ("slot", "2026-07-12", "lunch"): 2.0}
    assert result["label"] == "Moved 2 servings of Chili to Sun Jul 12"


def test_a_cooked_meal_keeps_its_cook_day(tmp_db):
    chili = _cook()
    sl.update_cook(chili["id"], cooked_at="2026-07-09T18:00:00")
    day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-11"})
    assert sl.get_cook(chili["id"])["date"] == "2026-07-09"
    assert _slots(chili["id"]) == {("slot", "2026-07-11", "dinner"): 1.0}


def test_the_sheet_can_change_a_cook_day_tiles_meal(tmp_db):
    chili = _cook()
    day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-09", "meal": "lunch"})
    assert sl.get_cook(chili["id"])["meal"] == "lunch"
    assert _slots(chili["id"]) == {("slot", "2026-07-09", "lunch"): 1.0}


def test_a_tile_dropped_where_it_already_is_is_refused(tmp_db):
    chili = _cook()
    with pytest.raises(ValueError, match="already"):
        day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-09"})


@pytest.mark.parametrize("target, slot, label", [
    ({"kind": "freezer"}, ("freezer", None, None), "Froze 1 serving of Chili"),
    ({"kind": "bin"}, ("trash", None, None), "Binned 1 serving of Chili"),
])
def test_tile_to_the_freezer_or_the_bin(tmp_db, target, slot, label):
    chili = _cook()
    result = day_board.move(_tile(chili), target)
    assert _slots(chili["id"]) == {slot: 1.0}
    assert sl.get_cook(chili["id"])["date"] == "2026-07-09"     # the meal stays
    assert result["label"] == label


def test_tile_back_to_the_pile(tmp_db):
    chili = _cook()
    result = day_board.move(_tile(chili), {"kind": "pile"})
    assert _slots(chili["id"]) == {}
    assert sl.get_cook(chili["id"])["unassigned"] == 6.0
    assert result["label"] == "Took Chili off Thu Jul 9"


def test_an_empty_tile_has_nothing_to_freeze(tmp_db):
    chili = _cook(initial_placement_count=0)
    with pytest.raises(ValueError, match="Nothing on this tile"):
        day_board.move(_tile(chili), {"kind": "freezer"})


def test_pile_to_a_day_uses_the_cooks_meal(tmp_db):
    chili = _cook()
    result = day_board.move(_pile(chili), {"kind": "day", "date": "2026-07-11"}, 2)
    assert _slots(chili["id"])[("slot", "2026-07-11", "dinner")] == 2.0
    assert result["label"] == "Put 2 servings of Chili on Sat Jul 11"


def test_a_pile_with_no_meal_lands_as_dinner(tmp_db):
    loose = _cook(recipe="Loose", date=None, meal=None)
    day_board.move(_pile(loose), {"kind": "day", "date": "2026-07-11"}, 1)
    assert _slots(loose["id"]) == {("slot", "2026-07-11", "dinner"): 1.0}


@pytest.mark.parametrize("target, slot", [
    ({"kind": "freezer"}, ("freezer", None, None)),
    ({"kind": "bin"}, ("trash", None, None)),
])
def test_pile_to_the_freezer_or_the_bin(tmp_db, target, slot):
    chili = _cook()
    day_board.move(_pile(chili), target, 5)
    assert _slots(chili["id"])[slot] == 5.0
    assert sl.get_cook(chili["id"])["unassigned"] == 0.0


def test_a_pile_needs_a_count(tmp_db):
    chili = _cook()
    with pytest.raises(ValueError, match="how many"):
        day_board.move(_pile(chili), {"kind": "freezer"})


def test_spread_places_one_a_day(tmp_db):
    chili = _cook()
    dates = ["2026-07-10", "2026-07-11", "2026-07-12"]
    result = day_board.move(_pile(chili), {"kind": "spread", "dates": dates})
    slots = _slots(chili["id"])
    assert all(slots[("slot", d, "dinner")] == 1.0 for d in dates)
    assert sl.get_cook(chili["id"])["unassigned"] == 2.0
    assert result["label"] == "Put Chili on 3 days, 1 a day"


def test_spread_is_all_or_nothing(tmp_db):
    chili = _cook(servings_produced=3.0)                # 2 left
    before = _slots(chili["id"])
    dates = ["2026-07-10", "2026-07-11", "2026-07-12"]
    with pytest.raises(sl.OverplacementError):
        day_board.move(_pile(chili), {"kind": "spread", "dates": dates})
    assert _slots(chili["id"]) == before


def test_a_move_that_fails_halfway_puts_the_cook_back(tmp_db, monkeypatch):
    chili = _cook()
    real, calls = sl.add_placement, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(sl, "add_placement", flaky)
    with pytest.raises(ValueError, match="boom"):
        day_board.move(_pile(chili), {"kind": "spread",
                                      "dates": ["2026-07-10", "2026-07-11"]})
    assert _slots(chili["id"]) == {("slot", "2026-07-09", "dinner"): 1.0}


def test_freezer_to_a_day(tmp_db):
    chili = _cook()
    sl.add_placement(chili["id"], "freezer", 3.0)
    result = day_board.move({"kind": "freezer", "cook_id": chili["id"]},
                            {"kind": "day", "date": "2026-07-12"}, 1)
    slots = _slots(chili["id"])
    assert (slots[("freezer", None, None)], slots[("slot", "2026-07-12", "dinner")]) == (2.0, 1.0)
    assert result["label"] == "Put 1 serving of Chili on Sun Jul 12"


def test_an_unknown_cook_is_a_lookup_error(tmp_db):
    with pytest.raises(LookupError):
        day_board.move({"kind": "pile", "cook_id": 999}, {"kind": "freezer"}, 1)


def test_an_unknown_pair_is_refused(tmp_db):
    chili = _cook()
    with pytest.raises(ValueError, match="cannot move"):
        day_board.move(_pile(chili), {"kind": "pile"}, 1)


def test_weeks_touched_names_every_week_a_cook_reaches(tmp_db):
    chili = _cook()                                            # W28
    sl.add_placement(chili["id"], "slot", 1.0, date="2026-07-20", meal="lunch")   # W30
    cook = sl.get_cook(chili["id"])
    assert day_board.weeks_touched(cook, ["2026-07-14"]) == \
        {"2026-W28", "2026-W29", "2026-W30"}
    assert day_board.target_dates({"kind": "day", "date": "2026-07-14"}) == ["2026-07-14"]
    assert day_board.target_dates({"kind": "spread", "dates": ["2026-07-14", "2026-07-15"]}) == \
        ["2026-07-14", "2026-07-15"]
    assert day_board.target_dates({"kind": "freezer"}) == []


def test_the_undo_record_restores_the_cook_and_its_schedule(tmp_db):
    from lib import inventory_db
    from lib.command import executor

    chili = _cook()
    conn = inventory_db.connect()
    with conn:
        conn.execute(
            "INSERT INTO cook_schedule (cook_id, start, timezone, duration_minutes)"
            " VALUES (?, ?, ?, ?)",
            (chili["id"], "2026-07-09T18:00:00-05:00", "America/Chicago", 60))
    conn.close()

    result = day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-16"})
    assert sl.schedules_for_week("2026-W29") == []          # a move drops the time

    ok, reason = executor.undo(result["undo"])

    assert (ok, reason) == (True, "")
    after = sl.get_cook(chili["id"])
    assert (after["week"], after["date"]) == ("2026-W28", "2026-07-09")
    assert _slots(chili["id"]) == {("slot", "2026-07-09", "dinner"): 1.0}
    assert [s["cook_id"] for s in sl.schedules_for_week("2026-W28")] == [chili["id"]]


def test_undo_is_refused_once_the_meal_changes_again(tmp_db):
    from lib.command import executor

    chili = _cook()
    result = day_board.move(_tile(chili), {"kind": "day", "date": "2026-07-11"})
    sl.add_placement(chili["id"], "freezer", 1.0)
    ok, _reason = executor.undo(result["undo"])
    assert ok is False
