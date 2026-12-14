"""Tests for ledger + week-board API routes."""

import json
import sqlite3
import threading

import pytest

from api_server import app
# Bound at import, before conftest's autouse fixture replaces the module
# attribute with a no-op — these tests exercise the real threading.
from api_server import _precompute_tasks_async as _REAL_PRECOMPUTE
from lib import serving_ledger


@pytest.fixture
def client():
    """Create test client."""
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


def _create_cook(client, **over):
    body = dict(recipe="Chili", week="2026-W28", scale=1.5,
                servings_produced=6.0, date="2026-07-07", meal="dinner")
    body.update(over)
    return client.post("/api/cooks", json=body)


def test_create_and_board(client, tmp_db, tmp_vault):
    resp = _create_cook(client)
    assert resp.status_code == 201
    cook = resp.get_json()
    assert cook["unassigned"] == 5.0

    board = client.get("/api/week-board/2026-W28").get_json()
    assert len(board["cooks"]) == 1
    assert board["week"] == "2026-W28"


def test_overplacement_returns_409(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    resp = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 99})
    assert resp.status_code == 409


def test_bad_destination_returns_400(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    resp = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "compost", "count": 1})
    assert resp.status_code == 400


def test_move_endpoint(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    frozen = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 3}).get_json()
    resp = client.post(f"/api/placements/{frozen['id']}/move", json={
        "count": 2, "destination": "slot",
        "date": "2026-07-14", "meal": "lunch"})
    assert resp.status_code == 200
    assert resp.get_json()["to"]["count"] == 2.0


def test_mutations_regenerate_markdown(client, tmp_db, tmp_vault):
    _create_cook(client)
    plan = tmp_vault / "Meal Plans" / "2026-W28.md"
    assert plan.exists()
    assert "[[Chili]] x1.5" in plan.read_text(encoding="utf-8")


def test_week_board_invalid_week_400(client, tmp_db, tmp_vault):
    assert client.get("/api/week-board/garbage").status_code == 400


def test_ledger_busy_returns_503(client, tmp_db, tmp_vault, monkeypatch):
    """A concurrent writer holding the write lock surfaces as 503, not 500."""
    cook = _create_cook(client).get_json()

    def _locked(*a, **kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(serving_ledger, "add_placement", _locked)
    resp = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 1})
    assert resp.status_code == 503
    assert resp.get_json()["error"] == "ledger busy, retry"


def test_cook_create_regenerates_both_weeks_on_cross_week_date(client, tmp_db, tmp_vault):
    """cook.week and the week implied by `date` can differ; both must regen."""
    resp = _create_cook(client, week="2026-W28", date="2026-07-14")  # W28 -> W29
    assert resp.status_code == 201
    week_file = tmp_vault / "Meal Plans" / "2026-W28.md"
    cross_week_file = tmp_vault / "Meal Plans" / "2026-W29.md"
    assert week_file.exists()
    assert cross_week_file.exists()


def test_placement_patch_moving_date_regenerates_old_week(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    placement = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "slot",
        "date": "2026-07-07", "meal": "lunch", "count": 1}).get_json()

    old_week_file = tmp_vault / "Meal Plans" / "2026-W28.md"
    old_week_file.unlink()
    assert not old_week_file.exists()

    resp = client.patch(f"/api/placements/{placement['id']}", json={
        "date": "2026-07-14", "meal": "lunch"})  # moves into 2026-W29
    assert resp.status_code == 200
    assert old_week_file.exists(), "old week's markdown should be regenerated"
    assert (tmp_vault / "Meal Plans" / "2026-W29.md").exists()


def test_placement_create_unknown_cook_returns_404(client, tmp_db, tmp_vault):
    resp = client.post("/api/placements", json={
        "cook_id": 999999, "destination": "freezer", "count": 1})
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "cook not found"


def test_placement_patch_unknown_id_returns_404(client, tmp_db, tmp_vault):
    resp = client.patch("/api/placements/999999", json={"count": 1})
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "placement not found"


def test_placement_move_unknown_id_returns_404(client, tmp_db, tmp_vault):
    resp = client.post("/api/placements/999999/move", json={
        "count": 1, "destination": "freezer"})
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "placement not found"


def test_cook_create_null_scale_returns_400(client, tmp_db, tmp_vault):
    resp = _create_cook(client, scale=None)
    assert resp.status_code == 400


def test_cook_create_without_servings_uses_recipe_servings_times_scale(client, tmp_db, tmp_vault):
    """A caller that leaves servings_produced out (the Claude connector) gets
    the recipe's own servings x scale, the same rule the command bar uses."""
    recipes_dir = tmp_vault / "Recipes"
    recipes_dir.mkdir(parents=True, exist_ok=True)
    (recipes_dir / "Chili.md").write_text(
        "---\nservings: 6\n---\n\nSome chili.\n", encoding="utf-8")
    body = dict(recipe="Chili", week="2026-W28", scale=1.5,
                date="2026-07-07", meal="dinner")

    resp = client.post("/api/cooks", json=body)

    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["servings_produced"] == 9.0


def test_cook_create_explicit_zero_servings_returns_400(client, tmp_db, tmp_vault):
    resp = _create_cook(client, servings_produced=0)
    assert resp.status_code == 400


def test_import_legacy_week(client, tmp_db, tmp_vault):
    """A week's Markdown with [[links]] but no ledger cooks imports on demand:
    one cook per filled slot, scale = the entry's servings multiplier."""
    recipes_dir = tmp_vault / "Recipes"
    recipes_dir.mkdir(parents=True, exist_ok=True)
    (recipes_dir / "Chili.md").write_text(
        "---\nservings: 4\n---\n\nSome chili.\n", encoding="utf-8")

    plans_dir = tmp_vault / "Meal Plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "2026-W28.md").write_text(
        "# Meal Plan\n\n"
        "## Monday (Jul 6)\n"
        "### Breakfast\n"
        "### Lunch\n"
        "### Snack\n"
        "### Dinner\n"
        "[[Chili]] x2\n"
        "### Notes\n\n"
        "## Tuesday (Jul 7)\n"
        "### Breakfast\n"
        "### Lunch\n"
        "### Snack\n"
        "### Dinner\n"
        "### Notes\n\n",
        encoding="utf-8")

    resp = client.post("/api/week-board/2026-W28/import-legacy")
    assert resp.status_code == 200
    assert len(resp.get_json()["imported"]) == 1

    board = client.get("/api/week-board/2026-W28").get_json()
    assert len(board["cooks"]) == 1
    cook = board["cooks"][0]
    assert cook["recipe"] == "Chili"
    assert cook["scale"] == 2.0
    assert cook["servings_produced"] == 8.0
    assert cook["meal"] == "dinner"
    # Legacy assumption: all produced servings are placed at that slot.
    assert cook["unassigned"] == 0.0


def test_import_legacy_falls_back_to_default_servings(client, tmp_db, tmp_vault):
    """No frontmatter servings on the recipe file -> base servings default to 4."""
    plans_dir = tmp_vault / "Meal Plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "2026-W29.md").write_text(
        "## Monday (Jul 13)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Mystery Stew]]\n### Notes\n\n",
        encoding="utf-8")

    resp = client.post("/api/week-board/2026-W29/import-legacy")
    assert resp.status_code == 200

    board = client.get("/api/week-board/2026-W29").get_json()
    cook = board["cooks"][0]
    assert cook["scale"] == 1.0
    assert cook["servings_produced"] == 4.0


def test_import_legacy_already_has_cooks_returns_409(client, tmp_db, tmp_vault):
    """Idempotence guard: a week the ledger already owns must not be re-imported."""
    _create_cook(client, week="2026-W28")
    resp = client.post("/api/week-board/2026-W28/import-legacy")
    assert resp.status_code == 409
    assert resp.get_json()["error"] == "week already has ledger rows"


def test_import_legacy_409_when_foreign_placement_exists(client, tmp_db, tmp_vault):
    """A week with no cooks but a foreign slot placement (leftover dragged in)
    is already ledger-rendered — importing its leftover line would duplicate it."""
    cook = _create_cook(client).get_json()          # anchored in 2026-W28
    client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "slot",
        "date": "2026-07-14", "meal": "lunch", "count": 1})  # lands in 2026-W29
    _write_legacy_plan(tmp_vault, "2026-W29",
                       "## Monday (Jul 13)\n### Breakfast\n### Lunch\n"
                       "### Snack\n### Dinner\n[[Chili]] (leftover x1)\n"
                       "### Notes\n")
    resp = client.post("/api/week-board/2026-W29/import-legacy")
    assert resp.status_code == 409


def test_import_legacy_skips_leftover_lines(client, tmp_db, tmp_vault):
    """Even when import runs on a file containing a '(leftover xN)' line and
    the week has no ledger rows, no cook is created from that line."""
    _write_legacy_plan(tmp_vault, "2026-W29",
                       "## Monday (Jul 13)\n### Breakfast\n### Lunch\n"
                       "### Snack\n### Dinner\n[[Chili]] (leftover x1)\n"
                       "### Notes\n")
    resp = client.post("/api/week-board/2026-W29/import-legacy")
    assert resp.status_code == 200
    assert resp.get_json()["imported"] == []
    board = client.get("/api/week-board/2026-W29").get_json()
    assert board["cooks"] == []


def test_import_legacy_invalid_week_400(client, tmp_db, tmp_vault):
    resp = client.post("/api/week-board/garbage/import-legacy")
    assert resp.status_code == 400


# --- C1: first ledger write into a legacy week must import-then-render -------

LEGACY_W28 = (
    "# Meal Plan - Week 28\n\n"
    "## Monday (Jul 6)\n"
    "### Breakfast\n### Lunch\n### Snack\n"
    "### Dinner\n[[Chili]] x2\n"
    "### Notes\nPrep beans overnight\n\n"
    "## Tuesday (Jul 7)\n"
    "### Breakfast\n### Lunch\n### Snack\n### Dinner\n### Notes\n\n")


def _write_legacy_plan(tmp_vault, week, body):
    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    f = plans / f"{week}.md"
    f.write_text(body, encoding="utf-8")
    return f


