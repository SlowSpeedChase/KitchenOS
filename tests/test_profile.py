"""Parsing the personal food profile out of `My Meal System.md`.

Design constraint that drives every test here: **the note will keep growing.**
The parser therefore extracts only the few sections something consumes
structurally, and hands the whole prose to LLM callers verbatim. A new section
must reach the model without anyone editing this module.
"""
import pytest

from lib import profile as prof

NOTE = """---
type: personal-profile
health_goals: [lower-ldl, prevent-t2d]
---
# My Meal System

Some intro prose.

## The buffer menu — "eat this first"

Keep at least one per row stocked.

### Sweet
- Chocolate chia pudding (chia + soy milk + cocoa) [heart][steady]
- Apple/pear + nut butter [heart]

### Salty / crunchy
- Roasted chickpeas (batch a jar) [heart][steady]
- Handful of pistachios or almonds [heart]

## Building blocks — stock these, then meals are assembly

- **Protein:** canned beans/lentils, tofu, edamame, eggs
- **Smart carbs:** rolled/steel-cut oats, brown rice/quinoa (batch)
- **Crunch & veg:** baby carrots, cucumber, snap peas

## Some Future Section I Add Later

Whatever I feel like writing.
"""


@pytest.fixture
def vault(tmp_vault):
    (tmp_vault / "My Meal System.md").write_text(NOTE, encoding="utf-8")
    return tmp_vault


def test_returns_none_when_the_note_is_absent(tmp_vault):
    """Everything downstream must degrade, not crash, without a profile."""
    assert prof.load_profile() is None


def test_loads_the_note(vault):
    assert prof.load_profile() is not None


def test_prose_carries_the_entire_note(vault):
    """The growth guarantee: unparsed sections still reach the LLM."""
    p = prof.load_profile()
    assert "Some Future Section I Add Later" in p.prose
    assert "Whatever I feel like writing." in p.prose


def test_prose_excludes_the_frontmatter(vault):
    """Frontmatter is machine plumbing; feeding it to a model is noise."""
    assert "type: personal-profile" not in prof.load_profile().prose


def test_reads_health_goals_from_frontmatter(vault):
    assert prof.load_profile().health_goals == ["lower-ldl", "prevent-t2d"]


# --- buffer menu ----------------------------------------------------------

def test_groups_buffer_foods_by_craving_lane(vault):
    lanes = prof.load_profile().buffer_menu
    assert set(lanes) == {"Sweet", "Salty / crunchy"}
    assert len(lanes["Sweet"]) == 2


def test_buffer_items_keep_their_full_text(vault):
    """The parenthetical is the recipe; stripping it loses the useful part."""
    sweet = prof.load_profile().buffer_menu["Sweet"]
    assert "Chocolate chia pudding (chia + soy milk + cocoa)" in sweet[0]


def test_buffer_items_expose_their_health_tags(vault):
    p = prof.load_profile()
    assert p.buffer_tags("Chocolate chia pudding") == {"heart", "steady"}
    assert p.buffer_tags("Handful of pistachios or almonds") == {"heart"}


def test_buffer_menu_prose_is_not_mistaken_for_an_item(vault):
    """"Keep at least one per row stocked." is instruction, not a food."""
    all_items = [i for items in prof.load_profile().buffer_menu.values() for i in items]
    assert not any("Keep at least one" in i for i in all_items)


# --- building blocks ------------------------------------------------------

def test_splits_building_blocks_into_categories_and_items(vault):
    blocks = prof.load_profile().building_blocks
    assert blocks["Protein"] == ["canned beans/lentils", "tofu", "edamame", "eggs"]
    assert "brown rice/quinoa (batch)" in blocks["Smart carbs"]


def test_building_block_categories_keep_their_ampersands(vault):
    assert "Crunch & veg" in prof.load_profile().building_blocks


# --- resilience -----------------------------------------------------------

