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
