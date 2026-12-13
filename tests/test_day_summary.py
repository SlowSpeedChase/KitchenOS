"""lib/day_summary — what is planned, against the planned slots' target."""

from types import SimpleNamespace

from lib import day_summary as ds

TARGETS = SimpleNamespace(calories=2300, protein=190, carbs=228, fat=70)
SHARES = {"breakfast": 0.25, "lunch": 0.30, "dinner": 0.35, "snack": 0.10}


def _row(**over):
    row = {"calories": 610.0, "protein": 45.0, "carbs": 50.0, "fat": 20.0,
           "incomplete": False, "excluded": [], "rough": [], "slots": ["dinner"]}
    row.update(over)
    return row


def test_a_dinner_only_day_is_compared_to_dinners_share():
    s = ds.day_summary(_row(), TARGETS, SHARES)
    assert s["target"] == {"calories": 805, "protein": 66}      # 35% of the day
    assert s["short"] == {"calories": 195, "protein": 21}
    assert s["unplanned"] == ["breakfast", "lunch", "snack"]
    assert s["text"] == ("610 kcal · 45 g protein · dinner target 805 kcal · 66 g"
                         " — short 195 kcal, 21 g protein"
                         " · not planned: breakfast, lunch, snack")


def test_rough_gets_a_tilde_and_its_reason():
    s = ds.day_summary(_row(rough=[{"recipe": "Salmon Bowl",
                                    "reason": "missing: salmon"}]), TARGETS, SHARES)
    assert s["rough"] is True
    assert s["text"].startswith("~610 kcal · 45 g protein")
    assert "rough: Salmon Bowl (missing: salmon)" in s["text"]


def test_a_recipe_with_no_number_is_named_not_silently_dropped():
    s = ds.day_summary(_row(calories=0.0, protein=0.0, excluded=["Big Batch"],
                            excluded_reasons={"Big Batch": "no serving count"}),
                       TARGETS, SHARES)
    assert ds.headline(s) == ""
    assert s["text"] == ("not counted: Big Batch (no serving count)"
                         " · not planned: breakfast, lunch, snack")


def test_meeting_the_target_says_so_and_a_full_day_lists_nothing_unplanned():
    s = ds.day_summary(_row(calories=2400.0, protein=200.0,
                            slots=["breakfast", "lunch", "snack", "dinner"]),
                       TARGETS, SHARES)
    assert s["target"] == {"calories": 2300, "protein": 190}
    assert s["text"].endswith("— on target") and s["unplanned"] == []


def test_no_targets_and_empty_days_do_not_break():
    s = ds.day_summary(_row(), None, SHARES)
    assert s["target"] is None and s["text"].startswith("610 kcal")
    empty = ds.day_summary(None, TARGETS, SHARES)
    assert empty["text"] == "" and empty["planned"] == []
