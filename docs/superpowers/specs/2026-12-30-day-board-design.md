# Day board — design

**Status:** Ready
**Created:** 2026-12-30

## Goal

One screen with one job: **decide where each serving of food goes — a day, next week, the
freezer, or the bin.** It is built for a finger on an iPad and replaces the 7×4 grid as the
default planner.

## What was wrong (measured 2026-12-30, live planner, week 2026-W53)

- The grid is 28 cells (7 days × 4 meals). At iPad width Saturday and Sunday are cut off.
- A serving is a chip a few millimetres wide (`🍽×1`, `+11`). It is the thing you move most
  and the hardest thing to hit.
- The freezer is a sidebar tab. The bin appears only while a drag is in progress.
- A meal cannot move to another week. `_move_cook_in_txn` rejects any date outside
  `cooks.week`.
- Servings nobody has placed are a small `+N`. `POST /api/cooks/<id>/freeze-rest` exists and
  nothing on screen makes it obvious.
- The tap route (no drag) is inside a `⋮` menu.
- The page is one 6,151-line file, `templates/meal_planner.html`.

## Decisions the user made (2026-12-30)

| Decision | Choice |
|---|---|
| Main device | iPad |
| Main gesture | Dragging. Tapping is the backup, never the only way. |
| Recipe library | Hidden behind an **Add meal** button |
| What a move targets | **The day.** A moved serving keeps its meal. |
| Layout | Seven day rows and a fixed rail: **Later · Freezer · Bin** |
| Extra servings | Depends on the food: meals get a Freeze button, snacks and baked goods sit quietly "on hand" |
| Rollout | The board becomes the default. The grid stays behind a **Grid** button until the user says to remove it. |

Already decided on 2026-12-11 (`2026-12-11-rolling-window-design.md`): the planner opens on
**today plus the next six days**, and storage stays keyed by ISO week.

## The screen

- **Seven rows**, today on top. Arrows move the window seven days. A **Today** button returns.
- **One tile** per recipe, per day, per meal. A tile shows the recipe, a small meal label,
  `×N` when more than one serving sits there, a pan icon on the day it is cooked, and a
  check once it is cooked.
- **A rail** that never moves: **Later**, **Freezer** (with a count), **Bin**.
- **One status line**: what just happened, and **Undo**.
- **Add meal** and **Grid** buttons. Nothing else.

### How things move

| Drag this | Onto | Result |
|---|---|---|
| A tile | Another day | Its servings move there and keep their meal |
| The cook-day tile (pan icon), not yet cooked | Another day | The cook day moves, and the servings eaten that day go with it. Leftovers on other days stay. |
| A tile | **Later** | Same as dropping it seven days later |
| A tile | **Freezer** | Its servings go to the freezer |
| A tile | **Bin** | Its servings are thrown away. The meal itself stays. |

- A tile always moves whole.
- Once a meal is cooked its cook day is fixed. Dragging that tile moves only its servings.
- Dropping onto a day where that recipe already has a tile for the same meal merges them.

### Extra servings

Servings nobody has placed show as a pill on the recipe's first tile in the window.

- **`+N left`** with a **Freeze** button, for food that freezes. One tap freezes all of it.
- **`N on hand`**, grey and quiet, for food that sits on the counter.
- Drag either pill to a day or to the rail. With more than one serving left, a bubble asks
  how many: **1 · 2 · Half · All · 1 a day**. The default is 1 on a day and All on the
  Freezer or Bin. Half rounds down. A choice that would repeat another (Half of 4 is 2)
  is left out.
- **1 a day** places one serving on the drop day and on each visible day after it, until the
  servings or the days run out.
- Placed servings take the meal the recipe was cooked for (dinner when it has none).

**Which food gets the Freeze button.** Only 11 of 498 recipes carry `freezes_well`, so the
flag cannot decide alone. The rule, in one function:

1. `freezes_well: true` → Freeze. `freezes_well: false` → on hand.
2. Otherwise by `dish_type`: `dessert`, `snack`, `bread`, `drink`, `sauce`, `dip`, `salad`
   → on hand. Anything else, or no type → Freeze.

Any pill can still be dragged to the Freezer. The rule only decides which pills offer the
button.

**Food from earlier days.** A recipe cooked before today has no tile in the window, so its
pill would vanish. An **On hand** row appears above today when it has something to show: a
recipe with servings left, no tile in the window, and a cook day before the window (or no
cook day), from the window's own ISO weeks or the week before. Older food drops off this row
by itself and stays reachable in the Grid.

### Tapping

Tap a tile to open a sheet:

- **Move to…** — the seven days, Later, Freezer, Bin, and **Take off this day** (the food
  goes back to the pill). This is the no-drag route (WCAG 2.5.7).
- **Meal** — breakfast, lunch, snack, dinner.
- **Batch size**, **Mark cooked** (says it uses up ingredients), **Open recipe**,
  **Delete meal** (asks first).

