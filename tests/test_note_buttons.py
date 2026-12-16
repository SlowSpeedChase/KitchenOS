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


RECIPE = ("---\ntitle: Mac & Cheese\n---\n\n> [!tools]- Tools\n> ```button\n> name Add to Meal Plan\n"
          "> type link\n> action http://chases-mac-mini.taila69703.ts.net:5001/add-to-meal-plan?recipe=x\n"
          "> ```\n\n# Mac & Cheese\n\nSee http://localhost:5001/notes\n")


def test_plan_button_is_first_and_safe_to_add_twice():
    once = note_buttons.with_plan_button(RECIPE, "Mac & Cheese.md")
    assert once.startswith('---\ntitle: Mac & Cheese\n---\n\n<a class="kitchenos-plan" ')
    assert "add-to-meal-plan?recipe=Mac%20%26%20Cheese.md" in once
    assert once.endswith(RECIPE.split("---\n\n", 1)[1])
    assert note_buttons.with_plan_button(once, "Mac & Cheese.md") == once


def test_a_renamed_recipe_gets_a_current_button():
    old = note_buttons.with_plan_button(RECIPE, "Old.md")
    new = note_buttons.with_plan_button(old, "New.md")
    assert new.count("kitchenos-plan") == 1 and "recipe=New.md" in new


def test_a_note_without_frontmatter_is_left_alone():
    assert note_buttons.with_plan_button("# Just text\n", "A.md") == "# Just text\n"


def test_a_filename_cannot_break_out_of_the_link():
    line = note_buttons.plan_it('A "><script>.md')
    assert "<script>" not in line and line.count('"') == 6


def test_script_previews_then_updates_only_buttons(tmp_path, monkeypatch):
    import os
    from scripts import add_plan_buttons
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    (tmp_path / "Recipes").mkdir()
    note, grid = tmp_path / "Recipes/Mac & Cheese.md", tmp_path / "Recipes/Mac & Cheese.grid.json"
    note.write_text(RECIPE)
    grid.write_text("{}")
    os.utime(note, (1000, 1000))
    assert add_plan_buttons.run(apply=False) == (["Mac & Cheese.md"], [])
    assert note.read_text() == RECIPE
    add_plan_buttons.run(apply=True)
    text = note.read_text()
    assert "> action https://chases-mac-mini.taila69703.ts.net:8445/add-to-meal-plan" in text
    assert "See http://localhost:5001/notes" in text, "the recipe's own words are not ours to edit"
    assert grid.stat().st_mtime >= note.stat().st_mtime, "the cached card layout went stale"
    assert list((tmp_path / "Recipes/.history").iterdir())
    assert add_plan_buttons.run(apply=True) == ([], [])


def test_the_button_changes_nothing_the_recipe_parser_reads():
    from lib.recipe_parser import parse_recipe_body, parse_recipe_file
    before, after = (parse_recipe_file(t) for t in
                     (RECIPE, note_buttons.with_plan_button(RECIPE, "Mac & Cheese.md")))
    assert before["frontmatter"] == after["frontmatter"]
    assert parse_recipe_body(before["body"]) == parse_recipe_body(after["body"])


def test_a_button_on_the_old_port_moves_and_nothing_else_does():
    """Over Tailscale the portless address answers 404 to every page."""
    old = "https://chases-mac-mini.taila69703.ts.net"
    note = (f"See {old}/notes\n```button\nname Shopping List\ntype link\n"
            f"action {old}/current/shopping-list?week=2026-W51\n```\n")
    new = note_buttons.modernize(note)
    assert f"action {old}:8445/current/shopping-list?week=2026-W51" in new
    assert f"See {old}/notes" in new
    assert note_buttons.modernize(new) == new
