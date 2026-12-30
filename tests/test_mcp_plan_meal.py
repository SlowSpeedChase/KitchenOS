"""add_meal_to_plan / remove_meal_from_plan: ledger-only planner writes."""
from unittest.mock import patch

import pytest

import mcp_server

RECIPE = "Sriracha Lime Chicken Bowls"


@pytest.fixture(autouse=True)
def api_up():
    with patch("mcp_server._require_api", return_value=None), \
         patch("mcp_server._search_recipes", return_value=[{"name": RECIPE}, {"name": "Sriracha Noodles"}]):
        yield


class TestAdd:
    @patch("lib.mcp_tools.place_leftover", return_value={"id": 7})
    @patch("lib.mcp_tools.plan_cook")
    def test_adds_cook_and_leftovers(self, plan, place):
        plan.return_value = {"id": 92, "date": "2026-12-02", "meal": "dinner", "servings_produced": 5.0}
        out = mcp_server.add_meal_to_plan("sriracha lime chicken bowls", "2026-12-02", "Dinner", 5,
                                          leftovers=[{"date": "2026-12-03", "meal": "lunch"}], notes="buy limes")
        plan.assert_called_once_with(RECIPE, "2026-12-02", "dinner", 5, "buy limes")
        place.assert_called_once_with(92, "2026-12-03", "lunch", 1.0)
        assert "Added: Sriracha Lime Chicken Bowls — 2026-12-02 dinner (cook #92, makes 5 servings)" in out
        assert "leftover 2026-12-03 lunch: placed" in out

    @patch("lib.mcp_tools.plan_cook")
    def test_inexact_name_suggests_and_writes_nothing(self, plan):
        out = mcp_server.add_meal_to_plan("sriracha", "2026-12-02")
        assert "Did you mean: Sriracha Lime Chicken Bowls; Sriracha Noodles" in out and plan.call_count == 0

    @pytest.mark.parametrize("args,msg", [(("2026-12-02", "brunch"), "Meal must be"), (("12/02", "dinner"), "YYYY-MM-DD")])
    @patch("lib.mcp_tools.plan_cook")
    def test_validation_before_any_write(self, plan, args, msg):
        assert msg in mcp_server.add_meal_to_plan(RECIPE, *args) and plan.call_count == 0

    @patch("lib.mcp_tools.plan_cook")
    def test_bad_leftover_rejected_before_cook_is_created(self, plan):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", leftovers=[{"date": "2026-12-03"}])
        assert "Not added: leftover" in out and plan.call_count == 0

    @patch("lib.mcp_tools.plan_cook", return_value={"id": 92, "date": "2026-12-02", "meal": "dinner",
                                                    "servings_produced": 5.0, "_duplicate": True})
    def test_duplicate_reported(self, _):
        assert mcp_server.add_meal_to_plan(RECIPE, "2026-12-02").startswith("Already on the plan")

    @patch("lib.mcp_tools.plan_cook", return_value={"error": "recipe not found"})
    def test_api_error_surfaces(self, _):
        assert mcp_server.add_meal_to_plan(RECIPE, "2026-12-02") == "Not added: recipe not found"


SIDE, SIDE_2 = "Refried Beans", "Cilantro Rice"


def _library(*names, pairs=(SIDE, SIDE_2)):
    """A fake _search_recipes: RECIPE pairs with ``pairs``; ``names`` exist."""
    rows = [{"name": RECIPE, "pairs_with": list(pairs)}] + [{"name": n, "pairs_with": []} for n in names]
    return lambda query=None, **_: [r for r in rows if query.lower() in r["name"].lower()]


