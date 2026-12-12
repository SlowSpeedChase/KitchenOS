"""Tests for shopping list generator."""

import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

from lib.shopping_list_generator import (
    generate_shopping_list,
    parse_week_string,
    extract_recipe_links,
    multiply_ingredients,
    slugify,
    find_recipe_file,
    extract_ingredient_table,
    load_recipe_ingredients,
    parse_shopping_list_file,
    MEAL_PLANS_PATH,
    RECIPES_PATH,
    SHOPPING_LISTS_PATH,
    compute_lines,
    shopping_sections,
)


def test_generate_shopping_list_returns_dict():
    """Generator returns structured result."""
    result = generate_shopping_list("2026-W04")
    assert isinstance(result, dict)
    # Either success with items or failure with error
    assert "success" in result
    if result["success"]:
        assert "items" in result
    else:
        assert "error" in result


def test_generate_shopping_list_invalid_format():
    """Invalid week format returns error."""
    result = generate_shopping_list("2026-04")
    assert result["success"] is False
    assert "Invalid week format" in result["error"]


def test_parse_week_string_valid():
    """Valid week string returns path."""
    # Only works if file exists - this is an integration test
    try:
        path = parse_week_string("2026-W04")
        assert path == MEAL_PLANS_PATH / "2026-W04.md"
    except ValueError:
        pytest.skip("No meal plan for 2026-W04")


def test_parse_week_string_invalid_format():
    """Invalid format raises ValueError."""
    with pytest.raises(ValueError, match="Invalid week format"):
        parse_week_string("2026-04")


def test_parse_week_string_missing_file():
    """Missing file raises ValueError."""
    with pytest.raises(ValueError, match="Meal plan not found"):
        parse_week_string("1999-W01")


def test_extract_recipe_links():
    """Extracts wiki links from content."""
    content = "# Meal\n## Monday\n[[pasta]]\n[[salad]]\n"

    with patch.object(Path, 'read_text', return_value=content):
        links = extract_recipe_links(Path("/fake/path.md"))

    assert links == [("pasta", 1), ("salad", 1)]


def test_extract_recipe_links_with_multiplier():
    """Extracts wiki links with servings multiplier."""
    content = "# Meal\n## Monday\n[[pasta]] x2\n[[salad]]\n[[soup]] x3\n"

    with patch.object(Path, 'read_text', return_value=content):
        links = extract_recipe_links(Path("/fake/path.md"))

    assert links == [("pasta", 2), ("salad", 1), ("soup", 3)]


def test_extract_recipe_links_empty():
    """Returns empty list when no links."""
    content = "# Meal\n## Monday\nNo recipes yet\n"

    with patch.object(Path, 'read_text', return_value=content):
        links = extract_recipe_links(Path("/fake/path.md"))

    assert links == []


def test_extract_recipe_links_expands_meal(tmp_path, monkeypatch):
    """Meal links resolve to their sub-recipes."""
    from lib.meal_loader import Meal, SubRecipe, save_meal

    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    save_meal(Meal(
        name="Salmon Dinner",
        sub_recipes=[
            SubRecipe(recipe="Pan-Seared Salmon", servings=1),
            SubRecipe(recipe="Asparagus", servings=2),
        ],
    ))

    plan_path = tmp_path / "plan.md"
    plan_path.write_text("## Monday\n[[Meal: Salmon Dinner]]\n[[Garlic Bread]]\n")
    links = extract_recipe_links(plan_path)
    assert ("Pan-Seared Salmon", 1) in links
    assert ("Asparagus", 2) in links
    assert ("Garlic Bread", 1) in links


def test_extract_recipe_links_meal_multiplier_propagates(tmp_path, monkeypatch):
    """`[[Meal: X]] x2` doubles every sub-recipe's servings."""
    from lib.meal_loader import Meal, SubRecipe, save_meal

    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    save_meal(Meal(
        name="Burrito Night",
        sub_recipes=[SubRecipe(recipe="Beans", servings=1), SubRecipe(recipe="Rice", servings=3)],
    ))
    plan_path = tmp_path / "plan.md"
    plan_path.write_text("[[Meal: Burrito Night]] x2\n")
    links = extract_recipe_links(plan_path)
    assert ("Beans", 2) in links
    assert ("Rice", 6) in links


