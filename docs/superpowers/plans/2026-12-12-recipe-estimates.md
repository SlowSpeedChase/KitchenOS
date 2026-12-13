# Recipe Estimates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every recipe shows a per-serving estimate labelled solid or rough, and the
planner totals what is planned and says what the day is short on.

**Architecture:** A saved per-line match (`ingredient_match` table) is consulted before
the engine guesses. One Claude call per recipe fills it for lines the deterministic path
cannot settle; code validates every answer and does all arithmetic. The exclusion gate
becomes a label that readers display instead of dropping the recipe.

**Tech Stack:** Python 3.11, pytest, SQLite via `lib/inventory_db.py`, `anthropic` SDK
(already a dependency). Worktree `.worktrees/nutrition-trust`, branch `feat/nutrition-trust`.

Spec: `docs/superpowers/specs/2026-12-12-recipe-estimates-design.md`.

## Global Constraints

- Claude never outputs a calorie or macro; it picks a candidate index and a gram weight.
- No LLM call inside a page render (`lib/llm_gate.allowed()` before every call).
- Tests never call a model: the matcher takes an injectable `ask` function.
- `lib/frontmatter.scalar()` for every string written to frontmatter; a new key is added
  to `lib/recipe_schema.py` in the same commit.
- All SQLite access through `lib/inventory_db.py`; recipe writes through `lib/backup`.
- Run tests with `~/Dev/KitchenOS/.venv/bin/python -m pytest`, cwd = the worktree.
- The matching pass over the live vault, the backfill, and the deploy each need the
  user's explicit go-ahead.

## Already done on this branch

- `d1bb6c3` — engine reports `blocking` (calorie-bearing lines with no grams) and `serving_grams`.
- `19ff4c2` — units that state a weight ("6 oz fillet"), default can sizes, bone-in edible share.
- Parked in `git stash` ("interrupted task-3 gate edits"): reuse the `day_macro_gap` and
  `food_log` hunks in Task 4; drop the rest.

## File map

| File | Responsibility |
|---|---|
| `lib/ingredient_match.py` (new) | `line_key`, get/put on the `ingredient_match` table |
| `lib/inventory_db.py` | Table schema |
| `lib/nutrition_engine.py` | Consult a saved match before guessing |
| `lib/line_matcher.py` (new) | Build the request, validate Claude's answer, store matches |
| `prompts/line_matching.py` (new) | The prompt and JSON schema, with `PROMPT_VERSION` |
| `scripts/match_recipes.py` (new) | Run the matcher over recipes that need it (`--dry-run`) |
| `lib/nutrition_quality.py` | `estimate_label`; `macro_eligible` kept for ranking |
| `lib/nutrition_store.py` (new) | The one writer of `nutrition_*` frontmatter |
| `lib/serving_ledger.py`, `lib/meal_nutrition.py`, `lib/meal_suggester.py`, `lib/food_log.py` | Sum rough estimates instead of excluding |
| `lib/week_view.py`, `lib/print_week.py`, `templates/meal_planner.html`, `mcp_server.py` | Show `~` and the reason; day summary line |
| `lib/day_summary.py` (new) | Planned vs slot target, unplanned slots |
| `scripts/estimate_report.py` (new) | Read-only before/after measurement |

---

### Task 1: Saved matches, consulted first

**Files:** Create `lib/ingredient_match.py`; Modify `lib/inventory_db.py`,
`lib/nutrition_engine.py`, `config/piece_weights.json` (pita 60, naan 90);
Test `tests/test_ingredient_match.py`

**Interfaces — Produces:**

```python
BASES = ("stated", "converted", "package", "typical", "guess")

def line_key(amount, unit, item) -> str
    # lower-cased, whitespace-collapsed "amount|unit|item"; amount via units.parse_amount_to_float

def get(amount, unit, item) -> dict | None
    # {"fdc_id": int | None, "grams": float, "basis": str, "source": "human" | "claude"}

def put(amount, unit, item, *, fdc_id, grams, basis, source, model="", prompt_version="") -> None
    # a "human" row is never overwritten by a "claude" row
```

Engine: at the top of the per-line loop, `saved = ingredient_match.get(...)` (only when
`use_cache`). If present: `fdc_id is None` → the existing negligible branch; otherwise
load the food by id (`fdc_local.record_by_id(conn, fdc_id)`, new, same dict shape as
`resolve_local`), use `saved["grams"]` with method `saved_match`, confidence 0.9 (human
1.0), `needs_review = basis == "guess"`. Frying and edible-share rules are *not* applied
on top — the saved grams are already "as eaten".

