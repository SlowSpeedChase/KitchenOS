"""A saved per-line match outranks every guess the engine would make.

docs/superpowers/plans/2026-12-12-recipe-estimates.md, Task 1.
"""

from datetime import datetime, timezone

import pytest

from lib import fdc_local, ingredient_match, inventory_db
from lib import nutrition_engine as ne

SR = "sr_legacy_food"
SALMON_ID, RICE_ID = 175167, 168878


def _seed_store():
    """Two real-shaped foods in the test DB the engine will read."""
    conn = inventory_db.connect()
    fdc_local.ensure_schema(conn)
    now = datetime.now(timezone.utc).isoformat()
    rows = [(SALMON_ID, "Fish, salmon, Atlantic, farmed, raw", 208.0, 20.4, 0.0, 13.4),
            (RICE_ID, "Rice, white, long-grain, regular, cooked", 130.0, 2.7, 28.2, 0.3)]
    for fid, desc, kcal, p, c, f in rows:
        conn.execute(
            "INSERT INTO fdc_foods (fdc_id,data_type,description,name_norm,kcal_100g,"
            "kcal_source,protein_100g,carb_100g,fat_100g,brand_owner,dataset_rank,loaded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, SR, desc, fdc_local.normalize_food_name(desc), kcal, "1008",
             p, c, f, None, fdc_local.DATASET_RANK[SR], now))
    conn.execute("INSERT INTO fdc_foods_fts(fdc_foods_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()


class TestLineKey:
    def test_ignores_case_and_spacing(self):
        assert ingredient_match.line_key("2", "6 oz  Fillet", " Atlantic Salmon ") == \
            ingredient_match.line_key(2, "6 oz fillet", "atlantic salmon")

    def test_amount_is_compared_as_a_number(self):
        assert ingredient_match.line_key("1/2", "cup", "rice") == \
            ingredient_match.line_key(0.5, "cup", "rice")

    def test_different_amounts_are_different_lines(self):
        assert ingredient_match.line_key(1, "cup", "rice") != \
            ingredient_match.line_key(2, "cup", "rice")

    def test_unparseable_amount_is_kept_as_text(self):
        assert ingredient_match.line_key("to taste", "", "salt") == "to taste||salt"


class TestStore:
    def test_put_then_get_round_trips(self):
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=SALMON_ID,
                             grams=340.0, basis="stated", source="claude",
                             model="m", prompt_version="1")
        got = ingredient_match.get("2", "6 oz fillet", "Atlantic salmon")
        assert got == {"fdc_id": SALMON_ID, "grams": 340.0, "basis": "stated",
                       "source": "claude"}

    def test_missing_line_is_none(self):
        assert ingredient_match.get(1, "cup", "nothing saved") is None

    def test_claude_does_not_overwrite_human(self):
        ingredient_match.put(1, "can", "beans", fdc_id=1, grams=255.0,
                             basis="package", source="human")
        ingredient_match.put(1, "can", "beans", fdc_id=2, grams=425.0,
                             basis="guess", source="claude")
        assert ingredient_match.get(1, "can", "beans")["fdc_id"] == 1

    def test_human_overwrites_claude(self):
        ingredient_match.put(1, "can", "beans", fdc_id=2, grams=425.0,
                             basis="guess", source="claude")
        ingredient_match.put(1, "can", "beans", fdc_id=1, grams=255.0,
                             basis="package", source="human")
        assert ingredient_match.get(1, "can", "beans")["grams"] == 255.0

    def test_negligible_is_a_null_food(self):
        ingredient_match.put(1, "whole", "bay leaf", fdc_id=None, grams=0.0,
                             basis="typical", source="claude")
        assert ingredient_match.get(1, "whole", "bay leaf")["fdc_id"] is None

    def test_unknown_basis_is_refused(self):
        with pytest.raises(ValueError):
            ingredient_match.put(1, "cup", "rice", fdc_id=1, grams=1.0,
                                 basis="vibes", source="claude")

    def test_unknown_source_is_refused(self):
        with pytest.raises(ValueError):
            ingredient_match.put(1, "cup", "rice", fdc_id=1, grams=1.0,
                                 basis="stated", source="ollama")


class TestEngineUsesSavedMatch:
    LINES = [{"amount": 2, "unit": "6 oz fillet", "item": "atlantic salmon"},
             {"amount": 2, "unit": "cup", "item": "cooked white rice"}]

    def _run(self):
        return ne.calculate_recipe_nutrition(
            self.LINES, 2, offline=True, resolution_provider="none")

    def test_saved_match_supplies_food_and_grams(self):
        _seed_store()
        ingredient_match.put(2, "cup", "cooked white rice", fdc_id=RICE_ID,
                             grams=400.0, basis="converted", source="claude")
        # The engine would weigh this itself; the saved 500 g must win instead.
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=SALMON_ID,
                             grams=500.0, basis="stated", source="human")
        r = self._run()
        salmon = r.line_items[0]
        assert salmon.grams == 500.0
        assert salmon.grams_method == "saved_match"
        assert salmon.food_id == str(SALMON_ID)
        assert salmon.contribution["calories"] == pytest.approx(208 * 5)
        assert salmon.needs_review is False
        assert r.blocking == []

    def test_a_guess_basis_is_flagged_for_review(self):
        _seed_store()
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=SALMON_ID,
                             grams=340.0, basis="guess", source="claude")
        assert self._run().line_items[0].needs_review is True

    def test_saved_negligible_contributes_zero_and_is_not_blocking(self):
        _seed_store()
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=None,
                             grams=0.0, basis="typical", source="human")
        r = self._run()
        assert r.line_items[0].contribution["calories"] == 0
        assert r.blocking == []
        assert "atlantic salmon" not in r.unmatched

    def test_a_match_naming_a_food_no_longer_in_the_store_is_ignored(self):
        _seed_store()
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=999999,
                             grams=500.0, basis="stated", source="claude")
        assert self._run().line_items[0].grams_method != "saved_match"

    def test_no_saved_match_falls_through_unchanged(self):
        _seed_store()
        r = self._run()
        assert r.line_items[0].grams_method == "stated_weight"   # the sized unit
        assert r.line_items[0].grams == pytest.approx(2 * 6 * 28.3495, rel=1e-3)

    def test_use_cache_false_ignores_saved_matches(self):
        _seed_store()
        ingredient_match.put(2, "6 oz fillet", "atlantic salmon", fdc_id=SALMON_ID,
                             grams=500.0, basis="stated", source="human")
        r = ne.calculate_recipe_nutrition(self.LINES, 2, use_cache=False, offline=True,
                                          resolution_provider="none")
        assert r is None or r.line_items[0].grams_method != "saved_match"
