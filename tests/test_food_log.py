"""Food log, targets and schedule: vault notes as the source of truth."""
from datetime import date
from unittest.mock import patch

import pytest

import mcp_server
from lib import food_log as fl
from lib import my_schedule

D = "2026-12-01"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    (tmp_path / "Recipes").mkdir()
    (tmp_path / "My Macros.md").write_text(
        "---\ncalories: 2300\nprotein: 190\ncarbs: 228\nfat: 70\nfiber: 38\nwater_oz: 100\n---\n# My Macros\n")
    return tmp_path


def no_fdc(items):
    return {"resolved": False, "unmatched": list(items), "coverage": 0.0}


def fake_fdc(items):
    return {"resolved": True, "calories": 52, "protein": 0, "carbs": 13, "fat": 0,
            "confidence": 0.85, "coverage": 1.0, "unmatched": []}


class TestTargets:
    def test_reads_all_six(self, vault):
        assert fl.load_targets() == {"calories": 2300, "protein": 190, "carbs": 228, "fat": 70,
                                     "fiber": 38, "water_oz": 100}

    def test_missing_keys_are_none_not_zero(self, vault):
        (vault / "My Macros.md").write_text("---\ncalories: 2300\n---\n")
        t = fl.load_targets()
        assert t["calories"] == 2300 and t["fiber"] is None and t["water_oz"] is None

    def test_zero_and_bad_values_are_none(self, vault):
        (vault / "My Macros.md").write_text(
            "---\ncalories: 0\nprotein: lots\nfat: -3\nwater_oz: 64.5\n---\n")
        assert fl.load_targets() == {"calories": None, "protein": None, "carbs": None,
                                     "fat": None, "fiber": None, "water_oz": 64.5}

    def test_tool_output(self, vault):
        out = mcp_server.get_nutrition_targets()
        assert "fiber: 38 g" in out and "water: 100 oz" in out


class TestLogFood:
    @patch("lib.food_log.estimate_items", side_effect=fake_fdc)
    def test_fdc_estimate_stored_with_confidence(self, _, vault):
        entry, info, day = fl.add_entry(date_=D, time="11:30", slot="breakfast", food="coffee",
                                        items=["12 oz coffee", "1 tbsp sugar"])
        assert (entry.id, entry.calories, entry.source, entry.confidence) == ("e1", 52, "fdc", 0.85)
        text = (vault / "Food Log" / f"{D}.md").read_text()
        assert "type: food-log" in text and "\ndate: 2026-12-01\n" in text and "calories: 52" in text and "| e1 | 11:30 | breakfast |" in text

    @patch("lib.food_log.estimate_items", side_effect=no_fdc)
    def test_unmatched_reported_and_left_unestimated(self, _, vault):
        out = mcp_server.log_food("croissant", "breakfast", date=D, items=["1 ham and cheese croissant"])
        assert "could not size: 1 ham and cheese croissant" in out
        day = fl.read_day(date(2026, 12, 1))
        assert day.entries[0].calories is None and day.totals()["unestimated_entries"] == ["e1"]

    @patch("lib.food_log.estimate_items", side_effect=fake_fdc)
    def test_caller_estimate_wins(self, _, vault):
        entry, *_ = fl.add_entry(date_=D, time=None, slot="snack", food="mandarins",
                                 items=["3 mandarins"], calories=105, protein=2, carbs=27, fat=0,
                                 fiber=4, confidence=0.7)
        assert (entry.calories, entry.fiber, entry.source, entry.confidence) == (105, 4, "claude-estimate", 0.7)

    def test_recipe_nutrition_times_servings(self, vault):
        (vault / "Recipes" / "Chili.md").write_text(
            "---\nnutrition_calories: 400\nnutrition_protein: 30\nnutrition_carbs: 35\nnutrition_fat: 12\n---\n")
        entry, *_ = fl.add_entry(date_=D, time="19:00", slot="dinner", food="", recipe="Chili",
                                 recipe_servings=1.5)
        assert (entry.food, entry.calories, entry.protein, entry.source) == ("Chili", 600, 45, "recipe")
        assert "[[Chili]]" in (vault / "Food Log" / f"{D}.md").read_text()

    def test_skipped_meal(self, vault):
        entry, *_ = fl.add_entry(date_=D, time=None, slot="lunch", food="", skipped=True)
        assert (entry.food, entry.calories, entry.source) == ("skipped lunch", 0, "skipped")

    @pytest.mark.parametrize("kw,msg", [({"time": "25:00"}, "HH:MM"), ({"slot": "brunch"}, "slot"),
                                        ({"date_": "12/01"}, "YYYY-MM-DD"), ({"confidence": 2}, "between")])
    def test_validation(self, vault, kw, msg):
        args = dict(date_=D, time=None, slot="snack", food="x", calories=1)
        args.update(kw)
        with pytest.raises(fl.FoodLogError, match=msg):
            fl.add_entry(**args)

    def test_pipes_and_newlines_survive(self, vault):
        fl.add_entry(date_=D, time=None, slot="snack", food="a | b", calories=1, notes="line1\nline2")
        e = fl.read_day(date(2026, 12, 1)).entries[0]
        assert (e.food, e.notes) == ("a | b", "line1 line2")


