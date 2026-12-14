import pytest

from lib import serving_ledger as sl
from lib import week_view
from lib.meal_plan_parser import parse_meal_plan, fmt_mult


def test_fmt_mult():
    assert fmt_mult(2.0) == "2"
    assert fmt_mult(1.5) == "1.5"
    assert fmt_mult(1.0) == "1"


def test_parser_accepts_fractional_multiplier():
    section = "## Monday (Jul 6)\n### Dinner\n[[Chili]] x1.5\n### Notes\n"
    days = parse_meal_plan(section, 2026, 28)
    assert days[0]["dinner"].servings == 1.5


def test_render_week_markdown_anchor_and_leftover(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True)
    cook = sl.create_cook(recipe="Chili", week="2026-W28", scale=1.5,
                          servings_produced=6.0,
                          date="2026-07-07", meal="dinner")
    sl.add_placement(cook["id"], "slot", 1.0, date="2026-07-08", meal="lunch")
    sl.add_placement(cook["id"], "freezer", 2.0)
    md = week_view.render_week_markdown("2026-W28", recipes)
    assert "[[Chili]] x1.5" in md                      # anchor, Tuesday dinner
    assert "[[Chili]] (leftover x1)" in md             # Wednesday lunch
    assert "Freezer: 2" in md
    # Round-trips through the legacy parser (calendar sync depends on this)
    days = parse_meal_plan(md, 2026, 28)
    assert days[1]["dinner"].name == "Chili"           # Tue = index 1


def test_write_week_markdown_skips_ledgerless_weeks(tmp_db, tmp_vault):
    """A week the ledger never owned (no rows, no plan file) is left alone —
    no file is created."""
    week_view.write_week_markdown("2026-W20")
    assert not (tmp_vault / "Meal Plans" / "2026-W20.md").exists()


def test_write_week_markdown_writes_empty_skeleton_when_ledger_empties(tmp_db, tmp_vault):
    """When the plan file exists but the ledger just emptied (last cook
    deleted), the file becomes the clean empty skeleton — stale cards and
    [[links]] must not linger (the link-scan grocery fallback would see
    phantom recipes)."""
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    stale = plans / "2026-W28.md"
    stale.write_text(
        "# Meal Plan - Week 28\n\n## Monday (Jul 6)\n### Dinner\n"
        "[[Chili]] x2\n### Notes\n", encoding="utf-8")
    week_view.write_week_markdown("2026-W28")
    text = stale.read_text(encoding="utf-8")
    assert "[[Chili]]" not in text
    assert "Totals:" not in text, "the skeleton picked up the old file's plan as totals"
    assert "## Monday" in text and "### Dinner" in text


def test_import_legacy_week_creates_cooks_from_links(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True)
    (recipes / "Chili.md").write_text(
        "---\nservings: 4\n---\n\nChili.\n", encoding="utf-8")
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    (plans / "2026-W28.md").write_text(
        "## Monday (Jul 6)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Chili]] x2\n### Notes\n", encoding="utf-8")
    imported = week_view.import_legacy_week("2026-W28")
    assert len(imported) == 1
    cooks = sl.cooks_for_week("2026-W28")
    assert cooks[0]["recipe"] == "Chili"
    assert cooks[0]["scale"] == 2.0
    assert cooks[0]["servings_produced"] == 8.0
    assert cooks[0]["unassigned"] == 0.0


def test_import_legacy_week_skips_leftover_lines(tmp_db, tmp_vault):
    """'(leftover xN)' lines are display text rendered from slot placements —
    they must never become cooks."""
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    (plans / "2026-W28.md").write_text(
        "## Monday (Jul 6)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Chili]] (leftover x1)\n### Notes\n", encoding="utf-8")
    imported = week_view.import_legacy_week("2026-W28")
    assert imported == []
    assert sl.cooks_for_week("2026-W28") == []


def test_week_view_title_carries_the_date_range(tmp_db, tmp_vault):
    """REGRESSION: the ledger-authored view titled itself "Week 28" — no dates at all.

    Of all the week surfaces this was the worst: the other notes at least put the
    range in parentheses.
    """
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    (plans / "2026-W28.md").write_text("# Meal Plan - Week 28\n", encoding="utf-8")

    week_view.write_week_markdown("2026-W28")

    title = (plans / "2026-W28.md").read_text(encoding="utf-8").split("\n")[0]
    assert title == "# Meal Plan - Jul 6 - Jul 12, 2026"


