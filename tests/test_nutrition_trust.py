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