class TestEditAndRead:
    def _two(self):
        fl.add_entry(date_=D, time="08:00", slot="breakfast", food="eggs", calories=150, protein=12,
                     carbs=1, fat=10)
        fl.add_entry(date_=D, time="13:00", slot="lunch", food="salad", calories=300, protein=20,
                     carbs=20, fat=15)

    def test_update_changes_only_given_fields(self, vault):
        self._two()
        e, _, day = fl.update_entry(date_=D, entry_id="e2", notes="felt fine", protein=25)
        assert (e.food, e.protein, e.calories, e.notes, e.source) == ("salad", 25, 300, "felt fine",
                                                                       "claude-estimate")
        assert day.totals()["protein"] == 37

    def test_delete_and_unknown_id(self, vault):
        self._two()
        fl.delete_entry(date_=D, entry_id="e1")
        assert [e.id for e in fl.read_day(date(2026, 12, 1)).entries] == ["e2"]
        with pytest.raises(fl.FoodLogError, match="No entry 'e9'"):
            fl.delete_entry(date_=D, entry_id="e9")

    def test_ids_never_reused_after_delete(self, vault):
        self._two()
        fl.delete_entry(date_=D, entry_id="e1")
        entry, *_ = fl.add_entry(date_=D, time=None, slot="snack", food="nuts", calories=170)
        assert entry.id == "e3"

    def test_hand_edits_in_obsidian_are_read(self, vault):
        self._two()
        p = vault / "Food Log" / f"{D}.md"
        text = p.read_text().replace("| salad |", "| big salad |").replace(
            "## Notes\n", "## Notes\n\n- typed by hand\n")
        text = text.replace("\n## Notes", "| | 16:00 | snack | apple | 95 | 0 | 25 | 0 | 4 | | manual | | |\n\n## Notes")
        text += "\n## My reflections\nkeep this\n"
        p.write_text(text)
        day = fl.read_day(date(2026, 12, 1))
        assert [e.food for e in day.entries] == ["eggs", "big salad", "apple"]
        assert day.entries[2].id == "e3" and day.notes == ["typed by hand"]
        fl.log_water(date_=D, ounces=8)
        after = p.read_text()
        assert "## My reflections\nkeep this" in after and "calories: 545" in after and "big salad" in after

    def test_water_add_and_set(self, vault):
        fl.log_water(date_=D, ounces=16)
        assert fl.log_water(date_=D, ounces=8).water_oz == 24
        assert fl.log_water(date_=D, ounces=40, mode="set").water_oz == 40
        with pytest.raises(fl.FoodLogError):
            fl.log_water(date_=D, ounces=-1)

    def test_get_food_log_vs_targets_and_range(self, vault):
        self._two()
        fl.add_note(date_=D, note="headache", time="16:00")
        out = mcp_server.get_food_log(D)
        assert "kcal 450 / 2300" in out and "protein 32 g / 190 g" in out and "16:00 — headache" in out
        fl.add_entry(date_="2026-12-02", time=None, slot="snack", food="x", calories=550)
        rng = mcp_server.get_food_log(D, "2026-12-02")
        assert "Average over 2 logged days: 500 kcal" in rng
        assert "at most 31" in mcp_server.get_food_log("2026-01-01", "2026-12-31")

    def test_nothing_logged(self, vault):
        assert mcp_server.get_food_log("2026-11-30") == "Nothing logged 2026-11-30."

    def test_food_notes_untouched(self, vault):
        (vault / "Food Notes").mkdir()
        fl.add_entry(date_=D, time=None, slot="snack", food="x", calories=1)
        assert list((vault / "Food Notes").iterdir()) == []


class TestSchedule:
    def test_file_and_calendar_merge(self, vault):
        (vault / "My Schedule.md").write_text(
            "---\ncook_minutes_mon: 30\ncook_minutes_tue: 45\n---\n# My Schedule\n\n"
            "## Fixed commitments not on my calendar\n- Thu 6 PM class\n- (example)\n")
        week = {"fresh": True, "synced_at": "2026-12-01T20:00:00+00:00", "coverage_end": "2027-01-05",
                "events": [{"title": "Gym", "role": "flexible", "all_day": False,
                            "start": "2026-12-01T17:00:00-06:00", "end": "2026-12-01T18:00:00-06:00"}]}
        with patch("lib.planning_calendar.read_week", return_value=week):
            out = mcp_server.get_schedule("2026-11-30", 2)
        assert "2026-11-30 Monday — cook/prep time: 30 min" in out
        assert "2026-12-01 Tuesday — cook/prep time: 45 min" in out
        assert "Gym (flexible) [workout]" in out and "Thu 6 PM class" in out and "(example)" not in out

    def test_missing_file_and_stale_calendar(self, vault):
        week = {"fresh": False, "synced_at": None, "events": []}
        with patch("lib.planning_calendar.read_week", return_value=week):
            out = mcp_server.get_schedule("2026-12-01", 1)
        assert "My Schedule.md not found" in out and "stale or missing" in out and "unknown" in out

    def test_workout_detection(self):
        assert my_schedule.is_workout("Gym - legs") and my_schedule.is_workout("Swim")
        assert not my_schedule.is_workout("Dentist")
