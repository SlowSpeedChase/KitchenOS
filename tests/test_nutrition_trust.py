"""Nutrition trust, Phase 0+1 (docs/superpowers/plans/2026-12-12-nutrition-trust-phase-0-1.md).

The engine must say when a calorie-bearing ingredient contributed nothing, and
how much food a serving is — the two facts line-count coverage cannot see.
"""

import pytest

from lib import nutrition_engine as ne
from lib import units

SALMON = dict(calories=208, protein=20, carbs=0, fat=13)
RICE = dict(calories=130, protein=3, carbs=28, fat=0)
WATER = dict(calories=0, protein=0, carbs=0, fat=0)

UNRESOLVED = units.GramResult(0.0, "unresolved", 0.0, True, note="unrecognized unit")


def _fake(monkeypatch, foods, grams):
    monkeypatch.setattr(
        ne, "_resolve_food",
        lambda item, **kw: ({"source": "fdc", "source_id": "1", "description": item,
                             "per_100g": foods[item], "portions": [],
                             "density_g_per_ml": None}, 0.85, "fdc-local"))
    monkeypatch.setattr(
        ne, "_resolve_grams",
        lambda amount, unit, item, record, **kw: grams[item])


def _g(grams):
    return units.GramResult(grams, "volume_density", 0.9, False)


