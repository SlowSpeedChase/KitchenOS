"""Building the living list (Shopping Lists/Next 7 Days.md): routes and plan-change trigger."""

import json
import threading
from uuid import uuid4

import pytest

import api_server
import lib.shopping_list_generator as slg
from api_server import app
from api_server import _sync_shopping_list_async as _REAL_SYNC
from lib import paths
from lib import serving_ledger as sl
from lib.safe_paths import shopping_list_path

TODAY = "2026-07-07"  # a Tuesday: the window is Jul 7-13, ISO weeks W28 and W29
W28, W29, W30 = "2026-W28", "2026-W29", "2026-W30"
LIVING = "Next 7 Days.md"


def recipe(title, *ingredients):
    rows = "\n".join(f"| {a} | {u} | {i} |" for a, u, i in ingredients)
    return (f"---\ntitle: {title}\nservings: 4\n---\n\n## Ingredients\n\n"
            f"| Amount | Unit | Ingredient |\n|--------|------|------------|\n{rows}\n")


RECIPES = {
    "Chili": recipe("Chili", ("2", "cup", "dried beans"), ("1", "lb", "ground beef")),
    "Salmon Bowl": recipe("Salmon Bowl", ("2", "fillet", "atlantic salmon")),
    "Tofu Stir Fry": recipe("Tofu Stir Fry", ("1", "block", "firm tofu")),
}


@pytest.fixture
def vault(tmp_db, tmp_vault, monkeypatch):
    recipes = tmp_vault / "Recipes"
    plans = tmp_vault / "Meal Plans"
    recipes.mkdir(parents=True)
    plans.mkdir(parents=True)
    for name, text in RECIPES.items():
        (recipes / f"{name}.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(slg, "RECIPES_PATH", recipes)
    monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plans)
    monkeypatch.setattr("lib.pantry.load_pantry", lambda: [])
    monkeypatch.setattr("lib.par_staples.fallback_items",
                        lambda pantry: [{"key": "milk", "text": "1 gal milk"}] if pantry is not None else None)
    monkeypatch.setattr("lib.par_staples.below_par", lambda pantry: [
        {"name": "milk", "text": "1 gal milk", "on_hand": 0, "quantity": 1, "unit": "gal"}])
    monkeypatch.setenv("KITCHENOS_TODAY", TODAY)
    monkeypatch.delenv("KITCHENOS_API_TOKEN", raising=False)
    return tmp_vault


@pytest.fixture
def client(vault):
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def cook(recipe_name, week, date):
    return sl.create_cook(recipe=recipe_name, week=week, scale=1.0,
                          servings_produced=4.0, date=date, meal="dinner")


def living_path():
    return shopping_list_path(paths.shopping_lists_dir(), "rolling")


def living_text():
    return living_path().read_text(encoding="utf-8") if living_path().exists() else ""


def generate(client, week="rolling", **extra):
    return client.post("/generate-shopping-list", json={"week": week, **extra})


def plan_window():
    """Two-week mixed window: Chili (W28, in), Salmon (W29, in), Tofu (W29, out)."""
    cook("Chili", W28, "2026-07-08")
    cook("Salmon Bowl", W29, "2026-07-13")
    cook("Tofu Stir Fry", W29, "2026-07-15")


# ---- weekly behaviour is unchanged -------------------------------------------

def test_weekly_generate_and_preview_responses_unchanged(client):
    cook("Chili", W28, "2026-07-07")
    cook("Salmon Bowl", W28, "2026-07-08")
    generated = generate(client, W28)
    assert generated.status_code == 200
    assert generated.get_json() == WEEKLY_GENERATE
    assert (paths.shopping_lists_dir() / f"{W28}.md").exists()
    preview = client.post("/api/shopping-list/preview", json={"week": W28})
    assert preview.status_code == 200
    assert preview.get_json() == WEEKLY_PREVIEW
    for bad in ("../outside", "2026-W54", "rolling-ish"):
        assert generate(client, bad).get_json() == {
            "success": False, "error": "week required (YYYY-WNN)"}
        assert client.post("/api/shopping-list/preview", json={"week": bad}
                           ).get_json() == {"error": "week required (YYYY-WNN)"}


WEEKLY_GENERATE = {
    "fallback_count": 1, "file": "Shopping Lists/2026-W28.md", "generated_count": 3,
    "inventory_credited_count": 0, "inventory_match_count": 0, "inventory_review_count": 0,
    "item_count": 4, "manual_count": 0, "recipes": ["Chili", "Salmon Bowl"],
    "success": True, "warnings": [],
}

def _line(item, amount, unit, display):
    return {"display": display, "from_pantry": None, "inventory_match_note": None,
            "item": item, "matched_inventory": None,
            "needed": {"amount": amount, "unit": unit}, "needed_display": display,
            "status": "buy", "to_buy": {"amount": amount, "unit": unit},
            "to_buy_display": display, "warning": None}


WEEKLY_PREVIEW = {
    "fallback_items": [{"name": "milk", "on_hand": 0, "par": 1, "text": "1 gal milk", "unit": "gal"}],
    "inventory_matches": [],
    "items": ["1 lb ground beef", "2 cups dried beans", "2 fillets atlantic salmon"],
    "lines": [_line("atlantic salmon", "2", "fillet", "2 fillets atlantic salmon"),
              _line("dried beans", "2", "cup", "2 cups dried beans"),
              _line("ground beef", "1", "lb", "1 lb ground beef")],
    "purchase_items": ["1 lb ground beef", "2 cups dried beans", "2 fillets atlantic salmon"],
    "recipes": ["Chili", "Salmon Bowl"], "source": "ledger", "success": True, "warnings": [],
}


# ---- generate / preview for the living list ----------------------------------

def test_generate_builds_note_from_in_window_demand_only(client):
    plan_window()
    result = generate(client)
    assert result.status_code == 200, result.get_json()
    body = result.get_json()
    assert body["success"] is True
    assert body["file"] == "Shopping Lists/Next 7 Days.md"
    assert body["window_start"] == TODAY
    assert body["label"] == "Jul 7 - Jul 13, 2026"
    text = living_text()
    assert "dried beans" in text and "atlantic salmon" in text
    assert "tofu" not in text
    assert body["generated_count"] == 3
    # no weekly note was written
    assert not (paths.shopping_lists_dir() / f"{W28}.md").exists()
    assert not (paths.shopping_lists_dir() / f"{W29}.md").exists()


def test_generate_on_the_next_day_rolls_the_note(client, monkeypatch):
    cook("Chili", W28, TODAY)           # bought for before tomorrow's window
    cook("Salmon Bowl", W29, "2026-07-13")
    assert generate(client).status_code == 200
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    by_text = {r["text"]: r for r in saved["rows"]}
    beans = next(r for t, r in by_text.items() if "dried beans" in t)
    added = client.post("/api/shopping-list/saved/rolling/items", json={"text": "paper towels"})
    assert added.status_code == 200
    manual_id = added.get_json()["added"]["id"]
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    for row_id in (beans["id"], manual_id):
        done = client.post("/api/shopping-list/saved/rolling/completion", json=dict(
            row_id=row_id, completed=True, expected_hash=saved["content_hash"],
            operation_id=str(uuid4())))
        assert done.status_code == 200, done.get_json()
        saved = done.get_json()
    # same day: rules 3 and 4 keep both ticked rows
    assert generate(client).status_code == 200
    text = living_text()
    assert "dried beans" in text and "paper towels" in text

    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")
    body = generate(client).get_json()
    assert body["window_start"] == "2026-07-08"
    text = living_text()
    assert "dried beans" not in text and "paper towels" not in text
    assert "atlantic salmon" in text
    assert client.get("/api/shopping-list/saved/rolling").get_json()["window_start"] == "2026-07-08"


def test_generator_failure_writes_nothing(client, monkeypatch):
    plan_window()
    assert generate(client).status_code == 200
    before = living_path().read_bytes()
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates",
                        lambda dates, pantry=None, **kw: {"success": False, "error": "model exploded",
                                                    "week_sources": {"2026-W28": "ledger"}})
    result = generate(client)
    assert result.status_code == 400
    assert result.get_json()["success"] is False
    assert "model exploded" in result.get_json()["error"]
    assert living_path().read_bytes() == before


def test_generator_failure_without_a_note_creates_none(client, monkeypatch):
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates",
                        lambda dates, pantry=None, **kw: {"success": False, "error": "model exploded",
                                                    "week_sources": {}})
    assert generate(client).status_code == 400
    assert not living_path().exists()


