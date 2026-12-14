"""The one source for a day's macros (lib/day_summary.for_dates), on hand-computed fixtures.

Fixture recipes (per serving; coverage 0.95 and servings 2 unless stated):
    Beef Bowl     cal 600  p 40  c 50  f 20
    Oatmeal       cal 301  p 21  c 31  f 11   (odd, so half a serving ends in .5)
    Chicken Rice  cal 450  p 30  c 40  f 15
    Stew          cal 500  p 30  c 50  f 15   coverage 0.5  -> rough (counted)
    Batch         cal 500  p 30  c 50  f 15   no servings   -> none  (not counted)
2026-W50 is Mon Dec 7 .. Sun Dec 13 (ledger-owned below);
2026-W51 is Mon Dec 14 .. Sun Dec 20 (markdown-owned below).
"""
import logging
import os
from datetime import date, timedelta

import pytest

from lib import day_summary as ds
from lib import serving_ledger as sl

W50, W51 = "2026-W50", "2026-W51"
NO_TARGETS = {"calories": None, "protein": None, "carbs": None, "fat": None}
NO_FLAGS = {"protein_low": False, "calories_over": False}
BATCH_WHY = "no serving count — this is the whole batch"


def _recipe(recipes, name, *, cal=600, protein=40, carbs=50, fat=20,
            coverage=0.95, servings=2):
    lines = ["---", f'title: "{name}"']
    if cal is not None:
        lines += [f"nutrition_calories: {cal}", f"nutrition_protein: {protein}",
                  f"nutrition_carbs: {carbs}", f"nutrition_fat: {fat}"]
    if coverage is not None:
        lines.append(f"nutrition_coverage: {coverage}")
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


def _targets(vault, **kw):
    body = "".join(f"{k}: {v}\n" for k, v in kw.items())
    (vault / "My Macros.md").write_text(f"---\n{body}---\n\n# My Macros\n")


def _plan(vault, week, text):
    (vault / "Meal Plans" / f"{week}.md").write_text(text)


def _monday(**slots):
    """A W51 plan with only Monday Dec 14 filled: slot name -> markdown lines."""
    body = "## Monday (Dec 14)\n"
    for slot, content in slots.items():
        body += f"### {slot}\n{content}\n"
    return body


def _run(vault, dates):
    return ds.for_dates(dates, vault, vault / "Recipes")


def _one(vault, iso):
    return _run(vault, [d(iso)])["days"][iso]


def _totals(day):
    t = day["totals"]
    return (t["calories"], t["protein"], t["carbs"], t["fat"])


def d(s):
    return date.fromisoformat(s)


def _ledger_week(vault):
    sl.create_cook(recipe="Beef Bowl", week=W50, servings_produced=4.0,
                   date="2026-12-07", meal="dinner")           # id 1, Mon dinner x1
    sl.create_cook(recipe="Oatmeal", week=W50, servings_produced=2.0,
                   date="2026-12-07", meal="breakfast")         # id 2, Mon breakfast x1
    sl.add_placement(1, "slot", 2.0, date="2026-12-09", meal="lunch")   # leftover, Wed x2
    sl.add_placement(2, "slot", 0.5, date="2026-12-08", meal="snack")   # Tue x0.5


_MD_WEEK = (
    "## Monday (Dec 14)\n\n### breakfast\n[[Oatmeal]]\n[[Chicken Rice]]\n\n"
    "## Tuesday (Dec 15)\n\n### dinner\n[[Beef Bowl]] x2\n\n"
    "## Wednesday (Dec 16)\n\n### dinner\n[[Meal: Plate]] x2\n\n")


def _markdown_week(vault):
    (vault / "Meals" / "Plate.meal.md").write_text(
        "---\ntype: meal\nname: Plate\nslot: dinner\nsub_recipes:\n"
        '  - recipe: "Beef Bowl"\n    servings: 1\n'
        '  - recipe: "Chicken Rice"\n    servings: 1.5\n---\n')
    _plan(vault, W51, _MD_WEEK)


