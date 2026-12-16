"""Tests for recipe parser module"""
import tempfile
from pathlib import Path
from lib.recipe_parser import (
    extract_ingredients_section,
    extract_my_notes,
    extract_video_id,
    find_existing_recipe,
    parse_recipe_body,
    parse_recipe_file,
)


def test_phase_headings_preserve_one_flat_global_order():
    body = """## Instructions

### Prep or Flavor Base

1. Chop onions.

   Keep the pieces small.

### Cook

1. Simmer.

### Finish and Taste

1. Add lemon.

### Freeze and Store

1. Cool and freeze.

### Reheat

1. Warm gently.

## Notes

1. This is not a cooking step.
"""
    parsed = parse_recipe_body(body)
    assert parsed["instructions"] == [
        {"step": 1, "text": "Chop onions.\n\n   Keep the pieces small.", "time": None, "phase": "prep_or_flavor_base"},
        {"step": 2, "text": "Simmer.", "time": None, "phase": "cook"},
        {"step": 3, "text": "Add lemon.", "time": None, "phase": "finish_and_taste"},
        {"step": 4, "text": "Cool and freeze.", "time": None, "phase": "freeze_and_store"},
        {"step": 5, "text": "Warm gently.", "time": None, "phase": "reheat"},
    ]
    assert parsed["instruction_phases"]["cook"] == [
        {"step": 2, "text": "Simmer.", "time": None, "phase": "cook"}
    ]


def test_legacy_instructions_keep_their_current_shape():
    body = "## Instructions\n\n2. Mix.\n\n5. Bake.\n\n## Notes\n\nKeep cold."
    assert parse_recipe_body(body) == {
        "ingredients": [], "description": "", "video_tips": [],
        "instructions": [
            {"step": 2, "text": "Mix.", "time": None},
            {"step": 5, "text": "Bake.", "time": None},
        ],
    }


def test_parse_instruction_phases_groups_repeated_headings_without_reordering():
    from lib import recipe_parser

    parse_phases = getattr(recipe_parser, "parse_instruction_phases", None)
    assert callable(parse_phases), "phase parsing interface is missing"
    phases = parse_phases("""## Instructions

### Cook

1. Simmer.

### Reheat

1. Warm.

### Cook

1. Sear.
""")
    assert phases == {
        "cook": [
            {"step": 1, "text": "Simmer.", "time": None, "phase": "cook"},
            {"step": 3, "text": "Sear.", "time": None, "phase": "cook"},
        ],
        "reheat": [{"step": 2, "text": "Warm.", "time": None, "phase": "reheat"}],
    }
    assert parse_phases("## Instructions\n\n1. Mix.") == {}
    assert parse_phases("# No instructions") == {}


def test_unclassified_heading_does_not_inherit_a_canonical_phase():
    parsed = parse_recipe_body("""## Instructions

1. Read the recipe.

### Cook

1. Simmer.

### Instructions

1. Check the source.
""")
    assert parsed["instructions"] == [
        {"step": 1, "text": "Read the recipe.", "time": None},
        {"step": 2, "text": "Simmer.", "time": None, "phase": "cook"},
        {"step": 3, "text": "Check the source.", "time": None},
    ]
    assert list(parsed["instruction_phases"]) == ["cook"]


def test_parse_recipe_file_extracts_frontmatter():
    """Should extract frontmatter as dict"""
    content = '''---
title: "Pasta Aglio e Olio"
source_url: "https://www.youtube.com/watch?v=bJUiWdM__Qw"
servings: 2
---

# Pasta Aglio e Olio

Content here
'''
    result = parse_recipe_file(content)

    assert result['frontmatter']['title'] == 'Pasta Aglio e Olio'
    assert result['frontmatter']['source_url'] == 'https://www.youtube.com/watch?v=bJUiWdM__Qw'
    assert result['frontmatter']['servings'] == 2


def test_parse_recipe_file_extracts_body():
    """Should extract body content after frontmatter"""
    content = '''---
title: "Test"
---

# Test Recipe

Some content here.
'''
    result = parse_recipe_file(content)

    assert '# Test Recipe' in result['body']
    assert 'Some content here.' in result['body']


def test_extract_my_notes_returns_notes_section():
    """Should extract content after ## My Notes heading"""
    content = '''# Recipe

## Ingredients

- flour

## My Notes

This is my personal note.
I added extra garlic.
'''
    notes = extract_my_notes(content)

    assert 'This is my personal note.' in notes
    assert 'I added extra garlic.' in notes