def test_extract_recipe_links_unknown_meal_passes_through(tmp_path, monkeypatch):
    """Missing meal definition emits the meal name itself so warning surfaces."""
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    plan_path = tmp_path / "plan.md"
    plan_path.write_text("[[Meal: Phantom Meal]]\n")
    assert extract_recipe_links(plan_path) == [("Phantom Meal", 1)]


def test_slugify():
    """Slugify converts text to lowercase slug."""
    assert slugify("Pasta Aglio e Olio") == "pasta-aglio-e-olio"
    assert slugify("Lu Rou Fan") == "lu-rou-fan"


def test_slugify_special_chars():
    """Slugify handles special characters."""
    assert slugify("Test!@#Recipe") == "test-recipe"
    assert slugify("--multiple---dashes--") == "multiple-dashes"


def test_generate_shopping_list_includes_lines(tmp_path, monkeypatch):
    """Result includes structured `lines` field with per-ingredient records."""
    from lib import shopping_list_generator as slg

    plan = tmp_path / "Meal Plans"
    plan.mkdir()
    (plan / "2026-W04.md").write_text("## Monday\n### Dinner\n[[Test Pasta]]\n")
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plan)
    monkeypatch.setattr(slg, "load_recipe_ingredients",
                        lambda name: ([{"amount": "1", "unit": "cup", "item": "flour"}], None))

    result = slg.generate_shopping_list("2026-W04")
    assert result["success"] is True
    assert "lines" in result
    assert len(result["lines"]) == 1
    line = result["lines"][0]
    assert line["item"] == "flour"
    assert line["needed"] == {"amount": "1", "unit": "cup"}
    assert line["from_pantry"] is None
    assert line["to_buy"] == {"amount": "1", "unit": "cup"}


def test_generate_shopping_list_with_pantry_splits_lines(tmp_path, monkeypatch):
    """When pantry covers a line, `to_buy` is None and `items` excludes it."""
    from lib import shopping_list_generator as slg

    plan = tmp_path / "Meal Plans"
    plan.mkdir()
    (plan / "2026-W04.md").write_text("## Monday\n### Dinner\n[[Test Pasta]]\n")
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plan)
    monkeypatch.setattr(slg, "load_recipe_ingredients", lambda name: ([
        {"amount": "1", "unit": "cup", "item": "flour"},
        {"amount": "2", "unit": "tbsp", "item": "olive oil"},
    ], None))

    pantry = [{"item": "flour", "amount": "10", "unit": "cup"}]
    result = slg.generate_shopping_list("2026-W04", pantry=pantry)
    assert result["success"] is True
    by_item = {line["item"]: line for line in result["lines"]}
    assert by_item["flour"]["to_buy"] is None
    assert by_item["flour"]["from_pantry"] == {"amount": "1", "unit": "cup"}
    assert by_item["olive oil"]["to_buy"] == {"amount": "2", "unit": "tbsp"}
    # `items` reflects only what still needs purchasing
    assert any("olive oil" in s for s in result["items"])
    assert not any("flour" in s for s in result["items"])


def test_generated_items_contract_excludes_every_inventory_match(tmp_path, monkeypatch):
    """Every consumer of `items` gets the Reminders-safe purchase list."""
    from lib import shopping_list_generator as slg

    plan = tmp_path / "Meal Plans"
    plan.mkdir()
    meal_plan = plan / "2026-W04.md"
    meal_plan.write_text("## Monday\n### Dinner\n[[Test Pasta]]\n")
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plan)
    monkeypatch.setattr(slg, "load_recipe_ingredients", lambda name: ([
        {"amount": "1", "unit": "cup", "item": "flour"},
        {"amount": "0.33", "unit": "cup", "item": "shelled pistachios"},
    ], None))

    result = slg.generate_shopping_list(
        "2026-W04",
        pantry=[{"item": "Pistachios", "amount": "1", "unit": "ct"}],
    )

    assert result["items"] == ["1 cup flour"]
    assert result["purchase_items"] == result["items"]
    pistachio = next(line for line in result["lines"]
                     if line["item"] == "shelled pistachios")
    assert pistachio["needed_display"] == "0.33 cup shelled pistachios"
    assert pistachio["to_buy_display"] == "0.33 cup shelled pistachios"
    assert "Pistachios (1 ct)" in pistachio["inventory_match_note"]