def test_no_plan_in_window_with_a_note_keeps_ticked_rows_and_is_not_an_error(client, monkeypatch):
    cook("Chili", W28, "2026-07-08")
    assert generate(client).status_code == 200
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    beans = next(r for r in saved["rows"] if "dried beans" in r["text"])
    client.post("/api/shopping-list/saved/rolling/completion", json=dict(
        row_id=beans["id"], completed=True, expected_hash=saved["content_hash"],
        operation_id=str(uuid4())))
    # Plans for the window vanish entirely (no ledger rows, no plan files).
    for c in sl.cooks_for_week(W28):
        sl.delete_cook(c["id"])
    result = generate(client)
    assert result.status_code == 200, result.get_json()
    body = result.get_json()
    assert body["success"] is True and body["window_start"] == TODAY
    text = living_text()
    assert "dried beans" in text  # ticked row waits for the roll
    assert "- [x]" in text
    # unticked generated rows are gone: no "ground beef"
    assert "ground beef" not in text


def test_no_plan_in_window_and_no_note_is_an_error_and_creates_none(client):
    result = generate(client)
    assert result.status_code == 400
    assert result.get_json()["success"] is False
    assert not living_path().exists()


def test_preview_rolling_adds_window_fields_and_writes_nothing(client):
    plan_window()
    result = client.post("/api/shopping-list/preview", json={"week": "rolling"})
    assert result.status_code == 200
    body = result.get_json()
    assert body["success"] is True
    assert body["window_start"] == TODAY
    assert body["label"] == "Jul 7 - Jul 13, 2026"
    assert sorted(body["items"]) == ["1 lb ground beef", "2 cups dried beans", "2 fillets atlantic salmon"]
    assert body["fallback_items"][0]["text"] == "1 gal milk"
    assert not living_path().exists()


def test_preview_rolling_failure_is_reported_as_failure(client):
    body = client.post("/api/shopping-list/preview", json={"week": "rolling"}).get_json()
    assert body["success"] is False and body["error"]
    assert "items" not in body


# ---- confirm and reminders refuse the living list ----------------------------

def test_confirm_and_reminders_reject_rolling_and_change_nothing(client, monkeypatch):
    plan_window()
    assert generate(client).status_code == 200
    before = living_path().read_bytes()
    from lib import pantry as pantry_module
    from lib.apple_integration import service as apple_service
    for name in ("apply_decisions", "save_pantry"):
        monkeypatch.setattr(api_server.pantry_module, name,
                            lambda *a, **k: pytest.fail("inventory touched"))
    monkeypatch.setattr(apple_service, "enqueue", lambda *a, **k: pytest.fail("reminders touched"))
    monkeypatch.setattr(api_server, "generate_shopping_list",
                        lambda *a, **k: pytest.fail("generator ran"))

    confirm = client.post("/api/shopping-list/confirm", json={
        "week": "rolling", "items_to_buy": ["1 lb ground beef"],
        "decisions": [{"item": "x", "action": "decrement"}]})
    assert confirm.status_code == 400
    assert "later" in confirm.get_json()["error"].lower()

    reminders = client.post("/send-to-reminders", json={"week": "rolling"})
    assert reminders.status_code == 400
    assert reminders.get_json()["success"] is False
    assert "later" in reminders.get_json()["error"].lower()
    assert living_path().read_bytes() == before


# ---- saved payload -----------------------------------------------------------

def test_saved_payload_for_rolling_has_window_label_and_stale(client, monkeypatch):
    plan_window()
    generate(client)
    body = client.get("/api/shopping-list/saved/rolling").get_json()
    assert body["week"] == "rolling"
    assert body["window_start"] == TODAY
    assert body["label"] == "Jul 7 - Jul 13, 2026"
    assert body["stale"] is False
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")
    body = client.get("/api/shopping-list/saved/rolling").get_json()
    assert body["stale"] is True
    assert body["window_start"] == TODAY
    assert body["label"] == "Jul 7 - Jul 13, 2026"


def test_saved_payload_for_a_manually_created_note_is_stale(client):
    assert client.post("/api/shopping-list/saved/rolling/items", json={"text": "limes"}).status_code == 200
    body = client.get("/api/shopping-list/saved/rolling").get_json()
    assert body["window_start"] is None
    assert body["stale"] is True


def test_saved_payload_for_a_week_has_no_window_fields(client):
    cook("Chili", W28, "2026-07-08")
    generate(client, W28)
    body = client.get(f"/api/shopping-list/saved/{W28}").get_json()
    assert set(body) == {"week", "content_hash", "rows"}


# ---- plan-change trigger -----------------------------------------------------

@pytest.fixture
def scheduled(monkeypatch):
    seen = []
    monkeypatch.setattr(api_server, "_sync_shopping_list_async", seen.append)
    return seen


def test_overlapping_week_schedules_rolling_sync_only_when_the_note_exists(client, scheduled):
    plan_window()
    api_server._regen_weeks(W28)
    assert scheduled == [W28]          # no note: weekly only, nothing created
    assert not living_path().exists()

    generate(client)
    scheduled.clear()
    api_server._regen_weeks(W29)
    assert sorted(scheduled) == sorted(["rolling", W29])


def test_week_outside_the_window_does_not_schedule_rolling(client, scheduled):
    plan_window()
    generate(client)
    api_server._regen_weeks(W30, "2026-W27")
    assert sorted(scheduled) == ["2026-W27", W30]


def test_two_overlapping_weeks_schedule_rolling_once(client, scheduled):
    plan_window()
    generate(client)
    api_server._regen_weeks(W28, W29, None)
    assert scheduled.count("rolling") == 1


def test_cook_route_in_overlapping_week_triggers_rolling(client, scheduled):
    plan_window()
    generate(client)
    scheduled.clear()
    resp = client.post("/api/cooks", json=dict(
        recipe="Chili", week=W28, scale=1.0, servings_produced=4.0,
        date="2026-07-09", meal="dinner"))
    assert resp.status_code == 201
    assert "rolling" in scheduled
    scheduled.clear()
    resp = client.post("/api/cooks", json=dict(
        recipe="Chili", week=W30, scale=1.0, servings_produced=4.0,
        date="2026-07-22", meal="dinner"))
    assert resp.status_code == 201
    assert "rolling" not in scheduled


def test_trigger_never_raises_into_the_request(client, scheduled, monkeypatch):
    plan_window()
    generate(client)
    monkeypatch.setenv("KITCHENOS_TODAY", "not-a-date")
    api_server._regen_weeks(W28)  # must not raise
    assert scheduled == [W28]


def _join_sync(key):
    for t in threading.enumerate():
        if t.name == f"shopping-sync-{key}":
            t.join(timeout=10)


def _sync_now(key):
    _REAL_SYNC(key)
    _join_sync(key)


def test_real_sync_rebuilds_the_living_note_after_a_plan_change(client):
    plan_window()
    generate(client)
    cook("Tofu Stir Fry", W29, "2026-07-12")
    _sync_now("rolling")
    assert "firm tofu" in living_text()


def test_real_sync_never_creates_the_note(client):
    plan_window()
    _sync_now("rolling")
    assert not living_path().exists()


def test_real_sync_never_clears_rows_on_a_generator_failure(client, monkeypatch):
    plan_window()
    generate(client)
    before = living_path().read_bytes()
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates",
                        lambda dates, pantry=None: {"success": False, "error": "boom",
                                                    "week_sources": {"2026-W28": "ledger"}})
    _sync_now("rolling")
    assert living_path().read_bytes() == before


def test_held_revision_conflict_is_retried_once_then_given_up_quietly(client, monkeypatch):
    from lib.apple_integration.models import RevisionConflict
    calls = []

    def conflict(week, use_pantry=True):
        calls.append(week)
        raise RevisionConflict("held")

    plan_window()
    generate(client)
    monkeypatch.setattr(api_server, "_rebuild_shopping_list", conflict)
    _sync_now("rolling")  # never raises
    assert calls == ["rolling", "rolling"]


def test_conflict_that_clears_on_retry_completes(client, monkeypatch):
    from lib.apple_integration.models import RevisionConflict
    real = api_server._rebuild_shopping_list
    calls = []

    def flaky(week, use_pantry=True):
        calls.append(week)
        if len(calls) == 1:
            raise RevisionConflict("held")
        return real(week, use_pantry=use_pantry)

    plan_window()
    generate(client)
    cook("Tofu Stir Fry", W29, "2026-07-12")
    monkeypatch.setattr(api_server, "_rebuild_shopping_list", flaky)
    _sync_now("rolling")
    assert len(calls) == 2 and "firm tofu" in living_text()


