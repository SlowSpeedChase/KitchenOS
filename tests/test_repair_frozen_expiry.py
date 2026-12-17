"""The one-off repair for frozen rows stored with a fresh-food date."""

from lib.inventory import InventoryItem, add_items, read_inventory
from scripts.repair_frozen_expiry import repair


def row(name, purchased, expires, category="frozen", location="freezer", quantity=1):
    return InventoryItem(name=name, quantity=quantity, category=category, location=location,
                         purchased=purchased, expires=expires)


def test_only_frozen_rows_with_fresh_dates_change(tmp_vault, tmp_db):
    add_items([
        row("Chicken pot stickers", "2026-12-13", "2026-12-15"),
        row("Shredded chicken", "2026-12-08", "2026-12-15", category="meat"),
        row("Used-up chicken", "2026-12-08", "2026-12-15", quantity=0),
        row("Pork pot stickers", "2026-12-13", "2027-06-11"),
        row("Edamame", "2026-11-01", "2027-01-02"),
        row("Chicken breast", "2026-12-13", "2026-12-15", category="meat", location="fridge"),
    ])
    before = {it.name: it.expires for it in read_inventory()}

    changes = repair()
    assert {name for name, _, _ in changes} == {"Chicken pot stickers", "Shredded chicken"}
    assert {it.name: it.expires for it in read_inventory()} == before  # dry run

    repair(apply=True)
    assert {it.name: it.expires for it in read_inventory()} == {
        **before, "Chicken pot stickers": "2027-06-11", "Shredded chicken": "2027-06-06"}
    assert repair(apply=True) == []
