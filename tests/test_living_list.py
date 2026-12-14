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


NO_COOKS = {"cooks": {}, "days": {}}


def save(lines, *, today=TODAY, matches=(), fallback=None, dropped=None, dropped_for=None,
         counted=NO_COOKS):
    """``dropped`` stands for what the days that left used: the stored record
    here counts nothing, so the gap-day needs are all of it."""
    from lib.living_list import save_living_note
    from lib.shopping_note import parse_document

    if dropped is not None and dropped_for is None:
        dropped_for = TODAY.isoformat()  # the start the needs were computed for
    doc = save_living_note(list(lines), list(matches), today=today, fallback_items=fallback,
                           counted=counted, dropped_needs=dropped, dropped_for=dropped_for)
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


def test_rule2_uncomputable_no_amount_row_with_unchanged_text_stays_ticked(note):
    salt = gen(save([line("salt", "", "")]), "salt")
    tick(note, salt.id)
    again = gen(save([line("salt", "", "")]), "salt")
    assert (again.text, again.completed) == ("salt", True)
    snap = snapshots(note)[salt.id]
    assert snap["amount"] is None and "bought" not in snap and not snap.get("reopened")


def test_count_bucket_in_the_same_unit_is_computable(note):
    garlic = gen(save([line("garlic", "2", "cloves")]), "garlic")
    tick(note, garlic.id)
    same = gen(save([line("garlic", "2", "cloves")]), "garlic")
    assert (same.text, same.completed) == ("2 cloves garlic", True)
    assert snapshots(note)[garlic.id]["bought"] == {"value": 2.0, "unit": "clove"}
    more = gen(save([line("garlic", "3", "cloves")]), "garlic")
    assert more.text == "1 cloves garlic (extra; 2 cloves garlic already bought)"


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
    rolled = save([], fallback=wanted, today=TOMORROW, dropped={})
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
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2.001")]))
    assert (after.text, after.completed) == ("2.001 cups flour", True)
    snap = snapshots(note)[row.id]
    assert snap["amount"]["value"] == pytest.approx(96.048, rel=1e-4)
    assert snap["bought"]["value"] == pytest.approx(96.0, rel=1e-4)
    assert not snap.get("reopened")


