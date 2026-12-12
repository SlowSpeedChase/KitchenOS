"""Tests for the printable 'week packet'."""

import json

import pytest

from lib import print_week

WEEK = "2026-W31"


def _recipe(recipes_dir, name, *, cal, protein, coverage=0.95, servings=2):
    (recipes_dir / f"{name}.md").write_text(
        f'---\ntitle: "{name}"\nnutrition_calories: {cal}\n'
        f'nutrition_protein: {protein}\nnutrition_carbs: 30\nnutrition_fat: 12\n'
        f'nutrition_coverage: {coverage}\nservings: {servings}\n---\n\n# {name}\n'
    )


def _setup_markdown_week(vault):
    (vault / "My Macros.md").write_text(
        "---\ncalories: 2300\nprotein: 190\ncarbs: 228\nfat: 70\n---\n\n# My Macros\n")
    recipes = vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    _recipe(recipes, "Beef Bowl", cal=650, protein=48)
    _recipe(recipes, "Oatmeal", cal=300, protein=12)
    plans = vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / f"{WEEK}.md").write_text(
        "## Monday (Jul 27)\n\n### breakfast\n[[Oatmeal]]\n\n### dinner\n[[Beef Bowl]]\n\n"
        "## Wednesday (Jul 29)\n\n### dinner\n[[Beef Bowl]] x2\n\n"
    )
    return vault, recipes


class TestBuildWeekPacket:
    def test_markdown_week_macros_and_grid(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])

        assert packet["source"] == "links"
        assert packet["targets"]["protein"] == 190
        monday = next(d for d in packet["days"] if d["day"] == "Monday")
        # Oatmeal (12) + Beef Bowl (48) = 60 g protein
        assert monday["macros"]["protein"] == 60
        assert monday["slots"]["breakfast"][0]["name"] == "Oatmeal"
        assert monday["slots"]["dinner"][0]["name"] == "Beef Bowl"
        # A day with no meals has null macros.
        tues = next(d for d in packet["days"] if d["day"] == "Tuesday")
        assert tues["macros"] is None
        # xN multiplier flows through to the slot.
        wed = next(d for d in packet["days"] if d["day"] == "Wednesday")
        assert wed["slots"]["dinner"][0]["servings"] == 2.0

    def test_markdown_week_prints_every_recipe_in_a_slot(self, tmp_vault):
        """Two breakfasts in one slot both reach the paper, not just the first."""
        vault, recipes = _setup_markdown_week(tmp_vault)
        (vault / "Meal Plans" / f"{WEEK}.md").write_text(
            "## Monday (Jul 27)\n\n### breakfast\n[[Oatmeal]]\n[[Beef Bowl]] x0.5\n\n")
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        monday = next(d for d in packet["days"] if d["day"] == "Monday")
        assert [s["name"] for s in monday["slots"]["breakfast"]] == ["Oatmeal", "Beef Bowl"]
        assert monday["slots"]["breakfast"][1]["servings"] == 0.5

    def test_do_ahead_reads_cached_tasks(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        # Pre-write a tasks sidecar so load_cached_tasks stays LLM-free.
        sidecar = vault / "Meal Plans" / f"{WEEK}.tasks.json"
        sidecar.write_text(json.dumps({"week": WEEK, "tasks": [
            {"id": "a", "recipe": "Beef Bowl", "day": "Monday", "slot": "dinner",
             "step": 1, "text": "Marinate the beef", "type": "prep",
             "time_minutes": 10, "can_do_ahead": True, "depends_on": [], "done": False},
            {"id": "b", "recipe": "Beef Bowl", "day": "Monday", "slot": "dinner",
             "step": 2, "text": "Sear the beef", "type": "active",
             "time_minutes": 8, "can_do_ahead": False, "depends_on": [], "done": False},
        ]}))
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        assert packet["tasks_available"] is True
        assert [t["text"] for t in packet["do_ahead"]] == ["Marinate the beef"]

    def test_missing_plan_raises(self, tmp_vault):
        (tmp_vault / "Recipes").mkdir(parents=True, exist_ok=True)
        try:
            print_week.build_week_packet(WEEK, tmp_vault, tmp_vault / "Recipes", pantry=[])
            assert False, "expected FileNotFoundError"
        except FileNotFoundError:
            pass


class TestRenderPacketHtml:
    @pytest.mark.parametrize("base", ["https://ko.example", "https://chases-mac-mini.taila69703.ts.net"])
    def test_renders_grid_shopping_prep_and_links(self, tmp_vault, base):
        vault, recipes = _setup_markdown_week(tmp_vault)
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        html = print_week.render_packet_html(packet, base_url=base)

        assert "week-grid" in html
        assert "The week" in html and "Shopping list" in html and "Get ahead" in html
        # recipe names link to their grid cards
        assert f"{base}/recipe-card/Beef%20Bowl" in html
        # macros shown as actual / target
        assert "/190g P" in html
        # targets header
        assert "2300" in html

    def test_no_tasks_shows_hint(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        html = print_week.render_packet_html(packet)
        assert "?tasks=1" in html  # hint when no cached prep tasks exist


def test_week_label_is_human_readable(tmp_vault):
    """REGRESSION: the printed page's <h1> read "2026-W31  (2026-07-27 → 2026-08-02)".

    It goes on the fridge — an ISO week id and ISO dates are the two least
    readable ways to say "this week".
    """
    vault, recipes = _setup_markdown_week(tmp_vault)
    packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])

    assert "2026-W31" not in packet["week_label"]
    assert "Jul 27 - Aug 2, 2026" in packet["week_label"]
    assert packet["week"] == "2026-W31", "the id stays as the key"