def test_generate_shopping_list_no_recipes(tmp_path, monkeypatch):
    """Returns error when meal plan has no recipes."""
    from lib import shopping_list_generator as slg

    plan = tmp_path / "Meal Plans"
    plan.mkdir()
    (plan / "2026-W04.md").write_text("# Empty Meal Plan\n")
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plan)

    result = slg.generate_shopping_list("2026-W04")
    assert result["success"] is False
    assert "No recipes found" in result["error"]


# Tests for multiply_ingredients

def test_multiply_ingredients_scales_amounts():
    """Multiplier scales ingredient amounts."""
    ingredients = [
        {"amount": "1", "unit": "cup", "item": "rice"},
        {"amount": "2", "unit": "tbsp", "item": "oil"},
    ]
    result = multiply_ingredients(ingredients, 2)

    assert result[0]["amount"] == "2"
    assert result[1]["amount"] == "4"


def test_multiply_ingredients_no_op_for_one():
    """Multiplier of 1 returns original list."""
    ingredients = [{"amount": "1", "unit": "cup", "item": "rice"}]
    result = multiply_ingredients(ingredients, 1)
    assert result is ingredients  # same object, not a copy


def test_multiply_ingredients_handles_decimal():
    """Multiplier works with decimal amounts."""
    ingredients = [{"amount": "0.5", "unit": "cup", "item": "flour"}]
    result = multiply_ingredients(ingredients, 3)
    assert result[0]["amount"] == "1.5"


def test_multiply_ingredients_handles_no_amount():
    """Multiplier preserves ingredients without parseable amounts."""
    ingredients = [{"amount": "", "unit": "to taste", "item": "salt"}]
    result = multiply_ingredients(ingredients, 2)
    assert result[0]["amount"] == ""
    assert result[0]["item"] == "salt"


def test_multiply_ingredients_repairs_embedded_one_scoop_quantity():
    ingredients = [
        {"amount": "1", "unit": "whole", "item": "one scoop protein powder"},
    ]

    result = multiply_ingredients(ingredients, 5)

    assert result == [
        {"amount": "5", "unit": "scoop", "item": "protein powder"},
    ]


def test_compute_lines_excludes_water_and_ice_from_purchase_demand():
    from lib.shopping_list_generator import compute_lines

    lines = compute_lines([
        {"amount": "2", "unit": "cup", "item": "water"},
        {"amount": "1", "unit": "cup", "item": "ice"},
        {"amount": "3", "unit": "cloves", "item": "garlic"},
    ])

    assert [(line["item"], line["status"], line["to_buy"]) for line in lines] == [
        ("water", "excluded", None),
        ("ice", "excluded", None),
        ("garlic", "buy", {"amount": "3", "unit": "cloves"}),
    ]


# Tests for find_recipe_file

def test_find_recipe_file_exact_match():
    """Finds recipe by exact name."""
    with patch.object(Path, 'exists', return_value=True):
        result = find_recipe_file("Pasta Carbonara")
        assert result == RECIPES_PATH / "Pasta Carbonara.md"


def test_find_recipe_file_returns_none_when_not_found():
    """Returns None when recipe not found."""
    with patch.object(Path, 'exists', return_value=False):
        with patch.object(Path, 'glob', return_value=[]):
            result = find_recipe_file("Nonexistent Recipe")
            assert result is None


def test_find_recipe_file_slugified_match():
    """Finds recipe via slugified name matching."""
    mock_file = MagicMock(spec=Path)
    mock_file.stem = "pasta-aglio-e-olio"

    with patch.object(Path, 'exists', return_value=False):
        with patch.object(Path, 'glob', return_value=[mock_file]):
            result = find_recipe_file("Pasta Aglio e Olio")
            assert result == mock_file


