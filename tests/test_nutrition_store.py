"""One writer for recipe nutrition frontmatter (plan Task 3)."""

import inspect

import pytest

import api_server
import backfill_nutrition
import extract_recipe
from lib import nutrition_store, recipe_schema
from lib import nutrition_engine as ne
from lib.recipe_parser import parse_recipe_file
from templates.recipe_template import format_recipe_markdown
from tests.test_line_matcher import store  # noqa: F401

ING = [{"amount": 2, "unit": "cup", "item": "cooked white rice"},
       {"amount": 2, "unit": "bag", "item": "atlantic salmon"}]


def _result():
    return ne.calculate_recipe_nutrition(ING, 2, offline=True, resolution_provider="none")


def test_fields_carry_everything_a_reader_needs(store):  # noqa: F811
    f = nutrition_store.fields(_result())
    assert {"nutrition_calories", "nutrition_protein", "nutrition_carbs", "nutrition_fat",
            "nutrition_source", "nutrition_confidence", "nutrition_coverage",
            "nutrition_needs_review", "nutrition_serving_g", "nutrition_gaps",
            "nutrition_unmatched"} == set(f)
    assert f["nutrition_coverage"] == 0.5
    assert f["nutrition_gaps"] == "atlantic salmon"
    assert f["nutrition_serving_g"] > 100


def test_every_field_is_a_known_frontmatter_key():
    known = recipe_schema.REQUIRED_KEYS | recipe_schema.OPTIONAL_KEYS
    assert set(nutrition_store.KEYS) <= known


def test_apply_fills_recipe_data_and_only_escalates_review(store):  # noqa: F811
    data = {"needs_review": False}
    nutrition_store.apply(data, _result())
    assert data["nutrition_coverage"] == 0.5 and data["needs_review"] is True
    assert data["serving_size"] == "1 serving"
    nutrition_store.apply(data, None)                      # no result: untouched
    assert data["nutrition_coverage"] == 0.5


def test_a_new_recipe_file_records_coverage(store):  # noqa: F811
    data = {"recipe_name": "Salmon Bowl", "servings": 2, "ingredients": ING,
            "instructions": [{"step": 1, "text": "Cook."}]}
    nutrition_store.apply(data, _result())
    md = format_recipe_markdown(data, video_url="", video_title="", channel="")
    fm = parse_recipe_file(md)["frontmatter"]
    assert fm["nutrition_coverage"] == 0.5
    assert fm["nutrition_gaps"] == "atlantic salmon"
    assert fm["nutrition_serving_g"] > 100
    assert fm["nutrition_needs_review"] is True


def test_backfill_writes_the_same_fields(store, tmp_path):  # noqa: F811
    p = tmp_path / "R.md"
    p.write_text('---\ntitle: "R"\nservings: 2\nnutrition_gaps: "old"\n---\n\nbody\n')
    backfill_nutrition.write_nutrition_to_file(p, _result())
    fm = parse_recipe_file(p.read_text())["frontmatter"]
    assert fm["nutrition_gaps"] == "atlantic salmon" and fm["nutrition_coverage"] == 0.5
    full = ne.calculate_recipe_nutrition(ING[:1], 2, offline=True, resolution_provider="none")
    backfill_nutrition.write_nutrition_to_file(p, full)
    fm = parse_recipe_file(p.read_text())["frontmatter"]
    assert "nutrition_gaps" not in fm and "nutrition_unmatched" not in fm


@pytest.mark.parametrize("module", [extract_recipe, api_server])
def test_no_save_path_assigns_nutrition_keys_by_hand(module):
    src = inspect.getsource(module)
    assert '["nutrition_calories"] =' not in src and "['nutrition_calories'] =" not in src
    assert '["protein_g"]' not in src


def test_backfill_includes_recipes_with_no_source_url(tmp_path):
    (tmp_path / "Mine.md").write_text('---\ntitle: "Mine"\nnutrition_calories: null\n---\n\nx\n')
    assert [p.name for p in
            backfill_nutrition.collect_recipes_needing_backfill(tmp_path)] == ["Mine.md"]


def test_estimate_asks_the_matcher_once_then_recomputes(store, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KITCHENOS_NO_LLM", raising=False)
    calls = []

    def ask(prompt):
        calls.append(prompt)
        return {"lines": [{"n": 0, "choice": "0", "grams": 340, "basis": "typical"}],
                "servings": None}
    result, _ = nutrition_store.estimate("Salmon Bowl", ING, 2, ask=ask)
    assert len(calls) == 1 and result.blocking == [] and result.coverage == 1.0


def test_estimate_never_asks_when_llms_are_off(store, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
    result, _ = nutrition_store.estimate("Salmon Bowl", ING, 2,
                                      ask=lambda p: pytest.fail("asked"))
    assert result.blocking == ["atlantic salmon"]
