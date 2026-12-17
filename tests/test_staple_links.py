"""Staple links: which inventory names count toward a par staple, decided once."""

import pytest

from lib import inventory_db as db
from lib import staple_links
from lib.inventory import InventoryItem, add_items
from lib.pantry import load_pantry
from lib.par_staples import add_staple, below_par, list_staples, on_hand, remove_staple


REAL_ASK_MODEL = staple_links.ask_model  # conftest stubs it out of every test


def stock(*names, unit="bag", category="frozen"):
    add_items([InventoryItem(name=n, quantity=1, unit=unit, category=category,
                             location="freezer") for n in names])


def staple(name):
    return next(s for s in list_staples() if s["key"] == db.par_staple_key(name))


class Judge:
    """Stands in for the model: answers from a dict, records what it was asked."""

    def __init__(self, answers=None, fail=()):
        self.answers, self.fail, self.asked = answers or {}, set(fail), []

    def __call__(self, name, candidates):
        self.asked.append((name, list(candidates)))
        if name in self.fail:
            return None
        want = self.answers.get(name)
        return candidates.index(want) if want in candidates else staple_links.NO_MATCH


POTSTICKERS = {"Chicken pot stickers": "frozen potstickers",
               "Pork pot stickers": "frozen potstickers"}


def test_pot_sticker_variants_count_toward_the_staple(tmp_vault, tmp_db):
    stock("Chicken pot stickers", "Pork pot stickers")
    assert on_hand(staple("frozen potstickers"), load_pantry()) == 0

    staple_links.link_pending(Judge(POTSTICKERS))

    assert on_hand(staple("frozen potstickers"), load_pantry()) == 2
    assert "frozen potstickers" not in {s["name"] for s in below_par(load_pantry())}


def test_each_name_is_asked_about_once(tmp_vault, tmp_db):
    stock("Chicken pot stickers", "frozen spinach rice")
    staple_links.link_pending(Judge(POTSTICKERS))
    again = Judge(POTSTICKERS)
    staple_links.link_pending(again)
    assert again.asked == []


def test_only_names_sharing_a_word_are_asked_about(tmp_vault, tmp_db):
    stock("Chicken pot stickers", "Poppy seeds", "frozen blueberries")
    judge = Judge(POTSTICKERS)
    staple_links.link_pending(judge)
    assert [name for name, _ in judge.asked] == ["Chicken pot stickers"]
    assert "frozen potstickers" in judge.asked[0][1]


@pytest.mark.parametrize("item, name", [
    ("Canned chicken breast", "rotisserie chicken"),
    ("Vanilla protein powder", "ready-to-drink protein shakes"),
    ("drink enhancer", "ready-to-drink protein shakes"),
    ("Earl Grey tea packets", "tuna packets"),
    ("Dark brown sugar", "Brown jumbo eggs"),
])
def test_a_different_form_is_never_offered_to_the_model(item, name):
    assert not staple_links.is_candidate(item, name)


def test_an_assumed_on_hand_row_is_not_stock(tmp_vault, tmp_db):
    add_items([InventoryItem(name="egg", quantity=1, source="staple")])
    judge = Judge()
    staple_links.link_pending(judge)  # "pre-boiled eggs" is a seeded staple
    assert judge.asked == []


def test_a_failed_answer_links_nothing_and_is_retried(tmp_vault, tmp_db):
    stock("Chicken pot stickers")
    staple_links.link_pending(Judge(fail=["Chicken pot stickers"]))
    assert on_hand(staple("frozen potstickers"), load_pantry()) == 0
    staple_links.link_pending(Judge(POTSTICKERS))
    assert on_hand(staple("frozen potstickers"), load_pantry()) == 1


def test_it_gives_up_when_the_model_is_down(tmp_vault, tmp_db):
    names = [f"{w} pot stickers" for w in ("Beef", "Pork", "Shrimp", "Tofu", "Kimchi")]
    stock(*names)
    judge = Judge(fail=names)
    staple_links.link_pending(judge)
    assert len(judge.asked) == staple_links.MAX_FAILURES


def test_a_new_staple_is_compared_with_what_is_already_stocked(tmp_vault, tmp_db):
    stock("quick grits", unit="ct")
    staple_links.link_pending(Judge())
    add_staple("grits", 1, "ct", "pantry")
    staple_links.link_pending(Judge({"quick grits": "grits"}))
    assert on_hand(staple("grits"), load_pantry()) == 1


def test_a_hand_made_decision_beats_the_model(tmp_vault, tmp_db):
    stock("Chicken pot stickers", "vegetable gyoza")
    staple_links.link_pending(Judge(POTSTICKERS))

    staple_links.decide("frozen potstickers", "chicken pot stickers", False)
    staple_links.decide("Frozen Potstickers", "vegetable gyoza", True)
    db.record_staple_links([("frozen potstickers", "chicken pot stickers", True)], "model")

    assert staple("frozen potstickers")["linked_items"] == ["vegetable gyoza"]
    assert on_hand(staple("frozen potstickers"), load_pantry()) == 1


def test_deciding_about_an_unknown_staple_is_an_error(tmp_vault, tmp_db):
    with pytest.raises(ValueError):
        staple_links.decide("unicorn steaks", "chicken pot stickers", True)


