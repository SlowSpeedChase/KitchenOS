"""Tests for MCP tool implementations."""
import json
from unittest.mock import patch, MagicMock

import pytest

from lib.mcp_tools import (
    extract_recipe,
    save_recipe,
    search_recipes,
    get_recipe,
    get_meal_plan,
    get_meal_window,
    update_meal_plan,
    generate_shopping_list,
    send_to_reminders,
    create_things_task,
)

API_BASE = "http://localhost:5001"


class TestExtractRecipe:
    @patch('lib.mcp_tools.requests.post')
    def test_extract_recipe_success(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {"status": "success", "recipe": "Butter Chicken"}
        )
        result = extract_recipe("https://www.youtube.com/watch?v=abc123")
        assert result["status"] == "success"
        assert result["recipe"] == "Butter Chicken"
        mock_post.assert_called_once_with(
            f"{API_BASE}/extract",
            json={"url": "https://www.youtube.com/watch?v=abc123"},
            timeout=310,
        )

    @patch('lib.mcp_tools.requests.post')
    def test_extract_recipe_api_error(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=500,
            json=lambda: {"status": "error", "message": "Ollama down"}
        )
        result = extract_recipe("https://www.youtube.com/watch?v=abc123")
        assert result["status"] == "error"


class TestSearchRecipes:
    @patch('lib.mcp_tools.requests.get')
    def test_search_recipes_filters_by_query(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [
                {"name": "Butter Chicken", "cuisine": "Indian", "protein": "chicken"},
                {"name": "Pasta Aglio", "cuisine": "Italian", "protein": None},
            ]
        )
        result = search_recipes(query="butter")
        assert len(result) == 1
        assert result[0]["name"] == "Butter Chicken"

    @patch('lib.mcp_tools.requests.get')
    def test_search_recipes_no_query_returns_all(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [
                {"name": "Butter Chicken"},
                {"name": "Pasta Aglio"},
            ]
        )
        result = search_recipes()
        assert len(result) == 2


class TestGetRecipe:
    @patch('lib.mcp_tools.requests.get')
    def test_get_recipe_success(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"title": "Butter Chicken", "servings": 4}
        )
        result = get_recipe("Butter Chicken")
        assert result["title"] == "Butter Chicken"


class TestGetMealPlan:
    @patch('lib.mcp_tools.requests.get')
    def test_get_meal_plan_success(self, mock_get):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {"week": "2026-W11", "days": []}
        )
        result = get_meal_plan("2026-W11")
        assert result["week"] == "2026-W11"


class TestGetMealWindow:
    @patch('lib.mcp_tools.requests.get')
    def test_start_hits_window_endpoint_with_the_param(self, mock_get):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"dates": ["2026-12-11"]})
        result = get_meal_window("today")
        assert result == {"dates": ["2026-12-11"]}
        url = mock_get.call_args.args[0]
        assert url.endswith("/api/window")
        assert mock_get.call_args.kwargs["params"] == {"start": "today"}

    @patch('lib.mcp_tools.requests.get')
    def test_week_text_comes_from_the_one_source(self, mock_get):
        import mcp_server

        def answer(url, **kwargs):
            if url.endswith("/api/day-macros"):
                assert kwargs["params"] == {"week": "2026-W11"}
                body = {"days": {"2026-03-09": {"text": "1901 / 2000 kcal · 3 of 4 meals planned"},
                                 "2026-03-10": {"text": ""}}}
            else:
                body = {"week": "2026-W11"}
            return MagicMock(status_code=200, json=lambda: body)

        mock_get.side_effect = answer
        with patch.object(mcp_server, "_require_api", return_value=None):
            out = json.loads(mcp_server.get_meal_plan(week="2026-W11"))
        assert out["nutrition_by_day"] == {"2026-03-09": "1901 / 2000 kcal · 3 of 4 meals planned"}
        urls = [c.args[0] for c in mock_get.call_args_list]
        assert not any("/api/week-board/" in u for u in urls)

    @patch('lib.mcp_tools.requests.get')
    def test_api_400_is_an_error(self, mock_get):
        mock_get.return_value = MagicMock(status_code=400, json=lambda: {"error": "bad start"})
        assert get_meal_window("nope") == {"error": "bad start"}

    @patch('lib.mcp_tools.requests.get')
    def test_week_still_uses_the_week_endpoint(self, mock_get):
        import mcp_server
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"week": "2026-W11"})
        with patch.object(mcp_server, "_require_api", return_value=None):
            mcp_server.get_meal_plan(week="2026-W11")
        # The tool also reads the week board for nutrition_by_day afterwards,
        # so the plan request is one of the calls, not necessarily the last.
        urls = [c.args[0] for c in mock_get.call_args_list]
        assert any(u.endswith("/api/meal-plan/2026-W11") for u in urls)
        assert not any(u.endswith("/api/window") for u in urls)

    @patch('lib.mcp_tools.requests.get')
    def test_start_through_the_tool_passes_today_unresolved(self, mock_get):
        import mcp_server
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"dates": []})
        with patch.object(mcp_server, "_require_api", return_value=None):
            mcp_server.get_meal_plan(start="today")
        assert mock_get.call_args.kwargs["params"] == {"start": "today"}

    @patch('lib.mcp_tools.requests.get')
    def test_week_and_start_together_is_an_error_without_a_request(self, mock_get):
        import mcp_server
        with patch.object(mcp_server, "_require_api", return_value=None):
            out = mcp_server.get_meal_plan(week="2026-W11", start="today")
        assert out.startswith("Error:")
        mock_get.assert_not_called()

    @patch('lib.mcp_tools.requests.get')
    def test_api_400_through_the_tool_reads_as_error(self, mock_get):
        import mcp_server
        mock_get.return_value = MagicMock(status_code=400, json=lambda: {"error": "bad start"})
        with patch.object(mcp_server, "_require_api", return_value=None):
            assert mcp_server.get_meal_plan(start="nope") == "Error: bad start"