class TestRounding:
    @pytest.mark.parametrize("v,want", [(0.5, 1), (1.5, 2), (2.5, 3), (10.5, 11),
                                        (10.49, 10), (0.0, 0), (150.5, 151),
                                        (72.5, 73), (0.49999999, 0)])
    def test_half_up(self, v, want):
        assert ds.round_half_up(v) == want

    def test_float_noise_does_not_push_an_exact_half_down(self):
        assert 0.7 * 45 != 31.5                 # 31.499999999999996 as a float
        assert ds.round_half_up(0.7 * 45) == 32

    def test_negative_zero_is_zero(self):
        assert str(ds.round_half_up(-0.0)) == "0"

    def test_not_finite_raises(self):
        with pytest.raises(ValueError):
            ds.round_half_up(float("inf"))


class TestWeekDates:
    def test_monday_first(self):
        assert ds.week_dates("2026-W50") == [d("2026-12-07") + timedelta(days=i) for i in range(7)]

    @pytest.mark.parametrize("bad", ["", "2026W50", "2026-W99", "2026-W00", "26-W50", None])
    def test_bad_week_is_value_error(self, bad):
        with pytest.raises(ValueError):
            ds.week_dates(bad)


class TestLedgerWeek:
    def test_two_cooks_a_leftover_and_half_a_serving(self, vault):
        days = _run(vault, [d("2026-12-07"), d("2026-12-08"), d("2026-12-09")])["days"]
        assert all(day["planned"] is False for day in days.values())   # nothing placed yet
        _ledger_week(vault)
        days = _run(vault, [d("2026-12-07"), d("2026-12-08"), d("2026-12-09")])["days"]
        # Mon: Beef Bowl x1 + Oatmeal x1 = 901 / 61 / 81 / 31, breakfast + dinner
        assert _totals(days["2026-12-07"]) == (901, 61, 81, 31)
        assert days["2026-12-07"]["meals_planned"] == 2
        # Tue: Oatmeal x0.5 = 150.5 / 10.5 / 15.5 / 5.5 -> halves go up
        assert _totals(days["2026-12-08"]) == (151, 11, 16, 6)
        # Wed: leftover Beef Bowl x2 = 1200 / 80 / 100 / 40
        assert _totals(days["2026-12-09"]) == (1200, 80, 100, 40)
        for day in days.values():
            assert day["planned"] and not day["incomplete"] and not day["rough"]

    def test_a_mirror_markdown_file_is_never_read(self, vault):
        _ledger_week(vault)
        _plan(vault, W50, "## Monday (Dec 7)\n\n### dinner\n[[Chicken Rice]] x5\n\n")
        assert _totals(_one(vault, "2026-12-07")) == (901, 61, 81, 31)

    def test_labels_on_a_ledger_day(self, vault):
        sl.create_cook(recipe="Stew", week=W50, servings_produced=2.0,
                       date="2026-12-07", meal="lunch")
        sl.create_cook(recipe="Batch", week=W50, servings_produced=2.0,
                       date="2026-12-07", meal="dinner")
        day = _one(vault, "2026-12-07")
        assert _totals(day) == (500, 30, 50, 15)                 # Stew counted, Batch not
        assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
        assert day["incomplete"] is True
        assert day["excluded"] == [{"recipe": "Batch", "reason": "servings_unknown",
                                    "why": BATCH_WHY}]
        assert day["meals_planned"] == 2                         # an uncounted meal is planned


