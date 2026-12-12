# End-to-end coverage and the golden flow (Design Spec)

**Status:** Draft for review · **Date:** 2026-12-11 · **Branch:** `docs/e2e-coverage-design`

## Goal

Every feature KitchenOS has, and every feature it gains, is proven by a test that uses the
real interface and then checks both what the screen shows and what was saved. One document,
the golden flow, describes the main journey from an empty week to a planned, shopped and
cooked one, and stays true because tests are tied to its steps.

## Decisions the user made (2026-12-11)

- **Tiered, not literal.** The golden flow is tested deeply. Every other feature gets at
  least one shallow interface test. Edge cases stay in the unit suite. A guard, not
  discipline, is what makes "future" features comply.
- **"The AI" means Claude chat through the KitchenOS connector.** The built-in AI (the
  command bar and suggest-a-meal) has never been used; it is not part of the golden flow
  and gets shallow coverage only.
- **The full browser suite is forced before every ship**, not on every push.
- **The native Mac and iPhone app is phase 2**, after the web foundation.
- **Targets are shown wherever a plan is shown** (track T). The other three consistency
  candidates stay parked.
- **The rolling window is the default** on the planner and the shopping list, with the
  ISO-week picker kept as the option. The golden flow is worded from the window.

## Where things stand (measured at `de8f510`)

- 32 page routes and about 90 `/api/*` routes in `api_server.py`.
- `tests/e2e/` holds 25 Playwright files. They visit about 10 of the 32 pages;
  `/meal-planner` accounts for most visits.
- `tests/e2e/test_weekly_loop.py` already walks plan → cook → place servings → shop, and
  asserts on outcomes (ledger rows, vault files), not on HTTP 200.
- The harness (`tests/e2e/conftest.py`) runs `api_server.py` as a subprocess against a
  scratch vault and database, with `KITCHENOS_NO_LLM=1`.
- `pytest.ini` deselects `e2e` by default. There is no CI and no git hook, so nothing runs
  the browser suite unless someone types the command.
- The native app (`KitchenOSSiri`) has 14 sidebar screens and no UI test target.
  `KitchenOSKit` has unit tests only.

## Phases

| Phase | Delivers | Own plan |
|-------|----------|----------|
| 1. Web foundation | Golden flow document, golden tests, coverage guard, ship gate | Yes (this spec) |
| 2. Native app | UI test target, native golden flow track, native screen guard, native ship gate | Yes, written after phase 1 lands |
| 3. Gap burn-down | The gap list emptied, one feature area per round | One short plan per round |
| R. Rolling window | "Next 7 days" (today + 6) on every weekly surface, each slice landing with its interface test | Own spec, then one plan per slice |
| T. Targets everywhere | Day totals against macro targets wherever a plan is shown, from one shared source | Own short spec, then one plan |

Phase 3 rounds can start as soon as phase 1 lands and can interleave with phase 2.
Track R starts after phase 1, so the guard and ship gate apply to every slice of it.
Track T follows track R's first slices, because "a day's totals" must be computed over
the same dates the window shows.

## Phase 1: web foundation

### Units

| Unit | Does | Depends on |
|------|------|------------|
| `docs/GOLDEN-FLOW.md` | The journey as numbered steps (`GF-1`…). Each step: what the user does, what the screen shows, what is saved | — |
| `tests/e2e/coverage.py` | `covers(...)` and `golden_step(...)` decorators that record a test's claims; `collect_claims()` reads them from the test files without running them | — |
| `tests/e2e/test_golden_flow_manual.py` | Browser walk of the by-hand track and the shared tail | live server fixture |
| `tests/e2e/test_golden_flow_claude.py` | Scripted connector-tool sequence for the Claude track, then browser checks | live server fixture, `mcp_server` tool functions |
| `tests/e2e/coverage_gaps.txt` | Routes with no interface test yet, one per line with a reason | — |
| `tests/test_e2e_coverage_guard.py` | Fast guard, runs in the default suite | Flask `url_map`, `collect_claims()`, the gap file, `GOLDEN-FLOW.md` |
| `scripts/ship_check.py` | Runs the unit suite and the full browser suite; writes a pass record for the commit | pytest |
| `scripts/deploy_api.py` (`stage`) | Refuses a commit with no pass record | the pass record |

### Golden flow document

Starting state: an empty week, no meals chosen, macro targets and the cooking schedule
already set.

Two tracks reach a planned week, then share a tail:

- **Track A, with Claude chat.** Claude reads targets and schedule, searches recipes,
  proposes meals, adds the agreed ones to the planner.
- **Track B, by hand.** The user opens the planner, browses the library against the day
  totals, and places meals.
- **Shared tail.** Shopping list builds from the plan → items ticked off → a meal is
  cooked → servings are placed → the verdict is recorded.

Each step carries a stable ID. IDs are never reused; a removed step's ID is retired.
A first draft sits beside this spec at `docs/GOLDEN-FLOW.md`; its screen details are
confirmed by walking the real pages as the first implementation task.

### Golden tests

