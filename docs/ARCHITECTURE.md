# KitchenOS Architecture

KitchenOS is a local-first kitchen operating system: a synchronous Flask API
(port 5001, run as the `com.kitchenos.api` LaunchAgent on the Mac mini) sits in
front of an Obsidian vault and a SQLite database, with a native iOS 27 /
macOS 27 app (`KitchenOSKit` + `KitchenOSSiri`) as the on-device client. AI is
hybrid, not a single model: local Ollama (`mistral:7b`) handles recipe
extraction, nutrition resolution, and seasonal matching; the Claude API is
load-bearing for receipt parsing and meal suggestions/resolvers/tasks when
`ANTHROPIC_API_KEY` is set; OpenAI Whisper is the transcript fallback; and the
native app additionally uses on-device Apple Foundation Models. This document
is the "what exists" reference — for the full route/tool list see
`docs/API.md`, and for install/restart/deploy operations see
`docs/OPERATIONS.md`.

## Extraction pipeline

Recipe extraction is a synchronous, single-process pipeline invoked from the
CLI (`extract_recipe.py`) — the `/extract` and `/reprocess` API routes do
**not** run this in-process; they `subprocess` out to `extract_recipe.py` and
return once it exits. Flow:

```
YouTube/Instagram/web URL → extract_recipe.py
    ↓
main.py: route_url() picks the pipeline — 'instagram' → extract_single_instagram_recipe,
          'web' → extract_single_web_recipe, 'youtube' (also bare video IDs) →
          extract_single_recipe, which fetches metadata + transcript + first comment
    ↓
recipe_sources.py:
  1. find_recipe_link() → scrape_recipe_from_url()
  2. parse_recipe_from_description()
  2.5a. find_recipe_link(comment) → scrape_recipe_from_url()
  2.5b. parse_recipe_from_description(comment)
  3. search_creator_website() → scrape_recipe_from_url()
  4. extract_recipe_with_ollama() (fallback, includes comment as context)
    ↓
extract_cooking_tips() (if webpage/description/comment source)
    ↓
validate_ingredients() (repair AI extraction errors)
    ↓
match_ingredients_to_seasonal() (Ollama fuzzy match → seasonal_ingredients, peak_months)
    ↓
calculate_recipe_nutrition() (nutrition_engine: resolve food → grams → per_100g×grams/100)
    ↓
download_image() (website image or YouTube thumbnail → Recipes/Images/)
    ↓
template → Obsidian markdown file
```

Transcript fetch falls back YouTube captions → Whisper (`OPENAI_API_KEY`) →
description-only if both fail. Instagram Reels get metadata + audio via
`yt-dlp` and feed the caption + a Whisper transcript to the same pipeline.
`batch_extract.py` (the hourly LaunchAgent) drives this same pipeline in bulk
from an iOS Reminders list, not through the API.

## Web/API tier

The API is a **synchronous Flask app** (`api_server.py`) — 91
`@app.route` decorators across 82 unique literal paths (measured from current
source), spanning recipe CRUD/extraction, meal plans, shopping
lists, inventory, receipts, the meal planner UI, the serving-ledger board
(`/api/cooks`, `/api/placements`, `/api/week-board/<week>`), the interactive
recipe detail page (`/recipe/<name>`, live ingredient scaling), and the
nutrition review UI (`/nutrition-review`, `/api/nutrition-review/*`), served
synchronously with no async framework or job-orchestration layer in front of
it. It runs as the `com.kitchenos.api` LaunchAgent on port 5001.
`/extract` and `/reprocess` subprocess out to `extract_recipe.py` (see
above) rather than running extraction in-process; most other routes read and
write the vault and `data/kitchenos.db` directly.

The shared **HTTPS home gateway** exposes the public origin
(`https://chases-mac-mini.taila69703.ts.net:8445`) for remote callers — the iOS
Shortcut and native iOS app. The local MCP server and macOS app retain
loopback HTTP. `lib/web_origin.py` resolves every generated public URL from
`KITCHENOS_WEB_BASE_URL`, legacy `KITCHENOS_API_BASE`, then the canonical
origin. When `KITCHENOS_API_TOKEN` is set,
remote (non-localhost) callers of the Siri-facing endpoints (`/api/recipes`,
`/api/recipes/<name>`, `/api/meal-plan/<week>`, `/api/suggest-meal`) must
send `Authorization: Bearer <token>`. Existing localhost exemptions remain,
except that the global browser-view guard applies first when a Siri handoff
cookie is present.

The iOS default is the canonical HTTPS origin. `KitchenOSConfig.resolved`
persists an upgrade only for the exact retired defaults
`http://100.111.6.10:5001`, `http://chases-mac-mini.taila69703.ts.net:5001`,
and `http://Chases-Mac-mini.local:5001`; custom endpoints and credentials
remain unchanged. No multi-origin fallback is added.