class TestPairings:
    """A recipe's pairs_with: suggested by default, planned with include_pairings."""

    @pytest.fixture(autouse=True)
    def planner(self):
        self.ids = iter(range(92, 99))

        def plan(recipe, date, meal, servings, notes):
            return {"id": next(self.ids), "recipe": recipe, "date": date, "meal": meal,
                    "servings_produced": servings or 8.0}
        with patch("mcp_server._search_recipes", side_effect=_library(SIDE, SIDE_2)), \
             patch("lib.mcp_tools.plan_cook", side_effect=plan) as self.plan, \
             patch("lib.mcp_tools.week_board", return_value={"cooks": []}) as self.board:
            yield

    def _planned(self):
        return [c.args for c in self.plan.call_args_list]

    def test_default_suggests_and_plans_only_the_main(self):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02")
        assert [a[0] for a in self._planned()] == [RECIPE]
        assert f"Pairs well with: {SIDE}; {SIDE_2}" in out

    def test_include_plans_sides_on_the_same_day_and_meal(self):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", "Lunch", 5, notes="buy limes",
                                          include_pairings=True)
        assert self._planned() == [(RECIPE, "2026-12-02", "lunch", 5, "buy limes"),
                                   (SIDE, "2026-12-02", "lunch", None, None),
                                   (SIDE_2, "2026-12-02", "lunch", None, None)]
        assert f"- side {SIDE}: added (cook #93, makes 8 servings)" in out
        assert "Pairs well with" not in out

    def test_a_side_already_in_the_slot_is_not_planned_twice(self):
        self.board.return_value = {"cooks": [{"id": 5, "recipe": SIDE, "placements": [
            {"destination": "slot", "date": "2026-12-02", "meal": "dinner"}]}],
            "foreign_placements": [{"recipe": SIDE_2, "date": "2026-12-02", "meal": "dinner"}]}
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert [a[0] for a in self._planned()] == [RECIPE]
        assert f"- side {SIDE}: already planned there" in out

    def test_the_same_side_at_another_meal_is_still_planned(self):
        self.board.return_value = {"cooks": [{"id": 5, "recipe": SIDE, "placements": [
            {"destination": "slot", "date": "2026-12-02", "meal": "lunch"}]}]}
        mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert SIDE in [a[0] for a in self._planned()]

    def test_a_side_no_longer_in_the_library(self):
        with patch("mcp_server._search_recipes", side_effect=_library(SIDE_2)):
            assert f"Pairs well with: {SIDE_2}" in mcp_server.add_meal_to_plan(RECIPE, "2026-12-02")
            out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert f"- side {SIDE}: not planned (" in out
        assert SIDE not in [a[0] for a in self._planned()]

    def test_one_failed_side_leaves_the_rest_planned(self):
        self.plan.side_effect = [{"id": 92, "date": "2026-12-02", "meal": "dinner", "servings_produced": 4.0},
                                 {"error": "boom"},
                                 {"id": 94, "date": "2026-12-02", "meal": "dinner", "servings_produced": 4.0,
                                  "dislike_hits": [{"item": "bell pepper"}]}]
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert out.startswith("Added:") and f"- side {SIDE}: not planned (boom)" in out
        assert f"- side {SIDE_2}: added" in out and "bell pepper" in out

    def test_no_sides_when_the_main_is_not_added(self):
        self.plan.side_effect = [{"error": "recipe not found"}]
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert out == "Not added: recipe not found" and self.plan.call_count == 1

    def test_a_recipe_without_pairings_says_nothing(self):
        with patch("mcp_server._search_recipes", side_effect=_library(pairs=())):
            out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-02", include_pairings=True)
        assert "\n" not in out and self.board.call_count == 0


class TestSetPairings:
    @patch("mcp_server._set_pairings", return_value={"recipe": RECIPE, "pairs_with": [SIDE]})
    def test_sets(self, call):
        out = mcp_server.set_pairings(RECIPE.lower(), [SIDE])
        call.assert_called_once_with(RECIPE, [SIDE])
        assert out == f"{RECIPE} pairs with: {SIDE}"

    @patch("mcp_server._set_pairings", return_value={"recipe": RECIPE, "pairs_with": []})
    def test_clears(self, _):
        assert mcp_server.set_pairings(RECIPE, []) == f"{RECIPE} has no pairings now."

    @patch("mcp_server._set_pairings", return_value={"error": "No recipe is named 'Nope'."})
    def test_error(self, _):
        assert mcp_server.set_pairings(RECIPE, ["Nope"]) == "Not changed: No recipe is named 'Nope'."

    @patch("mcp_server._set_pairings")
    def test_inexact_recipe_writes_nothing(self, call):
        assert "Did you mean" in mcp_server.set_pairings("sriracha", [SIDE]) and call.call_count == 0

    @patch("mcp_server._save_recipe", return_value={"status": "success", "recipe_name": "T"})
    def test_save_recipe_passes_pairings_only_when_given(self, save):
        mcp_server.save_recipe("T", [], [])
        assert "pairs_with" not in save.call_args.args[0]
        mcp_server.save_recipe("T", [], [], pairs_with=[SIDE])
        assert save.call_args.args[0]["pairs_with"] == [SIDE]