Tap **Freezer** to list what is inside. **Put on a day** arms a row; the next day tapped
receives one serving.

### Add meal

A panel slides in with a search box and the recipe list. Tap a recipe, the panel closes, and
a banner says "Tap a day for *recipe*". Tapping a day creates the meal. Its meal is breakfast
for `dish_type: breakfast`, snack for `dessert` and `snack`, and dinner otherwise. The sheet
changes it.

## Architecture

The grid is not edited, apart from one link back to the board.

| Unit | What it does | Depends on |
|---|---|---|
| `lib/day_board.py` | Builds the payload for a start date. Applies a move. Holds the Freeze rule. | `serving_ledger`, `recipe_index`, `week_view`, `lib/today` |
| `lib/serving_ledger.py` (one addition) | Cross-week cook move | `inventory_db` |
| `api_server.py` (two routes) | HTTP, legacy-week import, week regeneration, logging the move for Undo | `day_board`, `lib/command/log` |
| `templates/day_board.html` | Markup and the page shell | `tokens.css`, `kitchenos.css` |
| `static/day-board.js` | Render, drag, sheets, calls | the two routes plus the existing cook, recipe and command-undo routes |
| `static/day-board.css` | Layout | `tokens.css` |

### Read: `GET /api/day-board?start=YYYY-MM-DD`

`start` defaults to today (`lib/today`). The payload:

- `start`, `today`, `dates` (7), `label`
- `days[]`: `date`, `day`, `week`, `tiles[]`, `legacy_meals[]`
- `tiles[]`: `cook_id`, `recipe`, `date`, `meal`, `count`, `cook_day`, `cooked`
- `cooks{}` by id: `recipe`, `week`, `date`, `meal`, `scale`, `servings_produced`,
  `cooked_at`, `left`, `keeps` (`"freeze"` or `"counter"`)
- `on_hand[]`: cook ids for the On hand row
- `freezer`: `count` and `items[]`

Tiles come from `planned_meals_for_week` for each ISO week the window touches, filtered to
the window's dates. That function already returns a cook's anchor with a count of zero and
other weeks' leftovers. A tile is identified by `(cook_id, date, meal)`; the client never
handles placement ids.

A day in a markdown-owned week lists its meals as `legacy_meals`: plain tiles that do not
drag, with an "Edit in Grid" link. Dropping a serving on such a day converts the week first
through the existing `_import_legacy_if_first_write`, exactly as the grid does.

### Write: `POST /api/day-board/move`

Every drag, pill, Freeze button and "Move to…" choice is this one call, so every one of them
can be undone the same way.

```json
{"source": {"kind": "tile", "cook_id": 124, "date": "2027-01-02", "meal": "dinner"},
 "target": {"kind": "day", "date": "2027-01-05"}}
```

- `source.kind`: `tile`, `pile` (unplaced servings) or `freezer`
- `target.kind`: `day` (optional `meal`), `freezer`, `bin`, `pile`, or `spread` with `dates[]`
- `count`: required for `pile` and `freezer` sources. A `tile` source takes none; it moves
  whole.

**Later** is not a target. The client sends the day seven days after the tile (or after
today, for the On hand row).

The server snapshots the cook, applies the move, and logs it with a second snapshot. If any
step of the move fails, the cook is restored from the first snapshot, so a spread cannot
stop halfway. It then regenerates every ISO week the cook or its servings touched before or
after, and returns the fresh board payload plus `undo: {command_id, label}`. The client
redraws from that reply; it keeps no state of its own to fall out of step.

Ledger additions behind it:

- **Cross-week cook move.** `_move_cook_in_txn` gains `allow_week_change=False`. When true
  and the new date is in another ISO week, `cooks.week` is updated too. Only the board passes
  true. `POST /api/cooks/<id>/move` and `move_bundle` keep today's rule, because the grid
  shows one week. A serving left behind in the old week becomes another week's leftover
  there, which the grid already draws.
- **Spread** places one serving in each given slot. All or nothing: if the cook has fewer
  servings left than slots, nothing is written. The client never sends more slots than there
  are servings.
- **Snapshot and restore already exist** (`lib/command/log.snap_cook` and `restore_cook`,
  built for the command bar). A snapshot is the whole cook row, its placements and its
  `cook_schedule` row. The board reuses them and adds none of its own.

Plates (cooks sharing a `bundle_id`) get no special handling here. The ledger already lets a
member move by itself, and the live database holds no bundles today.

### Undo: the existing `POST /api/command/<id>/undo`

One step deep, and no new table or route. A move is written to `command_log` with its
before and after snapshots, exactly as a command typed into the tell-it bar is. The page
keeps the `command_id` of its last move and offers **Undo** until the next action or a
reload.

- Undo checks that the cook still matches the "after" snapshot. If it does not, something
  else changed it since, so the server answers 409 and the line reads "Can't undo: this meal
  changed since."
