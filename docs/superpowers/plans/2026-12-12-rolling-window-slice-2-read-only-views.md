# Rolling window slice 2 — read-only views — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plan-week status (and `/nutrition`), the meal calendar, `/current/meal-plan`, the prep list and the connector's `get_meal_plan` can each show today + 6 days, as an option, and each proves the window rule in a browser test.

**Architecture:** One read model, `lib/window_view.py`, turns a start date into seven JSON-safe day records by reusing `print_week.build_window_packet` (which already merges the one or two overlapping ISO weeks, each by its own model). One new read endpoint, `GET /api/window`, serves it. Every surface in this slice reads that model or that endpoint; none re-implements the merge. Storage and every existing `?week=` behaviour are untouched.

**Tech stack:** Flask (`api_server.py`), pytest, Playwright (`tests/e2e`), the MCP tool module `mcp_server.py` + `lib/mcp_tools.py`.

Spec: `docs/superpowers/specs/2026-12-11-rolling-window-design.md` ("Read-only views", slice 2).

## Global Constraints

- **Window mode is opt-in in this slice.** A page shows the window only when the request has `?start=`. With no `start`, every page and tool behaves exactly as it does today (defaults flip in slice 5). `/print/week` keeps its own rule (no params = today).
- **`?start=` accepts `YYYY-MM-DD` or the literal `today`.** `today` is resolved on the server by `lib.today.today()`. Anything else is a 400. `?week=` wins nothing: a request with both `start` and `week` is a 400.
- **One clock.** Window code calls `lib.today.today()`, never `date.today()`. No page may read the browser clock to decide the window; the server renders the start date and today's date into the page.
- **The window is always seven days.** Storage stays keyed by ISO week. A week id is a key and never appears as visible text; labels come from `print_week.format_window_label`.
- **No render may wait on an LLM.** Prep in window mode uses `task_extractor.extract_tasks(week)` without `force` only.
- **Writes go to the owning week.** A prep task's done flag is POSTed to `/api/tasks/<week>/<task_id>/done` with the week that owns the task's date. Task ids repeat across weeks, so a row is identified by (week, task id).
- **Read pages do not write.** Window mode adds no write that the week view lacks, and drops the week view's `generate-shopping-list` buttons and the prep "send to Reminders" button (those are slices 3 and 6).
- Every new route gets `@covers("<rule>")` on a browser test; `tests/e2e/coverage_gaps.txt` may only shrink.
- Browser tests of a window use the `window_server` fixture and `assert_same_window` (`tests/e2e/_window.py`), with `in_data` read from storage, not from the API under test. A test must assert the window is non-empty, never only that a page rendered.
- Never touch port 5001, the live vault or the live DB. Never `pkill -f kitchenos-api`; stop a scratch server by its own PID.
- Commit trailer: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Nothing is pushed.

## Facts the tasks rely on (verified on `4ccf237`)

- `lib/print_week.py`: `window_dates(start, length=7)`, `format_window_label(dates)`, `build_window_packet(start, vault_path, recipes_dir, *, length=7, pantry=None, include_tasks=False, include_recipes=True)` — raises `FileNotFoundError` when no plan covers the window; returns keys `week, week_label, source, targets, days, shopping, shopping_by_location, do_ahead, tasks_available, warnings, recipes`.
- `api_server._print_window_start()` (about line 1108) parses `?start=`.
- `lib/plan_week.py`: `render_plan_center_html(week, packet, targets, base, prev_week, next_week)`, `shift_week`, `default_week`, `current_week`.
- `/meal-calendar` serves `templates/meal_calendar.html` unchanged; its inline JS uses `new Date()` and fetches `/api/week-board/<week>`, which is **ledger-only** (a markdown-owned week renders empty).
- `/current/meal-plan` → `_current_week` + `_render_note_page('Meal Plans', week, ...)` → `note_view.render(content, week=week)`.
- `/prep` → `kitchen_today.prep_tasks()` → `task_extractor.extract_tasks(week)`; tasks carry a day **name**; `_stable_task_id` omits the week; the done write is `POST /api/tasks/<week>/<task_id>/done`; `templates/prep.html` has `const WEEK = '<!--WEEK-->'`.
- Connector: `mcp_server.get_meal_plan(week=None)` → `lib/mcp_tools.get_meal_plan(week)` → `GET /api/meal-plan/<week>`; `_week()` in `mcp_server.py` uses `date.today()` in the MCP process. E2E driver: `tests/e2e/_connector.py` `run_tools`.
- `window_server` (`tests/e2e/conftest.py`): `WINDOW_TODAY = "2026-12-11"`, `WINDOW_FACTS`; W50 is ledger-owned, W51 markdown-owned. Posting the W50 cooks starts a background prep precompute and writes a W50 markdown mirror.

