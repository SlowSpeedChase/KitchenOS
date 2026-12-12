# E2E Coverage Foundation (Phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Golden-flow browser tests, a guard that forces every web route to have an interface test (or a listed, shrinking gap), and a deploy gate that refuses to stage a release whose full suite has not passed.

**Architecture:** Tests declare what they cover with two no-op decorators (`covers`, `golden_step`) that a unit test reads with `ast` and compares against Flask's `url_map` and the step IDs in `docs/GOLDEN-FLOW.md`. `scripts/ship_check.py` runs both suites and writes a pass record keyed by commit SHA; `scripts/deploy_api.py stage` refuses a SHA with no record unless given a written skip reason.

**Tech Stack:** Python 3, pytest, pytest-playwright (Chromium), Flask `url_map`, SQLite, `ast`.

**Spec:** `docs/superpowers/specs/2026-12-11-e2e-coverage-and-golden-flow-design.md`

## Global Constraints

- Work only in the worktree `~/Dev/KitchenOS/.worktrees/e2e-coverage-foundation` on branch `feat/e2e-coverage-foundation`. Never edit the main checkout.
- Run tests with `.venv/bin/python -m pytest` from the worktree root. Unit suite: `.venv/bin/python -m pytest -q`. Browser suite: `.venv/bin/python -m pytest tests/e2e -m e2e -q`.
- Never run `pkill -f kitchenos-api`. A scratch server is stopped by its own PID only.
- Never touch port 5001, the live vault, or the live DB. Browser tests use the `live_server` fixture (copies).
- Every test that needs a week claims one with `unique_week(offset)`. This plan owns offsets **40, 41, 42, 43, 44** and no others.
- No test may call an LLM. `KITCHENOS_NO_LLM=1` stays set.
- No page render may block on an LLM. Do not change product behaviour in this plan; it adds tests, a guard and a gate only.
- Do not push, open a PR, merge or deploy. Those happen only at STOP 4 on the user's word.
- Do not download anything without the user's yes (see STOP 1).
- Commit trailer on every commit: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`
- The gap list may only shrink. A new route may never be added to it.

## How this plan is executed: builder, checker, stop points

Each task is done by a **builder** agent, then reviewed by a separate **checker** agent that gets the task text and the diff, not the builder's summary. The checker re-runs the task's commands itself. A task is done only when the checker passes it.

The controller pauses and asks the user at these points, and nowhere else:

| Stop | After | The user is asked to |
|---|---|---|
| STOP 1 | Task 0, **only if** Chromium is missing | Approve a ~150 MB Chromium download |
| STOP 2 | Task 2 | Read `docs/GOLDEN-FLOW.md` and confirm it matches how they plan a week |
| STOP 3 | Task 6 | Look over `tests/e2e/coverage_gaps.txt` (pages with no interface test yet) |
| STOP 4 | Task 9 | Review the branch; decide on push, PR, merge and ship |

## File structure

| File | Status | Responsibility |
|---|---|---|
| `tests/e2e/coverage.py` | new | `covers`, `golden_step`, `collect_claims` |
| `tests/test_e2e_coverage_claims.py` | new | Unit tests for the claim reader |
| `tests/e2e/_golden_ui.py` | new | The selectors the golden tests share |
| `tests/e2e/_connector.py` | new | Runs connector tools against the scratch server |
| `tests/e2e/test_golden_flow_claude.py` | new | GF-A1..A4 |
| `tests/e2e/test_golden_flow_manual.py` | new | GF-B1..B3 |
| `tests/e2e/test_golden_flow_tail.py` | new | GF-T1..T4 |
| `tests/e2e/test_weekly_loop.py` | modify | Tag GF-B4, GF-T5; add `covers` |
| `tests/e2e/test_*.py` (other 24) | modify | Add `covers` tags only |
| `tests/e2e/coverage_gaps.txt` | new | Routes with no interface test, one per line with a reason |
| `tests/e2e/coverage_baseline.py` | new | Frozen `BASELINE_GAPS` |
| `tests/test_e2e_coverage_guard.py` | new | The guard (runs in the default suite) |
| `scripts/deploy_api.py` | modify | Ship-check gate in `stage` |
| `tests/test_deploy_api.py` | modify | Gate tests; fixture writes a pass record |
| `scripts/ship_check.py` | new | Runs both suites, writes the pass record |
| `tests/test_ship_check.py` | new | Unit tests for the ship check |
| `docs/GOLDEN-FLOW.md` | modify | Remove `*(confirm)*` marks after the walk |
| `docs/OPERATIONS.md`, `CLAUDE.md` | modify | Document the gate |

---

### Task 0: Worktree and baseline

**Files:** none changed.

- [ ] **Step 1: Create the worktree**

```bash
cd ~/Dev/KitchenOS && git worktree add .worktrees/e2e-coverage-foundation -b feat/e2e-coverage-foundation docs/e2e-coverage-design
```

- [ ] **Step 2: Give it a virtualenv the same way the other worktrees have one**

```bash
cd ~/Dev/KitchenOS/.worktrees/e2e-coverage-foundation && ls -la .venv 2>/dev/null || ln -s ~/Dev/KitchenOS/.venv .venv
```

- [ ] **Step 3: Check Chromium is present**

```bash
ls ~/Library/Caches/ms-playwright | grep chromium
```

Expected: at least one `chromium-…` line (seen on 2026-12-11: `chromium-1259`). **If none: STOP 1.** Do not run `playwright install` without the user's yes.

- [ ] **Step 4: Record the baseline of both suites**

```bash
.venv/bin/python -m pytest -q 2>&1 | tail -3
.venv/bin/python -m pytest tests/e2e -m e2e -q 2>&1 | tail -15
```

Write both tails into the task report verbatim. Pre-existing failures are recorded, not fixed. Later tasks must not add to them.

---

### Task 1: Claim decorators and reader

**Files:**
- Create: `tests/e2e/coverage.py`
- Test: `tests/test_e2e_coverage_claims.py`

**Interfaces:**
- Produces: `covers(*routes: str)`, `golden_step(*steps: str)` (decorators that return the function unchanged); `Claims` dataclass with `routes: dict[str, list[str]]` and `steps: dict[str, list[str]]` (key → list of `"file.py::test_name"`); `collect_claims(e2e_dir: Path) -> Claims`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_e2e_coverage_claims.py
"""The claim reader: which test says it covers which route or golden step."""
from pathlib import Path

import pytest

from tests.e2e.coverage import collect_claims, covers, golden_step


def _write(tmp_path: Path, body: str) -> Path:
    (tmp_path / "test_sample.py").write_text(body)
    return tmp_path


def test_decorators_return_the_function_unchanged():
    def fn():
        return 7
    assert covers("/a")(fn) is fn
    assert golden_step("GF-A1")(fn) is fn


def test_claims_are_read_without_importing_the_file(tmp_path):
    d = _write(tmp_path, (
        "import does_not_exist\n"
        "from tests.e2e.coverage import covers, golden_step\n"
        "@covers('/meal-planner', '/api/cooks')\n"
        "@golden_step('GF-B1')\n"
        "def test_one(): pass\n"
        "@covers('/meal-planner')\n"
        "def test_two(): pass\n"
    ))
    claims = collect_claims(d)
    assert claims.routes == {
        "/meal-planner": ["test_sample.py::test_one", "test_sample.py::test_two"],
        "/api/cooks": ["test_sample.py::test_one"],
    }
    assert claims.steps == {"GF-B1": ["test_sample.py::test_one"]}


def test_only_test_files_are_read(tmp_path):
    (tmp_path / "helper.py").write_text(
        "from tests.e2e.coverage import covers\n@covers('/x')\ndef test_h(): pass\n")
    assert collect_claims(tmp_path).routes == {}


def test_a_non_literal_claim_is_an_error_naming_the_test(tmp_path):
    d = _write(tmp_path, (
        "from tests.e2e.coverage import covers\n"
        "ROUTE = '/x'\n"
        "@covers(ROUTE)\n"
        "def test_bad(): pass\n"
    ))
    with pytest.raises(ValueError, match=r"test_sample\.py::test_bad"):
        collect_claims(d)
```