def test_first_cook_into_legacy_week_imports_and_backs_up(client, tmp_db, tmp_vault):
    """Creating the first ledger row in a hand-edited week converts the
    week's [[links]] into cooks (with a backup) instead of clobbering them."""
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True)
    (recipes / "Chili.md").write_text(
        "---\nservings: 4\n---\n\nChili.\n", encoding="utf-8")
    plan = _write_legacy_plan(tmp_vault, "2026-W28", LEGACY_W28)

    resp = _create_cook(client, recipe="Soup", date="2026-07-08", meal="lunch")
    assert resp.status_code == 201

    board = client.get("/api/week-board/2026-W28").get_json()
    by_recipe = {c["recipe"]: c for c in board["cooks"]}
    assert set(by_recipe) == {"Chili", "Soup"}
    assert by_recipe["Chili"]["scale"] == 2.0
    assert by_recipe["Chili"]["servings_produced"] == 8.0

    text = plan.read_text(encoding="utf-8")
    assert "[[Chili]] x2" in text          # hand-edited link preserved as a cook
    assert "[[Soup]]" in text

    backups = list((tmp_vault / "Meal Plans" / ".history").glob("2026-W28_*.md"))
    assert len(backups) == 1
    assert "Prep beans overnight" in backups[0].read_text(encoding="utf-8")


def test_placement_move_into_legacy_week_imports_first(client, tmp_db, tmp_vault):
    """Dragging a frozen serving into a hand-edited week's slot converts
    that week before the mutation renders over it."""
    cook = _create_cook(client).get_json()          # 2026-W28
    frozen = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 2}).get_json()
    plan = _write_legacy_plan(
        tmp_vault, "2026-W29",
        "## Monday (Jul 13)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Stew]]\n### Notes\n")

    resp = client.post(f"/api/placements/{frozen['id']}/move", json={
        "count": 1, "destination": "slot",
        "date": "2026-07-14", "meal": "lunch"})
    assert resp.status_code == 200

    text = plan.read_text(encoding="utf-8")
    assert "[[Stew]]" in text                       # legacy link survived
    assert "[[Chili]] (leftover x1)" in text        # the dropped serving
    assert list((tmp_vault / "Meal Plans" / ".history").glob("2026-W29_*.md"))


def test_first_cook_into_week_with_foreign_placement_and_hand_link_imports_and_backs_up(
        client, tmp_db, tmp_vault):
    """Residual clobber path: a week with no cooks of its own but a foreign
    placement (dragged in from another week's cook) *and* a hand-written
    [[link]] added afterwards via the legacy UI. The old guard skipped the
    whole hook whenever the week had ANY ledger rows (cooks OR placements),
    so this hand link would silently get wiped by the next regen. It must
    now import (and be backed up first) exactly like a pristine legacy week."""
    anchor = _create_cook(client, recipe="Anchor", week="2026-W27",
                           date="2026-07-01", meal="dinner").get_json()
    # A serving of the W27 cook lands in W28 -- a "foreign" placement with
    # no cook of its own week.
    client.post("/api/placements", json={
        "cook_id": anchor["id"], "destination": "slot",
        "date": "2026-07-08", "meal": "lunch", "count": 1})

    assert serving_ledger.placements_for_week("2026-W28")
    assert not serving_ledger.cooks_for_week("2026-W28")

    # Simulate a user hand-planning a second meal through the legacy UI:
    # the file now mixes the auto-rendered leftover reference with a real
    # [[link]] the ledger has never seen.
    plan = tmp_vault / "Meal Plans" / "2026-W28.md"
    plan.write_text(
        "# Meal Plan - Week 28\n\n"
        "## Monday (Jul 6)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n### Notes\n\n"
        "## Wednesday (Jul 8)\n### Breakfast\n### Lunch\n"
        "[[Anchor]] (leftover x1)\n"
        "### Snack\n### Dinner\n"
        "[[Soup]] x1\n"
        "### Notes\n\n",
        encoding="utf-8")

    resp = _create_cook(client, recipe="Stew", week="2026-W28",
                         date="2026-07-09", meal="dinner")
    assert resp.status_code == 201

    board = client.get("/api/week-board/2026-W28").get_json()
    recipes_in_board = {c["recipe"] for c in board["cooks"]}
    assert "Soup" in recipes_in_board       # hand link imported, not wiped
    assert "Stew" in recipes_in_board

    backups = list((tmp_vault / "Meal Plans" / ".history").glob("2026-W28_*.md"))
    assert backups, "plan file must be backed up before import/render"


def test_notes_only_week_gets_backup_before_first_ledger_write(client, tmp_db, tmp_vault):
    """A notes-only plan file (no [[links]] at all) has nothing to import,
    but the old guard also skipped the backup for it -- the first ledger
    write into that week clobbered hand-written notes with no history. The
    backup must now be unconditional on the file existing, not on it
    containing a [[link]]."""
    plan = _write_legacy_plan(
        tmp_vault, "2026-W28",
        "# Meal Plan - Week 28\n\n"
        "## Monday (Jul 6)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n### Notes\nGrocery day, nothing planned yet.\n\n")

    resp = _create_cook(client, week="2026-W28", date="2026-07-07")
    assert resp.status_code == 201

    backups = list((tmp_vault / "Meal Plans" / ".history").glob("2026-W28_*.md"))
    assert len(backups) == 1
    assert "Grocery day" in backups[0].read_text(encoding="utf-8")

    # Nothing to import: only the one ledger cook we just created.
    board = client.get("/api/week-board/2026-W28").get_json()
    assert len(board["cooks"]) == 1


def test_placement_patch_date_into_legacy_week_imports_first(client, tmp_db, tmp_vault):
    """PATCHing a placement's date into a hand-edited legacy week must run
    the same import/backup hook as create/move -- it was the only
    mutating ledger route still missing the wiring."""
    cook = _create_cook(client).get_json()          # 2026-W28
    frozen = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "freezer", "count": 2}).get_json()
    plan = _write_legacy_plan(
        tmp_vault, "2026-W29",
        "## Monday (Jul 13)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Stew]]\n### Notes\n")

    resp = client.patch(f"/api/placements/{frozen['id']}", json={
        "destination": "slot", "date": "2026-07-14", "meal": "lunch"})
    assert resp.status_code == 200

    text = plan.read_text(encoding="utf-8")
    assert "[[Stew]]" in text                       # legacy link survived
    assert list((tmp_vault / "Meal Plans" / ".history").glob("2026-W29_*.md"))


def test_placement_create_into_legacy_week_imports_first(client, tmp_db, tmp_vault):
    """An unassigned serving placed into a hand-edited week's slot converts
    that week before the mutation renders over it."""
    cook = _create_cook(client).get_json()          # 2026-W28, 5 unassigned
    plan = _write_legacy_plan(
        tmp_vault, "2026-W29",
        "## Monday (Jul 13)\n### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Stew]]\n### Notes\n")

    resp = client.post("/api/placements", json={
        "cook_id": cook["id"], "destination": "slot",
        "date": "2026-07-13", "meal": "dinner", "count": 1})
    assert resp.status_code == 201

    text = plan.read_text(encoding="utf-8")
    assert "[[Stew]]" in text
    assert "[[Chili]] (leftover x1)" in text


# --- C2: deleting the last ledger row leaves a clean empty skeleton ----------

def test_delete_last_cook_writes_empty_skeleton(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    plan = tmp_vault / "Meal Plans" / "2026-W28.md"
    assert "[[Chili]]" in plan.read_text(encoding="utf-8")

    resp = client.delete(f"/api/cooks/{cook['id']}")
    assert resp.status_code == 200

    text = plan.read_text(encoding="utf-8")
    assert "[[" not in text        # no phantom links for the grocery fallback
    assert "## Monday" in text and "### Dinner" in text


# --- I4: garbage recipe frontmatter must not 500 the board -------------------

def test_week_board_garbage_nutrition_returns_json_not_500(client, tmp_db, tmp_vault):
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True)
    (recipes / "Garbage Stew.md").write_text(
        "---\nservings: 4\nnutrition_calories: \"lots\"\n---\n\nMystery.\n",
        encoding="utf-8")
    _create_cook(client, recipe="Garbage Stew")
    resp = client.get("/api/week-board/2026-W28")
    assert resp.status_code == 200
    board = resp.get_json()
    assert board["day_totals"]["2026-07-07"]["incomplete"] is True


# --- I5: legacy PUT must not clobber a ledger-managed week --------------------

def test_meal_plan_put_409_when_ledger_owns_week(client, tmp_db, tmp_vault):
    _create_cook(client)
    resp = client.put("/api/meal-plan/2026-W28", json={
        "week": "2026-W28", "days": []})
    assert resp.status_code == 409
    assert resp.get_json()["error"] == "week is ledger-managed"


def test_legacy_import_syncs_cook_history_to_the_recipe_note(client, tmp_db, tmp_vault):
    """Converting a hand-edited week must backfill its recipes' yields.

    The import creates cooks in bulk, bypassing the per-cook hook in
    api_cook_create. Without an explicit sync the ledger has rows while the
    recipe notes look untouched — reported from an iPad as "I don't see this on
    the recipe page anywhere" right after marking a plan card cooked.
    """
    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    (recipes / "Chili.md").write_text(
        "---\ntitle: Chili\nservings: 4\n---\n\n# Chili\n", encoding="utf-8")

    plans = tmp_vault / "Meal Plans"
    plans.mkdir(parents=True, exist_ok=True)
    (plans / "2026-W28.md").write_text(
        "# Meal Plan - Week 28\n\n"
        "## Monday (Jul 6)\n"
        "### Breakfast\n### Lunch\n### Snack\n"
        "### Dinner\n[[Chili]]\n### Notes\n\n",
        encoding="utf-8")

    assert client.post("/api/week-board/2026-W28/import-legacy").status_code == 200

    # A wikilink on a plan is intent, not evidence that anything was cooked, so
    # the import must NOT invent cook history for it. This assertion used to
    # read `cook_count: 1` — and that is exactly how 10 recipes came to carry
    # `last_cooked` against 2 real cooks in the live vault.
    body = (recipes / "Chili.md").read_text(encoding="utf-8")
    assert "cook_count:" not in body, (
        f"import wrote cook history for a meal that was only planned:\n{body}")

    # The guarantee the original report was actually about — "I don't see this
    # on the recipe page anywhere right after marking a plan card cooked" —
    # still holds, once it is genuinely cooked.
    cook_id = client.get("/api/week-board/2026-W28").get_json()["cooks"][0]["id"]
    client.patch(f"/api/cooks/{cook_id}", json={"cooked_at": "2026-07-06T18:00:00Z"})

    body = (recipes / "Chili.md").read_text(encoding="utf-8")
    assert "cook_count: 1" in body, (
        f"marking a card cooked left the recipe note unsynced:\n{body}")
    assert "observed_servings:" in body