# Tests for extract_ingredient_table

def test_extract_ingredient_table_finds_section():
    """Extracts ingredient table from body."""
    body = "## Description\n\nSome text\n\n## Ingredients\n\n| Amount | Unit | Item |\n|--------|------|------|\n| 1 | cup | rice |\n\n## Instructions"
    result = extract_ingredient_table(body)
    assert "| 1 | cup | rice |" in result


def test_extract_ingredient_table_empty_when_no_section():
    """Returns empty string when no ingredients section."""
    body = "## Description\nSome text\n## Instructions\n"
    result = extract_ingredient_table(body)
    assert result == ""


def test_extract_ingredient_table_handles_end_of_file():
    """Extracts ingredients when section is at end of file."""
    body = "## Description\n\nSome text\n\n## Ingredients\n\n| Amount | Unit | Item |\n| 2 | tbsp | oil |"
    result = extract_ingredient_table(body)
    assert "| 2 | tbsp | oil |" in result


def test_extract_ingredient_table_case_insensitive():
    """Section heading matching is case insensitive."""
    body = "## description\n\n## ingredients\n\n| 1 | cup | flour |"
    result = extract_ingredient_table(body)
    assert "| 1 | cup | flour |" in result


# Tests for load_recipe_ingredients

def test_load_recipe_ingredients_not_found():
    """Returns empty list and warning when recipe not found."""
    with patch('lib.shopping_list_generator.find_recipe_file', return_value=None):
        ingredients, warning = load_recipe_ingredients("Missing Recipe")
        assert ingredients == []
        assert "Recipe not found" in warning


def test_load_recipe_ingredients_no_table():
    """Returns empty list when recipe has no ingredients table."""
    mock_file = MagicMock(spec=Path)
    mock_file.read_text.return_value = "---\ntitle: Test\n---\n## Description\nNo ingredients here"

    with patch('lib.shopping_list_generator.find_recipe_file', return_value=mock_file):
        with patch('lib.shopping_list_generator.parse_recipe_file', return_value={'body': '## Description\nNo ingredients'}):
            ingredients, warning = load_recipe_ingredients("Test Recipe")
            assert ingredients == []
            assert "No ingredients table" in warning


def test_load_recipe_ingredients_success():
    """Successfully loads ingredients from recipe."""
    mock_file = MagicMock(spec=Path)
    mock_file.read_text.return_value = "content"

    body_with_table = "## Ingredients\n\n| Amount | Unit | Item |\n|--------|------|------|\n| 1 | cup | rice |"
    parsed_ingredients = [{"amount": "1", "unit": "cup", "item": "rice"}]

    with patch('lib.shopping_list_generator.find_recipe_file', return_value=mock_file):
        with patch('lib.shopping_list_generator.parse_recipe_file', return_value={'body': body_with_table}):
            with patch('lib.shopping_list_generator.parse_ingredient_table', return_value=parsed_ingredients):
                ingredients, warning = load_recipe_ingredients("Test Recipe")
                assert ingredients == parsed_ingredients
                assert warning is None


# Tests for parse_shopping_list_file

def test_parse_shopping_list_extracts_unchecked():
    """Parser extracts only unchecked items."""
    content = """# Shopping List
- [ ] chicken
- [x] rice
- [ ] onions
"""

    with patch.object(Path, 'exists', return_value=True):
        with patch.object(Path, 'read_text', return_value=content):
            result = parse_shopping_list_file("2026-W04")

    assert result['success'] is True
    assert result['items'] == ['chicken', 'onions']
    assert result['skipped'] == 1


def test_parse_shopping_list_not_found():
    """Returns error when shopping list file not found."""
    with patch.object(Path, 'exists', return_value=False):
        result = parse_shopping_list_file("1999-W01")

    assert result['success'] is False
    assert "Shopping list not found" in result['error']