def test_write_week_markdown_no_ops_when_content_is_unchanged(tmp_db, tmp_vault):
    """An unchanged rewrite must not move the file's mtime.

    The plan file is rewritten on *every* ledger mutation via `_regen_weeks` —
    including a PATCH that only records a make-again verdict, which changes
    nothing in the rendered markdown. The tasks sidecar is mtime-keyed
    (`sidecar_mtime >= plan_mtime`), so each of those no-op writes re-staled it
    and re-armed an LLM round trip on the next /prep visit. /prep was measured
    at 25.7 s in that state.
    """
    import os

    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    plan = plans / "2026-W28.md"
    plan.write_text("placeholder", encoding="utf-8")

    week_view.write_week_markdown("2026-W28")          # first write: real
    settled = plan.read_text(encoding="utf-8")
    os.utime(plan, (1_000_000, 1_000_000))
    before = plan.stat().st_mtime

    week_view.write_week_markdown("2026-W28")          # second: identical
    assert plan.read_text(encoding="utf-8") == settled
    assert plan.stat().st_mtime == before, "identical content still touched the file"


def test_write_week_markdown_still_writes_when_content_changes(tmp_db, tmp_vault):
    """The no-op guard must not suppress a real change."""
    import os

    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True)
    plan = plans / "2026-W28.md"
    plan.write_text("stale content that is not the rendered view", encoding="utf-8")
    os.utime(plan, (1_000_000, 1_000_000))
    before = plan.stat().st_mtime

    week_view.write_week_markdown("2026-W28")
    assert plan.stat().st_mtime != before
    assert "## Monday" in plan.read_text(encoding="utf-8")


# --- Excluded recipes must be visible in the note --------------------------
#
# The Totals: line only renders when some macro is non-zero, so a day whose
# only recipe is ineligible rendered *nothing at all* — no figure, no warning,
# no reason. The planner special-cases that case; the Obsidian note did not,
# and the stricter macro gate makes it far more common.

LOW_COVERAGE_MD = """---
title: Mystery Soup
servings: 4
nutrition_calories: 500
nutrition_protein: 30
nutrition_carbs: 40
nutrition_fat: 20
nutrition_coverage: 0.4
---
"""


def _write(recipes, name, body):
    recipes.mkdir(parents=True, exist_ok=True)
    (recipes / f"{name}.md").write_text(body, encoding="utf-8")