def test_tolerance_a_growth_just_beyond_it_reopens_the_tick(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2.01")]))
    assert after.completed is False
    assert after.text == "0.48 tsp flour (extra; 2 cups flour already bought)"
    snap = snapshots(note)[row.id]
    assert snap["reopened"] is True
    assert snap["amount"]["value"] == pytest.approx(96.48, rel=1e-4)
    assert snap["bought"]["value"] == pytest.approx(96.0, rel=1e-4)


def test_no_amount_row_has_no_amount_and_survives_a_rebuild(note):
    row = gen(save([line("salt", "", "")]), "salt")
    assert row.text == "salt"
    assert snapshots(note)[row.id]["amount"] is None
    tick(note, row.id)
    again = gen(save([line("salt", "", "")]), "salt")
    assert (again.text, again.completed) == ("salt", True)
    snap = snapshots(note)[row.id]
    assert snap["amount"] is None and "bought" not in snap and not snap.get("reopened")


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
    # A real change (an identical rebuild writes nothing, so nothing could race).
    after = gen(save([flour("3")]))
    assert len(calls) == 2
    # The tick that landed mid-rebuild was seen: 2 cups count as bought.
    assert (after.text, after.completed) == (
        "1 cup flour (extra; 2 cups flour already bought)", False)
    snap = snapshots(note)[row.id]
    assert snap["amount"]["value"] == pytest.approx(144.0, rel=1e-4)
    assert snap["bought"]["value"] == pytest.approx(96.0, rel=1e-4)
    assert snap["reopened"] is True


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


# --- Review fixes --------------------------------------------------------------


def test_unticked_row_drops_bought_at_the_next_rebuild(note):
    row = gen(save([flour("3")]))
    tick(note, row.id)
    save([flour("2")])
    assert "bought" in snapshots(note)[row.id]
    # Untick by hand in the file, so the snapshot still carries bought.
    note.write_text(content(note).replace("- [x] 2 cups flour", "- [ ] 2 cups flour"))
    assert "bought" in snapshots(note)[row.id]
    after = gen(save([flour("2")]))
    assert (after.text, after.completed) == ("2 cups flour", False)
    snap = snapshots(note)[row.id]
    assert "bought" not in snap and "bought_text" not in snap


def test_ticked_row_removed_and_readded_same_day_at_same_amount_stays_ticked(note):
    row = gen(save([flour("2"), line("rice", "1", "cup")]))
    tick(note, row.id)
    save([line("rice", "1", "cup")])
    doc = save([flour("2"), line("rice", "1", "cup")])
    assert [r.text for r in doc.rows].count("2 cups flour") == 1
    assert (gen(doc).text, gen(doc).completed) == ("2 cups flour", True)


def test_ticked_row_removed_and_readded_same_day_larger_reopens_with_extra(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([])
    doc = save([flour("3")])
    assert len([r for r in doc.rows if "flour" in r.text]) == 1
    after = gen(doc)
    assert (after.text, after.completed) == (
        "1 cup flour (extra; 2 cups flour already bought)", False)


def test_bucket_change_volume_to_weight_keeps_old_tick_until_roll_and_adds_new_row(note):
    old = gen(save([flour("2")]))
    tick(note, old.id)
    doc = save([flour("250", "g")])
    assert texts(doc) == [("250 g flour", False), ("2 cups flour", True)]
    new = next(r for r in doc.rows if r.text == "250 g flour")
    assert new.id != old.id
    assert texts(save([flour("250", "g")], today=TOMORROW)) == [("250 g flour", False)]


def test_grams_and_kilograms_compare_in_one_weight_bucket(note):
    row = gen(save([flour("500", "g")]))
    tick(note, row.id)
    same = gen(save([flour("0.5", "kg")]))
    assert (same.text, same.completed) == ("0.5 kg flour", True)
    more = gen(save([flour("0.6", "kg")]))
    assert (more.text, more.completed) == (
        "100 g flour (extra; 500 g flour already bought)", False)


# F1: a ticked staple row never blocks the staple's next shortfall.


def test_rule5_ticked_fallback_stays_while_below_par_then_goes_at_par_then_returns(note):
    low = [{"key": "milk", "text": "0.5 gal milk"}]
    row = save([], fallback=low).rows[0]
    tick(note, row.id)
    day2 = save([], fallback=low, today=TOMORROW, dropped={})
    assert texts(day2) == [("0.5 gal milk", True)]
    day3 = save([], fallback=low, today=TOMORROW + timedelta(days=1), dropped={},
                dropped_for=TOMORROW.isoformat())
    assert texts(day3) == [("0.5 gal milk", True)]
    assert day3.rows[0].id == row.id
    at_par = save([], fallback=[], today=TOMORROW + timedelta(days=1))
    assert at_par.rows == []
    again = save([], fallback=low, today=TOMORROW + timedelta(days=1))
    assert texts(again) == [("0.5 gal milk", False)]
    assert again.rows[0].id != row.id


def test_rule5_ticked_fallback_is_untouched_when_pantry_is_unavailable(note):
    row = save([], fallback=[{"key": "milk", "text": "0.5 gal milk"}]).rows[0]
    tick(note, row.id)
    assert texts(save([], fallback=None, today=TOMORROW)) == [("0.5 gal milk", True)]


def test_weekly_reconcile_still_keeps_a_ticked_fallback_back_at_par(tmp_vault, tmp_db):
    from lib.shopping_note import save_shopping_note, set_completed

    week = "2026-W50"
    doc = save_shopping_note(week, [], [], fallback_items=[{"key": "milk", "text": "0.5 gal milk"}])
    path = paths.shopping_lists_dir() / f"{week}.md"
    path.write_text(set_completed(path.read_text(), doc.rows[0].id, True))
    after = save_shopping_note(week, [], [], fallback_items=[])
    assert [(r.text, r.completed) for r in after.rows] == [("0.5 gal milk", True)]


# F2: unticking clears a stale bought amount at the tick itself.


def test_untick_then_retick_between_rebuilds_does_not_keep_a_stale_bought(note):
    row = gen(save([flour("3")]))
    tick(note, row.id)  # ticked by mistake
    save([flour("2")])  # still ticked, bought 3
    tick(note, row.id, False)  # the user unticks...
    snap = snapshots(note)[row.id]
    assert "bought" not in snap and "bought_text" not in snap
    tick(note, row.id)  # ...buys the 2 shown and ticks
    after = gen(save([flour("3")]))
    assert (after.text, after.completed) == (
        "1 cup flour (extra; 2 cups flour already bought)", False)
    snap = snapshots(note)[row.id]
    assert snap["reopened"] is True
    assert snap["bought"]["value"] == pytest.approx(96.0, rel=1e-4)


def test_untick_of_a_reopened_row_keeps_bought(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])
    tick(note, row.id)
    before = snapshots(note)[row.id]
    tick(note, row.id, False)
    assert snapshots(note)[row.id] == before


def test_weekly_set_completed_still_leaves_metadata_alone(tmp_vault, tmp_db):
    from lib.shopping_note import _encode, _METADATA, parse_document, save_shopping_note, set_completed

    week = "2026-W50"
    doc = save_shopping_note(week, [flour("2")], [])
    path = paths.shopping_lists_dir() / f"{week}.md"
    text = path.read_text()
    meta = parse_document(text).metadata
    meta["rows"][doc.rows[0].id]["bought"] = {"value": 1.0, "unit": "tsp"}
    text = _METADATA.sub(f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text)
    ticked = set_completed(text, doc.rows[0].id, True)
    unticked = set_completed(ticked, doc.rows[0].id, False)
    assert unticked == text


# F3: a damaged living note never blocks a rebuild.


def visible_lines(text):
    import re

    out = []
    for raw in text.splitlines():
        m = re.match(r"^\s*[-*+] \[(.)\] (.*)$", raw)
        if m:
            out.append(re.sub(r"\s*<!--.*?(-->|$)", "", m[2]).strip())
    return [t for t in out if t]


def damaged(note, mangle):
    from lib.shopping_note import add_manual_item

    row = gen(save([flour("2"), line("rice", "1", "cup")]))
    tick(note, row.id)
    add_manual_item("rolling", "foil")
    note.write_text(mangle(content(note)))
    return row


def rebuild_survives(note, before_visible):
    first = save([flour("2"), line("rice", "1", "cup")])
    after_text = [r.text for r in first.rows]
    for text in before_visible:
        assert text in after_text, (text, after_text)
    stable = note.read_bytes()
    save([flour("2"), line("rice", "1", "cup")])
    assert note.read_bytes() == stable
    return first


def test_damaged_duplicate_row_line_keeps_first_and_salvages_the_copy(note):
    def mangle(text):
        lines = text.split("\n")
        i = next(i for i, l in enumerate(lines) if "2 cups flour" in l)
        lines.insert(i + 1, lines[i])
        return "\n".join(lines)

    row = damaged(note, mangle)
    visible = visible_lines(content(note))
    doc = rebuild_survives(note, visible)
    assert gen(doc, "2 cups flour").completed is True
    assert gen(doc, "2 cups flour").id == row.id
    assert ("2 cups flour", True) in [(r.text, r.completed) for r in doc.rows if r.kind == "manual"]


def test_damaged_tab_indented_row_becomes_manual_with_its_tick(note):
    damaged(note, lambda t: t.replace("- [x] 2 cups flour", "\t- [x] 2 cups flour"))
    visible = visible_lines(content(note))
    doc = rebuild_survives(note, visible)
    manual = [(r.text, r.completed) for r in doc.rows if r.kind == "manual"]
    assert ("2 cups flour", True) in manual
    assert gen(doc, "2 cups flour").completed is False


def test_damaged_custom_task_status_becomes_unticked_manual_row(note):
    damaged(note, lambda t: t.replace("- [ ] 1 cup rice", "- [/] 1 cup rice"))
    visible = visible_lines(content(note))
    doc = rebuild_survives(note, visible)
    assert ("1 cup rice", False) in [(r.text, r.completed) for r in doc.rows if r.kind == "manual"]


def test_damaged_metadata_comment_deleted_keeps_every_row(note):
    import re

    damaged(note, lambda t: re.sub(r"<!-- kitchenos-shopping-v3:[^ ]+ -->", "", t))
    visible = visible_lines(content(note))
    doc = rebuild_survives(note, visible)
    manual = [(r.text, r.completed) for r in doc.rows if r.kind == "manual"]
    assert ("2 cups flour", True) in manual and ("foil", False) in manual


def test_damaged_metadata_comment_edited_keeps_every_row(note):
    import re

    damaged(note, lambda t: re.sub(r"(kitchenos-shopping-v3:)[^ ]+", r"\1!!garbage!!", t))
    visible = visible_lines(content(note))
    rebuild_survives(note, visible)


def test_damaged_unrecognisable_free_text_is_dropped_and_kept_in_the_journal(note):
    import sqlite3
    import os

    save([flour("2")])
    junk = "this is not a shopping list\nat all <!-- kitchenos-item:nope\n"
    note.write_text(junk)
    doc = save([flour("2")])
    assert gen(doc).text == "2 cups flour"
    # Free text that is not a list item is not a row: it leaves the note...
    assert "this is not a shopping list" not in content(note)
    # ...a line carrying a row marker keeps its words as a manual row...
    assert ("at all", False) in texts(doc)
    # ...and the old content is retrievable from the note journal.
    conn = sqlite3.connect(os.environ["KITCHENOS_DB"])
    befores = [r[0] for r in conn.execute("SELECT before_text FROM apple_file_edits")]
    assert junk in befores
    stable = note.read_bytes()
    save([flour("2")])
    assert note.read_bytes() == stable


def test_damaged_undecodable_bytes_are_set_aside_and_rebuilt(note):
    save([flour("2")])
    raw = b"- [x] caf\xe9 beans\n\xff\xfe\n"
    note.write_bytes(raw)
    doc = save([flour("2")])
    assert gen(doc).text == "2 cups flour"
    assert any(r.kind == "manual" and r.completed and "beans" in r.text for r in doc.rows)
    backups = [p for p in note.parent.iterdir() if p.name.endswith(".undecodable")]
    assert [p.read_bytes() for p in backups] == [raw]


def test_strict_parser_still_refuses_a_damaged_note_that_a_rebuild_repairs(note):
    from lib.shopping_note import parse_document

    damaged(note, lambda t: t.replace("- [ ] 1 cup rice", "- [/] 1 cup rice"))
    with pytest.raises(RevisionConflict):
        parse_document(content(note))
    doc = save([flour("2"), line("rice", "1", "cup")])  # asserts no issue, no conflict
    assert ("1 cup rice", False) in texts(doc)
    assert parse_document(content(note)).issues == {}


# F4: a first manual add racing a first rebuild never wipes the rebuild.


def test_first_manual_add_racing_a_first_rebuild_keeps_the_rebuild(note, monkeypatch):
    from lib import living_list, note_mutation
    from lib.living_list import living_meta
    from lib.shopping_note import add_manual_item, read_shopping_note

    real = note_mutation.mutate_note
    raced = []

    def racing(path, expected_hash, transform, operation_id):
        if not raced:
            raced.append(True)
            save([flour("2")])  # the rebuild lands after the missing-note check
        return real(path, expected_hash, transform, operation_id)

    monkeypatch.setattr(living_list, "mutate_note", racing)
    row = add_manual_item("rolling", "foil")
    monkeypatch.setattr(living_list, "mutate_note", real)
    doc = read_shopping_note("rolling")
    assert [(r.text, r.completed) for r in doc.rows] == [("2 cups flour", False), ("foil", False)]
    assert row.text == "foil"
    assert living_meta(doc) == {"window_start": "2026-12-11"}


# --- Round 2 ----------------------------------------------------------------------
# R1: at a day roll, what the dates that left the window needed is no longer
# counted as bought ("days that left the window were cooked").


def dropped(*lines):
    from lib.living_list import dropped_needs_for_lines

    return dropped_needs_for_lines(list(lines))


def test_day_roll_used_up_purchase_reopens_the_row_for_what_is_still_needed(note):
    # Dec 11 needs 1 cup and Dec 14 needs 1 cup: 2 cups, bought and ticked.
    row = gen(save([flour("2")]))
    tick(note, row.id)
    # Dec 11 is cooked; Dec 18 adds 1 cup: still 2 cups, but only 1 cup is left.
    after = gen(save([flour("2")], today=TOMORROW, dropped=dropped(flour("1"))))
    assert (after.text, after.completed) == (
        "1 cup flour (extra; 1 cup flour already bought)", False)
    snap = snapshots(note)[row.id]
    assert snap["reopened"] is True
    assert snap["bought"]["value"] == pytest.approx(48.0, rel=1e-4)
    assert snap["bought_text"] == "1 cup flour"


def test_day_roll_where_the_dropped_day_needed_everything_starts_a_fresh_row(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("1")], today=TOMORROW, dropped=dropped(flour("2"))))
    assert (after.text, after.completed) == ("1 cup flour", False)
    snap = snapshots(note)[row.id]
    assert "bought" not in snap and "bought_text" not in snap and not snap.get("reopened")


