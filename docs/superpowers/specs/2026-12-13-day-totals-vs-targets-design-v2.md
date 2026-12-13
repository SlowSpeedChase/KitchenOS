# Day totals against targets, everywhere a plan is shown — design, version 2

Track T of `2026-12-11-e2e-coverage-and-golden-flow-design.md`.

This replaces `2026-12-12-day-totals-vs-targets-design.md` (branch `docs/track-t-design`,
never merged). That design was written before "Recipe estimates" (PR #131) merged. PR #131
built part of Track T a different way and reversed one of its rules on purpose. This
version builds on what is on main at `895a0ef`.

The first version's slice 1 was built on branch `feat/day-macros` (`6eeff60`, never
merged). It conflicts with main in five files and is **not** merged. Its ideas and tests
are carried over; its code is re-done on main's base.

## Goal

Wherever KitchenOS shows a plan, each day shows its calories, protein, carbs and fat
against the user's whole-day targets, and every surface shows the same numbers for the
same day.

## Decisions the user made

| Date | Decision | Choice |
|---|---|---|
| 2026-12-12 | What each day shows | **All four macros** against target, on every surface. |
| 2026-12-12 | A target that is not set | **Never invented.** The total is shown alone with "no target set". |
| 2026-12-12 | The phone app's nutrition screen | **Fixed in this track**, server-side, with no app rebuild. |
| 2026-12-12 | Signalling off-target | Two flags only: **protein under 90%** of target, **calories over 110%**. Carbs and fat are plain numbers. |
| 2026-12-13 | What a day is compared to | **The whole-day target**, with a note of how many meals are planned. Not a share of the target. |

Inherited from PR #131 and kept:

- A recipe labelled **rough** counts toward the total, and the total is marked rough ("~").
- A recipe labelled **none** is left out, named with its reason, and the day is marked
  incomplete.
- The first version's "a recipe that fails the gate is left out" rule is withdrawn.

Decisions made here, open to change at review:

- **"Protein low" needs a full day.** The flag is raised only when breakfast, lunch and
  dinner each have something planned. Otherwise a half-planned day would always read
  "protein low". "Calories over" is raised on any planned day, because it is already
  true.
- The meals-planned note counts the four slots: "3 of 4 meals planned". It is shown only
  when fewer than four are planned.
- The "short by" amounts main shows today (a share-of-day comparison) are removed. Per-slot
  shares stay in the planner's meal editor only.
- The shopping list shows one compact line per day, collapsed by default.
- `/current/meal-plan` shows live numbers, not the totals line stored in the week note.

## Where things stand (verified at `895a0ef`)

`lib/day_summary.py` (from PR #131) summarises one ledger day: calories and protein only,
against the planned slots' **share** of the target, with `rough`, `rough_recipes`,
`excluded`, `planned`, `unplanned`, `target`, `short`, `text`. `for_week(week)` takes one
ISO week. It is used by the planner day row, the week note and the connector's week view.

What is still wrong:

| Problem | Evidence |
|---|---|
| Two macros, not four | `day_summary` has no carbs or fat. Print shows protein and kcal; plan-week protein only; meal calendar kcal only. |
| Targets are invented | 2000/150/200/65 defaults at `print_week.py:36,122` and `nutrition_dashboard.py:170`. A key missing from `My Macros.md` becomes `0` (`macro_targets.py:41-51`), which prints "target 0 … on target". |
| Two target readers | `macro_targets.load_macro_targets` and `food_log.load_targets`. |
| Ledger weeks only | For a markdown-owned week `day_totals` is empty. Those days go through `nutrition_dashboard.compute_dashboard`: first entry per slot only, no labels. |
| ISO week only | `for_week` cannot take the rolling window. `/api/window` totals skip `day_summary`. |
| Six places add up or round a day | `compute_dashboard`; `meal_suggester.day_macro_gap`; planner `Math.round`; `print_week._ledger_week` `round`; `week_view` `round`; `/api/window`. Python `round` is half-to-even, the browser's is half-up. |
| Flags | "Protein low" only on `/plan-week` (`plan_week.py:84`; a target of 0 styles the day "low"). No "calories over". |
| No agreement test | No test asserts one day reads the same on two surfaces. |

## The rule every slice proves

**The totals rule.** For a seeded plan and a set of dates, the totals, targets, flags,
rough mark, meals-planned count and exclusions shown on any surface equal those returned
by the one source for those dates.

A shared test helper `assert_same_totals(source_days, *, on_surface)` in
`tests/e2e/_totals.py` states it once. Every surface's browser test calls it. (Carried
over from `feat/day-macros`.)

