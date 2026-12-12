# The golden flow

**Status:** Screen details walked on 2026-12-11 against a scratch copy (week 2099-W45,
iPad portrait, touch mode).

The one journey KitchenOS must always get right: from an empty week and no idea what to
eat, to a week that is planned, shopped and cooked.

Every step has an ID. Tests name the step they prove, and a guard fails if a step has no
test. IDs are never reused. See
[the design spec](superpowers/specs/2026-12-11-e2e-coverage-and-golden-flow-design.md).

## Starting state

- The week has no meals planned.
- Macro targets exist (`My Macros.md`).
- The cooking schedule exists (time per day, gym and other commitments).
- The recipe library and the kitchen inventory have contents.

## Track A: plan with Claude chat

The user talks to Claude; Claude uses the KitchenOS connector.

| Step | The user does | Claude does (connector tool) | Saved |
|------|---------------|------------------------------|-------|
| GF-A1 | Asks for help planning the week | Reads targets and schedule (`get_nutrition_targets`, `get_schedule`) and the empty plan (`get_meal_plan`) | Nothing |
| GF-A2 | Says what they feel like, or nothing | Finds candidates (`search_recipes`, `use_it_up`, `find_recipes_by_ingredients`) and proposes meals that fit the day's time and targets | Nothing |
| GF-A3 | Agrees to meals | Adds each one (`add_meal_to_plan`) | A planned cook per meal; the week's plan file is rewritten |
| GF-A4 | Opens the planner | — | Nothing. The screen shows every agreed meal in its day and slot, and each day's calories and macros. Targets are not shown on the planner yet |

## Track B: plan by hand

| Step | The user does | The screen shows | Saved |
|------|---------------|------------------|-------|
| GF-B1 | Opens the planner on the empty week | Seven empty days, each with four empty slots (`+`). Every day's total reads `—`. Targets are not shown on the planner yet | Nothing |
| GF-B2 | Searches or browses the recipe library | The recipe library is already on screen (a bottom shelf in portrait). Typing in its search box narrows it to matching recipes, each with calories and macros per serving | Nothing |
| GF-B3 | Places a recipe on a day and slot | The meal's card in that slot; that day's totals move | A planned cook; the week's plan file is rewritten |
| GF-B4 | Repeats until the week is full, moving a meal if a day is over | Each move shows in both the old and new day totals | The cook's date and slot change |

## Shared tail

| Step | The user does | The screen shows | Saved |
|------|---------------|------------------|-------|
| GF-T1 | Opens the shopping list | The list builds itself when the plan changes. Items for the planned meals, minus what the kitchen already has, which is listed apart. "Generate shopping list" only shows for a week with no list | The week's shopping list |
| GF-T2 | Ticks an item off | The item shown as bought | The item's checked state |
| GF-T3 | Marks a planned meal cooked | Tap the meal's card, then Mark cooked 🍳. The app asks to confirm (it takes the ingredients out of the inventory). Known gap: the card shows no cooked marker, and its sheet still offers Mark cooked | A ledger row with the servings produced |
| GF-T4 | Places the servings (eat now, fridge, freezer) | One serving goes to its slot when the meal is planned. The rest are frozen by accepting "Freeze the other N servings of …?" right after Mark cooked, or later from the card's sheet, Freeze the rest ❄️ (N). Frozen servings appear in the freezer tab | Placements for each serving |
| GF-T5 | Records how it went | The verdict on the card | The verdict on the cook and on the recipe note |

## The rolling window

"The week" in the steps above means an ISO week today. A "next 7 days" window (today plus
six) is being added surface by surface. Where a step's surface shows the window, the test
for that step also proves every part of the screen and the saved data covers the same
seven dates. The window is the default on the planner and the shopping list (decided
2026-12-11); each step is reworded from "the week" when its surface gains the window.

## Not on the golden flow

Covered by shallow tests, not here: adding recipes, receipts and inventory upkeep, the
nutrition dashboard and review, the cooking packet, printing, system health, and the
built-in command bar.

## Changing this document

A new step needs a new ID and a test in the same change. Removing a step retires its ID.
