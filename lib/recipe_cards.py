"""Drawn picture cards for recipes that have no photo.

Each is a small SVG at ``Recipes/Images/Cards/<recipe name>.svg``: the dish as a large
emoji on a plate, on its cuisine's colour. Obsidian finds it by the recipe's name, so a
recipe without a photo keeps ``banner: null`` (the honest value) and its file is not touched.

Generated files: ``sync_cards`` owns that folder and deletes what is no longer needed.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from html import escape
from pathlib import Path
from typing import Optional

from lib import paths
from lib.recipe_parser import parse_recipe_file

#: Group -> (words that mean it, background hue). Order does not matter: the word that
#: comes first in the recipe's own cuisine text wins ("Italian-American" is Italian).
KITCHENS = {
    "American": (("american", "southern", "hawaiian", "canadian"), 14),
    "Mexican": (("mexican", "tex-mex"), 345),
    "Latin American": (("latin american", "cuban", "brazilian", "peruvian"), 325),
    "Italian": (("italian",), 110),
    "French": (("french",), 225),
    "European": (("british", "swedish", "russian", "german", "portuguese", "spanish",
                  "european", "polish"), 205),
    "Mediterranean": (("mediterranean", "greek", "turkish"), 190),
    "Middle Eastern": (("middle eastern", "lebanese", "persian", "israeli"), 40),
    "African": (("moroccan", "ethiopian", "african"), 28),
    "Indian": (("indian",), 32),
    "Chinese": (("chinese",), 4),
    "Japanese": (("japanese",), 270),
    "Korean": (("korean",), 355),
    "Asian": (("asian", "thai", "vietnamese", "malaysian", "filipino"), 165),
}
OTHER = "Other"
_OTHER_HUE = 250

#: First match is the dish on the plate, so dishes come before ingredients. Whole words,
#: with an optional plural: "egg" must not match "eggplant".
_DISHES = [
    ("taco|birria", "🌮"), ("burrito|chimichanga|enchilada|wrap", "🌯"),
    ("tamale", "🫔"), ("pizza", "🍕"), ("burger", "🍔"), ("gyro|shawarma|falafel|pita", "🥙"),
    ("sandwich|mcgriddle|toastie", "🥪"), ("ramen|noodle|mein|udon|soba|pho", "🍜"),
    ("pasta|spaghetti|lasagna|mac|orzo|gnocchi", "🍝"), ("sushi", "🍣"),
    ("dumpling|gyoza|potsticker", "🥟"), ("curry|dal|tikka|korma", "🍛"),
    ("soup|stew|chili|caldo|broth|ramen", "🍲"), ("salad|slaw", "🥗"),
    ("ice cream|sorbet|gelato|sundae", "🍨"), ("brownie|fudge", "🍫"), ("cookie|snickerdoodle", "🍪"), ("bar", "🍫"),
    ("cupcake|muffin", "🧁"), ("cheesecake|cake|tiramisu", "🍰"), ("pie|tart", "🥧"),
    ("pudding|custard|mousse|flan", "🍮"), ("pancake", "🥞"), ("waffle", "🧇"),
    ("donut|doughnut", "🍩"), ("bagel", "🥯"), ("croissant", "🥐"), ("pretzel", "🥨"),
    ("flatbread|naan|tortilla|roti", "🫓"), ("bread|toast|cornbread|biscuit|roll", "🍞"),
    ("oat|oatmeal|granola|porridge|muesli", "🥣"), ("smoothie|shake|milkshake", "🥤"),
    ("coffee|latte", "☕"), ("tea|chai|matcha", "🍵"), ("cocktail|margarita", "🍹"),
    ("popcorn", "🍿"), ("fries|wedge", "🍟"), ("kebab|kabob|skewer|satay", "🍢"),
    ("bowl|poke", "🥣"), ("dip|hummus|salsa|queso|guacamole", "🫕"),
    ("vinaigrette|dressing|sauce|pesto|aioli|marinade|mayo|confit", "🫙"),
    ("omelet|omelette|scramble|scrambled|frittata|quiche", "🍳"),
    ("casserole|skillet|braise|braised", "🥘"),
]
_FOODS = [
    ("chicken|turkey", "🍗"), ("steak|beef|brisket|carne", "🥩"),
    ("pork|carnitas|ham|bacon|sausage", "🥓"), ("lamb|rib", "🍖"), ("shrimp|prawn", "🍤"),
    ("salmon|tuna|cod|tilapia|fish|anchovy", "🐟"), ("crab", "🦀"), ("lobster", "🦞"),
    ("egg", "🥚"), ("rice", "🍚"), ("bean|lentil|chickpea|garbanzo", "🫘"),
    ("tofu|tempeh|edamame", "🫛"), ("potato|potatoes", "🥔"), ("sweet potato|yam", "🍠"),
    ("tomato|tomatoes", "🍅"), ("avocado", "🥑"), ("corn", "🌽"), ("carrot", "🥕"),
    ("broccoli|cauliflower", "🥦"), ("mushroom", "🍄"), ("eggplant|aubergine", "🍆"),
    ("cucumber|pickle|pickled|zucchini", "🥒"), ("pepper|jalapeno|jalapeño", "🫑"),
    ("spicy|chile|chili|chipotle|sriracha|harissa", "🌶️"), ("garlic|garlicky", "🧄"),
    ("onion|shallot", "🧅"), ("pea", "🫛"), ("olive", "🫒"), ("ginger", "🫚"),
    ("kale|spinach|lettuce|cabbage|greens|bok choy", "🥬"),
    ("basil|mint|herb|cilantro|parsley|dill|rosemary|sage|green goddess", "🌿"),
    ("cheese|cheesy|feta|ricotta|parmesan|halloumi", "🧀"), ("butter|buttery", "🧈"),
    ("milk|cream|creamy|yogurt|buttermilk", "🥛"), ("honey", "🍯"), ("maple", "🍁"),
    ("chocolate|cocoa", "🍫"), ("lemon|citrus", "🍋"), ("lime", "🍋‍🟩"), ("orange", "🍊"),
    ("apple", "🍎"), ("pear", "🍐"), ("banana", "🍌"), ("strawberry|strawberries", "🍓"),
    ("blueberry|blueberries|berry|berries", "🫐"), ("raspberry|pomegranate", "🍒"),
    ("cherry|cherries", "🍒"), ("peach", "🍑"), ("mango", "🥭"), ("pineapple", "🍍"),
    ("watermelon", "🍉"), ("grape", "🍇"), ("coconut", "🥥"), ("pumpkin|squash", "🎃"),
    ("peanut|almond|pistachio|cashew|walnut|pecan|nut", "🥜"), ("salted|salt", "🧂"),
]
_BY_DISH_TYPE = {
    "main": "🍽️", "dessert": "🍨", "salad": "🥗", "side": "🥦", "breakfast": "🍳",
    "sauce": "🫙", "snack": "🥨", "drink": "🥤", "soup": "🍲", "bread": "🍞",
    "dip": "🫕", "appetizer": "🍢", "sandwich": "🥪",
}


#: Says little on its own plate, so it only ever garnishes.
_GARNISH_ONLY = {"🥛", "🧈", "🌿", "🧂", "🧀", "🌶️", "🧄", "🍯", "🍁"}
#: Kinds too broad to picture: show the food instead when the name gives one.
_VAGUE = {"main", "side", "snack", "appetizer"}


def _compile(rules):
    return [(re.compile(rf"\b(?:{words})(?:s|es)?\b"), emoji) for words, emoji in rules]


_DISHES, _FOODS = _compile(_DISHES), _compile(_FOODS)


def kitchen(cuisine: Optional[str]) -> str:
    """The tidy group for a recipe's free-text cuisine."""
    text = str(cuisine or "").lower()
    found = []
    for group, (words, _hue) in KITCHENS.items():
        at = [m.start() for w in words if (m := re.search(rf"\b{re.escape(w)}\b", text))]
        if at:
            found.append((min(at), group))
    return min(found)[1] if found else OTHER


