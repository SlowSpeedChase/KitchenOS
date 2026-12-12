"""The living list merge: tick rules 1-5 for Shopping Lists/Next 7 Days.md.

Every test that writes the note goes through ``save`` below, which asserts the
parser reports no issue and that no row carries the weekly conflict marker.
"""

from datetime import date, timedelta

import pytest

from lib import paths
from lib.apple_integration.models import RevisionConflict

TODAY = date(2026, 12, 11)
TOMORROW = TODAY + timedelta(days=1)


def line(item, amount, unit, **extra):
    qty = {"amount": amount, "unit": unit}
    return {"item": item, "needed": qty, "to_buy": qty, "status": "buy", **extra}


def flour(amount="2", unit="cup"):
    return line("flour", amount, unit)


@pytest.fixture
def note(tmp_vault, tmp_db):
    return paths.shopping_lists_dir() / "Next 7 Days.md"


def content(note):
    return note.read_bytes().decode("utf-8")


def snapshots(note):
    from lib.shopping_note import parse_document

    return parse_document(content(note)).metadata["rows"]


def save(lines, *, today=TODAY, matches=(), fallback=None):
    from lib.living_list import save_living_note
    from lib.shopping_note import parse_document

    doc = save_living_note(list(lines), list(matches), today=today, fallback_items=fallback)
    path = paths.shopping_lists_dir() / "Next 7 Days.md"
    reparsed = parse_document(path.read_bytes().decode("utf-8"))
    assert reparsed.issues == {}
    assert doc.issues == {}
    for snap in reparsed.metadata["rows"].values():
        assert "conflict" not in snap
    return doc


def tick(note, row_id, completed=True):
    from lib.shopping_note import set_completed

    note.write_bytes(set_completed(content(note), row_id, completed).encode("utf-8"))


def gen(doc, item="flour"):
    rows = [r for r in doc.rows if r.kind == "gen" and item in r.text]
    assert len(rows) == 1, doc.rows
    return rows[0]


def texts(doc):
    return [(r.text, r.completed) for r in doc.rows]


# --- Table 1: generated rows -------------------------------------------------


def test_no_prior_row_becomes_new_unticked_row_with_full_amount(note):
    doc = save([flour("2")])
    row = gen(doc)
    assert (row.text, row.completed) == ("2 cups flour", False)
    snap = snapshots(note)[row.id]
    assert snap["amount"] == {"value": pytest.approx(96, rel=1e-3), "unit": "tsp"}
    assert "bought" not in snap and not snap.get("reopened")


def test_unticked_row_shows_full_new_amount(note):
    save([flour("2")])
    doc = save([flour("3")])
    row = gen(doc)
    assert (row.text, row.completed) == ("3 cups flour", False)
    assert snapshots(note)[row.id]["amount"]["value"] == pytest.approx(144, rel=1e-3)


def test_rule1_ticked_row_needed_for_less_stays_ticked_with_full_new_amount(note):
    row = gen(save([flour("3")]))
    tick(note, row.id)
    after = gen(save([flour("2")]))
    assert (after.text, after.completed) == ("2 cups flour", True)
    snap = snapshots(note)[row.id]
    assert snap["bought"]["value"] == pytest.approx(144, rel=1e-3)
    assert snap["amount"]["value"] == pytest.approx(96, rel=1e-3)
    assert not snap.get("reopened")


def test_rule1_ticked_row_needed_for_same_amount_stays_ticked(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2")]))
    assert (after.text, after.completed) == ("2 cups flour", True)


def test_rule2_ticked_row_that_grew_comes_back_unticked_with_extra_and_already_bought(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("3")]))
    assert after.completed is False
    assert after.text == "1 cup flour (extra; 2 cups flour already bought)"
    snap = snapshots(note)[row.id]
    assert snap["reopened"] is True
    assert snap["bought"]["value"] == pytest.approx(96, rel=1e-3)
    assert snap["amount"]["value"] == pytest.approx(144, rel=1e-3)


