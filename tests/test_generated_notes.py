"""A plan note edited on the iPad is put back to what the plan really is."""
import os
import time
from datetime import timedelta

import pytest

from lib import generated_notes, inventory, serving_ledger, week_view
from lib.today import today

WEEK = today().strftime("%G-W%V")


def _restore():
    """As the job would, once nobody has typed for a while."""
    return generated_notes.restore_edited(time.time() + generated_notes.GRACE_S + 60)


@pytest.fixture
def planned(tmp_vault, tmp_db):
    (tmp_vault / "Meal Plans").mkdir(exist_ok=True)
    (tmp_vault / "Recipes").mkdir(exist_ok=True)
    (tmp_vault / "Recipes/Stew.md").write_text("---\ntitle: Stew\nservings: 4\n---\n# Stew\n")
    serving_ledger.create_cook(recipe="Stew", week=WEEK, scale=1.0, servings_produced=4,
                               date=today().isoformat(), meal="dinner",
                               initial_placement_count=1.0)
    week_view.write_week_markdown(WEEK)
    return tmp_vault / "Meal Plans" / f"{WEEK}.md"


def _history(note):
    folder = note.parent / ".history"
    return [p.read_text() for p in folder.iterdir()] if folder.exists() else []


def test_a_typed_meal_is_removed_and_kept_in_history(planned):
    good = planned.read_text()
    typed = good.replace("### Breakfast\n", "### Breakfast\n[[Oats]]\n", 1)
    planned.write_text(typed)
    assert _restore() == [planned.name]
    assert planned.read_text() == good
    assert _history(planned) == [typed]
    assert _restore() == []


def test_a_deleted_meal_comes_back(planned):
    good = planned.read_text()
    planned.write_text(good.replace("[[Stew]] x1\n", ""))
    _restore()
    assert planned.read_text() == good


def test_words_that_change_no_meal_stay(planned):
    noted = planned.read_text().replace("### Notes\n", "### Notes\nBuy flowers\n", 1)
    planned.write_text(noted)
    assert _restore() == []
    assert planned.read_text() == noted


def test_a_note_still_being_typed_is_left_alone(planned):
    planned.write_text("half a thou")
    assert generated_notes.restore_edited() == []
    assert planned.read_text() == "half a thou"


def test_a_week_the_ledger_does_not_own_is_never_touched(planned):
    week = (today() + timedelta(days=14)).strftime("%G-W%V")
    mine = planned.with_name(f"{week}.md")
    mine.write_text("# Mine\n### Dinner\n[[Oats]]\n")
    assert _restore() == []
    assert mine.read_text() == "# Mine\n### Dinner\n[[Oats]]\n"


def test_a_hand_planned_week_holding_a_leftover_is_left_for_the_converter(planned):
    start = today() + timedelta(days=14)
    cook = serving_ledger.cooks_for_week(WEEK)[0]
    serving_ledger.add_placement(cook["id"], "slot", 1.0, start.isoformat(), "lunch")
    mine = planned.with_name(f"{start.strftime('%G-W%V')}.md")
    mine.write_text("# Mine\n### Dinner\n[[Oats]]\n")
    assert mine.name not in _restore()
    assert "[[Oats]]" in mine.read_text()


def test_one_unreadable_note_does_not_stop_the_rest(planned, capsys):
    good = planned.read_text()
    earlier = planned.with_name((today() - timedelta(days=7)).strftime("%G-W%V") + ".md")
    serving_ledger.create_cook(recipe="Stew", week=earlier.stem, scale=1.0, servings_produced=4,
                               date=(today() - timedelta(days=7)).isoformat(), meal="dinner",
                               initial_placement_count=1.0)
    earlier.write_bytes(b"\xff\xfe\x00bad")
    planned.write_text(good.replace("[[Stew]] x1\n", ""))
    assert _restore() == [planned.name]
    assert earlier.name in capsys.readouterr().out


def test_a_fresh_prep_list_stays_fresh(planned):
    planned.write_text(planned.read_text().replace("[[Stew]] x1\n", ""))
    tasks = planned.with_suffix(".tasks.json")
    tasks.write_text("{}")
    os.utime(tasks, (time.time() + 1,) * 2)
    _restore()
    assert tasks.stat().st_mtime >= planned.stat().st_mtime


def test_an_edited_inventory_note_is_rebuilt(planned):
    inventory.refresh_inventory_views()
    stock = inventory.inventory_path()
    good = stock.read_text()
    stock.write_text(good + "\n| moon cheese |\n")
    assert _restore() == ["Inventory.md"]
    assert stock.read_text() == good