- [ ] **Step 1: Failing tests** — `test_line_key_ignores_case_and_spacing`,
  `test_put_then_get_round_trips`, `test_claude_does_not_overwrite_human`,
  `test_engine_uses_saved_match_over_its_own_guess` (seed a tiny FDC store as
  `tests/test_fdc_resolve_modifiers._store` does; "2 | 6 oz fillet | atlantic salmon"
  with a saved 340 g match yields salmon calories), `test_saved_negligible_contributes_zero_and_is_not_blocking`,
  `test_no_saved_match_falls_through_unchanged`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run with
  `tests/test_nutrition_engine.py tests/test_nutrition_trust.py tests/test_inventory_db.py` → PASS.
- [ ] **Step 5:** Commit `feat(nutrition): saved per-line matches, consulted before guessing`.

### Task 2: The matcher

**Files:** Create `prompts/line_matching.py`, `lib/line_matcher.py`,
`scripts/match_recipes.py`; Tests `tests/test_line_matcher.py`, `tests/test_match_recipes.py`

**Interfaces — Produces:**

```python
# lib/line_matcher.py
def lines_needing_match(result) -> list[IngredientNutrition]
    # unresolved, needs_review, or food confidence < 0.5; never a line with a saved match
def build_request(title, servings, lines, conn, k=8) -> dict
    # {"title", "servings", "lines": [{"n", "text", "candidates": [{"i", "description", "kcal_100g"}]}]}
def validate(answer: dict, request: dict) -> tuple[list[dict], list[str]]
    # accepted rows ready for ingredient_match.put, and human-readable rejections
def match_recipe(title, ingredients, servings, *, ask=None, dry_run=False) -> dict
    # {"sent": n, "accepted": n, "rejected": [...], "servings": int | None}
```

Answer schema (structured output), per line: `n` (int), `choice` (candidate index,
`"none"` or `"negligible"`), `grams` (number), `basis` (one of `BASES`). Recipe level:
`servings` (int or null) only when the request's `servings` was null.

Validation rules, each with a test: unknown `n` → reject; `choice` out of range →
reject; `"none"` → no row; `"negligible"` → row with `fdc_id=None, grams=0`; grams ≤ 0
or > `nutrition_engine.MAX_INGREDIENT_GRAMS` → reject; grams fail
`fdc_local.validate_portion_grams(item, unit, grams / amount, per_100g)` → reject;
`basis` not in `BASES` → reject; servings not an int in 1–48 → ignored.

`ask` defaults to a Claude call (cheapest current model, pinned by ID in
`prompts/line_matching.MODEL`; read the `claude-api` skill before writing it), guarded
by `llm_gate.allowed()`. Tests pass a fake `ask`.

`scripts/match_recipes.py [--dry-run] [--limit N] [--recipe NAME]`: for each recipe,
run the engine offline; if it has lines needing a match, call `match_recipe`; print one
line per recipe (sent / accepted / rejected) and a total. `--dry-run` prints the
requests it would send and makes no call and no write. Refuses to run on an empty food
store (`backfill_nutrition.require_food_store`).

- [ ] Steps: failing tests → FAIL → implement → PASS → commit
  `feat(nutrition): Claude line matcher with validated answers`.

### Task 3: One writer, backfill everything

**Files:** Create `lib/nutrition_store.py`; Modify `backfill_nutrition.py`,
`extract_recipe.py` (3 sites), `api_server.py` (2 save sites),
`templates/recipe_template.py`, `lib/recipe_schema.py`; Test `tests/test_nutrition_store.py`

```python
def fields(result) -> dict
    # nutrition_calories/protein/carbs/fat, nutrition_source, nutrition_confidence,
    # nutrition_coverage, nutrition_needs_review, nutrition_gaps (int),
    # nutrition_serving_g, nutrition_unmatched (omitted when empty)
def apply(recipe_data: dict, result) -> None      # save paths; escalates needs_review only
```

- `collect_recipes_needing_backfill` drops the `source_url` requirement.
- Save paths call the matcher after the first engine run when `llm_gate.allowed()`,
  then recompute once.
- Tests: `test_fields_has_the_full_key_set`, `test_template_renders_every_store_key`,
  `test_schema_knows_every_store_key`, `test_api_saved_recipe_has_coverage`,
  `test_recipe_without_source_url_is_backfilled`.
- [ ] Steps: failing tests → FAIL → implement → PASS → commit
  `feat(nutrition): one writer for recipe nutrition fields`.

### Task 4: A label instead of a gate

**Files:** Modify `lib/nutrition_quality.py`, `lib/serving_ledger.py` (`recipe_macros`,
`day_totals`), `lib/meal_nutrition.py`, `lib/meal_suggester.py`, `lib/food_log.py`,
`lib/recipe_index.py`; Tests `tests/test_nutrition_quality.py`, `tests/test_nutrition_trust.py`,
`tests/test_serving_ledger.py`, `tests/test_meal_nutrition.py`

