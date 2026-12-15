"""pairs_with: recipe names in frontmatter — stored, validated, served, kept."""
import pytest
import yaml

import api_server
from lib import pairings, recipe_parser, recipe_schema
from lib.frontmatter import split_frontmatter
from lib.recipe_index import get_recipe_index

MAIN, SIDE, OTHER = "Adobo Chicken Enchiladas", "Restaurant-Style Refried Beans", "Grandma's Slaw, Spicy"


def _md(title, extra=""):
    return (f'---\ntitle: "{title}"\nservings: 4\n{extra}tags:\n  - main\n---\n\n# {title}\n\n'
            "## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n| 1 | cup | rice |\n\n"
            "## Instructions\n\n1. Cook it.\n\n## My Notes\n\nkeep me\n")


@pytest.fixture
def recipes(tmp_vault):
    folder = tmp_vault / "Recipes"
    folder.mkdir()
    for name in (MAIN, SIDE, OTHER):
        (folder / f"{name}.md").write_text(_md(name), encoding="utf-8")
    return folder


@pytest.fixture
def client(recipes, monkeypatch):
    monkeypatch.setattr(api_server, "OBSIDIAN_RECIPES_PATH", recipes)
    monkeypatch.setitem(api_server._recipe_cache, "data", None)
    monkeypatch.setitem(api_server._recipe_ingredient_cache, "data", None)
    api_server.app.config["TESTING"] = True
    with api_server.app.test_client() as c:
        yield c


def _fm(path):
    """The stored frontmatter, with both parsers agreeing on it."""
    text = path.read_text(encoding="utf-8")
    fm = recipe_parser.parse_recipe_file(text)["frontmatter"]
    assert yaml.safe_load(split_frontmatter(text)[0]).get("pairs_with") == fm.get("pairs_with")
    return fm


class TestRead:
    @pytest.mark.parametrize("value,expected", [
        (None, []), ("", []), ([], []), ("Slaw", ["Slaw"]), (["Slaw", "slaw", " Rice "], ["Slaw", "Rice"]),
        (["[[Slaw]]", "[[Rice|the rice]]"], ["Slaw", "Rice"]), ([None, 7], ["7"])])
    def test_is_tolerant_of_hand_edits(self, value, expected):
        assert pairings.read({"pairs_with": value}) == expected

    def test_missing_key(self):
        assert pairings.read({}) == []


class TestSet:
    def test_writes_exact_names_and_keeps_the_rest(self, recipes):
        path = recipes / f"{MAIN}.md"
        before = path.read_text()
        assert pairings.set_pairings(path, [SIDE.lower(), OTHER, SIDE]) == [SIDE, OTHER]
        fm = _fm(path)
        assert fm["pairs_with"] == [SIDE, OTHER] and fm["tags"] == ["main"]
        assert path.read_text().split("\n---\n", 1)[1] == before.split("\n---\n", 1)[1]
        assert list((recipes / ".history").iterdir()), "no backup of the note it rewrote"

    def test_replaces_a_block_list_written_in_obsidian(self, recipes):
        path = recipes / f"{MAIN}.md"
        path.write_text(_md(MAIN, f"pairs_with:\n  - {SIDE}\n  - Old Side\n"), encoding="utf-8")
        pairings.set_pairings(path, [OTHER])
        fm = _fm(path)
        assert fm["pairs_with"] == [OTHER] and fm["tags"] == ["main"]
        assert "Old Side" not in path.read_text()

    def test_empty_list_removes_the_key(self, recipes):
        path = recipes / f"{MAIN}.md"
        pairings.set_pairings(path, [SIDE])
        assert pairings.set_pairings(path, []) == []
        assert "pairs_with" not in path.read_text()

    @pytest.mark.parametrize("names,needle", [
        (["Refried Beans"], SIDE), ([SIDE, "Nope"], "'Nope'"), ([MAIN.upper()], "itself"),
        ("Slaw", "list"), ([3], "list"), (["../secret"], "'../secret'")])
    def test_rejects_and_writes_nothing(self, recipes, names, needle):
        path = recipes / f"{MAIN}.md"
        before = path.read_text()
        with pytest.raises(pairings.PairingError) as e:
            pairings.set_pairings(path, names)
        assert needle in str(e.value)
        assert path.read_text() == before


def test_key_is_declared_in_the_schema():
    assert pairings.KEY in recipe_schema.OPTIONAL_KEYS


def test_index_carries_pairings(recipes):
    pairings.set_pairings(recipes / f"{MAIN}.md", [SIDE])
    by_name = {r["name"]: r for r in get_recipe_index(recipes)}
    assert by_name[MAIN]["pairs_with"] == [SIDE] and by_name[SIDE]["pairs_with"] == []