def _board(cooked_at=None):
    return {"cooks": [{"id": 92, "recipe": RECIPE, "date": "2026-12-02", "meal": "dinner", "cooked_at": cooked_at,
                       "placements": [{"id": 1, "destination": "slot", "date": "2026-12-02", "meal": "dinner"},
                                      {"id": 2, "destination": "slot", "date": "2026-12-03", "meal": "lunch"}]}]}


class TestRemove:
    @patch("lib.mcp_tools.delete_cook", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.week_board", return_value=_board())
    def test_cook_slot_removes_whole_cook(self, board, delete):
        out = mcp_server.remove_meal_from_plan("2026-12-02", "dinner")
        board.assert_called_once_with("2026-W49")
        delete.assert_called_once_with(92)
        assert "and its 1 leftover/freezer placement(s)" in out

    @patch("lib.mcp_tools.delete_cook")
    @patch("lib.mcp_tools.delete_placement", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.week_board", return_value=_board())
    def test_leftover_slot_removes_only_that_serving(self, _, placement, cook):
        out = mcp_server.remove_meal_from_plan("2026-12-03", "lunch")
        placement.assert_called_once_with(2)
        assert cook.call_count == 0 and "leftover" in out

    @patch("lib.mcp_tools.delete_cook")
    @patch("lib.mcp_tools.week_board", return_value=_board(cooked_at="2026-12-02T19:00:00Z"))
    def test_cooked_meal_is_never_removed(self, _, delete):
        assert "already marked cooked" in mcp_server.remove_meal_from_plan("2026-12-02", "dinner")
        assert delete.call_count == 0

    @patch("lib.mcp_tools.week_board", return_value=_board())
    def test_empty_slot(self, _):
        assert mcp_server.remove_meal_from_plan("2026-12-04", "dinner") == "Nothing planned for 2026-12-04 dinner."


def _foreign_board():
    """A week holding only another week's leftover (cook #50 lives in W49)."""
    return {"cooks": [], "foreign_placements": [
        {"id": 77, "cook_id": 50, "recipe": "Stew", "date": "2026-12-15", "meal": "lunch", "count": 1.0}]}


class TestForeignLeftovers:
    @patch("lib.mcp_tools.delete_cook")
    @patch("lib.mcp_tools.delete_placement", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.week_board", return_value=_foreign_board())
    def test_removes_the_placement_not_the_source_cook(self, board, placement, cook):
        out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch")
        board.assert_called_once_with("2026-W51")
        placement.assert_called_once_with(77)
        assert cook.call_count == 0
        assert out == "Removed the leftover Stew serving from 2026-12-15 lunch."

    @patch("lib.mcp_tools.delete_placement")
    @patch("lib.mcp_tools.week_board", return_value=_foreign_board())
    def test_recipe_filter_applies_to_foreign_leftovers(self, _, placement):
        out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch", recipe="Oats")
        assert out.startswith("Nothing planned") and placement.call_count == 0


class TestConversionReported:
    MSG = "2026-W51: its meals were converted from the old format, so servings may have changed."

    @patch("lib.mcp_tools.delete_placement",
           return_value={"status": "deleted", "converted_weeks": ["2026-W51"], "converted_message": MSG})
    @patch("lib.mcp_tools.week_board", return_value=_foreign_board())
    def test_remove_says_the_week_was_converted(self, *_):
        out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch")
        assert out == ("Removed the leftover Stew serving from 2026-12-15 lunch. "
                       "Note: week " + self.MSG)

    @patch("lib.mcp_tools.place_leftover", return_value={"id": 7})
    @patch("lib.mcp_tools.plan_cook")
    def test_add_says_the_week_was_converted(self, plan, _):
        plan.return_value = {"id": 92, "date": "2026-12-15", "meal": "dinner", "servings_produced": 1.0,
                             "converted_weeks": ["2026-W51"], "converted_message": self.MSG}
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-15")
        assert out.splitlines()[-1] == "Note: week " + self.MSG


class TestRound2:
    MSG = "2026-W51: its meals were converted from the old format, so servings may have changed."

    @patch("lib.mcp_tools.delete_placement",
           return_value={"error": "placement not found", "converted_message": MSG})
    @patch("lib.mcp_tools.week_board", return_value=_foreign_board())
    def test_an_error_reply_keeps_the_conversion_note(self, *_):
        out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch")
        assert out == "Not removed: placement not found Note: week " + self.MSG

    @patch("lib.mcp_tools.plan_cook", return_value={"error": "recipe not found", "converted_message": MSG})
    def test_an_add_error_keeps_the_conversion_note(self, _):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-15")
        assert out == "Not added: recipe not found Note: week " + self.MSG

    @pytest.mark.parametrize("fn,method,args", [
        ("delete_cook", "delete", (5,)), ("delete_placement", "delete", (5,)),
        ("place_leftover", "post", (5, "2026-12-15", "lunch")),
        ("plan_cook", "post", ("Stew", "2026-12-15", "lunch"))])
    def test_api_errors_carry_the_conversion_through(self, fn, method, args):
        from lib import mcp_tools as mt

        class R:
            status_code = 409
            content = b"x"

            def json(self):
                return {"error": "over capacity", "converted_weeks": ["2026-W51"],
                        "converted_message": TestRound2.MSG}
        with patch(f"lib.mcp_tools.requests.{method}", return_value=R()):
            out = getattr(mt, fn)(*args)
        assert out["error"] == "over capacity" and out["converted_message"] == self.MSG

    @staticmethod
    def _same_recipe_board():
        """Tue lunch holds W51's own Stew cook AND a Stew leftover from W50's cook."""
        return {"cooks": [{"id": 60, "recipe": "Stew", "date": "2026-12-15", "meal": "lunch",
                           "cooked_at": None, "placements": [
                               {"id": 61, "destination": "slot", "date": "2026-12-15", "meal": "lunch"}]}],
                "foreign_placements": [{"id": 77, "cook_id": 50, "recipe": "Stew",
                                        "date": "2026-12-15", "meal": "lunch", "count": 1.0}]}

    @patch("lib.mcp_tools.delete_cook")
    @patch("lib.mcp_tools.delete_placement")
    def test_same_recipe_twice_asks_for_leftover(self, placement, cook):
        with patch("lib.mcp_tools.week_board", return_value=self._same_recipe_board()):
            out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch", recipe="Stew")
        assert "leftover=true" in out and placement.call_count == 0 and cook.call_count == 0

    @patch("lib.mcp_tools.delete_cook")
    @patch("lib.mcp_tools.delete_placement", return_value={"status": "deleted"})
    def test_leftover_true_picks_the_leftover(self, placement, cook):
        with patch("lib.mcp_tools.week_board", return_value=self._same_recipe_board()):
            out = mcp_server.remove_meal_from_plan("2026-12-15", "lunch", recipe="Stew", leftover=True)
        placement.assert_called_once_with(77)
        assert cook.call_count == 0 and "leftover Stew" in out

    @patch("lib.mcp_tools.delete_cook", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.delete_placement")
    def test_leftover_false_picks_the_cook(self, placement, cook):
        with patch("lib.mcp_tools.week_board", return_value=self._same_recipe_board()):
            mcp_server.remove_meal_from_plan("2026-12-15", "lunch", leftover=False)
        cook.assert_called_once_with(60)
        assert placement.call_count == 0

    def test_docstring_names_the_leftover_parameter(self):
        assert "leftover" in mcp_server.remove_meal_from_plan.__doc__.split("Args:")[1]


def test_annotations():
    tools = {t.name: t for t in __import__("asyncio").run(mcp_server.mcp.list_tools())}
    assert tools["add_meal_to_plan"].annotations.readOnlyHint is False
    assert tools["add_meal_to_plan"].annotations.destructiveHint is False
    assert tools["remove_meal_from_plan"].annotations.destructiveHint is True


BARS = {"id": 7, "recipe": RECIPE, "date": "2026-12-30", "meal": "snack", "cooked_at": None,
        "servings_produced": 24.0, "for_others": True, "for_others_servings": 24.0,
        "placements": []}


class TestForOthers:
    @patch("lib.mcp_tools.plan_cook", return_value=BARS)
    def test_add_for_others(self, plan):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", for_others=True,
                                          servings_to_eat=2)
        plan.assert_called_once_with(RECIPE, "2026-12-30", "snack", None, None,
                                     for_others=True, servings_to_eat=2)
        assert "for others: 24" in out

    @patch("lib.mcp_tools.plan_cook")
    def test_servings_to_eat_needs_for_others(self, plan):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", servings_to_eat=2)
        assert out.startswith("Not added:") and plan.call_count == 0

    @patch("lib.mcp_tools.plan_cook", return_value={**BARS, "for_others": False, "_duplicate": True})
    def test_a_duplicate_that_is_not_marked_says_so(self, _):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", for_others=True)
        assert "set_cook_for_others" in out

    @patch("lib.mcp_tools.set_for_others",
           return_value={**BARS, "for_others_servings": 22.0})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [{**BARS, "for_others": False}]})
    def test_mark_an_existing_cook(self, _, mark):
        out = mcp_server.set_cook_for_others("2026-12-30", "Snack", RECIPE.lower(),
                                             servings_to_eat=2)
        mark.assert_called_once_with(7, True, 2)
        assert out == f"{RECIPE} on 2026-12-30 snack is for others: 22 of 24 servings; you eat 2."

    @patch("lib.mcp_tools.set_for_others", return_value={**BARS, "for_others": False})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_unmark(self, _, mark):
        out = mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE, for_others=False)
        mark.assert_called_once_with(7, False, None)
        assert "back on your own plan" in out

    @patch("lib.mcp_tools.set_for_others")
    @patch("lib.mcp_tools.week_board")
    def test_nothing_or_two_matches_change_nothing(self, board, mark):
        board.return_value = {"cooks": []}
        assert "Nothing cooked" in mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE)
        board.return_value = {"cooks": [BARS, {**BARS, "id": 8}]}
        assert "2 cooks" in mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE)
        assert mark.call_count == 0

    @patch("lib.mcp_tools.set_for_others", return_value={"error": "a dish on a plate"})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_api_refusal_surfaces(self, *_):
        assert mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE) \
            == "Not changed: a dish on a plate"

    @patch("lib.mcp_tools.delete_cook", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_remove_finds_a_cook_with_no_servings(self, _, delete):
        out = mcp_server.remove_meal_from_plan("2026-12-30", "snack")
        delete.assert_called_once_with(7)
        assert out == f"Removed {RECIPE} from 2026-12-30 snack."


@patch("lib.mcp_tools.requests.post")
def test_plan_cook_picks_the_serving_default_from_the_marker(post):
    from lib import mcp_tools
    post.return_value.status_code = 201
    post.return_value.json.return_value = {"id": 7}
    mcp_tools.plan_cook(RECIPE, "2026-12-30", "snack", for_others=True)
    body = post.call_args.kwargs["json"]
    assert body["for_others"] is True and body["initial_placement_count"] == 0.0
    mcp_tools.plan_cook(RECIPE, "2026-12-30", "snack")
    body = post.call_args.kwargs["json"]
    assert "for_others" not in body and body["initial_placement_count"] == 1.0


@patch("lib.mcp_tools.place_leftover", return_value={"id": 9})
@patch("lib.mcp_tools.plan_cook", return_value=BARS)
def test_for_others_count_leaves_out_placed_leftovers(*_):
    out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", for_others=True,
                                      leftovers=[{"date": "2026-12-31", "meal": "lunch", "count": 3}])
    assert "for others: 21 servings" in out