def test_rolling_and_week_coalesce_independently(client, monkeypatch):
    runs, gate = [], threading.Event()

    def slow_once(key):
        runs.append(key)
        gate.wait(timeout=5)

    monkeypatch.setattr(api_server, "_sync_shopping_list_once", slow_once)
    _REAL_SYNC(W28)
    _REAL_SYNC("rolling")      # a different key must start its own run
    _REAL_SYNC("rolling")      # but repeats of the same key coalesce
    deadline = threading.Event()
    for _ in range(100):
        if sorted(runs) == sorted(["rolling", W28]):
            break
        deadline.wait(0.05)
    assert sorted(runs) == sorted(["rolling", W28])
    gate.set()
    _join_sync(W28)
    _join_sync("rolling")
    assert sorted(runs) == sorted(["rolling", "rolling", W28])


# ---- the page: /current/shopping-list?start=today -----------------------------

PAGE = "/current/shopping-list?start=today"


def test_page_shows_the_living_note(client):
    plan_window()
    generate(client)
    response = client.get(PAGE)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "<h1>Next 7 days</h1>" in html
    assert '<div class="sub">Jul 7 - Jul 13, 2026</div>' in html
    assert 'data-list="rolling"' in html
    assert f'data-today="{TODAY}"' in html
    assert f'data-window-start="{TODAY}"' in html
    assert 'data-stale="false"' in html
    assert "dried beans" in html and "atlantic salmon" in html
    assert "<a href='/current/shopping-list'>Whole week</a>" in html
    assert "Send to Reminders" not in html and "button class=\"remind\"" not in html
    # the command bar gets no week: the key is not an ISO week
    assert '{"screen": "shopping"}' in html
    import re
    assert not re.search(r"\d{4}-W\d{2}", re.sub(r"<script.*?</script>", "", html, flags=re.S))


def test_page_accepts_todays_date(client):
    assert client.get(f"/current/shopping-list?start={TODAY}").status_code == 200


@pytest.mark.parametrize("query", ["start=2026-07-08", "start=2026-07-06", "start=nonsense",
                                   "start=today&week=2026-W28"])
def test_page_refuses_any_other_start(client, query):
    response = client.get(f"/current/shopping-list?{query}")
    assert response.status_code == 400
    if "nonsense" not in query and "week" not in query:
        assert "always starts today" in response.get_data(as_text=True)


def test_page_without_a_note_offers_to_build_it(client):
    response = client.get(PAGE)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-stale="false"' in html
    assert 'class="gen" data-week="rolling"' in html and "Build the list" in html
    assert not living_path().exists()


def test_a_stale_note_is_shown_and_the_get_writes_nothing(client):
    from lib.shopping_note import _METADATA, _decode, _encode
    plan_window()
    generate(client)
    text = living_text()
    meta = _decode(_METADATA.search(text).group(1))
    meta["window_start"] = "2026-07-06"
    living_path().write_text(
        _METADATA.sub(lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text, count=1),
        encoding="utf-8")
    before = living_path().read_bytes()
    response = client.get(PAGE)
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'data-stale="true"' in html and 'data-window-start="2026-07-06"' in html
    assert "Jul 6 - Jul 12, 2026" in html
    assert "dried beans" in html
    assert living_path().read_bytes() == before


def test_a_damaged_note_still_opens_marked_stale_and_the_get_writes_nothing(client):
    plan_window()
    generate(client)
    lines = living_text().splitlines()
    row = next(i for i, l in enumerate(lines) if "kitchenos-item:" in l)
    lines.insert(row, lines[row])  # a duplicated row id: parse_document refuses it
    living_path().write_text("\n".join(lines) + "\n", encoding="utf-8")
    from lib.shopping_note import parse_document
    with pytest.raises(RuntimeError):
        parse_document(living_text())
    before = living_path().read_bytes()
    response = client.get(PAGE)
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'data-stale="true"' in html
    assert "dried beans" in html and "atlantic salmon" in html
    assert "needs repairing" in html
    assert living_path().read_bytes() == before


def test_a_note_with_no_start_date_is_stale(client):
    plan_window()
    generate(client)
    from lib.shopping_note import _METADATA, _decode, _encode
    text = living_text()
    meta = _decode(_METADATA.search(text).group(1))
    meta.pop("window_start", None)
    living_path().write_text(
        _METADATA.sub(lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", text, count=1),
        encoding="utf-8")
    html = client.get(PAGE).get_data(as_text=True)
    assert 'data-stale="true"' in html and 'data-window-start=""' in html


def test_weekly_page_only_gains_the_window_link(client):
    cook("Chili", W28, "2026-07-07")
    generate(client, W28)
    html = client.get(f"/current/shopping-list?week={W28}").get_data(as_text=True)
    assert "<a href='/current/shopping-list?start=today'>Next 7 days</a>" in html
    assert 'data-list=' not in html
    assert '{"screen": "shopping", "week": "2026-W28"}' in html
    empty = client.get("/current/shopping-list?week=2026-W40").get_data(as_text=True)
    assert 'data-week="2026-W40"' in empty and "Generate shopping list" in empty


# ---- day roll: a purchase used up by a day that left the window ---------------

def _markdown_week_28_with_sunday_chili():
    days = [("Monday", 6), ("Tuesday", 7), ("Wednesday", 8), ("Thursday", 9),
            ("Friday", 10), ("Saturday", 11), ("Sunday", 12)]
    body = "# Meal Plan - Week 28 (Jul 6 - Jul 12, 2026)\n\n"
    for name, num in days:
        dinner = "[[Chili]]\n" if name == "Sunday" else ""
        body += (f"## {name} (Jul {num})\n### Breakfast\n\n### Lunch\n\n### Snack\n\n"
                 f"### Dinner\n{dinner}\n### Notes\n\n")
    return body


def _beans_row(client):
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    return saved, next(r for r in saved["rows"] if "dried beans" in r["text"])


def test_day_roll_across_iso_weeks_counts_a_markdown_day_that_left_as_used(client, monkeypatch, vault):
    # Sunday Jul 12 (W28, markdown-owned) and Tuesday Jul 14 (W29, ledger) each
    # need 2 cups of beans: 4 cups, bought and ticked on Jul 12.
    (vault / "Meal Plans" / f"{W28}.md").write_text(_markdown_week_28_with_sunday_chili())
    cook("Chili", W29, "2026-07-14")
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-12")
    assert generate(client).status_code == 200
    saved, beans = _beans_row(client)
    assert beans["text"] == "4 cups dried beans"
    done = client.post("/api/shopping-list/saved/rolling/completion", json=dict(
        row_id=beans["id"], completed=True, expected_hash=saved["content_hash"],
        operation_id=str(uuid4())))
    assert done.status_code == 200, done.get_json()
    # Monday Jul 13 (W29): Sunday was cooked, Saturday Jul 18 adds 2 cups.
    cook("Chili", W29, "2026-07-18")
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-13")
    body = generate(client).get_json()
    assert body["success"] is True and body["window_start"] == "2026-07-13"
    _, beans = _beans_row(client)
    assert beans["text"] == "2 cups dried beans (extra; 2 cups dried beans already bought)"
    assert beans["completed"] is False
    # A second rebuild the same day subtracts nothing more.
    before = living_text()
    assert generate(client).status_code == 200
    assert living_text() == before


def _add_recipe(vault, name, *ingredients):
    (vault / "Recipes" / f"{name}.md").write_text(recipe(name, *ingredients), encoding="utf-8")


def _tick(client, needle):
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    row = next(r for r in saved["rows"] if needle in r["text"])
    done = client.post("/api/shopping-list/saved/rolling/completion", json=dict(
        row_id=row["id"], completed=True, expected_hash=saved["content_hash"],
        operation_id=str(uuid4())))
    assert done.status_code == 200, done.get_json()


def _row(client, needle):
    saved = client.get("/api/shopping-list/saved/rolling").get_json()
    return next((r["text"], r["completed"]) for r in saved["rows"] if needle in r["text"])


def _undated(recipe_name, week, *slot_dates):
    made = sl.create_cook(recipe=recipe_name, week=week, scale=1.0, servings_produced=4.0)
    for d in slot_dates:
        sl.add_placement(made["id"], "slot", 1.0, date=d, meal="dinner")
    return made


def test_a_gap_build_failure_forgets_the_purchase(client, monkeypatch, vault):
    # An undated W29 cup of rice counts on Jul 7 and still counts on Jul 17.
    # Jul 14-16 were never in a stored window: measuring them fails.
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    _undated("Rice Bowl", W29)
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "rice")
    real = slg.generate_shopping_list_for_dates

    def failing_for_the_gap(dates, pantry=None, **kw):
        if min(dates).isoformat() == "2026-07-14":
            raise RuntimeError("boom")
        return real(dates, pantry, **kw)

    monkeypatch.setattr(slg, "generate_shopping_list_for_dates", failing_for_the_gap)
    _generate_on(client, monkeypatch, "2026-07-17")
    assert _row(client, "rice") == ("1 cup rice", False)  # forgotten, not kept
    before = living_text()
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates", real)
    _generate_on(client, monkeypatch, "2026-07-17")
    assert living_text() == before