def test_missing_sections_yield_empty_structures_not_errors(tmp_vault):
    """A half-written profile must still load — it is a personal note."""
    (tmp_vault / "My Meal System.md").write_text(
        "---\n---\n# My Meal System\n\nJust prose so far.\n", encoding="utf-8")
    p = prof.load_profile()
    assert p.buffer_menu == {} and p.building_blocks == {}
    assert "Just prose so far." in p.prose


def test_heading_matching_survives_rewording(tmp_vault):
    """Headings are prose and get edited; matching must not be exact-string."""
    (tmp_vault / "My Meal System.md").write_text(
        "---\n---\n## My buffer menu, revised\n\n### Sweet\n- Berries\n",
        encoding="utf-8")
    assert prof.load_profile().buffer_menu == {"Sweet": ["Berries"]}


def test_prompt_context_is_bounded(vault):
    """Injected into every suggestion prompt, so it cannot grow without limit."""
    ctx = prof.load_profile().prompt_context(max_chars=200)
    assert len(ctx) <= 200


def test_default_cap_carries_a_realistic_note_whole():
    """The real note is ~10k chars; the old 4000 default dropped its back half
    (leftovers, proven wins, dairy, shopping) from every prompt, silently."""
    sections = [f"## Section {i}\n\n" + ("- a real preference line\n" * 18)
                for i in range(25)]
    body = "\n".join(sections) + "\n## Last section\n\n- the end marker\n"
    assert len(body) > 10_000
    ctx = prof.Profile(prose=body).prompt_context()
    assert "the end marker" in ctx


def test_truncation_is_logged(caplog):
    """A cut must be visible; the old cap dropped half the note with no trace."""
    body = "\n\n".join(f"para {i} " + "x" * 80 for i in range(10))
    with caplog.at_level("WARNING", logger="lib.profile"):
        prof.Profile(prose=body).prompt_context(max_chars=300)
    assert "truncated" in caplog.text


# --- dislikes: the one structural consumer of "Vegetables built into meals" ---

def _profile(body: str):
    return prof.Profile(prose=body)


def test_dislikes_reads_the_dislike_bullet():
    p = _profile(
        "## Vegetables built into meals\n\n"
        "- **Dislike:** Bell pepper. Exclude bell peppers from suggested meals. "
        "Do not infer that all other peppers are disliked.\n"
        "- **Standing preference:** Hide vegetables.\n")
    assert p.dislikes() == ["bell pepper"]


def test_dislikes_splits_lists_and_spelling_alternatives():
    p = _profile(
        "## Vegetables built into meals\n\n"
        "- **Dislikes:** Bell peppers, pepperoncini/peperoncini. Exclude them.\n")
    assert p.dislikes() == ["bell pepper", "pepperoncini", "peperoncini"]


def test_dislikes_tolerates_rewording_and_parentheses():
    p = _profile(
        "## Veg I build into meals\n\n"
        "- **Dislike**: bell pepper and pepperoncini (peperoncini) — never suggest these\n")
    assert p.dislikes() == ["bell pepper", "pepperoncini", "peperoncini"]


def test_a_mild_dislike_is_still_a_dislike_but_not_a_hard_one():
    # Listed on both lines: warned about everywhere, filtered nowhere.
    p = _profile(
        "- **Dislike:** Bell pepper and pepperoncini (peperoncini). Exclude pepperoncini.\n"
        "- **Mild dislike:** Bell peppers. Fine to suggest; mention it.\n")
    assert p.dislikes() == ["bell pepper", "pepperoncini", "peperoncini"]
    assert p.mild_dislikes() == ["bell pepper"]


def test_a_food_only_on_the_mild_line_still_warns():
    p = _profile("- **Mild dislikes:** Bell pepper.\n")
    assert p.dislikes() == ["bell pepper"] == p.mild_dislikes()


def test_no_mild_line_means_every_dislike_is_hard():
    assert _profile("- **Dislike:** Bell pepper.\n").mild_dislikes() == []


def test_dislikes_empty_when_no_bullet():
    assert _profile("## Vegetables built into meals\n\n- Eat more.\n").dislikes() == []
