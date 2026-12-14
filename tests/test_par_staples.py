"""Par staples: storage, below-par math, fallback rows, one-off items, MCP tools."""

import pytest

from lib import inventory_db as db
from lib import paths

WEEK = "2026-W50"

SEEDED = {
    "rotisserie chicken",
    "pre-boiled eggs",
    "greek yogurt cups",
    "cottage cheese",
    "microwave rice cups",
    "tuna packets",
    "frozen potstickers",
    "deli turkey",
    "flour tortillas",
    "ready-to-drink protein shakes",
}


def flour(amount="1"):
    return {
        "item": "flour",
        "needed": {"amount": amount, "unit": "cup"},
        "to_buy": {"amount": amount, "unit": "cup"},
        "status": "buy",
    }


def staple(name, quantity, unit="ct", category="other"):
    return {"key": db.par_staple_key(name), "name": name, "quantity": quantity,
            "unit": unit, "category": category}


def note_path():
    return paths.shopping_lists_dir() / f"{WEEK}.md"


# ----- storage and seeding -----

def test_fresh_database_is_seeded_with_the_staples(tmp_db):
    from lib import par_staples

    staples = par_staples.list_staples()
    assert {s["key"] for s in staples} == SEEDED
    assert all(s["quantity"] > 0 and s["unit"] for s in staples)


def test_a_removed_seed_stays_removed_across_connections(tmp_db):
    from lib import par_staples

    assert par_staples.remove_staple("Tuna Packets")["name"] == "tuna packets"
    db.connect().close()  # every connect() re-runs _migrate
    assert "tuna packets" not in {s["key"] for s in par_staples.list_staples()}
    assert par_staples.remove_staple("tuna packets") is None


def test_add_staple_upserts_by_case_insensitive_name(tmp_db):
    from lib import par_staples

    saved, created = par_staples.add_staple("  Whole   Milk ", 1, "GAL", "dairy")
    assert created and saved["name"] == "Whole Milk" and saved["unit"] == "gal"
    _, created = par_staples.add_staple("whole milk", 2, "gal", "dairy")
    assert not created
    milk = [s for s in par_staples.list_staples() if s["key"] == "whole milk"]
    assert len(milk) == 1 and milk[0]["quantity"] == 2


@pytest.mark.parametrize("args", [
    ("", 1, "ct", "dairy"),
    ("milk", 0, "ct", "dairy"),
    ("milk", -1, "ct", "dairy"),
    ("milk", float("nan"), "ct", "dairy"),
    ("milk", "lots", "ct", "dairy"),
    ("milk", 1, "ct", "snacks"),
    ("milk", 1, "c<t", "dairy"),
    ("milk <!-- x -->", 1, "ct", "dairy"),
    ("x" * 81, 1, "ct", "dairy"),
])
def test_add_staple_rejects_invalid_input(tmp_db, args):
    from lib import par_staples

    with pytest.raises(ValueError):
        par_staples.add_staple(*args)


# ----- below-par math -----

def test_below_par_reports_the_shortfall():
    from lib.par_staples import below_par

    staples = [staple("Greek yogurt cups", 4), staple("rotisserie chicken", 1),
               staple("tuna packets", 4)]
    pantry = [
        {"item": "greek yogurt cups", "amount": "1", "unit": "ct"},
        {"item": "Rotisserie Chicken", "amount": "1", "unit": "ct"},
        {"item": "tuna packets", "amount": "5", "unit": "ct"},
    ]
    out = below_par(pantry, staples)
    assert [(s["name"], s["on_hand"], s["to_buy"], s["text"]) for s in out] == [
        ("Greek yogurt cups", 1.0, 3.0, "Greek yogurt cups ×3"),
    ]


def test_missing_staple_buys_full_par_and_single_items_read_plainly():
    from lib.par_staples import below_par

    out = below_par([], [staple("cottage cheese", 1), staple("pre-boiled eggs", 6)])
    assert [s["text"] for s in out] == ["cottage cheese", "pre-boiled eggs ×6"]