@pytest.mark.parametrize("week", ["../outside", "2026-W54"])
def test_parse_shopping_list_rejects_invalid_week_before_reading(week, tmp_path):
    """Removing the shared path authority would allow a non-Flask caller to escape."""
    import lib.shopping_list_generator as generator

    outside = tmp_path / "outside.md"
    original = "outside sentinel\n"
    outside.write_text(original, encoding="utf-8")

    with patch.object(generator, "SHOPPING_LISTS_PATH", tmp_path):
        result = generator.parse_shopping_list_file(week)

    assert result["success"] is False
    assert "week required" in result["error"]
    assert outside.read_text(encoding="utf-8") == original


def test_parse_shopping_list_rejects_rolling_key(tmp_path):
    """The living list is not a week: the week-only parser never opens it."""
    import lib.shopping_list_generator as generator

    living = tmp_path / "Next 7 Days.md"
    living.write_text("- [ ] sentinel\n", encoding="utf-8")
    with patch.object(generator, "SHOPPING_LISTS_PATH", tmp_path):
        result = generator.parse_shopping_list_file("rolling")

    assert result["success"] is False
    assert "week required" in result["error"]


def test_parse_shopping_list_case_insensitive_check():
    """Handles uppercase X in checked items."""
    content = """# Shopping List
- [ ] item1
- [X] item2
- [x] item3
"""

    with patch.object(Path, 'exists', return_value=True):
        with patch.object(Path, 'read_text', return_value=content):
            result = parse_shopping_list_file("2026-W04")

    assert result['success'] is True
    assert result['items'] == ['item1']
    assert result['skipped'] == 2


def test_parse_shopping_list_empty_items_skipped():
    """Empty checkbox items are not included."""
    content = """# Shopping List
- [ ]
- [ ] chicken
- [ ]
"""

    with patch.object(Path, 'exists', return_value=True):
        with patch.object(Path, 'read_text', return_value=content):
            result = parse_shopping_list_file("2026-W04")

    assert result['success'] is True
    assert result['items'] == ['chicken']


# Tests for extract_manual_items

class TestExtractManualItems:
    """Tests for extract_manual_items function."""

    def test_identifies_items_not_in_generated_list(self):
        """Items in existing but not generated are manual."""
        existing = ["2 cups flour", "1 tsp salt", "organic eggs"]
        generated = ["2 cups flour", "1 tsp salt"]

        from lib.shopping_list_generator import extract_manual_items
        result = extract_manual_items(existing, generated)

        assert result == ["organic eggs"]

    def test_returns_empty_when_all_items_generated(self):
        """No manual items when existing matches generated."""
        existing = ["2 cups flour", "1 tsp salt"]
        generated = ["2 cups flour", "1 tsp salt", "1 cup sugar"]

        from lib.shopping_list_generator import extract_manual_items
        result = extract_manual_items(existing, generated)

        assert result == []

    def test_preserves_order_of_manual_items(self):
        """Manual items maintain their original order."""
        existing = ["item1", "manual1", "item2", "manual2", "item3"]
        generated = ["item1", "item2", "item3"]

        from lib.shopping_list_generator import extract_manual_items
        result = extract_manual_items(existing, generated)

        assert result == ["manual1", "manual2"]

    def test_handles_empty_existing_list(self):
        """Empty existing list returns empty manual list."""
        from lib.shopping_list_generator import extract_manual_items
        result = extract_manual_items([], ["item1"])

        assert result == []

    def test_handles_empty_generated_list(self):
        """Empty generated list means all items are manual."""
        existing = ["item1", "item2"]

        from lib.shopping_list_generator import extract_manual_items
        result = extract_manual_items(existing, [])

        assert result == ["item1", "item2"]


def test_legacy_manual_detection_rejects_old_generated_variants():
    from lib.shopping_list_generator import extract_legacy_manual_items

    existing = [
        "1 ct onion",
        "1 red",
        "2 cts eggs",
        "3 cloves garlic",
        "4 cts banana",
        "4 cts chia seeds",
        "5 one scoop creatine monohydrate",
        "5 one scoop protein powder",
        "aluminum foil",
    ]
    current_lines = [
        {"item": "onion"},
        {"item": "red, orange, or yellow bell pepper"},
        {"item": "eggs"},
        {"item": "garlic", "needed": {"amount": "3", "unit": "cloves"},
         "to_buy": {"amount": "3", "unit": "cloves"}},
        {"item": "banana"},
        {"item": "chia seeds"},
        {"item": "creatine monohydrate"},
        {"item": "protein powder"},
    ]

    assert extract_legacy_manual_items(existing, current_lines) == ["aluminum foil"]