def test_day_roll_where_the_dropped_day_needed_none_of_it_keeps_the_tick(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2")], today=TOMORROW, dropped=dropped(line("rice", "1", "cup"))))
    assert (after.text, after.completed) == ("2 cups flour", True)
    assert snapshots(note)[row.id]["bought"]["value"] == pytest.approx(96.0, rel=1e-4)


def test_day_roll_reduction_that_still_covers_stays_ticked_with_regenerated_bought_text(note):
    row = gen(save([flour("3")]))
    tick(note, row.id)
    after = gen(save([flour("2")], today=TOMORROW, dropped=dropped(flour("1"))))
    assert (after.text, after.completed) == ("2 cups flour", True)
    snap = snapshots(note)[row.id]
    assert snap["bought"]["value"] == pytest.approx(96.0, rel=1e-4)
    assert snap["bought_text"] == "2 cups flour"


def test_day_roll_reduction_applies_once_a_second_rebuild_subtracts_nothing(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("2")], today=TOMORROW, dropped=dropped(flour("1")))
    first = note.read_bytes()
    again = gen(save([flour("2")], today=TOMORROW, dropped=dropped(flour("1"))))
    assert again.text == "1 cup flour (extra; 1 cup flour already bought)"
    assert note.read_bytes() == first


def test_dropped_needs_are_ignored_on_the_same_day(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2")], dropped=dropped(flour("2"))))
    assert (after.text, after.completed) == ("2 cups flour", True)


def test_two_day_jump_subtracts_every_dropped_date(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2")], today=TODAY + timedelta(days=2),
                     dropped=dropped(flour("1.5"))))
    assert (after.text, after.completed) == (
        "1.5 cups flour (extra; 0.5 cup flour already bought)", False)