- [ ] **Step 2: Run and see it fail**

Run: `.venv/bin/python -m pytest tests/test_e2e_coverage_claims.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'tests.e2e.coverage'`

- [ ] **Step 3: Implement**

```python
# tests/e2e/coverage.py
"""What each browser test claims to cover.

`covers` and `golden_step` do nothing at run time. They are labels, read with
`ast` by tests/test_e2e_coverage_guard.py so the guard never has to import a
browser test (which would need Playwright) to know what it claims. Arguments
must therefore be string literals.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

_NAMES = {"covers": "routes", "golden_step": "steps"}


def covers(*routes: str):
    """Label a test with the Flask rules it exercises through the interface."""
    return lambda obj: obj


def golden_step(*steps: str):
    """Label a test with the docs/GOLDEN-FLOW.md step IDs it proves."""
    return lambda obj: obj


@dataclass
class Claims:
    routes: dict[str, list[str]] = field(default_factory=dict)
    steps: dict[str, list[str]] = field(default_factory=dict)


def _decorator_name(node: ast.expr) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name if name in _NAMES else None


def collect_claims(e2e_dir: Path) -> Claims:
    claims = Claims()
    for path in sorted(Path(e2e_dir).glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            owner = f"{path.name}::{node.name}"
            for deco in node.decorator_list:
                name = _decorator_name(deco)
                if name is None:
                    continue
                target = getattr(claims, _NAMES[name])
                for arg in deco.args:
                    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                        raise ValueError(
                            f"{owner}: {name}(...) takes string literals only")
                    target.setdefault(arg.value, []).append(owner)
    return claims
```

- [ ] **Step 4: Run and see it pass**

Run: `.venv/bin/python -m pytest tests/test_e2e_coverage_claims.py -q`
Expected: `4 passed`

- [ ] **Step 5: Commit**

```bash
git add tests/e2e/coverage.py tests/test_e2e_coverage_claims.py
git commit -m "test: add covers/golden_step claim decorators and reader"
```

---

### Task 2: Walk the golden flow; shared selectors; settle the document

**Files:**
- Create: `tests/e2e/_golden_ui.py`
- Modify: `docs/GOLDEN-FLOW.md`

**Interfaces:**
- Produces: the constants and `cell()` below, imported by Tasks 3–5.

- [ ] **Step 1: Write the selectors file**

Every selector here was read from the existing suite or `templates/meal_planner.html` on 2026-12-11. The walk in Step 2 proves each one.

```python
# tests/e2e/_golden_ui.py
"""Selectors the golden-flow tests share, so a renamed control is fixed once."""
IPAD_PORTRAIT = {"width": 820, "height": 1180}

PLANNER = "/meal-planner"
SHOPPING = "/current/shopping-list"

GRID = "#grid"
LIBRARY_SEARCH = "#search-input"
LIBRARY_CARD = "#recipe-list .recipe-card:not(.hidden)"
LIBRARY_CARD_MACROS = ".recipe-macros"
ASSIGN_BAR_OPEN = "#assign-bar:not([hidden])"
CARD = ".grid-card"
COOK_CARD = ".cook-card"
CARD_MENU = ".card-menu-btn"
TOTALS_KCAL = ".totals-kcal"
FREEZER_TAB = "#tab-freezer"
FREEZER_CHIP = "#freezer-tray .freezer-chip"

SHEET_MAKE_AGAIN = "Make again 👍"
SHEET_MOVE = "Move to another slot"
SHEET_COOKED = "Mark cooked 🍳"
SHEET_FREEZE_REST = "Freeze the rest"      # label continues " ❄️ (N)"

SHOPPING_GENERATE = "button.gen"
SHOPPING_ROW = ".note li[data-row-id]"
SHOPPING_TICK = "input.tick-box"


def cell(day: str, meal: str) -> str:
    return f'.grid-cell[data-day="{day}"][data-meal="{meal}"]'


def totals(day: str) -> str:
    return f'.totals-cell[data-day="{day}"]'
```

- [ ] **Step 2: Walk every step of `docs/GOLDEN-FLOW.md` in a real browser**

Start a scratch server on copies (never the live data), and record its PID:

```bash
S="$TMPDIR/golden-walk"; rm -rf "$S"; mkdir -p "$S"
rsync -a --exclude Images --exclude .obsidian --exclude .history ~/Dev/KitchenOS/vault/KitchenOS "$S/"
cp ~/Dev/KitchenOS/data/kitchenos.db "$S/kitchenos.db"
cp config/storage_locations.json "$S/storage_locations.json"
KITCHENOS_VAULT="$S/KitchenOS" KITCHENOS_DB="$S/kitchenos.db" KITCHENOS_STORAGE_TABLE="$S/storage_locations.json" \
  KITCHENOS_NO_LLM=1 ANTHROPIC_API_KEY= OPENAI_API_KEY= PORT=5177 .venv/bin/python api_server.py > "$S/server.log" 2>&1 &
echo $! > "$S/pid"
```