- **Track B and the tail** are driven through the browser. After each step the test checks
  the screen (the meal is visible in its slot, the totals moved) and the stored data (the
  ledger row, the week's Markdown, the shopping list file).
- **Track A does not call Claude.** The test calls the same tool functions the connector
  exposes (`get_nutrition_targets`, `get_schedule`, `search_recipes`, `add_meal_to_plan`,
  `generate_shopping_list`, …) in a fixed order with fixed arguments, pointed at the test
  server. It then opens the planner and shopping pages in the browser and checks screen
  and data exactly as track B does. This proves the connector's writes produce a correct
  interface, which is the part that can break; what Claude chooses to say cannot be
  tested repeatably and is not.
- If the tool functions cannot be pointed at the test server today (the address is fixed
  at `localhost:5001`), making that address configurable by environment variable is in
  scope.
- Every golden test is decorated `golden_step("GF-n")`. Existing tests in
  `test_weekly_loop.py` that already prove a step get the decorator instead of a
  duplicate test.

### Coverage guard

`tests/test_e2e_coverage_guard.py` runs in the default (fast) suite. It needs no server
and no browser. It fails when:

1. A route in the app's `url_map` is neither claimed by a `covers(...)` decorator nor
   listed in `coverage_gaps.txt` nor on the short exempt list (`/health`, static files,
   `/images/...`), each exemption with a reason in the guard file.
2. `coverage_gaps.txt` contains a route that did not exist at the baseline. The baseline
   is frozen in the guard as the set of gaps on the day phase 1 lands, so the file can
   only shrink. A new route can never be parked there.
3. `coverage_gaps.txt` lists a route that is now claimed (stale entry) or no longer exists.
4. A `GF-n` step in `GOLDEN-FLOW.md` has no `golden_step` test, or a test names a step
   the document does not have.
5. A `covers(...)` claim names a route the app does not have.

Claims are read from the test files' source, not by importing a live server, so the guard
stays fast.

**What a claim means.** `covers("/current/shopping-list")` on a test is a promise that the test
loads that page in a browser, performs its main action, and checks the saved result. For
an `/api/*` route the promise is that the test triggers it through the interface, or, for
routes only the connector or native app call, through that caller. The guard checks that
claims exist; review checks that they are honest. This limit is accepted: a guard that
verified honesty would have to run the browser suite, which belongs to the ship gate.

### Ship gate

- `scripts/ship_check.py` runs `pytest` (unit, includes the guard) then
  `pytest tests/e2e -m e2e`. If both pass and the working tree is clean, it writes
  `<runtime>/ship-checks/<full sha>.json` with the commit, time and test counts.
- `deploy_api.py stage --sha <sha>` refuses to stage when no record exists for that
  commit, and says which command to run.
- `--skip-ship-check "<reason>"` exists for emergencies (for example a rollback-forward
  when Chromium is broken). The reason is written into the release's `release.json` so a skipped
  check is visible afterwards. `rollback` is never gated.
- `docs/OPERATIONS.md` "Reviewed API releases" gains the step.

### What phase 1 does not do

- It does not write tests for the roughly 20 uncovered pages. They go on the gap list.
- It does not change the built-in AI. One existing or new shallow test covers the command
  bar with the model refused, which is how the harness already runs.
- It does not add CI or hooks.

## Phase 2: native app

Designed in detail in its own spec once phase 1 is in use. The shape:

- **A UI test target** (`KitchenOSSiriUITests`, XCUITest) added to `project.yml`. Tests
  launch the app against a scratch API server started the same way the browser harness
  starts one, with the server address passed as a launch argument. Mac first; the iPhone
  simulator run reuses the same tests.
- **Data checks** go through the scratch server's database and vault, the same oracle the
  browser tests use, so a native action is judged by what it saved.
- **A native golden track**: the by-hand flow and the shared tail walked through the
  native screens (Meal Plan, Planner Board, Shopping List, Cook).
- **A native screen guard**: every `SidebarSection` case must be claimed by a UI test or
  sit on a shrink-only native gap list. Same rule, same ratchet.
- **Native ship gate**: the Mac app install step in `OPERATIONS.md` requires a passing
  native run for the commit being built.
- **Open questions for that spec:** whether Siri and App Intents can be driven in a UI
  test or need intent-level tests instead; how the embedded web views
  (`PlanningCalendarWebView`) are asserted on; and EventKit (Reminders, Calendar), which
  needs a fake store because tests must not touch the real ones.

## Phase 3: gap burn-down

One round per feature area, each a small plan: inventory and pantry, shopping, recipes
and add-recipe, nutrition and review, cooking packet and print, receipts, system pages.
A round is done when its routes leave `coverage_gaps.txt` and the guard still passes.
Order follows use: the pages on the golden flow's edges first.

## Track R: rolling window ("next 7 days")

Added 2026-12-11 from the handoff brief for branch `feat/print-rolling-week`
(`6c6693a`, 8 files, not pushed, not merged, not deployed).

**What it is.** A window of today plus the next six days, offered wherever something is
weekly: planner, shopping, Reminders send, prep, nutrition, cooking packet, native app,
connector tools. On any surface showing the window, every part covers the same dates.
The Reminders send for a window is one-time, with no ongoing sync.

**Why it belongs in this program.** It is the first large feature built under the new
rule, and it changes the golden flow itself: a user planning "from nothing" on a Friday
is planning Friday to Thursday, across two ISO weeks.

**Already built.** `/print/week` defaults to the window; `build_window_packet` and
`generate_shopping_list_for_dates` are the shared building blocks; unit and API tests
exist. It has no browser test of the window yet.

**How track R runs under this program.**

- It gets its own design spec. The brief leaves four decisions and the one-time
  Reminders send design open; those are settled there, not here.
- Slices follow the brief's suggested order unless that spec changes it: read-only views
  (nutrition, prep list, plan-week status, meal calendar, `get_meal_plan`), then shopping
  and the Reminders send, then the planner, then native screens (inside phase 2's test
  target).
- Every slice lands with an interface test that proves **the window rule**: the dates on
  screen, the dates in the saved data, and the dates in anything derived (shopping list,
  prep, packet) are the same seven. A shared helper, `assert_same_window(...)`, lives in
  `tests/e2e/` so each slice states the rule the same way.
- Window tests pin "today" through the harness clock, on a date whose window spans two
  ISO weeks, with one week ledger-owned and one markdown-owned. That mixed case is where
  the brief's real-data check found the interesting behaviour.
- The print slice is retrofitted first: a browser test for `/print/week` in window mode
  is the first use of the helper, and is the condition for shipping that branch.
- The window is the default on the planner and the shopping list (decided 2026-12-11).
  The golden flow's steps are reworded from "the week" to "the next 7 days" as each
  surface's slice lands, in the same change.

**Known hazard carried from the brief.** `shopping_list_generator` binds its vault paths
at import, and the existing markdown-week print tests were quietly receiving
`success: False` shopping lists without failing. Golden and window tests must assert the
list succeeded and is non-empty, never only that a page rendered.

## Track T: targets wherever a plan is shown

Added 2026-12-11. The golden flow begins "use the goals you have", so the goals must be
visible on every surface that shows a plan.

**Verified at `de8f510`.**

- The planner fetches `GET /api/macro-targets` and adds up each day's totals in the
  page's own JavaScript (`templates/meal_planner.html`). There is no server-side answer
  to "what does this day total, against target".
- The connector's `get_meal_plan` returns `GET /api/meal-plan/<week>` unchanged, and
  `get_nutrition_targets` reads `My Macros.md` separately. Claude has to join them and do
  the arithmetic itself.

**Shape.**

- One server-side source for "totals and targets for these dates", used by every
  surface. The planner switches to it, so the page and every other surface cannot
  disagree. It follows the planner's existing rule for recipes whose stored macros are
  implausible (left out of the total, and named).
- Surfaces that gain it: the shopping list, plan-week, the meal calendar, and
  `get_meal_plan` (totals and targets per day in what Claude reads).
- One shared check, `assert_same_totals(...)`: for a seeded plan, the totals on each
  surface equal the totals from the source. Every surface's test uses it. The golden
  flow's GF-A4 and GF-B3 use it too.
- No LLM is involved, so the no-blocking-render rule is not at risk.

**Open for its own spec:** how much room the totals take on the shopping list and the
meal calendar, and whether per-slot shares are shown outside the planner.

## Presentation consistency candidates (not yet in scope)

The rolling window is one case of a wider pattern: a fact shown well on one surface and
missing from others. A first pass over the templates, connector tools and native sources
(text search, not a walk of the screens) found these. Targets were picked and became track T; the rest are not committed work
until the user picks them.

| Fact | Shown today | Missing from |
|------|-------------|--------------|
| Cooking time available per day | Planner, connector `get_schedule` | Plan-week, prep, cooking packet, meal calendar |
| What is in the kitchen and what expires soon | Planner, review, recipe page, shopping list | Plan-week, prep; cook-now's page shows no expiry |
| How a cook went (verdict) | Planner, home, prep | Recipe page, cook-now, native screens |
| Moving between date ranges | Planner, meal calendar | Every other weekly page is fixed to "this week" (track R fixes this) |

Each one picked becomes a small track with the same rule as track R: one shared check
that states the fact must agree everywhere it appears, used by every surface's test.

## Risks

- **Suite time.** The browser suite is already slow and will grow. The ship gate makes
  that a per-ship cost, not a per-edit one. If it passes ten minutes, split into parallel
  workers before trimming tests.
- **Flaky tests block ships.** A flaky test is fixed or deleted, never retried into
  passing; the skip flag with a written reason is the only bypass.
- **Dishonest claims.** A `covers` decorator on a test that only loads the page. Mitigated
  by the written meaning of a claim and by review, not by tooling.
- **Shared test data.** `POST /api/cooks` rewrites a week's Markdown, so golden tests use
  their own week (`unique_week()`), as `test_weekly_loop.py` already does.

## Done means (phase 1)

- `docs/GOLDEN-FLOW.md` exists and every step in it has a passing test.
- Adding a route with no test makes the default `pytest` run fail.
- `deploy_api.py stage` refuses a commit that has not passed `ship_check.py`.
- The gap list exists, is frozen as a baseline, and can only shrink.
