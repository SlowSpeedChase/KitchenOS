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


def _recipe(vault, name, kcal=200, item="marshmallows"):
    folder = vault / "Recipes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(
        f'---\ntitle: "{name}"\nservings: 24\nnutrition_calories: {kcal}\n'
        f'nutrition_protein: 2\nnutrition_carbs: 30\nnutrition_fat: 8\n'
        f'nutrition_coverage: 0.95\n---\n\n# {name}\n\n## Ingredients\n\n'
        f"| Amount | Unit | Ingredient |\n|---|---|---|\n| 6 | cup | {item} |\n\n"
        "## Instructions\n\n1. Melt it.\n", encoding="utf-8")
    return folder


class TestWeekNote:
    def _note(self, vault):
        from lib import week_view
        (vault / "Meal Plans").mkdir(parents=True, exist_ok=True)
        week_view.write_week_markdown(WEEK)
        return (vault / "Meal Plans" / f"{WEEK}.md").read_text(encoding="utf-8")

    def _entry(self, text):
        from lib.meal_plan_parser import parse_meal_plan
        return parse_meal_plan(text, 2026, 53)[2]["snack"]

    def test_note_says_for_others(self, tmp_db, tmp_vault):
        _recipe(tmp_vault, "Bars")
        _bars()
        text = self._note(tmp_vault)
        assert "[[Bars]] x1\n> For others: 24\n" in text
        assert "Unassigned" not in text and "Totals:" not in text
        entry = self._entry(text)
        assert (entry.servings, entry.for_others, entry.eaten) == (1.0, True, 0.0)

    def test_note_says_what_you_eat(self, tmp_db, tmp_vault):
        _recipe(tmp_vault, "Bars")
        cook = _bars(initial_placement_count=2)
        sl.add_placement(cook["id"], "freezer", 4)
        text = self._note(tmp_vault)
        assert "> For others: 18 · You eat: 2 · Freezer: 4" in text
        assert self._entry(text).eaten == 2.0

    def test_ordinary_entries_are_unmarked(self):
        entry = self._entry("## Wednesday (Dec 30)\n### Snack\n[[Bars]] x2\n> Unassigned: 3\n")
        assert (entry.servings, entry.for_others, entry.eaten) == (2.0, False, None)

    def test_eaten_days_skips_party_food_and_keeps_the_next_dish(self):
        from lib.meal_plan_parser import eaten_days, parse_meal_plan
        text = ("## Wednesday (Dec 30)\n### Snack\n[[Bars]] x1\n> For others: 24\n[[Apple]] x2\n"
                "### Dinner\n[[Cake]] x1\n> For others: 6 · You eat: 2\n")
        day = eaten_days(parse_meal_plan(text, 2026, 53, all_entries=True))[2]
        assert (day["snack"].name, day["snack"].servings) == ("Apple", 2.0)
        assert (day["dinner"].name, day["dinner"].servings) == ("Cake", 2.0)
        assert day["lunch"] is None

    @pytest.mark.parametrize("eat,kcal,slots", [(0, None, 0), (2, 400, 1)])
    def test_nutrition_dashboard_counts_only_what_you_eat(self, tmp_db, tmp_vault, eat, kcal, slots):
        from lib.nutrition_dashboard import compute_dashboard
        _recipe(tmp_vault, "Bars")
        _bars(initial_placement_count=eat)
        self._note(tmp_vault)
        day = compute_dashboard(WEEK, tmp_vault)["days"][2]
        assert (day["calories"], day["slots_filled"]) == (kcal, slots)

    def test_plan_json_carries_the_marker(self, client, tmp_db, tmp_vault, monkeypatch):
        _recipe(tmp_vault, "Bars")
        _bars()
        self._note(tmp_vault)
        monkeypatch.setattr("api_server.MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        (meal,) = client.get(f"/api/meal-plan/{WEEK}").get_json()["planned_meals"]
        assert (meal["name"], meal["servings"], meal["for_others"]) == ("Bars", 0, True)

    def test_suggester_sees_only_what_you_eat(self, client, tmp_db, tmp_vault, monkeypatch):
        folder = _recipe(tmp_vault, "Bars")
        _bars()
        self._note(tmp_vault)
        monkeypatch.setattr("api_server.MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        monkeypatch.setattr("api_server.OBSIDIAN_RECIPES_PATH", folder)
        seen = {}

        def fake(**kw):
            seen["planned"] = kw["planned_meals"]
            return None
        monkeypatch.setattr("lib.meal_suggester.suggest_meal", fake)
        resp = client.post("/api/suggest-meal",
                           json={"week": WEEK, "day": "Wednesday", "meal": "dinner"})
        assert resp.status_code == 200 and seen["planned"] == []


def test_day_totals_count_only_what_you_eat(tmp_db, tmp_vault):
    folder = _recipe(tmp_vault, "Bars")
    cook = _bars()
    assert DAY not in sl.day_totals(WEEK, folder)
    sl.update_cook(cook["id"], for_others=True, servings_to_eat=2)
    assert sl.day_totals(WEEK, folder)[DAY]["calories"] == 400.0

class TestWindowAndPrint:
    from datetime import date as _date
    START = _date(2026, 12, 30)

    @pytest.fixture
    def kitchen(self, tmp_db, tmp_vault, monkeypatch):
        import lib.shopping_list_generator as slg
        folder = _recipe(tmp_vault, "Bars")
        (tmp_vault / "Meal Plans").mkdir()
        monkeypatch.setattr(slg, "RECIPES_PATH", folder)
        monkeypatch.setattr(slg, "MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        return tmp_vault, folder

    def test_window_shows_the_cook_with_zero_servings(self, kitchen):
        from lib import window_view
        _bars()
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        (meal,) = day["meals"]
        assert (meal["name"], meal["servings"], meal["for_others"]) == ("Bars", 0.0, True)
        assert day["totals"] is None
        html = window_view.window_day_html(day)
        assert "Bars</a> (for others)</p>" in html

    def test_window_says_how_many_you_eat(self, kitchen):
        from lib import window_view
        _bars(initial_placement_count=2)
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        assert day["totals"]["calories"] == 400
        assert "Bars</a> (for others, you eat 2)</p>" in window_view.window_day_html(day)

    def test_ordinary_meals_are_not_tagged(self, kitchen):
        from lib import window_view
        _bars(for_others=False)
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        assert day["meals"][0]["for_others"] is False
        assert "for others" not in window_view.window_day_html(day)

    def test_an_ordinary_cook_with_no_servings_stays_off_paper(self, kitchen):
        from lib import window_view
        _bars(for_others=False, initial_placement_count=0)
        assert window_view.window_payload(self.START, *kitchen)["days"][0]["meals"] == []

    def test_print_tags_the_cook_and_prints_its_recipe(self, kitchen):
        from lib import print_week
        _bars()
        packet = print_week.build_window_packet(self.START, *kitchen, pantry=[])
        assert [r["name"] for r in packet["recipes"]] == ["Bars"]
        assert "(for others)" in print_week.render_packet_html(packet)

    def test_a_leftover_of_another_weeks_cook_still_prints(self, kitchen):
        from lib import window_view
        cook = _bars(week="2026-W52", date="2026-12-23")
        sl.add_placement(cook["id"], "slot", 2, date=DAY, meal="lunch")
        (meal,) = window_view.window_payload(self.START, *kitchen)["days"][0]["meals"]
        assert (meal["name"], meal["servings"], meal["for_others"]) == ("Bars", 2.0, False)

    def test_both_shopping_lists_buy_the_full_batch(self, kitchen):
        import lib.shopping_list_generator as slg
        from lib import print_week
        _bars(scale=2.0, servings_produced=48.0)
        weekly = slg.generate_shopping_list(WEEK, pantry=[])
        rolling = slg.generate_shopping_list_for_dates(
            print_week.window_dates(self.START), pantry=[])
        for shop in (weekly, rolling):
            assert any("12 cup" in i and "marshmallow" in i for i in shop["items"]), shop["items"]

    def test_prep_knows_the_week_has_something_to_cook(self, kitchen):
        from lib.kitchen_today import _week_has_meals_on
        _bars()
        assert _week_has_meals_on(WEEK, {DAY}) is True
        assert _week_has_meals_on(WEEK, {"2026-12-31"}) is False


class TestBriefing:
    from datetime import date as _date
    TODAY = _date(2026, 12, 30)

    def _plate(self, day=None):
        from lib import kitchen_briefing as kb
        return kb.plate(day or self.TODAY, kb._load_cooks(WEEK))

    def test_eating_nothing_is_one_marked_row_and_not_an_empty_day(self, tmp_db, tmp_vault):
        from lib import kitchen_briefing as kb
        _bars()
        block = kb.build(self.TODAY)
        assert block["plate"] == [
            {"meal": "snack", "recipe": "Bars", "leftover": False, "for_others": True}]
        assert (block["next"] or {}).get("kind") != "plan-week"
        assert "plate" not in block["degraded"] and "ledger" not in block["degraded"]

    def test_eating_some_is_still_one_marked_row(self, tmp_db, tmp_vault):
        _bars(initial_placement_count=2)
        assert self._plate() == [
            {"meal": "snack", "recipe": "Bars", "leftover": False, "for_others": True}]

    def test_a_later_leftover_is_the_users_own_food(self, tmp_db, tmp_vault):
        from datetime import date
        cook = _bars()
        sl.add_placement(cook["id"], "slot", 1, date="2026-12-31", meal="lunch")
        assert self._plate(date(2026, 12, 31)) == [
            {"meal": "lunch", "recipe": "Bars", "leftover": True, "for_others": False}]

    def test_the_users_dinner_comes_before_party_food(self, tmp_db, tmp_vault):
        _bars(meal="dinner")
        _bars(recipe="Stew", meal="dinner", for_others=False)
        _bars(recipe="Cake", meal="breakfast")
        assert [(r["recipe"], r["for_others"]) for r in self._plate()] == [
            ("Cake", True), ("Stew", False), ("Bars", True)]


class TestPlanWeekFilled:
    def _html(self, *dinner):
        from lib import plan_week
        targets = {"calories": 2300, "protein": 190, "carbs": 228, "fat": 70}
        empty = {m: [] for m in ("breakfast", "lunch", "snack", "dinner")}
        macros = {"calories": 500, "protein": 30, "carbs": 40, "fat": 10}
        # The second day keeps the page out of its "week is empty" branch.
        days = [
            {"day": "Monday", "date": "2026-12-28", "macros": None,
             "slots": {**empty, "dinner": list(dinner)}},
            {"day": "Tuesday", "date": "2026-12-29", "macros": macros,
             "slots": {**empty, "lunch": [{"name": "Stew", "servings": 1}]}},
        ]
        return plan_week.render_plan_center_html(
            WEEK, {"days": days}, targets, "https://ko.example", "2026-W52", "2027-W01")

    PARTY = {"name": "Bars", "servings": 0.0, "for_others": True}

    @pytest.mark.parametrize("dinner,filled", [
        ([PARTY], False),
        ([{**PARTY, "servings": 2.0}], True),
        ([PARTY, {"name": "Stew", "servings": 1}], True),
    ])
    def test_only_food_you_eat_fills_a_slot(self, dinner, filled):
        html = self._html(*dinner)
        assert f"{2 if filled else 1}/7 days have meals" in html
        monday = html.split("<td class='day'>Monday</td>")[1].split("</tr>")[0]
        assert ("○○○●" if filled else "○○○○") in monday
        assert f"title='{int(filled)}/4 slots filled'" in monday


class TestSharedSlot:
    """Prep steps and the receipt matcher see every dish in a slot."""

    def _week(self, vault, monkeypatch, *links):
        import lib.shopping_list_generator as slg
        for name in ("Bars", "Stew"):
            folder = _recipe(vault, name)
        monkeypatch.setattr(slg, "RECIPES_PATH", folder)
        (vault / "Meal Plans").mkdir(exist_ok=True)
        body = "\n".join(links)
        (vault / "Meal Plans" / f"{WEEK}.md").write_text(
            f"## Wednesday (Dec 30)\n### Dinner\n{body}\n", encoding="utf-8")

    @pytest.mark.parametrize("names", [("Bars", "Stew"), ("Stew", "Bars")])
    def test_both_dishes_get_steps(self, tmp_vault, monkeypatch, names):
        from lib import task_extractor as te
        self._week(tmp_vault, monkeypatch,
                   f"[[{names[0]}]] x1\n> For others: 24", f"[[{names[1]}]]")
        steps = te._collect_scheduled_steps(WEEK)
        assert [(s.recipe, s.day, s.slot, s.step) for s in steps] == [
            (n, "Wednesday", "dinner", 1) for n in names]

    @pytest.mark.parametrize("links,cooked", [
        (("[[Stew]] x1", "[[Bars]] (leftover x1)"), ["Stew"]),
        (("[[Bars]] (leftover x2)",), []),
    ])
    def test_leftovers_get_no_steps(self, tmp_vault, monkeypatch, links, cooked):
        from lib import task_extractor as te
        self._week(tmp_vault, monkeypatch, *links)
        assert [s.recipe for s in te._collect_scheduled_steps(WEEK)] == cooked

    def test_matcher_names_both(self, tmp_vault, monkeypatch):
        from lib.recipe_matcher import _planned_recipe_names
        self._week(tmp_vault, monkeypatch, "[[Bars]]", "[[Stew]]")
        assert _planned_recipe_names([WEEK]) == ["Bars", "Stew"]

    def test_a_plate_still_expands_to_its_members(self, tmp_vault, monkeypatch):
        from lib import task_extractor as te
        from lib.recipe_matcher import _planned_recipe_names
        self._week(tmp_vault, monkeypatch, "[[Meal: Both]]")
        meals = tmp_vault / "Meals"
        meals.mkdir()
        (meals / "Both.meal.md").write_text(
            "---\nname: Both\nsub_recipes:\n  - recipe: Bars\n    servings: 1\n"
            "  - recipe: Stew\n    servings: 1\n---\n", encoding="utf-8")
        assert [s.recipe for s in te._collect_scheduled_steps(WEEK)] == ["Bars", "Stew"]
        assert _planned_recipe_names([WEEK]) == ["Bars", "Stew"]


class TestSmallerFixes:
    @pytest.mark.parametrize("dishes,shown", [
        (("[[Bars]] x1\n> For others: 24", "[[Stew]]"), "Stew"),
        (("[[Bars]] x1\n> For others: 22 · You eat: 2", "[[Stew]]"), "Bars"),
        (("[[Bars]] x1\n> For others: 24", "[[Cake]] x1\n> For others: 6"), "Bars"),
    ])
    def test_plan_json_day_shows_the_first_dish_you_eat(
            self, client, tmp_vault, monkeypatch, dishes, shown):
        plans = tmp_vault / "Meal Plans"
        plans.mkdir()
        body = "\n".join(dishes)
        (plans / f"{WEEK}.md").write_text(
            f"## Wednesday (Dec 30)\n### Dinner\n{body}\n", encoding="utf-8")
        monkeypatch.setattr("api_server.MEAL_PLANS_PATH", plans)
        data = client.get(f"/api/meal-plan/{WEEK}").get_json()
        assert data["days"][2]["dinner"]["name"] == shown
        assert [m["name"] for m in data["planned_meals"]] == [
            d.split("]]")[0][2:] for d in dishes]

    def test_create_places_the_servings_asked_for(self, client, tmp_db, tmp_vault):
        resp = client.post("/api/cooks",
                           json={**TestApi.BODY, "initial_placement_count": 2})
        assert resp.status_code == 201
        assert _slots(resp.get_json()) == {(DAY, "snack"): 2.0}
