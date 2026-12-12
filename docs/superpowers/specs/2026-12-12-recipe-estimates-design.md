# Recipe estimates — design

Supersedes the first draft of this spec ("nutrition trust"), which optimised for
hiding untrustworthy numbers. The goal is the opposite.

## Goal

**Every recipe shows a per-serving estimate, labelled solid or rough — never a blank.**
The planner assumes you eat one serving of what is planned and says what the day adds
up to and what it is short on. No logging is required to get that.

## Why it does not work today (measured 2026-12-12, live vault)

- 21 of the last 27 planned meals show no macros; 17 of 21 planned days total 0 kcal.
- 207 of 481 recipes are excluded by the trust gate.
- Cause: an ingredient is stored as free text and **re-guessed on every calculation**
  (which food, how many grams). A failed guess counts as zero, and a recipe with any
  doubt is hidden rather than shown as a rough figure.
- The food database is not the gap: 13,694 USDA foods are loaded locally.

## Design

### 1. Match once, save it

A new table `ingredient_match` stores, per distinct ingredient line:

| Column | Meaning |
|---|---|
| `line_key` | normalised `amount|unit|item` text (primary key) |
| `fdc_id` | the USDA food, or NULL for "counts as nothing" |
| `grams` | weight of the whole line as eaten |
| `basis` | `stated` / `converted` / `package` / `typical` / `guess` |
| `source` | `human` / `claude` |
| `model`, `prompt_version`, `created_at` | provenance |

Keyed by the line, not the recipe: the same line in two recipes is matched once, and
editing a line in Obsidian simply produces a new key (no staleness bookkeeping).

The engine checks this table first. A saved match replaces both guesses (food and
grams). No row → the existing deterministic path runs unchanged.

### 2. One cheap Claude call per recipe fills the table

Only lines the deterministic path cannot settle are sent (unresolved, flagged, or
out-of-bounds recipes). For each line, code retrieves the top USDA candidates from the
local store; Claude returns, as structured output:

- which candidate (by index) or "none of these" / "negligible"
- grams for the whole line, and the basis
- for a recipe with no serving count: servings, written with the existing
  `servings_inferred: true` flag

Claude never returns a calorie or macro. Code rejects any answer that fails a check —
index out of range, grams outside `fdc_local.validate_portion_grams`, grams over the
engine's per-line ceiling — and that line falls back to the deterministic path.

Cost shape: one pass over ~480 recipes with the cheapest current Claude model, then
one call per new or edited recipe. Runs from a script and at recipe save; never during
a page load (`lib/llm_gate` already enforces that).

### 3. A label instead of a gate

`nutrition_quality.estimate_label(recipe)` returns `solid`, `rough` or `none`, plus the
reasons:

- **solid** — every calorie-bearing line has grams, servings are stated, numbers are
  within the plausibility bounds.
- **rough** — a number exists but something is uncertain: a calorie-bearing line is
  missing, servings were inferred, a line rests on a `guess`, or the bounds are tripped.
- **none** — no usable number: nothing resolved, or the stored figure is known wrong
  (no serving count so it is a whole batch; more than a serving can hold). Named with the reason.

Every reader that excludes today — planner day row, suggester gap, plate rollup, print
page, week note, connector — **sums solid and rough alike** and shows a rough total
with a leading `~` and the reason on hover/in a note. Only `none` is left out and named.
Ranking by macro fit still prefers solid recipes.

### 4. The day view says what is missing

For each day: planned kcal and protein (one serving of each planned meal), compared
with the target for the slots that are planned (existing `load_slot_shares`), plus the
unplanned slots named. Example: "Dinner ~610 kcal, 45 g protein · dinner target 805 /
67 g · breakfast, lunch, snack not planned".

### 5. One writer

`lib/nutrition_store.py` produces the `nutrition_*` frontmatter fields for every save
path (extraction, API save, connector save, backfill), so a recipe saved through Claude
gets the same fields as an extracted one. Backfill covers recipes with no `source_url`.

## Not doing

- Scripting MyFitnessPal or any logging app; third-party recipe-analysis APIs.
- Error bands, release gates on a golden set, engine-version staleness tracking.
- Fibre / saturated fat (the local store has neither yet).

## How we will know it worked

Re-run the measurements above after the backfill: planned meals with a number (target:
all 27), recipes labelled solid / rough / none, and the seven recipes audited by hand
(the salmon dinner must count its salmon; four pitas must not weigh 600 g).