class TestLedgerWeekPacket:
    """The ledger path had no test at all — every case here used `source: links`."""

    def test_a_ledger_week_names_what_is_rough(self, tmp_db, tmp_vault):
        """A rough recipe is counted and named in the packet with its reason.

        The printed packet is read away from the screen, so a mark with nothing
        naming the cause is the one place a reader cannot go and check.
        (Before 2026-12 the recipe was left out of the total entirely.)
        """
        from lib import serving_ledger as sl

        vault = tmp_vault
        (vault / "My Macros.md").write_text(
            "---\ncalories: 2300\nprotein: 190\ncarbs: 228\nfat: 70\n---\n")
        recipes = vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        _recipe(recipes, "Beef Bowl", cal=650, protein=48)
        _recipe(recipes, "Mystery Soup", cal=400, protein=20, coverage=0.4)

        sl.create_cook(recipe="Beef Bowl", week=WEEK, scale=1.0,
                       servings_produced=2.0, date="2026-07-27", meal="dinner")
        sl.create_cook(recipe="Mystery Soup", week=WEEK, scale=1.0,
                       servings_produced=2.0, date="2026-07-27", meal="lunch")

        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        assert packet["source"] == "ledger"
        monday = next(d for d in packet["days"] if d["date"] == "2026-07-27")
        assert monday["incomplete"] is True
        assert monday["excluded"] == []
        assert monday["rough"] == [{"recipe": "Mystery Soup",
                                    "reason": "some ingredients not counted"}]
        assert monday["macros"]["calories"] == 1050

    def test_a_sound_ledger_week_excludes_nothing(self, tmp_db, tmp_vault):
        from lib import serving_ledger as sl

        vault = tmp_vault
        (vault / "My Macros.md").write_text(
            "---\ncalories: 2300\nprotein: 190\ncarbs: 228\nfat: 70\n---\n")
        recipes = vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        _recipe(recipes, "Beef Bowl", cal=650, protein=48)
        sl.create_cook(recipe="Beef Bowl", week=WEEK, scale=1.0,
                       servings_produced=2.0, date="2026-07-27", meal="dinner")

        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        monday = next(d for d in packet["days"] if d["date"] == "2026-07-27")
        assert monday["excluded"] == []
        assert monday["incomplete"] is False

    def test_the_rendered_packet_names_the_rough_recipe(self, tmp_db, tmp_vault):
        """On paper a mark cannot be hovered — the name has to be in the ink."""
        from lib import serving_ledger as sl

        vault = tmp_vault
        (vault / "My Macros.md").write_text(
            "---\ncalories: 2300\nprotein: 190\ncarbs: 228\nfat: 70\n---\n")
        recipes = vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        _recipe(recipes, "Mystery Soup", cal=400, protein=20, coverage=0.4)
        sl.create_cook(recipe="Mystery Soup", week=WEEK, scale=1.0,
                       servings_produced=2.0, date="2026-07-27", meal="dinner")

        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
        html = print_week.render_packet_html(packet)
        assert "rough: Mystery Soup (some ingredients not counted)" in html
        assert "~400/2300 kcal" in html