---

### Task 0: Baseline

**Files:** none changed.

- [ ] Worktree `~/Dev/KitchenOS/.worktrees/rolling-views`, branch `feat/rolling-views`, from `4ccf237`. Tree clean.
- [ ] Run `.venv/bin/python -m pytest -q 2>&1 | tail -3`. Record the counts in `.superpowers/sdd/progress.md`. Expected: 6181 passed, 0 failed.

### Task 1: The window read model and `GET /api/window`

**Files:**
- Create: `lib/window_view.py`, `tests/test_window_view.py`
- Modify: `api_server.py` (new route; `_print_window_start` delegates to `parse_start`), `tests/test_api_endpoints.py`, `tests/e2e/test_window_print.py` or a new `tests/e2e/test_window_api.py`, `docs/API.md`

**Interfaces — Produces:**

```python
# lib/window_view.py
def parse_start(raw: str | None) -> date:
    """'YYYY-MM-DD' or 'today' -> date. None/'' -> today(). ValueError on anything
    else, and when start + 6 days overflows."""

def window_payload(start: date, vault_path: Path, recipes_dir: Path) -> dict:
    """Seven days from `start`, JSON-safe. Never raises FileNotFoundError."""
```

`window_payload` returns:

```python
{
  "start": "2026-12-11",
  "today": "2026-12-11",            # lib.today.today().isoformat()
  "label": "Dec 11 - 17, 2026",     # format_window_label
  "dates": [seven ISO strings],
  "planned": True,                  # False when no plan covers the window
  "week_sources": {"2026-W50": "ledger", "2026-W51": "links"},
  "targets": {...},                 # as the packet gives them
  "days": [                         # exactly seven, in order
    {"date": "2026-12-11", "day": "Friday", "week": "2026-W50",
     "meals": [{"meal": "dinner", "name": "Window Chili", "servings": 2, ...}],
     "totals": {...} or None}
  ],
  "warnings": [...]
}
```

- Build it from `build_window_packet(start, vault_path, recipes_dir, include_tasks=False, include_recipes=False)`. Read the packet's real day shape first and map it; do not invent macro maths. `week` on each day is the ISO week id of that date (`%G-W%V`), for callers that must address a write.
- If `week_sources` is not exposed by the packet today, add it to the packet in `print_week._assemble` / `build_window_packet` rather than calling the shopping generator twice.
- No plan in the window: `planned: False`, seven days with empty `meals`, no exception.
- `GET /api/window?start=` (`@require_token`): `parse_start(request.args.get('start'))`; 400 JSON `{"error": ...}` on `ValueError`; else `jsonify(window_payload(...))`. No `start` = today.
- `_print_window_start` in `api_server.py` becomes a thin call to `parse_start` (so `/print/week?start=today` now works too); its existing tests must still pass unchanged.

**Steps (TDD, one commit at the end):**

- [ ] Write `tests/test_window_view.py` first. Cases: `parse_start` for an ISO date, `'today'` under `KITCHENOS_TODAY`, `None`, `'tomorrow'` (ValueError), `'9999-12-31'` (ValueError); `window_payload` on a temp vault with a ledger week + a markdown week (copy the fixture approach of `TestRollingWindowPacket` in `tests/test_print_week.py`): seven days in order, the in-window meals on the right dates, out-of-window meals absent, `week` correct on both sides of the week boundary, `planned False` with seven empty days when nothing is planned, payload survives `json.dumps`.
- [ ] Run them; they fail on import.
- [ ] Implement; run until green.
- [ ] Add route tests to `tests/test_api_endpoints.py`: 200 with seven days, default start follows `KITCHENOS_TODAY`, `start=today`, bad start 400, unplanned window 200 with `planned` false.
- [ ] Add a browser-suite test on `window_server` carrying `@covers("/api/window")`: fetch `/api/window?start=today`, build `on_screen` from the payload's `days[].date`, `in_data` with the existing `_saved_dates_in_window` helper, `derived` from the dates of days that have meals, call `assert_same_window`, and assert Window Chili is on 2026-12-12, Window Tacos on 2026-12-15, Past Stew and Later Curry absent.
- [ ] Add the row to `docs/API.md`.
- [ ] Run `tests/test_window_view.py tests/test_api_endpoints.py tests/test_print_week.py tests/test_e2e_coverage_guard.py` and the new e2e test. Commit: `feat(window): one read model and GET /api/window`.