@patch("lib.mcp_tools.set_for_others", return_value={
    **BARS, "for_others_servings": 22.0,
    "placements": [{"id": 1, "destination": "slot", "date": "2026-12-30", "meal": "snack", "count": 2.0},
                   {"id": 2, "destination": "slot", "date": "2026-12-31", "meal": "lunch", "count": 1.0}]})
@patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
def test_marking_again_reports_the_servings_kept(*_):
    assert mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE).endswith("you eat 2.")


@patch("lib.mcp_tools.plan_cook")
def test_a_side_cooked_for_others_with_no_servings_is_not_planned_twice(plan):
    plan.return_value = {"id": 92, "date": "2026-12-30", "meal": "snack", "servings_produced": 4.0}
    with patch("mcp_server._search_recipes", side_effect=_library(SIDE, pairs=(SIDE,))), \
         patch("lib.mcp_tools.week_board", return_value={"cooks": [{**BARS, "recipe": SIDE}]}):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", include_pairings=True)
    assert f"- side {SIDE}: already planned there" in out and plan.call_count == 1


FREEZER = {"id": 3, "destination": "freezer", "date": None, "meal": None, "count": 4.0}
TRASH = {"id": 4, "destination": "trash", "date": None, "meal": None, "count": 1.0}
LATER = {"id": 2, "destination": "slot", "date": "2026-12-31", "meal": "lunch", "count": 1.0}