class TestBlockingGaps:
    def test_unresolved_caloric_line_is_blocking(self, monkeypatch):
        _fake(monkeypatch, {"salmon": SALMON, "rice": RICE},
              {"salmon": UNRESOLVED, "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "salmon", "amount": 2, "unit": "6 oz fillet"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.blocking == ["salmon"]
        assert r.needs_review is True

    def test_unresolved_noncaloric_line_is_not_blocking(self, monkeypatch):
        _fake(monkeypatch, {"water": WATER, "rice": RICE},
              {"water": UNRESOLVED, "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "water", "amount": 1, "unit": "splash"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.blocking == []

    def test_to_taste_line_is_never_blocking(self, monkeypatch):
        _fake(monkeypatch, {"salmon": SALMON, "rice": RICE},
              {"salmon": UNRESOLVED, "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "salmon", "amount": "to taste", "unit": "whole"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.blocking == []

    def test_implausibly_heavy_caloric_line_is_blocking(self, monkeypatch):
        _fake(monkeypatch, {"salmon": SALMON, "rice": RICE},
              {"salmon": _g(ne.MAX_INGREDIENT_GRAMS + 1), "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "salmon", "amount": 1, "unit": "whole"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.blocking == ["salmon"]

    def test_fully_resolved_recipe_has_no_blocking(self, monkeypatch):
        _fake(monkeypatch, {"salmon": SALMON, "rice": RICE},
              {"salmon": _g(340.0), "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "salmon", "amount": 12, "unit": "oz"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.blocking == []


class TestServingGrams:
    def test_serving_grams_is_eaten_mass_per_serving(self, monkeypatch):
        _fake(monkeypatch, {"salmon": SALMON, "rice": RICE},
              {"salmon": _g(340.0), "rice": _g(400.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "salmon", "amount": 12, "unit": "oz"},
             {"item": "rice", "amount": 2, "unit": "cup"}], 2)
        assert r.serving_grams == 370.0


OZ = units.MASS_G["oz"]
CHICKEN = {"description": "Chicken, thigh, raw", "per_100g":
           dict(calories=180, protein=18, carbs=0, fat=12)}


class TestSizedUnit:
    @pytest.mark.parametrize("amount,unit,want", [
        (2, "6 oz fillet", 2 * 6 * OZ),
        (1, "8-ounce", 8 * OZ),
        (1, "200 g pack", 200.0),
        (2, "1 lb package", 2 * units.MASS_G["lb"]),
    ])
    def test_a_unit_that_states_a_weight_is_that_weight(self, amount, unit, want):
        gr = ne._sized_unit_grams(amount, unit)
        assert gr.grams == pytest.approx(want)
        assert gr.method == "stated_weight"
        assert gr.needs_review is False

    @pytest.mark.parametrize("unit", ["cup", "whole", "", "oz", "2 cups", "bag"])
    def test_anything_else_is_declined(self, unit):
        assert ne._sized_unit_grams(1, unit) is None


class TestDefaultCan:
    def test_can_without_size_assumes_standard_can_and_flags(self):
        gr = ne._can_size_grams(1, "can", "enchilada sauce")
        assert gr.grams == pytest.approx(15 * OZ)
        assert gr.method == "can_default"
        assert gr.needs_review is True

    def test_drained_default_can(self):
        gr = ne._can_size_grams(2, "can", "regular corn, drained")
        assert gr.grams == pytest.approx(2 * 15 * OZ * ne.DRAINED_FRACTION)

    def test_known_small_can(self):
        gr = ne._can_size_grams(1, "can", "tomato paste")
        assert gr.grams == pytest.approx(6 * OZ)

    def test_stated_size_still_wins(self):
        gr = ne._can_size_grams(1, "can", "chickpeas (28-ounce)")
        assert gr.grams == pytest.approx(28 * OZ)
        assert gr.method == "can_size"

    def test_jar_has_no_standard_size(self):
        assert ne._can_size_grams(1, "jar", "salsa") is None


class TestEdibleFraction:
    def test_bone_in_cut_counts_edible_share(self):
        frac, why = ne.edible_fraction("raw bone-in, skin-on chicken thighs", CHICKEN)
        assert 0.5 < frac < 1.0
        assert why

    def test_shank_is_bone_in_without_saying_so(self):
        frac, _ = ne.edible_fraction("beef shanks", CHICKEN)
        assert frac < 0.7

    def test_boneless_is_untouched(self):
        assert ne.edible_fraction("boneless beef shank meat", CHICKEN) is None

    def test_plain_cut_is_untouched(self):
        assert ne.edible_fraction("chicken thighs", CHICKEN) is None

    def test_a_non_meat_food_is_untouched(self):
        sauce = {"description": "Sauce, hot wing", "per_100g":
                 dict(calories=30, protein=1, carbs=3, fat=2)}
        assert ne.edible_fraction("bone-in wing sauce", sauce) is None

    def test_engine_applies_it_and_flags_the_line(self, monkeypatch):
        _fake(monkeypatch, {"beef shanks": SALMON}, {"beef shanks": _g(1000.0)})
        r = ne.calculate_recipe_nutrition(
            [{"item": "beef shanks", "amount": 1, "unit": "kg"}], 4)
        frac, _ = ne.edible_fraction("beef shanks", {"per_100g": SALMON})
        assert r.total.calories == round(208 * 10 * frac)
        assert r.line_items[0].needs_review is True
        assert "edible" in r.line_items[0].note


class TestPieceWeights:
    @pytest.mark.parametrize("item,grams", [("pita", 60), ("pitas, cut in half", 60),
                                            ("naan", 90)])
    def test_flatbreads_have_a_piece_weight(self, item, grams):
        assert units.lookup_piece_weight(item) == grams


# --------------------------------------------------------------- the label
# docs/superpowers/plans/2026-12-12-recipe-estimates.md, Task 4.

from lib import nutrition_quality as nq  # noqa: E402

GOOD = {"nutrition_calories": 520, "nutrition_protein": 38,
        "nutrition_coverage": 1.0, "servings": 4}


class TestEstimateLabel:
    def test_a_clean_recipe_is_solid(self):
        assert nq.estimate_label(GOOD) == ("solid", [])

    def test_no_number_is_none(self):
        assert nq.estimate_label({**GOOD, "nutrition_calories": None}) == \
            ("none", ["no_nutrition"])
        assert nq.label_macros(None) == ("none", ["missing"])

    @pytest.mark.parametrize("change,reason", [
        ({"nutrition_coverage": 0.5}, "low_coverage"),
        ({"nutrition_coverage": None}, "low_coverage"),
        ({"nutrition_gaps": "atlantic salmon"}, "caloric_gap"),
        ({"servings_inferred": True}, "servings_inferred"),
        ({"nutrition_calories": 30, "nutrition_protein": 2}, "kcal_too_low"),
    ])
    def test_an_uncertain_number_is_rough_and_still_shown(self, change, reason):
        label, reasons = nq.estimate_label({**GOOD, **change})
        assert label == "rough" and reason in reasons

    @pytest.mark.parametrize("change,reason", [
        ({"servings": None}, "servings_unknown"),          # a whole batch
        ({"nutrition_calories": 3009}, "kcal_too_high"),
        ({"nutrition_protein": 244}, "protein_too_high"),
        ({"nutrition_serving_g": 40}, "energy_density_impossible"),
    ])
    def test_a_known_wrong_number_is_not_an_estimate(self, change, reason):
        label, reasons = nq.estimate_label({**GOOD, **change})
        assert label == "none" and reasons[0] == reason

    def test_ranking_gate_is_unchanged(self):
        assert nq.macro_eligible({**GOOD, "nutrition_coverage": 0.5})[0] is False

    def test_reason_text_names_the_missing_food(self):
        assert nq.reason_text(["caloric_gap", "low_coverage"], "atlantic salmon") == \
            "missing: atlantic salmon"
        assert nq.reason_text(["servings_inferred"]) == "servings guessed"
        assert nq.reason_text([]) == ""
