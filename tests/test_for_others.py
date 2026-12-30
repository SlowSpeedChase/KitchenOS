"""Cooks made for other people: shopped, printed and shown, but not eaten."""
import sqlite3

import pytest

from lib import inventory_db
from lib import serving_ledger as sl

WEEK, DAY = "2026-W53", "2026-12-30"


def _bars(**over):
    kw = dict(recipe="Bars", week=WEEK, servings_produced=24.0, date=DAY,
              meal="snack", for_others=True)
    kw.update(over)
    return sl.create_cook(**kw)


def _slots(cook):
    return {(p["date"], p["meal"]): p["count"] for p in cook["placements"]
            if p["destination"] == "slot"}


def _schedule(cook, count):
    return sl.schedule_cook(
        cook["id"], date=DAY, meal="snack", start="2026-12-30T14:00:00-06:00",
        timezone="America/Chicago", duration_minutes=60, servings_to_eat=count)


class TestLedger:
    def test_new_cook_places_nothing_and_has_no_unassigned(self, tmp_db):
        cook = _bars()
        assert cook["for_others"] is True
        assert cook["placements"] == []
        assert (cook["unassigned"], cook["for_others_servings"]) == (0, 24.0)

    def test_ordinary_cook_reads_as_before(self, tmp_db):
        cook = _bars(for_others=False)
        assert cook["for_others"] is False
        assert _slots(cook) == {(DAY, "snack"): 1.0}
        assert (cook["unassigned"], cook["for_others_servings"]) == (23.0, 0)

    def test_create_with_servings_to_eat(self, tmp_db):
        cook = _bars(initial_placement_count=2)
        assert _slots(cook) == {(DAY, "snack"): 2.0}
        assert cook["for_others_servings"] == 22.0

    @pytest.mark.parametrize("count", [-1, float("nan"), float("inf"), 25])
    def test_create_rejects_bad_servings(self, tmp_db, count):
        with pytest.raises(ValueError):
            _bars(initial_placement_count=count)

    def test_on_and_off_keep_leftovers_and_freezer(self, tmp_db):
        cook = _bars(for_others=False)
        sl.add_placement(cook["id"], "slot", 3, date="2026-12-31", meal="lunch")
        sl.add_placement(cook["id"], "freezer", 4)
        on = sl.update_cook(cook["id"], for_others=True)
        assert _slots(on) == {("2026-12-31", "lunch"): 3.0}
        assert on["for_others_servings"] == 17.0
        off = sl.update_cook(cook["id"], for_others=False)
        assert _slots(off) == {("2026-12-31", "lunch"): 3.0, (DAY, "snack"): 1.0}
        assert off["unassigned"] == 16.0
        assert sum(p["count"] for p in off["placements"]
                   if p["destination"] == "freezer") == 4.0

    def test_servings_to_eat_sets_the_count(self, tmp_db):
        cook = _bars()
        for n in (2, 5, 1.5):
            assert _slots(sl.update_cook(cook["id"], for_others=True, servings_to_eat=n)) \
                == {(DAY, "snack"): n}
        assert sl.update_cook(cook["id"], for_others=True, servings_to_eat=0)["placements"] == []

    def test_repeating_the_same_marker_keeps_servings(self, tmp_db):
        cook = _bars(initial_placement_count=2)
        assert _slots(sl.update_cook(cook["id"], for_others=True)) == {(DAY, "snack"): 2.0}

    def test_turning_off_a_full_batch_places_only_what_is_left(self, tmp_db):
        cook = _bars()
        sl.add_placement(cook["id"], "freezer", 24)
        off = sl.update_cook(cook["id"], for_others=False)
        assert _slots(off) == {} and off["unassigned"] == 0

    @pytest.mark.parametrize("fields", [
        {"servings_to_eat": 2},
        {"for_others": 1},
        {"for_others": "true"},
        {"for_others": None},
        {"for_others": True, "servings_to_eat": -1},
        {"for_others": True, "servings_to_eat": float("nan")},
        {"for_others": True, "servings_to_eat": True},
        {"for_others": True, "servings_to_eat": 25},
    ])
    def test_bad_updates_change_nothing(self, tmp_db, fields):
        before = _bars(for_others=False)
        with pytest.raises(ValueError):
            sl.update_cook(before["id"], **fields)
        assert sl.get_cook(before["id"]) == before

    def test_plate_member_is_refused(self, tmp_db):
        cook = _bars(for_others=False)
        conn = inventory_db.connect()
        with conn:
            conn.execute("UPDATE cooks SET bundle_id='b', bundle_name='Plate' WHERE id=?",
                         (cook["id"],))
        conn.close()
        with pytest.raises(ValueError, match="plate"):
            sl.update_cook(cook["id"], for_others=True)

    def test_undated_cook_can_be_marked_but_not_eaten(self, tmp_db):
        cook = _bars(date=None, meal=None)
        assert sl.update_cook(cook["id"], for_others=False)["placements"] == []
        with pytest.raises(ValueError, match="day"):
            sl.update_cook(cook["id"], for_others=True, servings_to_eat=1)

    def test_scheduling_places_no_serving(self, tmp_db):
        cook = _bars()
        out = sl.schedule_cook(
            cook["id"], date=DAY, meal="snack", start="2026-12-30T14:00:00-06:00",
            timezone="America/Chicago", duration_minutes=60, servings_to_eat=1)
        assert out["cook"]["placements"] == []

    @pytest.mark.parametrize("count,slots", [(0, {}), (2, {(DAY, "snack"): 2.0})])
    def test_scheduling_an_undated_cook_places_what_was_asked(self, tmp_db, count, slots):
        cook = _bars(date=None, meal=None)
        out = _schedule(cook, count)
        assert _slots(out["cook"]) == slots
        conn = inventory_db.connect()
        saved = conn.execute("SELECT COUNT(*) FROM cook_schedule WHERE cook_id=?",
                             (cook["id"],)).fetchone()[0]
        conn.close()
        assert saved == 1

    def test_scheduling_a_dated_cook_accepts_zero(self, tmp_db):
        cook = _bars(initial_placement_count=2)
        assert _slots(_schedule(cook, 0)["cook"]) == {(DAY, "snack"): 2.0}

    @pytest.mark.parametrize("dated", [False, True])
    def test_scheduling_an_ordinary_cook_refuses_zero(self, tmp_db, dated):
        cook = _bars(for_others=False, **({} if dated else {"date": None, "meal": None}))
        with pytest.raises(ValueError, match="positive"):
            _schedule(cook, 0)
        assert sl.get_cook(cook["id"]) == cook

    @pytest.mark.parametrize("for_others", [False, True])
    @pytest.mark.parametrize("count", [-1, float("nan"), float("inf"), True, False, None])
    def test_scheduling_rejects_bad_servings(self, tmp_db, for_others, count):
        cook = _bars(for_others=for_others, date=None, meal=None)
        with pytest.raises(ValueError, match="positive"):
            _schedule(cook, count)
        assert sl.get_cook(cook["id"]) == cook

    @pytest.mark.parametrize("to_eat,total", [(None, 0), (2, 2.0), (24, 24.0)])
    def test_every_own_slot_row_counts_as_own_servings(self, tmp_db, to_eat, total):
        cook = _bars(for_others=False)
        extra = sl.add_placement(cook["id"], "slot", 20, date="2026-12-31", meal="lunch")
        sl.update_placement(extra["id"], date=DAY, meal="snack")
        assert len(sl.get_cook(cook["id"])["placements"]) == 2
        fields = {"for_others": True}
        if to_eat is not None:
            fields["servings_to_eat"] = to_eat
        placements = sl.update_cook(cook["id"], **fields)["placements"]
        assert [p["count"] for p in placements] == ([total] if total else [])

    @pytest.mark.parametrize("slot", [
        {"date": None, "meal": None}, {"meal": None}, {"date": None}])
    def test_create_refuses_servings_without_a_slot(self, tmp_db, slot):
        with pytest.raises(ValueError, match="day"):
            _bars(initial_placement_count=2, **slot)
        assert sl.cooks_for_week(WEEK) == []
        assert _bars(initial_placement_count=0, **slot)["placements"] == []

    def test_planned_rows_tag_only_the_cooks_own_slot(self, tmp_db):
        cook = _bars()
        sl.add_placement(cook["id"], "slot", 1, date="2026-12-31", meal="lunch")
        rows = [(r["date"], r["count"], r["for_others"])
                for r in sl.planned_meals_for_week(WEEK)]
        assert rows == [(DAY, 0.0, True), ("2026-12-31", 1.0, False)]


