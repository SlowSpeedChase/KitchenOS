# "Making for others" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plan a dish to cook for other people, so it is shopped for, printed and shown on its day without counting as food the user eats.

**Architecture:** One new column, `cooks.for_others`. Servings the user eats stay ordinary `slot` placements, so calorie totals stay correct with no change to the totals code. The rest is making each surface show and tag a cook that may have no servings placed.

**Tech Stack:** Python 3.11, Flask, SQLite, vanilla JS templates, FastMCP connector, pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-30-party-cooking-design.md`, Part 1 only.

## Global Constraints

- Default servings the user eats of a for-others cook: **0**, adjustable.
- `for_others` is a strict boolean. `servings_to_eat` is a finite number, at least 0, and fits the batch.
- `servings_to_eat` without `for_others` is a 400. A plate (bundle) member is a 400.
- Leftovers on other dates and freezer servings are never touched.
- Existing cooks read exactly as before. No reader may turn 0 servings into 1.
- Shopping, printed recipes, prep and inventory use the full batch.
- All SQLite access goes through `lib/inventory_db.py`.
- A cook card keeps its `cook-card` class and changes only through the ledger API.
- Tag wording everywhere: `for others`, or `for others, you eat 2`. Planner control: `Servings I'll eat`.
- Run everything from the worktree root. The worktree has no `.venv`, so use the main checkout's interpreter:
  `PY=/Users/chaseeasterling/Dev/KitchenOS/.venv/bin/python` (set it in each shell).
- Stage exact file names. Never use bare `git stash`.
- End every commit message with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## File Map

| File | Change |
|---|---|
| `lib/inventory_db.py` | The column, in schema and migration |
| `lib/serving_ledger.py` | Create, read, update; `for_others` on planned rows |
| `lib/apple_integration/cooking.py` | Keep the new column out of the calendar revision hash |
| `api_server.py` | Create route, plan JSON, meal suggestion |
| `lib/for_others.py` (new) | The one tag wording for Python surfaces |
| `lib/meal_plan_parser.py`, `lib/week_view.py` | Write and read the week-note line |
| `lib/nutrition_dashboard.py` | Count only what the user eats |
| `lib/print_week.py`, `lib/window_view.py`, `lib/kitchen_today.py` | Show and tag the cook |
| `lib/mcp_tools.py`, `mcp_server.py` | Connector |
| `templates/meal_planner.html`, `templates/meal_calendar.html`, `static/planning-calendar.js`, `static/dashboard.js` | Tags and controls |
| `tests/test_for_others.py`, `tests/e2e/test_for_others.py` (new) | Tests |
| `docs/API.md`, `CLAUDE.md`, `docs/plans/INDEX.md` | Docs |