class TestMarkdownWeek:
    def test_two_entries_xn_and_a_bundle(self, vault):
        _markdown_week(vault)
        days = _run(vault, [d("2026-12-14"), d("2026-12-15"), d("2026-12-16")])["days"]
        # Mon: two entries in one slot, Oatmeal + Chicken Rice = 751 / 51 / 71 / 26
        assert _totals(days["2026-12-14"]) == (751, 51, 71, 26)
        assert days["2026-12-14"]["meals_planned"] == 1
        # Tue: Beef Bowl x2 = 1200 / 80 / 100 / 40
        assert _totals(days["2026-12-15"]) == (1200, 80, 100, 40)
        # Wed: Plate x2 = Beef Bowl x2 + Chicken Rice x3 = 2550 / 170 / 220 / 85
        assert _totals(days["2026-12-16"]) == (2550, 170, 220, 85)

    def test_rounds_once_at_the_end_not_per_entry(self, vault):
        _plan(vault, W51, _monday(breakfast="[[Oatmeal]] x0.5\n[[Oatmeal]] x0.5\n[[Oatmeal]] x0.5"))
        # 1.5 servings: 451.5 / 31.5 / 46.5 / 16.5 -> 452 / 32 / 47 / 17
        # (rounding each half serving first would give 151 x 3 = 453 calories)
        assert _totals(_one(vault, "2026-12-14")) == (452, 32, 47, 17)

    def test_each_label(self, vault):
        _plan(vault, W51, _monday(breakfast="[[Oatmeal]]", lunch="[[Stew]]",
                                  dinner="[[Batch]]\n[[Ghost]]\n[[Batch]]"))
        day = _one(vault, "2026-12-14")
        assert _totals(day) == (801, 51, 81, 26)                 # Oatmeal (solid) + Stew (rough)
        assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
        assert day["incomplete"] is True
        assert day["excluded"] == [
            {"recipe": "Batch", "reason": "servings_unknown", "why": BATCH_WHY},
            {"recipe": "Ghost", "reason": "missing", "why": "recipe not found"}]
        assert day["meals_planned"] == 3

    def test_a_day_with_only_an_uncounted_recipe_is_planned(self, vault):
        _plan(vault, W51, _monday(lunch="[[Batch]]"))
        day = _one(vault, "2026-12-14")
        assert day["planned"] is True and day["incomplete"] is True
        assert day["totals"] == {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}

    def test_bundle_equals_the_plate_card_times_its_servings(self, vault):
        from lib import meal_loader, meal_nutrition
        _recipe(vault / "Recipes", "Trio Base", cal=300, protein=5, carbs=40, fat=10)
        (vault / "Meals" / "Trio.meal.md").write_text(
            "---\ntype: meal\nname: Trio\nslot: dinner\nsub_recipes:\n"
            '  - recipe: "Trio Base"\n    servings: 3\n---\n')
        _plan(vault, W51, _monday(dinner="[[Meal: Trio]] x0.7"))
        card = meal_nutrition.meal_nutrition(
            meal_loader.load_meal("Trio", vault / "Meals"), vault / "Recipes")
        want = {k: ds.round_half_up(card[k] * 0.7) for k in ds.MACROS}
        assert want["protein"] == 11                              # 5 x 3 x 0.7 = 10.5
        assert _one(vault, "2026-12-14")["totals"] == want


class TestAnyDates:
    def test_a_window_across_a_ledger_and_a_markdown_week(self, vault):
        _ledger_week(vault)
        _markdown_week(vault)
        dates = [d("2026-12-09") + timedelta(days=i) for i in range(7)]   # Wed 9 .. Tue 15
        out = _run(vault, dates)
        assert list(out["days"]) == [x.isoformat() for x in dates]
        assert [day["planned"] for day in out["days"].values()] == [
            True, False, False, False, False, True, True]
        assert _totals(out["days"]["2026-12-09"]) == (1200, 80, 100, 40)   # ledger
        assert _totals(out["days"]["2026-12-14"]) == (751, 51, 71, 26)     # markdown

    def test_a_day_alone_or_in_a_week_is_the_same_day(self, vault):
        _markdown_week(vault)
        _targets(vault, calories=2200, protein=160)
        one = _one(vault, "2026-12-16")
        week = _run(vault, ds.week_dates(W51))["days"]["2026-12-16"]
        assert one == week

    def test_the_order_given_is_kept(self, vault):
        assert list(_run(vault, [d("2026-12-16"), d("2026-12-14")])["days"]) == [
            "2026-12-16", "2026-12-14"]

    def test_an_unplanned_day_and_a_week_with_no_plan(self, vault):
        _markdown_week(vault)
        for iso in ("2026-12-17", "2026-12-28"):                  # empty day; W53 has no file
            day = _one(vault, iso)
            assert day["planned"] is False and day["totals"] is None
            assert day["flags"] == NO_FLAGS and day["excluded"] == []
            assert day["meals_planned"] == 0 and day["meals_total"] == 4
            assert day["text"] == "" and "error" not in day