## The one source

`lib/day_summary.py` grows into the one source. No second module.

```python
def for_dates(dates: list[date], vault_path: Path, recipes_dir: Path) -> dict:
    """{"targets": {...}, "days": {"YYYY-MM-DD": Day}} for exactly these dates."""
```

`for_week(week)` stays as a thin caller of `for_dates`.

A `Day`:

```python
{
  "date": "2026-12-12",
  "planned": True,                      # False: nothing on this day
  "totals": {"calories": 2140, "protein": 152, "carbs": 210, "fat": 71},  # ints; None when not planned
  "targets": {"calories": 2200, "protein": 160, "carbs": None, "fat": None},  # whole-day; None = not set
  "flags": {"protein_low": False, "calories_over": False},
  "rough": True,                        # at least one counted recipe is labelled rough
  "rough_recipes": ["Chicken Caldo"],
  "incomplete": True,                   # at least one recipe left out
  "excluded": [{"recipe": "Okroshka", "reason": "servings_unknown"}],
  "meals_planned": 3,                   # of the four slots
  "meals_total": 4,
  "text": "…",                          # one sentence, built from the fields above
}
```

The `target` and `short` keys of today's summary are removed, with their callers.

**Counting.** Each ISO week the dates touch is classed ledger-owned or markdown-owned
exactly as `generate_shopping_list_for_dates` classes it.

- Ledger-owned: `serving_ledger.day_totals`, unchanged.
- Markdown-owned: **every** entry in every slot, bundles flattened, per-serving macros ×
  the entry's servings, through the **same** label rule (`estimate_label`) the ledger
  path uses. This replaces `compute_dashboard`'s arithmetic. Numbers for markdown weeks
  change where a slot holds more than one entry, or a recipe is labelled none.

**Labels.** One rule, already on main: `solid` and `rough` count; `none` is left out and
named. Reasons are kept as codes, and one table maps codes to short user text.

**Targets.** One reader (`macro_targets.read_targets`, carried over). A key that is
absent, empty, zero or not a number is `None`. No defaults anywhere: the 2000/150/200/65
fallbacks and the zero target are deleted. `food_log.load_targets` and
`macro_targets.load_macro_targets` become thin callers, keeping their own extra keys
(fiber, water, slot shares).

**Flags.**

- `protein_low`: protein target set, breakfast + lunch + dinner all planned, and
  total < 0.9 × target.
- `calories_over`: calorie target set, day planned, and total > 1.1 × target.
- An incomplete or rough day still gets flags; surfaces show the mark beside them.

**Rounding.** Once, in the source, half up, to whole numbers (`round_half_up`, carried
over). No surface rounds; the browser prints the integers it is given.

**No LLM, no writes.** The source reads recipes, the ledger and plan files only.

## Endpoint

`GET /api/day-macros?start=YYYY-MM-DD|today` (seven days) or `?week=YYYY-Www`. Both
together, or a bad value, is a 400. It returns the source's dict plus `dates` in order.
It carries `@covers` on a browser test.

`/api/window` and `/api/week-board/<week>` carry the same `Day` records per date. The
week board's `day_totals` key is dropped once the planner has switched.

## Surfaces

Every surface renders a day from one shared server-side renderer
(`render_day_macros(day, *, compact)`) or, for the JavaScript pages, one shared script
function fed the `Day` records. Markup carries `data-date` and one `data-macro` element
per number, so tests read numbers, not prose.

