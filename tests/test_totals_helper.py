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
        "rough": True, "meals_planned": 3, "meals_total": 4,
        "excluded": ["Total Batch"]}}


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


# --- review round 1 -----------------------------------------------------------

def _flagged(macro, flag):
    cell = _cell()
    for line in cell["lines"]:
        if line["macro"] == macro:
            line["flag"] = flag
    return cell


@pytest.mark.parametrize("macro,flag", [
    ("fat", "over"), ("fat", "low"), ("carbs", "low"), ("calories", "low"),
    ("protein", "over"), ("protein", "LOW!"), ("calories", "over!"),
])
def test_a_flag_on_a_line_where_it_does_not_belong_fails(macro, flag):
    with pytest.raises(AssertionError, match="flag"):
        parse_rendered_cells([_flagged(macro, flag)])


def test_an_over_flag_reads_as_calories_over():
    cell = _flagged("calories", "over")
    cell["lines"][1]["flag"] = None
    got = parse_rendered_cells([cell])["2026-12-09"]["flags"]
    assert got == {"protein_low": False, "calories_over": True}


def test_calories_over_in_the_source_is_compared():
    src = {"2026-12-09": _day("2026-12-09", flags={"protein_low": True, "calories_over": True})}
    assert_same_totals(src, on_surface=surface_from_records(src))
    surface = surface_from_records(src)
    surface["2026-12-09"]["flags"] = {"protein_low": True, "calories_over": False}
    with pytest.raises(AssertionError, match="flags"):
        assert_same_totals(src, on_surface=surface)


def test_a_page_flag_the_source_does_not_have_fails_the_comparison():
    cell = _flagged("calories", "over")
    with pytest.raises(AssertionError, match="flags"):
        assert_same_totals(SOURCE, on_surface=parse_rendered_cells([cell]) | {
            "2026-12-10": {"totals": None}})


def test_a_cell_without_a_rough_mark_reads_rough_false():
    assert parse_rendered_cells([_cell(rough=False)])["2026-12-09"]["rough"] is False


def test_a_date_rendered_twice_fails():
    with pytest.raises(AssertionError, match="twice"):
        parse_rendered_cells([_cell(), _cell()])


def test_a_macro_rendered_twice_in_a_cell_fails():
    cell = _cell()
    cell["lines"].append(dict(cell["lines"][3]))
    with pytest.raises(AssertionError, match="twice"):
        parse_rendered_cells([cell])


def test_a_data_target_disagreeing_with_the_visible_target_fails():
    cell = _cell()
    cell["lines"][0]["target"] = "2100"
    with pytest.raises(AssertionError, match="data-target"):
        parse_rendered_cells([cell])


def test_a_missing_data_target_fails():
    cell = _cell()
    cell["lines"][0]["target"] = None
    with pytest.raises(AssertionError, match="data-target"):
        parse_rendered_cells([cell])


def test_a_data_target_with_no_visible_target_fails():
    cell = _cell()
    cell["lines"][2]["target"] = "100"
    with pytest.raises(AssertionError, match="data-target"):
        parse_rendered_cells([cell])


@pytest.mark.parametrize("note", ["3 meals planned", "about 3 of 4 meals", "3 of 4 meals planned!", ""])
def test_a_meals_note_that_does_not_parse_fails(note):
    with pytest.raises(AssertionError, match="meals"):
        parse_rendered_cells([_cell(meals=note)])


def test_the_meals_total_is_checked_against_the_source():
    surface = parse_rendered_cells([_cell(meals="3 of 5 meals planned", rough=False)]) | {
        "2026-12-10": {"totals": None}}
    with pytest.raises(AssertionError, match="meals_total"):
        assert_same_totals(SOURCE, on_surface=surface)


def test_a_rendered_cell_passes_against_its_source():
    surface = parse_rendered_cells([_cell(), _cell(date="2026-12-10", lines=[], text="—")])
    assert_same_totals(SOURCE | {"2026-12-09": _day("2026-12-09", rough=True,
                                                    excluded=[{"recipe": "Total Batch"}])},
                       on_surface=surface)


@pytest.mark.parametrize("field,key,value", [
    ("totals", "protein", 112), ("totals", "carbs", 160), ("totals", "fat", 67),
    ("targets", "calories", 2100), ("targets", "protein", 151), ("targets", "carbs", 200),
    ("targets", "fat", None),
    ("flags", "protein_low", False), ("flags", "calories_over", True),
])
def test_a_change_to_any_single_key_fails(field, key, value):
    surface = surface_from_records(SOURCE)
    surface["2026-12-09"][field][key] = value
    with pytest.raises(AssertionError, match=field):
        assert_same_totals(SOURCE, on_surface=surface)