class TestRecipePages:
    """Optional full recipes at the end of the print packet (?recipes=1)."""

    def _full_recipe(self, recipes_dir, name):
        (recipes_dir / f"{name}.md").write_text(
            f'---\ntitle: "{name}"\nservings: 4\ntotal_time: "30 minutes"\n---\n\n'
            f"# {name}\n\n## Ingredients\n\n| Amount | Unit | Ingredient |\n"
            "|--------|------|------------|\n| 1 | lb | ground beef |\n| 2 | cup | rice |\n\n"
            "## Instructions\n\n1. Brown the beef.\n2. Serve over rice.\n")

    def test_can_be_turned_off(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[],
                                              include_recipes=False)
        assert packet["recipes"] == []
        assert "class='recipe-page" not in print_week.render_packet_html(packet)

    def test_each_recipe_once_in_week_order(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        self._full_recipe(recipes, "Beef Bowl")
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[],
                                              include_recipes=True)
        # Oatmeal (Mon breakfast) before Beef Bowl (Mon dinner); Beef Bowl's
        # second appearance on Wednesday does not print it twice.
        assert [r["name"] for r in packet["recipes"]] == ["Oatmeal", "Beef Bowl"]
        beef = packet["recipes"][1]
        assert [i["item"] for i in beef["ingredients"]] == ["ground beef", "rice"]
        assert [s["text"] for s in beef["instructions"]] == ["Brown the beef.", "Serve over rice."]

        html = print_week.render_packet_html(packet)
        assert html.count("class='recipe-page") == 2
        assert "Brown the beef." in html and "ground beef" in html

    def test_missing_recipe_file_is_skipped(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        (recipes / "Oatmeal.md").unlink()
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[],
                                              include_recipes=True)
        assert [r["name"] for r in packet["recipes"]] == ["Beef Bowl"]

    def test_recipe_text_is_escaped(self, tmp_vault):
        vault, recipes = _setup_markdown_week(tmp_vault)
        packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[],
                                              include_recipes=True)
        packet["recipes"][0]["instructions"] = [{"step": 1, "text": "<script>x</script>"}]
        assert "<script>x" not in print_week.render_packet_html(packet)


# ---- shopping list by location (printed, every ingredient) -----------------

from lib.inventory import InventoryItem


def _line(item, status, *, matched=None, to_buy=None, needed="1 cup"):
    amount, _, unit = needed.partition(" ")
    return {"item": item, "status": status, "matched_inventory": matched,
            "to_buy": to_buy, "needed": {"amount": amount, "unit": unit},
            "needed_display": f"{needed} {item}", "display": f"{needed} {item}"}