class TestApi:
    URL = f"/api/recipes/{MAIN}/pairings"

    def test_set_then_read_back_everywhere(self, client):
        client.get("/api/recipes")                       # warm the caches
        client.get("/api/recipes?include_ingredients=1")
        r = client.post(self.URL, json={"pairs_with": [SIDE]})
        assert r.status_code == 200 and r.get_json() == {"recipe": MAIN, "pairs_with": [SIDE]}
        detail = client.get(f"/api/recipes/{MAIN}").get_json()
        assert detail["pairs_with"] == [SIDE] and detail["pairs_with_missing"] == []
        for url in ("/api/recipes", "/api/recipes?include_ingredients=1"):
            rows = {x["name"]: x for x in client.get(url).get_json()}
            assert rows[MAIN]["pairs_with"] == [SIDE], f"{url} served a stale index"

    def test_recipe_without_pairings(self, client):
        assert client.get(f"/api/recipes/{SIDE}").get_json()["pairs_with"] == []

    def test_a_deleted_side_is_reported_missing(self, client, recipes):
        client.post(self.URL, json={"pairs_with": [SIDE, OTHER]})
        (recipes / f"{SIDE}.md").unlink()
        detail = client.get(f"/api/recipes/{MAIN}").get_json()
        assert detail["pairs_with"] == [SIDE, OTHER] and detail["pairs_with_missing"] == [SIDE]

    @pytest.mark.parametrize("body", [{}, {"pairs_with": None}, {"pairs_with": ["Nope"]}, [1]])
    def test_bad_body_is_400(self, client, body):
        r = client.post(self.URL, json=body)
        assert r.status_code == 400 and r.get_json()["error"]

    def test_unknown_recipe_is_404(self, client):
        assert client.post("/api/recipes/Nope/pairings", json={"pairs_with": []}).status_code == 404


class TestSave:
    BODY = {"recipe_name": "Tacos", "servings": 4, "instructions": [{"step": 1, "text": "Cook."}],
            "ingredients": [{"amount": "1", "unit": "cup", "item": "rice"}]}

    @pytest.fixture(autouse=True)
    def no_engine(self, monkeypatch):
        monkeypatch.setattr(api_server, "calculate_recipe_nutrition", lambda *a, **k: None)
        monkeypatch.setattr(api_server.nutrition_store, "estimate_into", lambda d: None)
        monkeypatch.setattr(api_server, "match_ingredients_to_seasonal", lambda x: [])

    def test_saves_exact_names(self, client, recipes):
        r = client.post("/api/recipes/save", json={**self.BODY, "pairs_with": [SIDE.upper(), OTHER]})
        assert r.status_code == 200
        assert _fm(recipes / "Tacos.md")["pairs_with"] == [SIDE, OTHER]

    def test_no_pairings_writes_no_key(self, client, recipes):
        client.post("/api/recipes/save", json=self.BODY)
        assert "pairs_with" not in (recipes / "Tacos.md").read_text()

    def test_unknown_pairing_saves_nothing(self, client, recipes):
        r = client.post("/api/recipes/save", json={**self.BODY, "pairs_with": ["Nope"]})
        assert r.status_code == 400 and "Nope" in r.get_json()["error"]
        assert not (recipes / "Tacos.md").exists()

    def test_saving_again_keeps_pairings_unless_given(self, client, recipes):
        client.post("/api/recipes/save", json={**self.BODY, "pairs_with": [SIDE]})
        client.post("/api/recipes/save", json=self.BODY)
        assert _fm(recipes / "Tacos.md")["pairs_with"] == [SIDE]
        client.post("/api/recipes/save", json={**self.BODY, "pairs_with": []})
        assert "pairs_with" not in (recipes / "Tacos.md").read_text()


class TestRerendersKeepPairings:
    def test_refresh_template(self, client, recipes):
        path = recipes / f"{MAIN}.md"
        pairings.set_pairings(path, [SIDE, OTHER])
        assert client.get("/refresh", query_string={"file": path.name}).status_code == 200
        assert _fm(path)["pairs_with"] == [SIDE, OTHER]

    def test_re_extraction(self, recipes, monkeypatch):
        import extract_recipe
        monkeypatch.setattr(extract_recipe, "OBSIDIAN_RECIPES_PATH", recipes)
        monkeypatch.setattr(extract_recipe, "_tag_fit", lambda p: None)
        monkeypatch.setattr(extract_recipe, "_tag_dislikes", lambda p: None)
        path = recipes / f"{MAIN}.md"
        path.write_text(_md(MAIN, 'source_url: "https://www.youtube.com/watch?v=abcdefghijk"\n'),
                        encoding="utf-8")
        pairings.set_pairings(path, [SIDE])
        out = extract_recipe.save_recipe_to_obsidian(
            {**TestSave.BODY, "recipe_name": MAIN}, "https://www.youtube.com/watch?v=abcdefghijk",
            "Video", "Chef", "abcdefghijk")
        assert out == path and _fm(path)["pairs_with"] == [SIDE]