def emojis(name: str, dish_type: Optional[str], protein: Optional[str]) -> list[str]:
    """The dish first, then up to two ingredients from its name."""
    text = name.lower()
    foods = [(m.start(), e) for rx, e in _FOODS if (m := rx.search(text))]
    foods = [e for _, e in sorted(foods, key=lambda f: f[0])]
    foods += [e for rx, e in _FOODS if rx.search(str(protein or "").lower())]
    dish = next((e for rx, e in _DISHES if rx.search(text)), None)
    if dish is None:
        kind = str(dish_type or "").lower()
        food = next((e for e in foods if e not in _GARNISH_ONLY), None)
        dish = _BY_DISH_TYPE.get(kind, "🍽️")
        if food and (kind in _VAGUE or kind not in _BY_DISH_TYPE):
            dish = food
    return list(dict.fromkeys([dish, *foods]))[:3]


def card_svg(name: str, cuisine: Optional[str], dish_type: Optional[str],
             protein: Optional[str]) -> str:
    group = kitchen(cuisine)
    base = KITCHENS[group][1] if group in KITCHENS else _OTHER_HUE
    seed = hashlib.sha1(name.encode("utf-8")).digest()
    hue = (base + seed[0] % 25 - 12) % 360          # neighbours differ, cuisines still group
    second = (hue + 22 + seed[1] % 18) % 360
    hero, *garnish = emojis(name, dish_type, protein)
    spots = [(152, 168, -14), (650, 470, 12)]
    if seed[2] % 2:
        spots = [(650, 168, 14), (152, 470, -12)]
    font = "font-family='Apple Color Emoji, Segoe UI Emoji, Noto Color Emoji, sans-serif'"
    extra = "".join(
        f"<text x='{x}' y='{y}' font-size='104' text-anchor='middle' "
        f"dominant-baseline='central' transform='rotate({r} {x} {y})' {font}>{e}</text>"
        for e, (x, y, r) in zip(garnish, spots))
    return (
        "<svg xmlns='http://www.w3.org/2000/svg' width='800' height='600' "
        "viewBox='0 0 800 600'>"
        f"<title>{escape(name)}</title>"
        f"<defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'>"
        f"<stop offset='0' stop-color='hsl({hue},62%,64%)'/>"
        f"<stop offset='1' stop-color='hsl({second},58%,46%)'/></linearGradient></defs>"
        "<rect width='800' height='600' fill='url(#g)'/>"
        "<circle cx='400' cy='312' r='212' fill='#000' opacity='.13'/>"
        "<circle cx='400' cy='300' r='212' fill='#fffdf8'/>"
        f"<circle cx='400' cy='300' r='168' fill='hsl({hue},45%,94%)'/>"
        f"<text x='400' y='306' font-size='230' text-anchor='middle' "
        f"dominant-baseline='central' {font}>{hero}</text>{extra}</svg>\n")


