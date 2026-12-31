"""Home.md and the cards base behind it."""
import json
import re
from datetime import date

import pytest
import yaml

from lib import home_note as hn
from lib import serving_ledger

DAY = date(2026, 12, 16)  # a Wednesday, 2026-W51


@pytest.fixture
def vault(tmp_vault, tmp_db):
    (tmp_vault / "Recipes/Images").mkdir(parents=True)
    (tmp_vault / "Meal Plans").mkdir()

    def add(name, total="20 minutes", months="[12]", dish="main", prep="null", cook="null",
            cuisine="Mexican", added="2026-12-01", items="tofu"):
        (tmp_vault / "Recipes" / f"{name}.md").write_text(
            f'---\ntitle: "{name}"\ncuisine: "{cuisine}"\ndish_type: "{dish}"\nprotein: null\n'
            f'total_time: "{total}"\nprep_time: {prep}\ncook_time: {cook}\nservings: 4\n'
            f'peak_months: {months}\ndate_added: {added}\nbanner: null\n---\n\n# {name}\n\n'
            f'## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n'
            f'| 1 | cup | {items} |\n\n## Instructions\n\n1. Cook.\n', encoding="utf-8")
    class Vault(type(tmp_vault)):
        pass
    v = Vault(tmp_vault)
    v.add = add
    return v


def _base(vault):
    return yaml.safe_load((vault / "Dashboards/Recipe Cards.base").read_text(encoding="utf-8"))


def _names(view):
    for f in view["filters"]["and"]:
        m = re.fullmatch(r"(\[.*\])\.contains\(file\.basename\)", f)
        if m:
            return json.loads(m[1])
    return None


def _view(vault, name):
    return next(v for v in _base(vault)["views"] if v["name"] == name)


def _stock(*names):
    from lib.inventory import InventoryItem, write_inventory
    write_inventory([InventoryItem(name=n, quantity=1, unit="ct", category="produce",
                                   location="fridge") for n in names])


def test_every_view_shows_a_picture(vault):
    vault.add("Tofu Bowl")
    hn.write(DAY)
    base = _base(vault)
    assert base["views"]
    for v in base["views"]:
        assert (v["type"], v["image"]) == ("cards", "formula.photo"), v["name"]
    assert "Recipes/Images/Cards/" in base["formulas"]["photo"]
    assert (vault / "Recipes/Images/Cards/Tofu Bowl.svg").exists()


def test_planned_meals_are_in_day_order(vault):
    for n in ("Late", "Early"):
        vault.add(n)
    serving_ledger.create_cook("Late", "2026-W51", date="2026-12-19", meal="dinner", servings_produced=4)
    serving_ledger.create_cook("Early", "2026-W51", date="2026-12-17", meal="lunch", servings_produced=4)
    hn.write(DAY)
    assert _names(_view(vault, "This Week")) == ["Early", "Late"]
    assert "Thursday lunch" in _base(vault)["formulas"]["when"]
    home = (vault / "Home.md").read_text(encoding="utf-8")
    assert "![[Recipe Cards.base#This Week]]" in home


def test_an_empty_week_says_so_instead_of_showing_an_empty_box(vault):
    vault.add("Tofu Bowl")
    hn.write(DAY)
    home = (vault / "Home.md").read_text(encoding="utf-8")
    assert "#This Week]]" not in home
    assert "Nothing planned" in home


def test_quick_believes_the_longer_time(vault):
    vault.add("Honest", total="20 minutes")
    vault.add("Optimist", total="20 min", prep='"20 min"', cook='"30 min"')
    vault.add("Slow", total="2 hours")
    vault.add("Unknown", total="")
    hn.write(DAY)
    assert _names(_view(vault, "Quick")) == ["Honest"]


def test_in_season_uses_this_month(vault):
    vault.add("Winter", months="[12, 1]")
    vault.add("Summer", months="[7]")
    hn.write(DAY)
    assert _names(_view(vault, "In Season")) == ["Winter"]


def test_in_season_names_the_produce(vault):
    vault.add("Winter")
    f = vault / "Recipes/Winter.md"
    f.write_text(f.read_text().replace(
        "banner: null", 'seasonal_ingredients: ["kale", "not a vegetable"]\nbanner: null'))
    hn.write(date(2026, 12, 16))
    caption = _base(vault)["formulas"]["season"]
    from lib.seasonality import calculate_season_score
    assert calculate_season_score(["kale"], 12) == 1, "fixture needs a December vegetable"
    assert '"Kale"' in caption and "not a vegetable" not in caption


def test_picks_change_daily_but_not_within_a_day(vault):
    for i in range(40):
        vault.add(f"Dish {i}")
    hn.write(DAY)
    first = _names(_view(vault, "Quick"))
    assert hn.write(DAY) == 0
    hn.write(date(2026, 12, 17))
    assert _names(_view(vault, "Quick")) != first