**Not changed, on purpose:** the subscribed iCal feed and the kitchen briefing (not in the spec's surface table), and whole plates.

**Known limit:** the command bar refuses to undo a command run before the upgrade, because the stored row has no `for_others` key. It refuses rather than overwriting.

---

### Task 1: Ledger

**Files:**
- Modify: `lib/inventory_db.py` (`cooks` table ~209, `_MIGRATIONS` ~312)
- Modify: `lib/serving_ledger.py` (`_COOK_FIELDS` 46, `_insert_cook` 176, `create_cook` 190, `_get_cook_in_txn` 290, `update_cook` 310, `planned_meals_for_week` 834)
- Modify: `lib/apple_integration/cooking.py` (`_source`)
- Test: `tests/test_for_others.py` (new)

**Interfaces:**
- Produces: `create_cook(..., initial_placement_count: float | None = None, notes=None, for_others: bool = False)`
- Produces: `update_cook(cook_id, for_others=bool, servings_to_eat=float | None)`
- Produces: every cook dict has `for_others: bool` and `for_others_servings: float`
- Produces: every `planned_meals_for_week` row has `for_others: bool`, true only on the cook's own slot

- [ ] **Step 1: Create the branch**

```bash
git switch -c feat/for-others-cooks
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_for_others.py`:

```python
"""Cooks made for other people: shopped, printed and shown, but not eaten."""
import sqlite3

import pytest

from lib import inventory_db
from lib import serving_ledger as sl

WEEK, DAY = "2026-W53", "2026-12-30"


def _bars(**over):
    kw = dict(recipe="Bars", week=WEEK, servings_produced=24.0, date=DAY,
              meal="snack", for_others=True)
    kw.update(over)
    return sl.create_cook(**kw)


def _slots(cook):
    return {(p["date"], p["meal"]): p["count"] for p in cook["placements"]
            if p["destination"] == "slot"}


class TestLedger:
    def test_new_cook_places_nothing_and_has_no_unassigned(self, tmp_db):
        cook = _bars()
        assert cook["for_others"] is True
        assert cook["placements"] == []
        assert (cook["unassigned"], cook["for_others_servings"]) == (0, 24.0)

    def test_ordinary_cook_reads_as_before(self, tmp_db):
        cook = _bars(for_others=False)
        assert cook["for_others"] is False
        assert _slots(cook) == {(DAY, "snack"): 1.0}
        assert (cook["unassigned"], cook["for_others_servings"]) == (23.0, 0)

    def test_create_with_servings_to_eat(self, tmp_db):
        cook = _bars(initial_placement_count=2)
        assert _slots(cook) == {(DAY, "snack"): 2.0}
        assert cook["for_others_servings"] == 22.0

    @pytest.mark.parametrize("count", [-1, float("nan"), float("inf"), 25])
    def test_create_rejects_bad_servings(self, tmp_db, count):
        with pytest.raises(ValueError):
            _bars(initial_placement_count=count)

    def test_on_and_off_keep_leftovers_and_freezer(self, tmp_db):
        cook = _bars(for_others=False)
        sl.add_placement(cook["id"], "slot", 3, date="2026-12-31", meal="lunch")
        sl.add_placement(cook["id"], "freezer", 4)
        on = sl.update_cook(cook["id"], for_others=True)
        assert _slots(on) == {("2026-12-31", "lunch"): 3.0}
        assert on["for_others_servings"] == 17.0
        off = sl.update_cook(cook["id"], for_others=False)
        assert _slots(off) == {("2026-12-31", "lunch"): 3.0, (DAY, "snack"): 1.0}
        assert off["unassigned"] == 16.0
        assert sum(p["count"] for p in off["placements"]
                   if p["destination"] == "freezer") == 4.0

    def test_servings_to_eat_sets_the_count(self, tmp_db):
        cook = _bars()
        for n in (2, 5, 1.5):
            assert _slots(sl.update_cook(cook["id"], for_others=True, servings_to_eat=n)) \
                == {(DAY, "snack"): n}
        assert sl.update_cook(cook["id"], for_others=True, servings_to_eat=0)["placements"] == []

    def test_repeating_the_same_marker_keeps_servings(self, tmp_db):
        cook = _bars(initial_placement_count=2)
        assert _slots(sl.update_cook(cook["id"], for_others=True)) == {(DAY, "snack"): 2.0}

    def test_turning_off_a_full_batch_places_only_what_is_left(self, tmp_db):
        cook = _bars()
        sl.add_placement(cook["id"], "freezer", 24)
        off = sl.update_cook(cook["id"], for_others=False)
        assert _slots(off) == {} and off["unassigned"] == 0

    @pytest.mark.parametrize("fields", [
        {"servings_to_eat": 2},
        {"for_others": 1},
        {"for_others": "true"},
        {"for_others": None},
        {"for_others": True, "servings_to_eat": -1},
        {"for_others": True, "servings_to_eat": float("nan")},
        {"for_others": True, "servings_to_eat": True},
        {"for_others": True, "servings_to_eat": 25},
    ])
    def test_bad_updates_change_nothing(self, tmp_db, fields):
        before = _bars(for_others=False)
        with pytest.raises(ValueError):
            sl.update_cook(before["id"], **fields)
        assert sl.get_cook(before["id"]) == before

    def test_plate_member_is_refused(self, tmp_db):
        cook = _bars(for_others=False)
        conn = inventory_db.connect()
        with conn:
            conn.execute("UPDATE cooks SET bundle_id='b', bundle_name='Plate' WHERE id=?",
                         (cook["id"],))
        conn.close()
        with pytest.raises(ValueError, match="plate"):
            sl.update_cook(cook["id"], for_others=True)

    def test_undated_cook_can_be_marked_but_not_eaten(self, tmp_db):
        cook = _bars(date=None, meal=None)
        assert sl.update_cook(cook["id"], for_others=False)["placements"] == []
        with pytest.raises(ValueError, match="day"):
            sl.update_cook(cook["id"], for_others=True, servings_to_eat=1)

    def test_scheduling_places_no_serving(self, tmp_db):
        cook = _bars()
        out = sl.schedule_cook(
            cook["id"], date=DAY, meal="snack", start="2026-12-30T14:00:00-06:00",
            timezone="America/Chicago", duration_minutes=60, servings_to_eat=1)
        assert out["cook"]["placements"] == []

    def test_planned_rows_tag_only_the_cooks_own_slot(self, tmp_db):
        cook = _bars()
        sl.add_placement(cook["id"], "slot", 1, date="2026-12-31", meal="lunch")
        rows = [(r["date"], r["count"], r["for_others"])
                for r in sl.planned_meals_for_week(WEEK)]
        assert rows == [(DAY, 0.0, True), ("2026-12-31", 1.0, False)]


def test_existing_database_gains_the_column(tmp_db):
    conn = sqlite3.connect(tmp_db)
    conn.executescript("""
        CREATE TABLE cooks (id INTEGER PRIMARY KEY AUTOINCREMENT, recipe TEXT NOT NULL,
            week TEXT NOT NULL, date TEXT, meal TEXT, scale REAL NOT NULL DEFAULT 1.0,
            servings_produced REAL NOT NULL, cooked_at TEXT, notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')));
        INSERT INTO cooks (recipe, week, servings_produced) VALUES ('Old', '2026-W53', 4);
    """)
    conn.close()
    cook = sl.get_cook(1)
    assert (cook["for_others"], cook["for_others_servings"], cook["unassigned"]) == (False, 0, 4.0)


def test_marker_does_not_change_the_apple_calendar_revision(tmp_db):
    from lib.apple_integration.cooking import _source
    cook = _bars(for_others=False, initial_placement_count=0)
    conn = inventory_db.connect()
    try:
        before = _source(conn, cook["id"], WEEK)
        conn.execute("UPDATE cooks SET for_others=1 WHERE id=?", (cook["id"],))
        assert _source(conn, cook["id"], WEEK) == before
    finally:
        conn.close()
```

- [ ] **Step 3: Run them and see them fail**

```bash
$PY -m pytest tests/test_for_others.py -q
```

Expected: failures with `create_cook() got an unexpected keyword argument 'for_others'`.

- [ ] **Step 4: Add the column**

In `lib/inventory_db.py`, in the `cooks` table of `_SCHEMA`, after `bundle_name TEXT,`:

```sql
    -- Made for other people (a party): shopped, printed and shown at full batch,
    -- but only its slot placements are servings the user eats.
    for_others INTEGER NOT NULL DEFAULT 0,
```

In `_MIGRATIONS`, extend the `cooks` entry:

```python
    "cooks": (("make_again", "INTEGER"), ("cook_note", "TEXT"),
              ("bundle_id", "TEXT"), ("bundle_name", "TEXT"),
              ("for_others", "INTEGER NOT NULL DEFAULT 0")),
```

- [ ] **Step 5: Create and read**

In `lib/serving_ledger.py`, add `"for_others"` to `_COOK_FIELDS`:

```python
_COOK_FIELDS = ("scale", "servings_produced", "date", "meal", "notes", "cooked_at",
                "make_again", "cook_note", "for_others")
```

Replace `_insert_cook` and `create_cook`:

```python
def _insert_cook(conn, recipe: str, week: str, date, meal, scale,
                 servings_produced, notes,
                 bundle_id: Optional[str] = None,
                 bundle_name: Optional[str] = None,
                 for_others: bool = False) -> int:
    """Write one cook row and return its id. Caller owns the transaction."""
    cur = conn.execute(
        "INSERT INTO cooks (recipe, week, date, meal, scale, servings_produced,"
        " notes, bundle_id, bundle_name, for_others)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (recipe, week, date, meal, float(scale), float(servings_produced),
         notes, bundle_id, bundle_name, int(for_others)),
    )
    return cur.lastrowid


def _validate_for_others(value) -> None:
    if type(value) is not bool:
        raise ValueError("for_others must be true or false")


def _validate_servings_to_eat(value) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("servings_to_eat must be a number, 0 or more")
    return float(value)


def create_cook(recipe: str, week: str, scale: float = 1.0,
                servings_produced: Optional[float] = None,
                date: Optional[str] = None, meal: Optional[str] = None,
                initial_placement_count: Optional[float] = None,
                notes: Optional[str] = None, for_others: bool = False) -> dict:
    """Create a cook. ``initial_placement_count`` is what the user eats at its
    own slot: 1 by default, 0 for a cook made for others."""
    _validate_cook(recipe, week, servings_produced, date, meal)
    _validate_for_others(for_others)
    if initial_placement_count is None:
        initial_placement_count = 0.0 if for_others else 1.0
    if for_others:
        initial_placement_count = _validate_servings_to_eat(initial_placement_count)
        if initial_placement_count > float(servings_produced) + _EPS:
            raise ValueError("servings_to_eat is more than the batch makes")
    conn = inventory_db.connect()
    try:
        with conn:
            cook_id = _insert_cook(conn, recipe, week, date, meal, scale,
                                   servings_produced, notes, for_others=for_others)
            if date and meal and initial_placement_count > 0:
                _merge_or_insert(conn, cook_id, "slot", date, meal,
                                 min(float(initial_placement_count),
                                     float(servings_produced)))
        return get_cook(cook_id)
    finally:
        conn.close()
```

`math` is already imported (`schedule_cook` uses it).

In `_get_cook_in_txn`, replace the `cook["unassigned"] = ...` statement:

```python
    left = round(
        float(cook["servings_produced"]) - sum(p["count"] for p in placements), 3)
    # What a for-others cook has left is spoken for, so it is never "unassigned":
    # that would offer to freeze the party's brownies.
    cook["for_others"] = bool(cook.get("for_others"))
    cook["for_others_servings"] = left if cook["for_others"] else 0
    cook["unassigned"] = 0 if cook["for_others"] else left
    return cook
```

- [ ] **Step 6: Update**

Add above `update_cook`:

```python
def _set_own_servings(conn, cook_id: int, count: Optional[float]) -> None:
    """Set what the user eats at the cook's own slot; other placements stay put.

    ``None`` means one ordinary serving, or whatever smaller amount is left.
    Caller owns the transaction.
    """
    row = conn.execute("SELECT date, meal, servings_produced FROM cooks WHERE id = ?",
                       (cook_id,)).fetchone()
    if not row["date"] or not row["meal"]:
        if count:
            raise ValueError("give the cook a day and meal before setting servings")
        return
    own = conn.execute(
        "SELECT id FROM placements WHERE cook_id = ? AND destination = 'slot'"
        " AND date = ? AND meal = ?", (cook_id, row["date"], row["meal"])).fetchone()
    own_id = own["id"] if own else None
    if count is None:
        room = float(row["servings_produced"]) - _placed_sum(conn, cook_id, own_id)
        count = max(0.0, min(1.0, room))
    if count <= _EPS:
        if own_id is not None:
            conn.execute("DELETE FROM placements WHERE id = ?", (own_id,))
        return
    _check_capacity(conn, cook_id, count, exclude_placement=own_id)
    if own_id is not None:
        conn.execute("UPDATE placements SET count = ? WHERE id = ?", (count, own_id))
    else:
        _merge_or_insert(conn, cook_id, "slot", row["date"], row["meal"], count)
```

In `update_cook`, insert as the first lines of the body:

```python
    # Not a column: it sets the serving count at the cook's own slot.
    to_eat = fields.pop("servings_to_eat", None)
    if to_eat is not None:
        if "for_others" not in fields:
            raise ValueError("servings_to_eat needs for_others")
        to_eat = _validate_servings_to_eat(to_eat)
    if "for_others" in fields:
        _validate_for_others(fields["for_others"])
```

Inside the transaction, insert as the first lines under `with _write_txn(conn):`:

```python
            marker = None
            if "for_others" in fields:
                marker = conn.execute("SELECT for_others, bundle_id FROM cooks WHERE id = ?",
                                      (cook_id,)).fetchone()
                if marker is not None and marker["bundle_id"]:
                    raise ValueError("a dish on a plate can't be marked for others")
```

After the `UPDATE cooks SET ...` statement, still inside the transaction:

```python
            if marker is not None:
                if to_eat is not None:
                    _set_own_servings(conn, cook_id, to_eat)
                elif bool(marker["for_others"]) != fields["for_others"]:
                    # Only a real change resets servings; repeating a marker doesn't.
                    _set_own_servings(conn, cook_id, 0.0 if fields["for_others"] else None)
```

- [ ] **Step 7: Planned rows and the Apple hash**

In `planned_meals_for_week`, in `entry(...)`, replace `"count": 0.0}` with:

```python
                "count": 0.0,
                # A leftover of it is the user's own food, so only the cook's
                # own slot carries the tag.
                "for_others": anchor and bool(cook.get("for_others"))}
```

In `lib/apple_integration/cooking.py`, in `_source`, replace the `"cook"` line of `values`:

```python
        # for_others changes nothing on the calendar event, and hashing it would
        # give every scheduled cook a new revision on upgrade.
        "cook": {k: row[k] for k in row.keys() if k != "for_others"} if row else None,
```

- [ ] **Step 8: Run the tests**

```bash
$PY -m pytest tests/test_for_others.py tests/test_serving_ledger.py tests/test_inventory_db.py tests/test_cook_schedule.py tests/test_cooking_sync.py -q
```

Expected: all pass.

- [ ] **Step 9: Commit**

```bash
git add lib/inventory_db.py lib/serving_ledger.py lib/apple_integration/cooking.py tests/test_for_others.py
git commit -m "feat: for-others cooks in the serving ledger" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 2: API

**Files:**
- Modify: `api_server.py` (`api_cook_create` 2745)
- Modify: `docs/API.md` (lines 174, 178)
- Test: `tests/test_for_others.py`

**Interfaces:**
- Consumes: Task 1's `create_cook` and `update_cook`
- Produces: `POST /api/cooks {for_others, initial_placement_count?}`; `PATCH /api/cooks/<id> {for_others, servings_to_eat?}`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_for_others.py`:

```python
@pytest.fixture
def client():
    from api_server import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


class TestApi:
    BODY = {"recipe": "Bars", "week": WEEK, "date": DAY, "meal": "snack",
            "servings_produced": 24, "for_others": True}

    def test_create_defaults_to_no_servings(self, client, tmp_db, tmp_vault):
        resp = client.post("/api/cooks", json=self.BODY)
        assert resp.status_code == 201
        cook = resp.get_json()
        assert cook["for_others"] is True and cook["placements"] == []

    def test_create_rejects_a_non_boolean_and_writes_nothing(self, client, tmp_db, tmp_vault):
        resp = client.post("/api/cooks", json={**self.BODY, "for_others": "yes"})
        assert resp.status_code == 400
        assert sl.cooks_for_week(WEEK) == []

    def test_patch_on_with_servings_then_off(self, client, tmp_db, tmp_vault):
        cook = client.post("/api/cooks", json={**self.BODY, "for_others": False}).get_json()
        url = f"/api/cooks/{cook['id']}"
        on = client.patch(url, json={"for_others": True, "servings_to_eat": 2}).get_json()
        assert on["for_others_servings"] == 22
        off = client.patch(url, json={"for_others": False}).get_json()
        assert off["unassigned"] == 23

    @pytest.mark.parametrize("body,code", [
        ({"servings_to_eat": 2}, 400),
        ({"for_others": "yes"}, 400),
        ({"for_others": True, "servings_to_eat": 25}, 409),
    ])
    def test_patch_refusals(self, client, tmp_db, tmp_vault, body, code):
        cook = client.post("/api/cooks", json=self.BODY).get_json()
        assert client.patch(f"/api/cooks/{cook['id']}", json=body).status_code == code

    def test_freeze_rest_leaves_the_party_food_alone(self, client, tmp_db, tmp_vault):
        cook = client.post("/api/cooks", json=self.BODY).get_json()
        after = client.post(f"/api/cooks/{cook['id']}/freeze-rest").get_json()
        assert after["placements"] == []

    def test_marking_cooked_spends_the_full_batch(self, client, tmp_db, tmp_vault):
        from unittest.mock import patch
        cook = client.post("/api/cooks", json={**self.BODY, "scale": 2}).get_json()
        with patch("api_server.cook_sweep.consume_for_cook", return_value=None) as spend:
            client.patch(f"/api/cooks/{cook['id']}", json={"cooked_at": "2026-12-30T20:00:00Z"})
        assert spend.call_args.args[0]["scale"] == 2.0
```

- [ ] **Step 2: Run and see the create tests fail**

```bash
$PY -m pytest tests/test_for_others.py -q -k TestApi
```

Expected: `test_create_defaults_to_no_servings` and `test_create_rejects_a_non_boolean_and_writes_nothing` fail. PATCH tests that need a for-others cook from POST fail too.

- [ ] **Step 3: Implement**

In `api_cook_create`, directly after `data = request.get_json(...) or {}`:

```python
    # Checked before the import hook below, so a bad request converts nothing.
    for_others = data.get('for_others', False)
    if type(for_others) is not bool:
        raise ValueError("for_others must be true or false")
    eat = data.get('initial_placement_count')
```

In the `create_cook(...)` call, replace the `initial_placement_count=` line and add the marker:

```python
        initial_placement_count=float(eat) if eat is not None else None,
        for_others=for_others,
```

PATCH needs no route change: `_apply_cook_patch` passes the body to `update_cook`.

- [ ] **Step 4: Document**

In `docs/API.md`, append inside the last cell of the `POST /api/cooks` row:

```text
 `for_others: true` marks food made for other people: `initial_placement_count` (the servings you eat) then defaults to 0 instead of 1. Every cook carries `for_others` and `for_others_servings` (made minus placed; 0 for an ordinary cook), and a for-others cook always has `unassigned: 0`.
```

Append inside the last cell of the `PATCH /api/cooks/<int:cook_id>` row:

```text
 Also `for_others` (strict boolean), optionally with `servings_to_eat`, which sets the serving count at the cook's own date and meal. Without it, turning the marker on means 0 and turning it off means 1 (or what is left of the batch). Other dates' leftovers and freezer servings are untouched. `servings_to_eat` alone, or a dish on a plate, is a 400; more than the batch holds is a 409.
```

- [ ] **Step 5: Run the tests**

```bash
$PY -m pytest tests/test_for_others.py tests/test_api_ledger.py tests/test_api_auth.py -q
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add api_server.py docs/API.md tests/test_for_others.py
git commit -m "feat: mark a cook for others through the API" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 3: Week note and the code that reads it

The note writes `[[Bars]] x1`, where `x1` is the batch scale. The nutrition dashboard, the meal suggester and `GET /api/meal-plan` read that as servings eaten, so the note must say what the user eats and those readers must use it.

**Files:**
- Modify: `lib/meal_plan_parser.py` (`MealEntry` 15, `extract_meals_for_day` 45)
- Modify: `lib/week_view.py` (`_slot_lines` 28)
- Modify: `lib/nutrition_dashboard.py` (line 180)
- Modify: `api_server.py` (`serialize_entry` ~2004, `api_suggest_meal` ~3441)
- Test: `tests/test_for_others.py`

**Interfaces:**
- Produces: `MealEntry.for_others: bool = False`, `MealEntry.eaten: float | None = None` (`None` means use `servings`)
- Produces: `meal_plan_parser.eaten_days(days: list[dict]) -> list[dict]`: takes an `all_entries=True` parse, returns the one-entry-per-slot shape with only what the user eats

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_for_others.py`:

```python
def _recipe(vault, name, kcal=200, item="marshmallows"):
    folder = vault / "Recipes"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(
        f'---\ntitle: "{name}"\nservings: 24\nnutrition_calories: {kcal}\n'
        f'nutrition_protein: 2\nnutrition_carbs: 30\nnutrition_fat: 8\n'
        f'nutrition_coverage: 0.95\n---\n\n# {name}\n\n## Ingredients\n\n'
        f"| Amount | Unit | Ingredient |\n|---|---|---|\n| 6 | cup | {item} |\n\n"
        "## Instructions\n\n1. Melt it.\n", encoding="utf-8")
    return folder


class TestWeekNote:
    def _note(self, vault):
        from lib import week_view
        (vault / "Meal Plans").mkdir(parents=True, exist_ok=True)
        week_view.write_week_markdown(WEEK)
        return (vault / "Meal Plans" / f"{WEEK}.md").read_text(encoding="utf-8")

    def _entry(self, text):
        from lib.meal_plan_parser import parse_meal_plan
        return parse_meal_plan(text, 2026, 53)[2]["snack"]

    def test_note_says_for_others(self, tmp_db, tmp_vault):
        _recipe(tmp_vault, "Bars")
        _bars()
        text = self._note(tmp_vault)
        assert "[[Bars]] x1\n> For others: 24\n" in text
        assert "Unassigned" not in text and "Totals:" not in text
        entry = self._entry(text)
        assert (entry.servings, entry.for_others, entry.eaten) == (1.0, True, 0.0)

    def test_note_says_what_you_eat(self, tmp_db, tmp_vault):
        _recipe(tmp_vault, "Bars")
        cook = _bars(initial_placement_count=2)
        sl.add_placement(cook["id"], "freezer", 4)
        text = self._note(tmp_vault)
        assert "> For others: 18 · You eat: 2 · Freezer: 4" in text
        assert self._entry(text).eaten == 2.0

    def test_ordinary_entries_are_unmarked(self):
        entry = self._entry("## Wednesday (Dec 30)\n### Snack\n[[Bars]] x2\n> Unassigned: 3\n")
        assert (entry.servings, entry.for_others, entry.eaten) == (2.0, False, None)

    def test_eaten_days_skips_party_food_and_keeps_the_next_dish(self):
        from lib.meal_plan_parser import eaten_days, parse_meal_plan
        text = ("## Wednesday (Dec 30)\n### Snack\n[[Bars]] x1\n> For others: 24\n[[Apple]] x2\n"
                "### Dinner\n[[Cake]] x1\n> For others: 6 · You eat: 2\n")
        day = eaten_days(parse_meal_plan(text, 2026, 53, all_entries=True))[2]
        assert (day["snack"].name, day["snack"].servings) == ("Apple", 2.0)
        assert (day["dinner"].name, day["dinner"].servings) == ("Cake", 2.0)
        assert day["lunch"] is None

    @pytest.mark.parametrize("eat,kcal,slots", [(0, None, 0), (2, 400, 1)])
    def test_nutrition_dashboard_counts_only_what_you_eat(self, tmp_db, tmp_vault, eat, kcal, slots):
        from lib.nutrition_dashboard import compute_dashboard
        _recipe(tmp_vault, "Bars")
        _bars(initial_placement_count=eat)
        self._note(tmp_vault)
        day = compute_dashboard(WEEK, tmp_vault)["days"][2]
        assert (day["calories"], day["slots_filled"]) == (kcal, slots)

    def test_plan_json_carries_the_marker(self, client, tmp_db, tmp_vault, monkeypatch):
        _recipe(tmp_vault, "Bars")
        _bars()
        self._note(tmp_vault)
        monkeypatch.setattr("api_server.MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        (meal,) = client.get(f"/api/meal-plan/{WEEK}").get_json()["planned_meals"]
        assert (meal["name"], meal["servings"], meal["for_others"]) == ("Bars", 0, True)

    def test_suggester_sees_only_what_you_eat(self, client, tmp_db, tmp_vault, monkeypatch):
        folder = _recipe(tmp_vault, "Bars")
        _bars()
        self._note(tmp_vault)
        monkeypatch.setattr("api_server.MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        monkeypatch.setattr("api_server.OBSIDIAN_RECIPES_PATH", folder)
        seen = {}

        def fake(**kw):
            seen["planned"] = kw["planned_meals"]
            return None
        monkeypatch.setattr("lib.meal_suggester.suggest_meal", fake)
        resp = client.post("/api/suggest-meal",
                           json={"week": WEEK, "day": "Wednesday", "meal": "dinner"})
        assert resp.status_code == 200 and seen["planned"] == []


def test_day_totals_count_only_what_you_eat(tmp_db, tmp_vault):
    folder = _recipe(tmp_vault, "Bars")
    cook = _bars()
    assert DAY not in sl.day_totals(WEEK, folder)
    sl.update_cook(cook["id"], for_others=True, servings_to_eat=2)
    assert sl.day_totals(WEEK, folder)[DAY]["calories"] == 400.0
```

- [ ] **Step 2: Run and see them fail**

```bash
$PY -m pytest tests/test_for_others.py -q -k "WeekNote or day_totals"
```

Expected: `TestWeekNote` fails. `test_day_totals_count_only_what_you_eat` already passes and pins criteria 1 and 4.

- [ ] **Step 3: Parser**

In `lib/meal_plan_parser.py`, add two fields to the end of `MealEntry`, and this to its docstring:

```python
    # ``for_others``: the ledger's week note marked this dish as made for other
    # people. ``eaten`` is then what the user eats (often 0); None means ``servings``.
    sub_recipes: tuple = ()
    for_others: bool = False
    eaten: Optional[float] = None
```

Add below the class:

```python
# week_view's line under a dish made for other people.
_FOR_OTHERS = re.compile(r"\n> For others: [\d.]+(?: · You eat: ([\d.]+))?")
```

In `extract_meals_for_day`, replace the `entry = MealEntry(...)` line:

```python
                mark = _FOR_OTHERS.match(content, link_match.end())
                entry = MealEntry(
                    name=name, servings=servings, kind=kind, for_others=bool(mark),
                    eaten=float(mark.group(1) or 0) if mark else None)
```

Add after `parse_meal_plan`:

```python
def eaten_days(days: list[dict]) -> list[dict]:
    """An ``all_entries`` parse reduced to what the user eats.

    Returns the one-entry-per-slot shape: the first entry the user eats, with
    ``servings`` set to what they eat. A dish made for others counts only for
    its own servings, and never hides another dish in the slot.
    """
    out = []
    for day in days:
        row = dict(day)
        for slot in ("breakfast", "lunch", "snack", "dinner"):
            eaten = (e if e.eaten is None else e._replace(servings=e.eaten)
                     for e in day[slot] if e.eaten is None or e.eaten > 0)
            row[slot] = next(eaten, None)
        out.append(row)
    return out
```

- [ ] **Step 4: Week note**

In `lib/week_view.py`, in `_slot_lines`, replace `summary = []` with:

```python
            summary = []
            if cook.get("for_others"):
                # Must stay first: meal_plan_parser reads this line back.
                summary.append(f"For others: {fmt_mult(cook['for_others_servings'])}")
                mine = sum(p["count"] for p in cook["placements"]
                           if p["destination"] == "slot" and p["date"] == date_iso
                           and p["meal"] == meal)
                if mine:
                    summary.append(f"You eat: {fmt_mult(mine)}")
```

- [ ] **Step 5: Readers**

In `lib/nutrition_dashboard.py`, import `eaten_days` beside `parse_meal_plan` and replace the parse at line 180:

```python
    days = eaten_days(parse_meal_plan(meal_plan_content, year, week_num, all_entries=True))
```

In `api_server.py`, import `eaten_days` beside `parse_meal_plan`. In `api_suggest_meal`:

```python
        parsed = eaten_days(parse_meal_plan(content, year_num, week_num, all_entries=True))
```

In `serialize_entry`, after `slot_json` is built:

```python
        if entry.for_others:
            slot_json["for_others"] = True
            slot_json["servings"] = entry.eaten   # what the user eats; may be 0
```

- [ ] **Step 6: Run the tests**

```bash
$PY -m pytest tests/test_for_others.py tests/test_week_view.py tests/test_meal_plan_parser.py tests/test_nutrition_dashboard.py tests/test_api_meal_plan_entries.py tests/test_api_endpoints.py tests/test_day_summary.py -q
```

Expected: all pass.

- [ ] **Step 7: Commit**

```bash
git add lib/meal_plan_parser.py lib/week_view.py lib/nutrition_dashboard.py api_server.py tests/test_for_others.py
git commit -m "feat: week note marks for-others cooks and its readers count what you eat" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 4: Print, window, prep and shopping

**Files:**
- Create: `lib/for_others.py`
- Modify: `lib/print_week.py` (`_ledger_week` 74, `_slot_html`)
- Modify: `lib/window_view.py` (`window_payload`, `_meal_html`)
- Modify: `lib/kitchen_today.py` (`_week_has_meals_on`)
- Modify: `docs/API.md` (line 157)
- Test: `tests/test_for_others.py`

**Interfaces:**
- Consumes: `planned_meals_for_week` rows with `for_others` (Task 1)
- Produces: `for_others.tag(servings) -> str`
- Produces: window meals always carry `for_others: bool`; print slot items carry it only when true

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_for_others.py`:

```python
class TestWindowAndPrint:
    from datetime import date as _date
    START = _date(2026, 12, 30)

    @pytest.fixture
    def kitchen(self, tmp_db, tmp_vault, monkeypatch):
        import lib.shopping_list_generator as slg
        folder = _recipe(tmp_vault, "Bars")
        (tmp_vault / "Meal Plans").mkdir()
        monkeypatch.setattr(slg, "RECIPES_PATH", folder)
        monkeypatch.setattr(slg, "MEAL_PLANS_PATH", tmp_vault / "Meal Plans")
        return tmp_vault, folder

    def test_window_shows_the_cook_with_zero_servings(self, kitchen):
        from lib import window_view
        _bars()
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        (meal,) = day["meals"]
        assert (meal["name"], meal["servings"], meal["for_others"]) == ("Bars", 0.0, True)
        assert day["totals"] is None
        html = window_view.window_day_html(day)
        assert "Bars</a> (for others)</p>" in html

    def test_window_says_how_many_you_eat(self, kitchen):
        from lib import window_view
        _bars(initial_placement_count=2)
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        assert day["totals"]["calories"] == 400
        assert "Bars</a> (for others, you eat 2)</p>" in window_view.window_day_html(day)

    def test_ordinary_meals_are_not_tagged(self, kitchen):
        from lib import window_view
        _bars(for_others=False)
        day = window_view.window_payload(self.START, *kitchen)["days"][0]
        assert day["meals"][0]["for_others"] is False
        assert "for others" not in window_view.window_day_html(day)

    def test_an_ordinary_cook_with_no_servings_stays_off_paper(self, kitchen):
        from lib import window_view
        _bars(for_others=False, initial_placement_count=0)
        assert window_view.window_payload(self.START, *kitchen)["days"][0]["meals"] == []

    def test_print_tags_the_cook_and_prints_its_recipe(self, kitchen):
        from lib import print_week
        _bars()
        packet = print_week.build_window_packet(self.START, *kitchen, pantry=[])
        assert [r["name"] for r in packet["recipes"]] == ["Bars"]
        assert "(for others)" in print_week.render_packet_html(packet)

    def test_both_shopping_lists_buy_the_full_batch(self, kitchen):
        import lib.shopping_list_generator as slg
        from lib import print_week
        _bars(scale=2.0, servings_produced=48.0)
        weekly = slg.generate_shopping_list(WEEK, pantry=[])
        rolling = slg.generate_shopping_list_for_dates(
            print_week.window_dates(self.START), pantry=[])
        for shop in (weekly, rolling):
            assert any("12 cup" in i and "marshmallow" in i for i in shop["items"]), shop["items"]

    def test_prep_knows_the_week_has_something_to_cook(self, kitchen):
        from lib.kitchen_today import _week_has_meals_on
        _bars()
        assert _week_has_meals_on(WEEK, {DAY}) is True
        assert _week_has_meals_on(WEEK, {"2026-12-31"}) is False
```

- [ ] **Step 2: Run and see them fail**

```bash
$PY -m pytest tests/test_for_others.py -q -k WindowAndPrint
```

Expected: the shopping test passes (it pins today's behaviour); the for-others display tests fail.

- [ ] **Step 3: The wording**

Create `lib/for_others.py`:

```python
"""The one wording for a dish made for other people (serving_ledger for_others).

The web pages mirror this text in their own scripts: "for others", plus what the
user eats when that isn't nothing. A bare "x2" there would read as two for them.
"""
from __future__ import annotations

from lib.meal_plan_parser import fmt_mult


def tag(servings) -> str:
    """``for others``, or ``for others, you eat 2``."""
    eaten = float(servings or 0)
    return f"for others, you eat {fmt_mult(eaten)}" if eaten else "for others"
```

- [ ] **Step 4: Print**

In `lib/print_week.py`, in `_ledger_week`, replace `placements = serving_ledger.placements_for_week(week)` with:

```python
    planned = serving_ledger.planned_meals_for_week(week)
```

Replace the `for p in placements:` loop:

```python
    for p in planned:
        # A cook with nothing placed is on paper only when it's for others.
        if p["count"] <= 0 and not p["for_others"]:
            continue
        slot = by_date.setdefault(p["date"], {m: [] for m in _MEALS})
        if p["meal"] in slot:
            item = {"name": p["recipe"], "kind": "recipe", "servings": p["count"]}
            if p["for_others"]:
                item["for_others"] = True
            slot[p["meal"]].append(item)
```

Update that function's docstring to `"""Days for a ledger-owned week: servings placed, cooks for others, totals."""`.

In `_slot_html`, replace the `if s.get("servings", 1) ...` statement:

```python
        if s.get("for_others"):
            label += f" <span class='mult'>({for_others.tag(s['servings'])})</span>"
        elif s.get("servings", 1) and float(s["servings"]) != 1:
            label += f" <span class='mult'>×{_fmt(s['servings'])}</span>"
```

Add `from lib import for_others` to the module's imports.

- [ ] **Step 5: Window**

In `lib/window_view.py`, in `window_payload`:

```python
        meals = [{"meal": meal, "for_others": False, **item}
                 for meal in _MEAL_ORDER for item in slots.get(meal, [])]
```

In `_meal_html`, replace the `servings = ...` statement and the `if` after it:

```python
    servings = meal.get("servings", 1)
    if meal.get("for_others"):
        from lib import for_others
        text += f" ({for_others.tag(servings)})"
    elif servings is not None and servings != 1:
        text += f" x{servings:g}"
```

- [ ] **Step 6: Prep**

In `lib/kitchen_today.py`, in `_week_has_meals_on`, replace the ledger branch's `return`:

```python
        return any(row["date"] in wanted and (row["count"] > 0 or row["for_others"])
                   for row in serving_ledger.planned_meals_for_week(week))
```

In its docstring, change "its meals are its slot placements" to "its meals are its slot placements and its cooks for others".

- [ ] **Step 7: Document**

In `docs/API.md`, append inside the last cell of the `/api/window` row:

```text
 Each meal carries `for_others`; when true, `servings` is what you eat and may be 0.
```

- [ ] **Step 8: Run the tests**

```bash
$PY -m pytest tests/test_for_others.py tests/test_print_week.py tests/test_window_view.py tests/test_window_helper.py tests/test_kitchen_today.py tests/test_shopping_from_cooks.py -q
```

Expected: all pass. A print test that pinned placement order within one slot may need its order changed to cook order; change nothing else in it.

- [ ] **Step 9: Commit**

```bash
git add lib/for_others.py lib/print_week.py lib/window_view.py lib/kitchen_today.py docs/API.md tests/test_for_others.py
git commit -m "feat: print and window views show for-others cooks" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 5: Claude connector

`remove_meal_from_plan` finds a meal by its servings, so it could not find a cook with none. This task fixes that as well as adding the new controls.

**Files:**
- Modify: `lib/mcp_tools.py` (`plan_cook` 496)
- Modify: `mcp_server.py` (`add_meal_to_plan` 1166, `_pairings`, `remove_meal_from_plan` 1266, `TOOLS`)
- Modify: `docs/API.md` (lines 253, 262)
- Test: `tests/test_mcp_plan_meal.py`, `tests/test_remote_mcp_server.py`

**Interfaces:**
- Consumes: Task 2's API
- Produces: `mcp_tools.plan_cook(..., for_others=False, servings_to_eat=None)`
- Produces: `mcp_tools.set_for_others(cook_id, for_others, servings_to_eat=None) -> dict`
- Produces: tool `set_cook_for_others(date, meal, recipe, for_others=True, servings_to_eat=None) -> str`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_mcp_plan_meal.py`:

```python
BARS = {"id": 7, "recipe": RECIPE, "date": "2026-12-30", "meal": "snack", "cooked_at": None,
        "servings_produced": 24.0, "for_others": True, "for_others_servings": 24.0,
        "placements": []}


class TestForOthers:
    @patch("lib.mcp_tools.plan_cook", return_value=BARS)
    def test_add_for_others(self, plan):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", for_others=True,
                                          servings_to_eat=2)
        plan.assert_called_once_with(RECIPE, "2026-12-30", "snack", None, None,
                                     for_others=True, servings_to_eat=2)
        assert "for others: 24" in out

    @patch("lib.mcp_tools.plan_cook")
    def test_servings_to_eat_needs_for_others(self, plan):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", servings_to_eat=2)
        assert out.startswith("Not added:") and plan.call_count == 0

    @patch("lib.mcp_tools.plan_cook", return_value={**BARS, "for_others": False, "_duplicate": True})
    def test_a_duplicate_that_is_not_marked_says_so(self, _):
        out = mcp_server.add_meal_to_plan(RECIPE, "2026-12-30", "snack", for_others=True)
        assert "set_cook_for_others" in out

    @patch("lib.mcp_tools.set_for_others",
           return_value={**BARS, "for_others_servings": 22.0})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [{**BARS, "for_others": False}]})
    def test_mark_an_existing_cook(self, _, mark):
        out = mcp_server.set_cook_for_others("2026-12-30", "Snack", RECIPE.lower(),
                                             servings_to_eat=2)
        mark.assert_called_once_with(7, True, 2)
        assert out == f"{RECIPE} on 2026-12-30 snack is for others: 22 of 24 servings; you eat 2."

    @patch("lib.mcp_tools.set_for_others", return_value={**BARS, "for_others": False})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_unmark(self, _, mark):
        out = mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE, for_others=False)
        mark.assert_called_once_with(7, False, None)
        assert "back on your own plan" in out

    @patch("lib.mcp_tools.set_for_others")
    @patch("lib.mcp_tools.week_board")
    def test_nothing_or_two_matches_change_nothing(self, board, mark):
        board.return_value = {"cooks": []}
        assert "Nothing cooked" in mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE)
        board.return_value = {"cooks": [BARS, {**BARS, "id": 8}]}
        assert "2 cooks" in mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE)
        assert mark.call_count == 0

    @patch("lib.mcp_tools.set_for_others", return_value={"error": "a dish on a plate"})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_api_refusal_surfaces(self, *_):
        assert mcp_server.set_cook_for_others("2026-12-30", "snack", RECIPE) \
            == "Not changed: a dish on a plate"

    @patch("lib.mcp_tools.delete_cook", return_value={"status": "deleted"})
    @patch("lib.mcp_tools.week_board", return_value={"cooks": [BARS]})
    def test_remove_finds_a_cook_with_no_servings(self, _, delete):
        out = mcp_server.remove_meal_from_plan("2026-12-30", "snack")
        delete.assert_called_once_with(7)
        assert out == f"Removed {RECIPE} from 2026-12-30 snack."


@patch("lib.mcp_tools.requests.post")
def test_plan_cook_leaves_the_serving_default_to_the_api(post):
    from lib import mcp_tools
    post.return_value.status_code = 201
    post.return_value.json.return_value = {"id": 7}
    mcp_tools.plan_cook(RECIPE, "2026-12-30", "snack", for_others=True)
    body = post.call_args.kwargs["json"]
    assert body["for_others"] is True and body["initial_placement_count"] == 0.0
    mcp_tools.plan_cook(RECIPE, "2026-12-30", "snack")
    body = post.call_args.kwargs["json"]
    assert "for_others" not in body and body["initial_placement_count"] == 1.0
```

In `tests/test_remote_mcp_server.py`, add `"set_cook_for_others"` to `WRITES` beside `"remove_meal_from_plan"`.

- [ ] **Step 2: Run and see them fail**

```bash
$PY -m pytest tests/test_mcp_plan_meal.py tests/test_remote_mcp_server.py -q
```

Expected: the new tests fail; the old ones pass except the exact tool-set tests.

- [ ] **Step 3: API helpers**

In `lib/mcp_tools.py`, change the start of `plan_cook`:

```python
def plan_cook(recipe: str, date: str, meal: str, servings_produced=None, notes=None,
              for_others: bool = False, servings_to_eat=None) -> dict:
    eat = servings_to_eat if servings_to_eat is not None else (0.0 if for_others else 1.0)
    body = {"recipe": recipe, "week": _iso_week(date), "date": date, "meal": meal, "scale": 1.0,
            "initial_placement_count": float(eat)}
    if for_others:
        body["for_others"] = True
```

Add after `place_leftover`:

```python
def set_for_others(cook_id: int, for_others: bool, servings_to_eat=None) -> dict:
    body = {"for_others": bool(for_others)}
    if servings_to_eat is not None:
        body["servings_to_eat"] = servings_to_eat
    try:
        r = requests.patch(f"{API_BASE}/api/cooks/{cook_id}", json=body, timeout=30)
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    return data if r.status_code < 400 and "error" not in data else _api_error(data, r.status_code)
```

- [ ] **Step 4: `add_meal_to_plan`**

In `mcp_server.py`, extend the signature:

```python
                     include_pairings: bool = False, for_others: bool = False,
                     servings_to_eat: float = None) -> str:
```

Add to its `Args:` docstring:

```python
        for_others: true for food made for other people (a party, a gift). It is
            shopped for, printed and shown at full batch, but not counted as eaten.
        servings_to_eat: with for_others, servings the user will eat themselves
            on that date and meal (default 0).
```

After the `_check_slot_args(date, meal)` check:

```python
    if servings_to_eat is not None and not for_others:
        return "Not added: servings_to_eat needs for_others=true."
```

Replace the `cook = mt.plan_cook(...)` line:

```python
    extra = {"for_others": True, "servings_to_eat": servings_to_eat} if for_others else {}
    cook = mt.plan_cook(name, date.strip(), meal.strip().lower(), servings_made, notes, **extra)
```

After `out = [...]` is built:

```python
    if cook.get("for_others"):
        out.append(f"- for others: {cook.get('for_others_servings', 0):g} servings")
    elif for_others:
        out.append("- not marked for others: it was already planned. "
                   "Use set_cook_for_others to mark it.")
```

- [ ] **Step 5: Pairings and removal**

In `_pairings`, after the `there = {...}` set:

```python
    # A cook for others may have no servings placed, and is still planned there.
    there |= {c.get("recipe", "").lower() for c in board.get("cooks") or []
              if c.get("date") == date and c.get("meal") == meal}
```

In `remove_meal_from_plan`, inside `for cook in board.get("cooks", []):`, replace the inner loop:

```python
        here = [p for p in cook.get("placements", [])
                if p.get("destination") == "slot" and p.get("date") == date
                and p.get("meal") == meal]
        if not here and cook.get("date") == date and cook.get("meal") == meal:
            here = [{"id": None}]   # cooked here with no servings of its own
        hits += [(cook, p) for p in here]
```

- [ ] **Step 6: The new tool**

Add before `remove_meal_from_plan`:

```python
def set_cook_for_others(date: str, meal: str, recipe: str, for_others: bool = True,
                        servings_to_eat: float = None) -> str:
    """Mark a dish already on the planner as made for other people, or undo that.

    Food for others is still shopped for, printed and shown on its day at full
    batch, but only the servings the user eats count toward their nutrition.
    Leftovers planned on other dates and freezer servings are not changed.

    Args:
        date: YYYY-MM-DD the dish is cooked.
        meal: breakfast, lunch, snack or dinner.
        recipe: the recipe name as planned.
        for_others: true to mark it, false to put it back on the user's own plan.
        servings_to_eat: servings the user eats on that date and meal
            (default: 0 when marking, 1 when undoing).
    """
    from lib import mcp_tools as mt
    if err := _require_api():
        return err
    if msg := _check_slot_args(date, meal):
        return f"Not changed: {msg}"
    date, meal = date.strip(), meal.strip().lower()
    board = mt.week_board(mt._iso_week(date))
    if "error" in board:
        return f"Not changed: {board['error']}"
    hits = [c for c in board.get("cooks") or []
            if c.get("date") == date and c.get("meal") == meal
            and c.get("recipe", "").lower() == (recipe or "").strip().lower()]
    if not hits:
        return f"Not changed: Nothing cooked on {date} {meal} is named {recipe!r}."
    if len(hits) > 1:
        return f"Not changed: {len(hits)} cooks of {recipe!r} are in that slot; use the planner."
    cook = mt.set_for_others(hits[0]["id"], for_others, servings_to_eat)
    if "error" in cook:
        return f"Not changed: {cook['error']}"
    name = cook["recipe"]
    if not cook["for_others"]:
        return f"{name} on {date} {meal} is back on your own plan."
    return (f"{name} on {date} {meal} is for others: {cook['for_others_servings']:g} of "
            f"{cook['servings_produced']:g} servings; you eat {servings_to_eat or 0:g}.")
```

In `TOOLS`, after the `add_meal_to_plan` row:

```python
    (set_cook_for_others, _rw("Mark cook for others", idempotent=True), True),
```

- [ ] **Step 7: Document**

In `docs/API.md`: add `, for_others=False, servings_to_eat=None` to the `add_meal_to_plan` signature. Append to the `get_meal_plan` row: ` A dish made for others carries for_others; its servings is what you eat and may be 0.` Add after the `add_meal_to_plan` row:

```markdown
| `set_cook_for_others` | ✏️ R | `(date, meal, recipe, for_others=True, servings_to_eat=None)` | Marks a planned dish as made for other people, or undoes it: `PATCH /api/cooks/<id>`. Leftovers and freezer servings are untouched; a dish on a plate is refused. |
```

- [ ] **Step 8: Run the tests**

```bash
$PY -m pytest tests/test_mcp_plan_meal.py tests/test_remote_mcp_server.py tests/test_mcp_tools.py -q
```

Expected: all pass.

- [ ] **Step 9: Commit**

```bash
git add lib/mcp_tools.py mcp_server.py docs/API.md tests/test_mcp_plan_meal.py tests/test_remote_mcp_server.py
git commit -m "feat: connector can plan and mark cooks for others" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 6: Planner, calendars and dashboard

**Files:**
- Modify: `templates/meal_planner.html` (CSS ~930, `createCookCard`, `renderUnscheduledSection`, `openCardSheet`, and beside `setCookVerdict`)
- Modify: `templates/meal_calendar.html` (`render`)
- Modify: `static/planning-calendar.js` (`projectMeals`, `renderCalendar`)
- Modify: `static/dashboard.js` (`openMeal`, `mealRow`)
- Modify: `static/cooking-packet.js` (`editRow` caller, ~337)
- Test: `tests/e2e/test_for_others.py` (new)

**Interfaces:**
- Consumes: `cook.for_others`, `cook.for_others_servings`, `planned_meals[].for_others`, `PATCH /api/cooks/<id>`

- [ ] **Step 1: Write the failing browser test**

Create `tests/e2e/test_for_others.py`:

```python
"""Food made for other people: marked in the planner, tagged everywhere, not eaten."""
from __future__ import annotations

import pytest
import requests
from playwright.sync_api import expect

from tests.e2e._golden_ui import IPAD_PORTRAIT
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

# The totals fixture pins the server's clock to Friday 2026-12-11. Saturday's
# snack is empty there, and Total Oats is 301 kcal a serving.
WEEK, DAY = "2026-W50", "2026-12-12"
CARD = '.grid-cell[data-day="Saturday"][data-meal="snack"] .cook-card'


def _board(server):
    return requests.get(server.url(f"/api/week-board/{WEEK}"), timeout=30).json()


def _cook(server, cook_id):
    return next(c for c in _board(server)["cooks"] if c["id"] == cook_id)


@pytest.fixture
def oats(totals_server):
    made = requests.post(totals_server.url("/api/cooks"), timeout=30, json={
        "recipe": "Total Oats", "week": WEEK, "date": DAY, "meal": "snack",
        "scale": 1.0, "servings_produced": 24, "initial_placement_count": 1})
    assert made.status_code == 201, made.text
    yield made.json()["id"]
    requests.delete(totals_server.url(f"/api/cooks/{made.json()['id']}"), timeout=30)


def _saves(page):
    return page.expect_response(
        lambda r: r.request.method == "PATCH" and "/api/cooks/" in r.url)


@covers("/meal-planner", "/api/cooks/<int:cook_id>", "/api/week-board/<week>")
def test_mark_a_cook_for_others_in_the_planner(totals_server, oats, page, page_errors):
    before = _board(totals_server)["day_totals"][DAY]["calories"]
    page.set_viewport_size(IPAD_PORTRAIT)
    page.goto(totals_server.url(f"/meal-planner?week={WEEK}"), wait_until="domcontentloaded")
    card = page.locator(CARD)
    card.locator(".card-menu-btn").click()
    with _saves(page):
        page.get_by_role("button", name="Making this for others", exact=True).click()
    expect(card.locator(".for-others-tag")).to_have_text("For others")
    assert _cook(totals_server, oats)["placements"] == []
    assert _board(totals_server)["day_totals"][DAY]["calories"] == before - 301
    cell = page.locator('.grid-cell[data-day="Saturday"][data-meal="snack"]')
    expect(cell.locator(".serving-chip")).to_have_count(0)

    card.locator(".card-menu-btn").click()
    more = page.get_by_role("button", name="Eat one more serving", exact=True)
    for n in (1, 2):
        with _saves(page):
            more.click()
        expect(page.locator(".for-others-count")).to_have_text(str(n))
    assert _board(totals_server)["day_totals"][DAY]["calories"] == before + 301
    assert _cook(totals_server, oats)["for_others_servings"] == 22

    with _saves(page):
        page.get_by_role("button", name="Put back on my plan", exact=True).click()
    expect(card.locator(".for-others-tag")).to_have_count(0)
    assert _cook(totals_server, oats)["unassigned"] == 23
    assert page_errors == []


@covers("/", "/meal-calendar", "/print/week")
def test_every_page_tags_it(totals_server, oats, page, page_errors):
    marked = requests.patch(totals_server.url(f"/api/cooks/{oats}"), timeout=30,
                            json={"for_others": True})
    assert marked.status_code == 200, marked.text

    page.goto(totals_server.url(f"/meal-calendar?week={WEEK}"), wait_until="networkidle")
    day = page.locator(f'.day[data-date="{DAY}"]')
    expect(day.locator(".meal", has_text="Total Oats").locator(".tag")).to_have_text("for others")

    page.goto(totals_server.url("/meal-calendar?start=2026-12-11"), wait_until="networkidle")
    window_day = page.locator(f'[data-date="{DAY}"]')
    expect(window_day.locator(".tag", has_text="for others")).to_have_count(1)

    page.goto(totals_server.url(f"/meal-planner?week={WEEK}&view=calendar"),
              wait_until="networkidle")
    expect(page.locator(".pc-planned-meal", has_text="Total Oats · snack · for others")) \
        .to_have_count(1)

    page.goto(totals_server.url(f"/?week={WEEK}"), wait_until="networkidle")
    row = page.locator(f'#meals-body .day[data-date="{DAY}"] button.meal', has_text="Total Oats")
    expect(row.locator(".tag")).to_contain_text("for others")

    page.goto(totals_server.url("/print/week?start=2026-12-11"), wait_until="networkidle")
    expect(page.locator(f'tr[data-date="{DAY}"]')).to_contain_text("Total Oats (for others)")
    assert page_errors == []
```

- [ ] **Step 2: Run and see it fail**

Browser tests open a local port, which this session's sandbox may block. If so, run them outside the sandbox.

```bash
$PY -m pytest tests/e2e/test_for_others.py -q
```

Expected: the first test fails at the missing "Making this for others" button. The second fails at the meal calendar tag.

- [ ] **Step 3: Planner card**

In `templates/meal_planner.html`, after the `.grid-card .verdict-badge` CSS rule:

```css
        /* Solid, because it sits over the recipe photo. */
        .grid-card .for-others-tag {
            position: relative;
            z-index: 1;
            align-self: flex-start;
            padding: 1px 6px;
            border-radius: 8px;
            font-size: 11px;
            font-weight: 600;
            background: var(--accent);
            color: var(--text-on-accent);
        }

        .sheet-actions .for-others-stepper {
            display: flex;
            align-items: center;
            gap: 8px;
            color: var(--text);
        }
        .sheet-actions .for-others-stepper .label { flex: 1; }
        .sheet-actions .for-others-stepper button { min-width: 52px; }
        .sheet-actions .for-others-count { min-width: 2.5em; text-align: center; }
```

In `createCookCard`, after `card.appendChild(nameEl);`:

```javascript
            if (cook.for_others) {
                const tag = document.createElement('span');
                tag.className = 'for-others-tag';
                tag.textContent = 'For others';
                card.appendChild(tag);
            }
```

In `renderUnscheduledSection`, replace the `metaEl.textContent` line:

```javascript
                metaEl.textContent = `${fmtMult(cook.scale)}× · ` + (cook.for_others
                    ? 'for others' : `${fmtMult(cook.unassigned)} unassigned`);
```

The unassigned chip, "Freeze the rest" and the freeze prompt need no change: all three check `cook.unassigned`, which is now 0.

- [ ] **Step 4: Planner menu**

Add after `setCookVerdict`:

```javascript
        // What you eat at the cook's own slot. Leftovers elsewhere don't count.
        function ownServings(cook) {
            const own = cook.placements.find(p => p.destination === 'slot'
                && p.date === cook.date && p.meal === cook.meal);
            return own ? own.count : 0;
        }

        // servingsToEat omitted: the server uses 0 when marking, 1 when undoing.
        async function setForOthers(cookId, forOthers, servingsToEat) {
            if (viewing.readOnly || ledgerBusy) return false;
            ledgerBusy = true;
            try {
                const body = { for_others: forOthers };
                if (servingsToEat !== undefined) body.servings_to_eat = servingsToEat;
                const resp = await fetch(`/api/cooks/${cookId}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}));
                    showToast(err.error || 'Couldn’t save that', 'error');
                    return false;
                }
                await loadWeekBoard(currentWeek);
                return true;
            } catch (err) {
                showToast('Couldn’t save that', 'error');
                return false;
            } finally {
                ledgerBusy = false;
            }
        }

        // "Servings I'll eat": stays open while you tap, and redraws itself from
        // the reloaded board so the next tap starts from the saved number.
        function addForOthersStepper(actions, cookId) {
            const row = document.createElement('div');
            row.className = 'for-others-stepper';
            const label = document.createElement('span');
            label.className = 'label';
            label.textContent = 'Servings I’ll eat';
            const count = document.createElement('span');
            count.className = 'for-others-count';
            count.setAttribute('aria-live', 'polite');
            const step = (text, name, delta) => {
                const btn = document.createElement('button');
                btn.textContent = text;
                btn.setAttribute('aria-label', name);
                btn.addEventListener('click', async () => {
                    const cook = weekBoard.cooks.find(c => c.id === cookId);
                    const own = ownServings(cook);
                    const next = Math.min(own + cook.for_others_servings, Math.max(0, own + delta));
                    if (next !== own && await setForOthers(cookId, true, next)) draw();
                });
                return btn;
            };
            const minus = step('−', 'Eat one less serving', -1);
            const plus = step('+', 'Eat one more serving', 1);
            function draw() {
                const cook = ((weekBoard && weekBoard.cooks) || []).find(c => c.id === cookId);
                if (!cook) return;
                count.textContent = fmtMult(ownServings(cook));
                minus.disabled = ownServings(cook) <= 0;
                plus.disabled = cook.for_others_servings <= 0;
            }
            row.append(label, minus, count, plus);
            actions.appendChild(row);
            draw();
        }
```

In `openCardSheet`, in the block that finds `c` for "Freeze the rest", add after the `if (c && c.unassigned > 0) {...}` statement:

```javascript
                if (c && c.for_others) {
                    if (c.date && c.meal) addForOthersStepper(actions, c.id);
                    addAction('Put back on my plan', () => setForOthers(c.id, false));
                } else if (c) {
                    addAction('Making this for others', () => setForOthers(c.id, true));
                }
```

- [ ] **Step 5: Calendars and dashboard**

In `templates/meal_calendar.html`, replace the `tagText` and `servings` statements and the `line.appendChild(el('span', ...))` after them:

```javascript
                        const forOthers = p.for_others
                            ? 'for others' + (p.count ? `, you eat ${fmtCount(p.count)}` : '') : '';
                        const tagText = p.anchor ? 'cook' : 'leftover';
                        const servings = p.count && Math.abs(p.count - 1) > 1e-6 ? ` · ${fmtCount(p.count)} servings` : '';
                        line.appendChild(el('span', `tag ${p.anchor ? 'cook' : ''}`, forOthers || tagText + servings));
```

In the same file, `renderWindow` (the seven-day view, from `/api/window`) needs the tag too. Those meals carry `servings` and `for_others`, not `count` and `anchor`. Replace the `servings` statement and the `if (servings) {...}` block after it:

```javascript
                        const tagText = p.for_others
                            ? 'for others' + (p.servings ? `, you eat ${fmtCount(p.servings)}` : '')
                            : p.servings && Math.abs(p.servings - 1) > 1e-6
                                ? `${fmtCount(p.servings)} servings` : '';
                        if (tagText) {
                            line.append(' ');
                            line.appendChild(el('span', 'tag', tagText));
                        }
```

`GET /api/meal-plan` can now return `servings: 0`. In `templates/meal_planner.html`, change every `servings || 1` in `createMealGridCard`, `createGridCard` and their two callers to `servings ?? 1`, so a 0 is never drawn as ×1 if the board fails to load.

In `static/planning-calendar.js`, in `projectMeals`, after `if(entry.anchor&&!entry.bundle_id)row.cook=...;`:

```javascript
        if(entry.for_others)row.forOthers=true;
```

In `renderCalendar`, replace `const title=...`:

```javascript
          const title=`${row.name} · ${row.meal}${row.forOthers?' · for others':''}`;
```

In `static/dashboard.js`, in `mealRow`, after the `leftover` line:

```javascript
        if (p.for_others) tags.push('for others');
```

In `openMeal`, replace the `sub` list:

```javascript
        const sub = [fullDay.format(day), p.meal, p.anchor ? null : 'leftover',
            p.for_others ? 'for others' : null].filter(Boolean).join(' · ');
```

- [ ] **Step 6: The two scheduling forms**

Both forms offer 1 serving for a cook with no day yet, which would count party food as eaten. `schedule_cook` accepts 0 for a for-others cook (Task 1).

In `static/planning-calendar.js`, replace the `servingsInput=` statement:

```javascript
      servingsInput=input('number',cook.for_others?'0':'1',{min:cook.for_others?'0':'0.25',step:'0.25',required:true});
```

In `static/cooking-packet.js`, in the `if (ledger)` block, replace `servings_to_eat: row.servings_to_eat || count || 1` with:

```javascript
servings_to_eat: row.servings_to_eat || count || (cook?.for_others ? 0 : 1)
```

Check that `packet.cooks` rows carry `for_others` (they come from the ledger cook; pass it through if a field list drops it) and that the form's number input allows 0 for such a row. Add a browser test: create a for-others cook with no date, schedule it from the planning calendar form without touching the servings box, and assert that the cook has no placements.

- [ ] **Step 7: Run the browser tests**

```bash
$PY -m pytest tests/e2e/test_for_others.py tests/e2e/test_leftover_week.py tests/e2e/test_planning_calendar.py tests/e2e/test_dashboard.py tests/e2e/test_planner_touch.py tests/e2e/test_day_totals.py -q
```

Expected: all pass.

- [ ] **Step 8: Look at it**

Take screenshots of the planner card (with and without a photo), the open menu, and the meal calendar at iPad and phone widths. Read them. The tag must be legible over a photo and must not cover the name, ×, ⋮ or 👍. Send the card and menu shots to the user before merging: they decide visual questions from images.

- [ ] **Step 9: Commit**

```bash
git add templates/meal_planner.html templates/meal_calendar.html static/planning-calendar.js static/dashboard.js static/cooking-packet.js tests/e2e/test_for_others.py
git commit -m "feat: mark cooks for others in the planner and tag them on every page" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
```

---

### Task 7: Docs, full check and pull request

**Files:**
- Modify: `CLAUDE.md` (invariants), `docs/plans/INDEX.md` (line 24), the spec's status line

- [ ] **Step 1: Add the invariant**

In `CLAUDE.md`, after the "A bundle is a set of cooks, not a row." bullet:

```markdown
- **Food made for others is a cook with a marker, not a placement.** `cooks.for_others` keeps a dish on the shopping list, the printout and its day at full batch while only its `slot` placements count as eaten. `get_cook` reports what is left as `for_others_servings` and `unassigned: 0`, so nothing offers to freeze the party's brownies. Such a cook often has **no placements**, so a reader that lists meals from placements alone loses it: use `planned_meals_for_week` (its `for_others` is true only on the cook's own slot; a leftover of it is the user's food) and never write `servings or 1`. The week note carries it as `> For others: N · You eat: M`, which `meal_plan_parser` reads back; `eaten_days` is the way to read a note as food eaten, because `xN` there is the batch scale.
```

- [ ] **Step 2: Update the status lines**

In `docs/plans/INDEX.md` line 24, replace `Design approved in chat; spec awaiting user review.` with `Spec approved 2026-12-30; part 1 plan: [for-others cooks](../superpowers/plans/2026-12-30-for-others-cooks.md).`

In the spec, replace `**Status:** Awaiting user review` with `**Status:** Approved 2026-12-30`.

Skip either edit if it is already in place.

- [ ] **Step 3: Commit, then run the full check**

```bash
git add CLAUDE.md docs/plans/INDEX.md docs/superpowers/specs/2026-12-30-party-cooking-design.md
git commit -m "docs: for-others cook invariant" -m "Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>"
$PY scripts/ship_check.py
```

Expected: a recorded pass for this commit. It needs a clean tree, Chromium and local ports, so run it outside the sandbox, in the background (about 8 minutes). Fix any failure and run it again.

- [ ] **Step 4: Push and open a draft pull request**

```bash
git push -u origin feat/for-others-cooks
```

Open a draft PR against `main`. Put Task 6's screenshots and the ship-check result in the body.

---

### Task 8: Release, after the user approves the PR

- [ ] **Step 1: Ask first**

Merging and releasing change the live kitchen system. Get a clear yes for both.

- [ ] **Step 2: Release the merged commit**

Follow "Reviewed API releases" in `docs/OPERATIONS.md`: run `scripts/ship_check.py` on the merged SHA, then `deploy_api.py stage` and `activate` with a new rollout root `~/Library/Application Support/KitchenOS API/rollouts/for-others-cooks`. Never print the private env file.

The remote connector is a separate process with its own release: run `scripts/deploy_remote_mcp.sh <full-sha>` (it refuses a SHA that is not on `origin/main`). See its section in `docs/OPERATIONS.md`.

- [ ] **Step 3: Mark the party food (acceptance criterion 7)**

```text
set_cook_for_others("2026-12-30", "snack", "Best Homemade Brownies")
set_cook_for_others("2026-12-30", "snack", "Best Ever Scotcheroos")
```

- [ ] **Step 4: Check the result**

`get_meal_plan(start="2026-12-30")` shows both dishes with `for_others: true` and `servings: 0`, and the day no longer counts their 672 calories. If the release lands after December 30, use `week="2026-W53"`. `preview_shopping_list` for that week still lists the scotcheroo ingredients.

---

## Spec Coverage

| Acceptance criterion | Task |
|---|---|
| 1. Adds 0 calories, not a planned meal | 3 (totals, dashboard, suggester), 6 |
| 2. Full batch on both shopping lists | 4 |
| 3. Tagged on every surface; recipe page prints | 3, 4, 5, 6 |
| 4. "Servings I'll eat" = 2 adds two servings | 1, 3, 6 |
| 5. Toggling leaves other dates' leftovers | 1 |
| 6. Existing database opens, old cooks unchanged | 1 |
| 7. Brownies and scotcheroos marked | 8 |