Open `http://127.0.0.1:5177/meal-planner?week=2099-W45` and do each GF step by hand through the Browser pane, for week `2099-W45`. For each step write down: the control used, what the page showed, and the DB row it left (`sqlite3 "$S/kitchenos.db"`). Specifically settle these, which the tests depend on:

1. In touch mode (`?touch=1`, 820×1180), is the recipe library reachable without opening anything, or must a shelf be opened first? Name the control.
2. Does **Mark cooked 🍳** on a cook card raise a confirm dialog?
3. When does **Freeze the rest ❄️ (N)** appear on a cook card's sheet — before or only after it is cooked — and does it need servings left unplaced?
4. Does a day's `.totals-kcal` fill in for a planned (not yet cooked) cook?

Stop the server by its own PID: `kill "$(cat "$S/pid")"`.

- [ ] **Step 3: Correct `_golden_ui.py` and `docs/GOLDEN-FLOW.md` to what the walk showed**

Fix any selector that was wrong. In `docs/GOLDEN-FLOW.md`, rewrite the GF-B1, GF-B2 and GF-T3 rows to the observed controls and remove every `*(confirm)*`.

Run: `grep -c "(confirm)" docs/GOLDEN-FLOW.md`
Expected: `0`

- [ ] **Step 4: Commit**

```bash
git add tests/e2e/_golden_ui.py docs/GOLDEN-FLOW.md
git commit -m "docs: settle the golden flow against a real walk; add shared selectors"
```

- [ ] **Step 5: STOP 2** — the report lists the four answers from Step 2 and asks the user to confirm `docs/GOLDEN-FLOW.md`.

---

### Task 3: Golden flow, Claude track (GF-A1..A4)

**Files:**
- Create: `tests/e2e/_connector.py`, `tests/e2e/test_golden_flow_claude.py`

**Interfaces:**
- Consumes: `covers`, `golden_step` (Task 1); `_golden_ui` (Task 2); `live_server`, `page_errors` fixtures; `unique_week`.
- Produces: `run_tools(server, calls: list[tuple[str, dict]]) -> list[str]`.

Claude chat cannot be scripted repeatably, so the test makes the same connector tool calls Claude makes, in a child process pointed at the scratch server, then checks the browser and the database.

- [ ] **Step 1: Write the connector driver**

```python
# tests/e2e/_connector.py
"""Call KitchenOS connector tools the way Claude chat does, against the scratch server.

A child process, because lib/mcp_tools binds API_BASE at import and the vault
and DB paths are read from the environment at import too.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from tests.e2e.conftest import REPO

_MARK = "@@TOOLS@@"
_DRIVER = (
    "import json, sys, mcp_server\n"
    "out = [getattr(mcp_server, n)(**kw) for n, kw in json.loads(sys.argv[1])]\n"
    f"print({_MARK!r} + json.dumps(out))\n"
)


def run_tools(server, calls):
    env = {
        **os.environ,
        "KITCHENOS_MCP_API_BASE": server.base_url,
        "KITCHENOS_VAULT": str(server.vault),
        "KITCHENOS_DB": str(server.db),
        "KITCHENOS_NO_LLM": "1",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
    }
    done = subprocess.run(
        [sys.executable, "-c", _DRIVER, json.dumps(calls)],
        env=env, cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(l for l in reversed(done.stdout.splitlines()) if l.startswith(_MARK))
    return json.loads(line[len(_MARK):])
```

- [ ] **Step 2: Write the tests**

```python
# tests/e2e/test_golden_flow_claude.py
"""Golden flow, track A: planning a week with Claude chat through the connector."""
from __future__ import annotations

import re
import sqlite3
from datetime import date

import pytest
import requests

from tests.e2e import _golden_ui as ui
from tests.e2e._connector import run_tools
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e


@golden_step("GF-A1", "GF-A2")
@covers("/api/macro-targets", "/api/meal-plan/<week>", "/meal-planner")
def test_claude_reads_the_goals_and_an_empty_week(live_server, page, page_errors):
    week, _ = unique_week(40)
    targets, plan = run_tools(live_server, [
        ("get_nutrition_targets", {}),
        ("get_meal_plan", {"week": week}),
    ])

    assert targets.startswith("Daily targets"), targets
    shown = requests.get(live_server.url("/api/macro-targets"), timeout=30).json()
    said = re.search(r"calories: ([\d.]+)", targets)
    assert said, f"Claude was given no calorie target: {targets}"
    assert float(said.group(1)) == float(shown["calories"]), \
        "Claude and the planner disagree about the calorie target"

    assert not plan.startswith("Error"), plan

    page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.GRID, timeout=15_000)
    page.wait_for_timeout(1500)
    assert page.locator(ui.CARD).count() == 0, "a week nobody planned shows meals"
    assert page_errors == [], f"planner raised: {page_errors}"


@golden_step("GF-A3", "GF-A4")
@covers("/api/cooks", "/api/week-board/<week>", "/meal-planner")
def test_meals_claude_adds_show_on_the_planner(live_server, page, page_errors):
    week, wednesday = unique_week(41)
    friday = date.fromisocalendar(2099, 42, 5).isoformat()
    added = run_tools(live_server, [
        ("add_meal_to_plan", {"recipe": "Creamy Garlic Tofu", "date": wednesday, "meal": "dinner"}),
        ("add_meal_to_plan", {"recipe": "Okroshka", "date": friday, "meal": "lunch"}),
    ])
    assert all(a.startswith("Added:") for a in added), added

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ? ORDER BY date", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", wednesday, "dinner"),
                    ("Okroshka", friday, "lunch")]

    page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.COOK_CARD, timeout=15_000)
    wed = page.locator(f'{ui.cell("Wednesday", "dinner")} {ui.COOK_CARD}')
    fri = page.locator(f'{ui.cell("Friday", "lunch")} {ui.COOK_CARD}')
    assert "Creamy Garlic Tofu" in wed.first.inner_text()
    assert "Okroshka" in fri.first.inner_text()
    kcal = page.locator(f'{ui.totals("Wednesday")} {ui.TOTALS_KCAL}')
    kcal.first.wait_for(timeout=10_000)
    assert re.search(r"\d", kcal.first.inner_text()), "Wednesday's totals stayed empty"
    assert page_errors == [], f"planner raised: {page_errors}"
```

