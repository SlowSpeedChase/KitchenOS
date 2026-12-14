"""Day totals on a week that is part markdown, part ledger (lib/day_summary.for_dates).

The rule under test, per ISO week:
- the week has cooks of its own (``cooks.week``): ledger placements only — its
  markdown file is a generated view and is never read;
- no cooks of its own, plan file exists: every markdown entry PLUS ledger
  servings placed on its dates from other weeks' cooks;
- no cooks, no plan file, placements exist: ledger placements only;
- nothing: not planned.

Fixture recipes (per serving; coverage 0.95 and servings 2 unless stated):
    Beef Bowl     cal 600  p 40  c 50  f 20
    Oatmeal       cal 301  p 21  c 31  f 11   (odd, so half a serving ends in .5)
    Chicken Rice  cal 450  p 30  c 40  f 15
    Stew          cal 500  p 30  c 50  f 15   coverage 0.5  -> rough (counted)
    Batch         cal 500  p 30  c 50  f 15   no servings   -> none  (not counted)
2026-W51 is Mon Dec 14 .. Sun Dec 20 (the cooks live here);
2026-W52 is Mon Dec 21 .. Sun Dec 27 (the markdown week the leftovers land on).
Every expected number below is worked out by hand in the comment beside it.
"""
from datetime import date, timedelta

import pytest

from lib import day_summary as ds
from lib import serving_ledger as sl

W51, W52 = "2026-W51", "2026-W52"
MON = "2026-12-21"
BATCH_WHY = "no serving count — this is the whole batch"


def _recipe(recipes, name, *, cal, protein, carbs, fat, coverage=0.95, servings=2):
    lines = ["---", f'title: "{name}"',
             f"nutrition_calories: {cal}", f"nutrition_protein: {protein}",
             f"nutrition_carbs: {carbs}", f"nutrition_fat: {fat}",
             f"nutrition_coverage: {coverage}"]
    if servings is not None:
        lines.append(f"servings: {servings}")
    lines += ["---", "", f"# {name}", ""]
    (recipes / f"{name}.md").write_text("\n".join(lines))


@pytest.fixture
def vault(tmp_vault, tmp_db):
    recipes = tmp_vault / "Recipes"
    for folder in ("Recipes", "Meal Plans", "Meals"):
        (tmp_vault / folder).mkdir()
    _recipe(recipes, "Beef Bowl", cal=600, protein=40, carbs=50, fat=20)
    _recipe(recipes, "Oatmeal", cal=301, protein=21, carbs=31, fat=11)
    _recipe(recipes, "Chicken Rice", cal=450, protein=30, carbs=40, fat=15)
    _recipe(recipes, "Stew", cal=500, protein=30, carbs=50, fat=15, coverage=0.5)
    _recipe(recipes, "Batch", cal=500, protein=30, carbs=50, fat=15, servings=None)
    return tmp_vault


def _plan(vault, week, days):
    """``days``: {"Monday (Dec 21)": {"breakfast": "[[X]]", ...}, ...}."""
    body = ""
    for heading, slots in days.items():
        body += f"## {heading}\n"
        for slot, content in slots.items():
            body += f"### {slot}\n{content}\n"
        body += "\n"
    (vault / "Meal Plans" / f"{week}.md").write_text(body)


def _w51_cook(recipe, servings=4.0):
    """A cook that belongs to W51 (Mon Dec 14 dinner, one serving eaten there)."""
    return sl.create_cook(recipe=recipe, week=W51, servings_produced=servings,
                          date="2026-12-14", meal="dinner")["id"]


def _leftover(cook_id, iso, meal, count=1.0):
    sl.add_placement(cook_id, "slot", count, date=iso, meal=meal)


def _run(vault, dates):
    return ds.for_dates(dates, vault, vault / "Recipes")["days"]


def _one(vault, iso):
    return _run(vault, [date.fromisoformat(iso)])[iso]


def _totals(day):
    t = day["totals"]
    return (t["calories"], t["protein"], t["carbs"], t["fat"])


def _reproduction(vault):
    """The reviewer's case: W52 markdown has breakfast + dinner on Mon Dec 21; a W51
    Beef Bowl cook has one leftover serving placed on Dec 21 lunch."""
    _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]",
                                           "dinner": "[[Chicken Rice]]"}})
    _leftover(_w51_cook("Beef Bowl"), MON, "lunch")