def test_existing_database_gains_the_column(tmp_db):
    conn = sqlite3.connect(tmp_db)
    conn.executescript("""
        CREATE TABLE cooks (id INTEGER PRIMARY KEY AUTOINCREMENT, recipe TEXT NOT NULL,
            week TEXT NOT NULL, date TEXT, meal TEXT, scale REAL NOT NULL DEFAULT 1.0,
            servings_produced REAL NOT NULL, cooked_at TEXT, notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO cooks (recipe, week, servings_produced) VALUES ('Old', '2026-W53', 4);
    """)
    conn.close()
    cook = sl.get_cook(1)
    assert (cook["for_others"], cook["for_others_servings"], cook["unassigned"]) == (False, 0, 4.0)


def test_marker_does_not_change_the_apple_calendar_revision(tmp_db):
    from lib.apple_integration.cooking import _source
    cook = _bars(for_others=False, initial_placement_count=0)
    conn = inventory_db.connect()
    try:
        before = _source(conn, cook["id"], WEEK)
        conn.execute("UPDATE cooks SET for_others=1 WHERE id=?", (cook["id"],))
        assert _source(conn, cook["id"], WEEK) == before
    finally:
        conn.close()


@pytest.fixture
def client():
    from api_server import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


class TestApi:
    BODY = {"recipe": "Bars", "week": WEEK, "date": DAY, "meal": "snack",
            "servings_produced": 24, "for_others": True}

    def test_create_defaults_to_no_servings(self, client, tmp_db, tmp_vault):
        resp = client.post("/api/cooks", json=self.BODY)
        assert resp.status_code == 201
        cook = resp.get_json()
        assert cook["for_others"] is True and cook["placements"] == []

    def test_create_rejects_a_non_boolean_and_writes_nothing(self, client, tmp_db, tmp_vault):
        resp = client.post("/api/cooks", json={**self.BODY, "for_others": "yes"})
        assert resp.status_code == 400
        assert sl.cooks_for_week(WEEK) == []

    def test_patch_on_with_servings_then_off(self, client, tmp_db, tmp_vault):
        cook = client.post("/api/cooks", json={**self.BODY, "for_others": False}).get_json()
        url = f"/api/cooks/{cook['id']}"
        on = client.patch(url, json={"for_others": True, "servings_to_eat": 2}).get_json()
        assert on["for_others_servings"] == 22
        off = client.patch(url, json={"for_others": False}).get_json()
        assert off["unassigned"] == 23

    @pytest.mark.parametrize("body,code", [
        ({"servings_to_eat": 2}, 400),
        ({"for_others": "yes"}, 400),
        ({"for_others": True, "servings_to_eat": 25}, 409),
    ])
    def test_patch_refusals(self, client, tmp_db, tmp_vault, body, code):
        cook = client.post("/api/cooks", json=self.BODY).get_json()
        assert client.patch(f"/api/cooks/{cook['id']}", json=body).status_code == code

    def test_freeze_rest_leaves_the_party_food_alone(self, client, tmp_db, tmp_vault):
        cook = client.post("/api/cooks", json=self.BODY).get_json()
        after = client.post(f"/api/cooks/{cook['id']}/freeze-rest").get_json()
        assert after["placements"] == []

    def test_marking_cooked_spends_the_full_batch(self, client, tmp_db, tmp_vault):
        from unittest.mock import patch
        cook = client.post("/api/cooks", json={**self.BODY, "scale": 2}).get_json()
        with patch("api_server.cook_sweep.consume_for_cook", return_value=None) as spend:
            client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": "2026-12-30T20:00:00Z"})
        assert spend.call_args.args[0]["scale"] == 2.0

    def test_schedule_undated_cook_eating_nothing(self, client, tmp_db, tmp_vault):
        # Made in the ledger: POST /api/cooks always gives a cook a slot.
        cook = _bars(date=None, meal=None)
        resp = client.post(f"/api/cooks/{cook['id']}/schedule", json={
            "date": DAY, "meal": "snack", "start": "2026-12-30T14:00:00-06:00",
            "timezone": "America/Chicago", "duration_minutes": 60,
            "servings_to_eat": 0})
        assert resp.status_code == 200
        assert resp.get_json()["cook"]["placements"] == []