Check the route strings against the real rules before running (`grep -n "macro-targets\|week-board\|meal-plan/<" api_server.py`); use the rule text exactly as Flask has it. If `shown["calories"]` is not the key `/api/macro-targets` returns, read the response and use its calorie key.

- [ ] **Step 3: Run**

Run: `.venv/bin/python -m pytest tests/e2e/test_golden_flow_claude.py -m e2e -v`
Expected: `2 passed`. A failure here is either a wrong selector (fix the test) or a real product defect (stop and report; do not change product code in this plan).

- [ ] **Step 4: Prove the test can fail**

Temporarily change `"Okroshka" in fri` to `"Not A Recipe" in fri`, run, see it FAIL, revert.

- [ ] **Step 5: Commit**

```bash
git add tests/e2e/_connector.py tests/e2e/test_golden_flow_claude.py
git commit -m "test: golden flow track A — plan a week through the Claude connector"
```

---

### Task 4: Golden flow, by-hand track (GF-B1..B4)

**Files:**
- Create: `tests/e2e/test_golden_flow_manual.py`
- Modify: `tests/e2e/test_weekly_loop.py` (decorators on one test)

**Interfaces:** consumes Task 1 decorators and Task 2 selectors.

- [ ] **Step 1: Write the test**

```python
# tests/e2e/test_golden_flow_manual.py
"""Golden flow, track B: planning a week by hand on the iPad planner."""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from tests.e2e import _golden_ui as ui
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e


@golden_step("GF-B1", "GF-B2", "GF-B3")
@covers("/meal-planner", "/api/cooks")
def test_a_recipe_is_found_and_placed_by_tapping(live_server, page, page_errors):
    week, _ = unique_week(42)
    thursday = date.fromisocalendar(2099, 43, 4).isoformat()
    page.set_viewport_size(ui.IPAD_PORTRAIT)
    page.goto(live_server.url(f"{ui.PLANNER}?touch=1&week={week}"),
              wait_until="domcontentloaded")
    page.wait_for_selector(ui.GRID, timeout=15_000)

    # GF-B1: the library is searchable and shows what a meal costs in macros.
    page.fill(ui.LIBRARY_SEARCH, "garlic tofu")
    card = page.locator(ui.LIBRARY_CARD).first
    card.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in card.inner_text()
    assert card.locator(ui.LIBRARY_CARD_MACROS).inner_text().strip(), \
        "the library card shows no macros to choose by"

    # GF-B2: tap the recipe, then tap the slot.
    card.click()
    page.wait_for_selector(ui.ASSIGN_BAR_OPEN)
    page.locator(ui.cell("Thursday", "dinner")).click()

    # GF-B3: it lands on the plan, on screen and in the ledger.
    placed = page.locator(f'{ui.cell("Thursday", "dinner")} {ui.COOK_CARD}')
    placed.first.wait_for(timeout=10_000)
    assert "Creamy Garlic Tofu" in placed.first.inner_text()

    conn = sqlite3.connect(live_server.db)
    rows = conn.execute(
        "SELECT recipe, date, meal FROM cooks WHERE week = ?", (week,)).fetchall()
    conn.close()
    assert rows == [("Creamy Garlic Tofu", thursday, "dinner")]
    assert page_errors == [], f"planner raised: {page_errors}"
```

If the Task 2 walk found the library needs a control opened first in portrait touch mode, add that one click (using a constant added to `_golden_ui.py`) before the `page.fill`.

- [ ] **Step 2: Run**

Run: `.venv/bin/python -m pytest tests/e2e/test_golden_flow_manual.py -m e2e -v`
Expected: `1 passed`

- [ ] **Step 3: Tag the existing move test as GF-B4**

In `tests/e2e/test_weekly_loop.py`, add near the imports:

```python
from tests.e2e.coverage import covers, golden_step
```

and directly above `def test_a_cook_can_be_moved_to_another_slot_by_tapping`:

```python
@golden_step("GF-B4")
@covers("/meal-planner", "/api/cooks/<int:cook_id>")
```

Use the exact rule text from `grep -n '"/api/cooks/<' api_server.py`.

- [ ] **Step 4: Run both and commit**

Run: `.venv/bin/python -m pytest tests/e2e/test_golden_flow_manual.py "tests/e2e/test_weekly_loop.py::test_a_cook_can_be_moved_to_another_slot_by_tapping" -m e2e -q`
Expected: `2 passed`

```bash
git add tests/e2e/test_golden_flow_manual.py tests/e2e/test_weekly_loop.py
git commit -m "test: golden flow track B — plan a week by hand on the touch planner"
```

---

### Task 5: Golden flow, the tail (GF-T1..T5)

**Files:**
- Create: `tests/e2e/test_golden_flow_tail.py`
- Modify: `tests/e2e/test_weekly_loop.py` (decorators on one test)

- [ ] **Step 1: Write the tests**