| Surface | Change |
|---|---|
| Planner day row | Reads `Day` records: four macros, whole-day targets, flags, rough mark, meals-planned note, exclusions. Markdown-week "—" becomes real numbers. "Short by" removed. |
| Planner meal editor | Plate arithmetic unchanged. Slot shares stay here only. |
| `/plan-week` (week and window) | Four macros per day in place of protein only; the 90% rule comes from the flag. |
| `/meal-calendar` (week and window) | Four macros per day in place of kcal only; markdown weeks stop showing blank totals. |
| `/current/meal-plan` (week and window) | Live `Day` records per day. |
| `/print/week`, `.pdf` | Four macros per day; "no target set" where that is true. |
| Shopping list page (week and rolling) | A collapsed "Days this list covers" block: one compact line per day. |
| Connector `get_meal_plan` | Each day carries the `Day` record, for `week` and for `start`. The tool description says the numbers are final and need no arithmetic. |
| `/api/nutrition/<week>` (phone) | Same response shape, numbers from the source. A target that is not set is sent the way the installed app shows as "no target"; the slice's plan checks what the Swift model decodes. If the app cannot decode a missing target, that is raised at the stop, not silently defaulted. |
| `Nutrition Dashboard.md`, `/refresh-nutrition` | Built from the source. |
| `/api/suggest-meal` | `day_macro_gap` reads the source. |
| Week note written by `week_view` | Keeps its `Totals:` line for Obsidian readers, from the source. Documented as a snapshot. |

Not changed: the cooking packet, the home page and prep show no macros today and gain
none.

## Slices

Each slice is its own plan, branch and release, and passes the ship check.

| # | Slice | Proves |
|---|---|---|
| T1 | `for_dates` in `lib/day_summary.py` (four macros, whole-day targets, flags, meals planned, markdown weeks, any dates), the single target reader with no defaults, one rounding step, `/api/day-macros`, `assert_same_totals`, and the planner day row, week note and connector week text switched to it | Totals rule on the planner; the source against hand-computed fixtures |
| T2 | Plan-week, meal calendar, current meal plan, print, shopping list | Totals rule on each page, week and window |
| T3 | `get_meal_plan` records, `/api/nutrition`, the dashboard note, `day_macro_gap`; golden flow steps GF-A4 and GF-B3 reworded and re-tested | Totals rule for Claude and the phone endpoint; `compute_dashboard`'s arithmetic deleted |

## Testing

- Unit tests of the source on a fixture plan with hand-computed answers: a ledger week;
  a markdown week with two entries in a slot and a bundle; a window spanning one of each;
  a recipe of each label; fractional servings that land on .5 (rounding); each target
  unset; each flag on both sides of its threshold; "protein low" withheld when a main
  meal is unplanned; an unplanned day.
- A browser test per surface on the two-week mixed fixture, calling `assert_same_totals`
  against `/api/day-macros` for the same dates, and asserting the plan is non-empty.
- A test that no template or script rounds a macro, and that no module holds a default
  target.
- T3 adds a contract test pinning the `/api/nutrition` response shape the Swift model
  decodes.

## Risks

- **Numbers change** on markdown weeks, on the phone, and wherever "short by" was shown.
  Each slice's stop lists a before/after for the current week on a copy of real data.
- **A second session works in the same files** (`lib/day_summary.py`,
  `lib/serving_ledger.py`, `templates/meal_planner.html`). Each slice starts from fresh
  `origin/main` and merges main again before its ship check.
- **Importing a markdown week into the ledger changes its day totals.** Not changed
  here. "Every surface agrees" holds before and after an import, not across one.
- **The phone's decoder.** Covered by the contract test and the stop described above.

## Not doing

- Editing targets in the app; targets that vary by weekday; ranges.
- The food log (what was eaten) joining planned totals. It only shares the target reader.
- Changing how a recipe gets its solid / rough / none label.
- Window versions of native screens (phase 2).

## Done means

- Every surface in "Surfaces" shows calories, protein, carbs and fat per day against
  whole-day targets, with the two flags, and a browser test proves it equals the source.
- No surface invents a target.
- One calculation, one target reader, one label rule, one rounding step.
- The golden flow's "check the plan against your goals" steps use `assert_same_totals`.