def _bars_board(for_others, *placements):
    return {"cooks": [{**BARS, "for_others": for_others, "placements": list(placements)}]}


@pytest.mark.parametrize("placement", [FREEZER, LATER], ids=["freezer only", "later leftover only"])
@patch("lib.mcp_tools.delete_placement")
@patch("lib.mcp_tools.delete_cook")
def test_an_ordinary_cook_without_its_own_serving_is_not_removed(cook, gone, placement):
    with patch("lib.mcp_tools.week_board", return_value=_bars_board(False, placement)):
        out = mcp_server.remove_meal_from_plan("2026-12-30", "snack")
    assert out == "Nothing planned for 2026-12-30 snack."
    assert cook.call_count == 0 and gone.call_count == 0


@pytest.mark.parametrize("placement", [FREEZER, TRASH], ids=["freezer", "trash"])
@patch("lib.mcp_tools.delete_placement")
@patch("lib.mcp_tools.delete_cook")
def test_a_for_others_cook_with_frozen_or_thrown_out_servings_is_kept(cook, gone, placement):
    with patch("lib.mcp_tools.week_board", return_value=_bars_board(True, LATER, placement)):
        out = mcp_server.remove_meal_from_plan("2026-12-30", "snack")
    assert out == (f"Not removed: {RECIPE} has servings in the freezer or already thrown out; "
                   "change it in the planner.")
    assert cook.call_count == 0 and gone.call_count == 0


