"""scripts/match_recipes.py — the vault-wide matcher run. No model is called."""

import pytest

from lib import ingredient_match
from scripts import match_recipes
from tests.test_line_matcher import store  # noqa: F401  (fixture)

RECIPE = """---
title: "Salmon Bowl"
servings: 2
---

# Salmon Bowl

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 2 | bag | atlantic salmon |
| 2 | cup | cooked white rice |

## Instructions

1. Cook.
"""


@pytest.fixture
def vault(tmp_path, store):  # noqa: F811
    (tmp_path / "Salmon Bowl.md").write_text(RECIPE, encoding="utf-8")
    (tmp_path / "Rice.md").write_text(
        RECIPE.replace("Salmon Bowl", "Rice").replace("servings: 2\n", "")
              .replace("| 2 | bag | atlantic salmon |\n", ""), encoding="utf-8")
    return tmp_path


def _ask(prompt):
    if "atlantic salmon" in prompt.split("Lines to settle:")[1]:
        return {"lines": [{"n": 0, "choice": "0", "grams": 340, "basis": "typical"}],
                "servings": None}
    return {"lines": [], "servings": 3}


def test_preview_calls_nothing_and_writes_nothing(vault):
    before = {p.name: p.read_text() for p in vault.glob("*.md")}
    lines = []
    totals = match_recipes.run(vault, apply=False, out=lines.append,
                               ask=lambda p: pytest.fail("model called in preview"))
    assert totals["recipes"] == 2 and totals["calls"] == 2 and totals["accepted"] == 0
    assert ingredient_match.get(2, "bag", "atlantic salmon") is None
    assert {p.name: p.read_text() for p in vault.glob("*.md")} == before
    assert not (vault / ".history").exists()


def test_apply_saves_matches_and_flags_suggested_servings(vault):
    totals = match_recipes.run(vault, apply=True, ask=_ask, out=lambda s: None)
    assert totals["accepted"] == 1 and totals["servings"] == 1
    assert ingredient_match.get(2, "bag", "atlantic salmon")["grams"] == 340.0
    rice = (vault / "Rice.md").read_text()
    assert "servings: 3" in rice and "servings_inferred: true" in rice
    assert list((vault / ".history").iterdir())           # backed up first
    assert "servings: 2" in (vault / "Salmon Bowl.md").read_text()


def test_second_apply_has_nothing_left_to_ask(vault):
    match_recipes.run(vault, apply=True, ask=_ask, out=lambda s: None)
    totals = match_recipes.run(vault, apply=True, out=lambda s: None,
                               ask=lambda p: pytest.fail("asked twice"))
    assert totals["calls"] == 0


def test_limit_counts_calls_and_unknown_recipe_is_an_error(vault):
    assert match_recipes.run(vault, apply=False, limit=1, out=lambda s: None)["calls"] == 1
    with pytest.raises(SystemExit):
        match_recipes.run(vault, apply=False, only=["Nope"], out=lambda s: None)
