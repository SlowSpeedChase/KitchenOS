# KitchenOS API Reference

The single canonical interface reference for KitchenOS: every Flask HTTP
route, every MCP tool, and the Siri/App Intents surface that sits on top of
them. Generated from the live code (`api_server.py`, `mcp_server.py`,
`lib/mcp_tools.py`, `KitchenOSKit/Sources/KitchenOSKit/Intents/`) — if a route
or tool is missing here, it's a bug in this doc, file a fix. For "what exists
and why" (pipeline flow, AI stack, background services) see
`docs/ARCHITECTURE.md`; for install/restart/deploy operations see
`docs/OPERATIONS.md`.

The API server is a synchronous Flask app (`api_server.py`), run as the
`com.kitchenos.api` LaunchAgent on port 5001, reached through the shared HTTPS gateway at
`https://chases-mac-mini.taila69703.ts.net:8445`.

Generated public URLs resolve through `lib.web_origin.web_origin()`:
`KITCHENOS_WEB_BASE_URL` → deprecated `KITCHENOS_API_BASE` → the canonical
origin above. Values must be HTTP(S) origins without credentials, a nonroot
path, query, or fragment; trailing root slashes are removed. Internal MCP
and operator health calls remain `http://localhost:5001`.

DNS, TLS, Caddy, VPN On Demand, and recovery are documented in the shared
[home gateway runbook](https://github.com/SlowSpeedChase/dotfiles/blob/main/docs/home-web-gateway.md).

**Direct browser access**: Set `KITCHENOS_AUTH_MODE=open` in the active server environment and restart the API to allow ordinary links and browser actions without credentials. This bypasses both bearer-token checks and Siri viewing-cookie restrictions, including expired cookies. Anyone who can reach the server can read and change KitchenOS. Keep the existing API token for native clients; omit this setting or use `required` to restore the existing token/session behavior.

**Auth**: when `KITCHENOS_API_TOKEN` is set, remote callers of the
routes marked **🔒** must send `Authorization: Bearer <token>`. Existing
loopback exemptions still apply except to a browser carrying `kitchenos_view`.
A valid explicit bearer takes precedence over that cookie. A remote caller
forwarded by the loopback gateway remains remote under the existing nearest-hop
client check.

Siri web navigation exchanges a one-use code for **15 minutes of viewing
access** to the recipe and planner pages and their approved read endpoints.
The global guard applies to a marked browser before loopback exemptions,
blocks all other routes (including legacy mutating GET actions), and retains
the restrictive cookie for 24 hours after issuance. Expired, invalid, restarted,
or token-rotated sessions cannot regain anonymous access while that marker is
present. See the handoff contract below.

This does not close the wider browser authentication gap: routes listed in
`KNOWN_UNGATED` in `tests/test_api_auth.py` retain their existing behavior for
clients without a handoff cookie. Ordinary remote pages do not attach the
native bearer, so their gated fetches can still return 401. Do not infer the
server's token configuration from this document. The recipe page retains its
server-rendered **Open in Obsidian** link and specific access-failure message,
so its fallback remains usable when recipe JSON is unavailable.

## 1. HTTP endpoints

HTTP routes and their request/response behavior:

| Path | Method | Purpose |
|------|--------|---------|
| `/transcript` | GET, POST | Fetch a YouTube video's transcript + description as one text blob (`{url}` body or `?url=`). Used by ad-hoc tooling, not the main pipeline. |
| `/api/browser-handoffs` 🔒 | POST | Native-authorized typed recipe/day destination → one-use browser bootstrap path. Viewing cookies alone cannot issue codes. |
| `/api/browser-handoffs/exchange` | POST | Same-origin JSON code exchange → canonical destination and a viewing cookie. The code authenticates this endpoint. |
| `/browser/open` | GET | Minimal first-party bootstrap; requires an ephemeral code fragment and is not bookmarkable. |
| `/health` | GET | Liveness check — `{"status": "ok"}`. The body includes `pinned_today` only when the server runs with the test-only `KITCHENOS_TODAY=YYYY-MM-DD`; a release that reports it fails the deploy probe. |
| `/api/recipes` 🔒 | GET | Recipe metadata index for the meal-planner sidebar. `?ingredient=<term>` filters to recipes whose ingredient list contains the case-insensitive substring — backs the Siri "recipes with X" intent. `?include_ingredients=1` additionally returns `ingredient_items` (each row's full ingredient list) — no new route, reuses this same gated 🔒 endpoint; backs the Spotlight ingredient-keyword donation (`KitchenOSClient.allRecipes(includeIngredients:)` → `RecipeIndexer.reindexAll` folds them into `attributeSet.keywords`). Cached 5 min. |
| `/api/recipes/by-ingredients` 🔒 | POST | Rank recipes by ingredient overlap. Body `{ingredients: [str], limit?: int}` → `{matches: [{name, score, shared_ingredients}]}` (zero-overlap excluded). Reuses `meal_suggester` scoring. |
| `/api/recipes/save` | POST | Save a recipe from structured JSON (e.g. from a Claude conversation). Validates ingredients, matches seasonal produce, computes nutrition, writes the markdown file. Body must include `recipe_name`. Optional `pairs_with` (list of exact recipe names): an unknown name is a 400 and nothing is saved; left out, a recipe being saved over keeps the pairings it has. |
| `/api/recipes/import-text` | POST | Parse a free-text recipe (`{text, title?, source?}`) with Ollama (un-gated) and save it like `/api/recipes/save`; original text preserved in a collapsible `## Import Source` block. Backs Selene's `/webhook/api/recipe` forward. |
| `/api/recipes/<name>` 🔒 | GET | Full recipe detail (frontmatter + parsed body) as JSON. Each ingredient also carries `in_stock` and `have`: **`in_stock` is tri-state** — `true`/`false`, or **`null` when there was no inventory to check against** (empty pantry, or the DB wouldn't open), which clients must render as *unmarked* rather than as "you don't have it". `have` is the matched row (`"3 lb"`) or null. Matching is `pantry.find_match`, the same matcher the shopping list uses, so the two can't disagree. It reports **presence, not sufficiency** — the page scales 1x-4x, so a server-side "enough" would be wrong the moment the reader scales up. |
| `/images/<path:filename>` | GET | Serve a recipe image from `Recipes/Images/` in the vault. |
| `/extract` | POST | Run full recipe extraction (`extract_recipe.py` subprocess) and save to Obsidian. Body `{url}`. **Returns `{"status": "success", "recipe": "<name>"}` on success — the key is `recipe`, not `recipe_name`.** A recipe that is **already in the vault** is HTTP 200 `{"status": "exists", "recipe": "<name>"}` — nothing was saved, so a client must not report it as a fresh save (the MCP tool says "already in the library"; the native `KitchenOSClient.extract` treats any non-`success` as a failure). A real failure is HTTP 500 `{"status": "error", "message": …}` carrying the script's stderr, else its last non-empty stdout line, and only then "Extraction failed". |
| `/generate-shopping-list` | POST | Generate a shopping list markdown file from a meal plan. Body `{week, use_pantry?}`; `week` is an ISO week or `rolling` (the living next-7-days list: `Shopping Lists/Next 7 Days.md`, today plus six days from `lib.today.today()`, built by `living_list.save_living_note`; the response then also carries `window_start` and `label`; a generator failure is returned as an error and never clears rows). **Compares with current inventory but never decrements it.** Unmatched demand becomes checkboxes under **Need to purchase** and is the only generated content sent to Reminders. Every broad or exact inventory match appears as a plain bullet under **Inventory matches — verify**, with the needed amount, matched inventory row, and match reason; these lines are excluded from Reminders. Expired rows are ignored, water/ice are omitted, and `use_pantry: false` returns raw demand. Every **par staple** whose inventory is below par is added as a manual row tagged `fallback` (`lib/par_staples.py`; reconciled on each generation — checked fallback rows are kept and not re-added, unchecked ones refresh or drop once back at par; skipped with `use_pantry: false`). The response includes `fallback_count` (not counted in `manual_count`), `inventory_match_count`, `inventory_credited_count`, and `inventory_review_count`; manually-added purchase items are preserved using an encoded generated-item snapshot, with semantic cleanup for legacy notes whose old generator changed quantities or names. `/api/shopping-list/preview` → `/confirm` remains the only path that spends stock. **The same rebuild also runs on its own after every planner change** (every ledger route that calls `_regen_weeks`), off-request and coalesced per week; it keeps manual, checked and fallback rows, refreshes the fallback staples, clears generated rows when a saved week's plan empties, and leaves a note with a `RevisionConflict` for this button to surface. |
| `/send-to-reminders` 🔒 | POST | Body `{week}` (an ISO week; `rolling` is rejected with a 400 `{success:false, error}` and nothing is queued). A configured native integration queues its shopping scope and returns `{success:true, native:true, queued, delivered:0, items_sent:0, sent:0}`; a missing native destination returns 409 and never falls back. Paused/disconnected native mode also never runs AppleScript. Otherwise pushes unchecked items to the legacy "Shopping" list and returns `{success, items_sent, items_skipped, queued:0, delivered:items_sent}`. Fired by the **Send to Reminders** button on `/current/shopping-list`. All items go over in **one** `osascript` call (~0.4s per Reminders round-trip, so the old item-at-a-time loop cost ~10s for a 24-item list), and the list is created if missing — no separate `create_reminders_list` call is needed. Item text is passed as `argv`, never interpolated into the AppleScript: these strings come from LLM-extracted ingredient lines, and a quote in one used to be able to close the string literal and get the remainder evaluated. |
| `/calendar.ics` | GET | Serve the generated meal-plan ICS calendar file. |
| `/refresh-nutrition` | GET | Regenerate the nutrition dashboard for `?week=`. |
| `/refresh` | GET | Template refresh only — re-renders a recipe file (`?file=`) from its existing frontmatter/body against the current template. Does **not** re-fetch from YouTube; preserves `## My Notes`. |
| `/reprocess` | GET | Full re-extraction — re-fetches from YouTube via `source_url` and re-runs the whole pipeline (`?file=`). **Preserves the `## My Notes` section** by extracting it before re-extraction and re-injecting it into the new file. |
| `/api/meal-plan/<week>` 🔒 | GET | Meal plan as structured JSON (creates the week file from template if missing). A `kind: "meal"` slot also carries `sub_recipes`, `slot` and a derived `nutrition` rollup **per 1× the bundle** — shipped here rather than left to the client's `/api/meals` fetch, because the planner loads meals and the plan concurrently and a card built from the plan can't assume the meal index is populated. A dish made for others carries `for_others`, and its `servings` is what you eat and may be 0. `days` shows the first dish per slot that you eat (else the first); `planned_meals` keeps every dish in note order. |
| `/api/meal-plan/<week>` 🔒 | PUT | Save a meal plan from structured JSON `{days: [...]}`; round-trips through `rebuild_meal_plan_markdown`. |
| `/api/suggest-meal` 🔒 | POST | Suggest a recipe for an empty meal-plan slot. Ranks by, in priority order: at-risk inventory (waste), macro-gap fit (when `My Macros.md` targets exist — protein-weighted), then ingredient overlap. Body `{week, day, meal, skip_index?}`. A planned `[[Meal: X]]` bundle is flattened to its sub-recipes before ranking, so its ingredients and macros count toward the day (they used to count as zero).  Response `{suggestion, macro_context}`: `suggestion` carries `nutrition` (per-serving macros or null), `macro_fit` (0–1) and `nutrition_unknown` (true when the recipe's macros aren't trustworthy); `macro_context` is `{target, current, remaining, projected_with_suggestion}` for the day, or null when no targets are set. |
| `/add-to-meal-plan` | GET | Opened by a recipe note's **Plan it** button (`?recipe=`). The next seven days by meal, one tap each, showing what is already planned; the branch-picker form is folded below. Shows a warning card when the recipe contains a disliked ingredient; the `direct`/`schedule_meal` success pages repeat it. |
| `/add-to-meal-plan` | POST | Screen 1 submit. Branches on `mode`: `direct` (schedule immediately: `pick=<YYYY-MM-DD> <meal>` from the one-tap week, or `week`/`day`/`meal`; the confirmation offers Undo), `existing` (append to an existing `vault/Meals/<name>.meal.md`), `new` (create a new meal), `schedule_meal` (screen 2 — schedule a just-created/updated meal). `existing`/`new` end on an optional schedule prompt. |
| `/meal-planner` | GET | Interactive drag-and-drop meal-planner board (HTML/JS UI). |
| `/current/meal-plan` | GET | The current ISO week's meal plan, rendered as HTML by `lib/note_view.py`. `?week=` overrides. `?start=` (`YYYY-MM-DD` or `today`) shows the seven-day window instead (one dated section per day, from `lib.window_view.window_payload`; recipe names link to `/recipe/<name>`); `?start=` with `?week=` is a 400, a bad `start` is a 400. The week view links to it ("Next 7 days"). Wikilinks become `/recipe/<name>` links; the note's dead `kitchenos://` button becomes a working HTTP one. Keeps an "Open in Obsidian" footer link. Was a 302 to `obsidian://`, which dead-ended on a phone. |
| `/current/shopping-list` | GET | The current ISO week's shopping list, rendered as HTML. `?week=` overrides. `?start=today` (or today's ISO date) shows the **living next-7-days list** instead: heading "Next 7 days", sub-label the window, the same checkboxes (keyed `rolling`), a "Whole week" link back, no Reminders button; any other `start`, or `start` with `week`, is a 400. A GET never rebuilds: a note built for an earlier day (or a hand-damaged one the strict parser refuses, which still renders) is shown as is, flagged `data-stale`, and the page's script POSTs `/generate-shopping-list {week:"rolling"}` once, then reloads (a failed POST re-reads `/api/shopping-list/saved/rolling` and reloads if another tab already rebuilt it, else shows the error and the day the note was built for). With no note it offers **Build the list**. When no list exists yet, offers a **Generate shopping list** button that POSTs to `/generate-shopping-list` — the workflow's only phone-reachable trigger. Rows with an item id are real checkboxes that write through `POST /api/shopping-list/saved/<week>/completion` (hash-guarded; on 409 the page re-reads the note), so the vault note stays the single source of truth. Each purchase row also links, right-aligned, the week's recipes that call for that ingredient (`shopping_list_generator.recipe_sources_for_week` + `shopping_note.row_recipe_sources`; best-effort, never fails the page). The **Inventory matches — verify** bullets render as "Already in your kitchen" rows with a match-kind badge (`lib/note_view._inventory_row`); unparseable lines fall back to plain text. |
| `/api/bundles` 🔒 | POST | Place a composite plate on a week. Body `{meal_name, week, date, meal, scale?}` — `meal_name` is the plate, `meal` is the slot. Creates **one ordinary cook per sub-recipe** sharing a `bundle_id`, each placed at its `sub_multiplier` share, so the plate's macros land in the day-totals row and every downstream consumer still sees one recipe per row. 201, or **200** with the existing bundle on a double-tap inside the dedupe window. 404 for an unknown plate. Converts a hand-edited legacy week (with a backup) before writing. The 201 body carries `dislike_hits` across all members when any has one. |
| `/api/bundles/<id>/move` 🔒 | POST | Re-anchor a whole plate. Body `{date, meal}`. One transaction: a date outside the members' week refuses all of them, never some. |
| `/api/bundles/<id>` 🔒 | PATCH | Set a bundle-wide field on every member. Allowed: `cooked_at`, `make_again`, `cook_note` — anything else is a 400. `scale` is deliberately excluded: scaling a plate up usually means more protein, not more rice, so it stays a per-member PATCH on `/api/cooks/<id>`. Returns `{bundle_id, bundle_name, cooks, consumption}`; the bundle-wide verdict is what stops one plate generating a separate "was this worth making?" nudge per sub-recipe. |
| `/api/bundles/<id>` 🔒 | DELETE | Remove a whole plate from the week. Returns `{status, cooks}`. |
| `/api/meals` 🔒 | GET | List composite meal bundles (`vault/Meals/*.meal.md`). Each carries `slot` and a derived `nutrition` rollup (see below). |
| `/api/meals` 🔒 | POST | Create a meal bundle. Body `{name, sub_recipes: [{recipe, servings}], description?, tags?, slot?}`. `servings` is a **float** (1.5 splits a batch across meals) and must be > 0 — a non-positive or unparseable value is a 400. `slot` is one of `breakfast`/`lunch`/`snack`/`dinner`, defaulting to `dinner`; anything else is a 400. |
| `/api/meals/<name>` 🔒 | GET | Get one meal bundle, with `slot` and `nutrition`. |
| `/api/meals/<name>` 🔒 | PUT | Update a meal bundle (rename, edit sub-recipes/description/tags/slot). Same validation as POST, applied **before** a rename deletes the old file, so a rejected payload can't destroy the meal. Omitting `slot` keeps the stored one. |
| `/api/meals/<name>` 🔒 | DELETE | Delete a meal bundle. |
| `/api/macro-targets` | GET | The daily macro target plus how it splits across slots: `{daily: {calories, protein, carbs, fat} \| null, slot_shares: {breakfast, lunch, snack, dinner}, slot_shares_normalized}`. `daily` is null when there's no `My Macros.md` — clients should then show no reference line rather than invent one. Shares come from the optional flat `share_<slot>` keys (defaults 0.25/0.30/0.35/0.10); when they don't sum to 1.0 within 1% they're rescaled proportionally and `slot_shares_normalized` is true so the UI can say so. |
| `/api/pantry` | GET | Read the pantry adapter's item list (DB-backed, legacy JSON-shaped view). Expired rows remain stored for history but are omitted from this usable-stock view. |
| `/api/pantry` | PUT | Overwrite the pantry item list. Body `{items: [...]}`. |
| `/api/shopping-list/preview` | POST | **Pantry-aware shopping list, step 1.** Body `{week, use_pantry?}` (`week` is an ISO week or `rolling`, which previews today's window and adds `window_start` and `label`) → canonical purchase-only `items`/`purchase_items`, `inventory_matches`, and per-line records split into `from_pantry` / `to_buy`. Each line includes `status`, `matched_inventory`, and stable `needed_display`, `to_buy_display`, and `inventory_match_note` strings for confirmation clients. With the pantry on, `fallback_items: [{name,text,on_hand,par,unit}]` lists the below-par staples a generate would add (nothing is written). |
| `/api/shopping-list/confirm` 🔒 | POST | **Pantry-aware shopping list, step 2.** Body `{week, items_to_buy, inventory_matches?, decisions?}` (an ISO week; `rolling` is rejected with a 400 and nothing is saved or decremented) — saves purchase checkboxes plus plain inventory-match bullets and, if `decisions` are present, decrements DB inventory accordingly (`pantry.apply_decisions`). Choosing “Buy fresh” sends the line's full `needed_display`, not a pantry-subtracted remainder. |
| `/api/tasks/<week>` | GET | Cross-recipe prep-task sidecar payload (prep/active/passive classification) for the "Today's Prep" panel. `?force=1` bypasses the freshness cache. |
| `/api/tasks/<week>/saved` 🔒 | GET | Read the saved, fresh task sidecar without extraction or recovery. Returns the existing tasks payload; 404 absent, 409 stale/unsafe, 400 malformed week, 503 I/O unavailable. |
| `/api/shopping-list/saved/<week>` 🔒 | GET | Read the saved shopping note: `{week,content_hash,rows:[{id,text,completed,tag,issue}]}`; `<week>` is an ISO week or `rolling`, and for `rolling` the payload also has `window_start`, `label` (the window's label, e.g. "Dec 11 - Dec 17, 2026") and `stale` (true when `window_start` is not today, or the note has none) (`tag` is `"fallback"` on below-par staple rows, else null). No identity migration or generation. Empty legacy IDs have `identity_missing`. 404 absent, 409 unsafe identity, 400 malformed week, 503 I/O unavailable. |
| `/api/shopping-list/saved/<week>/completion` 🔒 | POST | `<week>` is an ISO week or `rolling`. Exactly `{row_id,completed:bool,expected_hash:SHA256,operation_id:UUID}`; returns the current saved payload. Exact row-ID mutation with hash precondition and durable idempotent replay; stale hash/unsafe row is 409. No pantry, purchase, trip or cook mutation. Missing list is 404; malformed input 400; I/O unavailable 503. |
| `/api/shopping-list/saved/<week>/items` 🔒 | POST | `<week>` is an ISO week or `rolling`. Exactly `{text}` — append one one-off manual row (single line, ≤200 chars, no markup). Creates the week's note if none is saved. Never regenerates; other rows, checked state and match bullets are untouched. Returns the saved payload plus `added:{id,text}`. 400 invalid, 409 unsafe note, 503 I/O unavailable. |
| `/api/tasks/<week>/<task_id>/done` 🔒 | POST | Mark a prep task done/undone. Body `{done?: bool}` (default true). |
| `/api/briefing/kitchen` 🔒 | GET | The kitchen block Selene's 06:00 morning digest carries. `?date=YYYY-MM-DD` overrides today (400 on an unparseable date). **Read-only and cheap by contract**: it parses the recipe library and reads inventory once for the whole payload, and it never regenerates the `/api/tasks` sidecar — a stale or missing sidecar just skips the two task-derived `next` rungs rather than blocking on an LLM classification pass. Response has exactly seven keys: `date`, `week`, `plate` (today's placed servings in meal order, each `{meal, recipe, leftover, for_others}` — a cook made for others on this date has a row even with no serving placed, `for_others` is true only on that cook's own date and meal, and within a meal a dish you eat comes before one you don't; a placement whose parent cook was made on any strictly earlier date is a leftover, with no lower bound: a cook from a month ago whose leftovers are eaten today still counts, and the cook can be from a different ISO week entirely, so long as one of its placements lands in today's week), `next` (the one thing to do today, or `null`; `{kind, text, detail}` where `kind` is one of `prep` (today's own sidecar step), `ahead` (a do-ahead step for the nearest future day this week), `verdict` (asking how a past cook went), or `plan-week` (nothing at all is planned)), `at_risk` (expiring inventory, most urgent first, `{item, status, expires}`), `look` (up to three suggestions, one per reason — `never-cooked`, `on-hand`, `seasonal` — `{reason, recipe, detail}`), and `degraded` (labels for any component that failed and fell back to empty/absent rather than taking the rest of the block down with it). |
| `/api/inventory` | GET | List DB inventory items. `?category=&location=` filter. Each item carries a computed `expiry_status` (`expired`/`soon`/`ok`/`null`), plus `location_source`, `last_used` and `use_count`. `location_source` records **how the row's `location` was decided**: `manual` (the user placed it, or supplied it explicitly in a request), `item` (a hand-curated `by_item` override matched), `category` (a `by_category` rule matched a real category), or `default` (nothing matched). Absent/NULL reads as `default`, and only `default` renders as unsure. `last_used`/`use_count` are written by consume-on-cook when a row is used but not safely decrementable. Backs the native app's inventory cleanup screen. |
| `/api/use-it-up` | GET | Recipes ranked by how much expiring/at-risk inventory they use, to avoid waste. `?limit=` (default 10). Returns `{at_risk, suggestions}`; staples excluded, only the actionable expiry window considered. Backs the `use_it_up` MCP tool and the meal-planner "Use It Up" panel. |
| `/api/cook-now` | GET | Recipes ranked by ingredient coverage against current inventory. `?limit=` (default 30) caps **each chip group**, not the whole list — the page filters this one payload client-side, and a global cap taken after the meal-tier weighting left the Desserts/Snacks/Drinks chips with nothing behind them. Returns `{"recipes": [{recipe, image, dish_type, group, have, total, coverage, missing, at_risk, meal_tier, protein, minutes, servings, banked, freezes_well, all_staples, score}]}`. `group` is the meal-type chip the recipe belongs to — one of `Mains`, `Breakfast`, `Sides`, `Snacks`, `Desserts`, `Drinks`. Filtering happens client-side on the `/cook-now` page; this endpoint never filters. `all_staples` marks a recipe whose every ingredient is a pantry staple; its score is demoted hard (never hidden) so perpetually-"ready" doughs and spice blends stop squatting at the top. |
| `/api/cook` 🔒 | POST | Mark a recipe cooked. Body `{recipe, servings?}` → `{recipe, consumed: [{item, unit, before, after, depleted}], use_recorded: [{item, unit}], not_tracked: [...], skipped_staples: [...]}`. Every ingredient lands in exactly one bucket. A row at quantity exactly `1.0` is a container: it is use-stamped (`last_used`, `use_count`) rather than decremented, so a recipe calling for three bay leaves cannot delete the jar. Optional/additive — inventory still self-cleans via expiry without it. Backs the `cook_recipe` MCP tool. |
| `/api/inventory/add` | POST | Add items to inventory. Body `{items: [...], trip?}`. Accepts optional per-item `unit_price`/`line_total` and an optional `trip` block (`{date, store, total, source_id, source}`) to also record into the price ledger; when supplied, `trip` must be an object with a nonempty string `source_id`. See "Receipt → Inventory Workflow" in `CLAUDE.md`. **`location` is how the caller declares provenance, so omit it unless the user actually chose the shelf.** A truthy `location` is taken as a placement the user confirmed and stamps `location_source: manual`; an absent (or falsy) one routes through `place_item` and records the real tier — `item`, `category`, or `default`, the last of which renders as unsure. A client that always sends a form default therefore records a confirmed placement that never happened and can never surface the `?` marker: the iOS app did exactly that until its Picker gained an **Auto** option (`NewInventoryItem.location` is `String?`, encoded by omission). Note the check is truthiness, not key presence, so `null` and `""` also route — but omit the key rather than leaning on that. |
| `/api/inventory/paste` | POST | Bulk-add from a pasted markdown table. Body `{markdown, commit?}` — preview (default, no write) unless `commit: true`. |
| `/api/receipt/paste` | POST | Ingest a photographed HEB receipt as pasted schema JSON (from the Claude iOS app). Body `{json, commit?}` — preview (default, no write) unless `commit: true`. Runs the full receipt pipeline via `lib/receipt_ingest.py` (trip + priced purchases + non-fee inventory, meal-plan recipe assignment); dedups on a content hash of the receipt. Response carries `mode` (`preview`/`committed`) and the engine `status` (`ingested`/`needs_review`/`skipped`). 400 on unparseable JSON. Un-gated (private tailnet, browser page sends no token) — matches `/api/inventory/paste`. |
| `/api/receipt/prompt` | GET | Plain-text prompt to paste (with a receipt photo) into the Claude iOS app; derived from `RECEIPT_SCHEMA` so it can't drift. Backs the "Copy prompt" button on `/receipt-paste`. |
| `/api/inventory/remove` | POST | Remove an item. Body `{name, location?}`. |
| `/api/inventory/update` | POST | Adjust an item's quantity. Body `{name, quantity, location?}`. |
| `/api/inventory/extend` | POST | Extend an item's expiry date. Body `{name, days, location?}` → **adds** `days` to the row's own expiry, so repeated calls accumulate. A row whose expiry has already lapsed (or is unset, or unparseable) counts from today instead, since adding to a stale date would leave it expired. Ungated. Returns `{status: "extended", item: {..., expiry_status}}` on success; `400` if name/days missing or days not int-coercible; `404` if no matching row. |
| `/api/inventory/set-expiry` | POST | Set an item's expiry to an absolute date, or clear it. Body `{name, expires: "YYYY-MM-DD" \| null, location?}`. Ungated. Returns `{status: "expiry_set", item: {..., expiry_status}}`; `400` if `name`/`expires` missing (send `expires: null` to clear) or `expires` is neither string nor null; `404` if no matching row. |
| `/api/inventory/set-category` | POST | Change an item's category. Body `{name, category, location?}` — `category` is normalized against the `CATEGORIES` vocab (unknown → `other`). Ungated. Returns `{status: "category_set", item}`; `400` if `name`/`category` missing; `404` if no matching row. |
| `/api/inventory/move` | POST | Move an item to a new location. Body `{name, to_location, location?}` — `location` is the current-row match filter, `to_location` the destination (normalized against `LOCATIONS`). If a row already exists at the destination with the same `(name, unit)`, quantities are summed and the source row dropped. Ungated. Returns `{status: "moved", item}`; `400` if `name`/`to_location` missing; `404` if no matching row. |
| `/api/inventory/freeze` | POST | Mark an item as frozen — moves it to the `freezer` location, sets `category=frozen`, and clears its expiry (freezing stops the clock). Body `{name, location?}`. Merges into an existing freezer row like `/move`. Ungated. Returns `{status: "frozen", item}`; `400` if `name` missing; `404` if no matching row. |
| `/api/inventory/bulk` | POST | Apply one action to many items in a single read-modify-write, instead of N round trips. Body `{action, refs, days?, expires?, category?, to_location?}` — `action` is one of `remove`, `extend`, `set-expiry`, `set-category`, `move`, `freeze`; `refs` a non-empty list of `{name, unit, location}`; action params are `days` (extend), `expires` (set-expiry, nullable), `category`, `to_location`. `extend` is cumulative and computed **per row** — each selected row advances from its own expiry (or from today if lapsed/unset), so a staggered selection stays staggered rather than collapsing onto one shared date. **Addresses rows by the true `(name, unit, location)` uniqueness key**, unlike the single-item routes above, which match on `(name, location)` and can therefore hit the wrong row when one name repeats across units. Ungated. Returns `{status: "applied", applied, items, removed, not_found}` — `applied` is how many refs matched a row, `items` the resulting rows (empty for `remove`, each shaped like the single-item routes' `item` including `expiry_status`), `removed` the full pre-delete rows (empty except for `remove`; replayable into `/api/inventory/add` as an undo), `not_found` the refs that matched nothing. A non-empty `not_found` does **not** fail the call — a client working from a stale list must not lose the edits that did land. `400` on unknown/missing `action`, empty `refs`, a ref missing any of `name`/`unit`/`location`, or a missing action parameter. `move` and `freeze` may merge rows: a colliding `(name, unit)` at the destination sums quantities, and two *selected* rows moving to the same destination merge into each other — so `items` can be shorter than `applied`. |
| `/api/receipts/trips` 🔒 | GET | Recent shopping trips, newest first. |
| `/api/receipts/trips/<int:trip_id>` 🔒 | GET | One trip plus its purchase line items. |
| `/api/price/trends` 🔒 | GET | Structured price-tracker data (spending, by-category totals, item trends) — JSON projection of `Price Tracker.md`. |
| `/api/nutrition/<week>` 🔒 | GET | Structured nutrition dashboard for a week — JSON projection of `Nutrition Dashboard.md`. |
| `/api/system-health` | GET | System health JSON: Ollama, vault, recent recipes, run/failure logs, Reminders queue, plus `assertions` (see below). |
| `/system-health` | GET | Interactive system health dashboard (HTML UI). |

**`assertions`** — `{checks: [...], ok, failing, unknown}` from `lib/health_assertions.run_all()`.
Everything else in this payload reports whether a component is *running*; these report whether
it is *working*. Each check is `{id, label, status, detail, consequence, fix}` where `status` is
`ok` / `failing` / `unknown`, `detail` carries the current numbers, `consequence` names what
silently stops working, and `fix` names the next action (sometimes a user action, like a Full
Disk Access grant, which no code path can perform).

Checks never raise — a probe that throws becomes `unknown`, because a health page that 500s on a
failed probe is the same class of bug the page exists to catch. Note that
`check_share_sheet_capture` reads `logs/batch_extract.log` rather than probing the Reminders
store: TCC grants are per-executable, so probing from inside the API server would answer a
question about the API server, not about the job that actually fails.

`check_server_freshness` is the one assertion about the server itself: it compares source mtimes
(`api_server.py`, `lib/*.py`, `templates/*.html`) against `lib.boot.BOOT_TIME`, the moment the
process started. The LaunchAgent imports `lib/*` once and holds it, so every edit, branch switch
and rebase widens the gap between what the server runs and what the repo says — and that gap is
not merely a stale read: a three-day-old server placed a plate and wrote `scale=1.0` where
`plan_bundle` returns `0.5`, with no error anywhere. **Unlike every other check it is also
surfaced outside `/system-health`**, as a banner injected by `_serve_page` onto
every HTML page, because the corruption lands from whatever page you are on while everything
looks normal. `lib/boot.py` must stay imported at `api_server` module scope: capture that
timestamp lazily and it records the first health *request*, which is always newer than the code,
and every stale server reports as fresh.
| `/recipe/<name>` | GET | Interactive recipe detail page with live ingredient scaling (HTML UI). Ingredients you don't have are coloured and marked `•`, ones you do `✓` with the stocked amount in the tooltip, plus a summary line under the table. Colour is never the only signal (red/green is the common colour-blindness axis, and this is read at a glance in a kitchen). Nothing is marked when inventory is empty — the legend says so instead of leaving the list looking merely unstyled. |
| `/plan-week` | GET | The Sunday-planning command center: a glanceable per-day status (slots filled + protein vs target, from `print_week.build_week_packet`) and three big actions — fill the week (`/meal-planner?week=`), review nutrition (`/nutrition-review`), print the week (`/print/week?week=`). Defaults to **next** week (`plan_week.default_week`); `?week=` overrides; prev/next nav. `?start=` (`YYYY-MM-DD` or `today`) shows the seven-day window instead (dated rows from `print_week.build_window_packet`, window prev/next nav, print link `/print/week?start=`); it is opt-in, the default stays next week. `?start=` with `?week=` is a 400, as is a bad `start`. Unplanned weeks and windows render an empty-state (200, not 404). Bookmarkable. |
| `/nutrition` | GET | 302 to `/plan-week` (the old nutrition page). `?week=` selects the week; `?start=` (`YYYY-MM-DD` or `today`) redirects to `/plan-week?start=` (the window). A bad `start`, or `start` together with `week`, is ignored and the week redirect applies (no 400). |
| `/meal-calendar` | GET | The meal calendar (HTML). `?start=` (`YYYY-MM-DD` or `today`) shows the seven-day window; the server passes the page its start and today's date (`lib.today`), so the page never reads the browser clock. `?start=` with `?week=` is a 400, as is a bad `start`. Without `start` the page is unchanged. |
| `/prep` | GET | Today's prep and what can be pulled forward (HTML). `?start=` (`YYYY-MM-DD` or `today`) shows prep for the seven days instead: tasks from every ISO week the window overlaps, merged by date (`kitchen_today.prep_tasks_for_window`). Each row carries its owning `week` and `date`, rows are keyed by (week, task id) because ids repeat across weeks, and a tick POSTs `/api/tasks/<week>/<id>/done` to that week. Window prep calls `task_extractor.extract_tasks(week, cached_only=True)`: it never calls a model and never writes, so a week with meals but no saved prep shows an unsaved draft and a note. `?start=` with `?week=` is a 400, as is a bad `start`. |
| `/print/week` | GET | Printable "week packet": the plan grid, each day's macros vs targets, the shopping list, the do-ahead prep, and every planned recipe in full with steps (default on; `?recipes=0` leaves them out). The shopping list prints **every** ingredient grouped by kitchen location (Fridge, Freezer, Pantry, Counter, Not sure where it goes), ☑ when inventory covers it and ☐ to buy, each naming its recipes (`print_week.shopping_by_location`). Owned items file under their inventory location; items to buy go where you keep the same food, then the storage table, else "Not sure". A related-item `review` match is ticked only when `print_week.same_food` confirms it (frozen blueberries = blueberries; oat flour ≠ all-purpose flour). Print-only: `items` stays the purchase-only contract. Defaults to a **rolling window: today and the six days after it** (`print_week.build_window_packet`; `?start=YYYY-MM-DD` moves the first day), so a packet printed mid-week is all future. The window usually spans two ISO weeks; each keeps its own model, and grid, macros, shopping (`shopping_list_generator.generate_shopping_list_for_dates` — ledger cooks dated in the window plus undated cooks of an overlapping week; markdown day sections in the window), prep (tasks whose day falls in the window) and recipe pages are all cut to the same dates. `?week=YYYY-WNN` prints that ISO week instead (the `/plan-week` button); `?tasks=1` regenerates prep (an LLM call) instead of the read-only cache. The week path branches ledger-vs-markdown off `generate_shopping_list`'s `source`. Recipe names link to their `/recipe-card/<name>`. Bookmarkable (in `SECTIONS`). |
| `/recipe-card/<name>` | GET | Printable "grid" (Cooking-for-Engineers matrix) recipe card: ingredients with gram weights down the left, a staircase of merged action cells (what combines with what, in order) on the right, macros/servings header, print CSS. The step grouping is AI-inferred (`lib/recipe_grid.py`, cached in a `<recipe>.grid.json` sidecar keyed by recipe mtime; `?force=1` recomputes) and flagged for review — it never rewrites the recipe's own steps. |
| `/api/window` 🔒 | GET | The rolling window read model: seven days from `?start=` (`YYYY-MM-DD` or `today`; default today, resolved by `lib.today`; anything else, or a start whose window runs past the calendar, is a 400 `{error}`). Returns `{start, today, label, dates, planned, week_sources, targets, days, warnings}`; each day is `{date, day, week, meals: [{meal, name, kind, servings}], totals}` where `week` is the ISO week that owns the date (the key for a write) and `totals` is that day's macros or `null`. Built from `print_week.build_window_packet` (no tasks, no recipe pages). `/meal-calendar` fetches it and the `get_meal_plan` connector tool with `start` reads it; `/current/meal-plan` renders the same payload (`window_view.window_payload`), and `/plan-week` and `/prep` call `print_week.build_window_packet` / `kitchen_today.prep_tasks_for_window` directly. `?week=` is not accepted (400 `{error}`); no plan in the window is a 200 with `planned: false` and seven empty days. Read-only. Each meal carries `for_others`; when true, `servings` is what you eat and may be 0. |
| `/api/day-macros` 🔒 | GET | Each day's calories, protein, carbs and fat against the whole-day targets, from the one source (`lib/day_summary.for_dates`). `?week=YYYY-Www` (Monday first) or `?start=YYYY-MM-DD\|today` (seven days; default today, resolved by `lib.today`); both, or a bad value, is a 400 `{error}`. Returns `{targets, dates, days}`; `targets` is `{calories, protein, carbs, fat}` with `null` for a target that is not set (never a default); each day is `{date, planned, totals, targets, flags: {protein_low, calories_over}, rough, rough_recipes, incomplete, excluded: [{recipe, reason, why}], meals_planned, meals_total, text}` (`totals` whole numbers, rounded once half up, `null` when nothing is planned; `error: "unreadable"` only when the day's week could not be read). `protein_low` needs breakfast, lunch and dinner planned. Ledger-owned weeks count placed servings; markdown-owned weeks count every entry in every slot. Read-only; never calls a model. |
| `/print/week.pdf` · `/print/cooking-packet.pdf` · `/recipe-card/<name>.pdf` | GET | The same three print pages as a PDF, served `inline` so any device's PDF viewer opens it (Share → Print on iPad/iPhone). Every print button (`static/print-action.js`) opens these instead of `window.print()`, which is unreliable on iOS. Each validates its input and checks there is something to print **before** rendering (400 bad week, 404 no plan/packet/recipe), then `lib/print_pdf.py` renders the real print page over loopback in headless Chromium (Playwright), white paper, US Letter. Only the page's own options pass through (`week`, `start`, `recipes`, `tasks`); `/print/week.pdf` with no `week` pins `start` to today so the render request prints the same days. A renderer failure is a 503 HTML page, never a 500. At most two renders run at once. |
| `/nutrition-review` | GET | Human review UI for weak/unresolved nutrition matches (HTML). |
| `/review` | GET | Inventory scan/review UI — interactive list of items sorted soonest-expiring first, with in-place actions: Remove (with Undo), +3d, +7d quick-extend buttons, and Refresh. Per-row checkboxes plus a header Select All raise a sticky bulk bar mirroring the same actions across the whole selection via `/api/inventory/bulk`; the selection is keyed by `(name, unit, location)` so it survives a re-render. After an expiry change the list re-sorts in place and the changed rows flash, so an item you just rescued visibly leaves the expired block. A header **Expiry / Added** control switches the ordering — "Added" sorts newest-first on `purchased`, which doubles as the date-added stamp (`add_items` stamps today on new rows only, never on a merge); rows predating the stamp sort last and read `added unknown`. The choice persists in `localStorage`. Every row's subline leads with its **storage location** and glyph, marked `?` with a tooltip when `location_source` is `default` (nothing actually resolved it), and carries a `used <when>` stamp when the row has a `last_used` — the only place consume-on-cook's use-stamping is visible, since for a container row that is the entire effect of marking a recipe cooked. A third **Location** sort blocks rows under per-location headers carrying a count and an unsure tally, unresolved rows first within each block. Correcting a row's location teaches `config/storage_locations.json`, so the same wrong guess stops recurring. Linked from the top of `Inventory.md`. |
| `/cook-now` | GET | What you could cook right now, ranked by coverage against inventory, with meal-type chips filtering client-side off one `/api/cook-now?limit=60` payload. **Each row is an `<a>` to `/recipe/<name>`** — the whole row, not just the name, so it's a real tap target on a phone; a coverage percentage alone doesn't tell you whether you want to eat the thing. Names are `encodeURIComponent`'d, which matters for real ones like `Ham Cheddar + Chive Protein Biscuits`. Rows keep `data-group` because the filter e2e tests select on it. |
| `/receipt-paste` | GET | Phone-friendly HTML page: copy the Claude-app prompt, paste the receipt JSON it returns, preview (routed items + reconciliation), then confirm to ingest. Backed by `/api/receipt/paste`. |
| `/` | GET | The web home page — **Kitchen Today**: four live cards from `lib/kitchen_today.py` (cookable-now count, recipes added this week, what's expiring, the week's plan), each a workflow entry point, over the full `SECTIONS` registry folded into a collapsed "All pages". The cards lead because the page's job is recall: a list of page names can't remind you a feature exists, but "9 recipes need nothing you don't have" does. Loads the inventory and recipe index **once** and injects them into `cook_now`/`use_it_up`, which would otherwise each re-parse the whole library. Every card degrades to a plain link if its query fails — no single card can 500 the page. |
| `/recent` | GET | Recipes newest-first by when they arrived, grouped under Today / Yesterday / weekday / date, linking to `/recipe/<name>`. Ordered by **file birth time, not mtime** — the nutrition resolver rewrites recipe files long after they land, so an mtime ordering would reshuffle on every backfill. Surfaces `recipe_index`'s `added` field.  Above the recipes, a **Couldn't import** section lists links the hourly batch importer gave up on (URL, date, short reason), read from the batch job's `dead_letter.json` at `paths.dead_letter_path()` (`KITCHENOS_BATCH_LOGS`); hidden for any URL the library already has as a `source_url`, cleared by a successful `/extract` of that URL, masked of URLs in the reason, absent when there are none, and a missing or malformed file renders nothing rather than failing the page. |
| `/api/recipes/<name>/pairings` 🔒 | POST | Replace the recipes this one goes with. Body `{pairs_with: [exact recipe names]}`, case ignored; `[]` clears. An unknown name, or the recipe itself, is a 400 with close matches and writes nothing. Returns `{recipe, pairs_with}`. `GET /api/recipes/<name>` returns `pairs_with` plus `pairs_with_missing` (names no longer in the library); `/recipe/<name>` shows them as links. |
| `/api/recipes/<name>/servings` 🔒 | POST | Set a recipe's servings count and recompute its nutrition. Body `{servings}` (whole number, 1–200). **This is what turns whole-batch macros into per-serving ones:** the engine derives per-serving as `total / servings`, and with `servings` missing it divides by 1 and publishes the batch total. Writes frontmatter, clears any `servings_inferred` / `servings_needs_review` flag (a typed count is a measurement, not an estimate — same rule `backfill_servings.py` uses for a stated yield), then recomputes **after** the write, since the engine reads `servings` back off the file. Backs the file up first. Fired by the "How many servings does it make?" form on `/recipe/<name>`. |
| `/api/nutrition-review/recipes` 🔒 | GET | Ranked queue of recipes needing nutrition review, worst first (lowest coverage, then lowest confidence). Frontmatter-only — fast. |
| `/api/nutrition-review/recipe/<name>` 🔒 | GET | Recompute one recipe's nutrition live (deterministic, no LLM) and return an audit-trail view with USDA candidates for weak/unresolved items. |
| `/api/nutrition-review/resolve` 🔒 | POST | Pin a human food match (or mark an item resolved-as-zero) so the nutrition engine's cache uses it on the next recompute. |
| `/api/nutrition-review/recompute` 🔒 | POST | Rerun the nutrition engine for one recipe file and persist + return the new summary. |
| `/api/week-board/<week>` 🔒 | GET | Serving-ledger board view of a week (`serving_ledger.week_board`) — cooks and their placements, `planned_meals`, `freezer`, `day_totals` (raw float sums; the meal calendar reads them until Track T slice T2) and `day_macros: {targets, days}` (the same Day records as `/api/day-macros?week=`, or `null` when they could not be built; the planner day row prints them). The old `day_summary` key is gone. |
| `/api/week-board/<week>/import-legacy` 🔒 | POST | One-time conversion of a hand-edited week into the serving ledger (`lib.week_view.import_legacy_week`). |
| `/api/cooks` 🔒 | POST | Create a cook — one preparation of a recipe at a fractional scale (serving ledger). When the recipe contains a disliked ingredient (see **Dislike warnings** below), the 201 body also carries `dislike_hits`. `for_others: true` marks food made for other people: `initial_placement_count` (the servings you eat) then defaults to 0 instead of 1. Every cook carries `for_others` and `for_others_servings` (made minus placed; 0 for an ordinary cook), and a for-others cook always has `unassigned: 0`. Eating more servings than the batch holds is a `400`. |
| `/api/cooks/<int:cook_id>` 🔒 | GET | Return the raw current ledger cook, including placements, unassigned servings, cooked state and bundle identity; 404 absent. Resolves typed native cook IDs without title matching, generation or mutation. |
| `/api/cooks/<int:cook_id>/schedule` 🔒 | POST | `{date,meal,start,timezone,duration_minutes,servings_to_eat,expected_unplaced?:bool}` → `{cook,schedule}`. Schedule an eligible uncooked single-recipe cook through the ledger. Offset-bearing start, IANA timezone, same week, 15-minute steps, 15–360-minute duration and finish by midnight are required. First placement requires positive servings; existing anchor servings and unrelated leftovers are preserved. Optional `expected_unplaced` is checked inside the write transaction: mismatch/nonboolean is 400. Native omitted anchored servings are explicit null, accepted only with `expected_unplaced:false` and a current anchor; absent precondition retains legacy positive-serving validation. Only a for-others cook may be scheduled with `servings_to_eat: 0`, which places no serving. |
| `/api/cooks/<int:cook_id>/schedule` 🔒 | DELETE | Remove only the timed reservation; preserve cook, meal/serving placements, scale, inventory and cooked state. Repeated unscheduling is a no-op; absent cook is 404. |
| `/api/cooks/<int:cook_id>` 🔒 | PATCH | Update a cook. Body accepts any of `scale`, `servings_produced`, `date`, `meal`, `notes`, `cooked_at`, plus the post-eating verdict: `make_again` (`true`/`false`/`null`) and `cook_note` (free text). `make_again` is strictly binary — anything other than a bool or null is a `400`, since a stray `4` would store as truthy. `null` means *not judged*, which is deliberately distinct from `false`. Writing a verdict or yield also refreshes `cook_count` / `observed_servings` / `make_again_count` / `verdict_count` / `last_cooked` on the recipe note (best-effort; a missing note never fails the write). Also `for_others` (strict boolean), optionally with `servings_to_eat`, which sets the serving count at the cook's own date and meal. Without it, turning the marker on means 0 and turning it off means 1 (or what is left of the batch). Other dates' leftovers and freezer servings are untouched. `servings_to_eat` alone, or a dish on a plate, is a 400; more than the batch holds is a 409. |
| `/api/cooks/<int:cook_id>` 🔒 | DELETE | Delete a cook and its placements. |
| `/api/cooks/<int:cook_id>/move` 🔒 | POST | Move a scheduled cook to another slot. Body `date` + `meal`. Re-anchors the cook **and** re-points the slot placements sitting at its old anchor, merging into any placement already at the destination; placements in other cells (planned leftovers) are left alone. Rejects a `date` outside the cook's `week` with a `400` — `cooks.week` is not updatable and `week_board()` filters on it, so such a cook would render on no board at all. |
| `/api/cooks/<int:cook_id>/freeze-rest` 🔒 | POST | Bank the cook's `unassigned` servings in the freezer in one call. No body. A no-op returning `200` when nothing is left over, so a double-tap neither errors nor double-banks. Previously the only route into the freezer was dragging a serving chip onto the planner's sidebar tray — a gesture needing board mode, an open sidebar and a mouse. |
| `/api/freezer` 🔒 | GET | What's banked, grouped by recipe and **oldest first** (a freezer is FIFO). Returns `{freezer: [{recipe, servings, banked_on, placement_ids, protein, calories, total_protein, total_calories}], totals: {servings, protein, calories}}`. `banked_on` prefers `cooked_at` over the planned `date` over `created_at` — only the first means "this exists". Macros pass the `implausible` **bounds** only — deliberately looser than `day_totals`, which applies the full `eligible_macros` gate: the day row is a claim about what you ate, while the freezer is an inventory of real food and a low-coverage portion is still a portion. An unpriced or implausible recipe reports `null` macros while still contributing its **servings**. |
| `/api/command` 🔒 | POST | Run one spoken or typed command. Body `{text, context}` where `context` is `{screen, recipe?, week?, date?, cook_id?}` — typed and validated, never a URL. Returns one of `{status:"done", command_id, undo, lines, warnings, navigate, href, actions}`, `{status:"ask", command_id, key, question, options:[{id,label}]}` (empty `options` means "say it differently"), `{status:"confirm", command_id, lines, actions}`, or `{status:"failed", reason}`. Code decides everything it can; a local model is asked only to pick one of several feasible actions, and if it declines the options come back as `ask`. Repeating the same text and context within 5 s returns the first result. `href` is the same-origin path for `navigate` (from `lib/command/destinations.href_for`), or null when there is no web page to open. |
| `/api/command/<id>/answer` 🔒 | POST | Continue a paused command: `{option:<id>}` for `ask`, `{confirm:true}` for `confirm` (anything else cancels). 400 if the option was not offered; 409 if the command is not waiting. |
| `/api/command/<id>/undo` 🔒 | POST | Reverse a `done` command by restoring the before-snapshot of every row it touched. 409 `{status:"refused", reason}` if any of those rows has changed since; 409 if there is nothing to undo. |
| `/api/command/warm` 🔒 | POST | Load the local decider model in the background so the first command isn't a cold load. Returns `202 {status:"warming"}` immediately, or `202 {status:"skipped"}` when `KITCHENOS_NO_LLM` refuses inference. Never errors. Called by the command bar when its sheet opens. |
| `/api/placements` 🔒 | POST | Create a placement — assign a cook's servings to a (destination, date, meal, count) slot. |
| `/api/placements/<int:pid>` 🔒 | PATCH | Update a placement. |
| `/api/placements/<int:pid>` 🔒 | DELETE | Delete a placement. |
| `/api/placements/<int:pid>/move` 🔒 | POST | Move a placement to a new destination/date/meal. |

### Request and persistence contracts

- Flask has already decoded request values. `/refresh` and `/reprocess` validate
  each `file` once with `contained_markdown`, which resolves the Markdown path
  beneath the configured recipes root; the server does not decode it again.
- The four shopping-list mutation/preview handlers — `/generate-shopping-list`,
  `/send-to-reminders`, `/api/shopping-list/preview`, and
  `/api/shopping-list/confirm` — accept only real canonical ISO weeks
  (`YYYY-WNN`), except that `/generate-shopping-list` and
  `/api/shopping-list/preview` also take the list key `rolling`, and
  `/send-to-reminders` and `/api/shopping-list/confirm` answer `rolling` with a
  400. `parse_iso_week` rejects noncanonical and impossible weeks, and
  `shopping_list_path` builds the resulting filename beneath the configured root.
- Ordinary inventory additions merge matching case-insensitive
  `(name, unit, location)` keys inside one `BEGIN IMMEDIATE` transaction. Whole-set
  reconciliations take that write lock before reading their snapshot, then replace
  the set in the same transaction.
- On `POST /api/inventory/add`, a supplied `trip` must be an object with a
  nonempty string `source_id`; malformed trip payloads return 400 before any
  inventory, trip, or purchase write.
- Receipt ingestion treats a duplicate `source_id` as a successful no-op. A
  valid receipt commits its trip, purchases, and non-fee inventory merge together;
  a needs-review receipt intentionally persists only its trip and purchases.
  Inventory and Cook Now views refresh only after a valid stock commit, under a
  serialized full read-and-render lock. Every ordinary exception at that public
  post-commit boundary is caught and logged, so it never makes a durable receipt
  retryable.

## 2. MCP tools

20 tools, defined once in `mcp_server.py` (`TOOLS`; implementations in
`lib/mcp_tools.py`, which wraps the HTTP API above plus the Things 3 URL
scheme) and served two ways:

- **Local** — `python mcp_server.py` (stdio, Claude Desktop): all 20 tools.
- **Remote** — `remote_mcp_server.py serve` (Streamable HTTP + OAuth, claude.ai /
  Claude app custom connector, `com.kitchenos.mcp-remote`): the 18 tools marked
  **R** below. See `docs/OPERATIONS.md` → "Remote MCP connector".

Every tool carries MCP annotations: 🔍 = `readOnlyHint: true`; ✏️ = changes
data (`destructiveHint` on removals and cooks). All tools except
`create_things_task` require the API (`/health`); they return a fixed "API
server is not running" message otherwise. Tools taking `week` default to the
current ISO week. `KITCHENOS_MCP_API_BASE` overrides the loopback API base
(scratch testing).

### Recipes

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `search_recipes` | 🔍 R | `(query=None, cuisine=None, protein=None, ingredient=None, limit=50)` | Search by name/short name, cuisine, protein, or an ingredient substring (`GET /api/recipes[?ingredient=]`). |
| `find_recipes_by_ingredients` | 🔍 R | `(ingredients: list[str], limit=15)` | Rank recipes by shared ingredients. `POST /api/recipes/by-ingredients`. |
| `get_recipe` | 🔍 R | `(name: str)` | Full recipe details, `pairs_with` included. `GET /api/recipes/<name>`. |
| `set_pairings` | ✏️ R | `(recipe, pairs_with: list[str])` | Replace the list of recipes that go with `recipe` (`[]` clears). `POST /api/recipes/<name>/pairings`. |
| `save_recipe` | ✏️ R | `(recipe_name, ingredients: list[dict], instructions: list[dict], description="", servings=4, cuisine=None, protein=None, dish_type=None, difficulty=None, prep_time=None, cook_time=None, pairs_with: list[str]=None)` | Save a recipe from conversation. `POST /api/recipes/save`. |
| `extract_recipe` | ✏️ R | `(url: str)` | Extract + save from a video/recipe URL. `POST /extract`. Waits 45 s, then reports "still extracting" while the worker finishes (clients time out long before the API's 5-minute bound). |

### Meal plans & shopping lists

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `get_meal_plan` | 🔍 R | `(week=None, start=None)` | View a week's plan, `GET /api/meal-plan/<week>`; or `start="today"` (or `YYYY-MM-DD`) for the seven days from that date, `GET /api/window?start=` (can span two ISO weeks, each day names its week). Give one of `week` and `start`; both is an error. A dish made for others carries for_others; its servings is what you eat and may be 0. |
| `get_shopping_list` | 🔍 R | `(week=None)` | Saved list rows with checked state; every row starts with a handle `#N` (its 1-based position in the rows the API returns, not in the unchecked-first printout) a `list_version` in the header, and a staple fallback row ends with `(fallback)`. `week="rolling"` is the next-7-days list (all five shopping tools below take it; with no `week` they use the current ISO week; for `rolling` the MCP process computes no dates. `get_shopping_list`, `check_off_shopping_item` and `add_shopping_item` first rebuild a `rolling` list whose saved payload says `stale: true` with `POST /generate-shopping-list {week:"rolling"}`, the same request the page makes; if that fails they use the stale list and the reply says "built for <label>; could not update: <reason>". A missing note is not built by a read or a check-off). `GET /api/shopping-list/saved/<week>`. |
| `preview_shopping_list` | 🔍 R | `(week=None)` | Need-to-buy vs. inventory matches, nothing saved. `POST /api/shopping-list/preview`. |
| `generate_shopping_list` | ✏️ R | `(week=None)` | Generate and save the list. `POST /generate-shopping-list`. |
| `add_shopping_item` | ✏️ R | `(item, week=None)` | One-off item outside recipes, as a manual row that survives regeneration. `POST …/saved/<week>/items`. |
| `check_off_shopping_item` | ✏️ R | `(item, checked=True, week=None, list_version=None)` | Check/uncheck one row, matched by a printed line (`#N text`; verified against the row), a bare `#N` with `list_version`, id, exact text, or a unique substring; text ending in `(fallback)` matches only staple-fallback rows. Two rows with the same text are refused with candidates listed by `#N`, tag and checked state. A pasted printed line may keep its `- [ ] ` checkbox. A staple's fallback row is hidden only when the non-fallback rows naming it cover the whole shortfall: a manual row with no amount, or amounts (summed, same unit or exactly convertible) at least the shortfall; otherwise it stays and asks for the full shortfall. Counted amounts cover only in the same unit or as a bare count ("3 garlic") against a `ct` shortfall; cloves, slices, pieces etc. never do. Known limits: a recipe row of the full shortfall or more hides the staple even though cooking uses it; "a few …"/"some …" manual rows count as no-amount rows and cover. Optimistic: `POST …/saved/<week>/completion` with the list's current `content_hash`. |
| `send_to_reminders` | ✏️ R | `(week=None)` | `POST /send-to-reminders`; `week="rolling"` returns the API's 400 as a plain error (uses the week's list, else the saved default; with neither it returns the list names and sends nothing). |
| `get_default_reminders_list` | 🔍 R | `()` | Saved default + available lists. `GET /api/apple-integration/status`. |
| `set_default_reminders_list` | ✏️ R | `(name)` | Save the default by exact name (case-insensitive). `PUT /api/apple-integration/defaults/shopping` `{title}` or `{destination_id}` (null clears). |
| `add_meal_to_plan` | ✏️ R | `(recipe, date, meal="dinner", servings_made=None, leftovers: list[dict]=None, notes=None, include_pairings=False, for_others=False, servings_to_eat=None)` | Ledger-only: `POST /api/cooks` (exact recipe name required; near misses are suggested, nothing written), then `POST /api/placements` per leftover `{date, meal, count?}`. A double-tap returns the existing cook. The reply suggests the recipe's `pairs_with`; `include_pairings=True` plans each as its own cook on the same date and meal at that recipe's servings, skipping one already in the slot. One side failing leaves the rest planned. |
| `set_cook_for_others` | ✏️ R | `(date, meal, recipe, for_others=True, servings_to_eat=None)` | Marks a planned dish as made for other people, or undoes it: `PATCH /api/cooks/<id>`. Leftovers and freezer servings are untouched; a dish on a plate is refused. |
| `remove_meal_from_plan` | 🗑 R | `(date, meal, recipe=None)` | Cook slot → `DELETE /api/cooks/<id>` (the whole cook, with its leftovers and freezer servings); leftover slot → `DELETE /api/placements/<id>`. Never removes a cooked meal. Refuses a dish for others that has no serving of yours in that slot and has freezer or thrown-out servings. |
| `update_meal_plan` | ✏️ local | `(week, days)` | Legacy `PUT /api/meal-plan/<week>`. **Not remote**: it writes scale-less Markdown over ledger cooks. |

### Inventory & cooking

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `list_inventory` | 🔍 R | `(category=None, location=None)` | Inventory / pantry view. `GET /api/inventory`. |
| `use_it_up` | 🔍 R | `(limit=10)` | Recipes that use expiring food. `GET /api/use-it-up`. |
| `cook_now` | 🔍 R | `(limit=10)` | Cookable-now recipes per group, with what's missing. `GET /api/cook-now`. |
| `add_to_inventory` | ✏️ R | `(items: list[dict], trip: dict = None)` | Batch add; optional `trip` records prices (nonempty `source_id` required). `POST /api/inventory/add`. |
| `update_inventory_item` | ✏️ R | `(name, quantity, location=None)` | Set quantity. `POST /api/inventory/update`. |
| `remove_from_inventory` | ✏️ R | `(name, location=None)` | Remove (used up). `POST /api/inventory/remove`. |
| `cook_recipe` | ✏️ R | `(recipe, servings=1.0)` | Mark cooked; decrements non-staples. `POST /api/cook`. |

### Par staples (DB, not API)

Items always kept stocked: `(name, quantity, unit, category)` in the `par_staples` table, seeded once on table creation. Below-par staples become `fallback` rows when a list is generated. Not the same as `config/pantry_staples.json` (ingredients assumed on hand).

Names are matched exactly or through the `staple_links` table: a local model decides once per new inventory name whether it is the same product as a staple (`lib/staple_links.py`).

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `list_staples` | 🔍 R | `()` | Par level, category, on-hand amount from inventory (or "can't compare units"), and the other item names that count toward it. |
| `set_staple_match` | ✏️ R | `(staple, item, matches)` | Link an inventory name to a staple, or undo a wrong link. Never overwritten by the model. |
| `add_staple` | ✏️ R | `(name, quantity=1, unit="ct", category="other")` | Add, or update the par of a same-named staple (case-insensitive). |
| `remove_staple` | 🗑 R | `(name)` | Stop tracking; touches neither inventory nor any saved list. |

### Nutrition, schedule & food log (vault, not API)

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `get_nutrition_targets` | 🔍 R | `()` | `My Macros.md`: calories, protein, carbs, fat, fiber, water_oz. |
| `get_schedule` | 🔍 R | `(start_date=None, days=7)` | `My Schedule.md` cook minutes + synced planning calendar (workouts flagged). |
| `get_food_log` | 🔍 R | `(date=None, end_date=None)` | `Food Log/YYYY-MM-DD.md`, totals vs targets, ≤31 days. |
| `log_food` | ✏️ R | `(food, meal_slot, date, time, items, recipe, recipe_servings, calories…fiber, confidence, notes, skipped)` | Caller estimate > recipe × servings > FDC engine on `items`. |
| `update_food_log_entry` | ✏️ R | `(entry_id, date=None, …)` | Only passed fields change. |
| `delete_food_log_entry` | 🗑 R | `(entry_id, date=None)` | |
| `log_water` | ✏️ R | `(ounces, date=None, mode="add")` | |
| `add_food_log_note` | ✏️ R | `(note, date=None, time=None)` | Day-level note. |

### Other

| Tool | | Signature | Purpose |
|------|-|-----------|---------|
| `create_things_task` | ✏️ local | `(title, notes=None)` | Things 3 via `things:///add`. Not remote (opens a URL on the Mac). |

## 3. Siri / App Intents surface

Shared Siri and Shortcuts entry points are defined in
`KitchenOSKit/Sources/KitchenOSKit/Intents/` and use `KitchenOSClient`.
Its defaults connect iOS over Tailscale and macOS over localhost; both are
configurable via `UserDefaults["kitchenos.baseURL"]`. A configured bearer from
`CredentialStore` is attached automatically, matching the server's optional
`KITCHENOS_API_TOKEN` policy. Existing add-to-plan/assistant writes retain their
confirmation gates. The five Mac Apple actions below use the shared serialized
Apple integration service and execute the explicitly configured action; they do
not add a universal confirmation step to every mutation.

| Intent | Parameters | Backing endpoint(s) | Purpose |
|--------|-----------|----------------------|---------|
| `FindRecipesByIngredientIntent` | `ingredient: String` | `GET /api/recipes?ingredient=<term>` | "Find recipes with chicken" — substring match against each recipe's ingredient list. |
| `SmartFindRecipesIntent` | `query: String` (free-text mood/craving) | On-device `RecipeAI.parseQuery` (when Apple Intelligence is ready) then `GET /api/recipes?ingredient=`; falls back to the same endpoint directly (no smart parse) otherwise | "What can I make that's spicy and quick" — natural-language recipe search. |
| `GetMealPlanIntent` | `day: DayOfWeek?` (optional) | `GET /api/meal-plan/<week>` (current ISO week) | "What's for dinner this week / on Tuesday?" |
| `SuggestForMealPlanIntent` | `day: DayOfWeek?`, `meal: MealSlot?` (both optional — first empty slot if omitted) | `GET /api/meal-plan/<week>` then `POST /api/suggest-meal` | "Suggest something for Tuesday dinner" — waste-aware recipe suggestion for an empty slot. |
| `AddRecipeToMealPlanIntent` | `recipe: RecipeEntity`, `day: DayOfWeek`, `meal: MealSlot` | Read-modify-write: `GET /api/meal-plan/<week>` then `PUT /api/meal-plan/<week>` (no dedicated add endpoint) | "Add X to Thursday's dinner" — schedules a recipe into a plan slot, behind a Siri confirmation. |
| `GetRecipeNutritionIntent` | `recipe: RecipeEntity` | `GET /api/recipes/<name>` | "How many calories are in X" — reads `nutrition_calories`/`nutrition_protein`/etc. off the recipe detail response. |
| `SummarizeRecipeIntent` | `recipe: RecipeEntity` | `GET /api/recipes/<name>`, then on-device `RecipeAI.summarize` | On-device summary of a recipe's steps/ingredients — no separate summarization endpoint. |
| `AskKitchenOSIntent` | `request: String` (free-text, open-ended) | Indirect — delegates to `MealPlanAssistant`/`RecipeAI` (on-device LLM + tools), which itself calls into `KitchenOSClient`; any proposed write goes through the same read-modify-write `addRecipe`/`putMealPlan` path after a confirmation gate | Freeform natural-language entry point ("what should I make tonight", "add pasta to Friday"). |
| `OpenKitchenOSWebIntent` | `kind: WebNavigationKind`, `recipeName: String?`, `date: String?` | `POST /api/browser-handoffs` | Non-discoverable foreground continuation from `AskKitchenOSIntent`; opens the resolved web destination in the default browser. |
| `OpenRecipeIntent` | `target: RecipeEntity` | None — pure in-app navigation via `RecipeRouter`, no HTTP endpoint | Opens a recipe directly in the app (e.g. tapping the indexed entity in Spotlight). |

`KitchenOSClient` also exposes `recipesByIngredients(_:limit:)` →
`POST /api/recipes/by-ingredients` and `inventoryItems()` → `GET /api/inventory`,
used by in-app UI (not currently wired to a dedicated Siri intent).

See `docs/superpowers/specs/2026-06-21-siri-app-intents-voice-design.md` for
the original design rationale and phrase catalogue.

### Mac Apple actions

These five actions are in `KitchenOSSiri/Sources/Intents/AppleIntegrationIntents.swift`,
compiled only on macOS. Buttons and intents share `AppleIntegrationCoordinator`.
They require the designated Mac's local server; missing connection, permission or
destination continues in the foreground to setup and asks the caller to rerun.

| Action / metadata identifier | Parameters | Semantics |
|---|---|---|
| Send Shopping List to Reminders / `SendShoppingListToRemindersIntent` | Date in week (default today) | Activate the selected shopping week using its chosen writable list, then sync active scopes. |
| Send Prep Tasks to Reminders / `SendPrepTasksToRemindersIntent` | Date in week (default today) | Activate the selected prep week using its chosen writable list, then sync active scopes. |
| Sync Cooking Calendar / `SyncCookingCalendarIntent` | Date in week (default today) | Activate the selected cooking week/calendar; export eligible existing schedules. |
| Schedule Cooking / `ScheduleCookingIntent` | Week date, exact planned cook entity, start, duration (default 60), meal (default dinner), optional servings | Refetch cook by ledger ID, validate and POST its schedule. First placement requires servings. Existing portions stay unchanged. Reconcile only if this cooking week is already active; otherwise report the KitchenOS save and direct the caller to Sync Cooking Calendar. |
| Sync KitchenOS / `SyncKitchenOSIntent` | None | Reconcile already active weeks; does not activate historical scopes. |

The week parameter resolves through the local timezone's ISO week-year. Entities
use ledger integer IDs, never recipe/display titles. Reports distinguish setup,
paused, queued, conflicts, unavailable and acknowledged delivery; counts are
**overall sync across active weeks**, not proof that one chosen cook was delivered.
A successful schedule followed by failed sync is reported as saved in KitchenOS
with Apple delivery unconfirmed.

Build metadata must contain all five discoverable action identifiers in
`Contents/Resources/Metadata.appintents/extract.actionsdata`. This does not prove
installed discovery or execution. Create named Mac Shortcuts from the action
library; no new automatic Mac phrases are registered. iOS has no Apple writer or
these five Mac actions.

## Native Apple integration (model version 1)

`lib/apple_integration/routes.py` registers every route below under
`/api/apple-integration`. All use the shared authorization policy: explicit open access bypasses the
bearer/session gate; otherwise localhost is exempt and remote callers need the
configured `KITCHENOS_API_TOKEN` bearer value. **Local writer** routes additionally require the shared local-client check: the
immediate socket must be loopback and any nearest `X-Forwarded-For` hop must also
be loopback. Caddy-forwarded remote clients are rejected even with a valid bearer,
an unset token or open access; direct remote clients cannot spoof local authority. Settings/status may be used by
iOS; iOS never becomes a second EventKit writer.

Errors are `{error: string}`: 400 malformed/unknown/missing fields, 401 bad remote
bearer, 403 nonlocal writer/stale owner/paused writer, 409 stale revision or
conflicting lifecycle, 413 oversized complete batch. Source IO/recovery failures
return 503 `{error:"Source recovery unavailable; retry", retryable:true,
report:SyncReport}`. The bridge accepts at most 2 MiB JSON, 5,000 observations,
and no duplicate observation tokens. Complete work output is also bounded to
2 MiB and 5,000 combined items, retained items, operations and retry observations.
Overflow fails; no array is truncated or interpreted as deleted membership.
No endpoint accepts a file path.

### Shared JSON types

All keys are snake_case. UUIDs are canonical lowercase UUID strings. ISO weeks
are exact `YYYY-Www` keys, not display labels. Types below list every wire key;
`?` means nullable, not an omitted required property.

```text
BridgeContext = {owner_id:UUID, owner_generation:int>0}
Locator = {calendar_id:string, item_id:string, external_id:string?}
DueValue = null | {date:"YYYY-MM-DD", time:"HH:MM"?, timezone:IANA-name?}
SourceItem = {logical_id:string, domain:"shopping"|"prep"|"cooking",
  week:ISO-week, title:string, fields:object, source_revision:SHA256,
  state:"active"|"retired"|"history"|"conflict"}
SyncItem = SourceItem + {revision:int>0, generation:int>0, token:UUID,
  destination_id:string, locator:Locator?, common_fields:object?}
  (SyncItem.state also permits "suppressed".)
Observation = {token:UUID, generation:int>0, revision:int>0,
  availability:"present"|"missing"|"unavailable", locator:Locator?,
  title:string?, fields:object, absence_confirmed:bool,
  issue:null|"unsupported_all_day"|"unsupported_recurrence"|"identity_ambiguous",
  has_user_notes:bool?}
AppleOperation = {operation_id:UUID, token:UUID, generation:int>0,
  revision:int>0, action:"upsert"|"delete", destination_id:string,
  locator:Locator?, title:string, fields:object, expected_apple_hash:SHA256?}
SyncReport = {created:int, updated:int, deleted:int, queued:int,
  conflicts:int, unavailable:int, last_success:offset-ISO-timestamp?}
Scope = {domain, week, destination_id, status:"active"|"paused"|"archived",
  revision:int>0}
ConflictSummary = {conflict_id:UUID, token:UUID, field:string, revision:int>0}
ObservationRetry = {request_id:UUID, observations:[Observation]}
OwnedRemovalItem = {token:UUID, expected_revision:int>0, observation:Observation}
```

Reminder fields are exactly `{completed:bool, due:DueValue}`. Date-only due has
null `time` and `timezone`; a timed due requires both. Cooking fields are exactly
`{start:offset-ISO-timestamp, timezone:IANA-name, duration_minutes:int}`. Use the
specified timezone's local offset representation consistently. An ordinary
present observation requires a non-null title and all domain fields. Unsupported
all-day/recurring/ambiguous objects use `issue`; never coerce them into valid
cooking fields. Unavailable/missing observations may use `{}`. Only complete,
readable native reconciliation may set `absence_confirmed:true` on `missing`.

The Apple hash is SHA-256 of UTF-8 canonical JSON **`{"title":title,"fields":fields}`**:
lexicographically sorted object keys, no whitespace, unescaped Unicode, finite
JSON values. The native adapter must verify the object's exact ownership marker
`kitchenos-native://item/<token>`, generation/identity and this hash immediately
before every mutation. A locator alone is not ownership. Search all readable
relevant stores to disambiguate moved/reidentified objects. A null expected hash
permits first creation only after the adapter's available identifier/marker
searches find no owned object; finding one requires observation/recovery.
Public EventKit cannot prove global Calendar absence. A previously linked,
unlocatable Calendar event stays unavailable. For a never-linked first export,
finite recovery windows leave a residual duplicate risk if an interrupted save
was moved beyond every searched window before its locator was acknowledged. Never
adopt old AppleScript reminders, clear a list/calendar, or mutate foreign objects.

### Exact endpoint envelopes

| Method and suffix | Request | Successful response |
|---|---|---|
| POST `/owner` (**local writer**) | `{owner_id:UUID, permissions?:{domain:Permission}, destinations?:{domain:[{id:string,title:string}]}}` | `{model_version:1, context:BridgeContext, status:IntegrationStatus}` |
| DELETE `/owner` (**local writer**) | `{context:BridgeContext}` | `IntegrationStatus` |
| PUT `/settings` | `{paused:bool, expected_revision:int>0}` | `IntegrationStatus` |
| PUT `/scopes/<domain>/<week>` | `{domain, week, destination_id:string, state:"active"|"paused"|"archived", expected_revision:int>=0}` | `{scope:Scope, report:SyncReport}` |
| GET `/status` | No body | `IntegrationStatus` |
| GET `/work` (**local writer**) | Query `owner_id=<UUID>&owner_generation=<positive integer>`; no body | `WorkBatch` |
| POST `/observations` (**local writer**) | `{context:BridgeContext, request_id:UUID, complete:true, observations:[Observation]}` | `{operations:[AppleOperation], report:SyncReport}` |
| POST `/operations/<uuid>/ack` (**local writer**) | `{context:BridgeContext, operation_id:UUID, outcome:"saved"|"deleted"|"changed"|"failed", locator:Locator?, observed_fields:object, observed_hash:SHA256?}` | `{report:SyncReport}` |
| POST `/operations/<uuid>/recover-saved` (**local writer**) | `{context:BridgeContext, ack:OperationAck, observation:Observation}`; saved ack operation ID matches path | `{report:SyncReport}` |
| POST `/sync/complete` (**local writer**) | `{context:BridgeContext, scopes:[Scope], request_ids:[UUID]}`; exact scopes from fresh work and completed observation request IDs covering its current items | `{report:SyncReport}` |
| POST `/conflicts/<uuid>/resolve` | `{choice:"keep_kitchenos"|"keep_apple"|"keep_manual"|"restore", expected_revision:int>0}` | `{report:SyncReport}` |
| POST `/items/<token>/restore` | `{expected_revision:int>0}` | `{item:SyncItem, report:SyncReport}` |
| POST `/items/remove-owned` (**local writer**) | `{context:BridgeContext, request_id:UUID, items:[OwnedRemovalItem]}` | `{operations:[AppleOperation]}` |
| GET `/links/<token>` | No body | `{domain, week, source_id:string, state:string}` |
| GET `/items` | Exactly query `domain=<domain>&week=<ISO-week>` | `{items:[SyncItem + {has_due_override:bool,due_override:DueValue}]}` including retained generations; maximum 5,000 items / 2 MiB. No refresh or recovery. |
| GET `/conflicts/<uuid>` | No body | `{conflict_id,token,field,revision,source,apple,choices}` for an open conflict; 409 closed/missing. Recorded source/Apple evidence, not a fresh Apple scan. |

Path domain/week and operation ID must match their payload. Initial scope creation
uses `expected_revision:0`; later edits use `Scope.revision`. Owner settings start
at revision 1; use `IntegrationStatus.settings_revision`. Item restoration/removal
uses **item** revision, while conflict resolution uses **conflict** revision.
Conflict detail advertises only currently supported choices; revalidation still
occurs on POST. `source_recovery` offers manual separation, plus restore only for
a suppressed item; present Apple evidence alone cannot make an unreadable source
safe to import. Opening `kitchenos-native://item/<token>` resolves the exact source
and displays it without mutation; missing, historical or retired sources explain
their state without creating replacements.

`Permission` is one of `unknown`, `not_determined`, `denied`, `restricted`,
`authorized`, `write_only`, or `unavailable`. Owner registration optionally replaces
the full reported permission/destination maps; omitted maps are preserved. It is
also the permission/status refresh call. One owner UUID reconnects idempotently.
Replacement requires explicit quiescent disconnection; pending operations,
imports, requests or resolutions prevent it. Disconnection leaves Apple objects
and source data in place, increments owner generation, and invalidates old clients.

```text
IntegrationStatus = {
  model_version:1, configured:bool, connected:bool, paused:bool,
  settings_revision:int>=0, report:SyncReport,
  permissions:{domain:Permission}, destinations:{domain:[{id,title}]},
  scopes:[Scope], conflicts:[ConflictSummary] (maximum 100 summaries)
}
WorkBatch = {
  model_version:1, context:BridgeContext, items:[SyncItem],
  operations:[AppleOperation], scopes:[Scope], report:SyncReport,
  paused:bool, retry_requests:[ObservationRetry], retained_items:[SyncItem]
}
```

`report.conflicts` counts all open conflicts even when the summary list reaches
100. `queued` counts durable pending operations/recovery work; it never means
Apple delivery. Permission reports reflect the native owner's latest report.
`report.unavailable` counts active, latest-generation items whose stored
observation is still current for the item revision and is unavailable, uncertain
missing, or carries a stored issue. A present observation with an issue (such as
`identity_ambiguous`) instead opens a conflict without storing that observation;
it appears in `report.conflicts`, not `report.unavailable`. A `/work` response
also counts unreadable source scopes from its refresh; a `/observations` response
also counts unavailable or uncertain-missing observations in its submitted
batch. Each response shows the larger stored or transient unavailable count.
Paused/archived scopes, retired items, and observations made before a source
revision changed are excluded from the stored count. A linked retired item with
an unavailable or uncertain-missing Apple observation opens
`retired_unavailable` review and appears in `report.conflicts`; it stays in
`/work` until resolved. Source failures do not imply Apple deletion. Status
reads only the bridge journal; it does not perform source inference or native IO.
`has_user_notes` is true when Apple notes contain user prose beyond exact
ownership-marker lines; omitted means false for older replay payloads. Retirement
opens review instead of deleting such an item, and EventKit rechecks notes just
before deletion.
`last_success` records a complete converged pass, including an unchanged or empty
active scope. The native owner freshly checks Apple permissions/destinations and
observes current work after all writes; the completion endpoint revalidates owner,
scopes, current item coverage and source availability. At least one active scope
is required, with no pending work or open conflicts. An empty pass submits a
completed empty observation request. Work/status reads and individual write acks
do not advance the timestamp. An identical valid completion proof reuses its
SQLite receipt timestamp rather than recording another success.

Work `items` contains the latest generations in active scopes, excluding detached
history and already-cleaned retirement rows. Suppressed/conflicted rows remain
visible as such and must not be exported. `retained_items` contains old incomplete
owned generations with locators in active scopes, plus retained rows with explicit
pending cleanup. It is separate recovery UI data: **do not include it in ordinary
observations**. Archived/paused scopes stop normal work. Archiving or changing a
scope default preserves existing tokens, common state and locators. Existing
objects keep their user-selected list/calendar; a default selects destinations
only for new identities. Reactivation resumes those same objects.

### Reconciliation and recovery order

1. Register/reconnect the localhost owner and obtain its current context. Foreground
   permission/destination selection remains in the native app.
2. Fetch work. The server first recovers exact note edits, source imports, generated
   cooking views and explicit resolutions, then refreshes sources. Polling never
   runs prep inference. Missing/stale/unmigrated source data requires an explicit
   normal source refresh/save and is unavailable in the meantime.
3. If `retry_requests` is nonempty, resend that exact request ID and observation
   array with the current matching context and `complete:true`. The server permits
   at most one unfinished request and rejects new IDs until it finishes. Completed
   retries are inert; changed UUID payloads are 409. Semantic drift becomes a
   visible conflict and finishes that observation, so the request is not permanently
   stuck. IO failures retain durable progress for retry.
4. **After replay, fetch fresh server work AND fresh Apple observations again before
   applying any outbound operation.** Apple edits made during downtime must not be
   overwritten by operations derived from an old replay. Work returns no operations
   while retry work remains. Native operations run in one serialized writer service.
5. Submit a complete bounded observation array. All incoming identities, generations,
   revisions and field shapes validate before any import. Recoverable multi-note
   imports are journaled per item (not a cross-file atomic transaction). Invalid or
   truncated batches never partially import or imply absence. The shared Python
   merge engine owns field decisions; the Swift adapter does not add a second merge.
6. Before each returned operation, freshly verify unique ownership and expected hash.
   Drift returns `changed` and a **new full Observation** through the observations
   endpoint, rather than overwriting. Permission/save failure returns `failed`.
   Neither advances common state. `saved` requires the final locator, all saved
   fields and the title/fields hash; `deleted` requires null locator, `{}` fields,
   and null hash. Ack operation UUID must match the path.
7. After writes or source imports, repeat the fresh work/Apple observation pass.
   Once every active scope is readable and converged with no pending work or
   conflicts, POST `/sync/complete`. Partial, stale and unavailable passes cannot
   record success.

An already committed acknowledgement can be retried with the same payload under
the same owner generation even after later item/scope revisions. It returns no
additional delivery count and does not change `last_success`. Changed payloads
remain rejected.

If a save completes in Apple after its server operation was superseded, retain
that saved acknowledgement and the original item identity. Fetch fresh work and
verify the same generation's unique owned marker with a fresh Apple observation,
even if active work no longer includes the item. The saved ack must match the
original operation title/fields/hash; the current Apple title and fields may have
changed. POST `/recover-saved` to record the receipt, link only the observed
locator, and open `recovery`, `retirement`, or `retained_generation` review
according to the current source state. No old save is imported into the newer
source. A verified moved/reidentified object may have a different locator from
the saved ack; an unreadable or missing result cannot establish recovery.
Transient/lost responses retry the exact proof. A definitive 409 discards only
that observation proof, retaining the saved acknowledgement for a fresh scan.
Uncertain deletion keeps its acknowledgement pending for explicit review; no
fresh scan invents deletion proof.

The protocol maps confirmed missing reminders to suppression and confirmed missing
cooking events to unscheduling only. The current native adapter never confirms a
missing Calendar event from failed lookup: public EventKit lacks global tombstones,
so that case stays unavailable for review. Reminder absence needs prior in-process
ownership/visibility evidence and a complete readable local scan; a cold restart
cannot manufacture that evidence. Neither path logs cooking or changes inventory. Restore
requires the current suppressed item revision and creates a new token/generation.
Explicit restore retains its displayed due choice; normal retirement/reappearance
starts fresh per-generation metadata. A reappearing source whose old incomplete
Apple object still has a locator gets `retained_generation` recovery and cannot
create a duplicate until the old object is explicitly detached or removed.
Suppressed exports are terminal for ordinary work and successful-pass coverage;
they do not need an Apple observation until explicit restore or owned cleanup.
Regenerated shopping demand after a retired historical row starts incomplete.

Generated v3 shopping snapshots must keep the target text in the row's ingredient bucket, and conflict markers must use the declared amount/identity
values. Invalid metadata makes the source unavailable before any conflict rows
are published; it never offers an unsafe Keep KitchenOS choice.

Explicit shopping activation prepares a missing or unmigrated note through the
existing pantry-aware generator and canonical save writer. It never confirms
pantry spending. Ordinary work/status reads leave missing and legacy notes
untouched and report them unavailable until an explicit activation or normal save.

### Explicit choices and deletion

- Ordinary field/recovery conflicts with a valid present observation and
  matching current source revision support Keep choices only while the item
  and scope are active. Archived or inactive items offer manual separation;
  reactivation can expose the other choices. A later Apple observation
  refreshes an open recovery conflict's evidence and revision before import.
  Active choices are
  `keep_kitchenos` (reserve a verified outbound update), `keep_apple` (import the
  selected field/full recovery snapshot), or `keep_manual` (detach the Apple object,
  leave it untouched, and suppress the source export). Unsupported shapes accept
  detachment; they are never coerced. A pending Keep KitchenOS correction survives
  a fresh scan of the same Apple evidence; newer Apple edits require review again.
  Common values advance only after acknowledgement or verified equality.
  `restore` applies only to a suppressed source;
  the dedicated restore endpoint is the normal UI action.
- Shopping conflict detail includes optional `shopping_demand` evidence:
  `{state:"active",text:"3 lime"}` identifies the generated acceptance target;
  `{state:"removed",text:null}` identifies demand that disappeared. `source.title`
  retains the visible edited row. Reading this evidence never regenerates the note.
  The generated target participates in the source revision, so a changed target
  invalidates a choice presented earlier even when the edited row text is unchanged.
  Each row has one open shopping source conflict: regeneration updates its evidence
  and revision, including amount-to-ingredient changes. Superseded duplicate records
  are closed without changing the note or Apple object. Missing, nonstring, empty
  or multiline generated snapshot text makes the source unavailable instead of
  publishing an unusable acceptance target; malformed metadata is never repaired
  implicitly by reading it.
  Older conflict records without this evidence offer only manual separation until
  a refresh records the current target.
- `shopping_amount_changed`: for active demand, `keep_kitchenos` accepts the shown
  generated amount, reopens its checkbox and removes the explicit amount conflict.
  For removed demand, it removes the exact shopping row and retires its Apple link;
  the UI labels this **Remove item from shopping list**. `keep_manual`
  keeps the visible line under a genuinely new manual row ID and detaches the old
  Apple object. An ingredient identity edit uses the same choices, but
  `keep_kitchenos` restores the recorded original ingredient. These edits use the
  adapter's exact hash and durable note journal; the service never edits encoded
  metadata directly. Apple text is never sent to an LLM.
- `retirement`: a removed source has an Apple title or supported field changed since
  the acknowledged common snapshot. Automatic deletion is blocked; `keep_manual`
  separates the object, or explicit remove-owned can delete it after fresh review.
  Completed reminders remain history without deletion. Completion first observed
  after source retirement freezes that journal generation as history and cancels
  pending mutations. Later Apple reopening cannot resume deletion; reappearing
  source demand receives a new incomplete generation without a retained-item block.
- `retired_unavailable`: a linked retired item cannot be verified in Apple, including
  an uncertain-missing EventKit lookup. The marker and locator stay attached while
  review is open; no Apple operation or cook-ledger mutation is inferred. The only
  conflict choice is `keep_manual` (**Keep Apple item separate**), which requires
  the presented conflict revision and unchanged item revision, generation, and
  locator. It moves the link to history and clears the bridge locator. The Apple
  object may still exist and is neither changed nor deleted. A fresh complete
  pass can then advance `last_success`. If an earlier `retirement` edit review
  exists for the same link, detachment closes that obsolete review too. A later
  present observation cannot resume deletion while separation review is open;
  choosing either retirement review checks the same current-link evidence.
- `retained_generation`: `keep_manual` leaves the old Apple object as a manual copy,
  clears only its bridge locator and unblocks the new generation. Alternatively,
  invoke remove-owned with the retained item's token and **its own** expected
  revision plus a freshly verified present observation. The returned cleanup UUID
  and callback can clear only that retained row, never the replacement generation.
- Remove-owned uses a nonempty bounded list with no duplicate tokens. Selection
  alone is insufficient: the native service must freshly verify each object's unique
  ownership, then submit its matching generation/revision and observed hash inputs.
  The server binds the entire cleanup request UUID/payload and reserves all operations
  in one short transaction. Existing Apple objects are preserved until each verified
  per-object delete completes. Ordinary old-generation callbacks remain rejected.

`/api/prep/reminders` is token-gated too. In native mode its optional `week` (default
current ISO week) queues the configured prep scope and returns the native sender
fields plus `{list:"Prep",scope:"today"|"ahead"}`. Native sync follows the selected
week's structured task membership. With no native configuration, the prior today/
ahead AppleScript behavior remains and adds `{queued:0,delivered:sent}`.
`shopping_list.py` similarly saves the canonical shopping note and queues its native
scope; native `--clear` is rejected. Paused/offline native mode never invokes the
legacy fallback. Shopping-confirm and task-done now use the same token gate as
these sender paths. Existing MCP send calls preserve the full JSON response.
A native sender's `queued` counts that scope's durable pending operations, source
patches, resolutions and unfinished observation requests containing its tokens;
already synchronized items contribute zero. Requests without item tokens cannot
be attributed to a selected scope and remain visible in the global status.
Sending an archived scope returns 409; reactivate it explicitly in the Mac app.

### Gateway client identity

Protected routes preserve bearer authentication through Caddy. Only an immediate
loopback socket may supply `X-Forwarded-For`; the nearest forwarded hop determines
the local exemption. Direct remote callers cannot spoof it. Local clients without
forwarding remain exempt. `KITCHENOS_API_TOKEN` is still optional for standalone
use, but shared-gateway activation requires a configured token and probes the
selected auth mode: 401 when required, 200 when explicitly open. Reviewed API releases expose
a non-secret `X-KitchenOS-Release` SHA on `/health` for deployment verification;
the health JSON remains unchanged.

### Cooking availability

`POST /api/cooking-availability` accepts exactly `{days: {"YYYY-MM-DD": "good|possible|busy|unknown"}}` (up to 35 dates), replacing the singleton snapshot in `data/kitchenos.db`. An empty days object clears it. No event titles, notes, or calendar IDs are accepted. `GET /api/cooking-availability/<week>` returns all seven ISO dates, `fresh`, and `synced_at`; absent dates and snapshots six hours old return `unknown`. Both routes use the existing token gate. Availability uploads never create, delete, move, or mark meals cooked.

### Detailed planning calendar

The server Mac publishes `POST /api/planning-calendar/snapshot` with version 1,
a SHA256 `selection_id`, offset-aware `generated_at`, IANA `timezone`, ISO
`coverage_start`/exclusive `coverage_end` (up to 35 days), and `events`.
Each event has only opaque `id`, `title` (300 characters), offset-aware `start`
and exclusive `end`, boolean `all_day`, and `role` (`firm`/`flexible`).
Snapshots are bounded to 5,000 occurrences and 2 MiB; invalid uploads are atomic.
`{"version":1,"clear":true}` clears details and all occurrence choices.

`GET /api/planning-calendar/<week>` returns freshness, sync time, revision,
coverage, events, choices and per-day coverage. Titles and choices are omitted
once either generation or receipt is six hours old. Legacy daily uploads never
refresh this snapshot. `PUT /api/planning-calendar/occurrences/<id>` accepts
`{"choice":"blocking"|"background","revision":"<current revision>"}`.
Missing, stale or changed occurrences return 409. Every route uses the token gate.
Calendar contents remain in local SQLite; they are not passed to model prompts,
logs or generated vault notes.

`GET /api/planning-calendar/<week>?duration_minutes=90` also returns `schedules`
and per-day `windows`, `covered`, and `unresolved_all_day_ids`. Duration is an
integer from 15 through 360, in 15-minute steps. Openings start between noon and
midnight in the snapshot timezone. Firm commitments and cooking blocks exclude
openings; flexible overlaps rank after clear openings. Unclassified all-day
occurrences make openings conditional. Uncovered dates have no suggestions.

`POST /api/cooks/<id>/schedule` takes `date`, `meal`, offset-aware `start`, IANA
`timezone`, `duration_minutes`, and `servings_to_eat`, plus optional boolean
`expected_unplaced`. Servings must be positive and finite for a first placement;
null is accepted only with `expected_unplaced:false` for an already anchored cook.
The placement precondition is checked in the ledger transaction. It returns
`cook` and `schedule`. It rejects cross-week, already cooked and bundle rows.
A first placement and cooking reservation commit atomically; retries preserve
serving counts. Existing home servings move with the cook; leftovers stay put.
Generic date/meal changes remove the reservation; deletion cascades. Scheduling
never sets `cooked_at`, consumes inventory or changes recipe scale.

The detailed endpoint accepts optional `exclude_cook_id` when suggesting a new
time for an existing cook; its old reservation stays visible but does not block
its own replacement. Responses include `duration_minutes` so the UI never shows
openings calculated for a previous duration. Recipe details expose a derived
`cooking_duration` (`minutes`, `source`); unambiguous numeric/unit strings are
accepted, while arbitrary prose retains the planning estimate.

Clearing preserves only a timestamp barrier (no titles or calendar IDs), rejecting
delayed pre-clear uploads. Equal-generation uploads must be identical. The native
publisher emits fractional-second generation times to distinguish rapid updates.

## Siri browser handoff

`POST /api/browser-handoffs` accepts exactly one descriptor:

```json
{"kind":"recipe","name":"Rice & Beans"}
```

or `{"kind":"meal_plan","date":"2026-10-16"}`. Recipe names are canonical
saved identities, not display labels. A date is a real Gregorian civil date;
the server derives its ISO week. No URL, origin, credential, or extra field is
accepted from the caller. Success returns `handoff_path` in the exact shape
`/browser/open#code=<opaque-code>` and `expires_at` as Unix seconds. Invalid
input is 400, a missing recipe is 404, and exhausted capacity is 429.

The bootstrap removes its fragment before making any request, then posts
`{"code":"<opaque-code>"}` to `/api/browser-handoffs/exchange` as same-origin
JSON. Success returns `redirect_path` and `expires_at` (Unix seconds). For the
examples above the paths are `/recipe/Rice%20%26%20Beans` and
`/meal-planner?week=2026-W42&date=2026-10-16&view=calendar`. Codes expire after
60 seconds, are consumed atomically once, and invalid/expired/replayed codes
receive a generic 401. A full session store returns 429 without consuming the
code. Each process-local store is capped at 1,024 entries and retains only
hashed code/session identifiers.

The host-only `kitchenos_view` cookie is HttpOnly, SameSite=Strict, Path=/,
Max-Age=86400; HTTPS adds Secure. The authorization lasts 900 seconds and is
bound to the origin (including port) and current API-token fingerprint.
Behind the existing gateway, forwarded HTTPS is accepted only from an immediate
loopback peer at the configured canonical authority; arbitrary forwarded headers
from remote clients cannot select the handoff origin.
Restarting the API or rotating its token invalidates existing grants. The existing HTTPS gateway uses a Secure cookie. Direct private HTTP
connections remain supported without Secure; no public hosting is introduced. A fresh Siri handoff can renew an expired session.
Responses use private/no-store caching and vary by Cookie and Authorization;
the bootstrap suppresses referrers and loads no third-party resources.

Viewing sessions allow only GET/HEAD recipe/planner data, the two page shells,
and their static/image resources. They cannot save servings, add meals, reorder
cards, schedule cooks, classify Calendar events, or trigger legacy refresh and
reprocessing actions. Local scaling, filtering, previews, and date/week
navigation remain available. Expiry displays a new-handoff message and stops
refreshes. Clients without a viewing cookie retain their existing auth rules.

### Complete day content

`GET /api/week-board/<week>` adds `planned_meals`: a read-only union of cook
anchors and slot placements, including leftovers from other weeks. Rows carry
`date`, `meal`, canonical `recipe`, `cook_id`, `bundle_id`, `bundle_name`,
`anchor`, `count` and `for_others` (true only on a for-others cook's own slot,
where `count` is what you eat and may be 0). A placement at its own cook's anchor is represented once;
a cook anchor without allocated servings has count zero. Rendering these rows
never creates a cook, placement, or plan file.

`GET /api/meal-plan/<week>` retains the existing `days` fields for native clients
and adds a flat `planned_meals` list with every legacy Markdown link in each
meal slot. Each row carries `date`, `meal`, and the same serialized entry fields
as `days`, including `name`, `kind`, `servings`, and plate member metadata where
available. A dish made for others carries `for_others`, and its `servings` may
be 0. `parse_meal_plan(..., all_entries=True)` is an opt-in read mode; the
default parser and mutation/import behavior still return the first entry.
The calendar combines these projections by canonical identity and slot, keeping
plate members visible without duplicating generated Markdown entries.

## Dislike warnings

Placement responses (`POST /api/cooks`, `POST /api/bundles`) gain an optional
`dislike_hits` field when a placed recipe contains an ingredient the user
dislikes, per the `**Dislike:**` bullet in `My Meal System.md`:

```json
"dislike_hits": [
  {"recipe": "Pepper Salad", "item": "red bell pepper, diced", "dislike": "bell pepper"}
]
```

- **Warn, never block.** The cook is already committed (status stays 201); the
  user may have swapped the ingredient by hand.
- **Absent when clean**, so existing clients see an unchanged payload. A
  double-tap returning 200 does not repeat the warning.
- Detection is a deterministic string match (`lib/dislike_guard.py`) — no LLM,
  so it is safe on the request path. The meal planner and recipe page surface
  it as a toast / inline note.