def test_a_cook_stored_and_still_counted_is_not_used_by_the_gap(client, monkeypatch, vault):
    # The same W29 cook is in the Jul 7 record, counts for the gap days Jul
    # 14-16 and counts today: it is used by none of them.
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    _undated("Rice Bowl", W29)
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "rice")
    _generate_on(client, monkeypatch, "2026-07-17")
    assert _row(client, "rice") == ("1 cup rice", True)


def test_gap_dates_for_a_roll(client):
    from datetime import date, timedelta
    from lib.living_list import ALL_USED
    gap = api_server._living_gap_dates
    assert gap("2026-07-12", date(2026, 7, 13)) == []
    assert gap("2026-07-07", date(2026, 7, 14)) == []
    assert gap("2026-07-07", date(2026, 7, 17)) == [date(2026, 7, d) for d in (14, 15, 16)]
    assert gap("2026-06-13", date(2026, 7, 13)) == [
        date(2026, 6, 20) + timedelta(days=i) for i in range(23)]  # exactly 30 days
    assert gap("2026-06-12", date(2026, 7, 13)) is ALL_USED       # 31 days
    assert gap("2026-07-13", date(2026, 7, 13)) is None
    assert gap(None, date(2026, 7, 13)) is None
    assert gap("2026-07-14", date(2026, 7, 13)) == []
    assert gap("not-a-date", date(2026, 7, 13)) is ALL_USED


def test_nov1_tick_does_not_cover_a_dec11_need(client, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-11-01")
    cook("Chili", "2026-W44", "2026-11-02")
    assert generate(client).status_code == 200
    _tick(client, "dried beans")
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
    cook("Chili", "2026-W50", "2026-12-12")
    assert generate(client).get_json()["success"] is True
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    before = living_text()
    assert generate(client).status_code == 200
    assert living_text() == before


def test_damaged_note_at_a_roll_still_reduces_other_ticked_rows(client, monkeypatch):
    cook("Chili", W28, "2026-07-07")
    cook("Chili", W28, "2026-07-09")
    assert generate(client).status_code == 200
    _tick(client, "dried beans")
    _tick(client, "ground beef")
    text = living_text()
    lines = text.split("\n")
    i = next(i for i, l in enumerate(lines) if "ground beef" in l)
    lines.insert(i + 1, lines[i])  # a duplicated row: the strict parser refuses it
    living_path().write_text("\n".join(lines), encoding="utf-8")
    cook("Chili", W29, "2026-07-13")
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-07-08")
    assert generate(client).get_json()["success"] is True
    # Jul 7 used 2 cups of the 4 bought: the reduction ran, it was not skipped.
    assert _row(client, "dried beans") == (
        "2 cups dried beans (extra; 2 cups dried beans already bought)", False)
    assert _row(client, "ground beef") == (
        "1 lb ground beef (extra; 1 lb ground beef already bought)", False)
    before = living_text()
    assert generate(client).status_code == 200
    assert living_text() == before


def _note_built_on_jul_7(client):
    cook("Chili", W28, "2026-07-08")
    assert generate(client).status_code == 200


def test_gap_needs_failure_with_a_plan_is_all_used(client, monkeypatch):
    from datetime import date
    from lib.living_list import ALL_USED
    _note_built_on_jul_7(client)
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates", lambda dates, pantry=None, **kw: {
        "success": False, "error": "Recipe unreadable", "week_sources": {W29: "ledger"}})
    assert api_server._living_gap_needs(date(2026, 7, 17), set()) == (ALL_USED, TODAY)


def test_gap_dates_with_no_plan_used_nothing(client, monkeypatch):
    from datetime import date
    _note_built_on_jul_7(client)
    monkeypatch.setattr(slg, "generate_shopping_list_for_dates", lambda dates, pantry=None, **kw: {
        "success": False, "error": "No meal plan covers these dates", "week_sources": {}})
    assert api_server._living_gap_needs(date(2026, 7, 17), set()) == ({}, TODAY)


def test_gap_needs_count_a_gap_day_cook_and_skip_stored_and_today_cooks(client):
    from datetime import date
    from lib.shopping_note import generated_identity
    stored = _undated("Chili", W29)        # in the Jul 7 record
    _note_built_on_jul_7(client)           # window Jul 7-13, Chili on Jul 8
    gap_day = cook("Chili", W29, "2026-07-15")
    today_only = _undated("Chili", W29)    # created after; counted today
    needs, start = api_server._living_gap_needs(date(2026, 7, 17), {str(today_only["id"])})
    assert start == TODAY
    beans = needs[generated_identity({"item": "dried beans",
                                      "needed": {"amount": "2", "unit": "cup"}})]
    assert beans["unit"] == "tsp" and beans["value"] == pytest.approx(96.0, rel=1e-3)
    assert stored["id"] != gap_day["id"]


def test_gap_needs_read_a_damaged_note_tolerantly(client):
    from datetime import date
    _note_built_on_jul_7(client)
    cook("Chili", W29, "2026-07-15")
    text = living_text()
    lines = text.split("\n")
    i = next(i for i, l in enumerate(lines) if "dried beans" in l)
    lines.insert(i + 1, lines[i])
    living_path().write_text("\n".join(lines), encoding="utf-8")
    needs, start = api_server._living_gap_needs(date(2026, 7, 17), set())
    assert start == TODAY and isinstance(needs, dict) and needs


def test_gap_needs_without_a_stored_record_are_all_used(client):
    from datetime import date
    from lib.living_list import ALL_USED
    _note_built_on_jul_7(client)
    _edit_meta(lambda meta: meta.pop("counted"))
    assert api_server._living_gap_needs(date(2026, 7, 17), set()) == (ALL_USED, TODAY)


def test_unparseable_window_start_is_all_used(client):
    from datetime import date
    from lib.living_list import ALL_USED
    _note_built_on_jul_7(client)
    _edit_meta(lambda meta: meta.__setitem__("window_start", "someday"))
    assert api_server._living_gap_needs(date(2026, 7, 8), set()) == (ALL_USED, "someday")


def test_same_day_and_missing_note_pass_no_adjustment(client):
    from datetime import date
    assert api_server._living_gap_needs(date(2026, 7, 7), set()) == (None, None)
    _note_built_on_jul_7(client)
    assert api_server._living_gap_needs(date(2026, 7, 7), set()) == (None, TODAY)


def _meta():
    from lib.shopping_note import _METADATA, _decode
    return _decode(_METADATA.search(living_text()).group(1))


def _edit_meta(change):
    from lib.shopping_note import _METADATA, _encode
    meta = _meta()
    change(meta)
    living_path().write_text(_METADATA.sub(
        lambda m: f"<!-- kitchenos-shopping-v3:{_encode(meta)} -->", living_text(), count=1),
        encoding="utf-8")


# ---- an unscheduled cook is still to be cooked: a roll never uses it up --------

def _generate_on(client, monkeypatch, day):
    from lib.shopping_note import parse_document
    monkeypatch.setenv("KITCHENOS_TODAY", day)
    body = generate(client).get_json()
    assert body["success"] is True and body["window_start"] == day, body
    assert parse_document(living_text()).issues == {}  # the strict parser accepts it


def test_an_unscheduled_cook_ticked_on_day_one_stays_ticked_on_days_two_and_three(
        client, monkeypatch):
    sl.create_cook(recipe="Chili", week=W28, scale=1.0, servings_produced=4.0)
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    for day in ("2026-07-08", "2026-07-09"):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "dried beans") == ("2 cups dried beans", True), day


def test_a_dated_cook_on_day_one_still_reduces_at_the_roll(client, monkeypatch):
    cook("Chili", W28, "2026-07-07")
    cook("Chili", W28, "2026-07-09")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    cook("Chili", W29, "2026-07-13")
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == (
        "2 cups dried beans (extra; 2 cups dried beans already bought)", False)


