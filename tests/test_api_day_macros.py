"""GET /api/day-macros and the week board's day_macros."""
import pytest

from api_server import app
from lib import day_summary
from lib import serving_ledger as sl

W50_DATES = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
             "2026-12-11", "2026-12-12", "2026-12-13"]


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def vault(tmp_vault, tmp_db):
    for folder in ("Recipes", "Meal Plans"):
        (tmp_vault / folder).mkdir()
    (tmp_vault / "Recipes" / "Oatmeal.md").write_text(
        "---\ntitle: Oatmeal\nservings: 2\nnutrition_calories: 301\nnutrition_protein: 21\n"
        "nutrition_carbs: 31\nnutrition_fat: 11\nnutrition_coverage: 0.95\n---\n# Oatmeal\n")
    (tmp_vault / "My Macros.md").write_text("---\ncalories: 2000\nprotein: 150\n---\n")
    sl.create_cook(recipe="Oatmeal", week="2026-W50", servings_produced=2.0,
                   date="2026-12-09", meal="breakfast")
    return tmp_vault


def test_week_gives_its_seven_days_in_order(client, vault):
    body = client.get("/api/day-macros?week=2026-W50").get_json()
    assert body["dates"] == W50_DATES
    assert body["targets"] == {"calories": 2000, "protein": 150, "carbs": None, "fat": None}
    wed = body["days"]["2026-12-09"]
    assert wed["totals"] == {"calories": 301, "protein": 21, "carbs": 31, "fat": 11}
    assert wed["meals_planned"] == 1 and body["days"]["2026-12-07"]["planned"] is False


def test_start_gives_seven_days_from_that_date(client, vault):
    body = client.get("/api/day-macros?start=2026-12-09").get_json()
    assert body["dates"][0] == "2026-12-09" and len(body["dates"]) == 7
    assert body["days"]["2026-12-09"]["totals"]["calories"] == 301


@pytest.mark.parametrize("query", ["?start=today", ""])
def test_today_and_no_params_use_the_one_clock(client, vault, monkeypatch, query):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-09")
    body = client.get(f"/api/day-macros{query}").get_json()
    assert body["dates"][0] == "2026-12-09"


@pytest.mark.parametrize("query", ["week=2026-W50&start=today", "start=tomorrow",
                                   "week=2026-W99", "week=", "week=2026W50",
                                   "week=2026-W54", "week=9999-W52"])
def test_bad_requests_are_400(client, vault, query):
    resp = client.get(f"/api/day-macros?{query}")
    assert resp.status_code == 400 and "error" in resp.get_json()


def test_the_week_board_carries_the_same_days(client, vault):
    board = client.get("/api/week-board/2026-W50").get_json()
    source = client.get("/api/day-macros?week=2026-W50").get_json()
    assert board["day_macros"] == {"targets": source["targets"], "days": source["days"]}
    assert board["day_totals"]["2026-12-09"]["calories"] == 301.0   # kept until T2


def test_the_board_survives_a_failing_source(client, vault, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(day_summary, "for_dates", boom)
    board = client.get("/api/week-board/2026-W50").get_json()
    assert board["day_macros"] is None and board["cooks"]