def test_extract_my_notes_returns_empty_when_missing():
    """Should return empty string if no My Notes section"""
    content = '''# Recipe

## Ingredients

- flour
'''
    notes = extract_my_notes(content)

    assert notes == ''


def test_extract_my_notes_preserves_formatting():
    """Should preserve markdown formatting in notes"""
    content = '''## My Notes

- Item 1
- Item 2

**Bold text** and *italic*
'''
    notes = extract_my_notes(content)

    assert '- Item 1' in notes
    assert '**Bold text**' in notes


def test_extract_video_id_from_watch_url():
    """Should extract video ID from standard YouTube URL"""
    url = "https://www.youtube.com/watch?v=bJUiWdM__Qw"

    video_id = extract_video_id(url)

    assert video_id == "bJUiWdM__Qw"


def test_extract_video_id_from_short_url():
    """Should extract video ID from youtu.be URL"""
    url = "https://youtu.be/bJUiWdM__Qw"

    video_id = extract_video_id(url)

    assert video_id == "bJUiWdM__Qw"


def test_extract_video_id_from_shorts_url():
    """47 recipes went without a photo because a Shorts link was not recognised."""
    assert extract_video_id("https://youtube.com/shorts/Se5j94VmC-M?si=x") == "Se5j94VmC-M"
    assert extract_video_id("https://m.youtube.com/shorts/LQKH5KgK0h0") == "LQKH5KgK0h0"


def test_extract_video_id_with_extra_params():
    """Should extract video ID even with extra URL params"""
    url = "https://www.youtube.com/watch?v=bJUiWdM__Qw&t=120"

    video_id = extract_video_id(url)

    assert video_id == "bJUiWdM__Qw"


def test_find_existing_recipe_finds_match():
    """Should find recipe file with matching video ID"""
    with tempfile.TemporaryDirectory() as tmpdir:
        recipes_dir = Path(tmpdir)
        recipe = recipes_dir / "2026-01-07-pasta.md"
        recipe.write_text('''---
title: "Pasta"
source_url: "https://www.youtube.com/watch?v=bJUiWdM__Qw"
---

# Pasta
''')
        result = find_existing_recipe(recipes_dir, "bJUiWdM__Qw")
        assert result == recipe


def test_find_existing_recipe_returns_none_when_not_found():
    """Should return None when no matching recipe exists"""
    with tempfile.TemporaryDirectory() as tmpdir:
        recipes_dir = Path(tmpdir)
        result = find_existing_recipe(recipes_dir, "nonexistent123")
        assert result is None


def test_find_existing_recipe_ignores_history_folder():
    """Should not search in .history directory"""
    with tempfile.TemporaryDirectory() as tmpdir:
        recipes_dir = Path(tmpdir)
        history_dir = recipes_dir / ".history"
        history_dir.mkdir()
        backup = history_dir / "2026-01-07-pasta.md"
        backup.write_text('''---
source_url: "https://www.youtube.com/watch?v=bJUiWdM__Qw"
---
''')
        result = find_existing_recipe(recipes_dir, "bJUiWdM__Qw")
        assert result is None


# ---- Grouped ingredient sections (regression) ----

GROUPED_BODY = """# Spiced Chicken

> A chicken with a rub.

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 2 | lb | chicken thighs |

### For the spice rub

| Amount | Unit | Ingredient |
|--------|------|------------|
| 1 | tsp | paprika |
| 1 | tsp | cumin |

#### Optional heat

| Amount | Unit | Ingredient |
|--------|------|------------|
| 1 | pinch | cayenne |

## Instructions

1. Rub the chicken.
2. Roast it.

## Notes

Do not let this leak into the ingredients.
"""


def test_grouped_ingredient_sections_are_all_parsed():
    """REGRESSION: everything after the first blank line used to vanish.

    parse_recipe_body matched one *contiguous* run of table rows, so a recipe
    whose ingredients are grouped under sub-headings kept only the first group —
    the spices silently didn't exist for the recipe page, the grid card, the
    shopping list or the suggester's ingredient overlap.
    """
    items = [i["item"] for i in parse_recipe_body(GROUPED_BODY)["ingredients"]]
    assert items == ["chicken thighs", "paprika", "cumin", "cayenne"]