def test_a_rough_day_shows_its_number_and_why(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Mystery Soup", LOW_COVERAGE_MD)
    sl.create_cook(recipe="Mystery Soup", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    assert ("Totals: ~500 kcal · 30 g protein · 40 g carbs · 20 g fat"
            " · no target set: calories, protein, carbs, fat · 1 of 4 meals planned"
            " · rough: Mystery Soup") in md


def test_a_day_with_only_an_uncounted_recipe_says_so(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Big Batch", LOW_COVERAGE_MD.replace("title: Mystery Soup", "title: Big Batch")
                                                .replace("servings: 4", "servings:"))
    sl.create_cook(recipe="Big Batch", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    assert "Totals: 0 kcal" in md
    assert "not counted: Big Batch (no serving count" in md, \
        "an all-excluded day rendered no explanation at all"


def test_the_excludes_line_does_not_disturb_the_round_trip(tmp_db, tmp_vault):
    """It must be invisible to the legacy parser — calendar sync depends on it."""
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Mystery Soup", LOW_COVERAGE_MD)
    sl.create_cook(recipe="Mystery Soup", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    days = parse_meal_plan(md, 2026, 28)
    assert days[1]["dinner"].name == "Mystery Soup"
    # The caption carries no wikilink, so it contributes no entry of its own.
    assert all(d[m] is None or "Excludes" not in d[m].name
               for d in days for m in ("breakfast", "lunch", "snack", "dinner"))


def test_a_sound_day_gets_no_excludes_line(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Chili", LOW_COVERAGE_MD.replace("title: Mystery Soup", "title: Chili")
                                            .replace("nutrition_coverage: 0.4",
                                                     "nutrition_coverage: 0.95"))
    (tmp_vault / "My Macros.md").write_text("---\ncalories: 2000\nprotein: 150\n---\n")
    sl.create_cook(recipe="Chili", week="2026-W28", scale=1.0,
                   servings_produced=4.0, date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    assert "not counted" not in md
    assert "Totals: 500 / 2000 kcal · 30 / 150 g protein · 40 g carbs · 20 g fat" in md


# --- Plates in the week note -----------------------------------------------

def test_a_bundle_gets_one_caption_above_its_members(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Osso Buco", LOW_COVERAGE_MD.replace(
        "title: Mystery Soup", "title: Osso Buco").replace(
        "nutrition_coverage: 0.4", "nutrition_coverage: 0.95"))
    _write(recipes, "Garlic Toast", LOW_COVERAGE_MD.replace(
        "title: Mystery Soup", "title: Garlic Toast").replace(
        "nutrition_coverage: 0.4", "nutrition_coverage: 0.95"))
    sl.create_bundle("Osso Buco Plate", [
        {"recipe": "Osso Buco", "scale": 1.0, "servings_produced": 4.0,
         "initial_placement_count": 1.0},
        {"recipe": "Garlic Toast", "scale": 0.5, "servings_produced": 1.0,
         "initial_placement_count": 0.5},
    ], "2026-W28", date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    assert md.count("> Plate: Osso Buco Plate") == 1, "caption not once per plate"
    assert "[[Osso Buco]] x1" in md
    assert "[[Garlic Toast]] x0.5" in md
    # NOT the bundle form: [[Meal: X]] would parse back as a meal and re-derive
    # the sub-recipes from the file rather than from the ledger.
    assert "[[Meal:" not in md


def test_the_plate_caption_does_not_disturb_the_round_trip(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    _write(recipes, "Osso Buco", LOW_COVERAGE_MD.replace(
        "title: Mystery Soup", "title: Osso Buco").replace(
        "nutrition_coverage: 0.4", "nutrition_coverage: 0.95"))
    sl.create_bundle("Osso Buco Plate", [
        {"recipe": "Osso Buco", "scale": 1.0, "servings_produced": 4.0,
         "initial_placement_count": 1.0},
    ], "2026-W28", date="2026-07-07", meal="dinner")
    md = week_view.render_week_markdown("2026-W28", recipes)
    days = parse_meal_plan(md, 2026, 28)
    assert days[1]["dinner"].name == "Osso Buco"
    assert days[1]["dinner"].kind == "recipe"


def test_import_legacy_week_keeps_the_bundle_together(tmp_db, tmp_vault):
    """A [[Meal: X]] link becomes N cooks that still know they are one plate.

    It used to flatten to N independent cooks and lose the bundle at that
    moment, so the board could never draw the plate it had just imported.
    """
    from lib import meal_loader
    from lib.meal_loader import Meal, SubRecipe

    recipes = tmp_vault / "Recipes"
    for n in ("Osso Buco", "Garlic Toast"):
        _write(recipes, n, LOW_COVERAGE_MD.replace("title: Mystery Soup", f"title: {n}")
                                          .replace("nutrition_coverage: 0.4",
                                                   "nutrition_coverage: 0.95"))
    meals = tmp_vault / "Meals"
    meals.mkdir(parents=True, exist_ok=True)
    meal_loader.save_meal(Meal(name="Osso Buco Plate", sub_recipes=[
        SubRecipe(recipe="Osso Buco"),
        SubRecipe(recipe="Garlic Toast", servings=0.5),
    ]), meals_dir=meals)

    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / "2026-W28.md").write_text(
        "## Tuesday (Jul 7)\n\n### Dinner\n[[Meal: Osso Buco Plate]]\n", encoding="utf-8")

    week_view.import_legacy_week("2026-W28")
    cooks = sl.cooks_for_week("2026-W28")
    assert [c["recipe"] for c in cooks] == ["Osso Buco", "Garlic Toast"]
    assert len({c["bundle_id"] for c in cooks}) == 1
    assert all(c["bundle_name"] == "Osso Buco Plate" for c in cooks)


def test_an_imported_plate_reports_its_own_macros_not_its_whole_batches(
        tmp_db, tmp_vault):
    """The plain-entry path places the whole batch; a plate places each share.

    Importing a plate used to create fully-placed cooks, so a legacy week
    reported 4 + 1 servings' worth of macros where the plate is 1 + 0.5.
    """
    from lib import meal_loader
    from lib.meal_loader import Meal, SubRecipe
    from lib.meal_nutrition import meal_nutrition

    recipes = tmp_vault / "Recipes"
    for n in ("Osso Buco", "Garlic Toast"):
        _write(recipes, n, LOW_COVERAGE_MD.replace("title: Mystery Soup", f"title: {n}")
                                          .replace("nutrition_coverage: 0.4",
                                                   "nutrition_coverage: 0.95"))
    meals = tmp_vault / "Meals"
    meals.mkdir(parents=True, exist_ok=True)
    plate = Meal(name="Osso Buco Plate", sub_recipes=[
        SubRecipe(recipe="Osso Buco"),
        SubRecipe(recipe="Garlic Toast", servings=0.5),
    ])
    meal_loader.save_meal(plate, meals_dir=meals)
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / "2026-W28.md").write_text(
        "## Tuesday (Jul 7)\n\n### Dinner\n[[Meal: Osso Buco Plate]]\n", encoding="utf-8")

    week_view.import_legacy_week("2026-W28")
    day = sl.day_totals("2026-W28", recipes)["2026-07-07"]
    card = meal_nutrition(plate, recipes)
    assert day["calories"] == pytest.approx(card["calories"])


def test_an_unknown_meal_still_imports_as_a_plain_cook(tmp_db, tmp_vault):
    """Falls through to the existing behaviour rather than dropping the slot."""
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    (tmp_vault / "Meals").mkdir(parents=True, exist_ok=True)
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / "2026-W28.md").write_text(
        "## Tuesday (Jul 7)\n\n### Dinner\n[[Meal: No Such Plate]]\n", encoding="utf-8")

    week_view.import_legacy_week("2026-W28")
    cooks = sl.cooks_for_week("2026-W28")
    assert [c["recipe"] for c in cooks] == ["No Such Plate"]
    assert cooks[0]["bundle_id"] is None