@patch("lib.mcp_tools.delete_cook", return_value={"status": "deleted"})
@patch("lib.mcp_tools.week_board", return_value=_bars_board(True, LATER))
def test_a_for_others_cook_takes_its_later_leftovers_with_it(_, cook):
    out = mcp_server.remove_meal_from_plan("2026-12-30", "snack")
    cook.assert_called_once_with(7)
    assert "and its 1 leftover/freezer placement(s)" in out


@patch("lib.mcp_tools.set_for_others", return_value={
    **BARS, "for_others": False,
    "placements": [{"id": 1, "destination": "slot", "date": "2026-12-30", "meal": "snack", "count": 1.0}]})
@patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
def test_unmarking_says_what_you_now_eat(*_):
    out = mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE, for_others=False)
    assert out == f"{RECIPE} on 2026-12-30 snack is back on your own plan; you eat 1."


@pytest.mark.parametrize("eat,body", [(None, {"for_others": True}),
                                      (2, {"for_others": True, "servings_to_eat": 2})])
@patch("lib.mcp_tools.requests.patch")
def test_set_for_others_patches_the_cook(send, eat, body):
    from lib import mcp_tools
    send.return_value.status_code = 200
    send.return_value.json.return_value = {"id": 7}
    assert mcp_tools.set_for_others(7, True, eat) == {"id": 7}
    send.assert_called_once_with(f"{mcp_tools.API_BASE}/api/cooks/7", json=body, timeout=30)


@patch("lib.mcp_tools.requests.patch")
def test_set_for_others_returns_the_api_error(send):
    from lib import mcp_tools
    send.return_value.status_code = 400
    send.return_value.json.return_value = {"error": "a dish on a plate"}
    assert mcp_tools.set_for_others(7, True) == {"error": "a dish on a plate"}
