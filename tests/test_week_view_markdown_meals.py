"""Meals that live only in a week's plan file."""
from lib import serving_ledger as sl
from lib import week_view

LEGACY_W29 = (
    "# Meal Plan - Week 29\n\n"
    "## Monday (Jul 13)\n"
    "### Breakfast\n### Lunch\n### Snack\n"
    "### Dinner\n[[Tacos]]\n"
    "### Notes\n\n")


def _write_plan(vault, week, body):
    plans = vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / f"{week}.md").write_text(body, encoding="utf-8")


def test_a_markdown_week_lists_its_meals(tmp_db, tmp_vault):
    _write_plan(tmp_vault, "2026-W29", LEGACY_W29)
    meals = week_view.markdown_meals("2026-W29")
    assert [(m["date"], m["meal"], m["name"], m["servings"]) for m in meals] == \
        [("2026-07-13", "dinner", "Tacos", 1.0)]


def test_a_week_with_no_file_has_none(tmp_db, tmp_vault):
    assert week_view.markdown_meals("2026-W29") == []


def test_a_ledger_week_has_none_because_its_file_is_a_mirror(tmp_db, tmp_vault):
    _write_plan(tmp_vault, "2026-W29", LEGACY_W29)
    sl.create_cook(recipe="Chili", week="2026-W29", servings_produced=4.0,
                   date="2026-07-14", meal="dinner")
    assert week_view.markdown_meals("2026-W29") == []