# --- POST /api/cooks/<id>/move ---------------------------------------------


def test_move_cook_endpoint_moves_card_and_home_servings(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()

    resp = client.post(f"/api/cooks/{cook['id']}/move",
                       json={"date": "2026-07-09", "meal": "lunch"})

    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert (body["date"], body["meal"]) == ("2026-07-09", "lunch")
    slots = [p for p in body["placements"] if p["destination"] == "slot"]
    assert len(slots) == 1
    assert (slots[0]["date"], slots[0]["meal"]) == ("2026-07-09", "lunch")


def test_move_unknown_cook_returns_404(client, tmp_db, tmp_vault):
    resp = client.post("/api/cooks/9999/move",
                       json={"date": "2026-07-09", "meal": "dinner"})
    assert resp.status_code == 404


def test_move_cook_with_a_bad_meal_returns_400(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    resp = client.post(f"/api/cooks/{cook['id']}/move",
                       json={"date": "2026-07-09", "meal": "brunch"})
    assert resp.status_code == 400


def test_move_cook_outside_its_week_returns_400(client, tmp_db, tmp_vault):
    cook = _create_cook(client).get_json()
    resp = client.post(f"/api/cooks/{cook['id']}/move",
                       json={"date": "2026-07-20", "meal": "dinner"})
    assert resp.status_code == 400


def test_move_cook_regenerates_the_week_markdown(client, tmp_db, tmp_vault):
    """The Markdown is a view of the ledger; a move that doesn't regenerate it
    leaves the vault disagreeing with the board.

    Asserts the recipe changed *cells*, not merely that it is somewhere in the
    file — it was already there before the move, so a presence check would pass
    against an endpoint that never called _regen_weeks() at all.
    """
    cook = _create_cook(client).get_json()
    plan = tmp_vault / "Meal Plans" / "2026-W28.md"

    def cell(text, day, meal):
        day_body = text.split(f"## {day} ")[1].split("\n## ")[0]
        return day_body.split(f"### {meal}\n")[1].split("###")[0]

    assert "Chili" in cell(plan.read_text(), "Tuesday", "Dinner")

    client.post(f"/api/cooks/{cook['id']}/move",
                json={"date": "2026-07-09", "meal": "lunch"})

    after = plan.read_text()
    assert "Chili" in cell(after, "Thursday", "Lunch")
    assert "Chili" not in cell(after, "Tuesday", "Dinner")


# --- Closing the cook loop -------------------------------------------------
#
# Inventory had 0 of 239 rows ever use-stamped. Stock was incremented by
# receipts and decremented only by a shopping-list confirm whose UI trigger is
# unreachable dead code, so the kitchen's state only ever grew. `POST /api/cook`
# existed but had been called 4 times ever, and the two successes predate the
# use-stamping code. Recording a cook must close the loop by itself, from
# whichever surface did the recording.

class TestConsumeOnCookedTransition:
    def test_marking_cooked_consumes_the_recipe(self, client, tmp_db, tmp_vault, monkeypatch):
        calls = []
        # Patch where consumption actually happens — the shared helper the
        # nightly sweep also routes through, not a name in api_server.
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {})
        cook = _create_cook(client).get_json()
        client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert calls == [("Chili", 1.5)], "cooked_at transition did not consume"

    def test_scale_multiplies_what_is_consumed(self, client, tmp_db, tmp_vault, monkeypatch):
        calls = []
        # Patch where consumption actually happens — the shared helper the
        # nightly sweep also routes through, not a name in api_server.
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {})
        cook = _create_cook(client, scale=2.0, servings_produced=8.0).get_json()
        client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert calls == [("Chili", 2.0)]

    def test_consuming_is_idempotent(self, client, tmp_db, tmp_vault, monkeypatch):
        """Re-PATCHing an already-cooked row must not spend the pantry twice."""
        calls = []
        # Patch where consumption actually happens — the shared helper the
        # nightly sweep also routes through, not a name in api_server.
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {})
        cook = _create_cook(client).get_json()
        for _ in range(3):
            client.patch(f"/api/cooks/{cook['id']}",
                         json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert len(calls) == 1, f"consumed {len(calls)} times for one cook"

    def test_other_patches_do_not_consume(self, client, tmp_db, tmp_vault, monkeypatch):
        """A verdict or a note is not a cook."""
        calls = []
        # Patch where consumption actually happens — the shared helper the
        # nightly sweep also routes through, not a name in api_server.
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {})
        cook = _create_cook(client).get_json()
        # True, not 1: the verdict is binary by design and `_coerce_verdict`
        # rejects a bare int, so a `1` here would 400 and pass this test without
        # ever reaching the consumption branch it means to check.
        assert client.patch(f"/api/cooks/{cook['id']}",
                            json={"make_again": True}).status_code == 200
        client.patch(f"/api/cooks/{cook['id']}", json={"cook_note": "too salty"})
        client.patch(f"/api/cooks/{cook['id']}", json={"scale": 2.0})
        assert calls == []

    def test_clearing_cooked_at_does_not_consume(self, client, tmp_db, tmp_vault, monkeypatch):
        calls = []
        # Patch where consumption actually happens — the shared helper the
        # nightly sweep also routes through, not a name in api_server.
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {})
        cook = _create_cook(client).get_json()
        client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": "2026-07-07T18:00:00Z"})
        client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": None})
        assert len(calls) == 1

    def test_the_patch_returns_what_it_spent(self, client, tmp_db, tmp_vault, monkeypatch):
        """The cooked_at transition reports its consumption on the response.

        The board used to PATCH `cooked_at` and *then* POST `/api/cook` to get a
        summary to render — but the PATCH already consumed server-side, so the
        second call spent the pantry a second time (`consume_recipe` is not
        idempotent). Returning the summary here is what removes the client's
        reason to ask twice.
        """
        summary = {"recipe": "Chili", "consumed": [{"item": "beans", "after": 1,
                                                    "unit": "ct", "depleted": False}],
                   "skipped_staples": [], "not_tracked": [], "use_recorded": []}
        from lib import cook_sweep
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe",
                            lambda name, servings=1.0, **kw: summary)
        cook = _create_cook(client).get_json()
        resp = client.patch(f"/api/cooks/{cook['id']}",
                            json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["consumption"] == summary
        # Still the cook dict, not just the summary.
        assert body["id"] == cook["id"]

    def test_a_patch_that_does_not_consume_reports_no_consumption(
            self, client, tmp_db, tmp_vault):
        """A verdict is not a cook, so there is nothing to render a toast from."""
        cook = _create_cook(client).get_json()
        resp = client.patch(f"/api/cooks/{cook['id']}", json={"make_again": True})
        assert resp.status_code == 200
        assert resp.get_json()["consumption"] is None

    def test_a_failing_consume_reports_no_consumption(
            self, client, tmp_db, tmp_vault, monkeypatch):
        """A swallowed pantry error must not be rendered as a successful spend."""
        from lib import cook_sweep

        def boom(*a, **kw):
            raise RuntimeError("pantry exploded")
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe", boom)
        cook = _create_cook(client).get_json()
        resp = client.patch(f"/api/cooks/{cook['id']}",
                            json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert resp.get_json()["consumption"] is None

    def test_a_failing_consume_does_not_fail_the_patch(self, client, tmp_db, tmp_vault, monkeypatch):
        """Recording that you cooked something must survive a pantry error.

        The cook record is the user's memory; inventory is derived. Losing the
        record because a decrement raised would be the worse failure.
        """
        from lib import cook_sweep
        def boom(*a, **kw):
            raise RuntimeError("pantry exploded")
        monkeypatch.setattr(cook_sweep.cook_module, "consume_recipe", boom)
        cook = _create_cook(client).get_json()
        resp = client.patch(f"/api/cooks/{cook['id']}",
                            json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert resp.status_code == 200
        assert resp.get_json()["cooked_at"] is not None


class TestPrepPrecompute:
    """A plan change rebuilds the prep sidecar off-request, not on the next visit."""

    def test_a_ledger_mutation_schedules_a_precompute(self, client, tmp_db, tmp_vault, monkeypatch):
        seen = []
        import api_server
        monkeypatch.setattr(api_server, "_precompute_tasks_async", seen.append)
        _create_cook(client)
        assert "2026-W28" in seen

    def test_precompute_runs_off_the_request_thread(self, tmp_vault, monkeypatch):
        """llm_gate keys on Flask's thread-local request context.

        If this ever ran on the request thread it would inherit the 8 s web
        budget — the exact ceiling that makes a real answer impossible.
        """
        import api_server
        from lib import llm_gate
        observed = {}

        def fake_extract(week, force=False):
            observed["on_page_render"] = llm_gate.on_page_render()
            return {"week": week, "tasks": []}

        monkeypatch.setattr("lib.task_extractor.extract_tasks", fake_extract)
        with api_server.app.test_request_context("/"):
            assert llm_gate.on_page_render() is True   # we really are in one
            _REAL_PRECOMPUTE("2026-W28")
            for t in threading.enumerate():
                if t.name == "precompute-tasks-2026-W28":
                    t.join(timeout=5)
        assert observed.get("on_page_render") is False

    def test_a_burst_of_mutations_starts_one_precompute(self, tmp_vault, monkeypatch):
        started = []
        release = threading.Event()

        def slow_extract(week, force=False):
            started.append(week)
            release.wait(timeout=5)
            return {"week": week, "tasks": []}

        monkeypatch.setattr("lib.task_extractor.extract_tasks", slow_extract)
        for _ in range(5):
            _REAL_PRECOMPUTE("2026-W28")
        release.set()
        for t in threading.enumerate():
            if t.name == "precompute-tasks-2026-W28":
                t.join(timeout=5)
        assert len(started) == 1, f"started {len(started)} precomputes for one week"

    def test_a_failing_precompute_is_swallowed(self, tmp_vault, monkeypatch):
        """A missing sidecar is a slow page, never a broken mutation."""
        import api_server

        def boom(week, force=False):
            raise RuntimeError("classifier exploded")

        monkeypatch.setattr("lib.task_extractor.extract_tasks", boom)
        _REAL_PRECOMPUTE("2026-W28")
        for t in threading.enumerate():
            if t.name == "precompute-tasks-2026-W28":
                t.join(timeout=5)
        # No raise reaching here is the assertion; confirm the slot was freed.
        assert "2026-W28" not in api_server._PRECOMPUTING


class TestCookCreationIsIdempotent:
    """A double-tap must not become two cooks.

    `POST /api/cooks` had no idempotency, and the live ledger shows the result:
    cooks 20 and 21 are the same recipe in the same week, created three seconds
    apart, with no date or meal — a double-tap on a recipe page's "add to this
    week", which renders only inside the Freezer tab's Unscheduled tray, so the
    first tap looked like it had failed. The duplicates then multiplied that
    recipe's demand on the shopping list.
    """

    def test_an_immediate_repeat_returns_the_same_cook(self, client, tmp_db, tmp_vault):
        first = _create_cook(client)
        second = _create_cook(client)
        assert first.status_code == 201
        assert second.status_code == 200, "a repeat should not report a new creation"
        assert second.get_json()["id"] == first.get_json()["id"]

    def test_the_repeat_does_not_add_a_second_row(self, client, tmp_db, tmp_vault):
        _create_cook(client)
        _create_cook(client)
        assert len(serving_ledger.cooks_for_week("2026-W28")) == 1

    def test_undated_repeats_are_also_collapsed(self, client, tmp_db, tmp_vault):
        """The real duplicates carried no date and no meal."""
        a = _create_cook(client, date=None, meal=None)
        b = _create_cook(client, date=None, meal=None)
        assert b.get_json()["id"] == a.get_json()["id"]

    def test_a_different_slot_is_a_different_cook(self, client, tmp_db, tmp_vault):
        a = _create_cook(client, meal="dinner")
        b = _create_cook(client, meal="lunch")
        assert b.status_code == 201
        assert b.get_json()["id"] != a.get_json()["id"]

    def test_a_different_recipe_is_a_different_cook(self, client, tmp_db, tmp_vault):
        a = _create_cook(client)
        b = _create_cook(client, recipe="Tacos")
        assert b.status_code == 201
        assert b.get_json()["id"] != a.get_json()["id"]

    def test_cooking_the_same_dish_twice_is_still_allowed(self, client, tmp_db, tmp_vault, monkeypatch):
        """Deliberately making it again later must not be swallowed.

        The window is short on purpose: this guards a double-tap, not a repeat.
        """
        import api_server
        a = _create_cook(client)
        monkeypatch.setattr(api_server, "COOK_DEDUPE_WINDOW_S", 0)
        b = _create_cook(client)
        assert b.status_code == 201
        assert b.get_json()["id"] != a.get_json()["id"]


class TestReadingAWeekDoesNotWriteIt:
    """GET must not have side effects.

    `GET /api/meal-plan/<week>` created `Meal Plans/<week>.md` for any week
    asked about, and the planner's prev/next nav calls it per click with no
    bounds. That is where 2026-W52, 2027-W01 and 2030-W20 came from — and
    `sync_calendar.py` globs every plan file, so they shipped to the subscribed
    calendar daily.
    """

    # NOTE: this route reads the module constant `api_server.MEAL_PLANS_PATH`,
    # which the `tmp_vault` fixture (an env var) does not affect — so it must be
    # patched explicitly or these tests read the developer's real vault and pass
    # for the wrong reason.
    @pytest.fixture
    def plans(self, tmp_path, monkeypatch):
        import api_server
        d = tmp_path / "Meal Plans"
        d.mkdir()
        monkeypatch.setattr(api_server, "MEAL_PLANS_PATH", d)
        return d

    def test_reading_an_unplanned_week_creates_no_file(self, client, tmp_db, plans):
        resp = client.get("/api/meal-plan/2030-W20")
        assert resp.status_code == 200
        assert not (plans / "2030-W20.md").exists()
        assert list(plans.iterdir()) == [], "reading a week wrote something"

    def test_it_still_returns_a_usable_empty_week(self, client, tmp_db, plans):
        data = client.get("/api/meal-plan/2030-W20").get_json()
        assert len(data["days"]) == 7
        assert all(d["breakfast"] is None for d in data["days"])

    def test_an_existing_plan_is_still_read(self, client, tmp_db, plans):
        (plans / "2026-W28.md").write_text(
            "# Meal Plan - Week 28\n\n"
            "## Monday (Jul 6)\n"
            "### Breakfast\n### Lunch\n### Snack\n"
            "### Dinner\n[[Chili]]\n### Notes\n\n",
            encoding="utf-8")
        days = client.get("/api/meal-plan/2026-W28").get_json()["days"]
        assert any("Chili" in json.dumps(d) for d in days)


class TestObsidianAddGoesThroughTheLedger:
    """Obsidian's "Add to Meal Plan" button must not lose the recipe.

    `_schedule_recipe_directly` wrote a `[[wikilink]]` straight into the plan
    file with no ledger guard, unlike the PUT which 409s. On a week that already
    has cooks, `week_view.write_week_markdown` regenerates that file from the
    ledger on the very next chip drag — erasing the wikilink — and
    `_import_legacy_if_first_write` skips weeks that already have cooks, so it
    is never picked up either. The recipe vanishes with no error anywhere.
    """

    @pytest.fixture
    def plans(self, tmp_path, monkeypatch):
        import api_server
        d = tmp_path / "Meal Plans"
        d.mkdir()
        monkeypatch.setattr(api_server, "MEAL_PLANS_PATH", d)
        return d

    def _post(self, client, recipe="Chili", week="2026-W28", day="Monday", meal="dinner"):
        return client.post("/add-to-meal-plan", data={
            "recipe": recipe, "mode": "direct",
            "week": week, "day": day, "meal": meal})

    def test_adding_creates_a_cook(self, client, tmp_db, tmp_vault, plans):
        resp = self._post(client)
        assert resp.status_code == 200
        cooks = serving_ledger.cooks_for_week("2026-W28")
        assert [c["recipe"] for c in cooks] == ["Chili"]

    def test_the_cook_lands_on_the_right_day_and_slot(self, client, tmp_db, tmp_vault, plans):
        self._post(client, day="Wednesday", meal="lunch")
        cook = serving_ledger.cooks_for_week("2026-W28")[0]
        assert cook["date"] == "2026-07-08"      # Wednesday of 2026-W28
        assert cook["meal"] == "lunch"

    def test_a_recipe_added_to_a_board_week_survives_a_regen(self, client, tmp_db, tmp_vault, plans):
        """The actual failure: it used to be erased by the next mutation."""
        _create_cook(client)                      # week is now a board week
        self._post(client, recipe="Tacos", day="Tuesday", meal="dinner")
        from lib import week_view
        week_view.write_week_markdown("2026-W28")
        names = {c["recipe"] for c in serving_ledger.cooks_for_week("2026-W28")}
        assert "Tacos" in names

    def test_the_md_suffix_from_the_obsidian_button_is_stripped(self, client, tmp_db, tmp_vault, plans):
        """The button passes `?recipe=<file>.md`; the ledger keys on the name."""
        self._post(client, recipe="Chili.md")
        assert serving_ledger.cooks_for_week("2026-W28")[0]["recipe"] == "Chili"

    def test_a_bad_week_is_still_rejected(self, client, tmp_db, tmp_vault, plans):
        assert self._post(client, week="garbage").status_code == 400

    def test_a_bad_day_is_still_rejected(self, client, tmp_db, tmp_vault, plans):
        assert self._post(client, day="Blursday").status_code == 400

    def test_the_forms_title_cased_slot_is_accepted(self, client, tmp_db, tmp_vault, plans):
        """The Obsidian form posts "Dinner", matching the markdown headings."""
        self._post(client, meal="Dinner")
        assert serving_ledger.cooks_for_week("2026-W28")[0]["meal"] == "dinner"

    def test_an_unknown_slot_is_rejected_not_500(self, client, tmp_db, tmp_vault, plans):
        assert self._post(client, meal="Brunch").status_code == 400


# --- Bundles: a plate on the board -----------------------------------------

PLATE_RECIPE = """---
title: {name}
servings: {servings}
nutrition_calories: 500
nutrition_protein: 30
nutrition_carbs: 40
nutrition_fat: 20
nutrition_coverage: 0.95
---
"""


def _seed_plate(tmp_vault, name="Osso Buco Plate"):
    from lib import meal_loader
    from lib.meal_loader import Meal, SubRecipe

    recipes = tmp_vault / "Recipes"
    recipes.mkdir(parents=True, exist_ok=True)
    for r, s in (("Osso Buco", 4), ("Garlic Toast", 2)):
        (recipes / f"{r}.md").write_text(
            PLATE_RECIPE.format(name=r, servings=s), encoding="utf-8")
    meals = tmp_vault / "Meals"
    meals.mkdir(parents=True, exist_ok=True)
    meal_loader.save_meal(Meal(name=name, sub_recipes=[
        SubRecipe(recipe="Osso Buco"),
        SubRecipe(recipe="Garlic Toast", servings=0.5),
    ]), meals_dir=meals)
    return name


def _post_bundle(client, **over):
    body = dict(meal_name="Osso Buco Plate", week="2026-W28",
                date="2026-07-07", meal="dinner", scale=1.0)
    body.update(over)
    return client.post("/api/bundles", json=body)


class TestBundleRoutes:
    def test_create_returns_the_members(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        resp = _post_bundle(client)
        assert resp.status_code == 201
        b = resp.get_json()
        assert b["bundle_name"] == "Osso Buco Plate"
        assert [c["recipe"] for c in b["cooks"]] == ["Osso Buco", "Garlic Toast"]
        assert len({c["bundle_id"] for c in b["cooks"]}) == 1

    def test_the_plate_lands_in_the_day_totals(self, client, tmp_db, tmp_vault):
        """The point of the whole branch, at the API boundary."""
        _seed_plate(tmp_vault)
        _post_bundle(client)
        board = client.get("/api/week-board/2026-W28").get_json()
        # 1 serving of Osso Buco + 0.5 of Garlic Toast, both 500 kcal/serving.
        assert board["day_totals"]["2026-07-07"]["calories"] == 750
        assert board["day_totals"]["2026-07-07"]["incomplete"] is False

    def test_a_double_tap_returns_the_same_bundle(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        first = _post_bundle(client).get_json()
        again = _post_bundle(client)
        assert again.status_code == 200
        assert again.get_json()["bundle_id"] == first["bundle_id"]
        assert len(serving_ledger.cooks_for_week("2026-W28")) == 2

    def test_an_unknown_plate_is_404(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        assert _post_bundle(client, meal_name="No Such Plate").status_code == 404

    def test_a_bad_week_is_400(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        assert _post_bundle(client, week="nonsense").status_code == 400

    def test_create_regenerates_the_week_note(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        _post_bundle(client)
        md = (tmp_vault / "Meal Plans" / "2026-W28.md").read_text(encoding="utf-8")
        assert "> Plate: Osso Buco Plate" in md
        assert "[[Osso Buco]] x1" in md

    def test_planning_a_plate_writes_no_cook_history(self, client, tmp_db, tmp_vault):
        """Placing a plate is intent, not evidence that anything was cooked.

        Same rule the legacy import obeys: counting planned rows is how 10
        recipes came to carry `last_cooked` against 2 real cooks.
        """
        _seed_plate(tmp_vault)
        _post_bundle(client)
        for r in ("Osso Buco", "Garlic Toast"):
            body = (tmp_vault / "Recipes" / f"{r}.md").read_text(encoding="utf-8")
            assert "cook_count:" not in body, f"{r} invented cook history"

    def test_cooking_a_plate_syncs_history_for_every_member(
            self, client, tmp_db, tmp_vault):
        """Not just the first: each sub-recipe's note must learn its yield."""
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        client.patch(f"/api/bundles/{b['bundle_id']}",
                     json={"cooked_at": "2026-07-07T18:00:00Z"})
        for r in ("Osso Buco", "Garlic Toast"):
            body = (tmp_vault / "Recipes" / f"{r}.md").read_text(encoding="utf-8")
            assert "cook_count: 1" in body, f"{r} never learned it was cooked"

    def test_a_legacy_week_is_converted_before_the_plate_lands(
            self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        plans = tmp_vault / "Meal Plans"
        plans.mkdir(parents=True, exist_ok=True)
        (plans / "2026-W28.md").write_text(
            "## Monday (Jul 6)\n\n### Dinner\n[[Osso Buco]]\n", encoding="utf-8")
        _post_bundle(client)
        recipes = [c["recipe"] for c in serving_ledger.cooks_for_week("2026-W28")]
        # The hand-written Monday cook survived the conversion.
        assert recipes.count("Osso Buco") == 2
        assert (plans / "2026-W28.md.bak").exists() or \
            list(plans.glob(".history/*")), "no backup before the first write"

    def test_move_takes_every_member(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        resp = client.post(f"/api/bundles/{b['bundle_id']}/move",
                           json={"date": "2026-07-09", "meal": "lunch"})
        assert resp.status_code == 200
        assert all(c["date"] == "2026-07-09" for c in resp.get_json()["cooks"])

    def test_delete_removes_every_member(self, client, tmp_db, tmp_vault):
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        resp = client.delete(f"/api/bundles/{b['bundle_id']}")
        assert resp.status_code == 200
        assert resp.get_json()["cooks"] == 2
        assert serving_ledger.cooks_for_week("2026-W28") == []

    def test_delete_unknown_bundle_is_404(self, client, tmp_db, tmp_vault):
        assert client.delete("/api/bundles/nope").status_code == 404

    def test_patch_marks_the_whole_plate_cooked_once_each(
            self, client, tmp_db, tmp_vault, monkeypatch):
        """One 🍳 on a plate spends each member exactly once."""
        calls = []
        from lib import cook_sweep
        monkeypatch.setattr(
            cook_sweep.cook_module, "consume_recipe",
            lambda name, servings=1.0, **kw: calls.append((name, servings)) or {
                "recipe": name, "consumed": [], "skipped_staples": [],
                "not_tracked": [], "use_recorded": []})
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        resp = client.patch(f"/api/bundles/{b['bundle_id']}",
                            json={"cooked_at": "2026-07-07T18:00:00Z"})
        assert resp.status_code == 200
        assert sorted(calls) == [("Garlic Toast", 0.5), ("Osso Buco", 1.0)]
        assert len(resp.get_json()["consumption"]) == 2

    def test_one_verdict_answers_for_the_whole_plate(self, client, tmp_db, tmp_vault):
        """Otherwise verdict_nudge asks three times about one dinner."""
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        client.patch(f"/api/bundles/{b['bundle_id']}", json={"make_again": True})
        assert all(c["make_again"] is True
                   for c in serving_ledger.get_bundle(b["bundle_id"])["cooks"])

    def test_patch_rejects_a_field_that_is_not_bundle_wide(
            self, client, tmp_db, tmp_vault):
        """Scale is per-member — a plate scaled up is usually more protein, not
        more rice — so it must not be settable across the bundle by accident."""
        _seed_plate(tmp_vault)
        b = _post_bundle(client).get_json()
        resp = client.patch(f"/api/bundles/{b['bundle_id']}", json={"scale": 2.0})
        assert resp.status_code == 400

    def test_the_week_stays_ledger_managed(self, client, tmp_db, tmp_vault):
        """A bundle is cooks, so the legacy PUT must still refuse the week."""
        _seed_plate(tmp_vault)
        _post_bundle(client)
        resp = client.put("/api/meal-plan/2026-W28", json={"days": []})
        assert resp.status_code == 409


class TestCookWithoutASlotDefaultsToDinner:
    """Nothing should land in the Unscheduled tray just because a caller
    didn't name a slot. A cook POSTed without a date and/or meal is placed at
    dinner on the first free night of its week (from today onward)."""

    def test_no_slot_lands_on_a_dinner(self, client, tmp_db, tmp_vault):
        cook = _create_cook(client, date=None, meal=None).get_json()
        assert cook["meal"] == "dinner"
        # 2026-W28 is in the past, so the search starts on its Monday.
        assert cook["date"] == "2026-07-06"
        assert [(p["destination"], p["date"], p["meal"]) for p in cook["placements"]] == \
            [("slot", "2026-07-06", "dinner")]

    def test_next_one_takes_the_next_free_dinner(self, client, tmp_db, tmp_vault):
        _create_cook(client, date=None, meal=None)
        second = _create_cook(client, recipe="Tacos", date=None, meal=None).get_json()
        assert (second["date"], second["meal"]) == ("2026-07-07", "dinner")

    def test_a_given_meal_is_kept(self, client, tmp_db, tmp_vault):
        cook = _create_cook(client, date=None, meal="lunch").get_json()
        assert (cook["date"], cook["meal"]) == ("2026-07-06", "lunch")

    def test_a_given_date_gets_dinner(self, client, tmp_db, tmp_vault):
        cook = _create_cook(client, date="2026-07-09", meal=None).get_json()
        assert (cook["date"], cook["meal"]) == ("2026-07-09", "dinner")

    def test_undated_double_tap_is_still_one_cook(self, client, tmp_db, tmp_vault):
        a = _create_cook(client, date=None, meal=None)
        b = _create_cook(client, date=None, meal=None)
        assert b.status_code == 200
        assert b.get_json()["id"] == a.get_json()["id"]
        assert len(serving_ledger.cooks_for_week("2026-W28")) == 1


def test_default_slot_starts_today_and_falls_back_when_full(tmp_db):
    from datetime import date as _d
    today = _d(2026, 7, 9)  # Thursday of 2026-W28
    assert serving_ledger.default_slot("2026-W28", "dinner", today) == "2026-07-09"
    for day in ("2026-07-09", "2026-07-10", "2026-07-11", "2026-07-12"):
        serving_ledger.create_cook(recipe="X" + day, week="2026-W28",
                                   servings_produced=1.0, date=day, meal="dinner")
    # Every remaining night is taken: fall back to the first candidate.
    assert serving_ledger.default_slot("2026-W28", "dinner", today) == "2026-07-09"
    # A future week starts on its Monday.
    assert serving_ledger.default_slot("2026-W30", "dinner", today) == "2026-07-20"

# --- dislike guard: warn, don't block ---------------------------------------

_DISLIKE_PROFILE = ("## Vegetables built into meals\n\n"
                    "- **Dislike:** Bell pepper, pepperoncini. Do not infer other peppers.\n")
_RECIPE_ROWS = ("---\ntitle: \"{name}\"\n---\n\n## Ingredients\n\n"
                "| Amount | Unit | Ingredient |\n|---|---|---|\n{rows}")


def _write_recipe(vault, name, items):
    d = vault / "Recipes"
    d.mkdir(exist_ok=True)
    rows = "".join(f"| 1 | whole | {i} |\n" for i in items)
    (d / f"{name}.md").write_text(_RECIPE_ROWS.format(name=name, rows=rows))


def test_create_cook_warns_on_a_disliked_ingredient(client, tmp_db, tmp_vault):
    (tmp_vault / "My Meal System.md").write_text(_DISLIKE_PROFILE)
    _write_recipe(tmp_vault, "Pepper Salad", ["black beans", "red bell pepper, diced"])
    resp = _create_cook(client, recipe="Pepper Salad")
    assert resp.status_code == 201          # warned, not blocked
    assert resp.get_json()["dislike_hits"] == [
        {"recipe": "Pepper Salad", "item": "red bell pepper, diced",
         "dislike": "bell pepper"}]


def test_create_cook_payload_unchanged_when_clean(client, tmp_db, tmp_vault):
    (tmp_vault / "My Meal System.md").write_text(_DISLIKE_PROFILE)
    _write_recipe(tmp_vault, "Chili", ["beef", "red pepper flakes"])
    assert "dislike_hits" not in _create_cook(client).get_json()


def test_add_to_meal_plan_form_shows_the_warning(client, tmp_db, tmp_vault):
    (tmp_vault / "My Meal System.md").write_text(_DISLIKE_PROFILE)
    _write_recipe(tmp_vault, "Dilly Salad", ["olives", "pepperoncini"])
    html = client.get("/add-to-meal-plan?recipe=Dilly%20Salad.md").get_data(as_text=True)
    assert "contains something you dislike" in html and "pepperoncini" in html


# --- One owner per week: a leftover placed into an unplanned week ------------
#
# Week A (2026-W50, Mon Dec 7) holds a Stew cook of 4 servings. One spare
# serving is placed as a leftover on week B (2026-W51) Tue Dec 15 lunch. Week B
# has no plan of its own. Before the fix the grid save could then turn B's
# file into a plan of its own (a "mixed" week), and the next ledger write either
# imported the leftover a second time or wiped the markdown meals.
#
# Fixture recipes (per serving; `servings: 1` for the markdown meals so a
# whole batch is one serving and the two meanings of `xN` coincide):
#     Oats       servings 1   300 kcal  20 p  40 c   8 f   rolled oats
#     Stew       servings 4   500 kcal  30 p  40 c  20 f   beef chuck
#     Rice Bowl  servings 1   600 kcal  35 p  70 c  15 f   jasmine rice
#     Salad      servings 1   200 kcal  10 p  15 c  12 f   romaine

WEEK_A, WEEK_B = "2026-W50", "2026-W51"
TUE_B, WED_B = "2026-12-15", "2026-12-16"

_MIXED_RECIPE = """---
title: {name}
servings: {servings}
nutrition_calories: {cal}
nutrition_protein: {p}
nutrition_carbs: {c}
nutrition_fat: {f}
nutrition_coverage: 0.95
---

## Ingredients

| Amount | Unit | Ingredient |
|--------|------|------------|
| 1 | cup | {item} |
"""


class TestOneOwnerPerWeek:
    @pytest.fixture
    def vault(self, tmp_vault, tmp_db, monkeypatch):
        import lib.shopping_list_generator as slg
        recipes = tmp_vault / "Recipes"
        plans = tmp_vault / "Meal Plans"
        recipes.mkdir(parents=True)
        plans.mkdir(parents=True)
        for name, servings, cal, p, c, f, item in (
                ("Oats", 1, 300, 20, 40, 8, "rolled oats"),
                ("Stew", 4, 500, 30, 40, 20, "beef chuck"),
                ("Rice Bowl", 1, 600, 35, 70, 15, "jasmine rice"),
                ("Salad", 1, 200, 10, 15, 12, "romaine")):
            (recipes / f"{name}.md").write_text(_MIXED_RECIPE.format(
                name=name, servings=servings, cal=cal, p=p, c=c, f=f, item=item))
        monkeypatch.setattr(slg, "RECIPES_PATH", recipes)
        monkeypatch.setattr(slg, "MEAL_PLANS_PATH", plans)
        return tmp_vault

    def _leftover_into_b(self, client):
        """The Stew cook in week A, one serving placed on B's Tue lunch."""
        stew = _create_cook(client, recipe="Stew", week=WEEK_A, scale=1.0,
                            servings_produced=4.0, date="2026-12-08",
                            meal="dinner").get_json()
        resp = client.post("/api/placements", json={
            "cook_id": stew["id"], "destination": "slot",
            "date": TUE_B, "meal": "lunch", "count": 1})
        assert resp.status_code == 201
        return stew, resp.get_json()

    def _mixed_week_b(self, client, vault):
        """The state the old grid save produced: the leftover is both a ledger
        placement and a plain [[Stew]] line, beside two meals the ledger has
        never seen. Written with the grid save's own renderer."""
        from lib.meal_plan_parser import rebuild_meal_plan_markdown
        stew, placement = self._leftover_into_b(client)
        days = []
        for i, day in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday",
                                 "Friday", "Saturday", "Sunday")):
            entry = {"day": day, "date": f"2026-12-{14 + i}"}
            if day == "Tuesday":
                entry.update(breakfast={"name": "Oats", "servings": 1},
                             lunch={"name": "Stew", "servings": 1},
                             dinner={"name": "Rice Bowl", "servings": 1})
            days.append(entry)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.write_text(rebuild_meal_plan_markdown(WEEK_B, days), encoding="utf-8")
        return stew, placement, plan

    def _backups(self, vault, week=WEEK_B):
        return sorted((vault / "Meal Plans" / ".history").glob(f"{week}_*.md"))

    def _day(self, vault, iso):
        from lib import day_summary
        day = day_summary.for_week(WEEK_B, vault / "Recipes", vault)["days"][iso]
        t = day["totals"]
        return (t["calories"], t["protein"], t["carbs"], t["fat"])

    # B: the markdown PUT is refused on a placements-only week

    def test_put_409_on_a_week_with_only_a_placed_leftover(self, client, vault):
        self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        before = plan.read_text(encoding="utf-8")
        assert "[[Stew]] (leftover x1)" in before
        resp = client.put(f"/api/meal-plan/{WEEK_B}", json={"week": WEEK_B, "days": []})
        assert resp.status_code == 409
        body = resp.get_json()
        assert body["error"] == "week is ledger-managed"
        assert "leftover" in body["detail"]
        assert plan.read_text(encoding="utf-8") == before

    # C: no wipe of markdown meals the ledger has never seen

    def test_deleting_the_placement_keeps_week_b_markdown_meals(self, client, vault):
        _, placement, plan = self._mixed_week_b(client, vault)
        mixed = plan.read_text(encoding="utf-8")
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.status_code == 200
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]          # imported; Stew not
        text = plan.read_text(encoding="utf-8")
        assert "[[Oats]] x1" in text and "[[Rice Bowl]] x1" in text
        assert "[[Stew]]" not in text                  # the leftover is gone
        assert any(b.read_text(encoding="utf-8") == mixed for b in self._backups(vault))

    def test_deleting_the_source_cook_keeps_week_b_markdown_meals(self, client, vault):
        stew, _, plan = self._mixed_week_b(client, vault)
        mixed = plan.read_text(encoding="utf-8")
        resp = client.delete(f"/api/cooks/{stew['id']}")
        assert resp.status_code == 200
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]
        text = plan.read_text(encoding="utf-8")
        assert "[[Oats]] x1" in text and "[[Rice Bowl]] x1" in text
        assert "[[Stew]]" not in text
        assert any(b.read_text(encoding="utf-8") == mixed for b in self._backups(vault))

    def test_moving_the_leftover_to_the_freezer_keeps_and_regenerates_week_b(
            self, client, vault):
        _, placement, plan = self._mixed_week_b(client, vault)
        mixed = plan.read_text(encoding="utf-8")
        resp = client.post(f"/api/placements/{placement['id']}/move", json={
            "count": 1, "destination": "freezer"})
        assert resp.status_code == 200
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]
        text = plan.read_text(encoding="utf-8")
        assert "[[Oats]] x1" in text and "[[Rice Bowl]] x1" in text
        assert "[[Stew]]" not in text                  # not left stale either
        assert any(b.read_text(encoding="utf-8") == mixed for b in self._backups(vault))

    def test_a_placements_only_delete_with_no_markdown_meals_still_clears(
            self, client, vault):
        """The ordinary case is unchanged: B holds only the rendered leftover
        line, so removing the leftover leaves an empty week view."""
        _, placement = self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        assert client.delete(f"/api/placements/{placement['id']}").status_code == 200
        assert "[[" not in plan.read_text(encoding="utf-8")
        assert serving_ledger.cooks_for_week(WEEK_B) == []

    # D + E: a mixed week heals on its next ledger write, totals unchanged

    def test_a_mixed_week_heals_on_the_next_cook_without_double_counting(
            self, client, vault):
        import lib.shopping_list_generator as slg
        self._mixed_week_b(client, vault)
        # Before (read-side safety net, day_summary.week_parts): Tue =
        #   Oats 300/20/40/8 + Stew once (placed) 500/30/40/20
        #   + Rice Bowl 600/35/70/15 = 1400 / 85 / 150 / 43
        assert self._day(vault, TUE_B) == (1400, 85, 150, 43)

        resp = _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                            servings_produced=1.0, date=WED_B, meal="dinner")
        assert resp.status_code == 201

        cooks = serving_ledger.cooks_for_week(WEEK_B)
        assert sorted(c["recipe"] for c in cooks) == ["Oats", "Rice Bowl", "Salad"]
        # After: B is ledger-only. Tue = Oats x1 + Stew placement x1 + Rice Bowl
        #   x1 = 1400 / 85 / 150 / 43 again. (Importing the plain [[Stew]] line as
        #   a cook placed its whole batch of 4 there: +2000 kcal, 3400 / 205 / 310 / 103.)
        assert self._day(vault, TUE_B) == (1400, 85, 150, 43)
        # Wed = Salad x1 = 200 / 10 / 15 / 12
        assert self._day(vault, WED_B) == (200, 10, 15, 12)

        items = " | ".join(slg.generate_shopping_list(WEEK_B)["items"])
        assert "rolled oats" in items and "jasmine rice" in items and "romaine" in items
        assert "beef chuck" not in items               # Stew is week A's to buy

    def test_moving_a_plain_leftover_to_the_freezer_regenerates_week_b(
            self, client, vault):
        """The whole placement leaves B ("from" is None): B's view used to keep
        the leftover line, stale."""
        _, placement = self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        assert "[[Stew]] (leftover x1)" in plan.read_text(encoding="utf-8")
        resp = client.post(f"/api/placements/{placement['id']}/move", json={
            "count": 1, "destination": "freezer"})
        assert resp.status_code == 200
        assert "[[" not in plan.read_text(encoding="utf-8")

    def test_a_regen_without_the_import_hook_leaves_the_file_alone(self, client, vault):
        """The safety net under every route: one that forgets the hook gets a
        stale file, never a wiped one."""
        import api_server
        _, placement, plan = self._mixed_week_b(client, vault)
        mixed = plan.read_text(encoding="utf-8")
        serving_ledger.delete_placement(placement["id"])
        with app.test_request_context():
            api_server._regen_weeks(WEEK_B)
        assert plan.read_text(encoding="utf-8") == mixed

    # A: the board carries what a leftover chip needs

    def test_the_board_lists_leftovers_from_other_weeks(self, client, vault):
        stew, placement = self._leftover_into_b(client)
        board = client.get(f"/api/week-board/{WEEK_B}").get_json()
        assert board["cooks"] == []
        assert board["foreign_placements"] == [{
            "id": placement["id"], "cook_id": stew["id"], "recipe": "Stew",
            "date": TUE_B, "meal": "lunch", "count": 1.0}]
        # The cook's own week does not list its own servings as foreign.
        assert client.get(f"/api/week-board/{WEEK_A}").get_json()["foreign_placements"] == []


class TestFixRound1(TestOneOwnerPerWeek):
    """Review round 1. Same fixture as TestOneOwnerPerWeek (its tests run again
    here too, harmlessly). Hand-computed per-serving numbers are in its header."""

    def _remove_stew_by_command(self, client, monkeypatch):
        import api_server
        from datetime import date
        monkeypatch.setattr(api_server, "_command_today", lambda: date(2026, 12, 9))
        monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
        body = client.post("/api/command", json={
            "text": "take the stew off tuesday",
            "context": {"screen": "planner", "week": WEEK_A}}).get_json()
        if body["status"] == "confirm":
            body = client.post(f"/api/command/{body['command_id']}/answer",
                               json={"confirm": True}).get_json()
        assert body["status"] == "done", body
        assert [a["type"] for a in body["actions"]] == ["remove_cook"]
        return body

    # 1: the command bar's remove regenerates (and first imports) the leftover's week

    def test_command_remove_cook_clears_the_leftover_week(self, client, vault, monkeypatch):
        import lib.shopping_list_generator as slg
        self._leftover_into_b(client)
        self._remove_stew_by_command(client, monkeypatch)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        assert "[[Stew]]" not in plan.read_text(encoding="utf-8")
        from lib import day_summary
        # B had only the Stew leftover: Tue is now unplanned (not a phantom 500 kcal)
        tue = day_summary.for_week(WEEK_B, vault / "Recipes", vault)["days"][TUE_B]
        assert tue["planned"] is False
        result = slg.generate_shopping_list(WEEK_B)
        assert "beef chuck" not in " | ".join(result.get("items") or [])

    def test_command_remove_cook_imports_a_mixed_leftover_week_first(
            self, client, vault, monkeypatch):
        self._mixed_week_b(client, vault)
        self._remove_stew_by_command(client, monkeypatch)
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]          # Stew not imported
        # Tue = Oats 300/20/40/8 + Rice Bowl 600/35/70/15 = 900 / 55 / 110 / 23
        # (before the fix the plain [[Stew]] line stayed: 1400; and the next write
        #  imported it at its whole batch of 4: 300 + 2000 + 600 = 2900)
        assert self._day(vault, TUE_B) == (900, 55, 110, 23)
        _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                     servings_produced=1.0, date=WED_B, meal="dinner")
        assert self._day(vault, TUE_B) == (900, 55, 110, 23)

    # 2: a mixed week shows its unimported meals; Convert imports them

    def test_the_board_lists_unimported_meals_of_a_mixed_week(self, client, vault):
        self._mixed_week_b(client, vault)
        board = client.get(f"/api/week-board/{WEEK_B}").get_json()
        assert board["unimported_meals"] == [
            {"date": TUE_B, "meal": "breakfast", "name": "Oats", "kind": "recipe", "servings": 1.0,
             "carried_over": True},
            {"date": TUE_B, "meal": "dinner", "name": "Rice Bowl", "kind": "recipe", "servings": 1.0,
             "carried_over": True},
        ]                                               # the written-back Stew is the chip

    def test_no_unimported_meals_on_ordinary_weeks(self, client, vault):
        self._leftover_into_b(client)                   # B: only the rendered leftover line
        assert client.get(f"/api/week-board/{WEEK_B}").get_json()["unimported_meals"] == []
        assert client.get(f"/api/week-board/{WEEK_A}").get_json()["unimported_meals"] == []

    def test_convert_imports_the_week_and_reports_it(self, client, vault):
        _, _, plan = self._mixed_week_b(client, vault)
        resp = client.post(f"/api/week-board/{WEEK_B}/convert")
        assert resp.status_code == 200
        assert resp.get_json()["converted_weeks"] == [WEEK_B]
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]
        assert client.get(f"/api/week-board/{WEEK_B}").get_json()["unimported_meals"] == []
        text = plan.read_text(encoding="utf-8")
        assert "[[Oats]] x1" in text and "[[Stew]] (leftover x1)" in text
        # Tue unchanged by the conversion: 1400 / 85 / 150 / 43
        assert self._day(vault, TUE_B) == (1400, 85, 150, 43)

    def test_convert_on_a_week_with_nothing_to_convert_converts_nothing(self, client, vault):
        self._leftover_into_b(client)
        resp = client.post(f"/api/week-board/{WEEK_B}/convert")
        assert resp.status_code == 200 and resp.get_json()["converted_weeks"] == []

    # 3: a ledger week's mirror is never left stale

    def test_a_cook_move_rewrites_a_hand_edited_mirror(self, client, vault):
        salad = _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                             servings_produced=1.0, date=WED_B, meal="dinner").get_json()
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        edited = plan.read_text(encoding="utf-8").replace(
            "## Tuesday (Dec 15)\n### Breakfast\n", "## Tuesday (Dec 15)\n### Breakfast\n[[Oats]]\n")
        assert "[[Oats]]" in edited
        plan.write_text(edited, encoding="utf-8")
        resp = client.post(f"/api/cooks/{salad['id']}/move",
                           json={"date": "2026-12-17", "meal": "dinner"})
        assert resp.status_code == 200
        text = plan.read_text(encoding="utf-8")
        thursday = text.split("## Thursday")[1].split("## Friday")[0]
        assert "[[Salad]] x1" in thursday and "[[Oats]]" not in text
        assert any(b.read_text(encoding="utf-8") == edited for b in self._backups(vault))

    # 5: a conversion is reported

    def test_a_delete_that_converts_says_so(self, client, vault):
        _, placement, _ = self._mixed_week_b(client, vault)
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.get_json()["converted_weeks"] == [WEEK_B]
        assert resp.headers["X-KitchenOS-Converted-Weeks"] == WEEK_B
        assert "old format" in resp.get_json()["converted_message"]

    def test_a_write_that_converts_nothing_does_not_say_so(self, client, vault):
        _, placement = self._leftover_into_b(client)
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert "converted_weeks" not in resp.get_json()
        assert "X-KitchenOS-Converted-Weeks" not in resp.headers

    # minor: one snapshot per week per request

    def test_one_backup_per_week_per_request(self, client, vault):
        _, placement, _ = self._mixed_week_b(client, vault)
        client.delete(f"/api/placements/{placement['id']}")
        assert len(self._backups(vault)) == 1


