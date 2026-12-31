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


def _move(client, source, target, **extra):
    return client.post("/api/day-board/move", json={
        "source": source, "target": target, "start": "2026-07-08", **extra})


def _tile(cook):
    return {"kind": "tile", "cook_id": cook["id"], "date": cook["date"],
            "meal": cook["meal"]}


def test_move_across_weeks_rewrites_both_plan_notes(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()                                # Thu Jul 9, W28
    resp = _move(client, _tile(cook), {"kind": "day", "date": "2026-07-16"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["start"] == "2026-07-08"
    assert body["undo"]["label"] == "Moved Chili to Thu Jul 16"
    plans = tmp_vault / "Meal Plans"
    assert "[[Chili]]" in (plans / "2026-W29.md").read_text(encoding="utf-8")
    assert "[[Chili]]" not in (plans / "2026-W28.md").read_text(encoding="utf-8")


def test_move_then_undo_through_the_command_log(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()
    body = _move(client, _tile(cook), {"kind": "day", "date": "2026-07-16"}).get_json()

    undone = client.post(f"/api/command/{body['undo']['command_id']}/undo")

    assert undone.status_code == 200
    from lib import serving_ledger
    back = serving_ledger.get_cook(cook["id"])
    assert (back["week"], back["date"]) == ("2026-W28", "2026-07-09")
    plans = tmp_vault / "Meal Plans"
    assert "[[Chili]]" in (plans / "2026-W28.md").read_text(encoding="utf-8")
    assert "[[Chili]]" not in (plans / "2026-W29.md").read_text(encoding="utf-8")


def test_undo_is_refused_once_the_meal_changes(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()
    body = _move(client, _tile(cook), {"kind": "day", "date": "2026-07-11"}).get_json()
    client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 1})
    assert client.post(f"/api/command/{body['undo']['command_id']}/undo").status_code == 409


def test_move_into_a_hand_written_week_converts_it_first(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    plan = plans / "2026-W29.md"
    plan.write_text(
        "## Monday (Jul 13)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Stew]]\n### Notes\n", encoding="utf-8")

    resp = _move(client, {"kind": "pile", "cook_id": cook["id"]},
                 {"kind": "day", "date": "2026-07-14"}, count=1)

    assert resp.status_code == 200
    text = plan.read_text(encoding="utf-8")
    assert "[[Stew]]" in text                         # the hand-written meal survived
    assert "[[Chili]] (leftover x1)" in text          # the dropped serving
    assert list((plans / ".history").glob("2026-W29_*.md"))


def test_move_errors(client, tmp_db, tmp_vault):
    cook = _cook(client).get_json()
    pile = {"kind": "pile", "cook_id": cook["id"]}
    assert _move(client, {"kind": "pile", "cook_id": 999},
                 {"kind": "freezer"}, count=1).status_code == 404
    assert _move(client, pile, {"kind": "freezer"}, count=99).status_code == 409
    assert _move(client, pile, {"kind": "day", "date": "not-a-date"},
                 count=1).status_code == 400
    assert _move(client, _tile(cook),
                 {"kind": "day", "date": "2026-07-09"}).status_code == 400