class TestTargets:
    def test_all_set(self, vault):
        _targets(vault, calories=2200, protein=160, carbs=210, fat=70)
        out = _run(vault, [d("2026-12-14")])
        want = {"calories": 2200, "protein": 160, "carbs": 210, "fat": 70}
        assert out["targets"] == want and out["days"]["2026-12-14"]["targets"] == want

    def test_no_file_is_all_none_never_a_default(self, vault):
        assert _run(vault, [d("2026-12-14")])["targets"] == NO_TARGETS

    @pytest.mark.parametrize("unset", ["calories", "protein", "carbs", "fat"])
    def test_each_unset_key_is_none(self, vault, unset):
        full = {"calories": 2200, "protein": 160, "carbs": 210, "fat": 70}
        full.pop(unset)
        _targets(vault, **full)
        got = _run(vault, [d("2026-12-14")])["targets"]
        assert got[unset] is None
        assert all(v is not None for k, v in got.items() if k != unset)


class TestFlags:
    FULL_DAY = dict(breakfast="[[Pro]]", lunch="[[Pro]]", dinner="[[Pro]]")

    @pytest.fixture(autouse=True)
    def _pro(self, vault):
        _recipe(vault / "Recipes", "Pro", cal=300, protein=30, carbs=10, fat=10)
        _recipe(vault / "Recipes", "Big", cal=1100, protein=50, carbs=100, fat=40)

    @pytest.mark.parametrize("target,low", [(101, True), (100, False), (99, False)])
    def test_protein_low_boundary_on_a_full_day(self, vault, target, low):
        _targets(vault, protein=target)
        _plan(vault, W51, _monday(**self.FULL_DAY))
        day = _one(vault, "2026-12-14")
        # 90 g: 90/101 = 89.1% low; 90/100 = 90% exactly is not (strictly below); 90/99 not
        assert day["totals"]["protein"] == 90 and day["flags"]["protein_low"] is low

    @pytest.mark.parametrize("slots", [
        dict(dinner="[[Pro]] x3"),                               # dinner only
        dict(breakfast="[[Pro]]", dinner="[[Pro]] x2"),          # no lunch
        dict(breakfast="[[Pro]]", lunch="[[Pro]]", snack="[[Pro]]"),  # no dinner
    ])
    def test_protein_low_is_withheld_unless_breakfast_lunch_and_dinner_are_planned(self, vault, slots):
        _targets(vault, protein=200)
        _plan(vault, W51, _monday(**slots))
        day = _one(vault, "2026-12-14")
        assert day["totals"]["protein"] == 90                    # far under 0.9 x 200 = 180
        assert day["flags"]["protein_low"] is False

    @pytest.mark.parametrize("target,over", [(999, True), (1000, False), (1001, False)])
    def test_calories_over_boundary_on_any_planned_day(self, vault, target, over):
        _targets(vault, calories=target)
        _plan(vault, W51, _monday(dinner="[[Big]]"))
        day = _one(vault, "2026-12-14")
        # 1100: 1100/999 = 110.1% over; 1100/1000 = 110% exactly is not; 1100/1001 not
        assert day["totals"]["calories"] == 1100 and day["flags"]["calories_over"] is over

    def test_no_target_means_no_flag(self, vault):
        _plan(vault, W51, _monday(breakfast="[[Pro]]", lunch="[[Pro]]", dinner="[[Big]]"))
        assert _one(vault, "2026-12-14")["flags"] == NO_FLAGS

    def test_an_unplanned_day_has_no_flags(self, vault):
        _targets(vault, calories=2200, protein=160)
        assert _one(vault, "2026-12-14")["flags"] == NO_FLAGS

    def test_an_incomplete_day_still_gets_flags(self, vault):
        _targets(vault, protein=100)
        _plan(vault, W51, _monday(breakfast="[[Batch]]", lunch="[[Batch]]", dinner="[[Batch]]"))
        day = _one(vault, "2026-12-14")
        assert day["incomplete"] is True and day["flags"]["protein_low"] is True

    @pytest.mark.parametrize("servings,shown,low", [("1.59", 144, False), ("1.585", 143, True)])
    def test_flags_follow_the_rounded_number_shown(self, vault, servings, shown, low):
        _recipe(vault / "Recipes", "Pro40", cal=800, protein=40, carbs=50, fat=20)
        _targets(vault, protein=160)
        _plan(vault, W51, _monday(breakfast="[[Pro40]]", lunch="[[Pro40]]",
                                  dinner=f"[[Pro40]] x{servings}"))
        day = _one(vault, "2026-12-14")
        # 80 + 63.6 = 143.6 shows 144 (not below 144); 80 + 63.4 = 143.4 shows 143 (below)
        assert day["totals"]["protein"] == shown and day["flags"]["protein_low"] is low