def test_legacy_manual_detection_preserves_same_food_with_different_quantity():
    """Unknown provenance must not erase a plausible manual quantity variant."""
    from lib.shopping_list_generator import extract_legacy_manual_items

    current_lines = [
        {"item": "flour", "needed": {"amount": "4", "unit": "cup"},
         "to_buy": {"amount": "4", "unit": "cup"}},
    ]

    assert extract_legacy_manual_items(
        ["4 cups flour", "1 cup flour"], current_lines
    ) == ["1 cup flour"]


def test_extract_recipe_links_keeps_fractional_sub_servings(tmp_path, monkeypatch):
    """A 1.5-serving sub-recipe must buy 1.5x, not round down to 1x.

    This path used to carry its own copy of the multiplier rule and truncated
    with `int()` — a silent under-buy at the store for a meal the planner shows
    as split. Both callers now go through meal_plan_parser.sub_multiplier.
    """
    from lib.meal_loader import Meal, SubRecipe, save_meal

    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    save_meal(Meal(
        name="Chili Bowl",
        sub_recipes=[
            SubRecipe(recipe="Turkey Chili", servings=1.5),
            SubRecipe(recipe="Cornbread", servings=0.5),
        ],
    ))
    plan_path = tmp_path / "plan.md"
    plan_path.write_text("## Monday\n[[Meal: Chili Bowl]]\n")

    links = extract_recipe_links(plan_path)

    assert ("Turkey Chili", 1.5) in links
    assert ("Cornbread", 0.5) in links


def test_extract_recipe_links_fractional_stacks_with_outer_multiplier(tmp_path, monkeypatch):
    from lib.meal_loader import Meal, SubRecipe, save_meal

    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    save_meal(Meal(
        name="Chili Bowl",
        sub_recipes=[SubRecipe(recipe="Turkey Chili", servings=1.5)],
    ))
    plan_path = tmp_path / "plan.md"
    plan_path.write_text("[[Meal: Chili Bowl]] x2\n")

    assert ("Turkey Chili", 3.0) in extract_recipe_links(plan_path)


# ---- inventory notes: distinguish credited stock from review candidates ----

def test_compute_lines_preserves_review_disposition(monkeypatch):
    from lib import pantry as pantry_module
    from lib.shopping_list_generator import compute_lines

    matched = {"item": "garlic powder", "amount": "1", "unit": "ct"}
    monkeypatch.setattr(pantry_module, "split_against_pantry", lambda *args: {
        "from_pantry": None,
        "to_buy": {"amount": "2", "unit": "cloves"},
        "warning": "inventory has garlic powder, a related item; not credited",
        "status": "review",
        "matched_inventory": matched,
    })

    line = compute_lines(
        [{"item": "garlic", "amount": "2", "unit": "cloves"}], pantry=[])[0]
    assert line["status"] == "review"
    assert line["matched_inventory"] == matched


def test_inventory_notes_separates_credits_from_review_candidates():
    from lib.shopping_list_generator import inventory_notes

    notes = inventory_notes([
        {"item": "brown sugar", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": {"amount": "1", "unit": "cup"}, "to_buy": None,
         "warning": None, "status": "credited"},
        {"item": "garlic", "needed": {"amount": "3", "unit": "cloves"},
         "from_pantry": None, "to_buy": {"amount": "3", "unit": "cloves"},
         "warning": "inventory has garlic powder (1 ct), a related item; not credited",
         "status": "review"},
    ])

    assert notes == {
        "credited": ["brown sugar — in stock, 1 cup needed"],
        "review": ["garlic — inventory has garlic powder (1 ct), a related item; "
                   "not credited; still on the list"],
    }