class TestUpdateMealPlan:
    @patch('lib.mcp_tools.requests.put')
    def test_update_meal_plan_success(self, mock_put):
        mock_put.return_value = MagicMock(
            status_code=200,
            json=lambda: {"status": "saved", "week": "2026-W11"}
        )
        days = [{"day": "Monday", "date": "2026-03-09", "breakfast": None, "lunch": None, "dinner": {"name": "Pasta", "servings": 1}}]
        result = update_meal_plan("2026-W11", days)
        assert result["status"] == "saved"


class TestGenerateShoppingList:
    @patch('lib.mcp_tools.requests.post')
    def test_generate_shopping_list_success(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {"success": True, "item_count": 12, "recipes": ["Pasta", "Chicken"]}
        )
        result = generate_shopping_list("2026-W11")
        assert result["success"] is True
        assert result["item_count"] == 12


class TestSendToReminders:
    @patch('lib.mcp_tools.requests.post')
    def test_send_to_reminders_success(self, mock_post):
        mock_post.return_value = MagicMock(
            status_code=200,
            json=lambda: {"success": True, "items_sent": 10, "items_skipped": 2}
        )
        result = send_to_reminders("2026-W11")
        assert result["success"] is True
        assert result["items_sent"] == 10


class TestCreateThingsTask:
    @patch('lib.mcp_tools.subprocess.run')
    def test_create_things_task(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        result = create_things_task("Review Butter Chicken", notes="Check seasoning")
        assert result["status"] == "created"
        call_args = mock_run.call_args[0][0]
        assert call_args[0] == "open"
        assert "things:///add" in call_args[1]


class TestNextSevenDaysList:
    """week="rolling" is the next-7-days list; for it the MCP process computes no dates."""

    def _call(self, name, *args, **kwargs):
        import mcp_server
        with patch.object(mcp_server, "_require_api", return_value=None):
            return getattr(mcp_server, name)(*args, **kwargs)

    def test_week_passes_rolling_through_and_defaults_to_the_iso_week(self):
        import mcp_server
        assert mcp_server._week("rolling") == "rolling"
        assert mcp_server._week(" Rolling ") == "rolling"
        assert mcp_server._week("2026-W49") == "2026-W49"
        assert mcp_server._week(None).startswith("20") and "-W" in mcp_server._week(None)

    @patch('lib.mcp_tools.requests.post')
    def test_generate_posts_rolling_and_names_the_window(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {
            "success": True, "item_count": 4, "recipes": ["Chili"],
            "label": "Dec 11 - Dec 17, 2026", "window_start": "2026-12-11"})
        out = self._call("generate_shopping_list", week="rolling")
        assert mock_post.call_args.kwargs["json"] == {"week": "rolling"}
        assert "4 items" in out and "Dec 11 - Dec 17, 2026" in out
        assert "rolling" not in out

    @patch('lib.mcp_tools.requests.post')
    def test_generate_without_a_week_still_posts_the_iso_week(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {
            "success": True, "item_count": 1, "recipes": []})
        self._call("generate_shopping_list")
        sent = mock_post.call_args.kwargs["json"]["week"]
        assert sent != "rolling" and "-W" in sent

    @patch('lib.mcp_tools.requests.get')
    def test_get_reads_the_rolling_list(self, mock_get):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"rows": [
            {"id": "a", "text": "2 cups dried beans", "completed": False},
            {"id": "b", "text": "1 lb ground beef", "completed": True}]})
        out = self._call("get_shopping_list", week="rolling")
        assert mock_get.call_args.args[0].endswith("/api/shopping-list/saved/rolling")
        assert "1 to buy, 1 checked off" in out and "- [x] #2 1 lb ground beef" in out
        assert "rolling" not in out

    @patch('lib.mcp_tools.requests.get')
    def test_get_empty_and_error_read_as_the_next_7_days_list(self, mock_get):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {"rows": []})
        assert "next 7 days" in self._call("get_shopping_list", week="rolling")
        mock_get.return_value = MagicMock(status_code=404, json=lambda: {"error": "No saved list"})
        out = self._call("get_shopping_list", week="rolling")
        assert "No saved list" in out and "rolling" not in out

    @patch('lib.mcp_tools.requests.post')
    def test_preview_posts_rolling_and_shows_the_window(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {
            "success": True, "items": ["2 cups dried beans"], "label": "Dec 11 - Dec 17, 2026"})
        out = self._call("preview_shopping_list", week="rolling")
        assert mock_post.call_args.kwargs["json"]["week"] == "rolling"
        assert "next 7 days" in out and "2 cups dried beans" in out and "rolling" not in out

    @patch('lib.mcp_tools.requests.post')
    @patch('lib.mcp_tools.requests.get')
    def test_check_off_targets_the_rolling_list(self, mock_get, mock_post):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {
            "content_hash": "h", "rows": [{"id": "gen:beans", "text": "2 cups dried beans"}]})
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {"ok": True})
        out = self._call("check_off_shopping_item", "beans", week="rolling")
        assert mock_get.call_args.args[0].endswith("/api/shopping-list/saved/rolling")
        assert mock_post.call_args.args[0].endswith("/api/shopping-list/saved/rolling/completion")
        assert out.startswith("Checked off: 2 cups dried beans") and "rolling" not in out

    @patch('lib.mcp_tools.requests.post')
    @patch('lib.mcp_tools.requests.get')
    def test_check_off_matches_a_row_that_carries_the_extra_note(self, mock_get, mock_post):
        text = "1 cup kidney beans (extra; 1 cup kidney beans already bought)"
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {
            "content_hash": "h", "rows": [{"id": "gen:k", "text": text},
                                          {"id": "gen:c", "text": "8 corn tortillas"}]})
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {"ok": True})
        for needle in ("kidney beans", "Kidney Beans", text):
            out = self._call("check_off_shopping_item", needle, week="rolling")
            assert out.startswith("Checked off: 1 cup kidney beans (extra;"), (needle, out)
            assert mock_post.call_args.kwargs["json"]["row_id"] == "gen:k"

    @patch('lib.mcp_tools.requests.get')
    @patch('lib.mcp_tools.requests.post')
    def test_add_item_targets_the_rolling_list(self, mock_post, mock_get):
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {
            "rows": [], "stale": False, "label": "Dec 11 - Dec 17, 2026"})
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {
            "added": {"text": "paper towels"}})
        out = self._call("add_shopping_item", "paper towels", week="rolling")
        assert mock_post.call_args.args[0].endswith("/api/shopping-list/saved/rolling/items")
        assert "next 7 days" in out and "paper towels" in out and "rolling" not in out

    # X4: the bracketed note is not part of what a needle matches.

    @patch('lib.mcp_tools.requests.post')
    @patch('lib.mcp_tools.requests.get')
    def test_check_off_does_not_match_inside_the_already_bought_note(self, mock_get, mock_post):
        text = "2 cups flour (extra; 4 cups flour already bought)"
        mock_get.return_value = MagicMock(status_code=200, json=lambda: {
            "content_hash": "h", "rows": [{"id": "gen:f", "text": text},
                                          {"id": "gen:s", "text": "1 head garlic (ticked earlier for 4 cups flour)"}]})
        mock_post.return_value = MagicMock(status_code=200, json=lambda: {"ok": True})
        out = self._call("check_off_shopping_item", "4 cups flour", week="rolling")
        assert out.startswith("Error: No shopping list row matches"), out
        assert not mock_post.called
        for needle in ("2 cups flour", text):
            out = self._call("check_off_shopping_item", needle, week="rolling")
            assert out.startswith("Checked off: 2 cups flour (extra;"), (needle, out)
            assert mock_post.call_args.kwargs["json"]["row_id"] == "gen:f"

    # X2: a stale next-7-days list is rebuilt before the connector reads or changes it.

    STALE = {"content_hash": "old", "stale": True, "window_start": "2026-12-10",
             "label": "Dec 10 - Dec 16, 2026",
             "rows": [{"id": "gen:b", "text": "2 cups dried beans", "completed": True}]}
    FRESH = {"content_hash": "new", "stale": False, "window_start": "2026-12-11",
             "label": "Dec 11 - Dec 17, 2026",
             "rows": [{"id": "gen:b", "text": "2 cups dried beans", "completed": False}]}

    def _gets(self, *payloads):
        queue = list(payloads)

        def get(url, *a, **kw):
            body = queue.pop(0) if len(queue) > 1 else queue[0]
            return MagicMock(status_code=200, json=lambda b=body: b)
        return get

    def _posts(self, generate):
        calls = []

        def post(url, *a, **kw):
            calls.append((url, kw.get("json")))
            if url.endswith("/generate-shopping-list"):
                return MagicMock(status_code=200, json=lambda: generate)
            return MagicMock(status_code=200, json=lambda: {"added": {"text": "foil"}})
        return post, calls

    def test_a_stale_list_is_rebuilt_then_read(self):
        post, calls = self._posts({"success": True, "item_count": 1, "window_start": "2026-12-11"})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets(self.STALE, self.FRESH)), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("get_shopping_list", week="rolling")
        assert calls[0] == (calls[0][0], {"week": "rolling"})
        assert calls[0][0].endswith("/generate-shopping-list")
        assert "- [ ] #1 2 cups dried beans" in out and "could not update" not in out

    def test_a_failed_rebuild_reads_the_stale_list_and_says_so(self):
        post, calls = self._posts({"success": False, "error": "No meal plan covers these dates"})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets(self.STALE)), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("get_shopping_list", week="rolling")
        assert len(calls) == 1
        assert "built for Dec 10 - Dec 16, 2026; could not update: No meal plan covers these dates" in out
        assert "- [x] #1 2 cups dried beans" in out

    def test_a_fresh_list_is_read_without_a_rebuild(self):
        post, calls = self._posts({})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets(self.FRESH)), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("get_shopping_list", week="rolling")
        assert calls == []
        assert "- [ ] #1 2 cups dried beans" in out

    def test_check_off_rebuilds_a_stale_list_first(self):
        post, calls = self._posts({"success": True, "item_count": 1})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets(self.STALE, self.FRESH)), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("check_off_shopping_item", "dried beans", week="rolling")
        assert [u.rsplit("/", 1)[-1] for u, _ in calls] == ["generate-shopping-list", "completion"]
        assert calls[1][1]["expected_hash"] == "new"
        assert out.startswith("Checked off: 2 cups dried beans")

    def test_add_item_to_a_stale_list_rebuilds_first_and_a_failure_is_named(self):
        post, calls = self._posts({"success": False, "error": "boom"})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets(self.STALE)), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("add_shopping_item", "foil", week="rolling")
        assert [u.rsplit("/", 1)[-1] for u, _ in calls] == ["generate-shopping-list", "items"]
        assert "foil" in out and "built for Dec 10 - Dec 16, 2026; could not update: boom" in out

    def test_a_missing_note_is_not_built_by_a_read(self):
        post, calls = self._posts({})
        missing = MagicMock(status_code=404, json=lambda: {
            "error": "the next-7-days list has not been built yet"})
        with patch('lib.mcp_tools.requests.get', return_value=missing), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            out = self._call("get_shopping_list", week="rolling")
        assert calls == [] and "has not been built yet" in out

    def test_a_weekly_list_is_never_rebuilt_by_a_read(self):
        post, calls = self._posts({})
        with patch('lib.mcp_tools.requests.get', side_effect=self._gets({**self.STALE})), \
                patch('lib.mcp_tools.requests.post', side_effect=post):
            self._call("get_shopping_list", week="2026-W50")
        assert calls == []

    @patch('lib.mcp_tools.requests.post')
    def test_send_to_reminders_surfaces_the_400_as_a_plain_error(self, mock_post):
        mock_post.return_value = MagicMock(status_code=400, json=lambda: {
            "success": False, "error": "The next-7-days list can't go to Reminders yet."})
        out = self._call("send_to_reminders", week="rolling")
        assert mock_post.call_args.kwargs["json"] == {"week": "rolling"}
        assert out == "Error: The next-7-days list can't go to Reminders yet."

    def test_descriptions_and_instructions_name_the_next_7_days_list(self):
        import mcp_server
        for name in ("generate_shopping_list", "get_shopping_list", "preview_shopping_list",
                     "check_off_shopping_item", "add_shopping_item"):
            doc = getattr(mcp_server, name).__doc__
            assert 'week="rolling"' in doc and "next-7-days" in doc, name
        assert "Reminders" in mcp_server.send_to_reminders.__doc__
        assert "next-7-days" in mcp_server.INSTRUCTIONS