```python
def estimate_label(recipe: dict) -> tuple[str, list[str]]
    # ("solid" | "rough" | "none", reasons). "none" only for no_nutrition.
    # rough reasons: low_coverage, servings_unknown, servings_inferred, caloric_gap,
    # energy_density_impossible, and the implausible() codes.
def label_macros(macros: dict | None) -> tuple[str, list[str]]   # recipe_macros-shaped; None → ("none", ["missing"])
```

- `day_totals`: sum every recipe whose label is not `none`; each day gains
  `rough: [name, ...]` beside `excluded` (now only `none` recipes); `incomplete` is
  True when either list is non-empty.
- `meal_nutrition`: same — sub-rows carry `label`; `incomplete` when any is not solid.
- `day_macro_gap`: sums solid and rough; returns `rough` and `excluded` lists.
- `food_log.recipe_nutrition`: returns numbers for solid and rough, with
  `"label"` in the dict; `None` only for `none`.
- `macro_eligible` stays, unchanged in meaning, used only for *ranking* (suggester,
  cook-now protein sort) — prefer solid, never hide rough.
- **Changed during implementation:** a *known-wrong* number is `none`, not `rough` —
  `servings_unknown` (a whole batch), `kcal_too_high`, `protein_too_high`,
  `protein_share_impossible`, `energy_density_impossible`. It is left out of totals and
  named with its reason. Summing a 3009 kcal "serving" with a `~` in front would
  reintroduce the 6018 kcal day the bounds were written to stop. Uncertain numbers
  (`low_coverage`, `caloric_gap`, `kcal_too_low`, `servings_inferred`) are `rough` and
  counted. The matcher supplies missing serving counts, so the first case shrinks.
- [ ] Steps: failing tests (rewrite the existing exclusion assertions to the new
  contract; list each changed test in the commit body) → FAIL → implement → PASS →
  commit `feat(nutrition): label estimates solid/rough instead of excluding them`.

### Task 5: Show it

**Files:** Create `lib/day_summary.py`; Modify `lib/week_view.py`, `lib/print_week.py`,
`templates/meal_planner.html`, `mcp_server.py` (`get_meal_plan`), `api_server.py`
(week-board payload); Tests `tests/test_day_summary.py`, `tests/test_week_view.py`,
`tests/test_print_week.py`, one e2e in `tests/e2e/`

```python
def day_summary(day_totals_row: dict, planned_slots: set[str], targets, shares) -> dict
    # {"calories", "protein", "rough": bool,
    #  "target": {"calories", "protein"}   # sum of the planned slots' shares
    #  "short": {"calories", "protein"}    # max(0, target - planned)
    #  "unplanned": ["breakfast", ...]}
```

- Planner totals cell, week note, print page and connector render
  `~610 kcal · 45 g protein` (`~` only when rough), the slot target, what is short, and
  the unplanned slots. A rough recipe is named with its first reason in plain words
  ("servings guessed", "missing: salmon").
- [ ] Steps: failing tests → FAIL → implement → PASS → commit
  `feat(planner): day summary — estimate, slot target, what's missing`.

### Task 6: Measure, document, hand over

- [ ] `scripts/estimate_report.py` (read-only): label histogram, planned meals with a
  number since a date, the seven audited recipes. Run before and after with
  `KITCHENOS_DB=~/Dev/KitchenOS/data/kitchenos.db`.
- [ ] `scripts/match_recipes.py --dry-run` on the live vault: report how many recipes
  and lines would be sent.
- [ ] Docs: `CLAUDE.md` invariants (one writer; saved match outranks every guess;
  rough is shown, never hidden — replaces the "excluded and named" wording for
  `meal_nutrition` / `day_totals`), `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`.
- [ ] Full unit suite green; push; draft PR.
- [ ] **Stop for the user**, in this order: (1) run the matching pass for real — it
  calls Claude for ~200 recipes; (2) `backfill_nutrition.py --force` on the live vault
  (backs up every file); (3) merge and deploy.

## Self-review

- Spec §1 → Task 1; §2 → Task 2; §3 → Task 4; §4 → Task 5; §5 → Task 3; measurement → Task 6.
- Types: `BASES`, `line_key`, `estimate_label`, `label_macros`, `day_summary` are each
  defined once and used under the same name in later tasks.
- Risk called out for review: Task 4 deliberately reverses a documented invariant
  (exclude-and-name). The old behaviour is why 21 of 27 planned meals show nothing.
