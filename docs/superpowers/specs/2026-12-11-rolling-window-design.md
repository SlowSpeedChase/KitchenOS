# Rolling window ("next 7 days") — design

Track R of `2026-12-11-e2e-coverage-and-golden-flow-design.md`. Source: the handoff brief
for branch `feat/print-rolling-week` (`6c6693a`).

## Goal

Wherever KitchenOS shows something weekly, it can show **today plus the next six days**
instead, and on the planner and the shopping list that is the default. On any surface
showing the window, every part covers the same seven dates.

## Decisions the user made (2026-12-11)

| Decision | Choice |
|---|---|
| Default view on planner and shopping list | The window. The ISO-week picker stays as an option. |
| Shopping list as days pass | **One living list.** It always covers today + 6. Ticks stay. Yesterday's needs drop off; the new day's needs appear. |
| Reminders send for a window | One-time, on command. No ongoing sync. |
| How the one-time send is delivered | **The Mac app is rebuilt** to learn a "send once" action. No server workaround. |

Decisions made here, open to change at review:

- The print change ships first, alone, once it has a browser test.
- Planner and shopping list switch their default **in the same release**, so the list can
  never buy for days the grid does not show.
- Native screens other than the Reminders send wait for phase 2.

## The rule every slice proves

**The window rule.** For a window starting on date S, the dates on screen, the dates in
the saved data, and the dates behind anything derived (shopping list, prep, packet,
totals) are exactly S through S+6.

A shared test helper `assert_same_window(start, *, on_screen, in_data, derived)` in
`tests/e2e/` states it once. Every slice's browser test calls it.

## Foundations (built in slice 1, used by all)

**One clock.** `lib/today.py` with `today() -> date`. All window code calls it; nothing
else calls `date.today()` for window maths. It honours `KITCHENOS_TODAY=YYYY-MM-DD` so a
test can pin the day. Safeguards: `/health` reports `pinned_today` when set, and the
deploy probe in `scripts/deploy_api.py` fails a release that reports it.

**The page never guesses the day.** A window page gets its start date from the server
(rendered into the page or returned by the API), never from the browser's clock. A page
left open past midnight keeps its window until reloaded; every write carries an explicit
date, so nothing lands on the wrong day.

**One way to name a window.** `?start=YYYY-MM-DD` on pages and APIs. No `start` means
today. `?week=YYYY-Www` still means a whole ISO week, everywhere it does now. The window
is always seven days (task IDs use day names; seven days never repeats one).

**A week id stays a key.** Storage stays keyed by ISO week. A window is a *view* that
reads the one or two weeks it overlaps and filters by date. Each overlapping week keeps
its own model (ledger-owned or markdown-owned), as `build_window_packet` already does.
Labels come from `format_window_label`; ids never appear as text.

