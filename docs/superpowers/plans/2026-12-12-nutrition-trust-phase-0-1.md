# Nutrition Trust — Phase 0 + 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every recipe's stored macros are written by one writer, judged by one gate, and
refused when a calorie-bearing ingredient is missing — so planned meals stop vanishing
from day totals and stop showing numbers that omit the main protein.

**Architecture:** `lib/nutrition_store.py` becomes the only producer of `nutrition_*`
frontmatter fields (all four save paths call it). `nutrition_engine` reports two new
facts — blocking gaps and grams per serving — and `nutrition_quality.macro_eligible`
is the only trust decision, read by planner, suggester, freezer, food log and cook-now.

**Tech Stack:** Python 3.11, pytest. No new dependencies. Worktree
`.worktrees/nutrition-trust`, branch `feat/nutrition-trust`.

Spec: `docs/superpowers/specs/2026-12-12-nutrition-trust-design.md`. Phases 2 (LLM line
normaliser) and 3 (slot targets, error bands) get their own plans after this lands.

## Global Constraints

- The LLM never outputs a calorie or macro. Nothing in this plan adds an LLM call.
- `lib/frontmatter.scalar()` is the only way to write a string into frontmatter.
- A new frontmatter key goes into `lib/recipe_schema.py` in the same commit that writes it.
- Recipe files are written through `backup.create_backup` / `backup.write_note`.
- All SQLite access through `lib/inventory_db.py`.
- Tests never touch the live DB or vault (autouse fixtures in `tests/conftest.py`).
- Run tests with `.venv/bin/python -m pytest` from the main checkout's venv
  (`~/Dev/KitchenOS/.venv/bin/python`), cwd = the worktree.
- Backfilling the live vault and deploying both need the user's explicit go-ahead.

## Measured baseline (2026-12-12, live vault, read-only)

| Measure | Value |
|---|---|
| Recipes passing `macro_eligible` | 274 / 481 |
| Placements since 2026-11-01 excluded from day totals | 21 / 27 |
| Recipes with `nutrition_coverage` absent | 19 |
| Salmon With Baby Broccoli And Rice | 383 kcal, 21 g protein, salmon line = 0 g |
| Arayes | 1248 kcal, 4 pitas = 600 g |
| Beef Birria | 77 g protein / serving (bone-in shank counted whole) |

## File map

| File | Responsibility |
|---|---|
| `lib/nutrition_store.py` (new) | Engine result → frontmatter fields; inputs hash; engine version; staleness |
| `lib/nutrition_engine.py` | Adds `blocking`, `serving_grams`; sized units; default can; edible fraction |
| `lib/nutrition_quality.py` | The gate: adds `caloric_gap`, `energy_density_impossible`; owns the kcal bounds |
| `config/yield_factors.json` (new) | Edible fraction for bone-in cuts (hand-correctable) |
| `config/piece_weights.json` | Adds pita, tortilla-class pieces missing today |
| `backfill_nutrition.py` | Uses the store; covers recipes with no `source_url`; `--stale` |
| `extract_recipe.py`, `api_server.py` | Save paths call `nutrition_store.apply` |
| `templates/recipe_template.py`, `lib/recipe_schema.py` | New keys rendered and declared |
| `lib/meal_suggester.py`, `lib/serving_ledger.py`, `lib/food_log.py`, `lib/recipe_index.py` | Readers go through the gate |
| `scripts/nutrition_trust_report.py` (new) | The read-only before/after measurement |

---

### Task 1: Engine reports blocking gaps and serving grams

**Files:** Modify `lib/nutrition_engine.py`; Test `tests/test_nutrition_trust.py` (new)

**Interfaces — Produces:**
- `RecipeNutritionResult.blocking: list[str]` — item text of every non-negligible line
  that resolved to a food with `per_100g.calories >= BLOCKING_KCAL_100G` (40) but got no
  grams, or weighed over `MAX_INGREDIENT_GRAMS`. Food-not-found lines are *not* blocking
  (unknown, already counted by coverage).
- `RecipeNutritionResult.serving_grams: float` — eaten grams of all resolved lines ÷ servings.
- `needs_review` is also True when `blocking` is non-empty.