def test_day_roll_reduces_the_bought_amount_of_a_reopened_row(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])  # reopened: 1 extra, 2 bought
    after = gen(save([flour("3")], today=TOMORROW, dropped=dropped(flour("1"))))
    assert (after.text, after.completed) == (
        "2 cups flour (extra; 1 cup flour already bought)", False)
    assert snapshots(note)[row.id]["bought"]["value"] == pytest.approx(48.0, rel=1e-4)


def test_day_roll_reduction_converts_units_tablespoons_against_cups(note):
    row = gen(save([flour("2", "cup")]))
    tick(note, row.id)
    after = gen(save([flour("2", "cup")], today=TOMORROW, dropped=dropped(flour("16", "tbsp"))))
    assert after.text == "1 cup flour (extra; 1 cup flour already bought)"


def test_day_roll_with_an_uncomputable_dropped_need_reopens_with_ticked_earlier(note):
    salt = gen(save([line("salt", "", "")]), "salt")
    tick(note, salt.id)
    after = gen(save([line("salt", "", "")], today=TOMORROW,
                     dropped=dropped(line("salt", "", ""))), "salt")
    assert (after.text, after.completed) == ("salt (ticked earlier for salt)", False)
    assert snapshots(note)[salt.id]["reopened"] is True
    # A later rebuild the same day does not quietly re-tick it.
    again = gen(save([line("salt", "", "")], today=TOMORROW), "salt")
    assert (again.text, again.completed) == ("salt (ticked earlier for salt)", False)
    # Ticked again by the user, it stays ticked.
    tick(note, salt.id)
    back = gen(save([line("salt", "", "")], today=TOMORROW), "salt")
    assert (back.text, back.completed) == ("salt", True)


def test_day_roll_dropped_need_in_another_count_unit_reopens_with_ticked_earlier(note):
    garlic = gen(save([line("garlic", "4", "cloves")]), "garlic")
    tick(note, garlic.id)
    after = gen(save([line("garlic", "4", "cloves")], today=TOMORROW,
                     dropped=dropped(line("garlic", "1", "head"))), "garlic")
    assert (after.text, after.completed) == (
        "4 cloves garlic (ticked earlier for 4 cloves garlic)", False)


def test_dropped_needs_for_lines_maps_identity_to_base_unit_need():
    from lib.living_list import dropped_needs_for_lines
    from lib.shopping_note import generated_identity

    needs = dropped_needs_for_lines([flour("1"), flour("16", "tbsp"), line("salt", "", "")])
    flour_need = needs[generated_identity(flour("1"))]
    assert flour_need["unit"] == "tsp"
    assert flour_need["value"] == pytest.approx(96.0, rel=1e-4)
    assert needs[generated_identity(line("salt", "", ""))] == {"value": None, "unit": None}


# R2: a damaged marker never jams the list.


def assert_repaired(note, lines):
    from lib.shopping_note import parse_document

    first = save(lines)
    assert parse_document(content(note)).issues == {}
    stable = note.read_bytes()
    save(lines)
    assert note.read_bytes() == stable
    return first


def test_damaged_marker_with_one_dash_missing_is_salvaged_without_the_fragment(note):
    from lib.shopping_note import add_manual_item

    save([flour("2")])
    add_manual_item("rolling", "foil")
    note.write_text(content(note).replace("foil <!--", "foil <!-"))
    doc = assert_repaired(note, [flour("2")])
    assert ("foil", False) in texts(doc)
    assert content(note).count("kitchenos-item:") == len(doc.rows)


def test_row_text_with_a_bare_marker_word_is_salvaged_without_it(note):
    save([flour("2")])
    note.write_text(content(note).replace(
        "## Need to purchase\n", "## Need to purchase\n- [x] call kitchenos-item: support\n"))
    doc = assert_repaired(note, [flour("2")])
    assert ("call support", True) in texts(doc)


@pytest.mark.parametrize("typed, shown", [
    ("- [ ] foil <!-- x", "foil x"),
    ("- [ ] tape --> y", "tape y"),
])
def test_row_text_with_a_lone_comment_delimiter_is_cleaned(note, typed, shown):
    save([flour("2")])
    note.write_text(content(note).replace("## Need to purchase\n", f"## Need to purchase\n{typed}\n"))
    doc = assert_repaired(note, [flour("2")])
    assert (shown, False) in texts(doc)


# R3: a ticked staple row never hides a changed shortfall.


def test_ticked_staple_whose_shortfall_grew_comes_back_unticked(note):
    row = save([], fallback=[{"key": "milk", "text": "1 gal milk"}]).rows[0]
    tick(note, row.id)
    grown = [{"key": "milk", "text": "3 gal milk"}]
    doc = save([], fallback=grown)
    assert texts(doc) == [("3 gal milk (ticked earlier for 1 gal milk)", False)]
    assert doc.rows[0].id == row.id and doc.rows[0].tag == "fallback"
    stable = note.read_bytes()
    save([], fallback=grown)
    assert note.read_bytes() == stable
    tick(note, row.id)
    assert texts(save([], fallback=grown)) == [("3 gal milk", True)]


def test_ticked_staple_whose_shortfall_shrank_also_comes_back_unticked(note):
    row = save([], fallback=[{"key": "milk", "text": "1 gal milk"}]).rows[0]
    tick(note, row.id)
    doc = save([], fallback=[{"key": "milk", "text": "0.5 gal milk"}])
    assert texts(doc) == [("0.5 gal milk (ticked earlier for 1 gal milk)", False)]