def test_an_unscheduled_cook_placed_on_both_sides_of_the_roll_is_not_used_up(
        client, monkeypatch):
    made = sl.create_cook(recipe="Chili", week=W28, scale=1.0, servings_produced=4.0)
    sl.add_placement(made["id"], "slot", 1.0, date="2026-07-07", meal="dinner")
    sl.add_placement(made["id"], "slot", 1.0, date="2026-07-09", meal="dinner")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


# ---- a cook that leaves the window is counted as used exactly once ------------

def _undated_chili(*slot_dates):
    made = sl.create_cook(recipe="Chili", week=W28, scale=1.0, servings_produced=4.0)
    for d in slot_dates:
        sl.add_placement(made["id"], "slot", 1.0, date=d, meal="dinner")
    return made


def test_an_unscheduled_cook_is_used_up_on_the_roll_its_week_leaves(client, monkeypatch):
    # Reproduction 1: an undated W28 cook, and Chili again on Jul 19 (W29).
    _undated_chili()
    cook("Chili", W29, "2026-07-19")
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    for day in ("2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"):
        _generate_on(client, monkeypatch, day)  # W28 still overlaps: counted today
        assert _row(client, "dried beans") == ("2 cups dried beans", True), day
    _generate_on(client, monkeypatch, "2026-07-13")  # W28 left: the cook was used
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    # Used exactly once: a later roll does not take it again.
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-14")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


def test_a_cook_placed_on_both_sides_is_used_up_when_its_week_leaves(client, monkeypatch):
    # Reproduction 2: a W28 cook placed on Jul 12 and Jul 13, Chili on Jul 19.
    _undated_chili("2026-07-12", "2026-07-13")
    cook("Chili", W29, "2026-07-19")
    _generate_on(client, monkeypatch, "2026-07-12")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def test_a_cook_placed_only_on_days_that_left_is_used_up(client, monkeypatch):
    _undated_chili("2026-07-07")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    cook("Chili", W29, "2026-07-13")
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def test_a_cook_placed_on_both_sides_within_the_window_weeks_is_not_used_up(
        client, monkeypatch):
    _undated_chili("2026-07-07", "2026-07-09")
    cook("Chili", W29, "2026-07-13")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")  # 4 cups
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("4 cups dried beans", True)


def test_a_dated_cook_on_a_current_day_is_not_used_up(client, monkeypatch):
    cook("Chili", W28, "2026-07-08")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    cook("Chili", W29, "2026-07-13")
    _generate_on(client, monkeypatch, "2026-07-08")
    # Jul 7 had no cook: the 2 cups bought still cover Jul 8; only Jul 13 is new.
    assert _row(client, "dried beans") == (
        "2 cups dried beans (extra; 2 cups dried beans already bought)", False)


# Failing sequences from the recheck of 63dcd2b: placements on a later week's dates.

def test_a_cook_placed_jul_11_and_13_is_used_when_its_week_leaves(client, monkeypatch):
    _undated_chili("2026-07-11", "2026-07-13")
    cook("Chili", W29, "2026-07-19")
    _generate_on(client, monkeypatch, "2026-07-11")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-12")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _generate_on(client, monkeypatch, "2026-07-14")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def test_a_cook_placed_only_on_jul_13_is_used_when_its_week_leaves(client, monkeypatch):
    _undated_chili("2026-07-13")
    cook("Chili", W29, "2026-07-19")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    for day in ("2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "dried beans") == ("2 cups dried beans", True), day
    for day in ("2026-07-13", "2026-07-14"):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "dried beans") == ("2 cups dried beans", False), day


def _bought_tsp(needle):
    from lib.shopping_note import _METADATA, _decode
    text = living_text()
    meta = _decode(_METADATA.search(text).group(1))
    line = next(l for l in text.splitlines() if needle in l and "kitchenos-item:" in l)
    row_id = line.split("kitchenos-item:")[1].split()[0]
    bought = meta["rows"][row_id].get("bought")
    return None if bought is None else round(bought["value"], 3)


def test_five_dated_cooks_reduce_by_one_day_per_roll(client, monkeypatch, vault):
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    for d in range(7, 12):
        cook("Rice Bowl", W28, f"2026-07-{d:02d}")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "rice")  # 5 cups; the next rebuild records what was bought
    for n, day in enumerate(("2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11"), 1):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "rice") == (f"{5 - n} cup{'s' if 5 - n > 1 else ''} rice", True)
        assert _bought_tsp("rice") == 48.0 * (5 - n), day


def test_a_week_of_rolls_uses_every_cook_exactly_once(client, monkeypatch, vault):
    # 5 dated cups + 1 undated cup in W28, bought together on Jul 7. Rolling day
    # by day, the remembered purchase falls by exactly 6 cups in all.
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    for d in range(7, 12):
        cook("Rice Bowl", W28, f"2026-07-{d:02d}")
    sl.create_cook(recipe="Rice Bowl", week=W28, scale=1.0, servings_produced=4.0)
    cook("Rice Bowl", W29, "2026-07-19")  # enters the window on Jul 13
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "rice")
    bought = []
    for day in ("2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "rice")[1] is True, day
        bought.append(_bought_tsp("rice"))
    assert bought == [240.0, 192.0, 144.0, 96.0, 48.0]  # 6 cups bought
    _generate_on(client, monkeypatch, "2026-07-13")  # the undated cup is used now
    assert _row(client, "rice") == ("1 cup rice", False)
    assert _bought_tsp("rice") is None  # 6 cups used in all: one per cook


def test_the_everyday_undated_cook_is_never_reasked_while_its_week_is_in_the_window(
        client, monkeypatch):
    _undated_chili()
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    for day in ("2026-07-08", "2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"):
        _generate_on(client, monkeypatch, day)
        assert _row(client, "dried beans") == ("2 cups dried beans", True), day


def test_a_cook_placed_jul_7_and_jul_20_is_used_once_at_jul_8(client, monkeypatch):
    _undated_chili("2026-07-07", "2026-07-20")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    cook("Chili", W29, "2026-07-14")
    _generate_on(client, monkeypatch, "2026-07-08")  # used here: 0 left of 2
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    for day in ("2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12", "2026-07-13"):
        _generate_on(client, monkeypatch, day)  # not used a second time
        assert _row(client, "dried beans") == ("2 cups dried beans", True), day
    # Jul 14: the Jul 20 placement enters the window, but the window build only
    # reads cooks of the weeks it overlaps (W29, W30), so the W28 cook adds
    # nothing: the list shows the Jul 14 cook's 2 cups, still ticked.
    _generate_on(client, monkeypatch, "2026-07-14")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


def test_a_three_day_gap_uses_each_cook_once(client, monkeypatch, vault):
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    sl.create_cook(recipe="Rice Bowl", week=W28, scale=1.0, servings_produced=4.0)
    for d in (10, 11, 12):
        cook("Rice Bowl", W28, f"2026-07-{d}")
    cook("Rice Bowl", W29, "2026-07-14")
    _generate_on(client, monkeypatch, "2026-07-10")
    _tick(client, "rice")  # 5 cups; the next rebuild records what was bought
    # Jul 11 and 12 are skipped; W28 left. Used: the undated cup and Jul 10-12.
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "rice") == ("1 cup rice", True)
    assert _bought_tsp("rice") == 48.0


def test_a_cook_placed_before_its_own_week_is_used_at_the_roll(client, monkeypatch):
    # A W29 cook placed on Sunday Jul 12 (W28): used at the Jul 13 roll, but
    # the days that left (Jul 12, W28) do not read W29, so its need cannot be
    # measured. The purchase is forgotten rather than kept.
    made = sl.create_cook(recipe="Chili", week=W29, scale=1.0, servings_produced=4.0)
    sl.add_placement(made["id"], "slot", 1.0, date="2026-07-12", meal="dinner")
    cook("Chili", W29, "2026-07-19")
    _generate_on(client, monkeypatch, "2026-07-12")
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def _markdown_week(week_num, monday, dinners):
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    body = f"# Meal Plan - Week {week_num}\n\n"
    for i, name in enumerate(names):
        dinner = "[[Chili]]\n" if name in dinners else ""
        body += (f"## {name} (Jul {monday + i})\n### Breakfast\n\n### Lunch\n\n### Snack\n\n"
                 f"### Dinner\n{dinner}\n### Notes\n\n")
    return body