class TestMealsPlannedAndText:
    def test_text_against_targets(self, vault):
        _ledger_week(vault)
        _targets(vault, calories=2200, protein=160)
        assert _one(vault, "2026-12-07")["text"] == (
            "901 / 2200 kcal · 61 / 160 g protein · 81 g carbs · 31 g fat"
            " · no target set: carbs, fat · 2 of 4 meals planned")

    def test_text_names_rough_and_uncounted_recipes_and_the_flags(self, vault):
        _targets(vault, calories=400, protein=150, carbs=40, fat=10)
        _plan(vault, W51, _monday(lunch="[[Stew]]", dinner="[[Batch]]"))
        assert _one(vault, "2026-12-14")["text"] == (
            "~500 / 400 kcal · 30 / 150 g protein · 50 / 40 g carbs · 15 / 10 g fat"
            " · calories over · 2 of 4 meals planned · rough: Stew"
            f" · not counted: Batch ({BATCH_WHY})")

    def test_four_meals_planned_says_nothing_about_meals(self, vault):
        _plan(vault, W51, _monday(breakfast="[[Oatmeal]]", lunch="[[Oatmeal]]",
                                  snack="[[Oatmeal]]", dinner="[[Oatmeal]]"))
        day = _one(vault, "2026-12-14")
        assert day["meals_planned"] == 4 and "meals planned" not in day["text"]


class TestRobustness:
    def test_an_unreadable_week_marks_its_days_and_the_other_week_is_fine(self, vault, caplog):
        _ledger_week(vault)
        (vault / "Meal Plans" / f"{W51}.md").write_bytes(b"\xff\xfe\x00 not utf-8 \x80\x81")
        with caplog.at_level(logging.WARNING):
            out = _run(vault, [d("2026-12-09"), d("2026-12-14"), d("2026-12-15")])
        for iso in ("2026-12-14", "2026-12-15"):
            day = out["days"][iso]
            assert day["planned"] is False and day["error"] == "unreadable"
            assert day["text"] == "couldn't read this day's plan"
        wed = out["days"]["2026-12-09"]
        assert "error" not in wed and _totals(wed) == (1200, 80, 100, 40)
        assert any(r.exc_info for r in caplog.records), "the failure is logged with its traceback"

    def test_a_non_finite_sum_is_unreadable_not_a_raise(self, vault):
        _plan(vault, W51, _monday(breakfast="[[Oatmeal]] x" + "9" * 400))
        assert _one(vault, "2026-12-14")["error"] == "unreadable"

    def test_malformed_servings_is_unreadable_not_a_raise(self, vault):
        _plan(vault, W51, _monday(dinner="[[Oatmeal]] x1.2.3"))
        assert _one(vault, "2026-12-14")["error"] == "unreadable"

    def test_a_bug_in_our_own_code_is_not_hidden(self, vault, monkeypatch):
        _markdown_week(vault)

        def boom(*a, **k):
            raise KeyError("our bug")

        monkeypatch.setattr(ds.serving_ledger, "recipe_macros", boom)
        with pytest.raises(KeyError):
            _run(vault, [d("2026-12-14")])

    def test_reads_only(self, vault):
        _ledger_week(vault)
        _markdown_week(vault)
        _targets(vault, calories=2200)

        def snap():
            return {os.path.join(r, f): os.stat(os.path.join(r, f)).st_mtime_ns
                    for r, _, fs in os.walk(vault) for f in fs}

        before = snap()
        _run(vault, [d("2026-12-07") + timedelta(days=i) for i in range(14)])
        assert snap() == before