```python
# tests/e2e/test_golden_flow_tail.py
"""Golden flow, the tail both tracks share: shop, cook, put away."""
from __future__ import annotations

import sqlite3

import pytest
import requests

from tests.e2e import _golden_ui as ui
from tests.e2e._weeks import unique_week
from tests.e2e.coverage import covers, golden_step

pytestmark = pytest.mark.e2e


def _plan(server, *, week, when, recipe, produced):
    resp = requests.post(
        server.url("/api/cooks"),
        json={"recipe": recipe, "week": week, "scale": 1.0, "servings_produced": produced,
              "date": when, "meal": "dinner", "initial_placement_count": 1},
        timeout=30)
    assert resp.status_code == 201, resp.text
    return resp.json()


@golden_step("GF-T1", "GF-T2")
@covers("/current/shopping-list", "/generate-shopping-list",
        "/api/shopping-list/saved/<week>/completion")
def test_the_shopping_list_is_made_and_ticked_from_its_page(live_server, page, page_errors):
    week, when = unique_week(43)
    _plan(live_server, week=week, when=when, recipe="Creamy Garlic Tofu", produced=2)

    page.goto(live_server.url(f"{ui.SHOPPING}?week={week}"), wait_until="domcontentloaded")
    page.locator(ui.SHOPPING_GENERATE).first.click()
    rows = page.locator(ui.SHOPPING_ROW)
    rows.first.wait_for(timeout=180_000)
    assert rows.count() > 0, "a planned week produced an empty shopping list"

    note = live_server.vault / "Shopping Lists" / f"{week}.md"
    assert note.exists() and "- [ ]" in note.read_text(encoding="utf-8")

    with page.expect_response(lambda r: r.url.endswith("/completion")) as ticked:
        rows.first.locator(ui.SHOPPING_TICK).check()
    assert ticked.value.ok, ticked.value.status
    assert "- [x]" in note.read_text(encoding="utf-8"), \
        "the tick showed on screen but never reached the note"
    assert page_errors == [], f"shopping list raised: {page_errors}"


@golden_step("GF-T3", "GF-T4")
@covers("/meal-planner", "/api/cooks/<int:cook_id>", "/api/placements")
def test_a_meal_is_marked_cooked_and_the_rest_frozen(live_server, page, page_errors):
    week, when = unique_week(44)
    cook = _plan(live_server, week=week, when=when, recipe="E2E Golden Cook", produced=4)

    page.on("dialog", lambda d: d.accept())
    page.goto(live_server.url(f"{ui.PLANNER}?week={week}"), wait_until="domcontentloaded")
    page.wait_for_selector(ui.COOK_CARD, timeout=15_000)

    page.locator(f"{ui.COOK_CARD} {ui.CARD_MENU}").first.click()
    page.get_by_role("button", name=ui.SHEET_COOKED).click()
    page.wait_for_timeout(2500)

    conn = sqlite3.connect(live_server.db)
    cooked_at = conn.execute(
        "SELECT cooked_at FROM cooks WHERE id = ?", (cook["id"],)).fetchone()[0]
    conn.close()
    assert cooked_at, "Mark cooked did not reach the ledger"

    page.locator(f"{ui.COOK_CARD} {ui.CARD_MENU}").first.click()
    page.get_by_role("button", name=ui.SHEET_FREEZE_REST).click()
    page.wait_for_timeout(2500)

    conn = sqlite3.connect(live_server.db)
    placed = dict(conn.execute(
        "SELECT destination, SUM(count) FROM placements WHERE cook_id = ?"
        " GROUP BY destination", (cook["id"],)).fetchall())
    conn.close()
    assert placed == {"slot": 1.0, "freezer": 3.0}, placed

    page.locator(ui.FREEZER_TAB).click()
    chip = page.locator(ui.FREEZER_CHIP).filter(has_text="E2E Golden Cook")
    assert chip.count() == 1, "the frozen servings are in the ledger but not on screen"
    assert page_errors == [], f"planner raised: {page_errors}"
```

`get_by_role(name=…)` matches a substring by default, so `"Freeze the rest"` finds `Freeze the rest ❄️ (3)`. Use the exact rule text for the three `covers` routes from `api_server.py`. If the Task 2 walk found a different order or precondition for the freeze action, follow the walk.

- [ ] **Step 2: Run**

Run: `.venv/bin/python -m pytest tests/e2e/test_golden_flow_tail.py -m e2e -v`
Expected: `2 passed`

- [ ] **Step 3: Tag the existing verdict test as GF-T5**

Directly above `def test_verdict_can_be_recorded_from_the_planner` in `tests/e2e/test_weekly_loop.py`:

```python
@golden_step("GF-T5")
@covers("/meal-planner", "/api/cooks/<int:cook_id>")
```

- [ ] **Step 4: Run the whole golden flow and commit**

Run: `.venv/bin/python -m pytest tests/e2e -m e2e -q -k "golden_flow or moved_to_another_slot_by_tapping or verdict_can_be_recorded"`
Expected: `7 passed`

```bash
git add tests/e2e/test_golden_flow_tail.py tests/e2e/test_weekly_loop.py
git commit -m "test: golden flow tail — shop, tick, cook, freeze, verdict"
```

---

### Task 6: The coverage guard

**Files:**
- Create: `tests/test_e2e_coverage_guard.py`, `tests/e2e/coverage_gaps.txt`, `tests/e2e/coverage_baseline.py`
- Modify: the 25 pre-existing `tests/e2e/test_*.py` (add `covers` decorators only)

**Interfaces:** consumes `collect_claims` (Task 1).

- [ ] **Step 1: Write the guard**

```python
# tests/test_e2e_coverage_guard.py
"""Every web route has an interface test, or is on a list that can only shrink.

Runs in the default suite and needs no browser: it reads what the browser tests
*claim* (tests/e2e/coverage.py) and compares that to the app's real routes and
to the step IDs in docs/GOLDEN-FLOW.md.

A new route fails here until a test in tests/e2e carries @covers("<its rule>").
It cannot be added to coverage_gaps.txt: that list is bounded by BASELINE_GAPS.
"""
import re
from pathlib import Path

import api_server
from tests.e2e.coverage import collect_claims
from tests.e2e.coverage_baseline import BASELINE_GAPS

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "tests" / "e2e"
GAPS_FILE = E2E / "coverage_gaps.txt"
#: Not behaviour a person or Claude reaches: a liveness probe and file serving.
EXEMPT = {"/health", "/images/<path:filename>"}


def _routes() -> set[str]:
    return {r.rule for r in api_server.app.url_map.iter_rules() if r.endpoint != "static"}


def _gaps() -> dict[str, str]:
    out = {}
    for line in GAPS_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        route, _, reason = line.partition("|")
        out[route.strip()] = reason.strip()
    return out


CLAIMS = collect_claims(E2E)


def test_every_route_is_tested_exempt_or_a_known_gap():
    missing = _routes() - set(CLAIMS.routes) - EXEMPT - set(_gaps())
    assert not missing, (
        "routes with no interface test. Add @covers(...) to a test in tests/e2e "
        f"that drives each one: {sorted(missing)}")


def test_the_gap_list_only_shrinks():
    added = set(_gaps()) - BASELINE_GAPS
    assert not added, f"new gaps are not allowed; write the test instead: {sorted(added)}"


def test_the_gap_list_has_no_stale_entries():
    gaps = set(_gaps())
    stale = (gaps & set(CLAIMS.routes)) | (gaps - _routes())
    assert not stale, f"remove from coverage_gaps.txt (now tested, or gone): {sorted(stale)}"


def test_every_gap_says_why():
    blank = [r for r, why in _gaps().items() if not why]
    assert not blank, f"gap entries need 'route | reason': {blank}"


def test_claims_name_real_routes():
    unknown = set(CLAIMS.routes) - _routes()
    assert not unknown, {r: CLAIMS.routes[r] for r in sorted(unknown)}


def test_golden_steps_and_tests_match_one_to_one():
    doc = (REPO / "docs" / "GOLDEN-FLOW.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"\bGF-[A-Z]\d+\b", doc))
    claimed = set(CLAIMS.steps)
    assert documented - claimed == set(), f"golden steps with no test: {sorted(documented - claimed)}"
    assert claimed - documented == set(), f"tests for steps not in the document: {sorted(claimed - documented)}"
```

