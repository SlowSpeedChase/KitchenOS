# Rolling Window Slice 1 (Print) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship "print the next 7 days" with a browser test that proves the window rule, plus the two foundations every later slice uses: one pinnable clock and the `assert_same_window` test helper.

**Architecture:** The existing print commit (`6c6693a`) is carried onto current `main`. A new `lib/today.py` is the only source of "today" for window code and can be pinned by an environment variable for tests; `/health` reports a pinned clock and the deploy probe refuses it. A new browser test runs a server with the clock pinned to a Friday whose window spans a ledger-owned week and a markdown-owned week.

**Tech Stack:** Python 3, Flask, pytest, pytest-playwright (Chromium), SQLite.

**Spec:** `docs/superpowers/specs/2026-12-11-rolling-window-design.md` (slice 1)

## Global Constraints

- Work only in the worktree `~/Dev/KitchenOS/.worktrees/rolling-print` on branch `feat/rolling-print`. Never edit the main checkout or `.worktrees/print-rolling-week`.
- Run tests with `.venv/bin/python -m pytest` from the worktree root. Browser tests: `.venv/bin/python -m pytest tests/e2e -m e2e -q`. Browser tests bind a local port and must run with the sandbox off.
- Never run `pkill -f kitchenos-api`. Never touch port 5001, the live vault or the live DB.
- A week id is a key, never a label. Text shown to a person comes from `format_window_label` / `format_week_range`.
- The window is always seven days.
- Shopping `items` stay purchase-only.
- No page render may block on an LLM. `KITCHENOS_NO_LLM=1` stays set in test servers.
- `KITCHENOS_TODAY` is for tests only. Production must never set it.
- Every new or changed route needs `@covers("<rule>")` on a browser test; `tests/e2e/coverage_gaps.txt` must not grow.
- A test must assert the shopping list **has the expected items**, never only that the page rendered.
- Do not push, open a PR, merge or deploy before the STOP in Task 5.
- Commit trailer on every commit: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`

## Stop points

| Stop | After | The user is asked to |
|---|---|---|
| STOP | Task 5 | Open the printed page once, then decide on push, PR, merge and ship |

## File structure

| File | Status | Responsibility |
|---|---|---|
| `lib/today.py` | new | `today()`, `pinned()` — the one clock |
| `tests/test_today.py` | new | Clock unit tests |
| `api_server.py` | modify | Print routes use the clock; `/health` reports a pinned clock |
| `scripts/deploy_api.py` | modify | Probe refuses a release with a pinned clock |
| `tests/test_deploy_api.py` | modify | Probe test |
| `lib/print_week.py` | modify | Each grid row carries its date (`data-date`) |
| `tests/test_print_week.py` | modify | Row-date test |
| `tests/e2e/_window.py` | new | `window_dates`, `assert_same_window` |
| `tests/test_window_helper.py` | new | Helper unit tests |
| `tests/e2e/conftest.py` | modify | `window_server` fixture (pinned clock, two-week vault) |
| `tests/e2e/test_window_print.py` | new | Browser test of the window rule on `/print/week` |
| `docs/API.md`, `CLAUDE.md` | modify | Document the clock |

---

### Task 0: Worktree, carry the print commit, baseline

**Files:** none authored.

- [ ] **Step 1: Create the worktree from current main and carry the commit**

```bash
cd ~/Dev/KitchenOS && git fetch -q origin && git worktree add .worktrees/rolling-print -b feat/rolling-print origin/main
cd .worktrees/rolling-print && ln -s ~/Dev/KitchenOS/.venv .venv && git cherry-pick 6c6693a
```

Expected: the cherry-pick applies with no conflict (checked 2026-12-11 with `git merge-tree`). If it conflicts, stop and report the files.

- [ ] **Step 2: Bring in the spec and this plan**

```bash
git merge -q --no-edit docs/rolling-window-design
```

- [ ] **Step 3: Baseline**

```bash
.venv/bin/python -m pytest tests/test_print_week.py tests/test_print_pdf.py tests/test_api_endpoints.py tests/test_e2e_coverage_guard.py -q 2>&1 | tail -3
.venv/bin/python -m pytest -q 2>&1 | tail -3
.venv/bin/python -m pytest tests/e2e -m e2e -q 2>&1 | tail -8
```

Record all three tails verbatim in the report. Pre-existing failures are recorded, not fixed.

---

### Task 1: The clock

**Files:**
- Create: `lib/today.py`, `tests/test_today.py`
- Modify: `api_server.py` (`_print_window_start`, `health`)
- Test: `tests/test_api_endpoints.py`

**Interfaces:**
- Produces: `lib.today.today() -> datetime.date`; `lib.today.pinned() -> str | None` (the raw pinned value, or `None`); `/health` JSON gains `"pinned_today": "YYYY-MM-DD"` only when pinned.

- [ ] **Step 1: Write the failing clock tests**

```python
# tests/test_today.py
"""The one clock window code reads, and the test-only way to pin it."""
from datetime import date