def test_shopping_sections_separates_purchase_from_inventory_matches():
    from lib.shopping_list_generator import shopping_sections

    sections = shopping_sections([
        {"item": "flour", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": None, "to_buy": {"amount": "1", "unit": "cup"},
         "warning": None, "status": "buy", "matched_inventory": None},
        {"item": "shelled pistachios",
         "needed": {"amount": "0.33", "unit": "cup"},
         "from_pantry": None, "to_buy": {"amount": "0.33", "unit": "cup"},
         "warning": "inventory has Pistachios (1 ct), a related item; not credited",
         "status": "review",
         "matched_inventory": {"item": "Pistachios", "amount": "1", "unit": "ct"}},
        {"item": "brown sugar", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": {"amount": "1", "unit": "cup"}, "to_buy": None,
         "warning": None, "status": "credited",
         "matched_inventory": {"item": "Brown sugar", "amount": "2", "unit": "cup"}},
        {"item": "flaxseed", "needed": {"amount": "2", "unit": "cup"},
         "from_pantry": {"amount": "0.5", "unit": "cup"},
         "to_buy": {"amount": "1.5", "unit": "cup"},
         "warning": None, "status": "credited",
         "matched_inventory": {"item": "Flaxseed", "amount": "0.5", "unit": "cup"}},
        {"item": "water", "needed": {"amount": "2", "unit": "cup"},
         "from_pantry": None, "to_buy": None, "warning": None,
         "status": "excluded", "matched_inventory": None},
    ])

    assert sections == {
        "purchase": ["1 cup flour"],
        "inventory_matches": [
            "0.33 cup shelled pistachios → Pistachios (1 ct) — related item; verify amount and form",
            "1 cup brown sugar → Brown sugar (2 cup) — exact match; enough recorded",
            "2 cups flaxseed → Flaxseed (0.5 cup) — exact match; 1.5 cup still needed",
        ],
    }