class TestMarkdownWeekWithForeignLeftovers:
    def test_the_reproduction_counts_both_parts(self, vault):
        _reproduction(vault)
        day = _one(vault, MON)
        # markdown: Oatmeal x1 + Chicken Rice x1 = 301+450 / 21+30 / 31+40 / 11+15
        #         = 751 / 51 / 71 / 26
        # ledger:   Beef Bowl x1 (placed leftover) = 600 / 40 / 50 / 20
        # day:      751+600 / 51+40 / 71+50 / 26+20 = 1351 / 91 / 121 / 46
        assert _totals(day) == (1351, 91, 121, 46)
        # breakfast (md), lunch (placement), dinner (md) = 3 of 4
        assert day["meals_planned"] == 3
        assert "3 of 4 meals planned" in day["text"]
        assert day["planned"] and not day["rough"] and not day["incomplete"]

    def test_the_cooks_own_week_is_unchanged(self, vault):
        _reproduction(vault)
        # W51 has its own cook: ledger only. Mon Dec 14 dinner Beef Bowl x1 = 600 / 40 / 50 / 20
        day = _one(vault, "2026-12-14")
        assert _totals(day) == (600, 40, 50, 20) and day["meals_planned"] == 1

    def test_rounding_happens_once_after_both_parts(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]] x0.5"}})
        _leftover(_w51_cook("Oatmeal"), MON, "snack", 0.5)
        # markdown: Oatmeal x0.5 = 150.5 / 10.5 / 15.5 / 5.5
        # ledger:   Oatmeal x0.5 = 150.5 / 10.5 / 15.5 / 5.5
        # sum = 301 / 21 / 31 / 11 exactly. Rounding each part first would give
        # 151+151 = 302 / 11+11 = 22 / 16+16 = 32 / 6+6 = 12.
        day = _one(vault, MON)
        assert _totals(day) == (301, 21, 31, 11)
        assert day["meals_planned"] == 2                 # breakfast + snack

    def test_a_slot_with_a_markdown_entry_and_a_placement_counts_once(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"lunch": "[[Oatmeal]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        # lunch: Oatmeal x1 (md) + Beef Bowl x1 (placed) = 301+600 / 21+40 / 31+50 / 11+20
        #      = 901 / 61 / 81 / 31; one slot -> 1 of 4 meals planned
        day = _one(vault, MON)
        assert _totals(day) == (901, 61, 81, 31)
        assert day["meals_planned"] == 1
        assert "1 of 4 meals planned" in day["text"]

    def test_labels_combine_and_each_recipe_is_named_once(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]",
                                               "snack": "[[Stew]]",
                                               "dinner": "[[Batch]]"}})
        _leftover(_w51_cook("Stew"), MON, "lunch")       # rough leftover
        _leftover(_w51_cook("Batch"), MON, "lunch")      # uncountable leftover
        # counted: Oatmeal x1 (md) 301/21/31/11 + Stew x1 (md) 500/30/50/15
        #        + Stew x1 (placed) 500/30/50/15 = 1301 / 81 / 131 / 41
        # Batch (md dinner and placed lunch) is left out: named once.
        day = _one(vault, MON)
        assert _totals(day) == (1301, 81, 131, 41)
        assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
        assert day["incomplete"] is True
        assert day["excluded"] == [{"recipe": "Batch", "reason": "servings_unknown",
                                    "why": BATCH_WHY}]
        assert day["meals_planned"] == 4                 # breakfast, lunch, snack, dinner

    def test_a_rough_leftover_on_a_markdown_day_marks_it_rough(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]"}})
        _leftover(_w51_cook("Stew"), MON, "dinner")
        # Oatmeal x1 (md) 301/21/31/11 + Stew x1 (placed, rough) 500/30/50/15
        #   = 801 / 51 / 81 / 26
        day = _one(vault, MON)
        assert _totals(day) == (801, 51, 81, 26)
        assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
        assert day["text"].startswith("~801 kcal")
        assert day["excluded"] == [] and day["meals_planned"] == 2

    def test_a_rendered_leftover_line_is_not_counted_twice(self, vault):
        # write_week_markdown renders a foreign placement as "[[X]] (leftover xN)".
        # That line is the ledger's own rendering, so the ledger part counts it.
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]",
                                               "lunch": "[[Beef Bowl]] (leftover x1)",
                                               "dinner": "[[Chicken Rice]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        # same as the reproduction: 751 (md) + 600 (placed) = 1351 / 91 / 121 / 46
        assert _totals(_one(vault, MON)) == (1351, 91, 121, 46)

    def test_a_day_of_that_week_with_only_a_leftover(self, vault):
        _reproduction(vault)
        _leftover(sl.cooks_for_week(W51)[0]["id"], "2026-12-23", "snack")
        # Wed Dec 23: no markdown entry, Beef Bowl x1 placed = 600 / 40 / 50 / 20
        day = _one(vault, "2026-12-23")
        assert _totals(day) == (600, 40, 50, 20) and day["meals_planned"] == 1


