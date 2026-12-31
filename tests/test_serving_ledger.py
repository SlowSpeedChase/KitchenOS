"""Serving ledger: cooks produce servings; every serving is placed."""
import sqlite3

import pytest

from lib import inventory_db
from lib import serving_ledger as sl
from lib.serving_ledger import OverplacementError


def _mk_cook(**over):
    kw = dict(recipe="Chili", week="2026-W28", scale=1.5,
              servings_produced=6.0, date="2026-07-07", meal="dinner")
    kw.update(over)
    return sl.create_cook(**kw)


def test_week_readers_borrow_connection_without_migrating_or_closing(tmp_db):
    cook = _mk_cook(week="2026-W40", date=None, meal=None)
    sl.schedule_cook(cook["id"], date="2026-09-29", meal="dinner",
                     start="2026-09-29T18:00:00-05:00", timezone="America/Chicago",
                     duration_minutes=60, servings_to_eat=1)
    inventory_db.merge_inventory_rows([{"name": "corn", "quantity": 2, "unit": "can",
                                        "location": "garage", "location_source": "manual"}])
    with sqlite3.connect(tmp_db) as setup:
        setup.execute("UPDATE inventory SET location_source = NULL")
    conn = sqlite3.connect(f"{tmp_db.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cooks = sl.cooks_for_week("2026-W40", conn=conn)
        schedules = sl.schedules_for_week("2026-W40", conn=conn)
        assert cooks[0]["id"] == cook["id"]
        assert len(cooks[0]["placements"]) == 1 and cooks[0]["unassigned"] == 5
        assert schedules[0]["cook_id"] == cook["id"]
        assert conn.execute("SELECT location_source FROM inventory").fetchone()[0] is None
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    finally:
        conn.close()


def test_create_cook_autoplaces_anchor_serving(tmp_db):
    cook = _mk_cook()
    assert cook["recipe"] == "Chili"
    assert cook["servings_produced"] == 6.0
    assert len(cook["placements"]) == 1
    p = cook["placements"][0]
    assert (p["destination"], p["date"], p["meal"], p["count"]) == \
        ("slot", "2026-07-07", "dinner", 1.0)
    assert cook["unassigned"] == 5.0


def test_create_cook_requires_servings_produced(tmp_db):
    with pytest.raises(ValueError):
        sl.create_cook(recipe="Chili", week="2026-W28", servings_produced=None)


def test_overplacement_rejected(tmp_db):
    cook = _mk_cook()
    sl.add_placement(cook["id"], "freezer", 5.0)
    with pytest.raises(OverplacementError):
        sl.add_placement(cook["id"], "trash", 0.5)


def test_placements_merge_on_same_target(tmp_db):
    cook = _mk_cook()
    sl.add_placement(cook["id"], "freezer", 1.0)
    sl.add_placement(cook["id"], "freezer", 2.0)
    rows = [p for p in sl.get_cook(cook["id"])["placements"]
            if p["destination"] == "freezer"]
    assert len(rows) == 1 and rows[0]["count"] == 3.0


def test_slot_placement_requires_date_and_meal(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.add_placement(cook["id"], "slot", 1.0)          # no date/meal
    with pytest.raises(ValueError):
        sl.add_placement(cook["id"], "nowhere", 1.0)       # bad destination


def test_move_servings_freezer_to_slot_conserves_count(tmp_db):
    cook = _mk_cook()
    frozen = sl.add_placement(cook["id"], "freezer", 3.0)
    result = sl.move_servings(frozen["id"], 2.0, "slot",
                              date="2026-07-14", meal="lunch")
    assert result["to"]["count"] == 2.0
    c = sl.get_cook(cook["id"])
    total_placed = sum(p["count"] for p in c["placements"])
    assert total_placed == 6.0 - c["unassigned"]
    freezer = [p for p in c["placements"] if p["destination"] == "freezer"]
    assert freezer[0]["count"] == 1.0


def test_move_all_servings_deletes_source_row(tmp_db):
    cook = _mk_cook()
    frozen = sl.add_placement(cook["id"], "freezer", 2.0)
    sl.move_servings(frozen["id"], 2.0, "trash")
    dests = {p["destination"] for p in sl.get_cook(cook["id"])["placements"]}
    assert "freezer" not in dests and "trash" in dests


def test_shrinking_produced_below_placed_rejected(tmp_db):
    cook = _mk_cook()
    sl.add_placement(cook["id"], "freezer", 4.0)   # placed now 5.0
    with pytest.raises(OverplacementError):
        sl.update_cook(cook["id"], servings_produced=4.0)


def test_delete_cook_cascades(tmp_db):
    cook = _mk_cook()
    sl.delete_cook(cook["id"])
    assert sl.get_cook(cook["id"]) is None
    assert sl.freezer_contents() == []


def test_freezer_contents_joined_with_cook(tmp_db):
    cook = _mk_cook()
    sl.add_placement(cook["id"], "freezer", 2.0)
    fz = sl.freezer_contents()
    assert len(fz) == 1
    assert fz[0]["recipe"] == "Chili" and fz[0]["count"] == 2.0
    assert fz[0]["cook_week"] == "2026-W28"


def test_cooks_for_week_filters(tmp_db):
    _mk_cook()
    _mk_cook(week="2026-W29", date="2026-07-15")
    assert len(sl.cooks_for_week("2026-W28")) == 1


# --- Finding 1: TOCTOU race on capacity checks ---------------------------
# A bare SELECT doesn't start sqlite3's implicit transaction, so the
# check-then-write in add_placement/update_placement/update_cook/
# move_servings must open its transaction with BEGIN IMMEDIATE *before* the
# read, so the read happens under the write lock. We prove this
# deterministically: hold the write lock on a second connection via
# BEGIN IMMEDIATE, then show add_placement's own BEGIN IMMEDIATE contends
# for that same lock (blocks until busy_timeout, then raises
# OperationalError) rather than sailing through on a stale read.
def test_add_placement_write_lock_contends_with_concurrent_writer(tmp_db, monkeypatch):
    cook = _mk_cook()

    # A second, independent connection takes the write lock and holds it.
    blocker = inventory_db.connect()
    blocker.execute("BEGIN IMMEDIATE")
    blocker.execute("SELECT 1")

    # Shrink busy_timeout for connections opened from here on so the test
    # doesn't have to wait out the real 5000ms before observing the
    # contention.
    orig_connect = inventory_db.connect

    def fast_connect(*args, **kwargs):
        conn = orig_connect(*args, **kwargs)
        conn.execute("PRAGMA busy_timeout = 200")
        return conn

    monkeypatch.setattr(inventory_db, "connect", fast_connect)

    try:
        with pytest.raises(sqlite3.OperationalError):
            sl.add_placement(cook["id"], "freezer", 1.0)
    finally:
        blocker.rollback()
        blocker.close()


# --- Finding 2: update_cook validation gaps -------------------------------

def test_update_cook_rejects_invalid_meal(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.update_cook(cook["id"], meal="brunch")


def test_update_cook_allows_clearing_meal(tmp_db):
    cook = _mk_cook()
    updated = sl.update_cook(cook["id"], meal=None)
    assert updated["meal"] is None


def test_update_cook_no_fields_rejected(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.update_cook(cook["id"])


def test_update_cook_rejects_invalid_date(tmp_db):
    """date, like meal, must validate before the row is touched — matches
    the create/add_placement/move_servings validation via _validate_date."""
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.update_cook(cook["id"], date="not-a-date")


# --- Finding 3: coverage gaps ----------------------------------------------

def test_update_placement_changes_count_capacity_checked(tmp_db):
    cook = _mk_cook()
    frozen = sl.add_placement(cook["id"], "freezer", 4.0)  # placed: 1 + 4 = 5
    updated = sl.update_placement(frozen["id"], count=2.0)  # placed: 1 + 2 = 3
    assert updated["count"] == 2.0
    c = sl.get_cook(cook["id"])
    assert c["unassigned"] == 3.0
    with pytest.raises(OverplacementError):
        sl.update_placement(frozen["id"], count=6.0)  # 1 + 6 = 7 > 6


def test_update_placement_slot_to_freezer_nulls_date_and_meal(tmp_db):
    cook = _mk_cook()
    anchor = sl.get_cook(cook["id"])["placements"][0]
    assert anchor["destination"] == "slot"
    updated = sl.update_placement(anchor["id"], destination="freezer")
    assert updated["destination"] == "freezer"
    assert updated["date"] is None and updated["meal"] is None
    stored = sl.get_cook(cook["id"])["placements"][0]
    assert stored["destination"] == "freezer"
    assert stored["date"] is None and stored["meal"] is None


def test_delete_placement_removes_row(tmp_db):
    cook = _mk_cook()
    frozen = sl.add_placement(cook["id"], "freezer", 2.0)
    sl.delete_placement(frozen["id"])
    c = sl.get_cook(cook["id"])
    assert all(p["id"] != frozen["id"] for p in c["placements"])
    assert c["unassigned"] == 5.0


def test_placements_for_week_includes_cross_week_cook_excludes_non_slot(tmp_db):
    # Week 2026-W28 runs Mon 2026-07-06 .. Sun 2026-07-12.
    cook_a = _mk_cook()  # week 2026-W28, anchor slot 2026-07-07 dinner
    sl.add_placement(cook_a["id"], "freezer", 2.0)
    sl.add_placement(cook_a["id"], "trash", 1.0)

    # Anchored in a different week, but with a slot placement dated inside
    # 2026-W28 — placements_for_week goes by placement date, not cook week.
    cook_b = _mk_cook(recipe="Soup", week="2026-W29", date="2026-07-15")
    sl.add_placement(cook_b["id"], "slot", 1.0, date="2026-07-11", meal="lunch")

    rows = sl.placements_for_week("2026-W28")
    assert {r["destination"] for r in rows} == {"slot"}
    assert {r["recipe"] for r in rows} == {"Chili", "Soup"}
    dates = sorted(r["date"] for r in rows)
    assert dates == ["2026-07-07", "2026-07-11"]
    assert all("2026-07-06" <= d <= "2026-07-12" for d in dates)


def test_planned_meals_for_week_marks_cook_days_and_leftovers(tmp_db):
    # Chili cooked Tue dinner, eaten again Thu lunch (same cook, leftover).
    chili = _mk_cook()
    sl.add_placement(chili["id"], "slot", 1.0, date="2026-07-09", meal="lunch")
    # Soup belongs to next week but is eaten Sat lunch this week.
    soup = _mk_cook(recipe="Soup", week="2026-W29", date="2026-07-15")
    sl.add_placement(soup["id"], "slot", 1.0, date="2026-07-11", meal="lunch")
    # A cook with no slot yet is not on any day.
    _mk_cook(recipe="Pending", date=None, meal=None)

    rows = sl.planned_meals_for_week("2026-W28")
    got = [(r["date"], r["meal"], r["recipe"], r["anchor"], r["count"]) for r in rows]
    assert got == [
        ("2026-07-07", "dinner", "Chili", True, 1.0),
        ("2026-07-09", "lunch", "Chili", False, 1.0),
        ("2026-07-11", "lunch", "Soup", False, 1.0),
    ]


# --- Task 2: recipe_macros, day_totals, week_board -------------------------

RECIPE_MD = """---
title: Chili
servings: 4
nutrition_calories: 500
nutrition_protein: 30
nutrition_carbs: 40
nutrition_fat: 20
nutrition_coverage: 0.95
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 1 | lb | ground beef |
"""

LOW_COVERAGE_MD = RECIPE_MD.replace("title: Chili", "title: Mystery Soup") \
                           .replace("nutrition_coverage: 0.95",
                                    "nutrition_coverage: 0.4")

# The real Chipotle Adobo Chicken Burrito: 3009 kcal and 178 g protein claimed
# *per serving*, with coverage 1.0 — every ingredient resolved, to the wrong
# grams. Two placements of it reported a 6018 kcal day as `incomplete: false`.
IMPLAUSIBLE_MD = RECIPE_MD.replace("title: Chili", "title: Burrito") \
                          .replace("servings: 4", "servings: 2") \
                          .replace("nutrition_calories: 500",
                                   "nutrition_calories: 3009") \
                          .replace("nutrition_protein: 30",
                                   "nutrition_protein: 178") \
                          .replace("nutrition_coverage: 0.95",
                                   "nutrition_coverage: 1.0")


def _write_recipe(vault, name, content):
    recipes = vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    (recipes / f"{name}.md").write_text(content, encoding="utf-8")
    return recipes


def test_day_totals_sum_placed_servings(tmp_db, tmp_vault):
    recipes = _write_recipe(tmp_vault, "Chili", RECIPE_MD)
    cook = _mk_cook()                                  # anchor: 1 serving Jul 7 dinner
    sl.add_placement(cook["id"], "slot", 2.0, date="2026-07-07", meal="dinner")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-08", meal="lunch")
    totals = sl.day_totals("2026-W28", recipes)
    assert totals["2026-07-07"]["calories"] == 1500    # 3 servings x 500
    assert totals["2026-07-07"]["incomplete"] is False
    assert totals["2026-07-08"]["protein"] == 30


def test_day_totals_counts_low_coverage_as_rough(tmp_db, tmp_vault):
    """Below the coverage threshold the number is counted, marked and explained.

    History: first it was summed with a bare `incomplete` flag (a warning that
    did not say what was wrong); then it was omitted outright, which on the live
    plan left 17 of 21 planned days reading 0 kcal. Since 2026-12 an undercounted
    figure is shown as rough *with its reason*, and `meal_nutrition` applies the
    same label so a plate's card and its day row still agree.
    """
    recipes = _write_recipe(tmp_vault, "Mystery Soup", LOW_COVERAGE_MD)
    sl.create_cook(recipe="Mystery Soup", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["incomplete"] is True
    assert day["calories"] == 500
    assert day["excluded"] == []
    assert day["rough"] == [{"recipe": "Mystery Soup",
                             "reason": "some ingredients not counted"}]
    assert day["slots"] == ["dinner"]


def test_day_totals_excludes_unknown_servings(tmp_db, tmp_vault):
    """A recipe with no serving count states whole-batch totals per serving.

    Its batch was divided by 1, so summing it at face value adds thousands of
    phantom kcal — the failure `meal_nutrition`'s docstring describes, which
    `day_totals` did not check for at all.
    """
    no_servings = RECIPE_MD.replace("title: Chili", "title: Big Batch") \
                           .replace("servings: 4", "servings:")
    recipes = _write_recipe(tmp_vault, "Big Batch", no_servings)
    sl.create_cook(recipe="Big Batch", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["calories"] == 0
    assert day["incomplete"] is True
    assert day["excluded"] == ["Big Batch"]


def test_day_totals_names_a_missing_recipe(tmp_db, tmp_vault):
    """A recipe that isn't there is named too, not silently dropped.

    It used to set `incomplete` without saying which recipe caused it, so a day
    could read "incomplete" with an empty `excluded` list and nothing to act on.
    """
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    sl.create_cook(recipe="Ghost Recipe", week="2026-W28", scale=1.0,
                   servings_produced=2.0, date="2026-07-07", meal="dinner")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["incomplete"] is True
    assert day["calories"] == 0
    assert day["excluded"] == ["Ghost Recipe"]


def test_day_totals_excludes_implausible_recipe(tmp_db, tmp_vault):
    """A number we cannot stand behind is not stated, and is named.

    Summing it and setting `incomplete` would still put 6018 kcal in front of
    the reader; the flag is not the fix, omission is. Matches the
    exclude-and-name contract meal_nutrition already uses.
    """
    recipes = _write_recipe(tmp_vault, "Burrito", IMPLAUSIBLE_MD)
    cook = sl.create_cook(recipe="Burrito", week="2026-W28", scale=1.0,
                          servings_produced=2.0, date="2026-07-07", meal="dinner")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-07", meal="lunch")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["calories"] == 0
    assert day["incomplete"] is True
    assert day["excluded"] == ["Burrito"]


def test_day_totals_plausible_recipe_survives_an_implausible_neighbour(tmp_db, tmp_vault):
    recipes = _write_recipe(tmp_vault, "Chili", RECIPE_MD)
    _write_recipe(tmp_vault, "Burrito", IMPLAUSIBLE_MD)
    sl.create_cook(recipe="Chili", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="lunch")
    sl.create_cook(recipe="Burrito", week="2026-W28", scale=1.0,
                   servings_produced=2.0, date="2026-07-07", meal="dinner")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["calories"] == 500          # the chili only
    assert day["incomplete"] is True
    assert day["excluded"] == ["Burrito"]


def test_day_totals_excluded_is_empty_when_everything_is_sound(tmp_db, tmp_vault):
    recipes = _write_recipe(tmp_vault, "Chili", RECIPE_MD)
    _mk_cook()
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["excluded"] == []
    assert day["incomplete"] is False


def test_day_totals_names_each_excluded_recipe_once(tmp_db, tmp_vault):
    recipes = _write_recipe(tmp_vault, "Burrito", IMPLAUSIBLE_MD)
    cook = sl.create_cook(recipe="Burrito", week="2026-W28", scale=1.0,
                          servings_produced=3.0, date="2026-07-07", meal="dinner")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-07", meal="lunch")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-07", meal="snack")
    assert sl.day_totals("2026-W28", recipes)["2026-07-07"]["excluded"] == ["Burrito"]


# --- M1: validate week/date formats BEFORE any insert ----------------------

def test_create_cook_rejects_bad_week_format(tmp_db):
    with pytest.raises(ValueError):
        _mk_cook(week="garbage")
    conn = inventory_db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM cooks").fetchone()["n"] == 0
    finally:
        conn.close()


def test_create_cook_rejects_bad_date(tmp_db):
    with pytest.raises(ValueError):
        _mk_cook(date="July 7th")
    conn = inventory_db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM cooks").fetchone()["n"] == 0
    finally:
        conn.close()


def test_add_placement_rejects_bad_date(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.add_placement(cook["id"], "slot", 1.0, date="notadate", meal="lunch")


def test_move_servings_rejects_bad_date(tmp_db):
    cook = _mk_cook()
    frozen = sl.add_placement(cook["id"], "freezer", 2.0)
    with pytest.raises(ValueError):
        sl.move_servings(frozen["id"], 1.0, "slot", date="notadate", meal="lunch")


# --- I4: garbage nutrition frontmatter must not raise ------------------------

def test_recipe_macros_garbage_frontmatter_returns_none(tmp_db, tmp_vault):
    garbage = RECIPE_MD.replace("nutrition_calories: 500",
                                'nutrition_calories: "lots"')
    recipes = _write_recipe(tmp_vault, "Garbage Stew", garbage)
    assert sl.recipe_macros("Garbage Stew", recipes) is None


def test_day_totals_garbage_frontmatter_marks_incomplete(tmp_db, tmp_vault):
    garbage = RECIPE_MD.replace("nutrition_calories: 500",
                                'nutrition_calories: "lots"')
    recipes = _write_recipe(tmp_vault, "Garbage Stew", garbage)
    sl.create_cook(recipe="Garbage Stew", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    assert day["incomplete"] is True
    # Unreadable is a kind of missing, and missing gets named like everything else.
    assert day["excluded"] == ["Garbage Stew"]


def test_week_board_shape(tmp_db, tmp_vault):
    recipes = _write_recipe(tmp_vault, "Chili", RECIPE_MD)
    cook = _mk_cook()
    sl.add_placement(cook["id"], "freezer", 2.0)
    board = sl.week_board("2026-W28", recipes)
    assert board["week"] == "2026-W28"
    assert len(board["cooks"]) == 1
    assert board["cooks"][0]["unassigned"] == 3.0
    assert len(board["freezer"]) == 1
    assert "2026-07-07" in board["day_totals"]


# --- move_cook: dragging a scheduled card to another slot -------------------


def test_move_cook_takes_its_home_servings(tmp_db):
    cook = _mk_cook()
    moved = sl.move_cook(cook["id"], "2026-07-09", "lunch")

    assert (moved["date"], moved["meal"]) == ("2026-07-09", "lunch")
    slots = [p for p in moved["placements"] if p["destination"] == "slot"]
    assert len(slots) == 1
    assert (slots[0]["date"], slots[0]["meal"], slots[0]["count"]) == \
        ("2026-07-09", "lunch", 1.0)


def test_move_cook_leaves_leftovers_where_they_are(tmp_db):
    """A serving parked in another cell is a planned leftover, not part of the
    card being dragged."""
    cook = _mk_cook()
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-08", meal="lunch")

    moved = sl.move_cook(cook["id"], "2026-07-09", "dinner")

    away = [p for p in moved["placements"]
            if (p["date"], p["meal"]) == ("2026-07-08", "lunch")]
    assert len(away) == 1 and away[0]["count"] == 1.0


def test_move_cook_merges_into_a_leftover_already_at_the_destination(tmp_db):
    """`placements` has no UNIQUE constraint, so an unmerged arrival would show
    as two chips of the same recipe in one cell."""
    cook = _mk_cook()
    sl.add_placement(cook["id"], "slot", 2.0, date="2026-07-09", meal="dinner")

    moved = sl.move_cook(cook["id"], "2026-07-09", "dinner")

    there = [p for p in moved["placements"]
             if (p["date"], p["meal"]) == ("2026-07-09", "dinner")]
    assert len(there) == 1, "the arriving serving must merge, not duplicate"
    assert there[0]["count"] == 3.0


def test_move_cook_anchors_a_cook_that_never_had_a_slot(tmp_db):
    """An unscheduled cook has no card to drag, but the endpoint is public and
    a NULL old anchor must not match every placement."""
    cook = sl.create_cook(recipe="Chili", week="2026-W28",
                          servings_produced=4.0)
    sl.add_placement(cook["id"], "freezer", 2.0)

    moved = sl.move_cook(cook["id"], "2026-07-09", "dinner")

    assert (moved["date"], moved["meal"]) == ("2026-07-09", "dinner")
    frozen = [p for p in moved["placements"] if p["destination"] == "freezer"]
    assert len(frozen) == 1 and frozen[0]["count"] == 2.0, \
        "a freezer placement is not a home serving"
    assert [p for p in moved["placements"] if p["destination"] == "slot"] == []


def test_move_cook_to_the_same_slot_is_a_no_op(tmp_db):
    cook = _mk_cook()
    moved = sl.move_cook(cook["id"], "2026-07-07", "dinner")

    assert (moved["date"], moved["meal"]) == ("2026-07-07", "dinner")
    assert len(moved["placements"]) == 1
    assert moved["placements"][0]["count"] == 1.0


def test_move_cook_rejects_a_bad_meal(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.move_cook(cook["id"], "2026-07-09", "brunch")


def test_move_cook_rejects_a_bad_date(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError):
        sl.move_cook(cook["id"], "07/09/2026", "dinner")


def test_move_cook_rejects_a_date_outside_the_cooks_week(tmp_db):
    """`cooks.week` is not updatable and `week_board()` filters on it, so a cook
    whose date left its week would render on no board at all."""
    cook = _mk_cook()                      # week 2026-W28
    with pytest.raises(ValueError, match="week"):
        sl.move_cook(cook["id"], "2026-07-20", "dinner")   # 2026-W30


def test_move_cook_across_weeks_updates_the_week_when_allowed(tmp_db):
    cook = _mk_cook()                       # W28, Tue Jul 7 dinner, 1 serving at the anchor
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-09", meal="lunch")

    moved = sl.move_cook(cook["id"], "2026-07-14", "dinner", allow_week_change=True)

    assert (moved["week"], moved["date"], moved["meal"]) == \
        ("2026-W29", "2026-07-14", "dinner")
    slots = {(p["date"], p["meal"]): p["count"] for p in moved["placements"]}
    assert slots == {("2026-07-14", "dinner"): 1.0,    # the home serving came along
                     ("2026-07-09", "lunch"): 1.0}     # the leftover stayed behind
    assert sl.cooks_for_week("2026-W28") == []
    assert [c["id"] for c in sl.cooks_for_week("2026-W29")] == [cook["id"]]
    # The serving left in W28 is now another week's leftover there.
    left = sl.planned_meals_for_week("2026-W28")
    assert [(r["date"], r["meal"], r["anchor"]) for r in left] == \
        [("2026-07-09", "lunch", False)]


def test_move_cook_across_weeks_is_still_refused_by_default(tmp_db):
    cook = _mk_cook()
    with pytest.raises(ValueError, match="outside the cook's week"):
        sl.move_cook(cook["id"], "2026-07-14", "dinner")
    assert sl.get_cook(cook["id"])["week"] == "2026-W28"


def test_move_cook_rejects_an_unknown_cook(tmp_db):
    with pytest.raises(ValueError):
        sl.move_cook(9999, "2026-07-09", "dinner")


def test_move_cook_does_not_change_the_total_placed(tmp_db):
    cook = _mk_cook()
    sl.add_placement(cook["id"], "slot", 2.0, date="2026-07-08", meal="lunch")
    before = sum(p["count"] for p in sl.get_cook(cook["id"])["placements"])

    moved = sl.move_cook(cook["id"], "2026-07-09", "dinner")

    assert sum(p["count"] for p in moved["placements"]) == before
    assert moved["unassigned"] == 3.0


def test_move_cook_preserves_scale_verdict_and_note(tmp_db):
    """A move re-anchors; it is not an edit. Everything the cook records about
    how it went has to survive being dragged across the board."""
    cook = _mk_cook()
    sl.update_cook(cook["id"], make_again=True, cook_note="too salty",
                   notes="batch 2", servings_produced=6.0)

    moved = sl.move_cook(cook["id"], "2026-07-09", "lunch")

    assert moved["scale"] == 1.5
    assert moved["make_again"] is True
    assert moved["cook_note"] == "too salty"
    assert moved["notes"] == "batch 2"
    assert moved["servings_produced"] == 6.0
    assert moved["recipe"] == "Chili"
    assert moved["week"] == "2026-W28"


# --- Bundles: a composite plate as N ordinary cooks -------------------------
#
# The whole point of the shape: every row stays "one recipe at one scale", so
# day_totals, the shopping list, the freezer, cook_history, on_track,
# verdict_nudge and cook_sweep need no bundle awareness at all. The bundle is a
# creation transaction and a display grouping, never a placement constraint.

def _members():
    return [
        {"recipe": "Osso Buco", "scale": 1.0, "servings_produced": 4.0,
         "initial_placement_count": 1.0},
        {"recipe": "Garlic Toast", "scale": 0.5, "servings_produced": 2.0,
         "initial_placement_count": 0.5},
    ]


def test_create_bundle_writes_one_cook_per_sub_recipe(tmp_db, tmp_vault):
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    assert b["bundle_name"] == "Osso Buco Plate"
    assert [c["recipe"] for c in b["cooks"]] == ["Osso Buco", "Garlic Toast"]
    assert {c["bundle_id"] for c in b["cooks"]} == {b["bundle_id"]}
    assert all(c["bundle_name"] == "Osso Buco Plate" for c in b["cooks"])
    # Each keeps its own scale and yield — they are ordinary cooks.
    assert [c["scale"] for c in b["cooks"]] == [1.0, 0.5]
    assert [c["servings_produced"] for c in b["cooks"]] == [4.0, 2.0]


def test_bundle_members_are_placed_at_their_share(tmp_db, tmp_vault):
    """The placement count is the member's share, not 1.0 and not the batch.

    This is what makes a plate's day-total contribution equal its card figure:
    day_totals multiplies per-serving macros by placement.count, and
    meal_nutrition multiplies them by sub_multiplier(1.0, sub.servings).
    """
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    placed = {c["recipe"]: sum(p["count"] for p in c["placements"])
              for c in b["cooks"]}
    assert placed == {"Osso Buco": 1.0, "Garlic Toast": 0.5}
    # Cooking a batch and eating one serving leaves the rest unassigned.
    assert {c["recipe"]: c["unassigned"] for c in b["cooks"]} == {
        "Osso Buco": 3.0, "Garlic Toast": 1.5}


def test_create_bundle_is_all_or_nothing(tmp_db, tmp_vault):
    bad = _members() + [{"recipe": "Beans", "scale": 1.0, "servings_produced": 0}]
    with pytest.raises(ValueError):
        sl.create_bundle("Broken Plate", bad, "2026-W28",
                         date="2026-07-07", meal="dinner")
    assert sl.cooks_for_week("2026-W28") == [], "a rejected plate half-landed"


def test_create_bundle_rejects_an_empty_member_list(tmp_db, tmp_vault):
    with pytest.raises(ValueError):
        sl.create_bundle("Empty Plate", [], "2026-W28",
                         date="2026-07-07", meal="dinner")


def test_a_plain_cook_has_no_bundle(tmp_db, tmp_vault):
    cook = _mk_cook()
    assert cook["bundle_id"] is None
    assert cook["bundle_name"] is None


def test_bundle_columns_are_immutable(tmp_db, tmp_vault):
    """Like `recipe` and `week`: written once, never patched."""
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    with pytest.raises(ValueError):
        sl.update_cook(b["cooks"][0]["id"], bundle_name="Something Else")
    with pytest.raises(ValueError):
        sl.update_cook(b["cooks"][0]["id"], bundle_id="deadbeef")


def test_deleting_one_member_leaves_the_rest_bundled(tmp_db, tmp_vault):
    """The bundle shrinks. No orphan, no cleanup — the bundle IS its members."""
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    sl.delete_cook(b["cooks"][0]["id"])
    survivors = sl.get_bundle(b["bundle_id"])
    assert [c["recipe"] for c in survivors["cooks"]] == ["Garlic Toast"]


def test_deleting_the_last_member_retires_the_bundle(tmp_db, tmp_vault):
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    for c in b["cooks"]:
        sl.delete_cook(c["id"])
    assert sl.get_bundle(b["bundle_id"]) is None


def test_delete_bundle_removes_every_member_and_its_placements(tmp_db, tmp_vault):
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    removed = sl.delete_bundle(b["bundle_id"])
    assert [c["recipe"] for c in removed] == ["Osso Buco", "Garlic Toast"]
    assert sl.cooks_for_week("2026-W28") == []
    assert sl.placements_for_week("2026-W28") == []


def test_move_bundle_re_anchors_every_member(tmp_db, tmp_vault):
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    moved = sl.move_bundle(b["bundle_id"], "2026-07-09", "lunch")
    assert all(c["date"] == "2026-07-09" and c["meal"] == "lunch"
               for c in moved["cooks"])
    # Home servings came along, so the new cell holds the plate's macros.
    placed = {(p["date"], p["meal"]) for c in moved["cooks"]
              for p in c["placements"]}
    assert placed == {("2026-07-09", "lunch")}


def test_move_bundle_outside_its_week_is_refused_whole(tmp_db, tmp_vault):
    """One transaction, so a plate cannot half-move."""
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    with pytest.raises(ValueError):
        sl.move_bundle(b["bundle_id"], "2026-07-20", "lunch")
    still = sl.get_bundle(b["bundle_id"])
    assert all(c["date"] == "2026-07-07" for c in still["cooks"])


def test_a_member_can_still_be_moved_on_its_own(tmp_db, tmp_vault):
    """Permitted by design: you really did move the rice to Tuesday.

    Forbidding it would need a new invariant inside move_cook and break the
    "every consumer works unchanged" premise. The planner groups by
    (bundle_id, date, meal), so it renders as its own card there.
    """
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    sl.move_cook(b["cooks"][1]["id"], "2026-07-08", "lunch")
    cooks = {c["recipe"]: c for c in sl.get_bundle(b["bundle_id"])["cooks"]}
    assert cooks["Osso Buco"]["date"] == "2026-07-07"
    assert cooks["Garlic Toast"]["date"] == "2026-07-08"


def test_find_recent_bundle_absorbs_a_double_tap(tmp_db, tmp_vault):
    b = sl.create_bundle("Osso Buco Plate", _members(), "2026-W28",
                         date="2026-07-07", meal="dinner")
    hit = sl.find_recent_bundle("Osso Buco Plate", "2026-W28",
                                "2026-07-07", "dinner", window_s=10)
    assert hit is not None and hit["bundle_id"] == b["bundle_id"]
    # Outside the window it is a deliberate second plate, not a double-tap.
    assert sl.find_recent_bundle("Osso Buco Plate", "2026-W28",
                                 "2026-07-07", "dinner", window_s=0) is None
    # A different slot is a different plate.
    assert sl.find_recent_bundle("Osso Buco Plate", "2026-W28",
                                 "2026-07-07", "lunch", window_s=10) is None


# --- week_owner: the shopping list's classing rule (day totals use day_summary.week_parts)

def test_week_owner_is_links_then_ledger_then_none(tmp_db, tmp_vault):
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    assert sl.week_owner("2026-W50") is None                       # nothing planned
    (plans / "2026-W50.md").write_text("## Monday (Dec 7)\n### Dinner\n[[Chili]]\n")
    assert sl.week_owner("2026-W50") == "links"                    # hand-written plan
    sl.create_cook(recipe="Chili", week="2026-W50", servings_produced=2.0,
                   date="2026-12-07", meal="dinner")
    assert sl.week_owner("2026-W50") == "ledger"                   # file is now a mirror


def test_week_owner_counts_a_leftover_from_another_week(tmp_db, tmp_vault):
    cook = sl.create_cook(recipe="Chili", week="2026-W49", servings_produced=4.0,
                          date="2026-12-06", meal="dinner")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-12-08", meal="lunch")
    assert sl.week_owner("2026-W50") == "ledger"


def test_week_owner_takes_a_plans_dir(tmp_db, tmp_path):
    (tmp_path / "2026-W50.md").write_text("x")
    assert sl.week_owner("2026-W50", tmp_path) == "links"