def test_on_hand_notes_names_a_fully_covered_line():
    """A covered line drops out of `items`, so something has to say why."""
    from lib.shopping_list_generator import on_hand_notes

    notes = on_hand_notes([
        {"item": "brown sugar", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": {"amount": "1", "unit": "cup"}, "to_buy": None, "warning": None},
    ])
    assert notes == ["brown sugar — in stock, 1 cup needed"]


def test_on_hand_notes_explains_a_partial_credit():
    from lib.shopping_list_generator import on_hand_notes

    notes = on_hand_notes([
        {"item": "eggs", "needed": {"amount": "4", "unit": "whole"},
         "from_pantry": {"amount": "2", "unit": "whole"},
         "to_buy": {"amount": "2", "unit": "whole"}, "warning": None},
    ])
    assert notes == ["eggs — using 2 from the pantry, buying 2"]


def test_on_hand_notes_skips_lines_the_pantry_did_not_touch():
    from lib.shopping_list_generator import on_hand_notes

    assert on_hand_notes([
        {"item": "flour", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": None, "to_buy": {"amount": "1", "unit": "cup"}, "warning": None},
    ]) == []


def test_inventory_notes_surfaces_a_unit_mismatch_as_review():
    """A cross-family mismatch isn't subtracted, so label it as a review."""
    from lib.shopping_list_generator import inventory_notes

    notes = inventory_notes([
        {"item": "milk", "needed": {"amount": "1", "unit": "cup"},
         "from_pantry": None, "to_buy": {"amount": "1", "unit": "cup"},
         "warning": "pantry has 500 g, recipe asks 1 cup (different units)",
         "status": "review"},
    ])
    assert notes["credited"] == []
    assert notes["review"] == ["milk — pantry has 500 g, recipe asks 1 cup "
                               "(different units); still on the list"]


def test_format_qty_drops_the_whole_pseudo_unit():
    from lib.shopping_list_generator import format_qty

    assert format_qty("3", "whole") == "3"
    assert format_qty("2", "cup") == "2 cup"
    assert format_qty("", "") == "?"


def test_pantry_split_does_not_mutate_inventory(tmp_path, monkeypatch):
    """The generator only ever reads the pantry — decrementing is apply_decisions' job."""
    from lib import shopping_list_generator as slg

    plan = tmp_path / "Meal Plans"
    plan.mkdir()
    (plan / "2026-W04.md").write_text("## Monday\n### Dinner\n[[Test Pasta]]\n")
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plan)
    monkeypatch.setattr(slg, "load_recipe_ingredients",
                        lambda name: ([{"amount": "1", "unit": "cup", "item": "flour"}], None))

    pantry = [{"item": "flour", "amount": "10", "unit": "cup"}]
    before = [dict(row) for row in pantry]
    slg.generate_shopping_list("2026-W04", pantry=pantry)
    assert pantry == before


def test_extract_ingredient_table_keeps_grouped_sections():
    """REGRESSION: the section regex stopped at `\\n##`, which matches `\\n###` too.

    So a recipe grouping its ingredients under sub-headings lost every group after
    the first from the shopping list — the same bug as parse_recipe_body's, in a
    second copy of the rule.
    """
    from lib.shopping_list_generator import extract_ingredient_table

    body = (
        "## Ingredients\n\n"
        "| Amount | Unit | Ingredient |\n|---|---|---|\n| 2 | lb | chicken thighs |\n\n"
        "### For the spice rub\n\n"
        "| Amount | Unit | Ingredient |\n|---|---|---|\n| 1 | tsp | paprika |\n\n"
        "## Instructions\n\n1. Cook.\n"
    )
    section = extract_ingredient_table(body)
    assert "paprika" in section
    assert "Cook." not in section


def test_on_hand_lines_summarised_in_one_plain_bullet_and_never_purchased():
    pantry = [
        {"item": "Kosher salt", "amount": "1", "unit": "ct"},
        {"item": "Ground cumin", "amount": "1", "unit": "ct"},
    ]
    lines = compute_lines([
        {"amount": "1", "unit": "tsp", "item": "salt"},
        {"amount": "0.5", "unit": "tsp", "item": "ground cumin"},
        {"amount": "2", "unit": "", "item": "carrots"},
    ], pantry=pantry)
    sections = shopping_sections(lines)
    assert sections["purchase"] == ["2 carrots"]
    summary = [n for n in sections["inventory_matches"] if n.startswith("Assumed on hand — ")]
    assert len(summary) == 1
    assert "salt" in summary[0] and "ground cumin" in summary[0]
    assert not any(n.lstrip().startswith("- [") for n in sections["inventory_matches"])


def test_match_note_for_identity_only_review_says_other_name():
    from lib.shopping_list_generator import _inventory_match_note
    from lib.pantry import split_against_pantry
    pantry = [{"item": "lemon juice", "amount": "1", "unit": "ea"}]
    line = {"item": "freshly squeezed lemon juice",
            "needed": {"amount": "1", "unit": "whole"},
            **split_against_pantry("freshly squeezed lemon juice", "1", "whole", pantry)}
    assert "same food, other name; verify amount" in _inventory_match_note(line)


def _on_hand_line(item, row="Kosher salt"):
    return {"item": item, "status": "on_hand", "from_pantry": None, "to_buy": None,
            "needed": {"amount": "1", "unit": "tsp"},
            "matched_inventory": {"item": row, "amount": "1", "unit": "ct"}}


def test_on_hand_match_note_says_assumed_on_hand():
    from lib.shopping_list_generator import _inventory_match_note
    note = _inventory_match_note(_on_hand_line("salt"))
    assert note.endswith("— assumed on hand")
    assert "Kosher salt (1 ct)" in note


def test_on_hand_summary_dedupes_by_identity():
    from lib.shopping_list_generator import shopping_sections
    out = shopping_sections([_on_hand_line("salt"), _on_hand_line("kosher salt"),
                             _on_hand_line("sea salt")])["inventory_matches"]
    assert len(out) == 1
    assert out[0].endswith("salt (Kosher salt)")  # first-seen wins
    assert "sea salt" not in out[0]


def test_on_hand_summary_shows_row_when_names_differ():
    from lib.shopping_list_generator import shopping_sections
    out = shopping_sections([_on_hand_line("salt")])["inventory_matches"][0]
    assert out.endswith("salt (Kosher salt)")
    same = shopping_sections([_on_hand_line("Kosher salt")])["inventory_matches"][0]
    assert same.endswith("Kosher salt")
