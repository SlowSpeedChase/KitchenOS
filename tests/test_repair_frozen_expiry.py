"""The one-off repair for freezer rows without a full six months."""

from datetime import date

from lib.inventory import InventoryItem, read_inventory, write_inventory
from scripts.repair_frozen_expiry import repair

TODAY = date(2026, 12, 30)
SIX_MONTHS_ON = "2027-06-28"


def row(name, purchased, expires, category="frozen", location="freezer", quantity=1, **kw):
    return InventoryItem(name=name, quantity=quantity, category=category, location=location,
                         purchased=purchased, expires=expires, **kw)


def test_every_freezer_row_gets_six_months_and_nothing_else_changes(tmp_vault, tmp_db):
    write_inventory([
        # Dated short: six months from the day it was bought.
        row("Chicken pot stickers", "2026-12-13", "2026-12-15"),
        row("Shredded chicken", "2026-12-08", "2026-12-15", category="meat"),
        row("Yeast rolls", "2026-11-15", "2027-01-02"),
        # No date, or no way to tell how old it is: six months from today, so a
        # row nobody has looked at is not suddenly due.
        row("Sherbet", "2026-07-05", None),
        row("Spinach rice", None, "2027-01-02"),
        # Left alone.
        row("Used-up chicken", "2026-12-08", "2026-12-15", quantity=0),
        row("Pork pot stickers", "2026-12-13", "2027-06-11"),
        row("Undated purchase, far off", None, "2027-06-01"),
        row("butter", None, None, category="pantry", source="staple"),
        row("Chicken breast", "2026-12-13", "2026-12-15", category="meat", location="fridge"),
    ])
    before = {it.name: it.expires for it in read_inventory()}
    want = {"Chicken pot stickers": "2027-06-11", "Shredded chicken": "2027-06-06",
            "Yeast rolls": "2027-05-14", "Sherbet": SIX_MONTHS_ON,
            "Spinach rice": SIX_MONTHS_ON}

    assert {name: new for name, _, new in repair(today=TODAY)} == want
    assert {it.name: it.expires for it in read_inventory()} == before  # dry run

    repair(apply=True, today=TODAY)
    assert {it.name: it.expires for it in read_inventory()} == {**before, **want}
    assert repair(apply=True, today=TODAY) == []


def test_a_short_date_whose_six_months_already_passed_counts_from_today(tmp_vault, tmp_db):
    write_inventory([row("Old wings", "2026-05-01", "2027-01-02", ), row("Older", "2026-05-01", "2026-06-01")])
    assert {n: new for n, _, new in repair(today=TODAY)} == {"Older": SIX_MONTHS_ON}
