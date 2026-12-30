# Party cooking: "for others" cooks and a Partiful calendar

**Status:** Approved 2026-12-30 · **Date:** 2026-12-30

## Goal

1. Plan something to cook without planning to eat it (brownies for a party).
2. See Partiful parties in the KitchenOS calendar view beside the iCloud calendar.

The two parts share a theme but no code. Each gets its own branch, plan and pull
request. **Part 1 is built first.**

## Decisions the user made (2026-12-30)

| Decision | Choice |
|---|---|
| Servings the user eats of a "for others" cook | **0** by default, adjustable |
| Parties and cooking time | Parties **block** cooking time |
| Where Partiful events come from | Apple Calendar on the Mac mini, where they already appear |

## Part 1: "Making for others"

### Today

`POST /api/cooks` puts one serving on the cook's own date and meal unless told otherwise.
The ledger does allow a cook with no servings placed, and the shopping list reads cooks
rather than placements. But the printed plan, its recipe pages and `/api/window` all draw
from placements, so such a cook disappears from them, and its whole batch reads as
"unassigned".

### Data

- New column `cooks.for_others INTEGER NOT NULL DEFAULT 0`, added in `_SCHEMA` and
  `_MIGRATIONS` (`lib/inventory_db.py`). Existing cooks are unchanged.
- Servings the user eats stay ordinary `slot` placements. Nothing else records them.
- For a `for_others` cook, `get_cook` returns `unassigned: 0` and
  `for_others_servings: <servings produced − servings placed>`. For any other cook,
  `for_others_servings` is 0 and `unassigned` is as today.
- Capacity checks keep using the real placed sum, so servings can still be placed.

Rejected: a new placement destination. `placements.destination` has a `CHECK`, so that
needs a table rebuild, and a second count would have to be kept in step with the batch size.

### API

| Call | Change |
|---|---|
| `POST /api/cooks` | Accepts `for_others` (boolean). When true, `initial_placement_count` defaults to 0 instead of 1. |
| `PATCH /api/cooks/<id>` | Accepts `for_others`, optionally with `servings_to_eat`. |
| Connector `add_meal_to_plan` | New `for_others` and `servings_to_eat` arguments. |
| Connector, existing cook | New tool `set_cook_for_others(date, meal, recipe, for_others, servings_to_eat)`. |

Rules for `PATCH`, applied in one transaction:

- `servings_to_eat` sets the serving count on the cook's own date and meal; 0 removes it.
  It must be a finite number, at least 0, and fit the batch.
- Turning `for_others` on without `servings_to_eat` means 0. Turning it off means 1.
- Leftovers on other dates and freezer servings are never touched.
- `servings_to_eat` without `for_others` is a 400.
- A cook that belongs to a plate is a 400. Plates are out of scope.

Giving a dated `for_others` cook a time (`POST /api/cooks/<id>/schedule`) must not place a
serving. `schedule_cook` already behaves this way for a cook that has a date and meal; a
test pins it. A `for_others` cook with no day yet may be scheduled with 0 servings to eat, and
the scheduling forms start at 0 for it. An ordinary cook still needs a positive number.

### What each surface shows

| Surface | Behaviour |
|---|---|
| Planner card | "For others" tag, a toggle in the ⋮ menu, and a "Servings I'll eat" stepper. No unassigned chip and no "freeze the rest" prompt. |
| Meal calendar, planning calendar, dashboard | The cook on its date with a "for others" tag |
| Printed plan, `/api/window`, `get_meal_plan` | The cook on its date, tagged. Window meals gain `for_others`; `servings` is what the user eats and may be 0. |
| Printed recipes, prep steps, shopping list | Full batch, as for any cook |
| Week note in Obsidian | `[[Recipe]] x1` followed by `> For others: 24` |
| Calories, macros, meals-planned count | Only servings the user eats |
| Marking it cooked | Uses inventory for the full batch, as today |

A reader must not turn `servings: 0` into 1. `print_week._ledger_week` and
`window_view._meal_html` both use `or 1` today.

### Acceptance criteria

1. A 24-serving cook added with `for_others` adds 0 calories to its day and does not count
   as a planned meal.
2. Its ingredients are on the weekly and next-7-days shopping lists at full batch.
3. It appears, tagged, on every surface in the table, and its recipe page prints.
4. Setting "Servings I'll eat" to 2 adds exactly two servings of macros.
5. Turning the marker on and off again leaves other dates' leftovers unchanged.
6. An existing database opens, and existing cooks read exactly as before.
7. After release, Best Homemade Brownies and Best Ever Scotcheroos on 2026-12-30 are
   marked for others, and the day no longer counts their 672 calories.

## Part 2: more than one commitments calendar

### Today

The Mac app stores one "Commitments" calendar and one "Flexible" calendar
(`CookingCalendarSettings.swift`). Its list already includes every event calendar on the
Mac. `EventKitAppleItemStore.availabilitySnapshot` reads just those two.

### Change

- "Commitments" becomes a checklist; at least one must be ticked. "Flexible" stays a
  single choice and cannot also be ticked as a commitment.
- The saved calendar moves from `cookingCalendar.firm` to a list, `cookingCalendar.firms`.
  The current choice carries over with nothing to redo.
- Events from every ticked calendar are sent as `firm`, so the server and web pages need no
  change. Titles keep going only to the local server.
- `selection_id` covers the sorted commitments calendars plus the flexible one. With one
  commitments calendar it equals today's value. Ticking Partiful changes it, which resets
  past "blocking/background" answers for all-day events once.

### Events that need care

| Case | Rule |
|---|---|
| Timed event whose end is missing, or not after its start | Treat as **3 hours** long. Today `PlanningCalendarEvent` throws and the whole sync fails. |
| Event marked "free" | Hidden today. Each ticked calendar gets an "Include events marked free" switch, on by default for subscribed calendars and off for others. |
| A ticked calendar is missing | Sync the rest and name the missing one in the settings message. If none remain, clear as today. |
| Canceled or declined events | Still hidden |

### Acceptance criteria

1. With iCloud and Partiful ticked, both calendars' events show in the calendar view.
2. A party removes the cooking openings it overlaps.
3. A party with no end time blocks 3 hours, and the rest of the sync succeeds.
4. A party marked "free" in a subscribed calendar still shows.
5. Upgrading keeps the current iCloud and Time Blocking choices.
6. One missing calendar does not clear the others.

**To confirm on the Mac mini before coding:** whether Apple Calendar reports the Partiful
calendar as subscribed, and whether its events are marked free or lack end times. The rules
above hold either way; only the switch's default depends on it.

## Testing

- **Part 1:** ledger and migration unit tests; API tests for each rule; print, window and
  week-note tests; a browser test that marks a cook and checks the tag and day total.
- **Part 2:** KitchenOSKit tests for end-time repair, `selection_id` and settings carry-over;
  then a check in the running Mac app with a real party.

## Rollout

- **Part 1:** API release through `scripts/deploy_api.py`, plus whatever restart the
  connector needs to offer the new tool.
- **Part 2:** new Mac app build. The user then ticks Partiful once in its settings.

## Overlap with open work

The `feat/day-macros` worktree is about day totals. Part 1 plans no change to the totals
code, because totals already read placements only. Check that branch before merging.

## Out of scope

- Marking whole plates "for others"
- Linking a cook to a particular party
- Merging one party that appears in both calendars
- Reading Partiful directly, without Apple Calendar

## ADHD check

- **Less friction:** one toggle, or one sentence to Claude.
- **Visible:** the dish stays on the day it needs cooking.
- **Nothing to maintain:** the calendar is ticked once.