**Test fixture.** Window tests pin today to a date whose window spans two ISO weeks,
one ledger-owned and one markdown-owned. Tests assert a shopping list **succeeded and is
non-empty**, never only that a page rendered (the brief's silent `success: False` hazard).

## Surfaces

### Read-only views

Nutrition, prep list, plan-week status, meal calendar, `/current/meal-plan`, and the
connector's `get_meal_plan`. Each gains window mode by merging the overlapping weeks by
date. Writes that exist on these pages (a prep task's done flag) go to the owning week's
existing endpoint; the task's date decides which week. Prep shows the existing "tasks
not built yet" hint if any planned week in the window has no tasks sidecar. No render
may wait on an LLM.

### Planner

- `/meal-planner` with no parameters opens the window from today. Columns start at
  today, not Monday.
- Arrows move seven days at a time. "Today" returns to the default. A control switches
  to the ISO-week view (`?week=`), which behaves exactly as now.
- Data comes from one new read endpoint that returns the board for a start date by
  combining the overlapping weeks' boards and filtering to the seven dates.
- Writes are unchanged: cooks and placements go through the ledger API with an explicit
  date. The server derives the week from the date and rejects a cook whose week and
  date disagree. Legacy meal-plan data is never PUT over a ledger week.
- A day in a markdown-owned week renders and behaves as that week does today.
- Past days are not in the default window. To mark yesterday cooked or give a verdict,
  the user steps back with the arrow or uses the week view.

### Shopping list — the living list

- One note, `Shopping Lists/Next 7 Days.md`, addressed by the list key `rolling`. The
  shopping note code and the `/api/shopping-list/saved/<key>` routes accept either an
  ISO week or `rolling`. Weekly notes are untouched and still reachable by week.
- Contents come from `generate_shopping_list_for_dates(window_dates(today()))`. Items
  stay purchase-only. Only `/api/shopping-list/confirm` decrements inventory.
- **It rebuilds** when a plan changes in an overlapping week (the existing auto-build
  trigger) and when the day rolls. Reads never rewrite a note, so the day-roll rebuild
  is an explicit request the page makes when the note's stored start date is not today.
- **Tick rules** (row identity is ingredient plus unit bucket, as today):
  1. A ticked row still needed for the same amount or less stays ticked.
  2. A ticked row whose needed amount **grew** after the tick comes back unticked,
     showing the extra amount and what was already bought. If the difference cannot be
     computed, it shows the full new amount with a "ticked earlier for X" note. A living
     list must never silently hide a new need behind an old tick.
  3. A ticked row no longer needed is removed at the next day roll.
  4. Manual rows stay until ticked; a ticked manual row is removed at the next day roll.
  5. Below-par staple rows follow their existing rule.
- Ticks in the living list and ticks in a weekly note are separate. Nothing copies
  between them.
- Connector tools `generate_shopping_list`, `get_shopping_list`, `preview_shopping_list`,
  `check_off_shopping_item` and `add_shopping_item` act on the living list when no
  `week` is given, and on a weekly note when one is. `update_meal_plan` stays week-only.

### Reminders — one-time send

- New operation type, **send once**: "add these titles to this Reminders list." The Mac
  app applies it with EventKit and acknowledges. It creates no ownership records, so
  nothing syncs afterwards. **Ticking a reminder does not tick the living list.**
- Source: the living list's unticked purchase rows at the moment of the send.
- **No duplicates from pressing twice.** The server keeps a send log (row identity,
  amount, date sent). A later send delivers only rows not already sent at that amount
  and reports "3 new, 11 already sent". Log entries expire when their row leaves the list.
- The server queues a send-once operation only when the connected Mac app reports it
  supports the type. Otherwise the button says the Mac app needs updating. An old app
  never receives an operation it cannot read.
- Whole-week sends and their two-way sync are unchanged. The spec does not try to
  detect an item sent both ways; the UI says which kind of send each button does.
- Web: the shopping page's Reminders button sends the window when the page shows the
  window. Connector: `send_to_reminders` with no `week` does the same.

### Cooking packet

`/print/week` already prints the window. The persisted `/cooking-packet` store and its
refresh operations stay per-week in this track; a window view of it is the last slice
and gets a short design note of its own before it is planned, because its stored
per-week identity is the hardest case the brief found.

### Native screens

Only the send-once handler is built in this track. Window versions of the native
planner, shopping, tasks and nutrition screens belong to phase 2, inside its test target.

## Slices

Each slice is its own plan, branch and release, passes the ship check, and adds
`@covers` for any new route so the gap list never grows.

| # | Slice | Proves |
|---|---|---|
| 1 | Print: rebase `feat/print-rolling-week`, add the clock, the helper and a browser test | Window rule on `/print/week` |
| 2 | Read-only views and `get_meal_plan` | Window rule on each view |
| 3 | Living shopping list, as an option | Tick rules 1–5; list matches window |
| 4 | Planner window, as an option | Board, writes, mixed-ownership window |
| 5 | Flip the default on planner and shopping; reword and re-test the golden flow | Golden flow runs on the window |
| 6 | Reminders send once: server operation, Mac app handler, rebuild | Contract tests; one real send checked by the user |
| 7 | Cooking packet window | After its design note |

Track T (targets wherever a plan is shown) can start after slice 2.

## Testing

- Unit tests for window maths, the tick rules, the send log and the week/date check.
- A browser test per slice using `assert_same_window`, on the two-week mixed fixture.
- Slice 5 updates `docs/GOLDEN-FLOW.md` and the golden tests in the same change.
- Slice 6: server contract tests for the operation; a Swift unit test in `KitchenOSKit`
  for decoding and applying it against a fake reminder store. Writing to the real
  Reminders app cannot be automated here: the slice ends with a stop where the user
  sends once and checks Reminders.

## Risks

- **Tick rule 2 is new behaviour** and the easiest place to under-buy. It gets the most
  test cases.
- **Midnight.** Covered by the server-owned start date; tested by pinning the clock on
  both sides of a day roll.
- **Mac app version skew.** Covered by the capability check.
- **Free signing.** Slice 6 needs a Mac build. Whether the iPhone app has its own send
  button that must change is checked at the start of that slice's plan.
- **The ship check must be passable** before any slice ships; the pre-existing failing
  tests are checked first.

## Not doing

- Windows longer or shorter than seven days.
- Two-way Reminders sync for a window.
- Moving ticks between weekly notes and the living list.
- Changing how a week decides it is ledger-owned or markdown-owned.

## Done means

- Planner and shopping list open on today + 6 by default, and agree on the dates.
- Every surface in "Surfaces" offers the window, with a browser test of the window rule.
- One press sends the living list's open items to Reminders once, with no duplicates on
  a second press.
- The golden flow document and tests describe and prove the window version.
