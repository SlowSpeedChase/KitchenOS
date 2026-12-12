# Make calorie + macro planning functional and consistent

## Context

**The feature is built but does not work in practice.** Measured on the live vault and DB (read-only, 2026-12-12):

- **21 of the last 27 planned meals are excluded from daily totals.** 17 of 21 planned days show 0 kcal. No day since Nov 1 came within range of the 2300 kcal / 190 g protein target.
- Only **274 of 481 recipes (57%)** pass the trust gate; only **46** trusted recipes have ≥30 g protein.
- The calculation engine itself is sound in design (`lib/nutrition_engine.py`: USDA per-100g × grams, no LLM-invented numbers). The failures are around it.

Root causes found:

1. **Recipes saved through the API/connector never get `nutrition_coverage`.** `api_server.py:777` and `:871` write calories but not coverage, so the gate reads `None` → "low coverage" → excluded forever. `backfill_nutrition.py` skips any recipe with no `source_url`, so it never repairs them. This is why meals planned with Claude show nothing (Adobo Chicken Enchiladas, Creamy Cheesy Grits, Salmon With Baby Broccoli).
2. **Coverage counts lines, not food.** Salmon recipe: the salmon line (`2 × "6 oz fillet"`) resolves to 0 g, yet coverage is 0.88 → would pass, reporting 21 g protein for a salmon dinner. Missing the main protein costs the same as missing the cumin.
3. **Silent gram and match errors pass every check.** 4 pitas = 600 g (2,742 kcal, LLM-built portion ledger); "chicken broth" matched to a dry concentrate (104 g protein); 3 lb bone-in beef shank counted as all meat (77 g protein/serving); "amount unspecified" lines given full piece weights.
4. **Five different trust rules.** Planner day row (`serving_ledger.day_totals`, full gate), suggester gap (`meal_suggester.day_macro_gap`, no gate), freezer (bounds only), food log (no gate), engine `needs_review` (2500 kcal ceiling vs the gate's 1200). 110 recipes have `needs_review` and eligibility disagreeing.
5. **No way to know how accurate any number is.** The golden set is 7 recipes (3 of 7 miss ±15% on calories). Published nutrition from recipe pages is parsed (`recipe_sources._parse_nutrition`) then thrown away as prose.
6. **The plan is mostly one dinner per day but is compared to a whole-day target**, so it reads as failing even when correct. Per-slot shares already exist (`macro_targets.load_slot_shares`) but the day row does not use them.

Intended outcome: every planned meal shows a number with a known error band, or a named reason it cannot; every surface shows the same number.

## Recommendation — "the LLM reads, code computes, a test set grades"

The LLM never outputs a calorie or macro. It only turns messy ingredient text into structured facts that code can check, and it is graded against measured ground truth.

### Phase 0 — Fix the plumbing (small, immediate win)

- **One writer.** New `lib/nutrition_store.py` with `to_frontmatter(result)`; used by `backfill_nutrition.write_nutrition_to_file`, the three `extract_recipe.py` call sites, and `api_server.py` (`:777`, `:871`, `:4476`, `:4545`). Always writes coverage, review flag, unmatched, plus new `nutrition_serving_g`, `nutrition_engine_version`, `nutrition_inputs_hash`.
- **Backfill covers every recipe**, not just ones with `source_url`.
- **One gate, one reader.** `nutrition_quality.eligible_macros` becomes the only trust decision: route `day_macro_gap`, food-log recipe entries (`lib/food_log.py:377` area), freezer totals and `cook_now` through it. Engine `needs_review` is derived from the same function (remove the 2500 vs 1200 split).
- **Staleness is detectable.** A recipe whose ingredients/servings hash or engine version differs from the stamp is recomputed; a corpus test fails if any stale recipe exists.

### Phase 1 — Replace line-count coverage with checks that see the food

All deterministic, in `nutrition_engine` / `nutrition_quality`:

- **Blocking gap:** any unresolved line whose matched food is calorie-bearing (per-100g kcal above a floor, not a spice/"to taste") makes the recipe untrusted, regardless of line fraction. Same if the recipe's declared main protein has no resolved line.
- **Serving mass + energy density bounds:** store grams per serving; gate on plausible serving weight and whole-dish kcal/g. Catches wrong servings and 600 g pitas without any model.
- **Unit gaps closed in code first:** `can`/`bag`/`package` with standard sizes, `"6 oz fillet"` style units (`lib/units.py`, `config/piece_weights.json`).
- **Yield table:** edible fraction for bone-in/skin-on/peeled items and a consumed fraction for broth/marinade, as a small config table from USDA refuse data, applied like the existing frying-oil rule.

### Phase 2 — LLM as a structured line normaliser and auditor

One Claude call per recipe (cached), structured output only, pinned model ID, prompt version in the cache key. For each ingredient line it returns:

- `fdc_id` — must be one of the top-k candidates code retrieved from the local FDC store
- `grams` + `basis` (enum: stated weight / unit conversion / standard package / typical piece / unspecified)
- `state` (raw / cooked / dry), `edible_fraction`, `consumed_fraction`, each with an enum reason
- `sub_recipe` when the line is another vault recipe ("shredded adobo chicken")
- recipe-level `servings` + basis

What makes it science rather than opinion:

- **Closed world:** it can only pick offered IDs; grams must pass the existing `fdc_local.validate_portion_grams` band; fractions must fall inside the yield table's range. Anything else is rejected, not trusted.
- **Two independent estimates must agree.** Deterministic engine vs LLM-normalised result, per line. Within tolerance → accepted. Disagree → line flagged with both values in `/nutrition-review`.
- **External reference:** keep published nutrition from source pages as `published_*` frontmatter and compare automatically.
- **Measured error, with a release gate.** Grow `tests/golden/nutrition_golden.json` from 7 to 40+ (published values + ~10 of your own weighed staples). `scripts/validate_nutrition.py` reports median and 90th-percentile error per macro, per `basis` class. A prompt, model or engine change ships only if error does not regress (recorded responses replayed, so the ship check stays LLM-free).
- **The grade is computed, not asked for.** A/B/C comes from basis classes + agreement + bounds, and each grade carries the error band measured on the golden set. C is excluded and named.

### Phase 3 — Planning that reads correctly

- **One `day_nutrition(date)`** feeding planner, suggester, print, `/plan-week`, the connector's meal-plan tool and food-log comparisons.
- **Compare each planned slot to its slot share** (dinner 35% ≈ 805 kcal / 67 g protein) and show unplanned slots as "not planned", instead of 0 of 2300.
- **Show the band:** "780 ± 90 kcal · 52 g protein" for A/B; excluded meals named with the one line to fix.

### Order

Phase 0 and 1 ship together (0 alone would start trusting wrong numbers like the salmon). Then 2, then 3.

## Process notes

- Work in a `.worktrees/` branch off `origin/main` (the `~/Dev/KitchenOS` checkout is 6 commits behind; nutrition modules are unchanged in that gap).
- First step after approval: save this as the spec at `docs/superpowers/specs/2026-12-12-nutrition-trust-design.md`, then write the implementation plan, TDD per phase.
- Backfill must run from the main checkout (`require_food_store` guard) and backs up each recipe file.
- Deploying to the live API needs an explicit "ship it".

## Verification

- **Unit:** new tests beside `tests/test_nutrition_engine.py`, `test_nutrition_quality.py`, `test_backfill_nutrition.py`; one test asserting every nutrition writer emits the same key set.
- **Corpus, before/after:** rerun the read-only measurements from this review — eligible recipe count, excluded placements since Nov 1, the seven audited recipes (salmon must show its salmon; Arayes pitas ≈ 240 g; birria protein in bounds).
- **Accuracy:** `scripts/validate_nutrition.py` on the expanded golden set; record median / p90 error per macro as the baseline the gate enforces.
- **Consistency:** a test that planner day row, suggester gap, print page and connector meal plan return identical totals for one seeded week.
- **End to end:** `KITCHENOS_NO_LLM=1 python3.11 scripts/ship_check.py`, then open `/meal-planner` for the current week and confirm day totals, slot comparison and named exclusions.
