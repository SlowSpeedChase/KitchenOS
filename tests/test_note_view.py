"""Rendering a generated note as HTML."""
from lib import note_view


def test_a_wikilink_becomes_a_recipe_link():
    html = note_view._inline("[[Osso Buco]]")
    assert 'href="/recipe/Osso%20Buco"' in html
    assert ">Osso Buco</a>" in html


def test_a_meal_wikilink_is_not_rendered_as_a_recipe_link():
    """`[[Meal: X]]` is a plate, and `/recipe/Meal%3A%20X` is a guaranteed 404.

    Legacy weeks still carry this form (rebuild_meal_plan_markdown writes it),
    so the link was dead wherever such a plan was viewed as a note. There is no
    plate page to point at, so it renders as plain text rather than a control
    that cannot be honoured — the same posture the button renderer takes.
    """
    html = note_view._inline("[[Meal: Osso Buco Plate]]")
    assert "/recipe/Meal" not in html
    assert "Osso Buco Plate" in html
    assert "<a " not in html


def test_a_meal_wikilink_with_an_alias_keeps_its_label():
    html = note_view._inline("[[Meal: Osso Buco Plate|Sunday plate]]")
    assert "Sunday plate" in html
    assert "<a " not in html


def test_note_content_still_cannot_inject_markup():
    html = note_view._inline("[[Meal: <script>alert(1)</script>]]")
    assert "<script>" not in html


INV_NOTE = """## Need to purchase

- [ ] 1 can black beans

## Inventory matches — verify

<!-- These ingredients matched inventory and are excluded from Reminders. -->

- 2 bags frozen fire-roasted corn → frozen corn (1 ea) — related item; verify amount and form
- 14.5 oz chicken broth → Chicken broth (1 ct) — package quantity unknown; verify amount
- 2 cup rice → jasmine rice (1 cup) — exact match; 1 cup still needed
- 1 lb chicken → chicken thighs (2 lb) — exact match; enough recorded
- Assumed on hand — small amounts from packages you have: chili powder, garlic powder
"""


def test_inventory_matches_render_as_badged_rows():
    html = note_view.render(INV_NOTE)
    assert '<ul class="inv">' in html
    assert "Already in your kitchen" in html
    assert 'class="badge badge-check">Similar item<' in html
    assert 'class="badge badge-check">Check amount<' in html
    assert 'class="badge badge-buy">Buy 1 cup more<' in html
    assert 'class="badge badge-ok">Covered<' in html
    assert "You have: frozen corn" in html
    # "1 ct" says nothing a person can use, so it is dropped.
    assert "1 ct" not in html
    assert '<span class="chip">garlic powder</span>' in html


def test_inventory_section_hides_the_storage_comment():
    html = note_view.render(INV_NOTE)
    assert "&lt;!--" not in html
    assert "excluded from Reminders" not in html


def test_purchase_checklist_is_untouched_by_inventory_styling():
    html = note_view.render(INV_NOTE)
    head = html.split("Already in your kitchen")[0]
    assert '<ul class="tasks">' in head and "black beans" in head
    assert "badge" not in head


def test_unparseable_inventory_line_still_shows():
    html = note_view.render("## Inventory matches — verify\n\n- something odd\n")
    assert "something odd" in html


def test_inventory_rows_cannot_inject_markup():
    html = note_view.render(
        "## Inventory matches — verify\n\n- <b>x</b> → <i>y</i> (1 cup) — exact match; enough recorded\n")
    assert "<b>" not in html and "<i>" not in html


def test_shopping_rows_carry_their_item_id_for_the_checkboxes():
    html = note_view.render(
        "- [ ] 1 lime <!-- kitchenos-item:gen:abc123 -->\n"
        "- [x] milk <!-- kitchenos-item:manual:m-1 -->\n")
    assert '<li data-row-id="gen:abc123">' in html
    assert 'class="done" data-row-id="manual:m-1"' in html
    assert "kitchenos-item" not in html