def test_removing_a_staple_forgets_its_links(tmp_vault, tmp_db):
    stock("Chicken pot stickers")
    staple_links.link_pending(Judge(POTSTICKERS))
    remove_staple("frozen potstickers")
    db.record_staple_links([("frozen potstickers", "late answer", True)], "model")
    add_staple("frozen potstickers", 1, "ct", "frozen")
    assert staple("frozen potstickers")["linked_items"] == []


def test_an_item_that_is_itself_a_staple_is_not_asked_about(tmp_vault, tmp_db):
    add_staple("turkey sausage", 1, "ct", "meat")
    stock("deli turkey")
    judge = Judge()
    staple_links.link_pending(judge)
    assert judge.asked == []


# ----- packages -----

def par(name, quantity):
    return {"key": name, "name": name, "quantity": quantity, "unit": "ct", "category": "other"}


def test_a_bag_satisfies_a_par_of_one_but_is_not_a_count_of_twelve():
    bag = [{"item": "brown eggs", "amount": "1", "unit": "carton"},
           {"item": "frozen spinach", "amount": "1", "unit": "bag"}]
    assert on_hand(par("frozen spinach", 1), bag) == 1
    # One package may hold a dozen: unknown, so nothing is added to the list.
    bag[0]["unit"] = "box"
    assert on_hand(par("brown eggs", 12), bag) is None


# ----- the model call -----

@pytest.mark.parametrize("reply, expected", [
    ({"choice_index": 1, "confidence": 0.95}, 1),
    ({"choice_index": -1, "confidence": 0.9}, staple_links.NO_MATCH),
    ({"choice_index": 1, "confidence": 0.4}, staple_links.NO_MATCH),
    ({"choice_index": 2, "confidence": 0.95}, None),
    ({"choice_index": True, "confidence": 0.95}, None),
    ({"choice_index": "1", "confidence": 0.95}, None),
    ({"choice_index": 1}, staple_links.NO_MATCH),
    ([], None),
    (None, None),
])
def test_model_replies_are_validated(monkeypatch, reply, expected):
    from lib import food_resolver

    monkeypatch.setattr(food_resolver, "json_call", lambda *a, **kw: reply)
    assert REAL_ASK_MODEL("hot salsa", ["grits", "salsa"]) == expected


def test_the_request_waits_out_a_cold_model_load(monkeypatch):
    """Ollama drops a half-loaded model when the caller hangs up at 60 s."""
    from lib import food_resolver

    sent = {}

    class Reply:
        status_code = 200

        def json(self):
            return {"response": '{"choice_index": 0, "confidence": 1.0}'}

    def post(url, json, timeout):
        sent.update(json, timeout=timeout)
        return Reply()

    monkeypatch.setattr(food_resolver.requests, "post", post)
    assert REAL_ASK_MODEL("hot salsa", ["salsa"]) == 0
    assert sent["model"] == staple_links.DEFAULT_MODEL and sent["timeout"] > 120
    assert sent["think"] is False and sent["options"] == {"temperature": 0}

    food_resolver.json_call("anything else")
    assert sent["model"] == food_resolver.OLLAMA_MODEL and sent["timeout"] == 60


# ----- read paths never call a model -----

def test_reading_stock_never_asks_the_model(tmp_vault, tmp_db, monkeypatch):
    from lib import food_resolver, pantry

    def boom(*a, **kw):
        raise AssertionError("a read path called the model")

    monkeypatch.setattr(food_resolver, "json_call", boom)
    stock("Chicken pot stickers")
    below_par(load_pantry())
    pantry.stock_for_ingredients(["potstickers"])


# ----- where passes are started -----

def test_adding_inventory_queues_a_pass(tmp_vault, tmp_db, monkeypatch):
    import api_server

    queued = []
    monkeypatch.setattr(staple_links, "link_pending_async", lambda: queued.append(1))
    client = api_server.app.test_client()
    response = client.post("/api/inventory/add", json={
        "items": [{"name": "Chicken pot stickers", "unit": "bag", "category": "frozen"}],
        "match_plan": False})
    assert response.status_code == 200 and queued == [1]


def test_the_hourly_receipt_job_finishes_pending_links(tmp_vault, tmp_db, monkeypatch):
    import ingest_csa
    import ingest_receipts

    monkeypatch.setattr(ingest_receipts, "fetch_receipt_emails", lambda since_days: [])
    monkeypatch.setattr(ingest_csa, "run", lambda: {})
    monkeypatch.setattr(staple_links, "ask_model", Judge(POTSTICKERS))
    stock("Pork pot stickers")

    ingest_receipts.ingest(dry_run=True)
    assert staple("frozen potstickers")["linked_items"] == []
    ingest_receipts.ingest()
    assert staple("frozen potstickers")["linked_items"] == ["pork pot stickers"]


# ----- MCP tools -----

def test_links_are_visible_and_undoable_from_chat(tmp_vault, tmp_db):
    import mcp_server

    stock("Chicken pot stickers")
    staple_links.link_pending(Judge(POTSTICKERS))
    assert "on hand 1 · also counts: chicken pot stickers" in mcp_server.list_staples()

    said = mcp_server.set_staple_match("frozen potstickers", "Chicken pot stickers", False)
    assert "does not count" in said
    assert "also counts" not in mcp_server.list_staples()
    assert "Not saved" in mcp_server.set_staple_match("nope", "Chicken pot stickers", True)