def test_ingredients_section_stops_at_the_next_h2():
    """Sub-headings stay inside the section; a sibling h2 ends it."""
    section = extract_ingredients_section(GROUPED_BODY)
    assert "cayenne" in section
    assert "Roast it" not in section
    assert "leak into the ingredients" not in section


def test_ingredients_parse_without_a_blank_line_after_the_heading():
    """REGRESSION: a table not preceded by exactly one blank line yielded zero rows."""
    body = (
        "## Ingredients\n"
        "| Amount | Unit | Ingredient |\n"
        "|---|---|---|\n"
        "| 1 | tsp | salt |\n"
        "\n## Instructions\n\n1. Season.\n"
    )
    items = [i["item"] for i in parse_recipe_body(body)["ingredients"]]
    assert items == ["salt"]


def test_grouped_sections_do_not_break_instructions():
    steps = parse_recipe_body(GROUPED_BODY)["instructions"]
    assert [s["step"] for s in steps] == [1, 2]


def test_no_ingredients_section_returns_empty():
    assert extract_ingredients_section("# Just a title\n\n## Instructions\n\n1. Go.\n") == ""
    assert parse_recipe_body("# Nothing\n")["ingredients"] == []


class TestBlockListsAndQuoting:
    """The hand parser was blind to block-style lists.

    `line.strip()` before matching `^(\\w+):` means an indented `  - item` is
    read as a top-level key that doesn't match, and the key itself (`tags:`
    with nothing after it) fell through to the string branch as ''. Every one
    of the 252 corpus files therefore reported tags='' and cssclasses='',
    8 reported equipment='' and 1 dietary='' — the whole value, invisible.

    No consumer reads those keys through this parser today, so this was latent
    rather than live. It is fixed here because "the schema is validated against
    a different view of the file than one of its own producers" is exactly how
    the last three data bugs in this repo started.
    """

    def _fm(self, fm_text):
        from lib.recipe_parser import parse_recipe_file
        return parse_recipe_file(f"---\n{fm_text}\n---\n\nbody\n")["frontmatter"]

    def test_a_block_list_is_read_as_a_list(self):
        assert self._fm("tags:\n  - asian-inspired\n  - noodle-dish")["tags"] == [
            "asian-inspired", "noodle-dish"
        ]

    def test_a_block_list_of_quoted_items_drops_the_quotes(self):
        assert self._fm('dietary:\n  - "Low Calorie"\n  - "High Protein"')["dietary"] == [
            "Low Calorie", "High Protein"
        ]

    def test_an_empty_block_list_key_is_an_empty_list(self):
        assert self._fm("tags:\nservings: 4")["tags"] == []

    def test_a_block_list_does_not_swallow_the_next_key(self):
        fm = self._fm("tags:\n  - a\n  - b\nservings: 4\ntitle: X")
        assert fm["tags"] == ["a", "b"]
        assert fm["servings"] == 4
        assert fm["title"] == "X"

    def test_a_flow_list_still_works(self):
        assert self._fm('meal_occasion: ["dinner", "lunch"]')["meal_occasion"] == [
            "dinner", "lunch"
        ]

    def test_numeric_flow_list_items_become_numbers(self):
        """yaml.safe_load reads peak_months as ints; so must this."""
        assert self._fm("peak_months: [9, 10, 11]")["peak_months"] == [9, 10, 11]

    def test_numeric_block_list_items_become_numbers(self):
        assert self._fm("peak_months:\n  - 9\n  - 10")["peak_months"] == [9, 10]

    def test_a_single_quoted_value_drops_its_quotes(self):
        assert self._fm("video_title: 'Babish: Pasta Aglio e Olio'")["video_title"] == (
            "Babish: Pasta Aglio e Olio"
        )

    def test_a_double_quoted_value_still_drops_its_quotes(self):
        assert self._fm('title: "Chili"')["title"] == "Chili"

    def test_a_date_stays_a_string(self):
        """Deliberate divergence from yaml.safe_load, which returns a date object.

        Every consumer treats date_added and last_cooked as ISO strings; making
        them dates here would change 252 files' worth of behaviour for no gain.
        """
        assert self._fm("date_added: 2026-01-09")["date_added"] == "2026-01-09"

    def test_an_indented_key_is_not_read_as_top_level(self):
        """A nested mapping's child must not masquerade as a real key."""
        fm = self._fm("nutrition_extra:\n  calories: 100\nservings: 4")
        assert "calories" not in fm
        assert fm["servings"] == 4