import pytest

from lib import today as clock


def test_unpinned_is_the_real_day(monkeypatch):
    monkeypatch.delenv("KITCHENOS_TODAY", raising=False)
    assert clock.today() == date.today()
    assert clock.pinned() is None


def test_pinned_day_is_returned(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
    assert clock.today() == date(2026, 12, 11)
    assert clock.pinned() == "2026-12-11"


def test_blank_means_unpinned(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "  ")
    assert clock.pinned() is None
    assert clock.today() == date.today()


def test_a_bad_pin_fails_loudly(monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "next friday")
    with pytest.raises(ValueError, match="KITCHENOS_TODAY"):
        clock.today()
```

Run: `.venv/bin/python -m pytest tests/test_today.py -q`
Expected: FAIL, `cannot import name 'today' from 'lib'`.

- [ ] **Step 2: Implement**

```python
# lib/today.py
"""The one clock for anything that works out "today + 6 days".

Window code calls `today()` and never `date.today()`, so a test can pin the day
with KITCHENOS_TODAY=YYYY-MM-DD and get the same window every run. Production
never sets it: /health reports a pinned clock and the deploy probe refuses one.
"""
from __future__ import annotations

import os
from datetime import date

ENV = "KITCHENOS_TODAY"


def pinned() -> str | None:
    """The pinned day as written, or None when the real clock is in use."""
    return os.environ.get(ENV, "").strip() or None


def today() -> date:
    raw = pinned()
    if raw is None:
        return date.today()
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{ENV} must be YYYY-MM-DD, got {raw!r}") from None
```

Run: `.venv/bin/python -m pytest tests/test_today.py -q`
Expected: `4 passed`

- [ ] **Step 3: Write the failing route tests**

Append to `tests/test_api_endpoints.py`, using that file's existing client fixture (match the name it already uses; the examples assume `client`):

```python
def test_health_says_nothing_about_the_clock_normally(client, monkeypatch):
    monkeypatch.delenv("KITCHENOS_TODAY", raising=False)
    assert "pinned_today" not in client.get("/health").get_json()


def test_health_reports_a_pinned_clock(client, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
    assert client.get("/health").get_json()["pinned_today"] == "2026-12-11"


def test_print_pdf_default_start_follows_the_clock(client, monkeypatch):
    monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-11")
    seen = {}

    def fake(path, params, filename):
        seen.update(params=params, filename=filename)
        return "ok"

    monkeypatch.setattr("api_server._print_pdf_response", fake)
    client.get("/print/week.pdf")
    assert seen["params"]["start"] == "2026-12-11"
    assert seen["filename"] == "KitchenOS Dec 11 - Dec 17, 2026.pdf"
```

Run: `.venv/bin/python -m pytest tests/test_api_endpoints.py -q -k "pinned or clock"`
Expected: the last two FAIL.

- [ ] **Step 4: Use the clock in `api_server.py`**

In `_print_window_start`, replace the return line:

```python
    from lib.today import today
    raw = request.args.get('start')
    return date.fromisoformat(raw) if raw else today()
```

In `health()`, after `response = jsonify({'status': 'ok'})` becomes:

```python
    from lib import today as clock
    body = {'status': 'ok'}
    if clock.pinned():
        body['pinned_today'] = clock.pinned()
    response = jsonify(body)
```

- [ ] **Step 5: Run and commit**

Run: `.venv/bin/python -m pytest tests/test_today.py tests/test_api_endpoints.py tests/test_print_week.py tests/test_print_pdf.py -q`
Expected: all pass.

```bash
git add lib/today.py tests/test_today.py tests/test_api_endpoints.py api_server.py
git commit -m "feat: one pinnable clock for window code; /health reports a pinned clock"
```

---

### Task 2: The deploy probe refuses a pinned clock

**Files:**
- Modify: `scripts/deploy_api.py` (`probe`), `tests/test_deploy_api.py`

**Interfaces:** consumes the `pinned_today` key from Task 1.

- [ ] **Step 1: Write the failing test**

In `tests/test_deploy_api.py`, inside the `deployment` fixture's `runner`, change the `/health` branch of the `curl` handling so a new failure mode adds the key. Replace:

```python
            output = 'HTTP/1.1 200 OK\nX-KitchenOS-Release: ' + sha + '\n\n{"status":"ok"}\n200' if args[-1].endswith('/health') else '{"error":"Unauthorized"}\n401'
```

with:

```python
            health = '{"status":"ok","pinned_today":"2026-12-11"}' if state["fail"] == "pinned" else '{"status":"ok"}'
            output = 'HTTP/1.1 200 OK\nX-KitchenOS-Release: ' + sha + '\n\n' + health + '\n200' if args[-1].endswith('/health') else '{"error":"Unauthorized"}\n401'
```

Append:

```python
def test_a_release_running_on_a_pinned_clock_is_rolled_back(deployment):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    release = deploy.stage(source, sha, root, Path('/test/python'), config, runner)
    state['fail'] = 'pinned'
    with pytest.raises(RuntimeError, match='restored'):
        deploy.activate(root, release, agents, 501, runner)
    assert plist.read_bytes() == old
```

Run: `.venv/bin/python -m pytest tests/test_deploy_api.py -q -k pinned`
Expected: FAIL, `DID NOT RAISE`.

- [ ] **Step 2: Implement**

In `probe()` in `scripts/deploy_api.py`, after the release-header check for `/health`, add:

```python
        if path == '/health' and 'pinned_today' in payload:
            raise RuntimeError('running API has a pinned test clock (KITCHENOS_TODAY)')
```

- [ ] **Step 3: Run and commit**

Run: `.venv/bin/python -m pytest tests/test_deploy_api.py -q`
Expected: all pass.

```bash
git add scripts/deploy_api.py tests/test_deploy_api.py
git commit -m "feat(deploy): probe refuses a release running on a pinned test clock"
```

---

### Task 3: Each printed day carries its date

The grid prints day names only, so nothing on the page says *which* Friday. A `data-date` on each row lets a test (and later slices) read the window off the page.

**Files:**
- Modify: `lib/print_week.py` (`render_packet_html`)
- Test: `tests/test_print_week.py`

**Interfaces:**
- Produces: every row of `table.week-grid tbody` is `<tr data-date='YYYY-MM-DD'>`, in window order.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_print_week.py`:

```python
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
```

If `_MEALS` in `lib/print_week.py` names different slots, use its names. Run: `.venv/bin/python -m pytest tests/test_print_week.py -q -k carries_its_date`
Expected: FAIL (empty list).

- [ ] **Step 2: Implement**

In `render_packet_html`, change the row line to:

```python
        rows.append(f"<tr data-date='{escape(d.get('date') or '')}'>"
                    f"<td class='day'>{escape(d['day'])}</td>{cells}"
                    f"<td class='macros'>{macro}</td></tr>")
```

- [ ] **Step 3: Run and commit**

Run: `.venv/bin/python -m pytest tests/test_print_week.py tests/test_print_pdf.py -q`
Expected: all pass.

```bash
git add lib/print_week.py tests/test_print_week.py
git commit -m "feat(print): each grid row carries its date"
```

---

### Task 4: The window helper, the pinned server, the browser test

**Files:**
- Create: `tests/e2e/_window.py`, `tests/test_window_helper.py`, `tests/e2e/test_window_print.py`
- Modify: `tests/e2e/conftest.py`

**Interfaces:**
- Produces: `window_dates(start: str) -> list[str]` (seven ISO dates); `assert_same_window(start: str, *, on_screen, in_data, derived) -> None`; fixture `window_server` (module scope) returning `LiveServer`, with constants `WINDOW_TODAY = "2026-12-11"`.

Meaning of the three arguments, the same in every later slice:
- `on_screen`: the dates the page shows, in order. Must equal the window exactly.
- `in_data`: the dates of saved things (cooks, plan entries) the page shows. Each must be in the window; must not be empty.
- `derived`: the dates behind derived content (shopping demand, prep, totals) the page shows. Each must be in the window; must not be empty.

- [ ] **Step 1: Write the failing helper tests**

```python
# tests/test_window_helper.py
"""assert_same_window: one statement of the window rule for every slice."""
import pytest

from tests.e2e._window import assert_same_window, window_dates

W = window_dates("2026-12-11")


def test_the_window_is_the_start_and_six_more_days():
    assert W == ["2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14",
                 "2026-12-15", "2026-12-16", "2026-12-17"]


def test_a_matching_page_passes():
    assert_same_window("2026-12-11", on_screen=W,
                       in_data=["2026-12-12", "2026-12-15"], derived=["2026-12-12"])


@pytest.mark.parametrize("on_screen", [W[:6], W[1:] + ["2026-12-18"], list(reversed(W))])
def test_the_page_must_show_exactly_the_window_in_order(on_screen):
    with pytest.raises(AssertionError, match="on screen"):
        assert_same_window("2026-12-11", on_screen=on_screen,
                           in_data=["2026-12-12"], derived=["2026-12-12"])


@pytest.mark.parametrize("field", ["in_data", "derived"])
def test_a_date_outside_the_window_fails(field):
    args = {"in_data": ["2026-12-12"], "derived": ["2026-12-12"]}
    args[field] = ["2026-12-12", "2026-12-19"]
    with pytest.raises(AssertionError, match="2026-12-19"):
        assert_same_window("2026-12-11", on_screen=W, **args)


@pytest.mark.parametrize("field", ["in_data", "derived"])
def test_an_empty_side_fails_rather_than_passing_vacuously(field):
    args = {"in_data": ["2026-12-12"], "derived": ["2026-12-12"]}
    args[field] = []
    with pytest.raises(AssertionError, match="nothing"):
        assert_same_window("2026-12-11", on_screen=W, **args)
```

Run: `.venv/bin/python -m pytest tests/test_window_helper.py -q`
Expected: FAIL, `No module named 'tests.e2e._window'`.

- [ ] **Step 2: Implement the helper**

```python
# tests/e2e/_window.py
"""The window rule, stated once: screen, saved data and derived content agree.

Every rolling-window slice calls assert_same_window from its browser test.
"""
from __future__ import annotations

from datetime import date, timedelta


def window_dates(start: str) -> list[str]:
    first = date.fromisoformat(start)
    return [(first + timedelta(days=i)).isoformat() for i in range(7)]


def assert_same_window(start: str, *, on_screen, in_data, derived) -> None:
    want = window_dates(start)
    shown = list(on_screen)
    assert shown == want, f"dates on screen {shown} are not the window {want}"
    for label, dates in (("saved data", list(in_data)), ("derived content", list(derived))):
        assert dates, f"nothing to check for {label}: the test would pass on an empty page"
        outside = sorted(set(dates) - set(want))
        assert not outside, f"{label} reaches outside the window: {outside}"
```

Run: `.venv/bin/python -m pytest tests/test_window_helper.py -q`
Expected: `9 passed`

- [ ] **Step 3: Add the pinned two-week server fixture**

Append to `tests/e2e/conftest.py`:

```python
#: A Friday. Its window, Dec 11-17, spans 2026-W50 and 2026-W51.
WINDOW_TODAY = "2026-12-11"

_WINDOW_RECIPES = {
    # name: the one ingredient only it uses, so a shopping line names its day
    "Window Chili": "kidney beans",     # W50 ledger, Sat Dec 12  (in)
    "Past Stew": "parsnips",            # W50 ledger, Wed Dec 9   (before)
    "Window Tacos": "corn tortillas",   # W51 markdown, Tue Dec 15 (in)
    "Later Curry": "coconut milk",      # W51 markdown, Sat Dec 19 (after)
}


def _window_recipe(name: str, ingredient: str) -> str:
    return (
        f"---\ntitle: {name}\nservings: 2\ndish_type: main\n"
        "nutrition_calories: 400\nnutrition_protein: 20\n"
        "nutrition_carbs: 60\nnutrition_fat: 10\n---\n"
        f"# {name}\n\n## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n"
        f"| 1 | cup | {ingredient} |\n\n## Instructions\n\n1. Cook the fixture.\n")


def _window_markdown_week() -> str:
    days = [("Monday", 14), ("Tuesday", 15), ("Wednesday", 16), ("Thursday", 17),
            ("Friday", 18), ("Saturday", 19), ("Sunday", 20)]
    dinner = {"Tuesday": "[[Window Tacos]]\n", "Saturday": "[[Later Curry]]\n"}
    body = "# Meal Plan - Week 51 (Dec 14 - Dec 20, 2026)\n\n"
    for name, num in days:
        body += (f"## {name} (Dec {num})\n### Breakfast\n\n### Lunch\n\n### Snack\n\n"
                 f"### Dinner\n{dinner.get(name, '')}\n### Notes\n\n")
    return body


@pytest.fixture(scope="module")
def window_server(tmp_path_factory) -> LiveServer:
    """Clock pinned to WINDOW_TODAY; W50 ledger-owned, W51 markdown-owned."""
    root = tmp_path_factory.mktemp("kitchenos-window-e2e")
    vault = root / "KitchenOS"
    for folder in ("Recipes", "Meal Plans", "Meals", "Shopping Lists"):
        (vault / folder).mkdir(parents=True)
    for name, ingredient in _WINDOW_RECIPES.items():
        (vault / "Recipes" / f"{name}.md").write_text(_window_recipe(name, ingredient))
    (vault / "Meal Plans" / "2026-W51.md").write_text(_window_markdown_week())
    storage = root / "storage_locations.json"
    shutil.copy2(REPO / "config" / "storage_locations.json", storage)
    db = root / "kitchenos.db"
    port = _free_port()
    log = root / "server.log"
    env = {**os.environ, "KITCHENOS_VAULT": str(vault), "KITCHENOS_DB": str(db),
           "KITCHENOS_STORAGE_TABLE": str(storage), "PORT": str(port),
           "KITCHENOS_TODAY": WINDOW_TODAY, "KITCHENOS_NO_LLM": "1",
           "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
    with log.open("w") as logfile:
        proc = subprocess.Popen([sys.executable, str(REPO / "api_server.py")],
                                env=env, cwd=REPO, stdout=logfile, stderr=subprocess.STDOUT)
    base_url = f"http://127.0.0.1:{port}"
    try:
        _await_health(proc, base_url, log)
        for recipe, when in (("Window Chili", "2026-12-12"), ("Past Stew", "2026-12-09")):
            made = requests.post(f"{base_url}/api/cooks", timeout=30, json={
                "recipe": recipe, "week": "2026-W50", "scale": 1.0, "servings_produced": 2,
                "date": when, "meal": "dinner", "initial_placement_count": 1})
            assert made.status_code == 201, made.text
        yield LiveServer(base_url, vault, db, log)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
```

- [ ] **Step 4: Write the browser test**

```python
# tests/e2e/test_window_print.py
"""Slice 1 of the rolling window: "print the next 7 days" obeys the window rule."""
from __future__ import annotations

import sqlite3

import pytest
import requests

from tests.e2e._window import assert_same_window, window_dates
from tests.e2e.conftest import WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

IN_WINDOW = {"Window Chili": ("2026-12-12", "kidney beans"),
             "Window Tacos": ("2026-12-15", "corn tortillas")}
OUTSIDE = {"Past Stew": "parsnips", "Later Curry": "coconut milk"}


def test_the_fixture_clock_is_pinned(window_server):
    health = requests.get(window_server.url("/health"), timeout=10).json()
    assert health.get("pinned_today") == WINDOW_TODAY


@covers("/print/week")
def test_print_covers_today_and_the_next_six_days(window_server, page, page_errors):
    page.goto(window_server.url("/print/week?recipes=0"), wait_until="networkidle")

    assert page.locator("h1").first.inner_text().strip() == "Dec 11 - Dec 17, 2026"

    rows = page.locator("table.week-grid tbody tr")
    on_screen = [rows.nth(i).get_attribute("data-date") for i in range(rows.count())]

    # Saved data: each planned meal is in the row for its own date, and nowhere else.
    in_data = []
    for recipe, (when, _) in IN_WINDOW.items():
        row = page.locator(f"table.week-grid tr[data-date='{when}']")
        assert recipe in row.inner_text(), f"{recipe} is not on {when}"
        assert page.locator("table.week-grid").get_by_text(recipe).count() == 1
        in_data.append(when)
    grid = page.locator("table.week-grid").inner_text()
    for recipe in OUTSIDE:
        assert recipe not in grid, f"{recipe} is outside the window but printed"

    # Derived: the shopping list buys for the window's meals and only those.
    shopping = page.locator("section.shopping-page").inner_text().lower()
    derived = []
    for recipe, (when, ingredient) in IN_WINDOW.items():
        assert ingredient in shopping, f"the list is missing {ingredient} for {recipe}"
        derived.append(when)
    for recipe, ingredient in OUTSIDE.items():
        assert ingredient not in shopping, \
            f"the list buys {ingredient} for {recipe}, a day the grid does not show"

    assert_same_window(WINDOW_TODAY, on_screen=on_screen, in_data=in_data, derived=derived)

    # The ledger agrees with what was printed for its week.
    conn = sqlite3.connect(window_server.db)
    cooks = dict(conn.execute("SELECT recipe, date FROM cooks WHERE week = '2026-W50'").fetchall())
    conn.close()
    assert cooks == {"Window Chili": "2026-12-12", "Past Stew": "2026-12-09"}
    assert page_errors == [], f"print page raised: {page_errors}"


@covers("/print/week")
def test_start_moves_the_window_and_week_still_prints_a_whole_week(window_server, page):
    page.goto(window_server.url("/print/week?start=2026-12-14&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert [rows.nth(i).get_attribute("data-date") for i in range(rows.count())] \
        == window_dates("2026-12-14")
    assert "Later Curry" in page.locator("table.week-grid").inner_text()

    page.goto(window_server.url("/print/week?week=2026-W51&recipes=0"),
              wait_until="networkidle")
    rows = page.locator("table.week-grid tbody tr")
    assert rows.first.get_attribute("data-date") == "2026-12-14"
    assert rows.count() == 7

    assert page.goto(window_server.url("/print/week?start=tomorrow")).status == 400
```

- [ ] **Step 5: Run**

Run (sandbox off): `.venv/bin/python -m pytest tests/e2e/test_window_print.py -m e2e -v`
Expected: `3 passed`.

How to treat a failure:
- A fixture detail (meal-plan markdown shape, a pantry rule hiding an ingredient, the label's exact text): fix the fixture or the expected string to match the product, and say so in the report. If an ingredient is treated as a pantry staple, swap it for one that is not.
- The page shows a meal or buys an ingredient outside the window, or drops one inside it: that is a product defect in the carried commit. Fix it in `lib/print_week.py` / `lib/shopping_list_generator.py` with a unit test first, in this task.

- [ ] **Step 6: Prove the test can fail**

Temporarily change `IN_WINDOW["Window Tacos"]` to `("2026-12-16", "corn tortillas")`, run, see FAIL, revert.

- [ ] **Step 7: Guard and commit**

Run: `.venv/bin/python -m pytest tests/test_e2e_coverage_guard.py tests/test_window_helper.py -q`
Expected: all pass.

```bash
git add tests/e2e/_window.py tests/test_window_helper.py tests/e2e/conftest.py tests/e2e/test_window_print.py
git commit -m "test: window rule on /print/week, on a pinned two-week ledger+markdown fixture"
```

---

### Task 5: Document, run the ship check, stop

**Files:**
- Modify: `docs/API.md`, `CLAUDE.md`

- [ ] **Step 1: Document the clock**

In `docs/API.md`, in the `/health` entry, add:

```markdown
The body includes `pinned_today` only when the server runs with the test-only
`KITCHENOS_TODAY=YYYY-MM-DD`. A release that reports it fails the deploy probe.
```

In `CLAUDE.md`, add to the invariants list:

```markdown
- **One clock for windows.** Anything computing "today + 6 days" calls `lib.today.today()`, never `date.today()`. Browser tests of a window use the `window_server` fixture and `assert_same_window` (`tests/e2e/_window.py`).
```

```bash
git add docs/API.md CLAUDE.md
git commit -m "docs: the window clock and its test fixture"
```

- [ ] **Step 2: Run the ship check into a trial directory**

```bash
git status --porcelain   # prints nothing
.venv/bin/python scripts/ship_check.py --dir "$TMPDIR/ship-checks-rolling-print"
```

Expected: `PASS`. If it fails, compare the failing tests with the Task 0 baseline. Failures that were in the baseline are reported, not fixed here, and the gate is not weakened. Any new failure is fixed before the stop.

- [ ] **Step 3: STOP** — report: commits on the branch, both suite results against the baseline, and the ship check result. Give the user the address `/print/week` to open once on their own data. Ask whether to push and open a PR. Merge and deploy are separate, later yeses.

---

## What comes next (not in this plan)

Slice 2: read-only views and `get_meal_plan` in window mode, reusing `lib/today.py`, `window_server` and `assert_same_window`.