def test_ticked_staple_with_an_unchanged_shortfall_stays_ticked(note):
    wanted = [{"key": "milk", "text": "1 gal milk"}]
    row = save([], fallback=wanted).rows[0]
    tick(note, row.id)
    assert texts(save([], fallback=wanted)) == [("1 gal milk", True)]


def test_unticked_staple_note_is_dropped_when_the_shortfall_changes_again(note):
    row = save([], fallback=[{"key": "milk", "text": "1 gal milk"}]).rows[0]
    tick(note, row.id)
    save([], fallback=[{"key": "milk", "text": "3 gal milk"}])
    assert texts(save([], fallback=[{"key": "milk", "text": "2 gal milk"}])) == [
        ("2 gal milk", False)]


# R4: a first manual add's ticked row lives until the real next day.


def test_first_manual_row_ticked_survives_the_first_rebuild_the_same_day(note):
    from lib.shopping_note import add_manual_item

    row = add_manual_item("rolling", "foil")
    tick(note, row.id)
    assert ("foil", True) in texts(save([flour("2")]))
    assert ("foil", True) not in texts(save([flour("2")], today=TOMORROW))


# R5: the undecodable side file never clobbers and never leaves a temp file.


def test_undecodable_side_files_never_clobber_each_other(note):
    save([flour("2")])
    note.write_bytes(b"\xff one\n")
    save([flour("2")])
    note.write_bytes(b"\xff two\n")
    save([flour("2")])
    backups = sorted(p.read_bytes() for p in note.parent.iterdir()
                     if p.name.endswith(".undecodable"))
    assert backups == [b"\xff one\n", b"\xff two\n"]


def test_undecodable_set_aside_cleans_its_temp_file_on_failure(note, monkeypatch):
    from lib import living_list

    save([flour("2")])
    note.write_bytes(b"\xff bad\n")

    def boom(*args):
        raise OSError("disk full")

    monkeypatch.setattr(living_list.os, "replace", boom)
    with pytest.raises(OSError):
        save([flour("2")])
    assert not [p for p in note.parent.iterdir() if p.name.endswith(".tmp")]
    assert note.read_bytes() == b"\xff bad\n"


# --- Round 3: a roll that cannot be accounted for forgets what was bought --------


def all_used():
    from lib.living_list import ALL_USED

    return ALL_USED


def set_window_start(note, value):
    from lib.shopping_note import _METADATA, _decode, _encode

    text = content(note)
    meta = _decode(_METADATA.search(text)[1])
    meta["window_start"] = value
    note.write_text(_METADATA.sub(
        lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text, count=1))


def test_unknown_use_after_a_long_gap_forgets_the_purchase(note):
    nov1 = date(2026, 11, 1)
    row = gen(save([flour("2")], today=nov1))
    tick(note, row.id)
    after = gen(save([flour("2")], today=TODAY, dropped=all_used()))
    assert (after.text, after.completed) == ("2 cups flour", False)
    snap = snapshots(note)[row.id]
    assert "bought" not in snap and not snap.get("reopened")
    stable = note.read_bytes()
    save([flour("2")], today=TODAY, dropped=all_used())
    assert note.read_bytes() == stable