class TestFlowListRespectsQuotes:
    """A comma inside a quoted flow-list item is part of the item.

    Splitting on `,` turned `["large, well-seasoned cast-iron skillet"]` into
    `['"large', 'well-seasoned cast-iron skillet"']` — two items, both with a
    stray quote. Ten corpus recipes have equipment lists like this.
    """

    def _fm(self, fm_text):
        from lib.recipe_parser import parse_recipe_file
        return parse_recipe_file(f"---\n{fm_text}\n---\n\nbody\n")["frontmatter"]

    def test_a_quoted_item_containing_a_comma_stays_one_item(self):
        got = self._fm('equipment: ["medium bowl", "large, well-seasoned skillet", "spoon"]')
        assert got["equipment"] == ["medium bowl", "large, well-seasoned skillet", "spoon"]

    def test_a_single_quoted_item_containing_a_comma_stays_one_item(self):
        got = self._fm("equipment: ['oven, microwave', 'blender']")
        assert got["equipment"] == ["oven, microwave", "blender"]

    def test_unquoted_items_still_split(self):
        assert self._fm("equipment: [oven, microwave]")["equipment"] == ["oven", "microwave"]

    def test_a_trailing_comma_does_not_add_an_empty_item(self):
        assert self._fm('equipment: ["oven", ]')["equipment"] == ["oven"]

    def test_numbers_still_coerce_inside_a_mixed_list(self):
        assert self._fm('peak_months: [9, "10", 11]')["peak_months"] == [9, "10", 11]


class TestGroupHeaderRowsAreNotIngredients:
    """A bolded, quantity-less row labels the group below it — it is not food.

    `lib/epub_parser.py` knows this: `SUBHEAD_MARKER` tags every group header it
    parses, and `import_epub.py:178` filters on it. But the marker lives only in
    memory — the recipe is written as a *flat* markdown table (the template has
    no other way to render a group), so the fact is gone by the time anything
    reads the file back. 123 rows across the cookbook imports therefore reach the
    nutrition engine as ingredients named `**for serving**`, `**sauce**` and
    `**salad**`, resolve to nothing, and drag `nutrition_coverage` down for every
    recipe that groups its ingredients.

    Every consumer of `parse_ingredient_table` is a data consumer — the nutrition
    engine, the shopping list, `clean_ingredients`, the migrations, and
    `parse_recipe_body` (which feeds `recipe_index`, so the suggester, Cook Now
    and Use It Up too). None of them want a header row, and `/recipe/<name>`
    paints one red as "not in stock". Dropping it here fixes all of them at once,
    while the markdown file keeps the row so Obsidian still renders the group.
    """

    def _rows(self, table):
        from lib.recipe_parser import parse_ingredient_table
        return parse_ingredient_table(table)

    def test_a_bolded_quantityless_row_is_dropped(self):
        table = (
            "| Amount | Unit | Ingredient |\n"
            "|--------|------|------------|\n"
            "| | | **for serving** |\n"
            "| 2 | tbsp | olive oil |\n"
        )
        assert [r["item"] for r in self._rows(table)] == ["olive oil"]

    def test_the_ingredients_around_a_header_survive(self):
        table = (
            "| Amount | Unit | Ingredient |\n"
            "|--------|------|------------|\n"
            "| 1 | lb | chicken thighs |\n"
            "| | | **for the spice rub** |\n"
            "| 2 | tsp | smoked paprika |\n"
        )
        assert [r["item"] for r in self._rows(table)] == ["chicken thighs", "smoked paprika"]

    def test_a_bolded_row_that_carries_an_amount_is_still_an_ingredient(self):
        """Bold alone doesn't make it a header — a quantity means it's food."""
        table = (
            "| Amount | Unit | Ingredient |\n"
            "|--------|------|------------|\n"
            "| 2 | tbsp | **flaky sea salt** |\n"
        )
        assert [r["item"] for r in self._rows(table)] == ["**flaky sea salt**"]

    def test_an_unbolded_quantityless_row_is_still_an_ingredient(self):
        """Plenty of real ingredients carry no amount ("salt, to taste")."""
        table = (
            "| Amount | Unit | Ingredient |\n"
            "|--------|------|------------|\n"
            "| | | kosher salt, to taste |\n"
        )
        assert [r["item"] for r in self._rows(table)] == ["kosher salt, to taste"]