- [ ] **Step 1: Failing tests** — fake `_resolve_food` / `_resolve_grams` with monkeypatch:

```python
def _fake(monkeypatch, foods, grams):
    monkeypatch.setattr(ne, "_resolve_food",
        lambda item, **kw: ({"source": "fdc", "source_id": "1", "description": item,
                             "per_100g": foods[item], "portions": [],
                             "density_g_per_ml": None}, 0.85, "fdc-local"))
    monkeypatch.setattr(ne, "_resolve_grams",
        lambda amount, unit, item, record, **kw: grams[item])

def test_unresolved_caloric_line_is_blocking(monkeypatch):
    foods = {"salmon": dict(calories=208, protein=20, carbs=0, fat=13),
             "rice": dict(calories=130, protein=3, carbs=28, fat=0)}
    grams = {"salmon": units.GramResult(0.0, "unresolved", 0.0, True, note="unit"),
             "rice": units.GramResult(400.0, "volume_density", 0.9, False)}
    _fake(monkeypatch, foods, grams)
    r = ne.calculate_recipe_nutrition(
        [{"item": "salmon", "amount": 2, "unit": "6 oz fillet"},
         {"item": "rice", "amount": 2, "unit": "cup"}], 2)
    assert r.blocking == ["salmon"]
    assert r.needs_review is True

def test_unresolved_noncaloric_line_is_not_blocking(monkeypatch): ...  # water, 0 kcal
def test_serving_grams_is_eaten_mass_per_serving(monkeypatch): ...    # 400 g / 2 = 200.0
```

- [ ] **Step 2:** Run `pytest tests/test_nutrition_trust.py -v` → FAIL (`blocking` missing).
- [ ] **Step 3:** Add the two dataclass fields; in the unresolved branch append to
  `blocking` when `float(per_100g.get("calories") or 0) >= BLOCKING_KCAL_100G and not
  is_negligible`; accumulate `eaten_total += eaten_g`; set
  `serving_grams=round(eaten_total / servings_used, 1)`; OR `bool(blocking)` into `needs_review`.
- [ ] **Step 4:** Run the file + `tests/test_nutrition_engine.py` → PASS.
- [ ] **Step 5:** Commit `feat(nutrition): engine reports blocking gaps and serving grams`.

### Task 2: Close the unit gaps that zero out main ingredients

**Files:** Modify `lib/nutrition_engine.py`, `config/piece_weights.json`; Create
`config/yield_factors.json`; Test `tests/test_nutrition_trust.py`

**Interfaces — Produces (all inside `_resolve_grams` / the line loop):**
- `_sized_unit_grams(amount, unit)` — unit text that *is* a weight: `"6 oz fillet"`,
  `"8-ounce"`, `"200 g pack"` → `qty × size`, method `stated_weight`, confidence 0.95.
- `_can_size_grams` falls back to `DEFAULT_CAN_OZ = 15` when the unit is can/tin and no
  size is stated: method `can_default`, confidence 0.5, `needs_review=True`.
- `edible_fraction(item) -> tuple[float, str] | None` from `config/yield_factors.json`,
  applied to eaten grams like the frying rule; the line is marked `needs_review` with a note.

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("amount,unit,want", [
    (2, "6 oz fillet", 2 * 6 * 28.3495), (1, "8-ounce", 8 * 28.3495),
    (1, "200 g pack", 200.0), (2, "cup", None), (1, "whole", None)])
def test_sized_unit(amount, unit, want): ...

def test_can_without_size_assumes_15_oz_and_flags(): ...   # 425 g, needs_review True
def test_can_drained_default(): ...                         # 425 * 0.6
def test_bone_in_cut_counts_edible_share(): ...             # "bone-in chicken thighs" -> 0.75
def test_boneless_is_untouched(): ...                       # None
def test_pita_piece_weight(): ...                           # lookup_piece_weight("pita") == 60
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. `config/yield_factors.json`:

```json
{
  "_comment": "Edible share of a cut bought with bone. Approximations of USDA SR refuse figures; hand-correctable. First matching pattern wins. Skipped when the line says boneless.",
  "rules": [
    {"pattern": "\\bshanks?\\b", "edible": 0.62, "why": "shank, bone-in"},
    {"pattern": "\\b(drumsticks?|wings?)\\b", "edible": 0.66, "why": "drumstick/wing, bone-in"},
    {"pattern": "\\bwhole chicken\\b", "edible": 0.68, "why": "whole bird"},
    {"pattern": "\\b(spare ?ribs?|short ribs?|back ribs?|oxtails?)\\b", "edible": 0.65, "why": "ribs/oxtail, bone-in"},
    {"pattern": "\\bbone[- ]in\\b", "edible": 0.78, "why": "bone-in cut"}
  ]
}
```

  `piece_weights.json`: add `"pita": 60`, `"naan": 90`, `"flour tortilla": 45`.
- [ ] **Step 4:** Run file + `tests/test_nutrition_engine.py tests/test_nutrition_numbers.py` → PASS.
- [ ] **Step 5:** Commit `feat(nutrition): sized units, default can, bone-in edible share`.

### Task 3: One gate

**Files:** Modify `lib/nutrition_quality.py`, `lib/nutrition_engine.py`,
`lib/serving_ledger.py` (`recipe_macros`, freezer), `lib/recipe_index.py`,
`lib/meal_suggester.py` (`day_macro_gap`), `lib/food_log.py` (`recipe_nutrition`);
Tests `tests/test_nutrition_quality.py`, `tests/test_nutrition_trust.py`

**Interfaces — Produces:**
- `macro_eligible(recipe)` reads two more optional keys: `nutrition_gaps` (int) → reason
  `"caloric_gap"` when > 0; `nutrition_serving_g` (float) → reason
  `"energy_density_impossible"` when `kcal / grams > MAX_KCAL_PER_G` (9.0, pure fat).
  Absent keys add no reason (a recipe not yet re-derived is judged on the old rules).
- `recipe_macros()` and the recipe index carry `gaps` / `nutrition_gaps` and
  `serving_g` / `nutrition_serving_g`; `eligible_macros` forwards them.
- `nutrition_engine.KCAL_SANITY_RANGE` is defined from
  `nutrition_quality.MIN_KCAL_PER_SERVING / MAX_KCAL_PER_SERVING`.
- `day_macro_gap` skips ineligible recipes and returns them in a new `"excluded"` list.
- `food_log.recipe_nutrition` returns `None` for an ineligible recipe (caller already
  handles `None` as "recipe has no nutrition data").
- Freezer totals use `eligible_macros`.

- [ ] **Step 1: Failing tests** — `test_caloric_gap_is_ineligible`,
  `test_energy_density_over_nine_is_ineligible`, `test_absent_new_keys_add_no_reason`,
  `test_day_macro_gap_excludes_untrusted_recipe`, `test_engine_and_gate_share_kcal_bounds`,
  `test_food_log_recipe_nutrition_refuses_untrusted`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run
  `tests/test_nutrition_quality.py tests/test_meal_suggester.py tests/test_serving_ledger.py
  tests/test_meal_nutrition.py tests/test_food_log*.py tests/test_cook_now.py` → PASS.
- [ ] **Step 5:** Commit `feat(nutrition): one trust gate for every reader`.

### Task 4: One writer

**Files:** Create `lib/nutrition_store.py`; Modify `backfill_nutrition.py`,
`extract_recipe.py` (3 sites), `api_server.py` (2 save sites),
`templates/recipe_template.py`, `lib/recipe_schema.py`; Test `tests/test_nutrition_store.py`

**Interfaces — Produces:**

```python
ENGINE_VERSION = 2          # bump whenever a change can move a stored number

def inputs_hash(ingredients: list[dict], servings) -> str   # sha1[:12] of amount|unit|item lines + servings
def fields(result, ingredients, servings) -> dict            # the full nutrition_* key set, plain values
def apply(recipe_data: dict, result, ingredients=None) -> None  # save paths: mutate recipe_data
def is_stale(frontmatter: dict, ingredients, servings) -> bool
```