class TestShoppingByLocation:
    def _groups(self, lines, recipes, inventory, place=lambda n: "pantry", head=lambda n: ""):
        return print_week.shopping_by_location(lines, recipes, inventory, place=place, head=head)

    def test_groups_by_where_it_lives_in_kitchen_order(self):
        lines = [
            _line("rolled oats", "on_hand", matched={"item": "Rolled oats", "amount": "1", "unit": "ct"}),
            _line("greek yogurt", "credited", matched={"item": "Greek yogurt", "amount": "2", "unit": "cup"}),
            _line("blueberries", "buy", to_buy={"amount": "0.5", "unit": "cup"}),
        ]
        recipes = {"Oats": [{"item": "rolled oats"}, {"item": "Greek yogurt"}, {"item": "blueberries"}]}
        inv = [InventoryItem("Rolled oats", 1, location="pantry"),
               InventoryItem("Greek yogurt", 2, unit="cup", location="fridge")]
        groups = self._groups(lines, recipes, inv, place=lambda n: "freezer")
        assert [g["location"] for g in groups] == ["fridge", "freezer", "pantry"]
        fridge, freezer, pantry = groups
        assert fridge["items"][0]["have"] is True and fridge["label"] == "Fridge"
        assert freezer["items"][0]["have"] is False   # not owned → predicted spot
        assert pantry["items"][0]["recipes"] == ["Oats"]

    def test_every_ingredient_appears_including_owned_ones(self):
        lines = [_line("baking soda", "on_hand", matched={"item": "Baking soda", "amount": "1", "unit": "ct"}),
                 _line("oat flour", "buy", to_buy={"amount": "0.75", "unit": "cup"})]
        groups = self._groups(lines, {}, [InventoryItem("Baking soda", 1)])
        names = [i["text"] for g in groups for i in g["items"]]
        assert any("baking soda" in n for n in names) and any("oat flour" in n for n in names)

    def test_partial_credit_is_unchecked_and_says_how_much_more(self):
        lines = [_line("eggs", "credited", needed="6 whole",
                       matched={"item": "Eggs", "amount": "2", "unit": "whole"},
                       to_buy={"amount": "4", "unit": "whole"})]
        [g] = self._groups(lines, {}, [InventoryItem("Eggs", 2, unit="whole", location="fridge")])
        item = g["items"][0]
        assert item["have"] is False
        assert "4" in item["note"] and "more" in item["note"]

    def test_related_item_is_not_ticked_but_names_what_you_have(self):
        """Oat flour vs all-purpose flour: a wrong tick means you don't buy it."""
        lines = [_line("oat flour", "review", matched={"item": "All-purpose flour", "amount": "1", "unit": "ct"})]
        [g] = self._groups(lines, {}, [InventoryItem("All-purpose flour", 1)])
        item = g["items"][0]
        assert item["have"] is False and item["verify"] is True
        assert "All-purpose flour" in item["note"]

    def test_to_buy_goes_where_you_keep_that_food(self):
        lines = [_line("greek-style yogurt", "buy", to_buy={"amount": "1", "unit": "cup"})]
        inv = [InventoryItem("whole milk yogurt", 1, location="fridge")]
        [g] = self._groups(lines, {}, inv, place=lambda n: "pantry",
                           head=lambda n: "yogurt" if "yogurt" in n else "")
        assert g["location"] == "fridge"

    def test_unknown_spot_is_not_sure_rather_than_a_wrong_shelf(self):
        lines = [_line("mozzarella", "buy", to_buy={"amount": "8", "unit": "oz"})]
        [g] = self._groups(lines, {}, [], place=lambda n: None)
        assert g["location"] == "other" and g["label"] == "Not sure where it goes"

    def test_shared_ingredient_names_every_recipe_once(self):
        lines = [_line("garlic", "buy", to_buy={"amount": "3", "unit": "clove"})]
        recipes = {"B": [{"item": "Garlic"}], "A": [{"item": "garlic"}, {"item": "garlic"}]}
        [g] = self._groups(lines, recipes, [])
        assert g["items"][0]["recipes"] == ["A", "B"]

    def test_excluded_lines_are_left_out(self):
        assert self._groups([_line("water", "excluded")], {}, []) == []

    def test_render_shows_checked_boxes_and_no_markdown_checkboxes(self):
        packet_groups = [{"location": "fridge", "label": "Fridge", "items": [
            {"text": "1 cup greek yogurt", "have": True, "verify": False,
             "note": "have Greek yogurt (2 cup)", "recipes": ["Oats"]},
            {"text": "8 oz mozzarella", "have": False, "verify": False,
             "note": "", "recipes": ["Mini Pizzas"]}]}]
        html = print_week.render_shopping_html(packet_groups)
        assert "Fridge" in html and "☑" in html and "☐" in html
        assert "Mini Pizzas" in html and "have Greek yogurt" in html
        assert "- [ ]" not in html


