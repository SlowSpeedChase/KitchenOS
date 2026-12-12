"""The one writer for a recipe's nutrition frontmatter.

Before this module five places copied engine output into a recipe by hand, and
they disagreed: the API save paths never wrote ``nutrition_coverage`` (so every
recipe saved through the connector read as "low coverage" forever), and the web
importer wrote ``calories`` / ``protein_g``, which nothing reads at all.

Every save path now goes through :func:`apply` (a new recipe being rendered) or
:func:`frontmatter_updates` (an existing file being rewritten), so the key set
cannot drift. Adding a key means adding it to :data:`KEYS`, to
``lib/recipe_schema.OPTIONAL_KEYS`` and to the template — a test checks the
first two.
"""

from __future__ import annotations

from typing import Callable, Optional

from lib import frontmatter, llm_gate
from lib import nutrition_engine as engine

#: Every key this module owns, in the order the template writes them.
KEYS = (
    "nutrition_calories", "nutrition_protein", "nutrition_carbs", "nutrition_fat",
    "nutrition_source", "nutrition_confidence", "nutrition_coverage",
    "nutrition_needs_review", "nutrition_serving_g", "nutrition_gaps",
    "nutrition_unmatched",
)
#: Keys that are a "; "-joined list — present only when non-empty.
_LIST_KEYS = ("nutrition_gaps", "nutrition_unmatched")


def fields(result) -> dict:
    """Engine result → plain values for every key in :data:`KEYS`.

    ``nutrition_gaps`` names the unmatched lines that carry real calories (the
    ones that make an estimate rough); ``nutrition_unmatched`` names all of them.
    Both are ``None`` when empty.
    """
    n = result.nutrition
    return {
        "nutrition_calories": n.calories,
        "nutrition_protein": n.protein,
        "nutrition_carbs": n.carbs,
        "nutrition_fat": n.fat,
        "nutrition_source": result.source,
        "nutrition_confidence": result.confidence,
        "nutrition_coverage": result.coverage,
        "nutrition_needs_review": bool(result.needs_review),
        "nutrition_serving_g": round(result.serving_grams) if result.serving_grams else None,
        "nutrition_gaps": "; ".join(result.blocking) or None,
        "nutrition_unmatched": "; ".join(result.unmatched) or None,
    }


def apply(recipe_data: dict, result) -> dict:
    """Copy an engine result into a recipe about to be rendered. No-op on None."""
    if result is None:
        return recipe_data
    recipe_data.update(fields(result))
    recipe_data.setdefault("serving_size", "1 serving")
    if result.needs_review:
        recipe_data["needs_review"] = True       # shared flag: escalate only
    return recipe_data


def frontmatter_updates(result) -> tuple[dict, tuple]:
    """(updates, keys to remove) for rewriting an existing recipe file.

    Values are YAML-ready: untrusted ingredient text goes through
    ``frontmatter.scalar`` and is never interpolated into quotes by hand.
    """
    updates, remove = {}, []
    for key, value in fields(result).items():
        if value is None:
            remove.append(key)
        elif isinstance(value, bool):
            updates[key] = "true" if value else "false"
        elif isinstance(value, str):
            updates[key] = frontmatter.scalar(value)
        else:
            updates[key] = value
    return updates, tuple(k for k in remove if k in _LIST_KEYS or k == "nutrition_serving_g")


def estimate(title: str, ingredients: list[dict], servings, *,
             ask: Optional[Callable] = None):
    """Compute a recipe's nutrition, settling open lines with the matcher first.

    Returns ``(result, suggested_servings)``; the second is an int only when the
    recipe had no serving count and the matcher supplied one (the result is
    already divided by it). One model request at most, and only when inference
    is allowed; it is bounded by ``llm_gate``'s request budget, and any failure
    just leaves the deterministic result standing.
    """
    suggested = None
    if llm_gate.allowed():
        try:
            from lib import line_matcher
            report = line_matcher.match_recipe(title, ingredients, servings, ask=ask)
            if report["servings"] and not engine._parse_servings(servings):
                suggested = report["servings"]
        except Exception:
            pass
    return engine.calculate_recipe_nutrition(ingredients, suggested or servings), suggested


def estimate_into(recipe_data: dict, *, ask: Optional[Callable] = None) -> dict:
    """:func:`estimate` + :func:`apply` for a recipe dict about to be saved.

    A serving count the matcher supplied is written back flagged as inferred, so
    the per-serving numbers and the stored ``servings`` always agree.
    """
    result, suggested = estimate(
        recipe_data.get("recipe_name") or "", recipe_data.get("ingredients") or [],
        recipe_data.get("servings"), ask=ask)
    if suggested:
        recipe_data["servings"] = suggested
        recipe_data["servings_inferred"] = True
        recipe_data["servings_needs_review"] = True
    return apply(recipe_data, result)