Import `api_server` the same way `tests/test_home_links.py` does; if that file uses a fixture or path setup to import it, copy that.

- [ ] **Step 2: Create an empty baseline so the guard imports, run, see it fail**

```python
# tests/e2e/coverage_baseline.py
"""Frozen on 2026-12-11. Never add to this set."""
BASELINE_GAPS = frozenset()
```

```bash
: > tests/e2e/coverage_gaps.txt
.venv/bin/python -m pytest tests/test_e2e_coverage_guard.py -q
```

Expected: `test_every_route_is_tested_exempt_or_a_known_gap` FAILS listing most routes. `test_claims_name_real_routes` must PASS; if it fails, a `covers` string from Tasks 3–5 is wrong — fix it now.

- [ ] **Step 3: Tag the existing browser tests**

For each of the 25 pre-existing files in `tests/e2e/`: read each test, list every path it loads (`page.goto`, `live_server.url(...)`, `requests.<verb>`), and every `/api/...` path the page calls as the direct result of an action the test performs and then asserts on. Add `@covers("<rule>", ...)` above the test with the exact Flask rule text, adding `from tests.e2e.coverage import covers` to the file. Rules:

- Tag only what the test asserts on. A page merely passed through is not covered.
- A parametrised test over routes (e.g. `SURFACES` in `test_weekly_loop.py`) is tagged with each literal rule.
- Change nothing else in these files.

Worked example, `tests/e2e/test_weekly_loop.py`:

```python
@covers("/api/cooks", "/api/placements")
def test_logging_a_cook_records_yield_and_placements(live_server):
```

After each file: `.venv/bin/python -m pytest tests/test_e2e_coverage_guard.py::test_claims_name_real_routes -q` → `1 passed`.

- [ ] **Step 4: Generate the gap list and freeze the baseline**

```bash
.venv/bin/python - <<'EOF'
from pathlib import Path
import api_server
from tests.e2e.coverage import collect_claims
exempt = {"/health", "/images/<path:filename>"}
routes = {r.rule for r in api_server.app.url_map.iter_rules() if r.endpoint != "static"}
gaps = sorted(routes - set(collect_claims(Path("tests/e2e")).routes) - exempt)
Path("tests/e2e/coverage_gaps.txt").write_text(
    "# Routes with no interface test yet. One per line: route | reason.\n"
    "# This list may only shrink. Phase 3 burns it down.\n"
    + "".join(f"{g} | no interface test at baseline 2026-12-11\n" for g in gaps))
Path("tests/e2e/coverage_baseline.py").write_text(
    '"""Frozen on 2026-12-11. Never add to this set."""\n'
    "BASELINE_GAPS = frozenset({\n" + "".join(f"    {g!r},\n" for g in gaps) + "})\n")
print(len(routes), "routes;", len(gaps), "gaps")
EOF
.venv/bin/python -m pytest tests/test_e2e_coverage_guard.py -q
```

Expected: `6 passed`. Record the printed counts in the task report.

- [ ] **Step 5: Prove the guard bites**

Add to the end of `api_server.py`'s routes, temporarily:

```python
@app.route("/guard-probe")
def _guard_probe():
    return "x"
```

Run: `.venv/bin/python -m pytest tests/test_e2e_coverage_guard.py -q`
Expected: FAIL naming `/guard-probe`. Add `/guard-probe | probe` to `coverage_gaps.txt`, run again: FAIL in `test_the_gap_list_only_shrinks`. Then `git checkout api_server.py tests/e2e/coverage_gaps.txt` and confirm `6 passed`.

- [ ] **Step 6: Run both suites; nothing regressed against the Task 0 baseline**

```bash
.venv/bin/python -m pytest -q 2>&1 | tail -3
.venv/bin/python -m pytest tests/e2e -m e2e -q 2>&1 | tail -15
```

- [ ] **Step 7: Commit**

```bash
git add tests/test_e2e_coverage_guard.py tests/e2e/
git commit -m "test: guard that every route has an interface test or a shrinking, listed gap"
```

- [ ] **Step 8: STOP 3** — show the user the route and gap counts and `tests/e2e/coverage_gaps.txt`.

---

### Task 7: Deploy gate

**Files:**
- Modify: `scripts/deploy_api.py`, `tests/test_deploy_api.py`, `docs/OPERATIONS.md`, `CLAUDE.md`

**Interfaces:**
- Produces, in `scripts/deploy_api.py`: `DEFAULT_SHIP_CHECKS: Path`; `record_path(directory: Path, sha: str) -> Path`; `has_passed(directory: Path, sha: str) -> bool`; `class ShipCheckMissing(ValueError)`; `stage(source, sha, root, python, env_file, runner=run, ship_checks=None, skip_reason=None)`.

- [ ] **Step 1: Keep the existing tests honest — fixture writes a pass record**

In `tests/test_deploy_api.py`, inside the `deployment` fixture add `monkeypatch` to its arguments and, right after `sha = …` is computed:

```python
    checks = tmp_path / "ship-checks"
    checks.mkdir()
    monkeypatch.setattr(deploy, "DEFAULT_SHIP_CHECKS", checks)
    deploy.record_path(checks, sha).write_text(json.dumps({"sha": sha, "result": "passed"}))
```

- [ ] **Step 2: Write the failing gate tests** (append to `tests/test_deploy_api.py`)