def test_a_ledger_week_then_a_markdown_week_rolls_each_day_once(client, monkeypatch, vault):
    cook("Chili", W28, "2026-07-12")
    (vault / "Meal Plans" / f"{W29}.md").write_text(_markdown_week(29, 13, {"Tuesday"}))
    _generate_on(client, monkeypatch, "2026-07-12")
    assert _row(client, "dried beans") == ("4 cups dried beans", False)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-13")  # the ledger Sunday was used
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    assert _bought_tsp("dried beans") == 96.0
    _generate_on(client, monkeypatch, "2026-07-14")  # Monday had no Chili
    assert _bought_tsp("dried beans") == 96.0
    _generate_on(client, monkeypatch, "2026-07-15")  # the markdown Tuesday was used
    assert "dried beans" not in living_text()


def test_a_markdown_week_then_a_ledger_week_rolls_each_day_once(client, monkeypatch, vault):
    (vault / "Meal Plans" / f"{W28}.md").write_text(_markdown_week(28, 6, {"Sunday"}))
    cook("Chili", W29, "2026-07-14")
    _generate_on(client, monkeypatch, "2026-07-12")
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-13")  # the markdown Sunday was used
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    assert _bought_tsp("dried beans") == 96.0
    _generate_on(client, monkeypatch, "2026-07-14")
    assert _bought_tsp("dried beans") == 96.0
    _generate_on(client, monkeypatch, "2026-07-15")  # the ledger Tuesday was used
    assert "dried beans" not in living_text()


def test_window_build_reports_what_each_cook_and_markdown_day_counted(client, vault):
    from datetime import date, timedelta
    (vault / "Meal Plans" / f"{W29}.md").write_text(_markdown_week(29, 13, {"Monday"}))
    counted = _undated_chili()
    dated = cook("Chili", W28, "2026-07-08")
    cook("Chili", W28, "2026-07-20")  # dated outside the window
    days = [date(2026, 7, 7) + timedelta(days=i) for i in range(7)]
    plain = slg.generate_shopping_list_for_dates(days, None)
    assert "contributions" not in plain and "counted_cook_ids" not in plain
    result = slg.generate_shopping_list_for_dates(days, None, contributions=True)
    contrib = result["contributions"]
    assert sorted(contrib["cooks"]) == sorted([counted["id"], dated["id"]])
    assert list(contrib["days"]) == ["2026-07-13"]
    assert sorted(l["item"] for l in contrib["cooks"][dated["id"]]) == [
        "dried beans", "ground beef"]
    assert {k: v for k, v in result.items() if k != "contributions"} == plain


def test_responses_carry_no_record(client):
    _undated_chili()
    bodies = [client.post("/api/shopping-list/preview", json={"week": "rolling"}).get_json(),
              generate(client).get_json(),
              client.get("/api/shopping-list/saved/rolling").get_json()]
    for body in bodies:
        assert not {"counted", "contributions", "counted_cook_ids"} & set(body), body


# ---- the note remembers what each build counted ------------------------------

def test_case_i_a_markdown_day_that_left_is_used_after_its_week_became_ledger(
        client, monkeypatch, vault):
    (vault / "Meal Plans" / f"{W29}.md").write_text(_markdown_week(29, 13, {"Monday"}))
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)
    _tick(client, "dried beans")
    cook("Chili", W29, "2026-07-16")  # W29 becomes ledger-owned
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    for day in ("2026-07-14", "2026-07-15"):
        _generate_on(client, monkeypatch, day)  # Monday's beans were eaten
        assert _row(client, "dried beans") == ("2 cups dried beans", False), day


def test_case_k_an_undated_cook_re_placed_after_shopping_is_used(client, monkeypatch):
    undated = _undated_chili()
    cook("Chili", W28, "2026-07-12")
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == ("4 cups dried beans", False)
    _tick(client, "dried beans")
    sl.add_placement(undated["id"], "slot", 4.0, date="2026-07-20", meal="dinner")
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    cook("Chili", W29, "2026-07-18")
    expected = {
        "2026-07-08": ("2 cups dried beans", True),
        "2026-07-09": ("2 cups dried beans", True),
        "2026-07-10": ("2 cups dried beans", True),
        "2026-07-11": ("2 cups dried beans", True),
        "2026-07-12": ("2 cups dried beans (extra; 2 cups dried beans already bought)", False),
        "2026-07-13": ("2 cups dried beans", False),
        "2026-07-14": ("2 cups dried beans", False),
    }
    for day, row in expected.items():
        _generate_on(client, monkeypatch, day)
        assert _row(client, "dried beans") == row, day


def test_a_cook_deleted_after_its_date_counts_as_used(client, monkeypatch):
    gone = cook("Chili", W28, "2026-07-08")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    sl.delete_cook(gone["id"])
    cook("Chili", W28, "2026-07-12")
    _generate_on(client, monkeypatch, "2026-07-09")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def test_a_cook_deleted_before_its_date_is_cancelled_and_its_purchase_kept(
        client, monkeypatch):
    gone = cook("Chili", W28, "2026-07-10")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    sl.delete_cook(gone["id"])
    cook("Chili", W28, "2026-07-12")
    # Not yet due and never cooked: moved or cancelled, not eaten. The beans
    # bought for Jul 10 cover Jul 12.
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


def test_a_cook_moved_out_of_the_window_counts_as_used(client, monkeypatch):
    moved = cook("Chili", W29, "2026-07-13")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    sl.move_cook(moved["id"], "2026-07-19", "dinner")  # past Jul 14, the next window's end
    cook("Chili", W28, "2026-07-12")
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


def test_a_doubled_scale_shows_as_extra_the_same_day(client, monkeypatch):
    doubled = cook("Chili", W28, "2026-07-08")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    sl.update_cook(doubled["id"], scale=2.0)
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == (
        "2 cups dried beans (extra; 2 cups dried beans already bought)", False)


def test_a_scale_edited_after_the_last_rebuild_is_dropped_at_the_stored_amount(
        client, monkeypatch):
    doubled = cook("Chili", W28, "2026-07-08")
    cook("Chili", W28, "2026-07-10")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")  # 4 cups
    _generate_on(client, monkeypatch, "2026-07-08")
    sl.update_cook(doubled["id"], scale=2.0)  # cooked double on Jul 8, no rebuild
    _generate_on(client, monkeypatch, "2026-07-09")
    # Dropped at the stored 2 cups, not the 4 used: the Jul 10 need stays
    # ticked (accepted: the record is what was shopped for).
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


def test_a_week_switching_from_ledger_to_markdown(client, monkeypatch, vault):
    (vault / "Meal Plans" / f"{W28}.md").write_text(_markdown_week(28, 6, {"Friday"}))
    only = cook("Chili", W28, "2026-07-08")  # W28 is ledger-owned
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    sl.delete_cook(only["id"])  # W28 falls back to its plan: Chili on Friday
    _generate_on(client, monkeypatch, TODAY)
    assert _row(client, "dried beans") == ("2 cups dried beans", True)
    # The deleted cook was not yet due: cancelled, so Friday is covered.
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("2 cups dried beans", True)


def test_no_stored_record_at_a_roll_forgets_purchases(client, monkeypatch):
    cook("Chili", W28, "2026-07-08")
    cook("Chili", W28, "2026-07-13")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, TODAY)
    _edit_meta(lambda meta: meta.pop("counted"))  # a note from before the record
    _generate_on(client, monkeypatch, "2026-07-08")
    assert _row(client, "dried beans") == ("4 cups dried beans", False)


def test_the_record_survives_a_tick_and_a_manual_add(client, monkeypatch):
    cook("Chili", W28, "2026-07-08")
    _generate_on(client, monkeypatch, TODAY)
    record = _meta()["counted"]
    assert record["cooks"] and record["days"] == {}
    _tick(client, "dried beans")
    added = client.post("/api/shopping-list/saved/rolling/items", json={"text": "paper towels"})
    assert added.status_code in (200, 201), added.get_json()
    assert _meta()["counted"] == record


def _journal_rows():
    import os
    import sqlite3
    with sqlite3.connect(os.environ["KITCHENOS_DB"]) as conn:
        return conn.execute("SELECT COUNT(*) FROM apple_file_edits").fetchone()[0]


def test_a_second_rebuild_the_same_day_writes_nothing(client, monkeypatch, vault):
    (vault / "Meal Plans" / f"{W29}.md").write_text(_markdown_week(29, 13, {"Monday"}))
    _undated_chili()
    cook("Chili", W28, "2026-07-08")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    _generate_on(client, monkeypatch, "2026-07-08")
    before, rows = living_path().read_bytes(), _journal_rows()
    _generate_on(client, monkeypatch, "2026-07-08")
    assert living_path().read_bytes() == before and _journal_rows() == rows