def test_rule2_uncomputable_amount_with_unchanged_text_stays_ticked(note):
    # A no_amount row is the natural uncomputable case.
    salt = gen(save([line("salt", "", "")]), "salt")
    tick(note, salt.id)
    again = gen(save([line("salt", "", "")]), "salt")
    assert (again.text, again.completed) == ("salt", True)
    # As is a count bucket whose unit changed back and forth to the same text.
    garlic = gen(save([line("garlic", "2", "cloves")]), "garlic")
    tick(note, garlic.id)
    same = gen(save([line("garlic", "2", "cloves")]), "garlic")
    assert (same.text, same.completed) == ("2 cloves garlic", True)


def test_rule2_fallback_uncomputable_and_changed_text_comes_back_unticked_with_ticked_earlier_note(note):
    row = gen(save([line("garlic", "2", "cloves")]), "garlic")
    tick(note, row.id)
    # Same count bucket, different count unit: no honest subtraction exists.
    after = gen(save([line("garlic", "1", "head")]), "garlic")
    assert after.id == row.id
    assert after.completed is False
    assert after.text == "1 head garlic (ticked earlier for 2 cloves garlic)"
    assert snapshots(note)[row.id]["reopened"] is True


def test_reopened_row_whose_need_falls_to_the_bought_amount_is_ticked_again(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    after = gen(save([flour("2")]))
    assert (after.text, after.completed) == ("2 cups flour", True)
    assert not snapshots(note)[row.id].get("reopened")


def test_reopened_row_still_short_recomputes_extra_from_bought(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    after = gen(save([flour("5")]))
    assert after.completed is False
    assert after.text == "3 cups flour (extra; 2 cups flour already bought)"
    assert snapshots(note)[row.id]["bought"]["value"] == pytest.approx(96, rel=1e-3)


def test_reopened_fallback_row_is_ticked_again_when_text_returns_to_what_was_bought(note):
    row = gen(save([line("garlic", "2", "cloves")]), "garlic")
    tick(note, row.id)
    save([line("garlic", "1", "head")])
    after = gen(save([line("garlic", "2", "cloves")]), "garlic")
    assert (after.text, after.completed) == ("2 cloves garlic", True)


# --- Table 2: rows no longer generated ---------------------------------------


def test_unticked_generated_row_no_longer_needed_is_removed_same_day_and_after_roll(note):
    save([flour("2"), line("rice", "1", "cup")])
    assert [r.text for r in save([line("rice", "1", "cup")]).rows] == ["1 cup rice"]
    save([flour("2"), line("rice", "1", "cup")], today=TOMORROW)
    assert [r.text for r in save([line("rice", "1", "cup")], today=TOMORROW).rows] == [
        "1 cup rice"
    ]


def test_rule3_ticked_row_no_longer_needed_stays_ticked_until_the_day_rolls(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    same_day = save([])
    assert texts(same_day) == [("2 cups flour", True)]
    assert save([], today=TOMORROW).rows == []


def test_rule4_unticked_manual_row_is_kept_same_day_and_after_roll(note):
    from lib.shopping_note import add_manual_item

    save([])
    add_manual_item("rolling", "foil")
    assert texts(save([])) == [("foil", False)]
    assert texts(save([], today=TOMORROW)) == [("foil", False)]


def test_rule4_ticked_manual_row_is_kept_same_day_and_removed_at_roll(note):
    from lib.shopping_note import add_manual_item

    save([])
    row = add_manual_item("rolling", "foil")
    tick(note, row.id)
    assert texts(save([])) == [("foil", True)]
    assert save([], today=TOMORROW).rows == []


def test_rule5_fallback_rows_follow_reconcile_fallbacks_same_day_and_after_roll(note):
    wanted = [{"key": "milk", "text": "0.5 gal milk"}]
    row = next(r for r in save([], fallback=wanted).rows if r.tag == "fallback")
    assert row.text == "0.5 gal milk"
    # Unticked: refreshed to the current shortfall, then dropped once at par.
    refreshed = save([], fallback=[{"key": "milk", "text": "1 gal milk"}])
    assert texts(refreshed) == [("1 gal milk", False)]
    assert save([], fallback=[], today=TOMORROW).rows == []


def test_rule5_ticked_fallback_row_survives_a_day_roll(note):
    wanted = [{"key": "milk", "text": "0.5 gal milk"}]
    row = save([], fallback=wanted).rows[0]
    tick(note, row.id)
    rolled = save([], fallback=wanted, today=TOMORROW)
    assert texts(rolled) == [("0.5 gal milk", True)]
    assert rolled.rows[0].tag == "fallback"


def test_rule5_fallback_items_none_leaves_fallback_rows_alone(note):
    save([], fallback=[{"key": "milk", "text": "0.5 gal milk"}])
    assert texts(save([], fallback=None, today=TOMORROW)) == [("0.5 gal milk", False)]


def test_ticked_row_that_returns_after_removal_starts_new_and_unticked(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([], today=TOMORROW)
    back = gen(save([flour("2")], today=TOMORROW))
    assert back.id == row.id
    assert back.completed is False
    assert "bought" not in snapshots(note)[row.id]


# --- Extra cases -------------------------------------------------------------


def test_rule2_then_retick_then_growth_counts_the_reticked_total_as_bought(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    tick(note, row.id)  # bought the extra cup: 3 cups in all
    snap = snapshots(note)[row.id]
    assert snap["reopened"] is True and snap["bought"] and snap["amount"]
    after = gen(save([flour("4")]))
    assert after.completed is False
    assert after.text == "1 cup flour (extra; 3 cups flour already bought)"
    assert snapshots(note)[row.id]["bought"]["value"] == pytest.approx(144, rel=1e-3)


def test_retick_then_no_growth_stays_ticked_and_clears_reopened(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    tick(note, row.id)
    after = gen(save([flour("3")]))
    assert (after.text, after.completed) == ("3 cups flour", True)
    assert not snapshots(note)[row.id].get("reopened")


def test_amount_shrinks_then_grows_back_to_bought_amount_stays_ticked(note):
    row = gen(save([flour("3")]))
    tick(note, row.id)
    save([flour("1")])
    after = gen(save([flour("3")]))
    assert (after.text, after.completed) == ("3 cups flour", True)
    grown = gen(save([flour("4")]))
    assert grown.text == "1 cup flour (extra; 3 cups flour already bought)"


def test_unit_change_within_bucket_cups_to_tablespoons_compares_in_base_unit(note):
    row = gen(save([flour("2", "cup")]))
    tick(note, row.id)
    same = gen(save([flour("32", "tbsp")]))
    assert (same.text, same.completed) == ("32 tbsp flour", True)
    more = gen(save([flour("34", "tbsp")]))
    assert more.completed is False
    assert more.text == "2 tbsp flour (extra; 2 cups flour already bought)"


def test_small_extra_is_shown_in_a_smaller_unit(note):
    row = gen(save([flour("2", "cup")]))
    tick(note, row.id)
    more = gen(save([flour("2.06", "cup")]))
    # 0.06 cup is about 1 tbsp: say so rather than "0.06 cup".
    assert more.text == "0.96 tbsp flour (extra; 2 cups flour already bought)"


def test_tolerance_conversion_noise_does_not_reopen_a_tick(note):
    from lib import living_list

    row = gen(save([flour("2")]))
    tick(note, row.id)
    inside = 2 * (1 + living_list.TOLERANCE / 2)
    after = gen(save([flour(repr(inside))]))
    assert after.completed is True


def test_tolerance_a_growth_just_beyond_it_reopens_the_tick(note):
    from lib import living_list

    row = gen(save([flour("2")]))
    tick(note, row.id)
    outside = 2 * (1 + living_list.TOLERANCE * 3)
    after = gen(save([flour(repr(outside))]))
    assert after.completed is False
    assert "already bought" in after.text


def test_no_amount_row_has_no_amount_and_survives_a_rebuild(note):
    row = gen(save([line("salt", "", "")]), "salt")
    assert row.text == "salt"
    assert snapshots(note)[row.id]["amount"] is None
    tick(note, row.id)
    assert gen(save([line("salt", "", "")]), "salt").completed is True


def test_other_unit_bucket_compares_numerically(note):
    row = gen(save([line("tortillas", "8", "")]), "tortillas")
    tick(note, row.id)
    assert gen(save([line("tortillas", "6", "")]), "tortillas").completed is True
    grown = gen(save([line("tortillas", "10", "")]), "tortillas")
    assert grown.completed is False
    assert grown.text == "2 tortillas (extra; 8 tortillas already bought)"


def test_two_rebuilds_on_the_same_day_are_byte_identical(note):
    from lib.shopping_note import add_manual_item

    row = gen(save([flour("2"), line("salt", "", "")]))
    tick(note, row.id)
    add_manual_item("rolling", "foil")
    save([flour("3"), line("salt", "", "")])
    first = note.read_bytes()
    save([flour("3"), line("salt", "", "")])
    assert note.read_bytes() == first


def test_day_roll_with_nothing_changed_removes_exactly_rule3_and_rule4_rows(note):
    from lib.shopping_note import add_manual_item

    lines = [flour("2"), line("rice", "1", "cup")]
    doc = save(lines + [line("eggs", "6", "")])
    tick(note, gen(doc, "rice").id)  # ticked and still needed: stays
    tick(note, gen(doc, "eggs").id)
    save(lines)  # eggs no longer needed: rule 3 keeps it today
    kept = add_manual_item("rolling", "foil")
    gone = add_manual_item("rolling", "candles")
    tick(note, gone.id)
    before = {r.text for r in save(lines).rows}
    after = save(lines, today=TOMORROW)
    assert before - {r.text for r in after.rows} == {"6 eggs", "candles"}
    assert kept.id in {r.id for r in after.rows}


def test_hand_edited_row_becomes_manual_with_tick_kept(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    note.write_text(content(note).replace("2 cups flour", "2 cups rye flour"))
    doc = save([flour("2")])
    manual = [r for r in doc.rows if r.kind == "manual"]
    assert [(r.text, r.completed) for r in manual] == [("2 cups rye flour", True)]
    fresh = gen(doc)
    assert (fresh.text, fresh.completed) == ("2 cups flour", False)


def test_hand_edited_amount_becomes_manual_and_never_locks_the_row(note):
    row = gen(save([flour("2")]))
    note.write_text(content(note).replace("2 cups flour", "5 cups flour"))
    doc = save([flour("2")])
    assert ("5 cups flour", False) in texts(doc)
    assert gen(doc, "2 cups").text == "2 cups flour"


def test_concurrent_tick_between_read_and_write_is_not_lost(note, monkeypatch):
    from lib import living_list, note_mutation

    row = gen(save([flour("2")]))
    real = note_mutation.mutate_note
    calls = []

    def racing(path, expected_hash, transform, operation_id):
        if not calls:
            tick(note, row.id)  # lands after the merge read the note
        calls.append(operation_id)
        return real(path, expected_hash, transform, operation_id)

    monkeypatch.setattr(living_list, "mutate_note", racing)
    after = gen(save([flour("2")]))
    assert len(calls) == 2
    assert after.completed is True


def test_a_second_conflict_is_raised_not_swallowed(note, monkeypatch):
    from lib import living_list

    save([flour("2")])

    def always(*args):
        raise RevisionConflict("busy")

    monkeypatch.setattr(living_list, "mutate_note", always)
    with pytest.raises(RevisionConflict):
        save([flour("3")])


def test_window_start_is_written_and_read_back(note):
    from lib.living_list import living_meta

    doc = save([flour("2")])
    assert living_meta(doc) == {"window_start": "2026-12-11"}
    assert living_meta(save([], today=TOMORROW)) == {"window_start": "2026-12-12"}


def test_empty_generated_lines_is_a_valid_build(note):
    doc = save([])
    assert doc.rows == []
    assert "## Need to purchase" in content(note)


def test_header_names_the_window_with_no_meal_plan_link_or_reminders_button(note):
    match = line("milk", "1", "cup", matched_inventory={"item": "milk", "amount": 2, "unit": "cup"},
                 status="credited")
    save([flour("2")], matches=[match])
    text = content(note)
    assert text.startswith("# Shopping List - Next 7 days (Dec 11 - Dec 17, 2026)\n")
    assert "Meal Plan" not in text and "send-to-reminders" not in text
    assert "## Inventory matches — verify" in text
    assert "\n- 1 cup milk → milk" in text


def test_inventory_matched_line_is_not_a_purchase_row(note):
    match = line("milk", "1", "cup", matched_inventory={"item": "milk", "amount": 2, "unit": "cup"},
                 status="credited")
    doc = save([flour("2"), match], matches=[match])
    assert [r.text for r in doc.rows] == ["2 cups flour"]


# --- The other writers keep the new keys ---------------------------------------


def test_tick_on_reopened_row_keeps_reopened_bought_and_amount(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    before = snapshots(note)[row.id]
    tick(note, row.id)
    assert snapshots(note)[row.id] == before


def test_add_manual_item_keeps_window_start_and_snapshot_keys(note):
    from lib.living_list import living_meta
    from lib.shopping_note import add_manual_item, read_shopping_note

    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    before = snapshots(note)[row.id]
    add_manual_item("rolling", "foil")
    assert snapshots(note)[row.id] == before
    assert living_meta(read_shopping_note("rolling")) == {"window_start": "2026-12-11"}


def test_add_manual_item_creates_a_missing_living_note_without_claiming_a_rebuild(note):
    from lib.living_list import living_meta
    from lib.shopping_note import add_manual_item, parse_document, read_shopping_note

    row = add_manual_item("rolling", "foil")
    assert (row.kind, row.text, row.completed) == ("manual", "foil", False)
    doc = read_shopping_note("rolling")
    assert living_meta(doc) == {"window_start": None}
    assert parse_document(content(note)).issues == {}
    assert content(note).startswith("# Shopping List - Next 7 days")
    # The first real rebuild keeps it.
    assert ("foil", False) in texts(save([flour("2")]))


def test_weekly_save_refuses_the_living_list(note):
    from lib.shopping_note import save_shopping_note

    with pytest.raises(ValueError):
        save_shopping_note("rolling", [flour("2")], [])


def test_weekly_render_keeps_top_level_metadata_and_snapshot_keys(tmp_vault, tmp_db):
    from lib.shopping_note import _encode, _METADATA, parse_document, save_shopping_note

    week = "2026-W50"
    save_shopping_note(week, [flour("2")], [])
    path = paths.shopping_lists_dir() / f"{week}.md"
    text = path.read_text()
    meta = parse_document(text).metadata
    row_id = next(iter(meta["rows"]))
    meta["rows"][row_id]["amount"] = {"value": 96.0, "unit": "tsp"}
    meta["window_start"] = "2026-12-07"
    path.write_text(_METADATA.sub(f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text))
    save_shopping_note(week, [flour("2")], [])
    after = parse_document(path.read_text()).metadata
    assert after["window_start"] == "2026-12-07"
    assert after["rows"][row_id]["amount"] == {"value": 96.0, "unit": "tsp"}


def test_parse_document_keeps_living_metadata(note):
    from lib.shopping_note import parse_document

    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    meta = parse_document(content(note)).metadata
    assert meta["window_start"] == "2026-12-11"
    snap = meta["rows"][row.id]
    assert {"amount", "bought", "reopened"} <= set(snap)