class TestFixRound2(TestOneOwnerPerWeek):
    """Review round 2. Same fixture and per-serving numbers as TestOneOwnerPerWeek."""

    def _two_in_tue_dinner(self, client, vault):
        """The mixed week, with Tue dinner holding [[Rice Bowl]] and [[Salad]]."""
        stew, placement, plan = self._mixed_week_b(client, vault)
        lines = plan.read_text(encoding="utf-8").splitlines()
        i = next(n for n, line in enumerate(lines) if "[[Rice Bowl]]" in line)
        lines.insert(i + 1, "[[Salad]]")
        plan.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return stew, placement, plan

    def _no_bg(self, monkeypatch):
        import api_server
        queued = []
        monkeypatch.setattr(api_server, "_precompute_tasks_async", lambda wk: queued.append(wk))
        monkeypatch.setattr(api_server, "_sync_shopping_list_async", lambda wk: queued.append(wk))
        return queued

    # 1: an unreadable or unrenderable plan file never fails a write, never is wiped

    def _unreadable_read(self, monkeypatch, path):
        import pathlib
        real = pathlib.Path.read_text

        def read_text(self, *a, **kw):
            if self == path:
                raise OSError("simulated unreadable file")
            return real(self, *a, **kw)
        monkeypatch.setattr(pathlib.Path, "read_text", read_text)

    def test_an_unreadable_plan_file_does_not_fail_a_delete(self, client, vault, monkeypatch):
        _, placement, plan = self._mixed_week_b(client, vault)
        before = plan.read_bytes()
        self._unreadable_read(monkeypatch, plan)
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.status_code == 200, resp.get_json()
        assert plan.read_bytes() == before

    def test_a_plan_path_that_is_a_directory_does_not_fail_a_delete(self, client, vault):
        _, placement = self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.unlink()
        plan.mkdir()
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.status_code == 200, resp.get_json()
        assert plan.is_dir()

    def test_an_invalid_utf8_plan_file_does_not_fail_a_delete(self, client, vault):
        _, placement = self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        raw = b"# Meal Plan\n## Tuesday (Dec 15)\n### Dinner\n[[Rice Bowl]] \xff\xfe\n"
        plan.write_bytes(raw)
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.status_code == 200, resp.get_json()
        assert plan.read_bytes() == raw

    def test_a_failed_render_does_not_fail_a_delete(self, client, vault, monkeypatch):
        from lib import week_view
        _, placement, plan = self._mixed_week_b(client, vault)
        before = plan.read_bytes()

        def boom(*a, **kw):
            raise RuntimeError("simulated render failure")
        monkeypatch.setattr(week_view, "render_week_markdown", boom)
        resp = client.delete(f"/api/placements/{placement['id']}")
        assert resp.status_code == 200, resp.get_json()
        assert plan.read_bytes() == before

    def test_a_write_in_another_week_is_not_failed_by_an_unreadable_b(
            self, client, vault, monkeypatch):
        stew, _, plan = self._mixed_week_b(client, vault)
        self._unreadable_read(monkeypatch, plan)
        before = plan.read_bytes()
        resp = client.delete(f"/api/cooks/{stew['id']}")      # A's cook, B's leftover
        assert resp.status_code == 200, resp.get_json()
        assert plan.read_bytes() == before

    # 2: Convert validates the week and the file

    @pytest.mark.parametrize("week", ["2026-W00", "2026-W54", "2026-W99", "2025-W53"])
    def test_convert_refuses_a_week_that_does_not_exist(self, client, vault, monkeypatch, week):
        queued = self._no_bg(monkeypatch)
        resp = client.post(f"/api/week-board/{week}/convert")
        assert resp.status_code == 400
        assert "week" in resp.get_json()["error"].lower()
        assert queued == []
        assert not (vault / "Meal Plans" / f"{week}.md").exists()

    def test_convert_accepts_week_53_of_a_long_year(self, client, vault, monkeypatch):
        self._no_bg(monkeypatch)
        assert client.post("/api/week-board/2026-W53/convert").status_code == 200

    def test_convert_of_an_unreadable_file_is_a_400(self, client, vault, monkeypatch):
        _, _, plan = self._mixed_week_b(client, vault)
        before = plan.read_bytes()
        queued = self._no_bg(monkeypatch)
        self._unreadable_read(monkeypatch, plan)
        resp = client.post(f"/api/week-board/{WEEK_B}/convert")
        assert resp.status_code == 400
        assert "could not be read" in resp.get_json()["error"]
        assert queued == [] and plan.read_bytes() == before

    # 3: a second entry in a slot is not imported, and every report says so

    def test_board_lists_every_entry_and_marks_the_one_convert_drops(self, client, vault):
        self._two_in_tue_dinner(client, vault)
        board = client.get(f"/api/week-board/{WEEK_B}").get_json()
        assert board["unimported_meals"] == [
            {"date": TUE_B, "meal": "breakfast", "name": "Oats", "kind": "recipe",
             "servings": 1.0, "carried_over": True},
            {"date": TUE_B, "meal": "dinner", "name": "Rice Bowl", "kind": "recipe",
             "servings": 1.0, "carried_over": True},
            {"date": TUE_B, "meal": "dinner", "name": "Salad", "kind": "recipe",
             "servings": 1.0, "carried_over": False},
        ]

    def test_convert_names_the_meal_it_did_not_carry_over(self, client, vault):
        self._two_in_tue_dinner(client, vault)
        # Before: Tue = Oats 300 + Stew 500 + Rice Bowl 600 + Salad 200 = 1600 kcal
        assert self._day(vault, TUE_B)[0] == 1600
        resp = client.post(f"/api/week-board/{WEEK_B}/convert")
        body = resp.get_json()
        assert body["converted_weeks"] == [WEEK_B]
        assert body["skipped_meals"] == [
            {"week": WEEK_B, "date": TUE_B, "meal": "dinner", "name": "Salad"}]
        assert "Salad" in body["converted_message"]
        assert "history" in body["converted_message"]
        from urllib.parse import unquote
        assert "Salad" in unquote(resp.headers["X-KitchenOS-Converted-Message"])
        names = sorted(c["recipe"] for c in serving_ledger.cooks_for_week(WEEK_B))
        assert names == ["Oats", "Rice Bowl"]                    # the import rule is unchanged
        # After: Tue = 300 + 500 + 600 = 1400 (Salad's 200 is the one named as dropped)
        assert self._day(vault, TUE_B)[0] == 1400
        assert any("[[Salad]]" in b.read_text(encoding="utf-8") for b in self._backups(vault))

    def test_a_delete_that_converts_names_the_dropped_meal(self, client, vault):
        _, placement, _ = self._two_in_tue_dinner(client, vault)
        body = client.delete(f"/api/placements/{placement['id']}").get_json()
        assert body["skipped_meals"] == [
            {"week": WEEK_B, "date": TUE_B, "meal": "dinner", "name": "Salad"}]
        assert "Salad" in body["converted_message"]

    # 5: the command undo is sensitive to the leftover week's regen

    def test_command_remove_and_undo_rewrite_the_leftover_week(self, client, vault, monkeypatch):
        from lib import day_summary
        self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        assert "[[Stew]] (leftover x1)" in plan.read_text(encoding="utf-8")
        # Before: Tue = one Stew serving = 500 / 30 / 40 / 20
        assert self._day(vault, TUE_B) == (500, 30, 40, 20)
        body = TestFixRound1._remove_stew_by_command(self, client, monkeypatch)
        assert "[[Stew]]" not in plan.read_text(encoding="utf-8")
        tue = day_summary.for_week(WEEK_B, vault / "Recipes", vault)["days"][TUE_B]
        assert tue["planned"] is False
        assert client.post(f"/api/command/{body['command_id']}/undo").get_json() == {"status": "undone"}
        assert "[[Stew]] (leftover x1)" in plan.read_text(encoding="utf-8")
        assert self._day(vault, TUE_B) == (500, 30, 40, 20)