```python
def test_staging_refuses_a_commit_with_no_passing_ship_check(deployment, tmp_path):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    empty = tmp_path / "no-checks"
    empty.mkdir()
    with pytest.raises(deploy.ShipCheckMissing):
        deploy.stage(source, sha, root, Path('/test/python'), config, runner, ship_checks=empty)
    assert not (root / 'releases' / sha).exists()


def test_a_record_for_another_commit_does_not_count(deployment, tmp_path):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    other = tmp_path / "other-checks"
    other.mkdir()
    deploy.record_path(other, "0" * 40).write_text(json.dumps({"sha": "0" * 40, "result": "passed"}))
    with pytest.raises(deploy.ShipCheckMissing):
        deploy.stage(source, sha, root, Path('/test/python'), config, runner, ship_checks=other)


def test_a_failed_record_does_not_count(deployment, tmp_path):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    bad = tmp_path / "bad-checks"
    bad.mkdir()
    deploy.record_path(bad, sha).write_text(json.dumps({"sha": sha, "result": "failed"}))
    with pytest.raises(deploy.ShipCheckMissing):
        deploy.stage(source, sha, root, Path('/test/python'), config, runner, ship_checks=bad)


def test_a_passing_ship_check_is_written_into_the_release(deployment):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    release = deploy.stage(source, sha, root, Path('/test/python'), config, runner)
    assert json.loads((release / 'release.json').read_text()) == {'sha': sha, 'ship_check': 'passed'}


def test_a_skip_needs_a_reason_and_the_reason_is_recorded(deployment, tmp_path):
    source, sha, config, root, agents, plist, old, state, runner = deployment
    empty = tmp_path / "no-checks"
    empty.mkdir()
    with pytest.raises(ValueError):
        deploy.stage(source, sha, root, Path('/test/python'), config, runner,
                     ship_checks=empty, skip_reason="   ")
    release = deploy.stage(source, sha, root, Path('/test/python'), config, runner,
                           ship_checks=empty, skip_reason="hotfix: planner down")
    assert json.loads((release / 'release.json').read_text())['ship_check'] == \
        'skipped: hotfix: planner down'
```

Run: `.venv/bin/python -m pytest tests/test_deploy_api.py -q`
Expected: errors, `module 'scripts.deploy_api' has no attribute 'DEFAULT_SHIP_CHECKS'`.

- [ ] **Step 3: Implement in `scripts/deploy_api.py`**

After `UNLOAD_WAIT_SECONDS = 0.2`:

```python
#: Where scripts/ship_check.py records a commit whose full suite passed.
DEFAULT_SHIP_CHECKS = Path.home() / 'Library/Application Support/KitchenOS API/ship-checks'


class ShipCheckMissing(ValueError):
    """The commit has no record of passing the unit and browser suites."""


def record_path(directory, sha):
    return Path(directory) / (sha + '.json')


def has_passed(directory, sha):
    try:
        record = json.loads(record_path(directory, sha).read_text())
    except (OSError, ValueError):
        return False
    return record.get('sha') == sha and record.get('result') == 'passed'
```

Change the `stage` signature and add the gate straight after the SHA format check:

```python
def stage(source, sha, root, python, env_file, runner=run, ship_checks=None, skip_reason=None):
    source, root, env_file = source.resolve(), root.resolve(), env_file.resolve()
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('use the exact reviewed 40-character commit SHA')
    if skip_reason is not None:
        if not skip_reason.strip():
            raise ValueError('skipping the ship check needs a written reason')
        ship_check = 'skipped: ' + skip_reason.strip()
    elif has_passed(ship_checks or DEFAULT_SHIP_CHECKS, sha):
        ship_check = 'passed'
    else:
        raise ShipCheckMissing('no passing ship check for this commit')
```

Replace the `release.json` line:

```python
        atomic(release / 'release.json', json.dumps({'sha': sha, 'ship_check': ship_check}).encode())
```

In `main()`, add the arguments after `--env-file`:

```python
    parser.add_argument('--ship-check-dir', type=Path, default=None)
    parser.add_argument('--skip-ship-check', metavar='REASON', default=None,
                        help='stage without a passing ship check; the reason is recorded in release.json')
```

pass them through:

```python
                stage(args.source, args.sha, args.runtime_root, args.python, args.env_file,
                      ship_checks=args.ship_check_dir, skip_reason=args.skip_ship_check)
```

and add, **above** the existing `except (OSError, ValueError, RuntimeError, KeyError):` (it must come first; `ShipCheckMissing` is a `ValueError`):

```python
    except ShipCheckMissing:
        print('FAIL: this commit has no passing ship check. Run scripts/ship_check.py on it, '
              'or pass --skip-ship-check "<reason>"')
        return 1
```

- [ ] **Step 4: Run**

Run: `.venv/bin/python -m pytest tests/test_deploy_api.py -q`
Expected: all pass (the pre-existing tests plus 5 new).

- [ ] **Step 5: Document**

In `docs/OPERATIONS.md`, under "Reviewed API releases for the shared gateway", add before the stage command:

```markdown
**Ship check first.** `stage` refuses a commit that has no passing ship check:

    .venv/bin/python scripts/ship_check.py

It runs the unit suite and the browser suite on the checked-out commit (the tree
must be clean) and records a pass for that exact SHA. In an emergency, stage with
`--skip-ship-check "<reason>"`; the reason is written into the release's
`release.json`.
```

In `CLAUDE.md`, add one bullet to the invariants list:

```markdown
- **Ship check gates deploys.** `scripts/deploy_api.py stage` needs a passing `scripts/ship_check.py` record for the exact SHA, or `--skip-ship-check "<reason>"`. Every route needs an interface test: a new route fails `tests/test_e2e_coverage_guard.py` until a test in `tests/e2e` carries `@covers("<rule>")`.
```

- [ ] **Step 6: Commit**

```bash
git add scripts/deploy_api.py tests/test_deploy_api.py docs/OPERATIONS.md CLAUDE.md
git commit -m "feat(deploy): stage refuses a commit with no passing ship check"
```

---

### Task 8: The ship check

**Files:**
- Create: `scripts/ship_check.py`
- Test: `tests/test_ship_check.py`

**Interfaces:**
- Consumes: `record_path`, `has_passed`, `DEFAULT_SHIP_CHECKS`, `run` from `scripts/deploy_api.py` (Task 7).
- Produces: `class ShipCheckFailed(RuntimeError)`; `ship_check(source: Path, directory: Path, python: Path, runner=run) -> Path` (the record written).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ship_check.py
"""The ship check records a pass only for a clean tree whose two suites pass."""
import json
import subprocess
from pathlib import Path

import pytest

from scripts import deploy_api as deploy
from scripts import ship_check as sc

SHA = "a" * 40


