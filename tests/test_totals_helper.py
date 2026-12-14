"""tests/e2e/_totals: the totals rule, stated once, and the reader for rendered days."""
import pytest

from tests.e2e._totals import assert_same_totals, parse_rendered_cells, surface_from_records


def _day(iso, planned=True, **over):
    day = {"date": iso, "planned": planned,
           "totals": {"calories": 1901, "protein": 111, "carbs": 161, "fat": 66} if planned else None,
           "targets": {"calories": 2000, "protein": 150, "carbs": None, "fat": 70},
           "flags": {"protein_low": planned, "calories_over": False},
           "rough": False, "rough_recipes": [], "incomplete": False, "excluded": [],
           "meals_planned": 3 if planned else 0, "meals_total": 4, "text": ""}
    day.update(over)
    return day


SOURCE = {"2026-12-09": _day("2026-12-09"), "2026-12-10": _day("2026-12-10", planned=False)}


def test_a_surface_showing_the_source_passes():
    assert_same_totals(SOURCE, on_surface=surface_from_records(SOURCE))


def test_an_unplanned_day_needs_only_no_totals():
    surface = surface_from_records(SOURCE)
    surface["2026-12-10"] = {"totals": None}
    assert_same_totals(SOURCE, on_surface=surface)


@pytest.mark.parametrize("field,value", [
    ("totals", {"calories": 1902, "protein": 111, "carbs": 161, "fat": 66}),
    ("targets", {"calories": 2000, "protein": 150, "carbs": 0, "fat": 70}),
    ("targets", {"calories": 2000, "protein": 150, "fat": 70}),
    ("flags", {"protein_low": False, "calories_over": False}),
    ("rough", True),
    ("meals_planned", 4),
    ("excluded", ["Total Batch"]),
])
def test_any_difference_fails(field, value):
    surface = surface_from_records(SOURCE)
    surface["2026-12-09"][field] = value
    with pytest.raises(AssertionError, match=field):
        assert_same_totals(SOURCE, on_surface=surface)


def test_a_field_the_surface_does_not_show_fails():
    surface = surface_from_records(SOURCE)
    del surface["2026-12-09"]["rough"]
    with pytest.raises(AssertionError, match="does not show rough"):
        assert_same_totals(SOURCE, on_surface=surface)


def test_missing_or_extra_dates_fail():
    surface = surface_from_records(SOURCE)
    del surface["2026-12-10"]
    with pytest.raises(AssertionError, match="missing dates"):
        assert_same_totals(SOURCE, on_surface=surface)
    surface = surface_from_records(SOURCE)
    surface["2026-12-11"] = {"totals": None}
    with pytest.raises(AssertionError, match="outside the source"):
        assert_same_totals(SOURCE, on_surface=surface)


def test_numbers_on_a_day_the_source_has_nothing_planned_fail():
    surface = surface_from_records(SOURCE)
    surface["2026-12-10"] = {"totals": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}}
    with pytest.raises(AssertionError, match="nothing planned"):
        assert_same_totals(SOURCE, on_surface=surface)


def test_an_empty_plan_cannot_pass():
    empty = {"2026-12-10": _day("2026-12-10", planned=False)}
    with pytest.raises(AssertionError, match="no day is planned"):
        assert_same_totals(empty, on_surface=surface_from_records(empty))


def _cell(**over):
    cell = {"date": "2026-12-09", "text": "...", "unreadable": False, "rough": True,
            "meals": "3 of 4 meals planned", "excluded": ["Total Batch"],
            "lines": [{"macro": m, "num": n, "total": t, "target": g, "flag": f}
                      for m, n, t, g, f in (
                          ("calories", "1901 / 2000", "1901", "2000", None),
                          ("protein", "111 / 150", "111", "150", "low"),
                          ("carbs", "161", "161", None, None),
                          ("fat", "66 / 70", "66", "70", None))]}
    cell.update(over)
    return cell


def test_rendered_cells_read_as_the_surface():
    assert parse_rendered_cells([_cell()]) == {"2026-12-09": {
        "totals": {"calories": 1901, "protein": 111, "carbs": 161, "fat": 66},
        "targets": {"calories": 2000, "protein": 150, "carbs": None, "fat": 70},
        "flags": {"protein_low": True, "calories_over": False},
        "rough": True, "meals_planned": 3, "excluded": ["Total Batch"]}}


def test_no_meals_note_means_four_and_a_dash_means_unplanned():
    got = parse_rendered_cells([_cell(meals=None),
                                _cell(date="2026-12-10", lines=[], text="—")])
    assert got["2026-12-09"]["meals_planned"] == 4
    assert got["2026-12-10"] == {"totals": None}


def test_an_attribute_disagreeing_with_the_visible_number_fails():
    cell = _cell()
    cell["lines"][0]["total"] = "1900"
    with pytest.raises(AssertionError, match="data-total"):
        parse_rendered_cells([cell])


def test_an_unreadable_cell_fails():
    with pytest.raises(AssertionError, match="could not read"):
        parse_rendered_cells([_cell(lines=[], unreadable=True, text="couldn’t read")])
