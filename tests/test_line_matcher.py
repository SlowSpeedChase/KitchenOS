"""The matcher: Claude picks a food and a weight, code checks both.

docs/superpowers/plans/2026-12-12-recipe-estimates.md, Task 2. No test here
calls a model — ``match_recipe`` takes an ``ask`` function.
"""

from datetime import datetime, timezone

import pytest

from lib import fdc_local, ingredient_match, inventory_db, line_matcher
from lib import nutrition_engine as ne

SR = "sr_legacy_food"
FOODS = [  # fdc_id, description, kcal, protein, carbs, fat
    (175167, "Fish, salmon, Atlantic, farmed, raw", 208.0, 20.4, 0.0, 13.4),
    (175168, "Fish, salmon, Atlantic, farmed, cooked, dry heat", 206.0, 22.1, 0.0, 12.4),
    (168878, "Rice, white, long-grain, regular, cooked", 130.0, 2.7, 28.2, 0.3),
    (173757, "Beans, black, mature seeds, canned, low sodium", 91.0, 6.0, 16.6, 0.3),
    (171413, "Oil, olive, salad or cooking", 884.0, 0.0, 0.0, 100.0),
]


@pytest.fixture
def store():
    conn = inventory_db.connect()
    fdc_local.ensure_schema(conn)
    now = datetime.now(timezone.utc).isoformat()
    for fid, desc, kcal, p, c, f in FOODS:
        conn.execute(
            "INSERT INTO fdc_foods (fdc_id,data_type,description,name_norm,kcal_100g,"
            "kcal_source,protein_100g,carb_100g,fat_100g,brand_owner,dataset_rank,loaded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, SR, desc, fdc_local.normalize_food_name(desc), kcal, "1008",
             p, c, f, None, fdc_local.DATASET_RANK[SR], now))
    conn.execute("INSERT INTO fdc_foods_fts(fdc_foods_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()


RECIPE = [
    {"amount": 2, "unit": "bag", "item": "atlantic salmon"},      # unknown unit
    {"amount": 2, "unit": "cup", "item": "cooked white rice"},
]


def _request(servings=2):
    result = ne.calculate_recipe_nutrition(RECIPE, servings, offline=True,
                                           resolution_provider="none")
    lines = line_matcher.lines_needing_match(RECIPE, result)
    return line_matcher.build_request("Salmon Bowl", servings, RECIPE, lines)


def _idx(request, n, fragment):
    cands = request["lines"][n]["candidates"]
    return str(next(i for i, c in enumerate(cands) if fragment in c["description"]))


class TestLinesNeedingMatch:
    def test_an_unresolved_line_needs_a_match(self, store):
        req = _request()
        assert [l["item"] for l in req["lines"]] == ["atlantic salmon"]

    def test_a_saved_line_is_not_asked_about_again(self, store):
        ingredient_match.put(2, "bag", "atlantic salmon", fdc_id=175167,
                             grams=340.0, basis="typical", source="claude")
        assert _request()["lines"] == []

    def test_candidates_come_from_the_local_store(self, store):
        descs = [c["description"] for c in _request()["lines"][0]["candidates"]]
        assert "Fish, salmon, Atlantic, farmed, raw" in descs

    def test_prompt_names_the_line_and_never_asks_for_calories(self, store):
        prompt = line_matcher.render_prompt(_request())
        assert "Line 0: 2 bag atlantic salmon" in prompt
        assert "Fish, salmon, Atlantic, farmed, raw" in prompt
        assert "how many calories" not in prompt.lower()

    def test_servings_question_only_when_unknown(self, store):
        assert '"servings"' not in line_matcher.render_prompt(_request(2))
        assert '"servings"' in line_matcher.render_prompt(_request(None))


class TestValidate:
    def _one(self, store, **over):
        req = _request()
        row = {"n": 0, "choice": _idx(req, 0, "farmed, raw"), "grams": 340, "basis": "typical"}
        row.update(over)
        return line_matcher.validate({"lines": [row], "servings": None}, req)

    def test_a_good_answer_is_accepted(self, store):
        accepted, rejected, _ = self._one(store)
        assert rejected == []
        assert accepted == [{"amount": 2, "unit": "bag", "item": "atlantic salmon",
                             "fdc_id": 175167, "grams": 340.0, "basis": "typical"}]

    def test_unknown_line_number_is_rejected(self, store):
        accepted, rejected, _ = self._one(store, n=7)
        assert accepted == [] and "not a line that was asked about" in rejected[0]

    def test_choice_out_of_range_is_rejected(self, store):
        accepted, rejected, _ = self._one(store, choice="99")
        assert accepted == [] and "not an offered candidate" in rejected[0]

    def test_choice_that_is_not_an_index_is_rejected(self, store):
        accepted, rejected, _ = self._one(store, choice="salmon")
        assert accepted == [] and rejected

    def test_none_saves_nothing_and_is_not_an_error(self, store):
        assert self._one(store, choice="none", grams=0) == ([], [], None)

    def test_negligible_is_saved_as_a_null_food(self, store):
        accepted, rejected, _ = self._one(store, choice="negligible", grams=0)
        assert rejected == []
        assert accepted[0]["fdc_id"] is None and accepted[0]["grams"] == 0.0

    @pytest.mark.parametrize("grams", [0, -5, ne.MAX_INGREDIENT_GRAMS + 1, "lots"])
    def test_implausible_grams_are_rejected(self, store, grams):
        accepted, rejected, _ = self._one(store, grams=grams)
        assert accepted == [] and rejected

    def test_grams_failing_the_portion_band_are_rejected(self, store):
        # 9 kg for two bags passes the per-line ceiling but not the per-unit band.
        accepted, rejected, _ = self._one(store, grams=9000)
        assert accepted == [] and rejected

    def test_unknown_basis_is_rejected(self, store):
        accepted, rejected, _ = self._one(store, basis="vibes")
        assert accepted == [] and "basis" in rejected[0]

    def test_a_duplicate_answer_for_one_line_is_rejected(self, store):
        req = _request()
        row = {"n": 0, "choice": "0", "grams": 340, "basis": "typical"}
        accepted, rejected, _ = line_matcher.validate(
            {"lines": [row, dict(row)], "servings": None}, req)
        assert len(accepted) == 1 and len(rejected) == 1

    @pytest.mark.parametrize("answer", [None, "text", {"lines": "x"}, {}])
    def test_a_malformed_answer_is_rejected_whole(self, store, answer):
        accepted, rejected, servings = line_matcher.validate(answer, _request())
        assert accepted == [] and rejected and servings is None

    def test_servings_accepted_only_when_asked_and_in_range(self, store):
        ans = {"lines": [], "servings": 4}
        assert line_matcher.validate(ans, _request(None))[2] == 4
        assert line_matcher.validate(ans, _request(2))[2] is None
        assert line_matcher.validate({"lines": [], "servings": 400}, _request(None))[2] is None
        assert line_matcher.validate({"lines": [], "servings": True}, _request(None))[2] is None


class TestMatchRecipe:
    def _ask(self, calls):
        def ask(prompt):
            calls.append(prompt)
            req = _request()
            return {"lines": [{"n": 0, "choice": _idx(req, 0, "farmed, raw"),
                               "grams": 340, "basis": "typical"}], "servings": None}
        return ask

    def test_accepted_answers_are_saved_and_change_the_estimate(self, store):
        before = ne.calculate_recipe_nutrition(RECIPE, 2, offline=True,
                                               resolution_provider="none")
        calls = []
        report = line_matcher.match_recipe("Salmon Bowl", RECIPE, 2, ask=self._ask(calls))
        after = ne.calculate_recipe_nutrition(RECIPE, 2, offline=True,
                                              resolution_provider="none")
        assert report["sent"] == 1 and report["accepted"] == 1 and len(calls) == 1
        assert ingredient_match.get(2, "bag", "atlantic salmon")["source"] == "claude"
        assert before.blocking == ["atlantic salmon"] and after.blocking == []
        assert after.per_serving.protein > before.per_serving.protein + 25

    def test_a_second_run_asks_nothing(self, store):
        calls = []
        line_matcher.match_recipe("Salmon Bowl", RECIPE, 2, ask=self._ask(calls))
        report = line_matcher.match_recipe("Salmon Bowl", RECIPE, 2, ask=self._ask(calls))
        assert report["sent"] == 0 and len(calls) == 1

    def test_dry_run_builds_the_prompt_but_calls_and_saves_nothing(self, store):
        calls = []
        report = line_matcher.match_recipe("Salmon Bowl", RECIPE, 2,
                                           ask=self._ask(calls), dry_run=True)
        assert report["sent"] == 1 and report["prompt"] and not report["asked"]
        assert calls == [] and ingredient_match.get(2, "bag", "atlantic salmon") is None

    def test_no_answer_saves_nothing(self, store):
        report = line_matcher.match_recipe("Salmon Bowl", RECIPE, 2, ask=lambda p: None)
        assert report["accepted"] == 0 and report["rejected"]

    def test_unknown_servings_alone_is_worth_a_call(self, store):
        settled = [{"amount": 2, "unit": "cup", "item": "cooked white rice"}]
        report = line_matcher.match_recipe(
            "Rice", settled, None, ask=lambda p: {"lines": [], "servings": 3})
        assert report["asked"] and report["servings"] == 3

    def test_the_default_ask_is_refused_when_llms_are_off(self, store, monkeypatch):
        monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
        assert line_matcher.ask_claude("anything") is None


def test_a_record_with_macros_but_no_energy_is_never_offered(store):
    conn = inventory_db.connect()
    conn.execute(
        "INSERT INTO fdc_foods (fdc_id,data_type,description,name_norm,kcal_100g,"
        "kcal_source,protein_100g,carb_100g,fat_100g,brand_owner,dataset_rank,loaded_at)"
        " VALUES (999,?,?,?,NULL,'',0,0,100,NULL,0,'now')",
        ("foundation_food", "Oil, olive, extra virgin",
         fdc_local.normalize_food_name("Oil, olive, extra virgin")))
    conn.execute("INSERT INTO fdc_foods_fts(fdc_foods_fts) VALUES('rebuild')")
    conn.commit()
    descs = [c["description"] for c in line_matcher._candidates(conn, "olive oil", 8)]
    conn.close()
    assert "Oil, olive, salad or cooking" in descs
    assert "Oil, olive, extra virgin" not in descs


def test_a_record_with_no_nutrient_data_is_never_resolved(store):
    # FDC Foundation ships some foods (oils, peanut butter, pasta) with no
    # nutrient rows at all; they outrank SR Legacy and resolved to 0 kcal.
    conn = inventory_db.connect()
    conn.execute(
        "INSERT INTO fdc_foods (fdc_id,data_type,description,name_norm,kcal_100g,"
        "kcal_source,protein_100g,carb_100g,fat_100g,brand_owner,dataset_rank,loaded_at)"
        " VALUES (998,?,?,?,NULL,'none',NULL,NULL,NULL,NULL,0,'now')",
        ("foundation_food", "Oil, olive, extra virgin",
         fdc_local.normalize_food_name("Oil, olive, extra virgin")))
    conn.execute("INSERT INTO fdc_foods_fts(fdc_foods_fts) VALUES('rebuild')")
    conn.commit()
    rec = fdc_local.resolve_local(conn, "extra-virgin olive oil")
    conn.close()
    assert rec["source_id"] != "998"
    assert rec["per_100g"]["calories"] > 800