`fields` keys: `nutrition_calories, nutrition_protein, nutrition_carbs, nutrition_fat,
nutrition_source, nutrition_confidence, nutrition_coverage, nutrition_needs_review,
nutrition_unmatched (omitted when empty), nutrition_gaps, nutrition_serving_g,
nutrition_engine_version, nutrition_inputs_hash`.

- [ ] **Step 1: Failing tests** — `test_fields_has_the_full_key_set`,
  `test_inputs_hash_changes_with_amount_and_servings`, `test_inputs_hash_ignores_order_of_dict_keys`,
  `test_is_stale_on_version_or_hash_mismatch`, `test_apply_escalates_needs_review_only`,
  `test_template_renders_every_store_key` (render `format_recipe_markdown`, parse with
  `yaml.safe_load`, assert every `fields` key present), `test_schema_knows_every_store_key`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement; replace the hand-written blocks at
  each save site with `nutrition_store.apply(recipe_data, nutrition_result, ingredients)`.
  The third `extract_recipe.py` site writes legacy `calories`/`protein_g` keys the template
  never reads — replace with `apply`. `write_nutrition_to_file` builds its `updates` from
  `fields`. **Step 4:** Run `tests/test_nutrition_store.py tests/test_backfill_nutrition.py
  tests/test_recipe_template.py tests/test_api_endpoints.py tests/test_recipe_schema*.py` → PASS.
- [ ] **Step 5:** Commit `feat(nutrition): one writer for recipe nutrition fields`.

### Task 5: Backfill reaches every recipe; staleness; measurement

**Files:** Modify `backfill_nutrition.py`; Create `scripts/nutrition_trust_report.py`;
Tests `tests/test_backfill_nutrition.py`, `tests/test_nutrition_trust_report.py`

- `collect_recipes_needing_backfill(recipes_dir, force=False, stale=False)` — drops the
  `source_url` requirement; `stale=True` selects recipes where `nutrition_store.is_stale`.
- CLI flag `--stale`.
- `scripts/nutrition_trust_report.py` — read-only: eligible count, reason histogram,
  excluded placements since a date, and `--recompute` to show what a backfill *would*
  produce without writing (offline, `resolution_provider="none"`).

- [ ] Steps: failing tests (`test_recipe_without_source_url_is_collected`,
  `test_stale_selects_only_mismatched`, report smoke test on a tmp vault) → FAIL →
  implement → PASS → commit `feat(nutrition): backfill every recipe, --stale, trust report`.

### Task 6: Measure, document, full suite

- [ ] Run `scripts/nutrition_trust_report.py --recompute` against the live vault/DB
  (read-only; `KITCHENOS_DB=~/Dev/KitchenOS/data/kitchenos.db`). Record before/after in the
  PR body; explain every recipe that *lost* eligibility.
- [ ] `CLAUDE.md`: new invariant — nutrition fields have one writer (`nutrition_store`) and
  one gate (`nutrition_quality`); a caloric line with no grams blocks the recipe.
  `docs/ARCHITECTURE.md` module map; `docs/OPERATIONS.md` `--stale` and the report.
- [ ] Full unit suite: `.venv/bin/python -m pytest -q -x --ignore=tests/e2e` → green.
- [ ] Commit, push, open a draft PR.
- [ ] **Stop for the user:** live-vault backfill (`backfill_nutrition.py --force`, from the
  main checkout after merge) and deploy each need an explicit go-ahead.

## Self-review

- Spec Phase 0 "one writer / backfill all / one gate / staleness" → Tasks 4, 5, 3, 4+5.
- Spec Phase 1 "blocking gap / serving mass + energy density / unit gaps / yield table" →
  Tasks 1, 3, 2, 2. Serving-*weight* bounds are deferred: only the physically impossible
  density (> 9 kcal/g) is gated now; a weight band needs the corpus distribution from
  Task 6 before a number is chosen. "Main protein has no resolved line" is covered by the
  blocking-gap rule (a named protein resolves to a caloric food).
- Broth → dry concentrate and other wrong-food matches are Phase 2 (agreement check).