def test_a_ten_day_gap_uses_stored_and_gap_cooks_once(client, monkeypatch, vault):
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    _undated("Rice Bowl", W29)                 # counted Jul 7 and Jul 17
    cook("Rice Bowl", W28, "2026-07-08")       # stored, left
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "rice")                      # 2 cups
    cook("Rice Bowl", W29, "2026-07-15")       # a gap day, never in a stored window
    cook("Rice Bowl", W29, "2026-07-17")
    _generate_on(client, monkeypatch, "2026-07-17")
    # Used: Jul 8 (stored) and Jul 15 (gap): 2 cups. The undated cup is still
    # to be cooked; it and Jul 17 need 2 cups, none of them bought.
    assert _row(client, "rice") == ("2 cups rice", False)


def test_a_30_day_gap_is_measured_and_31_days_is_all_used(client, monkeypatch, vault):
    from datetime import date
    from lib.living_list import ALL_USED
    _add_recipe(vault, "Rice Bowl", ("1", "cup", "rice"))
    cook("Rice Bowl", "2026-W24", "2026-06-14")
    cook("Rice Bowl", "2026-W26", "2026-06-25")
    cook("Rice Bowl", "2026-W29", "2026-07-13")
    _generate_on(client, monkeypatch, "2026-06-13")
    _tick(client, "rice")
    needs, start = api_server._living_gap_needs(date(2026, 7, 13), set())
    assert start == "2026-06-13" and list(needs.values()) == [
        {"value": pytest.approx(48.0, rel=1e-3), "unit": "tsp"}]
    assert api_server._living_gap_needs(date(2026, 7, 14), set()) == (ALL_USED, "2026-06-13")
    _generate_on(client, monkeypatch, "2026-07-13")
    assert _row(client, "rice") == ("1 cup rice", False)


def test_the_gap_does_not_count_a_stored_cook_again(client, monkeypatch):
    # The reviewer's case: an undated W28 cook placed Jul 7 and Jul 20, built
    # Jul 7, next built Jul 22. It is used once, from the record.
    from datetime import date
    _undated_chili("2026-07-07", "2026-07-20")
    _generate_on(client, monkeypatch, TODAY)
    _tick(client, "dried beans")
    cook("Chili", W30, "2026-07-22")
    needs, _ = api_server._living_gap_needs(date(2026, 7, 22), set())
    assert needs == {}
    _generate_on(client, monkeypatch, "2026-07-22")
    assert _row(client, "dried beans") == ("2 cups dried beans", False)


# ---- a not-yet-due meal that disappears was moved or cancelled, not eaten -----

@pytest.fixture
def planner(client, monkeypatch):
    """The planner's own routes, with the background work they start stubbed."""
    monkeypatch.setattr(api_server, "_sync_shopping_list_async", lambda key: None)
    monkeypatch.setattr(api_server, "_precompute_tasks_async", lambda week: None)
    monkeypatch.setattr(api_server, "COOK_DEDUPE_WINDOW_S", 0.0)
    from lib.today import today
    monkeypatch.setattr(api_server, "_command_today", today)
    return client


def _week_of(day):
    from datetime import date
    y, w, _ = date.fromisoformat(day).isocalendar()
    return f"{y}-W{w:02d}"


def _add(client, recipe_name, day, meal="dinner"):
    made = client.post("/api/cooks", json={"recipe": recipe_name, "week": _week_of(day),
                                           "date": day, "meal": meal, "scale": 1.0})
    assert made.status_code == 201, made.get_json()
    return made.get_json()["id"]


def _delete(client, cook_id):
    assert client.delete(f"/api/cooks/{cook_id}").status_code == 200


def _move_across_weeks(client, cook_id, day):
    """The planner moves a meal to another week as delete + create."""
    cook = sl.get_cook(cook_id)
    _delete(client, cook_id)
    return _add(client, cook["recipe"], day, cook["meal"] or "dinner")


def _beans():
    return _row_or_none("dried beans")


def _row_or_none(needle):
    from lib.shopping_note import parse_document
    doc = parse_document(living_text())
    return next(((r.text, r.completed) for r in doc.rows if needle in r.text), None)


def _days(client, monkeypatch, expected):
    """Roll day by day; each day the beans row (text, ticked) and what was bought."""
    for day, (row, bought) in expected.items():
        _generate_on(client, monkeypatch, day)
        assert (_beans(), _bought_tsp("dried beans") if _beans() else None) == (row, bought), day