def make_runner(*, dirty="", unit=0, e2e=0, calls=None):
    def runner(args):
        if calls is not None:
            calls.append(args)
        if args[:1] == ["git"] and "rev-parse" in args:
            return subprocess.CompletedProcess(args, 0, SHA + "\n", "")
        if args[:1] == ["git"] and "status" in args:
            return subprocess.CompletedProcess(args, 0, dirty, "")
        code = e2e if "tests/e2e" in args else unit
        return subprocess.CompletedProcess(args, code, "", "")
    return runner


def test_a_clean_passing_commit_is_recorded(tmp_path):
    path = sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner())
    assert path == deploy.record_path(tmp_path, SHA)
    assert json.loads(path.read_text())["result"] == "passed"
    assert deploy.has_passed(tmp_path, SHA)


def test_both_suites_run_and_the_browser_suite_is_selected(tmp_path):
    calls = []
    sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(calls=calls))
    pytest_calls = [c for c in calls if "pytest" in c]
    assert len(pytest_calls) == 2
    assert pytest_calls[1][-4:] == ["tests/e2e", "-m", "e2e", "-q"]


def test_uncommitted_changes_are_refused(tmp_path):
    with pytest.raises(sc.ShipCheckFailed, match="uncommitted"):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(dirty=" M api_server.py\n"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("failing", [{"unit": 1}, {"e2e": 1}])
def test_a_failing_suite_leaves_no_record(tmp_path, failing):
    with pytest.raises(sc.ShipCheckFailed):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(**failing))
    assert not deploy.has_passed(tmp_path, SHA)


def test_a_failure_removes_an_older_pass_for_the_same_commit(tmp_path):
    sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner())
    with pytest.raises(sc.ShipCheckFailed):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(e2e=1))
    assert not deploy.has_passed(tmp_path, SHA)
```

Run: `.venv/bin/python -m pytest tests/test_ship_check.py -q`
Expected: FAIL, `cannot import name 'ship_check' from 'scripts'`.

- [ ] **Step 2: Implement**

```python
#!/usr/bin/env python3
"""Run the unit suite and the browser suite on HEAD; record a pass for that SHA.

`scripts/deploy_api.py stage` refuses a commit with no such record. Suite output
goes to the terminal; the record holds only the SHA, the result and the time.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

try:
    from scripts.deploy_api import DEFAULT_SHIP_CHECKS, record_path
except ImportError:  # run as `python scripts/ship_check.py`
    from deploy_api import DEFAULT_SHIP_CHECKS, record_path


class ShipCheckFailed(RuntimeError):
    pass


def run(args):
    """Like deploy_api.run, but the suites print as they go."""
    args = [str(a) for a in args]
    if args[0] == 'git':
        return subprocess.run(args, capture_output=True, text=True)
    return subprocess.run(args)


def ship_check(source, directory, python, runner=run):
    def git(*rest):
        result = runner(['git', '-C', str(source), *rest])
        if result.returncode:
            raise ShipCheckFailed('git failed in ' + str(source))
        return result.stdout

    sha = git('rev-parse', 'HEAD').strip()
    if git('status', '--porcelain').strip():
        raise ShipCheckFailed('uncommitted changes: the record would not describe this commit')
    record = record_path(directory, sha)
    record.unlink(missing_ok=True)
    suites = (('unit', [str(python), '-m', 'pytest', '-q']),
              ('browser', [str(python), '-m', 'pytest', 'tests/e2e', '-m', 'e2e', '-q']))
    for name, command in suites:
        if runner(command).returncode:
            raise ShipCheckFailed(name + ' suite failed')
    Path(directory).mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({'sha': sha, 'result': 'passed',
                                  'passed_at': time.strftime('%Y-%m-%dT%H:%M:%S')}))
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--dir', type=Path, default=DEFAULT_SHIP_CHECKS)
    args = parser.parse_args()
    import os
    os.chdir(args.source)
    try:
        record = ship_check(args.source, args.dir, Path(sys.executable))
    except ShipCheckFailed as failure:
        print('FAIL: ship check: ' + str(failure))
        return 1
    print('PASS: ship check recorded at ' + str(record))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
```

Move `import os` to the top with the other imports. The suites must run with `source` as the working directory; `main` does that with `os.chdir`.

- [ ] **Step 3: Run**

Run: `.venv/bin/python -m pytest tests/test_ship_check.py tests/test_deploy_api.py -q`
Expected: all pass.

- [ ] **Step 4: Commit**

```bash
git add scripts/ship_check.py tests/test_ship_check.py
git commit -m "feat: ship check runs both suites and records a pass for the commit"
```

---

### Task 9: Prove it end to end

**Files:** none changed unless something fails.

- [ ] **Step 1: Run the real ship check into a trial directory**

```bash
git status --porcelain   # must print nothing
.venv/bin/python scripts/ship_check.py --dir "$TMPDIR/ship-checks-trial"
```

Expected: `PASS: ship check recorded at …/<sha>.json`. If a pre-existing failure from the Task 0 baseline makes this FAIL, do not weaken the gate: report the failing tests and stop.

- [ ] **Step 2: Check the gate reads that record**

```bash
.venv/bin/python -c "
from pathlib import Path; import os, subprocess
from scripts import deploy_api as d
sha = subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()
print(d.has_passed(Path(os.environ['TMPDIR'])/'ship-checks-trial', sha), d.has_passed(d.DEFAULT_SHIP_CHECKS, '0'*40))"
```

Expected: `True False`

- [ ] **Step 3: Check the spec's "Done means" list**, one line each in the report, with the command that shows it:

- every GF step has a passing test (`test_golden_steps_and_tests_match_one_to_one`, and the 7 golden tests pass)
- a new untested route fails the default suite (Task 6 Step 5)
- `stage` refuses an unchecked SHA (Task 7 tests)
- nothing pushed, merged or deployed (`git status -sb`, `git log origin/main..HEAD --oneline`)

- [ ] **Step 4: STOP 4** — report to the user: commits on the branch, both suite results, route and gap counts. Ask whether to push and open a PR. Do not push without a yes. Merging and deploying are separate, later yeses.

---

## What comes next (not in this plan)

- **Track R — rolling "next 7 days" window**, default on planner and shopping list. Own spec. Each slice ships with `assert_same_window(...)` browser tests.
- **Track T — targets wherever a plan is shown.** Own spec. One server-side source for day totals and targets.
- **Phase 2 — native Mac/iPhone app.** Own spec.
- **Phase 3 — burn down `coverage_gaps.txt`** to empty, a few routes per plan.