class TestFixRound3(TestFixRound2):
    """Review round 3."""

    BAD = b"# Meal Plan\n## Tuesday (Dec 15)\n### Dinner\n[[Rice Bowl]] \xff\xfe\n"

    # 1: a ledger week's mirror that cannot be decoded or read is regenerated

    def test_an_own_cook_week_with_a_corrupt_mirror_is_regenerated(self, client, vault):
        _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                     servings_produced=1.0, date=WED_B, meal="dinner")
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.write_bytes(self.BAD)
        _create_cook(client, recipe="Oats", week=WEEK_B, scale=1.0,
                     servings_produced=1.0, date=TUE_B, meal="breakfast")
        text = plan.read_bytes().decode("utf-8")              # a valid mirror again
        assert "[[Salad]] x1" in text and "[[Oats]] x1" in text
        assert any(b.read_bytes() == self.BAD for b in self._backups(vault))

    def test_an_own_cook_week_whose_mirror_cannot_be_read_is_regenerated(
            self, client, vault, monkeypatch):
        from lib import backup
        _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                     servings_produced=1.0, date=WED_B, meal="dinner")
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.write_bytes(self.BAD)
        self._unreadable_read(monkeypatch, plan)

        def no_backup(path):
            raise OSError("simulated: cannot copy")
        monkeypatch.setattr(backup, "create_backup", no_backup)
        resp = _create_cook(client, recipe="Oats", week=WEEK_B, scale=1.0,
                            servings_produced=1.0, date=TUE_B, meal="breakfast")
        assert resp.status_code == 201
        assert "[[Oats]] x1" in plan.read_bytes().decode("utf-8")

    def test_a_failed_mirror_write_does_not_fail_the_request(self, client, vault, monkeypatch):
        import pathlib
        _create_cook(client, recipe="Salad", week=WEEK_B, scale=1.0,
                     servings_produced=1.0, date=WED_B, meal="dinner")
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.write_bytes(self.BAD)
        real = pathlib.Path.write_text

        def write_text(self, *a, **kw):
            if self == plan:
                raise OSError("simulated: read-only file")
            return real(self, *a, **kw)
        monkeypatch.setattr(pathlib.Path, "write_text", write_text)
        resp = _create_cook(client, recipe="Oats", week=WEEK_B, scale=1.0,
                            servings_produced=1.0, date=TUE_B, meal="breakfast")
        assert resp.status_code == 201

    def test_a_week_without_own_cooks_keeps_its_corrupt_file(self, client, vault):
        _, placement = self._leftover_into_b(client)
        plan = vault / "Meal Plans" / f"{WEEK_B}.md"
        plan.write_bytes(self.BAD)
        client.patch(f"/api/placements/{placement['id']}", json={"count": 1})
        client.delete(f"/api/placements/{placement['id']}")
        assert plan.read_bytes() == self.BAD

    # 2: the conversion header is capped

    def test_the_converted_message_header_is_capped(self, client, vault):
        from urllib.parse import unquote
        _, placement, plan = self._mixed_week_b(client, vault)
        lines = plan.read_text(encoding="utf-8").splitlines()
        i = next(n for n, line in enumerate(lines) if "[[Rice Bowl]]" in line)
        extra = [f"[[Crème brûlée façon grand-mère numéro {n} — été]]" for n in range(60)]
        lines[i + 1:i + 1] = extra
        plan.write_text("\n".join(lines) + "\n", encoding="utf-8")
        resp = client.delete(f"/api/placements/{placement['id']}")
        header = resp.headers["X-KitchenOS-Converted-Message"]
        assert len(header) <= 1024
        decoded = unquote(header, errors="strict")
        assert decoded.endswith("…")
        assert len(resp.get_json()["skipped_meals"]) == 60   # the body keeps everything
        assert "numéro 59" in resp.get_json()["converted_message"]

    def test_capping_never_cuts_an_escape(self):
        import api_server
        from urllib.parse import unquote
        for n in range(1, 400):
            message = "é" * n + "€" * n + "x" * n
            header = api_server._header_message(message)
            assert len(header) <= 1024
            assert unquote(header, errors="strict").rstrip("…") in message

    # also: import-legacy validates the week like Convert

    @pytest.mark.parametrize("week", ["2026-W00", "2026-W54", "2025-W53"])
    def test_import_legacy_refuses_a_week_that_does_not_exist(self, client, vault, week):
        assert client.post(f"/api/week-board/{week}/import-legacy").status_code == 400