- Otherwise it restores the "before" snapshot and regenerates the weeks.
- A move also clears a cook's scheduled cooking time, as it does today. Undo brings it back.
- Add meal, Batch size, Mark cooked and Delete are not moves and cannot be undone here.
  Delete asks first; Mark cooked says what it does.

### Other actions reuse what exists

| Action | Call |
|---|---|
| Add meal | `POST /api/cooks` |
| Batch size, Mark cooked | `PATCH /api/cooks/<id>` |
| Delete meal | `DELETE /api/cooks/<id>` |
| Recipe list | `GET /api/recipes` |

### The page and its address

- `/meal-planner?view=board` serves the board from slice 2.
- From slice 3, `/meal-planner` with no `view` serves the board. `view=grid` and
  `view=calendar` serve the old page, so every existing calendar link keeps working.
- `?start=YYYY-MM-DD` names the window. An old `?week=YYYY-Www` link opens on today when
  today is in that week, and on that week's Monday otherwise.
- The **Grid** button goes to `?view=grid&week=` for the week of the first row. The grid gets
  a **Board** link back.
- The planner embedded in Obsidian's `Plan.md` loads `/meal-planner`, so it becomes the
  board at slice 3 with no change to the note.
- A read-only Siri viewing session always gets the grid page, which already knows how to
  disable its controls.

### Dragging

Pointer Events, with no drag library. A tile is a button with `touch-action: none`. Moving
more than 6 px starts a drag; less is a tap. A copy of the tile follows the finger, drop
zones light up, and the zone under the finger is found with `elementFromPoint`. During the
save the board ignores input.

## Errors

| Case | What the user sees |
|---|---|
| The save fails or the server is unreachable | "Couldn't save. Nothing moved." The board reloads. |
| More servings asked for than are left | The server's message on the status line; nothing is written |
| A tile with no servings dropped on Freezer or Bin | "Nothing on this tile to move." No call is made. |
| The board changed on another device | The reply to any move is the fresh board, so the screen catches up on the next action |
| Undo after something else changed the meal | "Can't undo: this meal changed since." |

## Not in the first version

- **Day calorie and protein totals.** They stay on the Grid and the calendar.
- Generating the shopping list, meal suggestions and "use it up". They stay on the Grid.
- Moving a plate as one unit.
- Dragging rows out of the Freezer list (tap **Put on a day** instead).
- More than one step of Undo.

## Slices

Each one ships on its own.

1. **Library.** The ledger addition and `lib/day_board.py`. No routes: a route may not ship
   without a browser test (`tests/test_e2e_coverage_guard.py`).
2. **Screen.** The two routes and the board at `/meal-planner?view=board`, with a link from
   the grid.
3. **Default.** After the board is confirmed on the real iPad: flip the default and point the
   grid's own browser tests (about 30 files) at `?view=grid`. It gets its own plan.

Plan for slices 1 and 2: `docs/superpowers/plans/2026-12-30-day-board.md`.

## Tests

- **Ledger** (`tests/test_serving_ledger.py`): a cross-week move updates `week` and takes
  home servings; leftovers stay; the old rule still rejects without the flag.
- **Board** (new `tests/test_day_board.py`): the payload for a window spanning two ISO weeks;
  the On hand row's rule and its ageing out; the Freeze rule for each branch; each
  source-and-target pair of a move; a cooked meal's cook day does not move; spread is all or
  nothing; undo restores identical rows, schedule included.
- **API** (new `tests/test_api_day_board.py`): both weeks regenerate after a cross-week move;
  a move into a markdown-owned week imports it first; undo succeeds, and 409s once the meal
  changes.
- **Browser** (new `tests/e2e/test_day_board.py`, iPad sizes, real touch input): drag a tile
  to another day; drag to Later and see it after pressing the next arrow; use a pill with
  each bubble choice; Freeze; Bin; Undo; the tap route end to end; Add meal.
- **Layout**: no sideways scroll at 768×1024, 1024×768 and 1180×820, and every control is at
  least 44 px.
- Tests run on a copy of the data. No test schedules a meal on the real calendar.

## Acceptance

- [ ] On the iPad, a tile drags to another day, to Later, to the Freezer and to the Bin, each
      in one gesture, and each can be undone.
- [ ] A meal moved to next week appears in next week's plan note and shopping list, and
      leaves this week's.
- [ ] A recipe's extra servings can all be frozen in one tap, or spread one a day in one drag.
- [ ] Everything a drag does can be done by tapping.
- [ ] Nothing scrolls sideways in portrait or landscape.
- [ ] The grid still works at `?view=grid`.

## ADHD check

- **Less friction:** one target per day instead of four; one tap to freeze the rest.
- **Visible:** extra servings, the Freezer and the Bin are always on screen.
- **The system remembers:** food from earlier days stays in the On hand row.
- **No upkeep:** the On hand row empties by itself; snacks never nag.