def test_a_rolled_day_with_no_dropped_needs_given_forgets_too(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    after = gen(save([flour("2")], today=TOMORROW))
    assert (after.text, after.completed) == ("2 cups flour", False)


def test_all_used_reopens_an_uncomputable_tick_with_ticked_earlier(note):
    salt = gen(save([line("salt", "", "")]), "salt")
    tick(note, salt.id)
    after = gen(save([line("salt", "", "")], today=TOMORROW, dropped=all_used()), "salt")
    assert (after.text, after.completed) == ("salt (ticked earlier for salt)", False)
    snap = snapshots(note)[salt.id]
    assert snap["used_up"] is True and snap["reopened"] is True


def test_all_used_makes_a_reopened_row_lose_its_bought(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    save([flour("3")])  # reopened, 2 cups bought
    after = gen(save([flour("3")], today=TOMORROW, dropped=all_used()))
    assert (after.text, after.completed) == ("3 cups flour", False)
    snap = snapshots(note)[row.id]
    assert "bought" not in snap and not snap.get("reopened")


def test_all_used_forgets_a_ticked_staple_and_leaves_manual_rows_to_rule_4(note):
    from lib.shopping_note import add_manual_item

    wanted = [{"key": "milk", "text": "1 gal milk"}]
    staple = save([], fallback=wanted).rows[0]
    tick(note, staple.id)
    foil = add_manual_item("rolling", "foil")
    tape = add_manual_item("rolling", "tape")
    tick(note, tape.id)
    doc = save([], fallback=wanted, today=TOMORROW, dropped=all_used())
    # A list not rebuilt for 31+ days must not keep a staple ticked.
    assert texts(doc) == [("1 gal milk", False), ("foil", False)]
    assert foil.id in {r.id for r in doc.rows}


def test_unparseable_window_start_counts_as_rolled_and_forgets(note):
    row = gen(save([flour("2")]))
    tick(note, row.id)
    set_window_start(note, "not-a-date")
    after = gen(save([flour("2")], dropped=all_used()))
    assert (after.text, after.completed) == ("2 cups flour", False)
    assert snapshots(note)[row.id].get("bought") is None


def test_dropped_needs_computed_for_another_window_start_fall_back_to_forgetting(note):
    # Rebuild A rolls Dec 11 -> Dec 12 and subtracts Dec 11's use. Rebuild B
    # computed its needs from the Dec 11 start before A wrote, and lands on
    # Dec 13: under the lock it sees Dec 12, so its needs are not used.
    row = gen(save([flour("4")]))
    tick(note, row.id)
    a = gen(save([flour("4")], today=TOMORROW, dropped=dropped(flour("1"))))
    assert a.text == "1 cup flour (extra; 3 cups flour already bought)"
    b = gen(save([flour("4")], today=TOMORROW + timedelta(days=1),
                 dropped=dropped(flour("2")), dropped_for=TODAY.isoformat()))
    assert (b.text, b.completed) == ("4 cups flour", False)
    assert "bought" not in snapshots(note)[row.id]


def test_dropped_needs_for_the_start_seen_under_the_lock_are_used_once(note):
    row = gen(save([flour("4")]))
    tick(note, row.id)
    gen(save([flour("4")], today=TOMORROW, dropped=dropped(flour("1"))))
    stable = note.read_bytes()
    # The same needs again, still for Dec 11, on the same day: nothing more.
    save([flour("4")], today=TOMORROW, dropped=dropped(flour("1")))
    assert note.read_bytes() == stable


def test_pantry_split_row_reopens_for_its_full_to_buy_never_negative(note):
    split = {"item": "flour", "needed": {"amount": "2", "unit": "cup"},
             "to_buy": {"amount": "1", "unit": "cup"}, "status": "buy"}
    row = gen(save([split]))
    assert row.text == "1 cup flour"
    tick(note, row.id)  # bought the 1 cup to buy
    for used in ("1", "2"):
        after = gen(save([split], today=TOMORROW, dropped=dropped(flour(used))))
        assert (after.text, after.completed) == ("1 cup flour", False)
        assert "bought" not in snapshots(note)[row.id]
        tick(note, row.id)
        set_window_start(note, TODAY.isoformat())


# --- Final batch ---------------------------------------------------------------------
# X1: a ticked staple lives at most 7 days.

MILK = [{"key": "milk", "text": "1 gal milk"}]


def roll_to(day, fallback=MILK):
    """A day-roll rebuild where the dates that left used nothing."""
    return save([], fallback=fallback, today=day, dropped={},
                dropped_for=(day - timedelta(days=1)).isoformat())


def test_ticked_staple_stays_ticked_six_days_and_is_fresh_on_day_seven(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)
    save([], fallback=MILK)  # the rebuild that first sees the tick: day 0
    assert snapshots(note)[row.id]["ticked_on"] == TODAY.isoformat()
    for n in range(1, 7):
        assert texts(roll_to(TODAY + timedelta(days=n))) == [("1 gal milk", True)], n
    fresh = roll_to(TODAY + timedelta(days=7))
    assert texts(fresh) == [("1 gal milk", False)]
    assert "ticked_on" not in snapshots(note)[fresh.rows[0].id]
    stable = note.read_bytes()
    save([], fallback=MILK, today=TODAY + timedelta(days=7))
    assert note.read_bytes() == stable


def test_a_tick_after_a_reopen_restarts_the_staple_clock(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)
    save([], fallback=MILK)
    day3 = TODAY + timedelta(days=3)
    for n in (1, 2):
        roll_to(TODAY + timedelta(days=n))
    grown = [{"key": "milk", "text": "2 gal milk"}]
    assert texts(roll_to(day3, grown)) == [("2 gal milk (ticked earlier for 1 gal milk)", False)]
    assert "ticked_on" not in snapshots(note)[row.id]
    tick(note, row.id)
    save([], fallback=grown, today=day3)
    assert snapshots(note)[row.id]["ticked_on"] == day3.isoformat()
    for n in range(4, 10):
        assert texts(roll_to(TODAY + timedelta(days=n), grown)) == [("2 gal milk", True)], n
    assert texts(roll_to(TODAY + timedelta(days=10), grown)) == [("2 gal milk", False)]


def test_a_staple_tick_first_seen_at_a_roll_counts_from_the_previous_start(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)  # no same-day rebuild sees it
    day3 = TODAY + timedelta(days=3)
    assert texts(save([], fallback=MILK, today=day3, dropped={},
                      dropped_for=TODAY.isoformat())) == [("1 gal milk", True)]
    assert snapshots(note)[row.id]["ticked_on"] == TODAY.isoformat()
    for n in range(4, 7):
        assert texts(roll_to(TODAY + timedelta(days=n))) == [("1 gal milk", True)], n
    assert texts(roll_to(TODAY + timedelta(days=7))) == [("1 gal milk", False)]


def test_a_staple_tick_already_7_days_old_when_first_seen_expires_at_that_roll(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)  # ticked on TODAY; the next rebuild is 9 days later
    later = save([], fallback=MILK, today=TODAY + timedelta(days=9), dropped={},
                 dropped_for=TODAY.isoformat())
    assert texts(later) == [("1 gal milk", False)]
    assert "ticked_on" not in snapshots(note)[row.id]


def test_a_staple_tick_from_before_the_field_existed_counts_from_the_previous_start(note):
    from lib.shopping_note import _METADATA, _decode, _encode

    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)
    save([], fallback=MILK)
    text = content(note)
    meta = _decode(_METADATA.search(text)[1])
    del meta["rows"][row.id]["ticked_on"]  # an older note: no tick date stored
    meta["window_start"] = (TODAY - timedelta(days=2)).isoformat()
    note.write_text(_METADATA.sub(
        lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text, count=1))
    two_days_ago = (TODAY - timedelta(days=2)).isoformat()
    save([], fallback=MILK, today=TODAY, dropped={}, dropped_for=two_days_ago)
    assert snapshots(note)[row.id]["ticked_on"] == two_days_ago
    for n in range(1, 5):
        assert texts(roll_to(TODAY + timedelta(days=n))) == [("1 gal milk", True)], n
    assert texts(roll_to(TODAY + timedelta(days=5))) == [("1 gal milk", False)]


def test_a_31_day_gap_forgets_a_ticked_staple(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)
    save([], fallback=MILK)
    later = save([], fallback=MILK, today=TODAY + timedelta(days=31), dropped=all_used())
    assert texts(later) == [("1 gal milk", False)]


def test_an_unticked_staple_clears_its_tick_date(note):
    row = save([], fallback=MILK).rows[0]
    tick(note, row.id)
    save([], fallback=MILK)
    tick(note, row.id, False)
    save([], fallback=MILK)
    assert "ticked_on" not in snapshots(note)[row.id]


# X6: a rebuild that changes nothing writes nothing and journals nothing.


def journal_rows():
    import os
    import sqlite3

    with sqlite3.connect(os.environ["KITCHENOS_DB"]) as conn:
        return conn.execute("SELECT COUNT(*) FROM apple_file_edits").fetchone()[0]


def test_an_unchanged_rebuild_skips_the_write_and_the_journal(note):
    save([flour("2")])
    first = journal_rows()
    mtime = note.stat().st_mtime_ns
    save([flour("2")])
    save([flour("2")])
    assert journal_rows() == first
    assert note.stat().st_mtime_ns == mtime
    save([flour("3")])
    assert journal_rows() == first + 1


def test_weekly_save_still_journals_an_unchanged_save(tmp_vault, tmp_db):
    from lib.shopping_note import save_shopping_note

    save_shopping_note("2026-W50", [flour("2")], [])
    first = journal_rows()
    save_shopping_note("2026-W50", [flour("2")], [])
    assert journal_rows() == first + 1


# --- The note remembers what each build counted ---------------------------------

BEANS = '["dried beans","volume"]'


def _beans(tsp):
    return {BEANS: {"value": tsp, "unit": "tsp"}}


def test_the_record_round_trips_and_a_malformed_one_reads_as_none():
    from lib.living_list import _decode_record, _encode_record

    record = {"cooks": {"7": _beans(96.0), "9": {BEANS: {"value": None, "unit": None}}},
              "days": {"2026-12-12": _beans(48.0)},
              "meta": {"7": {"date": "2026-12-12", "week": "2026-W50", "cooked": False},
                       "9": {"date": None, "week": "2026-W50", "cooked": True}}}
    assert _decode_record(_encode_record(record)) == record
    encoded = _encode_record(record)
    assert encoded["ids"] == [BEANS] and encoded["cooks"]["7"] == [[0, 96.0, "tsp"]]
    assert encoded["meta"]["9"] == [None, "2026-W50", 1]
    # A record from before cook details were kept still reads, with none.
    old = {k: v for k, v in encoded.items() if k != "meta"}
    assert _decode_record(old) == {**record, "meta": {}}
    for bad in (None, [], {"cooks": {}, "days": {}}, {"ids": [], "cooks": [], "days": {}},
                {"ids": [BEANS], "cooks": {"7": [[1, 1.0, "tsp"]]}, "days": {}},
                {"ids": [BEANS], "cooks": {"7": [[0, "x", "tsp"]]}, "days": {}},
                {"ids": [BEANS], "cooks": {"7": [[0, 1.0]]}, "days": {}},
                {"ids": [], "cooks": {}, "days": {}, "meta": {"7": ["x", "W", 2]}}):
        assert _decode_record(bad) is None, bad


def test_a_roll_uses_stored_cooks_today_does_not_count_and_days_that_left(note):
    from lib.living_list import _decode_record, _roll_record

    stored = {"cooks": {"1": _beans(1), "2": _beans(2)}, "days": {TODAY.isoformat(): _beans(4)}}
    today = {"cooks": {"1": _beans(1)}, "days": {}}
    used, record = _roll_record(stored, today, TOMORROW, rolled=True, forget=False)
    # Tomorrow: cook 2 and today's markdown day left; cook 1 still counts.
    assert sorted(n[BEANS]["value"] for n in used) == [2, 4]
    assert record == {**today, "meta": {}}
    assert _roll_record(stored, today, TOMORROW, rolled=True, forget=True) == (
        [], {**today, "meta": {}})
    save([], counted=stored)
    save([], today=TOMORROW, dropped={}, counted=today)
    from lib.shopping_note import _METADATA, _decode
    meta = _decode(_METADATA.search(content(note))[1])
    assert _decode_record(meta["counted"]) == {"cooks": {"1": _beans(1)}, "days": {}, "meta": {}}


def test_a_same_day_rebuild_keeps_a_stored_cook_today_no_longer_counts(note):
    from lib.living_list import _decode_record
    from lib.shopping_note import _METADATA, _decode

    save([], counted={"cooks": {"1": _beans(96)}, "days": {}})
    save([], counted={"cooks": {}, "days": {}})
    meta = _decode(_METADATA.search(content(note))[1])
    assert _decode_record(meta["counted"]) == {"cooks": {"1": _beans(96)}, "days": {},
                                               "meta": {}}


def test_a_save_without_a_record_stores_none(note):
    from lib.shopping_note import _METADATA, _decode

    save([], counted={"cooks": {"1": _beans(96)}, "days": {}})
    save([], counted=None)
    assert "counted" not in _decode(_METADATA.search(content(note))[1])


def _meta_of(day, cooked=False, week="2026-W50"):
    return {"date": day, "week": week, "cooked": cooked}


def test_a_gone_cook_s_fate_decides_whether_it_was_used():
    from lib.living_list import _roll_record

    today = date(2026, 12, 14)  # a Monday; W50 ended yesterday
    stored = {"cooks": {k: _beans(1) for k in "abcdefg"}, "days": {},
              "meta": {"a": _meta_of("2026-12-16"),                    # future
                       "b": _meta_of("2026-12-14"),                    # due today
                       "c": _meta_of("2026-12-13"),                    # past due
                       "d": _meta_of("2026-12-16", cooked=True),       # cooked early
                       "e": _meta_of(None, week="2026-W51"),           # undated, current
                       "f": _meta_of(None, week="2026-W50")}}          # undated, ended
    # "g" has no details (an older record): the past-due branch.
    counted = {"cooks": {}, "days": {}, "meta": {}}
    gone = {k: None for k in "abcdefg"}
    used, record = _roll_record(stored, counted, today, rolled=True, forget=False, ledger=gone)
    assert len(used) == 4 and record["cooks"] == {}          # c, d, f, g used
    # Same-day: the cancelled leave at once; the others wait for the roll.
    _, record = _roll_record(stored, counted, today, rolled=False, forget=False, ledger=gone)
    assert sorted(record["cooks"]) == ["c", "d", "f", "g"]
    # Still in the ledger: used, whatever its date.
    used, _ = _roll_record(stored, counted, today, rolled=True, forget=False, ledger={})
    assert len(used) == 7


def test_frozen_or_trashed_servings_mean_the_food_was_made():
    from lib.cook_history import food_was_made

    row = {"cooked_at": None, "make_again": None}
    assert not food_was_made(row, [{"destination": "slot", "count": 4.0}])
    assert not food_was_made(row, [{"destination": "freezer", "count": 0.0}])
    assert food_was_made(row, [{"destination": "freezer", "count": 2.0}])
    assert food_was_made(row, [{"destination": "trash", "count": 1.0}])
    assert food_was_made({"cooked_at": "2026-12-10T19:00", "make_again": None})
    assert food_was_made({"cooked_at": None, "make_again": 1})


def test_a_carried_cook_takes_the_ledger_s_details_while_it_exists():
    from lib.living_list import _roll_record

    stored = {"cooks": {"a": _beans(1)}, "days": {},
              "meta": {"a": _meta_of("2026-12-16")}}
    counted = {"cooks": {}, "days": {}, "meta": {}}
    now = _meta_of("2026-12-10", cooked=True)
    _, record = _roll_record(stored, counted, date(2026, 12, 14), rolled=False, forget=False,
                             ledger={"a": now})
    assert record["meta"]["a"] == now
    # Not in what the caller found: kept with its recorded details.
    _, record = _roll_record(stored, counted, date(2026, 12, 14), rolled=False, forget=False)
    assert record["meta"]["a"] == stored["meta"]["a"]


# ----- no fallback row for something the list already names -----

POTSTICKERS = {"key": "frozen potstickers", "text": "frozen potstickers"}


def _texts_tags(doc):
    return [(r.text, r.tag, r.completed) for r in doc.rows]


def test_living_no_fallback_row_when_a_manual_row_names_the_staple(note):
    from lib.shopping_note import add_manual_item

    save([])
    add_manual_item("rolling", "frozen potstickers")
    doc = save([], fallback=[POTSTICKERS])
    assert _texts_tags(doc) == [("frozen potstickers", None, False)]


def test_living_no_fallback_row_when_a_generated_row_names_the_staple(note):
    doc = save([line("frozen potstickers", "1", "lb")],
               fallback=[dict(POTSTICKERS, to_buy=1, unit="lb")])
    assert [r.tag for r in doc.rows] == [None]


def test_living_unchecked_fallback_dropped_but_checked_one_kept(note):
    from lib.shopping_note import add_manual_item

    doc = save([], fallback=[POTSTICKERS])
    assert _texts_tags(doc) == [("frozen potstickers", "fallback", False)]
    add_manual_item("rolling", "frozen potstickers")
    doc = save([], fallback=[POTSTICKERS])
    assert _texts_tags(doc) == [("frozen potstickers", None, False)]

    # A ticked fallback row is never removed because of a plain row.
    other = {"key": "milk", "text": "0.5 gal milk"}
    doc = save([], fallback=[POTSTICKERS, other])
    milk = next(r for r in doc.rows if r.tag == "fallback")
    tick(note, milk.id)
    add_manual_item("rolling", "milk")
    doc = save([], fallback=[POTSTICKERS, other])
    assert ("0.5 gal milk", "fallback", True) in _texts_tags(doc)


def test_living_a_ticked_plain_row_covers_the_staple(note):
    from lib.shopping_note import add_manual_item

    save([])
    row = add_manual_item("rolling", "frozen potstickers")
    tick(note, row.id)
    doc = save([], fallback=[POTSTICKERS])
    assert _texts_tags(doc) == [("frozen potstickers", None, True)]


THIGHS = {"key": "chicken thighs", "text": "3 lb chicken thighs", "to_buy": 3, "unit": "lb"}


def _rows(lines, fallback=THIGHS):
    return [(r.text, r.tag) for r in save(lines, fallback=[fallback]).rows]


def test_living_a_smaller_row_keeps_the_fallback_for_the_full_shortfall(note):
    assert _rows([line("chicken thighs", "1", "lb")]) == [
        ("1 lb chicken thighs", None), ("3 lb chicken thighs", "fallback")]


def test_living_a_full_row_hides_it_and_a_dropped_amount_brings_it_back(note):
    assert _rows([line("chicken thighs", "3", "lb")]) == [("3 lb chicken thighs", None)]
    assert _rows([line("chicken thighs", "2", "lb")]) == [
        ("2 lb chicken thighs", None), ("3 lb chicken thighs", "fallback")]


def test_living_rows_are_summed_with_unit_conversion(note):
    from lib.shopping_note import add_manual_item

    save([])
    add_manual_item("rolling", "1 lb chicken thighs")
    add_manual_item("rolling", "32 oz chicken thighs")
    assert [t for _, t in _rows([])] == [None, None]
    add_manual_item("rolling", "5 cups chicken thighs")  # volume: not comparable, adds nothing
    assert [t for _, t in _rows([])] == [None, None, None]


def test_living_incomparable_units_keep_the_fallback(note):
    from lib.shopping_note import add_manual_item

    save([])
    add_manual_item("rolling", "5 cups chicken thighs")
    assert ("3 lb chicken thighs", "fallback") in _rows([])


def test_living_a_ticked_fallback_is_not_removed_by_a_full_cover(note):
    doc = save([], fallback=[THIGHS])
    tick(note, doc.rows[0].id)
    doc = save([line("chicken thighs", "3", "lb")], fallback=[THIGHS])
    assert ("3 lb chicken thighs", "fallback", True) in [(r.text, r.tag, r.completed) for r in doc.rows]


@pytest.mark.parametrize("item,short,rows,kept", [
    ("garlic", 2, ["3 cloves garlic"], True),
    ("bread", 2, ["3 slices bread"], True),
    ("tortillas", 8, ["10 pieces tortillas"], True),
    ("garlic", 2, ["3 garlic"], False),
    ("garlic", 2, ["garlic ×3"], False),
    ("garlic", 3, ["2 garlic", "1 garlic"], False),
    ("chicken thighs", 3, [".5 lb chicken thighs"], True),
])
def test_living_counted_amounts(note, item, short, rows, kept):
    from lib.shopping_note import add_manual_item

    save([])
    for t in rows:
        add_manual_item("rolling", t)
    fb = {"key": item, "text": f"{item} ×{short}", "to_buy": short,
          "unit": "lb" if item == "chicken thighs" else "ct"}
    doc = save([], fallback=[fb])
    assert any(r.tag == "fallback" for r in doc.rows) is kept