def test_full_recipes_are_included_by_default(tmp_vault):
    vault, recipes = _setup_markdown_week(tmp_vault)
    packet = print_week.build_week_packet(WEEK, vault, recipes, pantry=[])
    assert packet["recipes"], "recipe pages (with steps) should print unless turned off"
    assert "shopping_by_location" in packet


@pytest.mark.parametrize("wanted,owned,same", [
    ("blueberries", "frozen blueberries", True),
    ("1/2 teaspoon fine sea salt", "Celtic sea salt", True),
    ("extra-virgin olive oil", "extra virgin olive oil", True),
    ("yogurt", "whole milk yogurt", True),
    ("oat flour", "All-purpose flour", False),
    ("pumpkin seeds", "pumpkin", False),
    ("lemon", "lemon juice", False),
    ("unsweetened nondairy milk", "whole milk", False),
])
def test_same_food(wanted, owned, same):
    assert print_week.same_food(wanted, owned) is same


def test_same_food_review_match_is_ticked():
    lines = [_line("blueberries", "review", matched={"item": "frozen blueberries", "amount": "1", "unit": "ct"})]
    [g] = print_week.shopping_by_location(lines, {}, [InventoryItem("frozen blueberries", 1, location="freezer")])
    assert g["items"][0]["have"] is True and g["location"] == "freezer"