def cards_dir() -> Path:
    return paths.recipes_dir() / "Images" / "Cards"


def card_path(name: str) -> Path:
    # Obsidian compares paths in NFC; a Mac may hand back NFD.
    return cards_dir() / f"{unicodedata.normalize('NFC', name)}.svg"


def has_photo(fm: dict) -> bool:
    """Whether the recipe's ``banner`` names an image that is really there."""
    m = re.search(r"\[\[([^\]|]+)", str(fm.get("banner") or ""))
    return bool(m) and (paths.recipes_dir() / "Images" / Path(m[1]).name).is_file()


def without_photo() -> dict[str, dict]:
    """Recipe name -> frontmatter, for every recipe with no usable photo."""
    out = {}
    for path in paths.recipes_dir().glob("*.md"):
        try:
            fm = parse_recipe_file(path.read_text(encoding="utf-8"))["frontmatter"]
        except Exception:  # noqa: BLE001 - one unreadable recipe still gets a card
            fm = {}
        if not has_photo(fm):
            out[path.stem] = fm
    return out


def sync_cards(bare: Optional[dict[str, dict]] = None) -> int:
    """Make the cards folder match the library. Returns how many files changed."""
    if not any(paths.recipes_dir().glob("*.md")):
        return 0  # Unmounted or half-read: deleting here would delete on every device.
    bare = without_photo() if bare is None else bare
    wanted = {card_path(n): card_svg(n, fm.get("cuisine"), fm.get("dish_type"),
                                     fm.get("protein")) for n, fm in bare.items()}
    cards_dir().mkdir(parents=True, exist_ok=True)
    changed = 0
    for path, svg in wanted.items():
        if not path.exists() or path.read_text(encoding="utf-8") != svg:
            path.write_text(svg, encoding="utf-8")
            changed += 1
    keep = {p.name for p in wanted}
    for path in cards_dir().glob("*.svg"):
        if unicodedata.normalize("NFC", path.name) not in keep:
            path.unlink()
            changed += 1
    return changed