### Task 2: Plan-week status and `/nutrition`

**Files:**
- Modify: `api_server.py` (`plan_week_page`, `nutrition_page`), `lib/plan_week.py`, `templates/plan_week.html` only if needed, `tests/test_plan_week.py`, `tests/test_api_endpoints.py`, `tests/test_home_links.py`
- Create: `tests/e2e/test_window_views.py`

**Behaviour:**
- `/plan-week?start=<date|today>`: `parse_start`; build the packet with `build_window_packet` (`FileNotFoundError` → `packet=None`, the existing empty state); render the same centre with the window label as the heading, one status row per window date carrying `data-date="YYYY-MM-DD"`, arrows that move seven days (`?start=` ± 7 days), a "Today" link (`?start=today`) and a "Whole week" link to `/plan-week?week=<ISO week of start>`. The print link becomes `/print/week?start=<start>`.
- `/plan-week?week=` gains one link, "Next 7 days" → `/plan-week?start=today`. Nothing else about it changes, including the no-parameter default.
- `start` and `week` together → 400.
- `/nutrition?start=…` redirects to `/plan-week?start=…` (validated with `parse_start`; junk is dropped as today's junk week is). `/nutrition` with no `start` is unchanged.
- Extend `render_plan_center_html` with keyword-only arguments rather than copying it (for example `label=None, nav=None, print_href=None`); the week path passes nothing new and renders byte-for-byte as before — assert that in a unit test by comparing against the current output for a fixture packet.

**Steps:**
- [ ] Unit tests first (`tests/test_plan_week.py`, `tests/test_api_endpoints.py`, `tests/test_home_links.py`): window render has seven `data-date` rows in order, label, ±7-day arrows, both cross links; week render unchanged; 400 on both params and on a bad start; unplanned window is the empty state, not 404; `/nutrition?start=2026-12-11` → 302 to `/plan-week?start=2026-12-11`.
- [ ] Implement until green.
- [ ] Browser test in `tests/e2e/test_window_views.py` on `window_server`, `@covers("/plan-week", "/nutrition")`: open `/nutrition?start=today`, land on plan-week, `on_screen` from `[data-date]`, `in_data` from storage, `derived` = dates whose row shows a planned meal/protein figure; `assert_same_window`; no week id (`/\d{4}-W\d{2}/`) in the page's visible text; `page_errors == []`. Remove `/nutrition` from `coverage_gaps.txt`.
- [ ] Commit: `feat(window): plan-week status and /nutrition show the next 7 days`.

### Task 3: Meal calendar

**Files:**
- Modify: `api_server.py` (`meal_calendar_page`), `templates/meal_calendar.html`, `tests/test_api_endpoints.py`
- Modify: `tests/e2e/test_window_views.py`

**Behaviour:**
- `/meal-calendar?start=<date|today>`: the server validates with `parse_start` and renders the resolved start and today's date into the page (a `<script>` JSON blob or data attributes on `<body>`; follow how other templates receive server values). In window mode the page's JS fetches `/api/window?start=<start>` and renders seven `article.day[data-date]` cards from `days[]`, in window order, marking today from the server's `today`. It must not call `new Date()` to choose or label the window.
- Arrows move seven days; "Today" → `?start=today`; "Whole week" → `?week=<ISO week of start>`; the week view gains "Next 7 days" → `?start=today`. The edit link in window mode goes to `/meal-planner?week=<week of the day>`.
- Days from a markdown-owned week show their meals (the payload has them). This is a visible improvement over the week view, which is ledger-only; leave the week view as it is.
- `?week=` and no-parameter behaviour are unchanged, including their use of the browser clock.
- `start` and `week` together → 400; bad start → 400.

**Steps:**
- [ ] Route tests first: 200 with the start and today present in the HTML under a pinned clock; 400s.
- [ ] Implement.
- [ ] Browser test on `window_server`, `@covers("/meal-calendar")`: open `?start=today`; `on_screen` from `article.day[data-date]`; map each meal name to its card's date and assert Window Chili on 2026-12-12 and Window Tacos on 2026-12-15 (a markdown-week meal), Past Stew and Later Curry absent; `in_data` from storage; `derived` from the dates of cards that show a meal; `assert_same_window`. Second test: pin proves the page ignores the browser clock — run the page with Playwright's clock set to a different day (`page.clock.set_fixed_time` or `context` equivalent) and assert the same seven dates.
- [ ] Commit: `feat(window): meal calendar shows the next 7 days from the server's date`.

### Task 4: `/current/meal-plan`

**Files:**
- Modify: `api_server.py` (`current_meal_plan_page`), `lib/window_view.py` (a small markdown renderer), `tests/test_window_view.py`, `tests/test_api_endpoints.py`, `tests/e2e/test_window_views.py`

**Behaviour:**
- `/current/meal-plan?start=<date|today>` renders the window through the existing note page chrome. Add `window_markdown(payload) -> str` to `lib/window_view.py`: one `## <Weekday> <Mon D>` heading per date in window order, then one line per meal (`**Dinner:** [[Recipe]]`-style, matching what the weekly note uses so `note_view.render` links recipes the same way), and `_Nothing planned_` for an empty day. No `kitchenos://` action buttons, no week id text.
- Each rendered day must be locatable by date in the HTML. If `note_view.render` cannot carry a `data-date`, wrap the note body for window mode in the route (for example render each day separately inside `<section data-date="…">`); do not change `note_view.render`'s output for existing callers.
- Sub-label is the window label. Cross links as in Task 2 ("Whole week" / "Next 7 days", ±7 days, Today).
- `_current_week` switches to `lib.today.today()` (same result when unpinned).
- No `start` → unchanged. Both params → 400.

**Steps:**
- [ ] Unit tests for `window_markdown` (order, empty day, no action links, no week id) and route tests (200, 400s, unchanged week page).
- [ ] Implement.
- [ ] Browser test on `window_server`, `@covers("/current/meal-plan")`: `on_screen` from `[data-date]`, recipe-to-date mapping as in Task 3, `assert_same_window`, and assert there is no button that POSTs `/generate-shopping-list`.
- [ ] Commit: `feat(window): current meal plan page shows the next 7 days`.

### Task 5: Prep list

**Files:**
- Modify: `lib/kitchen_today.py`, `api_server.py` (`prep_page`), `templates/prep.html`, `lib/print_week.py` (stale hint copy), `tests/test_kitchen_today.py`, `tests/test_api_endpoints.py`, `tests/e2e/conftest.py` (fixture recipes need steps that yield tasks), `tests/e2e/test_window_views.py`

**Interfaces — Produces:**

```python
# lib/kitchen_today.py
def prep_tasks_for_window(start: date) -> dict:
    """{"start", "label", "dates", "today": [task...], "ahead": [task...],
        "missing_weeks": [week ids with a plan but no tasks sidecar]}
    Every task gains "week" (owning ISO week id) and "date" (ISO)."""
```

**Behaviour:**
- For each ISO week the window overlaps: `task_extractor.extract_tasks(week)` **without force** (cached sidecar, or the unpersisted heuristic — never an LLM in the request). Map each task's day name to a date inside that week; keep tasks whose date is in the window. `today` = tasks dated `start`; `ahead` = tasks on later window dates that `can_do_ahead`, ordered by date. Past weekdays never appear.
- A week is in `missing_weeks` when it has planned meals in the window but `task_extractor.load_cached_tasks(week)` is `None`. The page then shows the existing "tasks not built yet" hint, reworded to point at `/prep` (and fix the stale "planner's Today's Prep panel" copy in `print_week.render_packet_html` the same way).
- `/prep?start=<date|today>` renders with `render_prep_html` extended so each row carries `data-task-id`, `data-week` and `data-date`. In window mode the tick handler POSTs to `/api/tasks/${row.dataset.week}/${row.dataset.taskId}/done`. The week view keeps using its `WEEK` constant (or the same per-row attribute, if every row has it — then assert the week view's requests are unchanged).
- Window mode hides the "send to Reminders" control. Cross links as in Task 2.
- No `start` → unchanged.

**Steps:**
- [ ] Unit tests first (`tests/test_kitchen_today.py`), patching `task_extractor.extract_tasks` / `load_cached_tasks`: two weeks merged; the same task id in both weeks stays two rows with different `week`; a past weekday of the first week is excluded; a task after the window in the second week is excluded; `missing_weeks`; `extract_tasks` is never called with `force=True`.
- [ ] Implement `prep_tasks_for_window`, the renderer attributes, the route, the template.
- [ ] Give the four `window_server` recipes instructions that the heuristic extractor turns into at least one task each (check what `task_extractor`'s heuristic needs). Keep `WINDOW_FACTS` as the single truth table. The fixture must wait until the W50 background precompute has finished (poll `GET /api/tasks/2026-W50/saved` or the sidecar file, with a timeout) before yielding, so tests do not race it.
- [ ] Browser tests on `window_server`, `@covers("/prep", "/api/tasks/<week>/<task_id>/done")`:
  1. open `/prep?start=today`; every row's `data-date` is inside the window; rows exist for Window Chili (2026-12-12, week 2026-W50) and Window Tacos (2026-12-15, week 2026-W51); none for Past Stew or Later Curry; `assert_same_window` with `on_screen = window_dates(start)` checked against the page's rendered date headings if it has them, otherwise against the payload the page was given, `in_data` from storage, `derived` = the rows' dates.
  2. tick the Window Tacos row; the request goes to `/api/tasks/2026-W51/…/done` (capture with `page.expect_request`); reload; it is still ticked; the W50 sidecar is unchanged.
- [ ] Commit: `feat(window): prep list shows the next 7 days and ticks the owning week`.

### Task 6: Connector `get_meal_plan`

**Files:**
- Modify: `mcp_server.py`, `lib/mcp_tools.py`, `tests/test_mcp_tools.py`, `tests/e2e/_connector.py` only if the driver cannot target `window_server`, `tests/e2e/test_window_views.py` (or `test_golden_flow_claude.py`'s neighbour)

**Behaviour:**
- `get_meal_plan(week: str = None, start: str = None)`. `start` is `YYYY-MM-DD` or `today`. With `start`: `lib/mcp_tools.get_meal_window(start)` → `GET {API_BASE}/api/window?start=<start>` and return the payload. The MCP process never computes the date itself; `today` is passed through for the API's clock to resolve. With `week`, or with neither: unchanged. Both given: return the tool's usual error shape without calling the API.
- Update the tool's docstring/description so Claude knows: `start="today"` gives today plus six days; `week` gives a whole ISO week.

**Steps:**
- [ ] Unit tests first in `tests/test_mcp_tools.py` (mock `requests.get`): `start` hits `/api/window` with the param; `week` still hits `/api/meal-plan/<week>`; both → error, no request; API 400 is surfaced as an error.
- [ ] Implement.
- [ ] Browser-suite test using the connector driver against `window_server`, `@covers("/api/window")` is already claimed, so claim nothing new: call `("get_meal_plan", {"start": "today"})`; assert seven dates equal `window_dates(WINDOW_TODAY)`, Window Chili and Window Tacos on their dates, Past Stew and Later Curry absent; `assert_same_window`.
- [ ] Commit: `feat(connector): get_meal_plan can return the next 7 days`.

### Task 7: Docs and trial ship check

**Files:** `docs/API.md`, `CLAUDE.md`, `docs/OPERATIONS.md` if it lists these pages' parameters.

- [ ] `docs/API.md`: `?start=` on `/plan-week`, `/nutrition`, `/meal-calendar`, `/current/meal-plan`, `/prep`; `/api/window`; the `get_meal_plan` `start` argument.
- [ ] `CLAUDE.md` invariant "One clock for windows": add that window pages read `lib/window_view.window_payload` / `/api/window` and never merge weeks themselves, and that prep rows are keyed by (week, task id).
- [ ] Full unit suite, then `.venv/bin/python scripts/ship_check.py --dir "$TMPDIR/ship-checks-rolling-views"` (trial only). Record results in the ledger.
- [ ] Commit: `docs: window mode on the read-only views`.

**STOP.** Report to the user: what each page does with `?start=today`, test counts, review findings, anything left over. Nothing is pushed, merged or deployed without their say-so.

## Not in this slice

- Any default changing (slice 5). The planner and the shopping list (slices 3–4). Reminders (slice 6).
- `/api/nutrition/<week>`, `/api/tasks/<week>`, `/calendar.ics`, `/refresh-nutrition`: the first two are used only by the native app (phase 2); the feed is full-history; the last is a week-keyed write.
- Unifying the two macro implementations, or making the weekly meal calendar read markdown weeks.
- The other `date.today()` calls in `api_server.py` (`/`, `/recent`, `/api/command`, `/add-to-meal-plan`, `/api/prep/reminders`): not window maths.