class TestRollingWindowPacket:
    """"Print this week" covers today + 6, so it always looks forward.

    A Mon–Sun ISO week printed on a Friday is mostly the past. The window
    usually spans two planned weeks, and every part of the packet — grid,
    shopping, prep, recipe pages — must cover the same seven days, or the
    shopping list buys for days the grid doesn't show.
    """

    START = __import__("datetime").date(2026, 7, 31)  # Friday of W31

    @pytest.fixture(autouse=True)
    def _recipes_path(self, tmp_vault, monkeypatch):
        # The generator binds RECIPES_PATH at import; point it at this vault.
        monkeypatch.setattr("lib.shopping_list_generator.RECIPES_PATH",
                            tmp_vault / "Recipes")

    def _full(self, recipes_dir, name, item):
        (recipes_dir / f"{name}.md").write_text(
            f'---\ntitle: "{name}"\nservings: 2\n---\n\n# {name}\n\n## Ingredients\n\n'
            f"| Amount | Unit | Ingredient |\n|---|---|---|\n| 1 | lb | {item} |\n\n"
            "## Instructions\n\n1. Cook it.\n")

    def _setup(self, vault):
        recipes = vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        self._full(recipes, "Beef Bowl", "ground beef")
        self._full(recipes, "Oatmeal", "rolled oats")
        self._full(recipes, "Chicken Rice", "chicken thighs")
        plans = vault / "Meal Plans"
        plans.mkdir(parents=True, exist_ok=True)
        # W31: Monday is before the window, Friday is its first day.
        (plans / "2026-W31.md").write_text(
            "## Monday (Jul 27)\n\n### breakfast\n[[Oatmeal]]\n\n"
            "## Friday (Jul 31)\n\n### dinner\n[[Beef Bowl]]\n\n")
        # W32: Monday is inside the window, Friday is the day after it ends.
        (plans / "2026-W32.md").write_text(
            "## Monday (Aug 3)\n\n### dinner\n[[Chicken Rice]] x2\n\n"
            "## Friday (Aug 7)\n\n### breakfast\n[[Oatmeal]]\n\n")
        return recipes

    def test_grid_is_seven_days_from_start_across_two_weeks(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert [d["date"] for d in packet["days"]] == [
            "2026-07-31", "2026-08-01", "2026-08-02", "2026-08-03",
            "2026-08-04", "2026-08-05", "2026-08-06"]
        assert packet["days"][0]["day"] == "Friday"
        assert packet["days"][0]["slots"]["dinner"][0]["name"] == "Beef Bowl"
        monday = packet["days"][3]
        assert monday["slots"]["dinner"][0]["servings"] == 2.0

    def test_shopping_and_recipes_cover_only_the_window(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        items = " ".join(packet["shopping"]["items"]).lower()
        assert "ground beef" in items and "chicken thighs" in items
        # Oatmeal is planned only outside the window, on both sides of it.
        assert "oats" not in items
        assert [r["name"] for r in packet["recipes"]] == ["Beef Bowl", "Chicken Rice"]

    def test_label_names_the_window_not_a_week(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert "Jul 31 - Aug 6, 2026" in packet["week_label"]
        assert "W3" not in packet["week_label"]

    def test_prep_tasks_filtered_to_window_days(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        task = {"slot": "dinner", "step": 1, "type": "prep", "time_minutes": 5,
                "can_do_ahead": True, "depends_on": [], "done": False}
        (tmp_vault / "Meal Plans" / "2026-W31.tasks.json").write_text(json.dumps(
            {"week": "2026-W31", "tasks": [
                {**task, "id": "a", "recipe": "Oatmeal", "day": "Monday", "text": "Past"},
                {**task, "id": "b", "recipe": "Beef Bowl", "day": "Friday", "text": "Marinate"},
            ]}))
        (tmp_vault / "Meal Plans" / "2026-W32.tasks.json").write_text(json.dumps(
            {"week": "2026-W32", "tasks": [
                {**task, "id": "c", "recipe": "Chicken Rice", "day": "Monday", "text": "Brine"},
                {**task, "id": "d", "recipe": "Oatmeal", "day": "Friday", "text": "Too late"},
            ]}))
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert packet["tasks_available"] is True
        assert [t["text"] for t in packet["do_ahead"]] == ["Marinate", "Brine"]

    def test_one_week_without_tasks_shows_the_hint(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        (tmp_vault / "Meal Plans" / "2026-W31.tasks.json").write_text(
            json.dumps({"week": "2026-W31", "tasks": []}))
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert packet["tasks_available"] is False

    def test_a_missing_second_week_is_just_empty_days(self, tmp_vault):
        recipes = self._setup(tmp_vault)
        (tmp_vault / "Meal Plans" / "2026-W32.md").unlink()
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert len(packet["days"]) == 7
        assert packet["days"][3]["slots"]["dinner"] == []

    def test_no_plan_in_window_raises(self, tmp_vault):
        (tmp_vault / "Recipes").mkdir(parents=True, exist_ok=True)
        with pytest.raises(FileNotFoundError):
            print_week.build_window_packet(self.START, tmp_vault, tmp_vault / "Recipes", pantry=[])

    def test_ledger_shopping_uses_only_cooks_dated_in_window(self, tmp_db, tmp_vault):
        from lib import serving_ledger as sl
        recipes = tmp_vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        self._full(recipes, "Beef Bowl", "ground beef")
        self._full(recipes, "Oatmeal", "rolled oats")
        self._full(recipes, "Chicken Rice", "chicken thighs")
        sl.create_cook(recipe="Oatmeal", week="2026-W31", servings_produced=2.0,
                       date="2026-07-28", meal="breakfast")     # before
        sl.create_cook(recipe="Beef Bowl", week="2026-W31", servings_produced=2.0,
                       date="2026-08-01", meal="dinner")        # inside
        sl.create_cook(recipe="Chicken Rice", week="2026-W32", servings_produced=2.0,
                       date="2026-08-07", meal="dinner")        # after

        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        assert packet["source"] == "ledger"
        items = " ".join(packet["shopping"]["items"]).lower()
        assert "ground beef" in items
        assert "oats" not in items and "chicken" not in items
        saturday = next(d for d in packet["days"] if d["date"] == "2026-08-01")
        assert saturday["slots"]["dinner"][0]["name"] == "Beef Bowl"

    def _undated_cook_items(self, tmp_vault, placements):
        """Shopping items for an undated Beef Bowl cook with the given slot placements."""
        from lib import serving_ledger as sl
        recipes = tmp_vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        self._full(recipes, "Beef Bowl", "ground beef")
        cook = sl.create_cook(recipe="Beef Bowl", week="2026-W31", servings_produced=4.0)
        for date_, meal in placements:
            sl.add_placement(cook["id"], "slot", 1.0, date=date_, meal=meal)
        packet = print_week.build_window_packet(self.START, tmp_vault, recipes, pantry=[])
        return " ".join(packet["shopping"]["items"]).lower()

    def test_undated_cook_eaten_in_window_is_bought(self, tmp_db, tmp_vault):
        items = self._undated_cook_items(tmp_vault, [("2026-08-01", "dinner")])
        assert "ground beef" in items

    def test_undated_cook_eaten_only_outside_window_is_not_bought(self, tmp_db, tmp_vault):
        # Same ISO week (W31), but Mon-Thu is before the window.
        items = self._undated_cook_items(
            tmp_vault, [("2026-07-27", "dinner"), ("2026-07-28", "dinner")])
        assert "ground beef" not in items

    def test_undated_cook_with_no_dated_placements_is_bought(self, tmp_db, tmp_vault):
        items = self._undated_cook_items(tmp_vault, [])
        assert "ground beef" in items

    def test_window_across_a_year_change(self, tmp_vault):
        recipes = tmp_vault / "Recipes"
        recipes.mkdir(parents=True, exist_ok=True)
        self._full(recipes, "Beef Bowl", "ground beef")
        self._full(recipes, "Chicken Rice", "chicken thighs")
        plans = tmp_vault / "Meal Plans"
        plans.mkdir(parents=True, exist_ok=True)
        # 2026 has 53 ISO weeks: Dec 31 is a Thursday of W53, Jan 1 2027 a Friday of W53,
        # and Monday Jan 4 2027 opens 2027-W01.
        (plans / "2026-W53.md").write_text(
            "## Thursday (Dec 31)\n\n### dinner\n[[Beef Bowl]]\n\n")
        (plans / "2027-W01.md").write_text(
            "## Tuesday (Jan 5)\n\n### dinner\n[[Chicken Rice]]\n\n")
        packet = print_week.build_window_packet(
            __import__("datetime").date(2026, 12, 31), tmp_vault, recipes, pantry=[])
        assert [d["date"] for d in packet["days"]] == [
            "2026-12-31", "2027-01-01", "2027-01-02", "2027-01-03",
            "2027-01-04", "2027-01-05", "2027-01-06"]
        assert packet["week_label"] == "Dec 31 - Jan 6, 2027"
        assert packet["days"][0]["slots"]["dinner"][0]["name"] == "Beef Bowl"
        assert packet["days"][5]["slots"]["dinner"][0]["name"] == "Chicken Rice"


def test_each_grid_row_carries_its_date():
    import re
    from lib.print_week import render_packet_html
    days = [{"day": name, "date": iso,
             "slots": {"breakfast": [], "lunch": [], "snack": [], "dinner": []},
             "macros": None, "incomplete": False, "excluded": []}
            for name, iso in (("Friday", "2026-12-11"), ("Saturday", "2026-12-12"))]
    packet = {"week": None, "week_label": "Dec 11 - Dec 17, 2026", "source": "ledger",
              "targets": {"protein": 1, "calories": 1, "carbs": 1, "fat": 1},
              "days": days, "shopping": {"items": [], "warnings": []},
              "shopping_by_location": [], "do_ahead": [], "tasks_available": True,
              "warnings": [], "recipes": []}
    html = render_packet_html(packet)
    assert re.findall(r"<tr data-date='([\d-]+)'>", html) == ["2026-12-11", "2026-12-12"]
