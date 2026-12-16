"""The buttons in generated notes must work on an iPad, so they open the website."""
import pytest

from lib import note_buttons, note_view

OLD_PLAN = ("```button\nname Generate Shopping List\ntype link\n"
            "action kitchenos://generate-shopping-list?week=2026-W31\n```")
OLD_LIST = ("```button\nname Add Ingredients\ntype command\n"
            "action QuickAdd: Add Ingredients to Shopping List\n```\n\n"
            "```button\nname Send to Reminders\ntype link\n"
            "action kitchenos://send-to-reminders?week=2026-W31\n```")


def test_buttons_open_the_website(monkeypatch):
    monkeypatch.setenv("KITCHENOS_WEB_BASE_URL", "https://kitchen.test")
    assert ("action https://kitchen.test/current/shopping-list?week=2026-W31"
            in note_buttons.shopping_list("2026-W31"))


@pytest.mark.parametrize("lines,cls", [
    (note_buttons.shopping_list("2026-W31"), "gen"),
    (note_buttons.send_to_reminders("2026-W31"), "remind"),
])
def test_website_still_turns_them_into_working_buttons(lines, cls):
    html = note_view.render("\n".join(lines), week="2026-W40")
    assert f'<button class="{cls}" data-week="2026-W31">' in html


def test_other_web_buttons_are_not_mistaken_for_ours():
    md = "```button\naction https://evil.test/elsewhere?week=2026-W31\n```"
    assert note_view.render(md, week="2026-W31").strip() == ""


def test_old_notes_are_updated_in_place():
    plan = f"# Plan\n\n{OLD_PLAN}\n\n## Monday\n[[Stew]] x2\n"
    new = note_buttons.modernize(plan)
    assert "kitchenos://" not in new
    assert "\n".join(note_buttons.shopping_list("2026-W31")) in new
    assert new.startswith("# Plan\n\n") and new.endswith("\n\n## Monday\n[[Stew]] x2\n")
    assert note_buttons.modernize(new) == new


def test_old_shopping_buttons_become_one():
    new = note_buttons.modernize(f"- [ ] milk\n\n{OLD_LIST}\n")
    assert new == "- [ ] milk\n\n" + "\n".join(
        note_buttons.send_to_reminders("2026-W31")) + "\n"


def test_unrelated_buttons_survive():
    md = "```button\nname Mine\ntype link\naction https://example.com\n```\n"
    assert note_buttons.modernize(md) == md


def test_no_writer_produces_a_dead_button():
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    for rel in ("lib/week_view.py", "lib/meal_plan_parser.py",
                "templates/meal_plan_template.py", "templates/shopping_list_template.py"):
        assert "kitchenos://" not in (repo / rel).read_text(encoding="utf-8"), rel