Gateway DNS, TLS, Caddy, VPN On Demand, and recovery live in the shared
[home gateway runbook](https://github.com/SlowSpeedChase/dotfiles/blob/main/docs/home-web-gateway.md).

The browsable pages are phone-first, reached over the tailnet from an iPhone.
Two modules serve that:

- **`lib/kitchen_today.py`** — the `/` home page's live state. It computes four
  cards (cookable now, recently added, expiring, the week's plan), each a fact
  that doubles as a workflow entry point. It exists because the home page's job
  is *recall*: a directory of page names cannot remind you a feature exists.
  It loads the inventory and recipe index once and injects them into `cook_now`
  and `use_it_up`, which each re-parse the whole recipe library when called
  bare. Every card is computed under a `_safe` wrapper and degrades to a plain
  link, so no single failing query can take the home page down.
- **`lib/note_view.py`** — renders the generated meal-plan and shopping-list
  notes as HTML for `/current/*`. Deliberately **not** a general Markdown
  renderer: it handles only the syntax those two generators emit, because
  adding a Markdown dependency to display two files we write ourselves is a bad
  trade in a project with one runtime dependency. Unknown syntax falls through
  as escaped text rather than vanishing.

Styling comes from `static/tokens.css`, a **copy** of the personal design
language in `~/Dev/design-system` (Ink dark / Dawn light, KitchenOS's accent is
coral). Vendored, like everything in `static/`, because these pages are opened
over a private tailnet from devices that may have no route to the internet.

For the full route list and per-route contracts, see `docs/API.md`.

### Command engine (`lib/command/`)

Sentence + screen context → typed actions → ledger/inventory, with Undo.

| Module | Role |
|--------|------|
| `phrases.py`, `slots.py` | Split the sentence; extract dates, meals, numbers, places. No model. |
| `resolve.py` | `Kitchen` snapshot; words → real recipes, cooks, freezer and inventory rows. |
| `intents.py` | The closed action list, rules, and feasibility. |
| `decider.py` | The only model call: one typed choice. `None` means "ask the user". |
| `planner.py` | Runs the pipeline; returns `Plan`, `Question` or `Failure`. Changes nothing. |
| `executor.py`, `log.py` | Run a plan through existing ledger/inventory functions; snapshot rows; undo. |

The "tell it" bar is `static/command-bar.js`, injected by `_serve_page` into every page except
`COMMAND_BAR_SKIP` and read-only sessions. Pages state their screen through
`window.kitchenosContext` (`/review` states `{screen: "inventory"}`); the bar sends that with the
sentence and decides nothing itself. `lib/command/destinations.href_for` is the only map from a
typed navigate destination to a path. A page that can refresh in place listens for
`kitchenos:changed` and calls `preventDefault()` (the planner does so only in board view);
otherwise the bar reloads when its sheet closes, so the Done card and Undo stay visible. Pages with
a fixed bottom bar set `--ko-dock-offset` while it is visible so the button clears it.

The gold kitchen (`tests/gold/`) and `scripts/score_command_models.py` are the standard every
change is run through.

## Background services

Nine LaunchAgents (`ops/com.kitchenos.*.plist`) run the recurring jobs, each
as its own scheduled Python (or shell) process — none of this is a
queue/worker system. Each plist's `ProgramArguments[0]` is a descriptively
named launcher shim in `ops/agents/` rather than the interpreter itself, so
macOS's Background App Activity list identifies them individually instead of
showing nine rows called `python` (see `docs/OPERATIONS.md` §2).
Python services self-rename their process title via
`setproctitle`, so `pgrep -f <script>.py` no longer matches after startup;
search for `kitchenos-*` instead.

| LaunchAgent | Responsibility |
|---|---|
| `com.kitchenos.api` | Runs `api_server.py` — the always-on Flask API (port 5001) |
| `com.kitchenos.batch-extract` | Hourly (:10) — extracts YouTube/Instagram/web URLs from the "Recipies to Process" Reminders list |
| `com.kitchenos.calendar-sync` | Daily 6:05am — regenerates the ICS meal calendar from meal plans |
| `com.kitchenos.mac-app` | Opens the native Mac app at login (it pushes calendar availability) |
| `com.kitchenos.cleanup-icloud-old` | Housekeeping — prunes stale iCloud/backup artifacts |
| `com.kitchenos.dashboard-update` | Daily 6:15am — refreshes `Cook Now.md` and Home |
| `com.kitchenos.mealplan` | Daily 6am — generates weekly meal plan templates 2 weeks ahead |
| `com.kitchenos.vault-sync` | Always on — sends the vault to other devices through Obsidian Sync (`lib/vault_sync.py`) |
| `com.kitchenos.vault-sync-check` | Every 15 min — puts right edited or stale plan notes and `Inventory.md` (`lib/generated_notes.py`), refreshes Home, `Plan.md` and the recipe cards (`lib/home_note.py`, `lib/recipe_cards.py`), daily vault backup, parity check, one Reminder per outage |
| `com.kitchenos.receipt-ingest` | Hourly (:25) — fetches receipt/CSA emails, parses, updates the inventory DB |

Install/restart/log commands and full detail live in `docs/OPERATIONS.md`.

## Data model — SQLite as single source of truth

`data/kitchenos.db` (SQLite, WAL mode; override with `KITCHENOS_DB`; accessed
only through `lib/inventory_db.py`) is the **single source of truth** for
inventory and price history. `config/pantry.json` is gone — it does not
exist anymore. Core tables:

| Table | Notes |
|---|---|
| `trips` | One row per receipt (email, photo, manual, CSA). `source_id` UNIQUE drives ingest dedup. |
| `purchases` | Append-only price ledger, one row per line item, integer-cents money columns. `category='fee'` rows (tax, totes, tips) count toward spending but never touch inventory. |
| `inventory` | Current on-hand stock. Merge key is `(name, unit, location)` — case-insensitive UNIQUE; duplicate adds merge by summing quantity. |
| `cooks` | Serving-ledger (`lib/serving_ledger.py`): one *cook* = one preparation of a recipe at a fractional `scale`, producing `servings_produced` servings. Also carries the post-eating verdict — `make_again` (NULL = not judged, distinct from 0 = never again) and `cook_note`. Verdicts attach to the cook, not the recipe: the same dish goes well one week and badly the next. |
| `placements` | Where a cook's servings went — `(cook_id, destination, date, meal, count)` rows. Invariant: `SUM(placements.count) <= servings_produced`; the remainder is unplaced/leftover. |

`Inventory.md`, `Price Tracker.md`, and `Use It Up.md` at the vault root are
**generated, read-only views** rewritten from the DB on every relevant
change (do-not-edit banners included) — the DB, not the markdown, is
authoritative. Hand edits to those files are silently overwritten on the
next regeneration.

### Mutation and request-boundary invariants

- Flask has already URL-decoded request values. Recipe paths pass once through
  `lib.safe_paths.contained_markdown`, which resolves them beneath the configured
  root; neither routes nor path helpers decode them again.
- The four shopping-list mutation/preview handlers (`/generate-shopping-list`,
  `/send-to-reminders`, `/api/shopping-list/preview`, and
  `/api/shopping-list/confirm`) pass week identifiers through `parse_iso_week`:
  they must be canonical `YYYY-WNN` values for an actual ISO calendar week, and
  their filenames are built only by `shopping_list_path` beneath the configured
  shopping-list root.
- Additive inventory writes use `BEGIN IMMEDIATE` and transactional merges on the
  case-insensitive `(name, unit, location)` key. Whole-inventory operations obtain
  that write lock before reading their complete snapshot, then replace it within
  the same transaction.
- `POST /api/inventory/add` accepts an optional `trip` only as an object with a
  nonempty string `source_id`; malformed trip input is rejected before any write.
- Receipt ingestion treats a duplicate `trips.source_id` as a successful no-op.
  A valid receipt commits its trip, purchases, and non-fee inventory merge together;
  a needs-review receipt intentionally persists its trip and purchases without
  stock. Generated Inventory/Cook Now views refresh only after a successful stock
  commit and are serialized so a slower writer cannot publish an older view afterward.
  The public post-commit refresh boundary catches and logs every ordinary exception
  so a durable write cannot become retryable because its derived view failed.

## Durable Apple sync foundation

`lib/apple_integration/` keeps native sync state in the same SQLite database:

| Module | Public boundary |
|---|---|
| `models.py` | Version-one snake_case wire dataclasses, strict `from_dict`/`to_dict`, `canonical_hash`, `validate_fields`, and `validate_observations`; typed `InvalidPayload`, `RevisionConflict`, `OwnershipConflict`, and `SourceUnavailable` errors. |
| `merge.py` | `merge_fields(common, source, apple)` produces separate source/Apple patches and conflicts. No common snapshot plus an existing marker requires recovery. |
| `store.py` | `get_due_override`/`set_due_override` distinguish unset and explicitly cleared due preferences. `reserve_source_patch`, `pending_source_patches`, `finish_source_patch`, and `conflict_source_patch` journal interrupted source imports. `register_owner`, `activate_scope`/`update_scope`, `refresh_source`, `reserve_operation`, and `acknowledge` enforce owner, scope, generation, and revision checks. `get_item`, `list_items`, and `pending_operations` read persisted work; `set_title_override` and `set_suppressed` preserve preferences independently of source content. |

`inventory_db._SCHEMA` creates `apple_bridge`, `apple_scopes`, `apple_items`,
`apple_operations`, `apple_conflicts`, `apple_file_edits`, `apple_source_patches`, and
`apple_sync_passes`. Reservations have
unique operation UUIDs and remain pending until acknowledged. An identical
reservation reuses its UUID; an identical acknowledgement is inert. Source,
common, and pending payloads remain separate. Retired generations remain stored
for stale-callback rejection, while history items are detached from later edits.
The file-edit journal retains before/after text and hashes for recovery.

All mutating store helpers accept an optional `conn` borrowed from
`inventory_db.write_transaction`; the caller retains commit/rollback ownership.
No transaction spans EventKit or a network call, and this layer never changes
inventory or sends Apple content to an LLM.

## Receipt → inventory

Items enter inventory via five paths, condensed from `CLAUDE.md`'s
"Receipt → Inventory Workflow":

1. **Email (automatic)** — hourly `receipt-ingest` LaunchAgent fetches HEB
   receipt emails over IMAP, parses with the OpenAI Responses API
   (`lib/receipt_parser.py`, `gpt-5.4`, overridable with
   `KITCHENOS_RECEIPT_MODEL`). Provider selection is OpenAI when
   `OPENAI_API_KEY` is set, otherwise Claude when `ANTHROPIC_API_KEY` is set,
   otherwise Ollama. API failures propagate; they do not switch providers.
   Structured Outputs enforce the receipt shape; validation checks line totals,
   then commits a valid receipt's ledger
   and inventory together. A needs-review receipt intentionally stores its ledger
   without stock. Dedup by Gmail Message-ID is a successful no-op.
2. **CSA newsletter (automatic)** — `ingest_csa.py` (run at the tail of the
   hourly receipt ingest) parses the weekly Central Texas Farmers Co-op
   "Week N(A/B)" newsletter deterministically and adds the subscriber's
   tier/week produce with `source="csa"`, `purchased` rolled to the
   Wednesday pickup.
3. **Photo receipt (Claude)** — a shared receipt photo is parsed by Claude,
   normalized, and posted through `add_to_inventory` — optionally with a `trip`
   object carrying a nonempty `source_id`, so photo receipts feed the same price
   ledger without accepting an unstable dedup key.
4. **Manual** — `add_to_inventory` via MCP, or `POST /api/inventory/add`
   directly.
5. **Markdown paste** — a pasted markdown table is preview-then-committed via
   `lib/receipt_paster.py` / `POST /api/inventory/paste`.

**All five route through one placement router.**
`lib/storage_locations.place_item(name, category)` returns a `Placement` of
`(location, source)` — the location *and* which tier decided it: a hand-curated
`by_item` override, a `by_category` rule, or nothing (`default`).
`resolve_location()` is a thin wrapper for the callers that only want the
location. The tier is stored per row as `inventory.location_source`, so a
machine guess stays distinguishable from a placement the user confirmed; both
`/review` and the generated `Inventory.md` mark a `default` row as unsure. A
hand-correction (`move_item`, or a bulk move) stamps the row `manual` *and*
teaches `config/storage_locations.json`, so the same wrong guess stops
recurring — freezing deliberately teaches nothing, since it rescues one item
rather than declaring where that food lives. The table's path honours
`KITCHENOS_STORAGE_TABLE`, which is how the out-of-process e2e server avoids
writing the real config. Longest matching `by_item` key wins, because teaching
grows that table and a first-match would let a taught `milk` capture
`milk chocolate chips`.

**Design principle — additive, not another chore.** Inventory must never
become something the user has to maintain:
- **Auto-add, auto-age-out.** Items enter automatically from receipts;
  expired perishables prune themselves on the daily meal-plan run (assumed
  used/tossed) — no manual "I used this" step.
- **Staples are assumed, never tracked.** `config/pantry_staples.json` items
  are treated as always-on-hand and excluded from waste flagging.
- **Consume-on-cook is optional.** `lib/cook.py` / `POST /api/cook` can
  decrement a cooked recipe's non-staple ingredients for true
  partial-package leftover tracking, but inventory self-cleans on expiry
  with or without it. Every ingredient lands in exactly one of four buckets —
  `consumed`, `use_recorded`, `not_tracked`, `skipped_staples`. Because
  inventory rows are *packages* rather than measured quantities, a cook may
  reduce a row but never delete one: a row at quantity `1.0`, a row summed
  across locations, or a weight/volume decrement that would zero the row out
  is use-stamped (`last_used`, `use_count`) instead. `use_recorded` is the
  dominant outcome by an order of magnitude, which is why every client must
  report all four buckets and not just `consumed`.
- **The plan itself fights waste.** The interactive suggester
  (`lib/meal_suggester.py`) ranks recipes by how much at-risk (expiring)
  inventory they use first, so waste-relevant recipes surface without an
  LLM tiebreak.
- **Dislikes are a guard, not a prompt.** `lib/dislike_guard.py` matches the
  `**Dislike:**` bullet of `My Meal System.md` (`Profile.dislikes()`) against a
  recipe's parsed ingredient rows — word-boundary regexes with plural, hyphen,
  doubled-letter and accent variants, plus opt-in synonyms (`capsicum` →
  bell pepper). No model. It is consulted at four points: extraction writes
  `dislike_hits` frontmatter; the placement APIs return a `dislike_hits`
  warning; `meal_suggester.exclude_disliked` removes hits from the candidate
  pool before any tier (including Claude) sees it; and
  `scripts/scan_dislikes.py` reports a week. "Do not infer that all other
  peppers are disliked" is pinned by negative tests (flakes, aleppo, urfa,
  jalapeño). Substitute ideas (`suggest_swaps`) are optional, local Ollama
  only, `llm_gate`-bounded, and never edit a recipe.

## Vault taxonomy

The Obsidian vault is resolved via `lib/paths.py` (`vault_root()` and
friends), driven by the `KITCHENOS_VAULT` environment variable — every path
in the codebase must go through these helpers, never a hardcoded path.
`lib/paths.py` ships a fallback default for the case where `KITCHENOS_VAULT`
is unset, but that default is not meaningful for this deployment; treat
`KITCHENOS_VAULT` as required in practice. Vault structure:

| Path | Contents |
|---|---|
| `Recipes/` | Recipe markdown files, title-case filenames |
| `Recipes/Images/` | Downloaded recipe images (source page or YouTube thumbnail) |
| `Meals/` | Composite meal definitions (`<Name>.meal.md`) — sub-recipes with fractional `servings`, plus an optional `slot` |
| `Meal Plans/` | Weekly plan files (`YYYY-Www.md`) + generated `Meal Plans Index.md` |
| `My Macros.md` | User's nutrition targets, parsed by `lib/macro_targets.py`. Optional flat `share_<slot>` keys split the daily target across breakfast/lunch/snack/dinner (`load_slot_shares`). |
| `My Meal System.md` | Personal food/habit profile — health drivers, craving lanes, buffer menu, building blocks. Parsed by `lib/profile.py`; the prose is also fed verbatim to LLM prompts so new sections need no code change. |
| `Inventory.md` | Generated, read-only view of `data/kitchenos.db` inventory |
| `Use It Up.md` | Generated, read-only waste-reduction suggestions |
| `Price Tracker.md` | Generated, read-only spending/price-trend dashboard |

## MCP server

`mcp_server.py` (tool implementations in `lib/mcp_tools.py`) exposes
KitchenOS to Claude Desktop over MCP, calling the same Flask API rather than
touching the vault/DB directly — so it requires `com.kitchenos.api` to be
running. Tool list and contracts live in `docs/API.md`.

## Native app tier

The native client is a single Xcode project (`project.yml`, XcodeGen)
building two products from shared code:

- **`KitchenOSKit`** — a shared Swift Package (`Sources/KitchenOSKit`) with
  `Intents/` (App Intents surfacing recipes, meal plans, inventory, etc. to
  the system) and `AI/` (Apple Foundation Models integration: `RecipeAI`,
  `MealPlanAssistant`, and tool-calling wrappers like `SuggestMealTool`,
  `FindRecipesTool`, `AddToMealPlanTool`, `CookWithIngredientsTool`), plus
  the API client and models.
- **`KitchenOSSiri`** — the app target, feature-organized under `Sources/`
  (`Recipes`, `MealPlan`, `Shopping`, `Inventory`, `Nutrition`, `Tasks`,
  `Receipts`, `Meals`, `SystemHealth`, `Extraction`, `Shell`, `Components`).
  `Shell/AppShell.swift` branches `#if os(macOS)` for a sidebar layout vs.
  `#else` for an iOS `TabView`.

`supportedDestinations: [macOS, iOS]` with `deploymentTarget` iOS 27 /
macOS 27. The app registers `AppShortcutsProvider` (`KitchenOSShortcuts`)
for Siri/Shortcuts, uses on-device Foundation Models for the AI layer, and
indexes content via CoreSpotlight (`RecipeIndexer`). This tier is converged
on `main` (the historical iOS-Siri vs. macOS-extraction branch split has
been merged).

Build/sign/deploy commands live in `docs/OPERATIONS.md`; how the app
connects to the Mac mini API (base URL, Tailscale, bearer token) is covered
in `docs/setup/`.

## Feature semantics

- **Servings multiplier** — `[[Recipe Name]] x2` in a meal plan; the `xN`
  sits outside the wiki-link so Obsidian resolution still works. Scales
  nutrition dashboard calculations and shopping-list ingredient quantities.
- **Composite meals** — `[[Meal: Salmon Dinner]]` references a bundle
  defined in `vault/Meals/<Name>.meal.md` (frontmatter `sub_recipes`).
  `flatten_to_recipes()` expands meals downstream for shopping lists,
  nutrition, and tasks; outer `xN` stacks with each sub-recipe's own
  `servings` override.
- **Pantry-aware shopping list** — `POST /api/shopping-list/preview` splits
  each shopping-list line into `from_pantry` / `to_buy`; the UI confirms
  any pantry-overlapping line; `POST /api/shopping-list/confirm` saves the
  markdown and decrements DB inventory accordingly.
- **Cross-recipe prep tasks** — `lib/task_extractor.py` classifies each
  scheduled recipe's instructions into prep/active/passive with
  do-ahead/dependency flags, cached in a `<week>.tasks.json` sidecar. The
  meal-planner UI surfaces today's tasks plus a "Get ahead" section for
  upcoming do-ahead items, with `done` state stable across plan edits via
  hashed task IDs. `mark_task_done` accepts optional `expected_hash` and
  `operation_id` for exact-file compare/retry while preserving existing callers.
  Newly generated sidecars record `plan_hash`: freshness requires both the
  existing sidecar/plan mtime rule and source-hash equality, so an intervening
  meal-plan edit cannot certify old tasks as current. Legacy sidecars retain
  the mtime-only rule until explicitly regenerated.
- **Meal-bundle macros** — a meal (`vault/Meals/<Name>.meal.md`) is a named set
  of sub-recipes, each with a fractional `servings` share, bound to a slot.
  `lib/meal_nutrition.py` rolls its calories/macros up from its sub-recipes'
  frontmatter **at read time, never stored** — per-recipe macros get re-derived
  by `backfill_nutrition.py --force`, so a rollup written into `.meal.md` would
  go stale invisibly. It composes existing pieces rather than adding rules:
  `meal_plan_parser.sub_multiplier` for the serving arithmetic,
  `serving_ledger.recipe_macros` for the safe frontmatter read, and
  `nutrition_quality.label_macros` for the solid/rough/none label. A rough
  sub-recipe is counted and named in `rough` with its reason; one with no usable
  number is left out and named in `excluded`, never counted as zero. Surfaced on `/api/meals`, on `/api/meal-plan/<week>`'s meal slots,
  and in the planner's meal editor, which measures the rollup against
  `daily_target × share[slot]` (`macro_targets.load_slot_shares`). Meals **are**
  ledger citizens as of the plates-ledger-native branch — but as a *bundle of
  ordinary cooks*, not a row of their own: `lib/meal_bundle.py` expands a plate
  into one cook per sub-recipe sharing `cooks.bundle_id`/`bundle_name`, so a
  plate's macros land in the board week's day-totals row while every downstream
  consumer keeps seeing one recipe per row. Each member is placed at its
  `sub_multiplier` share, which makes `day_totals == meal_nutrition × outer`
  exact. Nothing about the rollup is stored — it stays derived at read time, and
  `day_totals` shares the same `nutrition_quality.label_macros` label so
  the card and the day row cannot disagree.
- **Recipe estimates** — the path from an ingredient table to the number on the
  planner. `nutrition_engine` computes `per_100g × grams` per line from the
  local USDA store; before guessing a line it consults `lib/ingredient_match`
  (saved food + grams per exact line text). `lib/line_matcher` fills that table:
  one Claude request per recipe picks an index into code-retrieved candidates
  and a gram weight, `validate` checks both, and nothing the model says becomes
  a calorie directly. `lib/nutrition_store` is the one writer of `nutrition_*`
  frontmatter for every save path. `nutrition_quality.estimate_label` then
  labels each recipe solid / rough / none, and `lib/day_summary.for_dates`
  is the one source for each day's calories, protein, carbs and fat against the
  **whole-day** targets (`macro_targets.read_targets`, never a default), rounded
  once, with the two flags, the rough mark, meals planned and what was left out.
  Per ISO week `day_summary.week_parts` picks what it counts: the ledger when
  the week has cooks of its own; markdown plus other weeks' leftovers placed
  there when it has none and a plan file exists; placements only otherwise.
  Today the planner day row (via `/api/week-board/<week>` and `/api/day-macros`),
  the week note's `Totals:` line and the connector's week text print it; print,
  plan-week, the meal calendar, the shopping list and the other day surfaces
  move to it in later Track T slices (T2/T3).
- **Serving ledger & board mode** — `lib/serving_ledger.py` models a week as
  *cooks* (one preparation of a recipe at a fractional scale) and *placements*
  (where each cook's servings go: a date/meal slot, freezer, etc.), stored in
  the `cooks`/`placements` tables. The ledger is authoritative; `lib/week_view.py`
  regenerates the week's Markdown as a read-only Obsidian view after every
  mutation (weeks the ledger has never owned are left alone so legacy
  hand-edited plans still work). `import-legacy` converts a hand-edited week
  into the ledger once. Exposed via `/api/cooks`, `/api/placements`, and
  `/api/week-board/<week>`; driven by the planner board's serving chips,
  scale stepper, and freezer/trash targets. `/api/bundles` (POST / move / PATCH
  / DELETE) performs the operations that must act on a whole plate at once;
  there is no bundle GET, because `/api/week-board/<week>` already carries
  `bundle_id`/`bundle_name` on every cook and the client groups them.
- **Day board** — `/meal-planner?view=board` (`templates/day_board.html`,
  `static/day-board.js`) is a touch-first view of the same ledger: seven day
  rows from any start date. `lib/day_board.py` builds the rows and applies each
  move (day, next week, freezer, bin). A cook may change ISO week here and only
  here (`move_cook(allow_week_change=True)`). Every move is logged to
  `command_log`, so its Undo is the command bar's. `/meal-planner` still opens
  the grid.
- **Recipe detail page** — `/recipe/<name>` serves an interactive page with
  live ingredient scaling; the planner and Use-It-Up suggestions link into it.
- **Nutrition review** — `/nutrition-review` + `/api/nutrition-review/*` is a
  human review UI for weak/unresolved nutrition matches: a ranked queue
  (worst coverage/confidence first), live deterministic recompute with USDA
  candidates, and human match pinning that the engine's cache honors on the
  next recompute.


### Calendar availability and meal planning

The Mac bridge coordinator uses one EventKit adapter to publish both daily
cooking opportunities and a bounded detailed snapshot from two selected calendars.
Only currently linked cooking tokens from a settled reconciliation are excluded
from busy time. `cooking_availability` and `planning_calendar` retain their
six-hour expiry; `cooking_windows` derives openings in the source IANA timezone.
Detailed titles remain in local SQLite and never enter model prompts.

`static/planning-calendar.js` combines the snapshot with ledger and legacy meal
projections, and schedules only through the ledger API. The native plan screens
open this route through `PlanningCalendarWebView`; `PlanningWebPolicy` confines
credential injection to same-origin API fetches with redirect refusal. Native
cook focus retains exact ledger identity; read-only browser sessions do not open
the schedule editor. The coordinator owns refresh lifecycle, including after the
last window closes, so a second window-bound calendar loop is not started.

### Calendar cooking writeback

`lib/apple_integration/cooking.py` exposes `collect(week)`,
`apply(item, patch, operation_id, *, conn=None)`, and `recover_pending()`.
Logical IDs are `cook:<id>`. Content revisions include the cook, schedule and
placements; writeback rechecks that revision under the same `BEGIN IMMEDIATE`
transaction as the ledger and sync-journal changes. `schedule_cook(..., conn=None)`
and `unschedule_cook(id, *, conn=None)` share the ledger's existing move/capacity
rules. Deletion uses exactly `{'unscheduled': True}` as adapter lifecycle control,
never as a wire field, and removes only `cook_schedule`: cook rows, servings,
scale, cooked state and inventory remain intact. Cooked exports become history;
removed schedules retire. The DELETE `/api/cooks/<id>/schedule` route uses this
same unschedule authority.

`pending_schedule_views` coalesces work by week and increments its revision in
the ledger transaction. `serving_ledger.drain_schedule_views()` serializes each
known week-note path, renders committed DB state outside the transaction, and
clears only its captured revision. `week_view.write_week_markdown` takes that
same reentrant lock across its complete read/render/write, including ordinary API
regeneration, so an older renderer cannot overwrite an acknowledged Calendar
view. A concurrent scheduled move triggers another render. IO failure propagates with durable work retained. Owned calls drain before
returning; borrowed callers **must commit first, then call `recover_pending()` or
`drain_schedule_views()`** before declaring success. Recovery performs no Apple,
network or inference work. Source patches commit as applied together with the
ledger; only derived Markdown is pending after a crash. The bridge service must
recover before collecting/exporting and report a recovery failure as queued work,
never as synchronized. Exact finished operation retries verify the current source
and generation before returning their recorded result.


### Shopping note identity and recoverable imports

| Module | Public boundary |
|---|---|
| `lib/note_mutation.py` | `content_hash`, `mutation_lock(path)`, `mutate_note(path, expected_hash, transform, operation_id)`, and `recover_note_edits` preserve exact UTF-8 before/after images for known week notes and prep sidecars under the configured vault. The public reentrant file lock spans read/merge/write and nested journal edits without releasing the outer advisory lock. Thread locks and filesystem `flock` serialize cooperating processes; unique sibling temporary files are fsynced and atomically replaced after a final content check. |
| `lib/shopping_note.py` | `ShoppingRow`/`ShoppingDocument`, `read_shopping_note`, `parse_document`, `generated_identity`, `save_shopping_note`, `set_completed`, and `strip_item_marker` implement validated `gen:`/`manual:` row identities. Generated IDs use normalized ingredient plus aggregator bucket before display formatting. Both shopping API save endpoints call this writer; reads never migrate implicitly. |
| `lib/apple_integration/shopping.py` | `prepare_activation`, `collect`, `apply`, and `recover_pending` expose Markdown membership/title/quantity/completion and SQLite due overrides. Import completion changes only the exact marked row and never calls pantry spending. Missing, unmarked, malformed, or duplicate-ID notes fail closed. Generated demand must retain its ingredient identity, and invalid conflict markers fail before publishing any conflict. |
| `lib/apple_integration/prep.py` | `collect`, `apply`, and `recover_pending` sync exact stable task IDs from fresh `YYYY-Www.tasks.json` sidecars. Polling never invokes inference; missing/stale/unsafe data requests refresh instead of retiring reminders. Completion/undo use the same recoverable writer and per-week lock as regeneration; classification runs outside it, then re-reads current done flags. Due overrides are isolated to the current export generation and never change plan placement or task IDs. |

The v3 encoded note metadata holds row identity snapshots and unresolved amount
change evidence; v1/v2 generated-item provenance remains readable for explicit
migration. A checked quantity change keeps its checked state and raises
`shopping_amount_changed`. An identity edit such as flour to eggs preserves the
note bytes and blocks export/import as `shopping_identity_changed`. Identical
manual rows have independent random IDs. Inventory matches remain plain bullets.
Checked rows leaving generation remain visible history; journaled completed
history (including acknowledged completion) is retained when rows are removed.
Suppression belongs to an export generation and survives normal source refresh.
If the same generated demand reappears after retirement, its new generation
starts incomplete; the old completion stays in history.

Due overrides use `apple_items.due_override`: SQL NULL means unset, JSON null
means explicitly cleared. The setter checks the latest generation and expected
revision; replacement generations start unset. The adapter includes effective
due in its content revision. Call `collect` then `refresh_source` after changing
an override to update the source payload; the metadata setter itself only
advances the journal revision.

The service must run adapter `recover_pending()` **before source refresh**.
A source import reserves `apple_source_patches` before file work, uses the same
operation ID for `apple_file_edits`, then commits due metadata and the source
patch result in one short SQLite transaction. An interrupted import may resume
only against its recorded before/after image and unchanged generation/revision.
Drift remains a conflict; a pending reservation is never a synchronized result.
No DB transaction is held across file replacement or external Apple work.

Advisory locks cannot stop a non-cooperating editor between the last hash check
and rename. The journal can recover only bytes the process actually observed;
it does not claim to recover an unseen external edit in that interval.

## Native bridge service and HTTP boundary

| Module | Public boundary |
|---|---|
| `lib/apple_integration/service.py` | `activate`, `update_scope`, `work`, `observe`, `acknowledge`, `recover_saved`, `complete_sync`, `resolve_conflict`, `restore`, `remove_owned`, `register_owner`, `disconnect`, `settings`, `status`, `item_details`, `conflict_detail`, `link`, `configured`, and `enqueue` compose source adapters with the shared merge/journal. Recovery precedes source refresh; no DB transaction spans file or native/network work. |
| `lib/apple_integration/routes.py` | `register_routes(app, require_token, is_local_client)` installs the version-one API, strict envelopes, complete batch limits and gateway-aware local writer gate independently of bearer/open-access auth. Exact contracts and native retry order are in `docs/API.md`. |
| `lib/apple_integration/shopping.py` | `resolve(item, choice, operation_id)` performs amount/ingredient-identity conflict edits with exact note hashes and recoverable images. `keep_manual` assigns a new row identity; it never transfers an edited ingredient onto the old generated ID. |
| `lib/apple_integration/store.py` | `reserve_cleanup` is the explicit bounded-removal path for retained generations. Ordinary callbacks reject replaced generations; cleanup acknowledgements can affect only their specifically reserved old row. Scope destination is a default for new items; archive/reactivation preserves existing identities. |

`apple_requests` stores the exact owner-bound request payload, per-token progress
and terminal response. At most one observation request remains unfinished; restart
work exposes its exact typed retry envelope and withholds outbound operations until
replay completes. Semantic source drift becomes a visible conflict, while IO stays
retryable. Native clients must fetch fresh Apple/server state again after replay.
`apple_resolutions` separately journals explicit conflict choices, allowing the
service to finish a split file/DB resolution before normal source refresh.
`apple_sync_passes` stores one owner-bound receipt per completed, converged scan;
reads and individual write acknowledgements do not manufacture sync success.

Narrow migrations add owner connection/settings/permission reports and last
success, item `last_observation`/`common_title`, and an explicit retained-cleanup
operation flag. A verified common title distinguishes a generated title change
from the user's display override. Locators follow moved Apple objects; configured
defaults never move existing objects back. A retained incomplete old object blocks
replacement export until explicit detach/removal; completed history stays detached.

Send-to-Reminders, prep send and the CLI call `configured`/`enqueue`. A shopping send for
a week with no scope activates it on the saved default (`apple_default_destinations`);
without a usable default it returns the list names and writes nothing. Once native
mode is configured, paused/disconnected owners cannot trigger AppleScript fallback.
Completion only changes the exact source checkbox/task; Calendar absence only
unschedules. No Apple content reaches prompts or application logs. Native ownership
and last-moment hash verification remain EventKit responsibilities, not assumptions
that a locator or authenticated HTTP body can prove by itself.

### Native writer, lifecycle and source navigation

`KitchenOSKit/AppleIntegration` defines DTOs, authenticated transport, the
`AppleItemStore`/`AppleIntegrationAPI` boundaries, the serialized
`AppleIntegrationService`, lifecycle scheduler and read/control models. The Mac
app's `EventKitAppleItemStore` owns one lazily created EventKit store on a serial
worker. EventKit objects never cross that worker; value DTOs do. The shared
`AppleIntegrationCoordinator` is the entry point for buttons, five Mac App Intents,
notifications and periodic reconciliation. An explicit command queue spans
suspension points; actor isolation alone would permit overlapping commands.

iOS uses the shared source/navigation/status clients and compiles without the
EventKit writer. `AppRouter` presents exact `kitchenos-native://item/<UUID>` links
through authenticated link lookup. Shopping reads saved IDs and mutates completion
through the note journal; prep reads saved fresh tasks without inference; cooking
focuses the exact ledger ID. Deep-link navigation itself has no domain write.
`PlannedCookEntity` also resolves by ledger ID, and Schedule Cooking uses the
transactional schedule API with a placement-state precondition.

The coordinator starts with the Mac app, survives closing its last window, and
stops at quit. Launch, wake/activation, source changes, a 300-second cadence and a
250ms EventKit notification debounce trigger reconciliation. Sleeping/offline or
quit means delayed sync. Transient retry backoff is bounded at 30 seconds; retries
read current state. One domain's unavailable store can be reported while healthy
domains finish, subject to the global unfinished-observation replay fence.
Changing the configured server requires restarting the Mac app before another
writer is constructed. No Apple content is sent to an LLM.

Native recovery replays the exact pending observation UUID/payload/context,
then rereads server work and Apple objects before admitting outbound operations.
A successful Apple mutation awaiting HTTP acknowledgement retains its exact proof
and original item identity in memory and retries that acknowledgement before
another write. Superseded saves can be linked to a fresh uniquely owned Apple
object even after Apple values change or the source becomes history/archived;
the receipt opens explicit review without importing the old save. After a process
crash, a first saved object can be recovered by marker and its exact pending
journal. Lost deletion proof cannot be reconstructed from uncertain Calendar
absence and needs review. Connect is setup only and bypasses proof flushing;
pause/resume may preserve and later unblock it.

### Public EventKit limits

Identifiers locate objects; exact ownership markers authorize them. Search uses
item/external IDs and readable destinations, with finite Calendar windows around
today and known event starts. Previously linked, unlocatable Calendar objects stay
unavailable. A never-linked first save moved beyond those windows before its lost
acknowledgement is recovered can be duplicated; the adapter cannot prove global
absence. Reminder deletion evidence is limited to prior in-process ownership and
unchanged visible local-store coverage, not remote account sync completeness.

The final ownership/hash check precedes each save/delete, but public EventKit has
no atomic compare-and-swap. A concurrent Apple edit can occur in that gap.
Note-only user edits are included in retirement observations and checked again
immediately before delete; exact ownership-marker-only notes remain eligible.
Likewise, external editors do not share note locks and may write between the final
hash check and atomic replacement; journals recover only observed bytes. Timed
civil reminder values cannot distinguish both occurrences of a repeated DST hour.
Provider persistence, alarms/unmanaged fields, real permissions and lifecycle
behavior require dedicated-destination acceptance beyond automated fixtures.

Only uniquely marked tokens still linked to active cooking work are excluded
from external busy snapshots, because the ledger already contributes those
intervals. Keep Manual detaches a token, so its Apple event becomes external
busy time; archived events are also counted conservatively. Exact copied
single markers on foreign events may still exclude them when their token is
currently linked, but confer no write authority. Ambiguous multi-marker events
are included as busy. A copied single marker on a second event can still hide
that event until marker ambiguity is discovered in a sync scan.

An unresolved or failed sync sends an empty exclusion set, conservatively
counting marked events as busy; unrelated shopping work can therefore make
availability temporarily pessimistic. Archive invalidates cached exclusions
until a fresh pass.

Legacy ICS and AppleScript exports are unowned representations and are never
adopted by title; native scopes cannot fall back to another writer when
paused/offline.

### Siri navigation to the web

The voice-only `OpenWebDestinationTool` records a typed `WebDestination` in
invocation-local state. `RecipeNavigationResolver` preserves canonical recipe
identity and rejects ambiguous matches; `WebDayResolver` resolves civil dates
in the caller's local time zone. `AskKitchenOSIntent` consumes the selection
once and hands it to `OpenKitchenOSWebIntent`, a foreground continuation.
The authenticated `KitchenOSClient` mints a one-use code and `WebBrowserOpener`
launches the configured origin in the device's default browser. Model output
never supplies a URL or credential. Native chat and Spotlight's
`OpenRecipeIntent` retain their existing navigation.

`lib/browser_handoff.py` owns bounded, locked, process-local stores containing
only hashed identifiers. `api_server.py` validates typed destinations, builds
canonical redirect paths, and checks marked browser requests against an exact
endpoint/method allowlist before route-specific or loopback exemptions.
`browser_open.html` and `browser-handoff.js` remove/exchange the fragment;
`browser-view.js` displays the server-derived viewing state and handles expiry.
The 24-hour restriction marker deliberately outlives the 15-minute grant.
The handoff introduces no persistent credential or domain-data table. The
calendar prerequisite retains its existing local planning tables. Gateway
origin recovery is restricted to the existing loopback proxy and configured
canonical HTTPS authority.

Planner URL state carries an authoritative civil `date`, with its ISO `week`
derived from it. Calendar and Grid preserve that selection and bring the
actual day's meal content into view once; background refresh does not steal
focus. Browser handoffs authorize viewing, with write controls disabled in
addition to server enforcement. This is a narrow continuation channel, not a
replacement for authentication of every existing web route.

The focused meal list reads `serving_ledger.planned_meals_for_week` through the
existing board response and the meal-plan API's additive all-entry projection.
This includes cook anchors, local/cross-week leftovers, and all legacy recipe
or plate links without importing legacy notes during navigation. Calendar
viewing places meals before the timeline; touch Grid sheets retain read-only
recipe and plate-member links. Existing recipe-review metadata (`reviewed`,
`review_status`) remains declared in the optional recipe schema so validation
accepts already-reviewed notes without rewriting the vault.