def test_count_shortfall_rounds_up_to_whole_items():
    from lib.par_staples import below_par

    out = below_par([{"item": "tuna packets", "amount": "1.5", "unit": "ct"}],
                    [staple("tuna packets", 4)])
    assert out[0]["to_buy"] == 3.0


def test_volume_par_converts_inventory_units():
    from lib.par_staples import below_par

    milk = staple("whole milk", 1, "gal", "dairy")
    out = below_par([{"item": "whole milk", "amount": "64", "unit": "fl oz"}], [milk])
    assert out[0]["on_hand"] == pytest.approx(0.5)
    assert out[0]["text"] == "0.5 gal whole milk"
    assert below_par([{"item": "whole milk", "amount": "128", "unit": "fl oz"}], [milk]) == []


def test_incomparable_unit_is_not_guessed_into_a_fallback_row():
    from lib.par_staples import below_par, on_hand

    turkey = staple("deli turkey", 1)
    pantry = [{"item": "deli turkey", "amount": "8", "unit": "oz"}]
    assert on_hand(turkey, pantry) is None
    assert below_par(pantry, [turkey]) == []


def test_fallback_items_degrades_to_none(monkeypatch):
    from lib import par_staples

    assert par_staples.fallback_items(None) is None

    def boom(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(par_staples, "below_par", boom)
    assert par_staples.fallback_items([]) is None


# ----- fallback rows on the saved list -----

def save(fallbacks, lines=None, **kw):
    from lib.shopping_note import save_shopping_note

    return save_shopping_note(WEEK, [flour()] if lines is None else lines, [],
                              fallback_items=fallbacks, **kw)


def rows():
    from lib.shopping_note import read_shopping_note

    return [(r.kind, r.text, r.completed, r.tag) for r in read_shopping_note(WEEK).rows]


def test_fallback_rows_are_tagged_manual_rows(tmp_vault, tmp_db):
    save([{"key": "tuna packets", "text": "tuna packets ×4"}])
    assert rows() == [
        ("gen", "1 cup flour", False, None),
        ("manual", "tuna packets ×4", False, "fallback"),
    ]
    text = note_path().read_text()
    assert "- [ ] tuna packets ×4 <!-- kitchenos-item:manual:" in text
    assert "#fallback" not in text  # the tag lives in metadata, not the item text


def test_regeneration_reconciles_fallback_rows(tmp_vault, tmp_db):
    from lib.note_mutation import content_hash, mutate_note
    from lib.shopping_note import read_shopping_note, set_completed

    save([{"key": "tuna packets", "text": "tuna packets ×4"},
          {"key": "cottage cheese", "text": "cottage cheese"},
          {"key": "greek yogurt cups", "text": "Greek yogurt cups ×4"}])
    tuna_id = next(r.id for r in read_shopping_note(WEEK).rows if r.text.startswith("tuna"))
    yogurt = next(r for r in read_shopping_note(WEEK).rows if r.text.startswith("Greek"))
    before = note_path().read_text()
    mutate_note(note_path(), content_hash(before),
                lambda t: set_completed(t, yogurt.id, True), "op-check-yogurt")
    with note_path().open("a") as f:
        f.write("\n- [ ] paper towels\n")

    # Tuna is now partly stocked, cottage cheese is back at par, yogurt was
    # bought (checked) but inventory still says it is short.
    save([{"key": "tuna packets", "text": "tuna packets ×2"},
          {"key": "greek yogurt cups", "text": "Greek yogurt cups ×4"}])
    assert rows() == [
        ("gen", "1 cup flour", False, None),
        ("manual", "tuna packets ×2", False, "fallback"),
        ("manual", "Greek yogurt cups ×4", True, "fallback"),
        ("manual", "paper towels", False, None),
    ]
    assert next(r.id for r in read_shopping_note(WEEK).rows
                if r.text.startswith("tuna")) == tuna_id

    # A save without fallback information leaves fallback rows exactly alone.
    save(None)
    assert [r[1] for r in rows()] == [
        "1 cup flour", "tuna packets ×2", "Greek yogurt cups ×4", "paper towels"]

    # Generating again with nothing below par drops only the unchecked fallback.
    save([])
    assert [r[1] for r in rows()] == ["1 cup flour", "Greek yogurt cups ×4", "paper towels"]


@pytest.mark.parametrize("bad", [
    [{"key": "", "text": "x"}],
    [{"key": "a", "text": "two\nlines"}],
    [{"key": "a", "text": "x <!-- y -->"}],
    ["tuna"],
])
def test_fallback_items_are_validated(tmp_vault, tmp_db, bad):
    with pytest.raises(ValueError):
        save(bad)


# ----- one-off items -----

def test_add_manual_item_appends_without_touching_other_rows(tmp_vault, tmp_db):
    from lib.shopping_note import (
        add_manual_item,
        read_shopping_note,
        save_shopping_note,
    )

    save_shopping_note(WEEK, [flour()], ["2 eggs — have 12 ct eggs"])
    before = note_path().read_text()

    row = add_manual_item(WEEK, "  paper towels ")
    assert row.kind == "manual" and row.text == "paper towels" and row.id.startswith("manual:")
    again = add_manual_item(WEEK, "paper towels")
    assert again.id != row.id  # manual rows are a multiset

    after = note_path().read_text()
    assert "- 2 eggs — have 12 ct eggs" in after
    assert [(r.kind, r.text) for r in read_shopping_note(WEEK).rows] == [
        ("gen", "1 cup flour"), ("manual", "paper towels"), ("manual", "paper towels")]
    # Only the metadata line changed; everything else is the two new rows.
    removed = [line for line in before.splitlines() if line not in after.splitlines()]
    added = [line for line in after.splitlines() if line not in before.splitlines()]
    assert len(removed) == 1 and "kitchenos-shopping-v3" in removed[0]
    assert len(added) == 3
    assert sum("- [ ] paper towels <!-- kitchenos-item:manual:" in line for line in added) == 2


def test_added_item_survives_regeneration(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([])
    add_manual_item(WEEK, "birthday candles")
    save([{"key": "tuna packets", "text": "tuna packets ×4"}])
    assert ("manual", "birthday candles", False, None) in rows()


def test_add_manual_item_creates_a_missing_list(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    row = add_manual_item(WEEK, "foil")
    assert row.id.startswith("manual:")
    assert rows() == [("manual", "foil", False, None)]


def test_add_manual_item_on_a_legacy_note_adds_an_unmarked_row(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    note_path().parent.mkdir(parents=True, exist_ok=True)
    note_path().write_text("# List\n\n## Need to purchase\n\n- [ ] flour\n\n---\n")
    add_manual_item(WEEK, "foil")
    assert note_path().read_text() == (
        "# List\n\n## Need to purchase\n\n- [ ] flour\n- [ ] foil\n\n---\n")


@pytest.mark.parametrize("text", ["", "   ", "a\nb", "x <!-- y -->", "- [ ] sneaky",
                                  "## heading", "x" * 201])
def test_add_manual_item_rejects_unsafe_text(tmp_vault, tmp_db, text):
    from lib.shopping_note import add_manual_item

    with pytest.raises(ValueError):
        add_manual_item(WEEK, text)


# ----- API -----

@pytest.fixture
def api(tmp_vault, tmp_db, monkeypatch):
    import api_server

    monkeypatch.setattr(api_server, "SHOPPING_LISTS_PATH", paths.shopping_lists_dir())
    monkeypatch.setattr(api_server, "generate_shopping_list", lambda *a, **kw: {
        "success": True, "items": ["1 cup flour"], "lines": [flour()], "recipes": [],
        "inventory_matches": []})
    monkeypatch.setattr(api_server.pantry_module, "load_pantry", lambda: [
        {"item": "greek yogurt cups", "amount": "1", "unit": "ct"}])
    with api_server.app.test_client() as client:
        yield client


def test_generate_endpoint_adds_below_par_staples_once(api):
    for _ in range(2):
        result = api.post("/generate-shopping-list", json={"week": WEEK})
        assert result.status_code == 200
    assert result.json["fallback_count"] == 10
    fallback = [r for r in rows() if r[3] == "fallback"]
    assert len(fallback) == 10
    assert ("manual", "Greek yogurt cups ×3", False, "fallback") in fallback


def test_generate_without_pantry_leaves_staples_alone(api):
    result = api.post("/generate-shopping-list", json={"week": WEEK, "use_pantry": False})
    assert result.status_code == 200
    assert result.json["fallback_count"] == 0


def test_preview_lists_fallbacks_without_writing(api):
    result = api.post("/api/shopping-list/preview", json={"week": WEEK})
    texts = [f["text"] for f in result.json["fallback_items"]]
    assert "Greek yogurt cups ×3" in texts and len(texts) == 10
    assert not note_path().exists()


def test_add_item_endpoint(api):
    result = api.post(f"/api/shopping-list/saved/{WEEK}/items", json={"text": "paper towels"})
    assert result.status_code == 200
    assert result.json["added"]["text"] == "paper towels"
    assert [r["text"] for r in result.json["rows"]] == ["paper towels"]
    saved = api.get(f"/api/shopping-list/saved/{WEEK}").json
    assert saved["rows"][0]["tag"] is None

    assert api.post(f"/api/shopping-list/saved/{WEEK}/items", json={"text": "a\nb"}).status_code == 400
    assert api.post(f"/api/shopping-list/saved/{WEEK}/items", json={}).status_code == 400
    assert api.post("/api/shopping-list/saved/2026-W99/items", json={"text": "x"}).status_code == 400


# ----- MCP tools -----

def test_new_tools_are_registered_and_exposed_remotely():
    import mcp_server

    assert {"add_staple", "remove_staple", "list_staples", "add_shopping_item"} <= mcp_server.REMOTE_TOOLS
    annotations = {fn.__name__: a for fn, a, _ in mcp_server.TOOLS}
    assert annotations["list_staples"].readOnlyHint
    assert annotations["remove_staple"].destructiveHint
    assert not annotations["add_shopping_item"].readOnlyHint


def test_staple_tools_round_trip(tmp_db, monkeypatch):
    import mcp_server
    from lib import pantry

    monkeypatch.setattr(pantry, "load_pantry", lambda: [
        {"item": "rotisserie chicken", "amount": "1", "unit": "ct"},
        {"item": "deli turkey", "amount": "8", "unit": "oz"}])
    listing = mcp_server.list_staples()
    assert listing.startswith("10 staples")
    assert "rotisserie chicken: par 1 ct [meat] · on hand 1\n" in listing + "\n"
    assert "Greek yogurt cups: par 4 ct [dairy] · on hand 0 — BELOW PAR" in listing
    assert "deli turkey: par 1 ct [meat] · on hand: can't compare units" in listing

    assert mcp_server.add_staple("Bananas", 6, "ct", "produce") == \
        "Added staple: Bananas — par 6 ct [produce]"
    assert mcp_server.add_staple("bananas", 4, "ct", "produce").startswith("Updated staple")
    assert mcp_server.add_staple("bananas", 4, "ct", "fruit").startswith("Not saved:")
    assert mcp_server.remove_staple("BANANAS") == "Removed staple: bananas"
    assert mcp_server.remove_staple("bananas").startswith("No staple named")


def test_add_shopping_item_tool(monkeypatch):
    import mcp_server

    monkeypatch.setattr(mcp_server, "_require_api", lambda: None)
    calls = []

    def fake(week, text):
        calls.append((week, text))
        return {"added": {"id": "manual:abc", "text": text}, "rows": []}

    monkeypatch.setattr(mcp_server, "_add_shopping_item", fake)
    assert mcp_server.add_shopping_item("paper towels", week=WEEK) == \
        f"Added to the {WEEK} shopping list: paper towels"
    assert calls == [(WEEK, "paper towels")]

    monkeypatch.setattr(mcp_server, "_add_shopping_item", lambda w, t: {"error": "bad"})
    assert mcp_server.add_shopping_item("x", week=WEEK) == "Not added: bad"


def test_add_shopping_item_client_posts_to_the_api(monkeypatch):
    from unittest.mock import MagicMock

    from lib import mcp_tools

    post = MagicMock(return_value=MagicMock(json=lambda: {"added": {"text": "foil"}}))
    monkeypatch.setattr(mcp_tools.requests, "post", post)
    assert mcp_tools.add_shopping_item(WEEK, "foil") == {"added": {"text": "foil"}}
    assert post.call_args.args[0].endswith(f"/api/shopping-list/saved/{WEEK}/items")
    assert post.call_args.kwargs["json"] == {"text": "foil"}


def test_get_shopping_list_shows_the_fallback_tag(monkeypatch):
    import mcp_server

    monkeypatch.setattr(mcp_server, "_require_api", lambda: None)
    monkeypatch.setattr(mcp_server, "_get_saved_shopping_list", lambda week: {"rows": [
        {"text": "1 cup flour", "completed": False, "tag": None},
        {"text": "tuna packets ×4", "completed": False, "tag": "fallback"}]})
    out = mcp_server.get_shopping_list(WEEK)
    assert "- [ ] #1 1 cup flour\n- [ ] #2 tuna packets ×4 (fallback)" in out


# ----- no fallback row for something the list already names -----

POTSTICKERS = {"key": "frozen potstickers", "text": "frozen potstickers"}


def test_no_fallback_row_when_a_manual_row_names_the_staple(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([], lines=[])
    add_manual_item(WEEK, "frozen potstickers")
    save([POTSTICKERS], lines=[])
    assert rows() == [("manual", "frozen potstickers", False, None)]


def test_no_fallback_row_when_a_generated_row_names_the_staple(tmp_vault, tmp_db):
    # The row says 1 lb; the staple is 1 lb short, so the row covers all of it.
    pots = dict(flour(), item="frozen potstickers",
                needed={"amount": "1", "unit": "lb"}, to_buy={"amount": "1", "unit": "lb"})
    save([dict(POTSTICKERS, to_buy=1, unit="lb")], lines=[pots])
    assert [r[3] for r in rows()] == [None]  # only the generated row


def test_an_unchecked_fallback_row_is_dropped_once_a_plain_row_names_the_item(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([POTSTICKERS], lines=[])
    assert rows() == [("manual", "frozen potstickers", False, "fallback")]
    add_manual_item(WEEK, "Frozen Potstickers")
    save([POTSTICKERS], lines=[])
    assert rows() == [("manual", "Frozen Potstickers", False, None)]


def test_a_checked_fallback_row_survives_a_plain_row_naming_the_item(tmp_vault, tmp_db):
    from lib.note_mutation import content_hash, mutate_note
    from lib.shopping_note import add_manual_item, read_shopping_note, set_completed

    save([POTSTICKERS], lines=[])
    fb = read_shopping_note(WEEK).rows[0]
    before = note_path().read_text()
    mutate_note(note_path(), content_hash(before),
                lambda t: set_completed(t, fb.id, True), "op-check-fallback")
    add_manual_item(WEEK, "frozen potstickers")
    save([POTSTICKERS], lines=[])
    assert rows() == [("manual", "frozen potstickers", True, "fallback"),
                      ("manual", "frozen potstickers", False, None)]


def test_a_checked_plain_row_also_covers_the_staple(tmp_vault, tmp_db):
    from lib.note_mutation import content_hash, mutate_note
    from lib.shopping_note import add_manual_item, set_completed

    save([], lines=[])
    row = add_manual_item(WEEK, "frozen potstickers")
    before = note_path().read_text()
    mutate_note(note_path(), content_hash(before),
                lambda t: set_completed(t, row.id, True), "op-check-plain")
    save([POTSTICKERS], lines=[])
    assert rows() == [("manual", "frozen potstickers", True, None)]


def test_an_unrelated_row_does_not_cover_a_staple(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([], lines=[])
    add_manual_item(WEEK, "frozen peas")
    save([POTSTICKERS], lines=[])
    assert [r[1] for r in rows()] == ["frozen peas", "frozen potstickers"]


def test_names_staple_reads_the_times_n_form_and_stays_exact():
    from lib.shopping_note import names_staple

    assert names_staple("frozen potstickers ×2", "frozen potstickers")
    assert names_staple("Frozen Potstickers ×12", "frozen potstickers")
    assert names_staple("frozen potstickers", "frozen potstickers")
    assert not names_staple("frozen potstickers ×2", "frozen peas")
    # Not widened: these unit forms are still not recognised.
    assert not names_staple("2 bags frozen potstickers", "frozen potstickers")
    assert not names_staple("1 pkg frozen potstickers", "frozen potstickers")
    assert not names_staple("1 gallon milk", "milk")


# ----- a plain row hides the fallback row only when it covers the whole shortfall -----

THIGHS = {"key": "chicken thighs", "text": "3 lb chicken thighs", "to_buy": 3, "unit": "lb"}


def _gen(item, amount, unit):
    return dict(flour(), item=item, needed={"amount": amount, "unit": unit},
                to_buy={"amount": amount, "unit": unit})


def _tags(lines, fallback=THIGHS):
    save([fallback], lines=lines)
    return [(r[1], r[3]) for r in rows()]


def test_fallback_items_carry_the_shortfall_amount_and_unit(tmp_vault, tmp_db, monkeypatch):
    from lib import par_staples
    monkeypatch.setattr(par_staples, "below_par", lambda pantry: [
        {"key": "chicken thighs", "text": "3 lb chicken thighs", "to_buy": 3.0, "unit": "lb",
         "name": "chicken thighs"}])
    assert par_staples.fallback_items([]) == [
        {"key": "chicken thighs", "text": "3 lb chicken thighs", "to_buy": 3.0, "unit": "lb"}]


def test_a_smaller_row_keeps_the_fallback_row_for_the_full_shortfall(tmp_vault, tmp_db):
    # 1 lb < 3 lb short: the fallback stays and still asks for the full 3 lb.
    assert _tags([_gen("chicken thighs", "1", "lb")]) == [
        ("1 lb chicken thighs", None), ("3 lb chicken thighs", "fallback")]


def test_a_row_for_the_full_shortfall_hides_the_fallback_row(tmp_vault, tmp_db):
    assert _tags([_gen("chicken thighs", "3", "lb")]) == [("3 lb chicken thighs", None)]


def test_several_rows_are_summed_and_units_convert(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([], lines=[])
    add_manual_item(WEEK, "1 lb chicken thighs")
    add_manual_item(WEEK, "32 oz chicken thighs")  # 2 lb
    assert _tags([]) == [("1 lb chicken thighs", None), ("32 oz chicken thighs", None)]


def test_rows_that_sum_short_keep_the_fallback_row(tmp_vault, tmp_db):
    from lib.shopping_note import add_manual_item

    save([], lines=[])
    add_manual_item(WEEK, "1 lb chicken thighs")
    add_manual_item(WEEK, "16 oz chicken thighs")  # 1 lb: 2 lb in all, 1 short
    assert [t for _, t in _tags([])] == [None, None, "fallback"]


def test_units_that_cannot_be_compared_keep_the_fallback_row(tmp_vault, tmp_db):
    # cups are volume, the shortfall is weight; "2 bags" is not an amount.
    for text in ("5 cups chicken thighs", "2 bags chicken thighs", "10 chicken thighs"):
        save([], lines=[])
        from lib.shopping_note import add_manual_item
        add_manual_item(WEEK, text)
        assert ("3 lb chicken thighs", "fallback") in _tags([]), text
        note_path().unlink()


def test_a_dropped_amount_brings_the_fallback_row_back(tmp_vault, tmp_db):
    assert _tags([_gen("chicken thighs", "3", "lb")]) == [("3 lb chicken thighs", None)]
    assert _tags([_gen("chicken thighs", "2", "lb")]) == [
        ("2 lb chicken thighs", None), ("3 lb chicken thighs", "fallback")]


def test_a_row_with_an_amount_cannot_cover_without_a_known_shortfall(tmp_vault, tmp_db):
    assert _tags([_gen("chicken thighs", "9", "lb")], fallback={"key": "chicken thighs",
                                                                "text": "3 lb chicken thighs"}) == [
        ("9 lb chicken thighs", None), ("3 lb chicken thighs", "fallback")]


def test_a_checked_fallback_row_is_never_removed_by_a_full_cover(tmp_vault, tmp_db):
    from lib.note_mutation import content_hash, mutate_note
    from lib.shopping_note import read_shopping_note, set_completed

    save([THIGHS], lines=[])
    fb = read_shopping_note(WEEK).rows[0]
    before = note_path().read_text()
    mutate_note(note_path(), content_hash(before),
                lambda t: set_completed(t, fb.id, True), "op-check-thighs")
    save([THIGHS], lines=[_gen("chicken thighs", "3", "lb")])
    assert ("3 lb chicken thighs", "fallback") in [(r[1], r[3]) for r in rows()]


# ----- counted amounts: only the same unit, or a bare count, covers -----

def _count_case(item, text, short, row_texts):
    from lib.shopping_note import add_manual_item

    save([], lines=[])
    for t in row_texts:
        add_manual_item(WEEK, t)
    fb = {"key": item, "text": f"{item} ×{short}", "to_buy": short, "unit": "ct"}
    out = _tags([], fallback=fb)
    note_path().unlink()
    return any(tag == "fallback" for _, tag in out)  # True = fallback kept


@pytest.mark.parametrize("item,short,row", [
    ("garlic", 2, "3 cloves garlic"),
    ("bread", 2, "3 slices bread"),
    ("tortillas", 8, "10 pieces tortillas"),
    ("onions", 3, "3 slices onions"),
    ("garlic", 2, "1 garlic"),
])
def test_a_named_count_unit_or_too_small_a_count_keeps_the_fallback(
        tmp_vault, tmp_db, item, short, row):
    assert _count_case(item, None, short, [row]) is True


@pytest.mark.parametrize("item,short,rows", [
    ("garlic", 2, ["3 garlic"]),
    ("garlic", 2, ["garlic ×3"]),
    ("garlic", 3, ["2 garlic", "1 garlic"]),
])
def test_a_bare_count_that_reaches_the_shortfall_hides_it(tmp_vault, tmp_db, item, short, rows):
    assert _count_case(item, None, short, rows) is False


def test_a_leading_decimal_point_is_an_amount(tmp_vault, tmp_db):
    assert _count_case("chicken thighs", None, 3, [".5 lb chicken thighs"]) is True
    for text in ("1/2 lb chicken thighs", "½ lb chicken thighs", ".5 lb chicken thighs"):
        from lib.shopping_note import add_manual_item

        save([], lines=[])
        add_manual_item(WEEK, text)
        assert ("3 lb chicken thighs", "fallback") in _tags([]), text
        note_path().unlink()