class TestOtherWeekKinds:
    def test_own_cooks_and_a_stale_markdown_file_is_ledger_only(self, vault):
        # W52 has a cook of its own: its markdown file is a view and is never read.
        sl.create_cook(recipe="Chicken Rice", week=W52, servings_produced=2.0,
                       date=MON, meal="dinner")
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]] x5",
                                               "dinner": "[[Chicken Rice]]"}})
        # ledger: Chicken Rice x1 450/30/40/15 + Beef Bowl x1 600/40/50/20
        #       = 1050 / 70 / 90 / 35. Not + Oatmeal x5 (1505) nor a 2nd Chicken Rice.
        day = _one(vault, MON)
        assert _totals(day) == (1050, 70, 90, 35)
        assert day["meals_planned"] == 2                 # lunch + dinner, no breakfast

    def test_placements_only_and_no_file_is_ledger_only(self, vault):
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        assert not (vault / "Meal Plans" / f"{W52}.md").exists()
        day = _one(vault, MON)                           # Beef Bowl x1
        assert _totals(day) == (600, 40, 50, 20) and day["meals_planned"] == 1

    def test_nothing_is_not_planned(self, vault):
        day = _one(vault, MON)
        assert day["planned"] is False and day["totals"] is None

    def test_a_window_spanning_the_mixed_week(self, vault):
        _reproduction(vault)                             # Mon Dec 21: 1351
        # W52 Tue Dec 22: markdown only, Chicken Rice x2 = 900 / 60 / 80 / 30
        (vault / "Meal Plans" / f"{W52}.md").write_text(
            "## Monday (Dec 21)\n### breakfast\n[[Oatmeal]]\n### dinner\n[[Chicken Rice]]\n\n"
            "## Tuesday (Dec 22)\n### dinner\n[[Chicken Rice]] x2\n\n")
        cook = sl.cooks_for_week(W51)[0]["id"]
        _leftover(cook, "2026-12-18", "lunch")           # W51 Fri: Beef Bowl x1 (ledger week)
        dates = [date(2026, 12, 18) + timedelta(days=i) for i in range(7)]   # Fri 18 .. Thu 24
        days = _run(vault, dates)
        assert list(days) == [x.isoformat() for x in dates]
        assert [d["planned"] for d in days.values()] == [
            True, False, False, True, True, False, False]
        assert _totals(days["2026-12-18"]) == (600, 40, 50, 20)
        assert _totals(days["2026-12-21"]) == (1351, 91, 121, 46)
        assert days["2026-12-21"]["meals_planned"] == 3
        assert _totals(days["2026-12-22"]) == (900, 60, 80, 30)
        # The same day alone or in the window is the same record.
        assert _one(vault, MON) == days[MON]