def test_disliked_food_is_never_suggested(vault, monkeypatch):
    from lib import dislike_guard
    monkeypatch.setattr(dislike_guard, "current_dislikes", lambda: ["bell pepper"])
    vault.add("Good", items="tofu")
    vault.add("Bad", items="bell pepper")
    _stock("tofu", "bell pepper")
    hn.write(DAY)
    for name in ("Quick", "In Season", "Cook Now"):
        assert _names(_view(vault, name)) == ["Good"], name


def test_a_mild_dislike_is_shown_with_a_note(vault):
    (vault / "My Meal System.md").write_text(
        "- **Dislike:** Bell pepper and pepperoncini.\n- **Mild dislike:** Bell pepper.\n")
    vault.add("Fajitas", items="bell pepper")
    vault.add("Dilly", items="pepperoncini")
    _stock("bell pepper", "pepperoncini")
    hn.write(DAY)
    formulas = _base(vault)["formulas"]
    for name in ("Quick", "In Season", "Cook Now"):
        assert _names(_view(vault, name)) == ["Fajitas"], name
    captions = " ".join(str(v) for v in formulas.values())
    assert captions.count("has bell pepper") == 3


def test_links_point_at_views_that_exist(vault):
    for i in range(6):
        vault.add(f"Dish {i}")
    hn.write(DAY)
    home = (vault / "Home.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"\[\[Recipe Cards\.base#([^\]|]+)", home))
    assert "Mexican" in linked
    assert linked <= {v["name"] for v in _base(vault)["views"]}


def test_names_with_quotes_and_symbols_stay_one_name(vault):
    vault.add("Mom's 50% Off & Co. (Best!)")
    hn.write(DAY)
    assert _names(_view(vault, "Quick")) == ["Mom's 50% Off & Co. (Best!)"]


def test_a_broken_section_does_not_lose_the_rest(vault, monkeypatch):
    from lib import cook_now
    monkeypatch.setattr(cook_now, "generate", lambda **k: 1 / 0)
    vault.add("Tofu Bowl")
    hn.write(DAY)
    home = (vault / "Home.md").read_text(encoding="utf-8")
    assert "#Quick]]" in home and "#Cook Now]]" not in home


def test_an_empty_library_leaves_home_alone(vault):
    (vault / "Home.md").write_text("old")
    assert hn.write(DAY) == 0
    assert (vault / "Home.md").read_text() == "old"


def test_no_week_codes_shown(vault):
    vault.add("Tofu Bowl")
    hn.write(DAY)
    assert not re.search(r"\d{4}-W\d\d", (vault / "Home.md").read_text(encoding="utf-8"))


def test_a_photo_that_went_missing_falls_back_to_the_card(vault):
    vault.add("Lost")
    f = vault / "Recipes/Lost.md"
    f.write_text(f.read_text().replace("banner: null", 'banner: "[[Lost.jpg]]"'))
    hn.write(DAY)
    assert (vault / "Recipes/Images/Cards/Lost.svg").exists()
    assert '!["Lost"].contains(file.basename)' in _base(vault)["formulas"]["photo"]


def test_every_caption_on_a_card_has_its_label(vault):
    # Obsidian 1.14 matches a note property's displayName only by its full id
    # (note.total_time); a bare key printed "total_time" on every Newest card.
    vault.add("Tofu Bowl")
    hn.write(DAY)
    base = _base(vault)
    for v in base["views"]:
        for prop in v["order"]:
            assert prop.split(".")[0] in ("file", "note", "formula"), (v["name"], prop)
            if prop != "file.name":
                assert prop in base["properties"], (v["name"], prop)


def test_a_card_shows_its_whole_title_and_caption(vault):
    """The formula is text in a file here; tests/e2e/test_recipe_cards.py draws it."""
    vault.add("Tofu Bowl")
    hn.write(DAY)
    base = _base(vault)
    for v in base["views"]:
        words = base["formulas"][v["order"][0].removeprefix("formula.")]
        assert words.startswith("html(") and "escapeHTML(formula.name)" in words, v["name"]
        caption = v["order"][1]
        assert (caption if caption.startswith("formula.") else "total_time") in words, v["name"]


def test_plan_note_embeds_the_configured_planner_and_home_links_to_it(vault, monkeypatch):
    vault.add("Tofu Bowl")
    monkeypatch.setenv("KITCHENOS_WEB_BASE_URL", "https://kitchen.example")
    hn.write(DAY)
    plan = (vault / "Plan.md").read_text(encoding="utf-8")
    assert '<iframe src="https://kitchen.example/meal-planner"' in plan
    assert "Turn on Tailscale" in plan
    assert "[[Plan|" in (vault / "Home.md").read_text(encoding="utf-8")
    assert hn.write(DAY) == 0