def test_delete_and_re_add_in_two_rebuilds_keeps_the_purchase(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-13")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _delete(planner, friday)
    _generate_on(planner, monkeypatch, TODAY)
    assert _beans() == ("2 cups dried beans", True)
    _add(planner, "Chili", "2026-07-10")              # a new id, same meal
    _days(planner, monkeypatch, {
        TODAY: (("4 cups dried beans", True), 192.0),
        "2026-07-08": (("4 cups dried beans", True), 192.0),
        "2026-07-09": (("4 cups dried beans", True), 192.0),
        "2026-07-10": (("4 cups dried beans", True), 192.0),
        "2026-07-11": (("2 cups dried beans", True), 96.0),   # used once, now
        "2026-07-12": (("2 cups dried beans", True), 96.0),
        "2026-07-13": (("2 cups dried beans", True), 96.0),
        "2026-07-14": (None, None),                            # all used: rule 3
    })


def test_delete_and_re_add_in_one_rebuild_keeps_the_purchase(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-13")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    _delete(planner, friday)
    _add(planner, "Chili", "2026-07-10")
    _days(planner, monkeypatch, {
        "2026-07-08": (("4 cups dried beans", True), 192.0),
        "2026-07-10": (("4 cups dried beans", True), 192.0),
        "2026-07-11": (("2 cups dried beans", True), 96.0),
        "2026-07-14": (None, None),
    })


def test_a_sunday_to_monday_move_stays_ticked_while_planned(planner, monkeypatch):
    sunday = _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    _move_across_weeks(planner, sunday, "2026-07-13")
    _days(planner, monkeypatch, {
        TODAY: (("2 cups dried beans", True), 96.0),
        "2026-07-08": (("2 cups dried beans", True), 96.0),
        "2026-07-09": (("2 cups dried beans", True), 96.0),
        "2026-07-10": (("2 cups dried beans", True), 96.0),
        "2026-07-11": (("2 cups dried beans", True), 96.0),
        "2026-07-12": (("2 cups dried beans", True), 96.0),
        "2026-07-13": (("2 cups dried beans", True), 96.0),
        "2026-07-14": (None, None),                    # eaten Monday: used
    })


def test_a_move_across_two_weeks_is_not_used(planner, monkeypatch):
    _add(planner, "Chili", "2026-07-10")
    sunday = _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _move_across_weeks(planner, sunday, "2026-07-21")  # W28 -> W30
    _days(planner, monkeypatch, {
        TODAY: (("2 cups dried beans", True), 192.0),
        "2026-07-08": (("2 cups dried beans", True), 192.0),
        "2026-07-10": (("2 cups dried beans", True), 192.0),
        "2026-07-11": (None, None),  # Friday used; nothing left needed: rule 3
    })


def test_a_cancelled_future_meal_leaves_its_ingredients_on_hand_for_a_later_need(
        planner, monkeypatch):
    _add(planner, "Chili", "2026-07-08")
    friday = _add(planner, "Chili", "2026-07-10")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _delete(planner, friday)
    _generate_on(planner, monkeypatch, TODAY)
    assert _beans() == ("2 cups dried beans", True)
    _add(planner, "Chili", "2026-07-12")             # intended: covered by what is on hand
    _days(planner, monkeypatch, {
        "2026-07-08": (("4 cups dried beans", True), 192.0),
        "2026-07-09": (("2 cups dried beans", True), 96.0),
    })


def test_a_cancelled_future_meal_s_ticked_row_leaves_by_rule_3(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    _delete(planner, friday)
    _days(planner, monkeypatch, {
        TODAY: (("2 cups dried beans", True), None),   # no longer planned: kept as ticked
        "2026-07-08": (None, None),
    })


def test_cooked_then_deleted_is_used(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    assert planner.patch(f"/api/cooks/{friday}",
                         json={"cooked_at": "2026-07-07T19:00:00"}).status_code == 200
    _generate_on(planner, monkeypatch, TODAY)        # the record sees it cooked
    _delete(planner, friday)
    _add(planner, "Chili", "2026-07-12")
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", False), None)})


def test_a_past_due_cook_deleted_is_used(planner, monkeypatch):
    tuesday = _add(planner, "Chili", "2026-07-07")
    _add(planner, "Chili", "2026-07-09")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _delete(planner, tuesday)                        # cleaned up on Jul 8, before the rebuild
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", True), 96.0)})


def test_an_undated_cook_deleted_while_its_week_is_current_is_cancelled(planner, monkeypatch):
    undated = _undated_chili()["id"]
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _delete(planner, undated)
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", True), 192.0)})


def test_an_undated_cook_deleted_after_its_week_ended_is_used(planner, monkeypatch):
    undated = _undated_chili()["id"]
    _add(planner, "Chili", "2026-07-14")
    _generate_on(planner, monkeypatch, "2026-07-12")
    _tick(planner, "dried beans")                    # 4 cups
    _delete(planner, undated)                        # on Jul 13: W28 has ended
    _days(planner, monkeypatch, {"2026-07-13": (("2 cups dried beans", True), 96.0)})


def _remove_by_command(client, say):
    body = client.post("/api/command", json={
        "text": say, "context": {"screen": "planner", "week": W28}}).get_json()
    if body["status"] == "confirm":
        body = client.post(f"/api/command/{body['command_id']}/answer",
                           json={"confirm": True}).get_json()
    assert body["status"] == "done", body
    return body["command_id"]


def _undo(client, command_id):
    assert client.post(f"/api/command/{command_id}/undo").get_json() == {"status": "undone"}


def test_undo_of_a_delete_the_same_day_uses_nothing(planner, monkeypatch):
    monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
    _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    command = _remove_by_command(planner, "take the chili off friday")
    _generate_on(planner, monkeypatch, TODAY)
    assert _beans() == ("2 cups dried beans", True)
    _undo(planner, command)                          # the same id comes back
    _days(planner, monkeypatch, {
        TODAY: (("4 cups dried beans", True), 192.0),
        "2026-07-08": (("4 cups dried beans", True), 192.0),
    })


def test_undo_of_a_delete_after_a_roll_counts_it_again_and_uses_nothing(planner, monkeypatch):
    monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
    _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    command = _remove_by_command(planner, "take the chili off friday")
    _generate_on(planner, monkeypatch, TODAY)        # cancelled: out of the record
    _generate_on(planner, monkeypatch, "2026-07-08")
    assert (_beans(), _bought_tsp("dried beans")) == (("2 cups dried beans", True), 192.0)
    _undo(planner, command)
    _days(planner, monkeypatch, {
        "2026-07-08": (("4 cups dried beans", True), 192.0),
        "2026-07-11": (("2 cups dried beans", True), 96.0),
    })


def test_a_cook_dragged_within_its_week_is_never_used_early(planner, monkeypatch):
    _add(planner, "Chili", "2026-07-08")
    friday = _add(planner, "Chili", "2026-07-10")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    moved = planner.post(f"/api/cooks/{friday}/move", json={"date": "2026-07-12",
                                                          "meal": "dinner"})
    assert moved.status_code == 200, moved.get_json()
    _days(planner, monkeypatch, {
        "2026-07-08": (("4 cups dried beans", True), 192.0),
        "2026-07-09": (("2 cups dried beans", True), 96.0),
        "2026-07-12": (("2 cups dried beans", True), 96.0),
        "2026-07-13": (None, None),
    })


def test_an_old_record_without_cook_details_uses_a_deleted_cook(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    _generate_on(planner, monkeypatch, TODAY)
    _edit_meta(lambda meta: meta["counted"].pop("meta"))  # as eb4fd3c wrote it
    _delete(planner, friday)
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", True), 96.0)})


def test_a_markdown_day_removed_after_shopping_is_carried_and_used_once_its_date_passes(
        client, monkeypatch, vault):
    plan = vault / "Meal Plans" / f"{W29}.md"
    plan.write_text(_markdown_week(29, 13, {"Thursday"}))
    _generate_on(client, monkeypatch, "2026-07-13")
    _tick(client, "dried beans")
    plan.write_text(_markdown_week(29, 13, {"Sunday"}))  # Thursday's Chili moved to Sunday
    _days(client, monkeypatch, {
        "2026-07-13": (("2 cups dried beans", True), 96.0),
        "2026-07-14": (("2 cups dried beans", True), 96.0),
        "2026-07-16": (("2 cups dried beans", True), 96.0),
        "2026-07-17": (("2 cups dried beans", False), None),  # Thursday used, by date
    })


def test_a_hand_written_week_re_entered_as_cooks_is_used_twice_an_over_ask(
        planner, monkeypatch, vault):
    (vault / "Meal Plans" / f"{W29}.md").write_text(
        _markdown_week(29, 13, {"Tuesday", "Saturday"}))
    _generate_on(planner, monkeypatch, "2026-07-13")
    _tick(planner, "dried beans")                    # 4 cups
    # The first ledger write into W29 imports its plan as cooks.
    _add(planner, "Salmon Bowl", "2026-07-15")
    _generate_on(planner, monkeypatch, "2026-07-13")
    assert _beans() == ("4 cups dried beans", True)
    # Jul 15: Tuesday is used as a recorded day and again as the imported cook.
    _days(planner, monkeypatch, {
        "2026-07-14": (("4 cups dried beans", True), 192.0),
        "2026-07-15": (("2 cups dried beans", False), None),
    })


# ---- a frozen or re-dated meal is judged on what the ledger says now ---------

def test_a_meal_frozen_then_deleted_is_used(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-13")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _generate_on(planner, monkeypatch, "2026-07-08")
    frozen = planner.post(f"/api/cooks/{friday}/freeze-rest", json={})
    assert frozen.status_code == 200, frozen.get_json()
    _generate_on(planner, monkeypatch, "2026-07-08")  # the rebuild the change triggers
    _delete(planner, friday)
    _add(planner, "Chili", "2026-07-12")
    # Frozen servings exist, so it was made: used. Jul 12 and 13 need 4 cups.
    _days(planner, monkeypatch, {"2026-07-09": (
        ("2 cups dried beans (extra; 2 cups dried beans already bought)", False), 96.0)})


def test_a_meal_dragged_to_a_past_day_then_deleted_is_used(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    assert planner.post(f"/api/cooks/{friday}/move",
                        json={"date": "2026-07-06", "meal": "dinner"}).status_code == 200
    _generate_on(planner, monkeypatch, TODAY)        # carried, its date refreshed
    _delete(planner, friday)
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", True), 96.0)})


def test_a_meal_dragged_to_a_past_day_marked_cooked_then_deleted_is_used(planner, monkeypatch):
    friday = _add(planner, "Chili", "2026-07-10")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")
    assert planner.post(f"/api/cooks/{friday}/move",
                        json={"date": "2026-07-06", "meal": "dinner"}).status_code == 200
    _generate_on(planner, monkeypatch, TODAY)
    assert planner.patch(f"/api/cooks/{friday}",
                         json={"cooked_at": "2026-07-06T19:00:00"}).status_code == 200
    _generate_on(planner, monkeypatch, TODAY)
    assert _meta()["counted"]["meta"][str(friday)] == ["2026-07-06", W28, 1]
    _delete(planner, friday)
    _days(planner, monkeypatch, {"2026-07-08": (("2 cups dried beans", True), 96.0)})


def test_a_meal_deleted_on_its_own_day_uncooked_is_cancelled(planner, monkeypatch):
    wednesday = _add(planner, "Chili", "2026-07-08")
    _add(planner, "Chili", "2026-07-12")
    _generate_on(planner, monkeypatch, TODAY)
    _tick(planner, "dried beans")                    # 4 cups
    _generate_on(planner, monkeypatch, "2026-07-08")
    _delete(planner, wednesday)                      # dated today: not yet due
    _days(planner, monkeypatch, {
        "2026-07-08": (("2 cups dried beans", True), 192.0),
        "2026-07-09": (("2 cups dried beans", True), 192.0),
    })


# ---- a living note that is not UTF-8 still opens, flagged for its repair -------

def test_an_undecodable_note_opens_stale_and_writes_nothing(client):
    plan_window()
    generate(client)
    raw = living_path().read_bytes().replace(b"dried beans", b"dried b\xe9ans", 1)
    living_path().write_bytes(raw)
    response = client.get(PAGE)
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'data-stale="true"' in html
    assert "dried b" in html
    assert living_path().read_bytes() == raw
