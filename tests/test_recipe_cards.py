"""Drawn cards: a picture for every recipe that has no photo."""
import unicodedata
import xml.dom.minidom

import pytest

from lib import recipe_cards as rc


def _recipe(vault, name, banner="null", extra=""):
    d = vault / "Recipes"
    (d / "Images").mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(
        f'---\ntitle: "{name}"\ncuisine: "Mexican"\ndish_type: "main"\n'
        f'protein: "chicken"\nbanner: {banner}\n{extra}---\n\n# {name}\n', encoding="utf-8")


def _cards(vault):
    return sorted(p.name for p in (vault / "Recipes/Images/Cards").glob("*.svg"))


def test_card_is_valid_svg_with_a_size():
    root = xml.dom.minidom.parseString(
        rc.card_svg("Beans & <Rice>", "Mexican", "main", "beans")).documentElement
    assert (root.tagName, root.getAttribute("width"), root.getAttribute("height")) \
        == ("svg", "800", "600")


def test_card_is_the_same_every_time():
    args = ("Fish Tacos", "Mexican", "main", "fish")
    assert rc.card_svg(*args) == rc.card_svg(*args)


@pytest.mark.parametrize("name,dish,protein,hero", [
    ("Fish Tacos", "main", "fish", "🌮"),
    ("Fudgy Chocolate Brownies", "dessert", None, "🍫"),
    ("Creamy Lemon Salad With Chicken", "salad", "chicken", "🥗"),
    ("Something Unrecognisable", "soup", None, "🍲"),
    ("Something Unrecognisable", None, "chicken", "🍗"),
    ("Something Unrecognisable", None, None, "🍽️"),
    # What the food is beats a generic side or snack, and "creamy" is not a glass of milk.
    ("Jammy Zucchini", "side", None, "🥒"),
    ("Creamy Tahini Lentils", "main", "lentils", "🫘"),
    ("Pistachio Butter", "snack", None, "🥜"),
])
def test_picture_matches_the_dish(name, dish, protein, hero):
    assert rc.emojis(name, dish, protein)[0] == hero


def test_words_match_whole_not_inside_other_words():
    assert "🍎" not in rc.emojis("Pineapple Salsa", None, None)
    assert "🥚" not in rc.emojis("Eggplant Curry", None, None)


def test_garnishes_never_repeat_the_dish():
    e = rc.emojis("Chicken Taco Salad With Lime And Avocado", "salad", "chicken")
    assert len(e) == len(set(e)) and 2 <= len(e) <= 3


@pytest.mark.parametrize("raw,group", [
    ("Mexican", "Mexican"), ("Tex-Mex", "Mexican"), ("Asian-Inspired", "Asian"),
    ("American (with Japanese influences)", "American"), ("Italian-American", "Italian"),
    ("Middle Eastern (inspired)", "Middle Eastern"), ("vegan", "Other"), (None, "Other"),
])
def test_cuisine_groups(raw, group):
    assert rc.kitchen(raw) == group


def test_only_recipes_without_a_photo_get_a_card(tmp_vault):
    _recipe(tmp_vault, "Plain")
    _recipe(tmp_vault, "Pictured", '"[[Pictured.jpg]]"')
    (tmp_vault / "Recipes/Images/Pictured.jpg").write_bytes(b"x")
    rc.sync_cards()
    assert _cards(tmp_vault) == ["Plain.svg"]


def test_card_goes_when_a_photo_arrives_or_the_recipe_does(tmp_vault):
    for n in ("A", "B", "C"):
        _recipe(tmp_vault, n)
    rc.sync_cards()
    _recipe(tmp_vault, "A", '"[[A.jpg]]"')
    (tmp_vault / "Recipes/Images/A.jpg").write_bytes(b"x")
    (tmp_vault / "Recipes/B.md").unlink()
    rc.sync_cards()
    assert _cards(tmp_vault) == ["C.svg"]


def test_unchanged_cards_are_not_rewritten(tmp_vault):
    _recipe(tmp_vault, "A")
    assert rc.sync_cards() == 1
    assert rc.sync_cards() == 0


def test_an_empty_library_deletes_nothing(tmp_vault):
    """An unmounted or half-read vault must not wipe the cards from every device."""
    _recipe(tmp_vault, "A")
    rc.sync_cards()
    (tmp_vault / "Recipes/A.md").unlink()
    rc.sync_cards()
    assert _cards(tmp_vault) == ["A.svg"]


def test_card_names_use_the_form_obsidian_compares(tmp_vault):
    _recipe(tmp_vault, unicodedata.normalize("NFD", "Crème Brûlée"))
    rc.sync_cards()
    names = [unicodedata.normalize("NFC", n) for n in _cards(tmp_vault)]
    assert names == ["Crème Brûlée.svg"]
    assert rc.card_path("Crème") == rc.card_path("Crème")
