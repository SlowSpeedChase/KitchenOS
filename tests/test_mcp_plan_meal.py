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
