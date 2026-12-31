"""Routes behind the day board."""
import pytest

from api_server import app


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


def _cook(client, **over):
    body = dict(recipe="Chili", week="2026-W28", scale=1.0,
                servings_produced=6.0, date="2026-07-09", meal="dinner")
    body.update(over)
    return client.post("/api/cooks", json=body)


def test_board_route_returns_the_window(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()
    body = client.get("/api/day-board?start=2026-07-08").get_json()
    assert body["dates"][0] == "2026-07-08" and len(body["days"]) == 7
    assert body["days"][1]["tiles"][0]["cook_id"] == cook["id"]
    assert body["cooks"][str(cook["id"])]["left"] == 5.0


def test_board_route_defaults_to_today(client, tmp_db, tmp_vault, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")
    assert client.get("/api/day-board").get_json()["start"] == "2026-07-08"


def test_board_route_rejects_a_bad_start(client, tmp_db, tmp_vault):
    assert client.get("/api/day-board?start=nope").status_code == 400


def test_the_board_page_is_served_only_when_asked_for(client):
    assert 'id="db-rows"' in client.get("/meal-planner?view=board").get_data(as_text=True)
    assert 'id="db-rows"' not in client.get("/meal-planner").get_data(as_text=True)
    assert 'id="db-rows"' not in client.get("/meal-planner?view=grid").get_data(as_text=True)


def test_the_board_page_carries_its_start(client, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")

    def start_of(query):
        page = client.get("/meal-planner?view=board" + query).get_data(as_text=True)
        return page.split("window.KO_BOARD = ")[1].split(";")[0]

    assert start_of("&start=2026-07-20") == '{"start": "2026-07-20"}'
    assert start_of("&week=2026-W30") == '{"start": "2026-07-20"}'   # that week's Monday
    assert start_of("&week=2026-W28") == '{"start": null}'           # today is in it
    assert start_of("") == '{"start": null}'
    assert start_of("&start=garbage") == '{"start": null}'
