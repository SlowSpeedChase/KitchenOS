"""scripts/estimate_report.py is read-only and counts labels correctly."""

from lib import serving_ledger as sl
from scripts import estimate_report

FM = ("---\ntitle: {n}\nservings: {s}\nnutrition_calories: 500\nnutrition_protein: 30\n"
      "nutrition_carbs: 40\nnutrition_fat: 20\nnutrition_coverage: {c}\n---\n\n# {n}\n")


def test_report_counts_labels_and_planned_days_without_writing(tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    for name, servings, cov in (("Solid", 4, 0.95), ("Rough", 4, 0.4), ("Batch", "", 0.95)):
        (recipes / f"{name}.md").write_text(FM.format(n=name, s=servings, c=cov))
    before = {p.name: p.read_text() for p in recipes.glob("*.md")}
    for name, date in (("Solid", "2026-07-07"), ("Rough", "2026-07-08"), ("Batch", "2026-07-09")):
        sl.create_cook(recipe=name, week="2026-W28", scale=1.0, servings_produced=2.0,
                       date=date, meal="dinner")

    out = estimate_report.report(recipes, "2026-07-01", False, out=lambda s: None)

    assert out["labels"] == {"solid": 1, "rough": 1, "none": 1}
    assert out["placed"] == {"solid": 1, "rough": 1, "none": 1}
    assert (out["days"], out["days_with_number"]) == (3, 2)
    assert {p.name: p.read_text() for p in recipes.glob("*.md")} == before