class TestALeftoverStoredTwice:
    """The normal-use state: a leftover chip dropped into a week with no plan file,
    then meals added in the grid. The save rewrote "[[X]] (leftover x1)" as a plain
    "[[X]]", so the serving is both a ledger placement and a markdown line in the
    same date + slot. Identity: a markdown *recipe* entry whose name equals the
    placement's recipe (``cooks.recipe``), same date, same slot. The placement counts."""

    def _week(self, vault, lunch):
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]",
                                               "lunch": lunch,
                                               "dinner": "[[Chicken Rice]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")

    def test_the_leftover_counts_once(self, vault):
        self._week(vault, "[[Beef Bowl]]")
        # Oatmeal 301/21/31/11 + Beef Bowl once (placed) 600/40/50/20
        # + Chicken Rice 450/30/40/15 = 1351 / 91 / 121 / 46 (not 1951: Beef twice)
        day = _one(vault, MON)
        assert _totals(day) == (1351, 91, 121, 46)
        assert day["meals_planned"] == 3

    def test_the_placement_wins_over_a_different_multiplier(self, vault):
        self._week(vault, "[[Beef Bowl]] x2")
        # the placement holds 1 serving: 301 + 600 + 450 = 1351 / 91 / 121 / 46
        # (counting the x2 line instead would give 1951; both would give 2551)
        assert _totals(_one(vault, MON)) == (1351, 91, 121, 46)

    def test_the_same_recipe_in_another_slot_or_day_is_counted(self, vault):
        (vault / "Meal Plans" / f"{W52}.md").write_text(
            "## Monday (Dec 21)\n### breakfast\n[[Beef Bowl]]\n### dinner\n[[Chicken Rice]]\n\n"
            "## Tuesday (Dec 22)\n### lunch\n[[Beef Bowl]]\n\n")
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        days = _run(vault, [date(2026, 12, 21), date(2026, 12, 22)])
        # Mon: Beef (md breakfast) 600/40/50/20 + Beef (placed lunch) 600/40/50/20
        #      + Chicken Rice 450/30/40/15 = 1650 / 110 / 140 / 55, 3 meals
        assert _totals(days[MON]) == (1650, 110, 140, 55)
        assert days[MON]["meals_planned"] == 3
        # Tue: Beef (md lunch) = 600 / 40 / 50 / 20
        assert _totals(days["2026-12-22"]) == (600, 40, 50, 20)

    def test_a_plate_is_not_one_of_its_members(self, vault):
        # A [[Meal: Plate]] entry is the whole plate, not its Beef Bowl member, so a
        # placed Beef Bowl does not cancel it (skipping it would drop Chicken Rice too).
        (vault / "Meals" / "Plate.meal.md").write_text(
            "---\ntype: meal\nname: Plate\nslot: lunch\nsub_recipes:\n"
            '  - recipe: "Beef Bowl"\n    servings: 1\n'
            '  - recipe: "Chicken Rice"\n    servings: 1.5\n---\n')
        _plan(vault, W52, {"Monday (Dec 21)": {"lunch": "[[Meal: Plate]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        # Plate: Beef x1 600/40/50/20 + Chicken Rice x1.5 675/45/60/22.5
        #      = 1275 / 85 / 110 / 42.5; + placed Beef 600/40/50/20
        #      = 1875 / 125 / 160 / 62.5 -> 63 (half up, once)
        day = _one(vault, MON)
        assert _totals(day) == (1875, 125, 160, 63)
        assert day["meals_planned"] == 1

    def test_labels_stay_consistent(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"breakfast": "[[Oatmeal]]",
                                               "lunch": "[[Stew]]\n[[Batch]]"}})
        _leftover(_w51_cook("Stew"), MON, "lunch")
        _leftover(_w51_cook("Batch"), MON, "lunch")
        # Oatmeal 301/21/31/11 + Stew once (placed, rough) 500/30/50/15
        #   = 801 / 51 / 81 / 26; Batch left out, named once
        day = _one(vault, MON)
        assert _totals(day) == (801, 51, 81, 26)
        assert day["rough_recipes"] == ["Stew"] and day["incomplete"] is True
        assert [e["recipe"] for e in day["excluded"]] == ["Batch"]
        assert day["meals_planned"] == 2


class TestRound3:
    def test_a_cook_dated_inside_the_week_makes_it_ledger_only(self, vault):
        # A cook can carry week W51 but date Mon Dec 21 (W52): nothing checks the date
        # falls in the week. Its one serving is moved to Tue Dec 22 lunch, and the
        # generated W52 view writes the cook's anchor "[[Beef Bowl]] x1" on Mon dinner.
        from lib import week_view
        cook = sl.create_cook(recipe="Beef Bowl", week=W51, servings_produced=1.0,
                              date=MON, meal="dinner")
        sl.move_servings(cook["placements"][0]["id"], 1.0, "slot",
                         date="2026-12-22", meal="lunch")
        week_view.write_week_markdown(W52)
        assert "[[Beef Bowl]] x1" in (vault / "Meal Plans" / f"{W52}.md").read_text()
        days = _run(vault, [date(2026, 12, 21), date(2026, 12, 22)])
        # W52 holds a cook (by date): ledger only. Mon: nothing placed -> not planned.
        assert days[MON]["planned"] is False
        # Tue: Beef Bowl x1 placed = 600 / 40 / 50 / 20
        assert _totals(days["2026-12-22"]) == (600, 40, 50, 20)

    def test_one_markdown_line_per_placement(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"lunch": "[[Beef Bowl]]\n[[Beef Bowl]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        # one md line is the placement written back (skipped), the other is a real
        # second serving: md Beef 600/40/50/20 + placed Beef 600/40/50/20
        #   = 1200 / 80 / 100 / 40, 1 meal
        day = _one(vault, MON)
        assert _totals(day) == (1200, 80, 100, 40)
        assert day["meals_planned"] == 1

    def test_the_name_match_ignores_case_and_surrounding_space(self, vault):
        _plan(vault, W52, {"Monday (Dec 21)": {"lunch": "[[beef bowl]]",
                                               "dinner": "[[Chicken Rice]]"}})
        _leftover(_w51_cook("Beef Bowl"), MON, "lunch")
        # [[beef bowl]] is the placed Beef Bowl: 600/40/50/20 once
        #   + Chicken Rice 450/30/40/15 = 1050 / 70 / 90 / 35 (not 1650)
        day = _one(vault, MON)
        assert _totals(day) == (1050, 70, 90, 35)
        assert day["excluded"] == [] and day["meals_planned"] == 2
