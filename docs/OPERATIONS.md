# KitchenOS Operations Runbook

The canonical home for running, deploying, and operating KitchenOS: one-off
CLI commands, the 9 LaunchAgents (install/logs/restart), operational
caveats, health checks, the failure-analysis agent, QuickAdd setup, the test
suite, the native app build/sign/deploy procedure, and the completing-work
checklist. For "what exists and why" see `docs/ARCHITECTURE.md`; for the
full HTTP route / MCP tool list see `docs/API.md`.

All Python commands run from the repo root using the project virtualenv:
`cd /Users/chaseeasterling/Dev/KitchenOS && .venv/bin/python ...`

---

## 1. One-off CLI commands

### Extract a recipe (primary use)

```bash
.venv/bin/python extract_recipe.py "https://www.youtube.com/watch?v=VIDEO_ID"

# Instagram Reel (same command — URL is auto-detected and routed)
.venv/bin/python extract_recipe.py "https://www.instagram.com/reel/REEL_ID/"

# Dry run (preview without saving)
.venv/bin/python extract_recipe.py --dry-run "VIDEO_URL"
```

### Import from Crouton

```bash
.venv/bin/python import_crouton.py "/path/to/Crouton Recipes"
.venv/bin/python import_crouton.py --dry-run "/path/to/Crouton Recipes"
.venv/bin/python import_crouton.py --no-enrich "/path/to/Crouton Recipes"  # skip Ollama enrichment
```

### Fetch video data only

```bash
.venv/bin/python main.py --json "VIDEO_ID_OR_URL"
```

### Dedupe recipes (maintenance)

Finds duplicate recipe files (same `source_url`, or `X 2.md` Obsidian Sync
conflict copies) and **moves** the redundant copies to
`_Archive/custom-format-dupes/` — never deletes. Run after a Sync conflict or
a bulk re-extract.

```bash
.venv/bin/python scripts/dedupe_recipes.py          # dry-run: report only
.venv/bin/python scripts/dedupe_recipes.py --apply  # move dupes to _Archive
```

### Reclassify recipe dish types (one-off repair)

Batch-classifies every recipe into `normalizer.VALID_DISH_TYPES` via the Claude
Batches API. Dry-run by default. `--apply` backs each file up into `.history/`
before writing. Needs `ANTHROPIC_API_KEY`; costs well under $1 for ~240 recipes.

```bash
.venv/bin/python scripts/reclassify_dish_type.py            # dry-run report
.venv/bin/python scripts/reclassify_dish_type.py --apply    # write changes
```

### Batch extract from Reminders

```bash
.venv/bin/python batch_extract.py             # process "Recipies to Process" list
.venv/bin/python batch_extract.py --dry-run   # preview
```

### Generate meal plan

```bash
.venv/bin/python generate_meal_plan.py                  # 2 weeks ahead (normal operation)
.venv/bin/python generate_meal_plan.py --week 2026-W05   # specific week
.venv/bin/python generate_meal_plan.py --dry-run
```

### Generate shopping list

```bash
.venv/bin/python shopping_list.py                 # auto-detect current week
.venv/bin/python shopping_list.py --week 2026-W03
.venv/bin/python shopping_list.py --dry-run
.venv/bin/python shopping_list.py --clear          # legacy mode only: clears that list
```

Or via API (same endpoint the Obsidian button calls):

```bash
curl -X POST http://localhost:5001/generate-shopping-list \
  -H "Content-Type: application/json" -d '{"week": "2026-W04"}'

curl -X POST http://localhost:5001/send-to-reminders \
  -H "Content-Type: application/json" -d '{"week": "2026-W04"}'
```

In configured native mode, these senders queue the selected scope and report
queued versus delivered. They never fall back to AppleScript while the owner is
paused, disconnected or offline, and `--clear` is rejected. Legacy exports remain
unowned: native sync does not adopt reminders by matching their titles.

### Sync calendar

This is the legacy ICS publishing path. Subscribing to the same meals through ICS
and exporting them natively can show duplicate representations. Existing
subscriptions are not removed automatically; review them before enabling both.

```bash
.venv/bin/python sync_calendar.py
.venv/bin/python sync_calendar.py --dry-run
```

### Generate nutrition dashboard

```bash
.venv/bin/python generate_nutrition_dashboard.py
.venv/bin/python generate_nutrition_dashboard.py --week 2026-W03
.venv/bin/python generate_nutrition_dashboard.py --dry-run
```

### Ingest receipt emails

```bash
.venv/bin/python ingest_receipts.py                        # fetch, parse, record trip + inventory
.venv/bin/python ingest_receipts.py --dry-run               # preview, no DB/inventory writes
.venv/bin/python ingest_receipts.py --since-days 30          # look back further than the default 14 days
.venv/bin/python ingest_receipts.py --file receipt.eml       # parse a single local file instead of Gmail

# CSA produce-share newsletters (also runs at the tail of ingest_receipts.py)
.venv/bin/python ingest_csa.py --dry-run
.venv/bin/python ingest_csa.py
```

### Ingest a photographed receipt (Claude iOS app → paste)

For paper / in-store / HEB-app receipts that never hit email. No server-side LLM
call — the Claude app does the vision, KitchenOS just files the JSON.

1. Open the **Paste a Receipt** page: `http://<tailnet-host>:5001/receipt-paste`
   (also linked from `Dashboards/KitchenOS Web.md`).
2. **Copy prompt** and save it once as a Claude project / saved prompt (or grab it
   any time from `prompts/receipt_photo.md` / `GET /api/receipt/prompt`).
3. In the Claude iOS app: attach a receipt photo + that prompt → copy the JSON it
   returns.
4. Paste into the page → **Preview** (routed items + total reconciliation; a
   non-reconciling receipt is flagged `needs_review` but still filed) → **Confirm
   & ingest**.

A receipt whose JSON has no legible date defaults to **today** (the preview
returns `date_defaulted: true`); it no longer blocks the inventory update. The
dedup hash is computed before defaulting, so re-pasting the same dateless receipt
still de-duplicates.

Same DB back-end as email ingest (trip + priced purchases + non-fee inventory,
meal-plan recipe assignment). Re-pasting the same receipt is a no-op — dedup is a
content hash of `date + total + item names` on `trips.source_id` (source
`photo_receipt`). The whole path is shared with the email pipeline via
`lib/receipt_ingest.py:ingest_parsed`.

### Generate price dashboard

```bash
.venv/bin/python generate_price_dashboard.py            # writes Price Tracker.md to the vault root
.venv/bin/python generate_price_dashboard.py --dry-run   # print markdown without saving
```

### Shared home gateway

The public origin is `https://chases-mac-mini.taila69703.ts.net:8445`. DNS, TLS, Caddy, VPN On Demand,
and recovery procedures live in the shared [gateway runbook](https://github.com/SlowSpeedChase/dotfiles/blob/main/docs/home-web-gateway.md).
Keep local service/operator probes on `http://localhost:5001`; the Flask
service remains the gateway's HTTP upstream.

`KITCHENOS_WEB_BASE_URL` wins over deprecated `KITCHENOS_API_BASE`; when
neither is set, generated links use the canonical origin. Remove a stale
legacy override or set the new variable before regenerating views. Origins
accept HTTP(S) and optional root slashes, but no credentials, path, query,
or fragment. Invalid values fail validation.

After gateway rollout, regenerate the web dashboard, inventory/nutrition
views, and recipe action links using the existing commands in this runbook.
`migrate_recipes.py` recognizes the retired localhost, raw Tailscale IP,
MagicDNS HTTP, and `.local` action origins. Safari sync adds canonical
bookmarks; its additive policy leaves existing bookmarks intact. These are
operator rollout steps, not actions performed by the code migration.

The iOS app upgrades only exact known legacy defaults when resolving config;
custom settings and Keychain credentials survive. macOS keeps localhost.

### Print buttons → PDF

Every print button opens a server-built PDF (`/print/week.pdf`, `/print/cooking-packet.pdf`,
`/recipe-card/<name>.pdf`) so printing works the same from the iPad, the phone and the Mac.
The API server renders it with headless Chromium through Playwright, which needs a one-time
browser download, and a machine rebuild loses it:

```bash
.venv/bin/python -m playwright install chromium
```

If a print button lands on "Couldn't build the PDF right now", check this first; the API log
names the Playwright error. Smoke test: `curl -s -o /dev/null -w "%{http_code} %{content_type}\n" http://localhost:5001/print/week.pdf`.

### Generate web dashboard (tailnet launcher)

Writes `Dashboards/KitchenOS Web.md` — a tap-anywhere launcher for the web app
(Meal Planner, Nutrition Review, Inventory Review, System Health, Paste a
Receipt, current plan/shopping list). Links point at `KITCHENOS_WEB_BASE_URL`
(default the canonical HTTPS origin
`https://chases-mac-mini.taila69703.ts.net:8445`), so the note works from any
device on the tailnet, not just localhost on the server. Re-run when the web
base URL changes **or when `SECTIONS` in `lib/web_dashboard.py` changes**.

```bash
.venv/bin/python scripts/generate_web_dashboard.py
# point it at a different host first, if needed:
KITCHENOS_WEB_BASE_URL=https://other-host.example .venv/bin/python scripts/generate_web_dashboard.py
```

### Sync Safari bookmarks

Mirrors that same `SECTIONS` registry into the Safari **KitchenOS** bookmarks
folder (first item in the Bookmarks Bar), so every page is one tap away and
iCloud carries it to the iPad and iPhone. Additive and idempotent — matches on
URL, never deletes or reorders, leaves hand-made bookmarks alone.

```bash
.venv/bin/python scripts/sync_safari_bookmarks.py           # report drift, touch nothing (exit 1 if stale)
.venv/bin/python scripts/sync_safari_bookmarks.py --apply   # add the missing ones
```

`--apply` **quits and relaunches Safari**, because Safari caches
`Bookmarks.plist` in memory and rewrites it on quit — a write made while it is
running is silently discarded. Session restore brings the tabs back, and if
Safari isn't running the quit/relaunch is skipped. Every apply backs the plist
up to `~/Library/Safari/KitchenOS-bookmark-backups/` first, and verifies after
the relaunch that the new entries actually survived; if they didn't, it prints
the exact `cp` to restore. The folder itself must already exist — the script
refuses to create a second one. On non-macOS (a cloud session) it exits cleanly
without doing anything.

See the page-registry invariant in `CLAUDE.md`: adding an HTML page route
without registering it here fails `tests/test_web_dashboard.py`.

### Tag recipes against the personal food profile

Assesses each recipe against `My Meal System.md` (craving lane, buffer-food
candidacy, dairy load, effort, and inferred heart/steady flags), writing
`fit_*` frontmatter. Claude Haiku with an Ollama fallback; a recipe no model
answers for is left **untagged rather than mistagged**.

Every value is inference from an ingredient list, so each tagged recipe carries
`fit_source` and `fit_needs_review: true`. Newly extracted recipes are tagged
automatically (`extract_recipe.py`), so this is only needed for the initial
pass or after editing the profile note.

```bash
.venv/bin/python backfill_fit.py --dry-run --limit 10   # preview, writes nothing
.venv/bin/python backfill_fit.py                        # tag everything untagged
.venv/bin/python backfill_fit.py --force                # re-assess the whole library
```

Skips already-tagged recipes unless `--force`, so it's cheap to re-run. Each
rewritten note gets a timestamped `.history/` backup.

### Dislike scan

Deterministic check (no model, no tokens) for ingredients listed under
`**Dislike:**` in `My Meal System.md`. Exits 1 when anything is flagged.

```bash
.venv/bin/python scripts/scan_dislikes.py              # this week's planned recipes
.venv/bin/python scripts/scan_dislikes.py 2026-W46 --swaps   # + local Ollama substitute ideas
.venv/bin/python scripts/scan_dislikes.py --all        # whole library
```

### Backfill missing `servings` (review aid)

A recipe with no `servings` has its per-serving macros divided by 1, so the
whole-batch numbers masquerade as one serving — and the macro-aware suggester
and the print-week macros skip or flag it. `scripts/backfill_servings.py` fills
the count in from what's already in the file — no vault DB / USDA / LLM needed.

It reads each recipe two ways, and the distinction matters:

| Source | How | Written as |
|--------|-----|------------|
| **Stated** — the recipe says "Serves 4" / "Makes 24 cookies" | read from the body | plain fact: **no** review flag, and not capped at 12 |
| **Estimated** — nothing stated | `servings ≈ batch_kcal / anchor(dish_type)`, clamped 1–12 | `servings_inferred: true` + `servings_needs_review: true` |

A stated yield is a measurement, so it wins outright and isn't flagged. An
estimate is a heuristic and always is. Dry-run by default.

Two guards keep the unflagged path honest, and both exist because they failed once:

- **Measure nouns disqualify a match** — "Makes 2 cups of sauce" is a batch volume,
  not two servings.
- **Only a human-sounding *statement* counts** ("Serves 4", "Makes 24 cookies",
  "Cut into 6 servings") — never a bare "N serving(s)". Our own generated nutrition
  footer reads `*Serving size: 1 serving • Source: Fdc*`, and a bare pattern scraped
  `servings: 1` off it in **3 of 3** candidate recipes — writing the batch-as-one-serving
  corruption this tool repairs, as unflagged fact.

```bash
.venv/bin/python scripts/backfill_servings.py            # preview table, writes nothing
.venv/bin/python scripts/backfill_servings.py --apply    # write the counts (+ .history backup)
.venv/bin/python backfill_nutrition.py --force           # recompute per-serving macros from the new counts
```

### Settling open ingredient lines with Claude

`scripts/match_recipes.py` asks Claude, once per recipe, which USDA food each
unsettled ingredient line is and what it weighs. It **previews by default** and
calls nothing; `--apply` makes the calls (cheapest Claude model, cents for the
whole vault) and saves the answers that pass validation, so a second run asks
nothing. Run from the main checkout, then recompute:

```bash
.venv/bin/python scripts/estimate_report.py              # read-only: solid / rough / none, planned days with a number
.venv/bin/python scripts/match_recipes.py                # preview: how many recipes and lines would be sent
.venv/bin/python scripts/match_recipes.py --apply        # call Claude, save accepted matches
.venv/bin/python backfill_nutrition.py --force           # recompute every recipe with the saved matches
```

The preview table's `status` column tells you which is which. Then review the
recipes flagged `servings_needs_review` and correct any that look off — the
anchor is a heuristic, not the truth.

### Generate the On Track view

Writes `Dashboards/On Track.md` — what you actually cooked (from the serving
ledger, never from meal plans), how it leaned heart/steady, the verdicts and
notes you recorded, and where the recipe library is thin. Regenerates
automatically whenever a cook or verdict is logged; run by hand after a
`backfill_fit.py` pass so the library-gap counts refresh.

```bash
.venv/bin/python scripts/generate_on_track.py
```

### Buffer-food stock check

Answers the question the Meal System note actually turns on: is something you
like reachable with no prep *right now*, in each craving lane? Deliberately a
**stock** check rather than a recipe check — most of the buffer menu is an
assembly ("apple + nut butter", "handful of pistachios"), so acquiring more
recipes cannot move it. Also lists building blocks that aren't stocked.

```bash
.venv/bin/python scripts/buffer_restock.py                 # report
.venv/bin/python scripts/buffer_restock.py --to-reminders  # push the shortfall to Shopping
```

Only **bare** lanes contribute shopping targets; padding the list with things
for already-covered lanes is how a shopping list stops being read. The same
readiness summary appears in `Dashboards/On Track.md`.

### The verdict nudge (daily cue)

`com.kitchenos.verdict-nudge` runs `scripts/nudge_verdicts.py` at 20:15 and adds
**one** Reminders item asking how a recent unjudged cook went — silent when
nothing is pending, nothing older than 4 days, extra cooks as a count rather
than a queue. Reminders rather than a macOS notification because the mini is
headless and the answer happens on a phone.

```bash
.venv/bin/python scripts/nudge_verdicts.py --dry-run   # show without sending
```

### Migrations: one-time vs. re-runnable maintenance

**Re-runnable maintenance / backfill** — `migrate_recipes.py` and
`migrate_cuisine.py` are not one-off historical scripts; they're safe to
re-run incrementally (e.g. after new imports or rule changes). Both default
to skipping recipes that are already up to date/correctly tagged, so a
repeat run is cheap and only touches what's changed.

```bash
# Applies template changes to existing recipe files — re-run after template edits
.venv/bin/python migrate_recipes.py --dry-run
.venv/bin/python migrate_recipes.py

# Cuisine cleanup, tag normalization & seasonal population — re-run after new
# imports or rule changes; default path skips recipes already tagged/correct
.venv/bin/python migrate_cuisine.py --dry-run
.venv/bin/python migrate_cuisine.py
.venv/bin/python migrate_cuisine.py --no-seasonal            # cuisine + tags only
.venv/bin/python migrate_cuisine.py --no-tags --force-seasonal  # force re-match seasonal data
```

**Truly one-time (guarded)** — `migrate_inventory_db.py` imports legacy
`Inventory.md` into `data/kitchenos.db` and explicitly refuses to run once
the inventory table already has rows, so it's a genuine one-off (safe to
leave in a startup script — it's a no-op once migrated). Kept here for
reference in case a fresh environment (new machine, restored backup) needs
it replayed.

```bash
.venv/bin/python migrate_inventory_db.py --dry-run
.venv/bin/python migrate_inventory_db.py
```

### Normalize recipe frontmatter (schema drift)

`scripts/normalize_recipes.py` repairs frontmatter that drifts from the schema
declared in `lib/recipe_schema.py` — the one place stating what keys a recipe
file may carry. It fixes three classes and *reports* anything else rather than
inventing a value:

| Class | Repair |
|---|---|
| `servings` is a string (`"6-8"`) | rewritten to the **low end** (`6`), flagged `servings_inferred` + `servings_needs_review` |
| legacy `calories` / `carbs` / `fat` | deleted — `nutrition_*` is the FDC-sourced authority and every affected file already has a non-null canonical value |
| `recipe_url` | dropped (user decision, 2026-07-31) |

```bash
.venv/bin/python scripts/normalize_recipes.py            # dry run (default)
.venv/bin/python scripts/normalize_recipes.py --check    # exit 1 on drift, never writes
.venv/bin/python scripts/normalize_recipes.py --apply    # write (backs each file up first)
```

**A `servings` change leaves that file's macros stale.** `nutrition_*` is
per-serving, derived as batch ÷ servings, so correcting the count without
re-deriving ships a recipe whose serving count contradicts its own numbers. The
apply run names the affected recipes; re-derive exactly those:

```bash
.venv/bin/python backfill_nutrition.py --force \
  --only "Creamy Grape Salad Alternative" \
  --only "Healthy Blueberry Apple Oatmeal Cake" \
  --only "Watermelon Feta Salad"
```

`tests/e2e/test_recipe_corpus_schema.py` fails if the corpus drifts again. It is
marked `corpus`, not `e2e`, so it runs in the **default** `pytest` suite (it needs
no server or browser) and skips visibly where there is no vault. A
*legitimate* new key (a new producer, a new template field) is fixed by adding
it to `lib/recipe_schema.OPTIONAL_KEYS` in the same commit that starts writing
it — not by loosening the test.

#### Running either tool from a linked worktree

**Both `vault/` and `data/` are git-ignored, so they exist only in the main
checkout** — and each tool fails differently if you forget:

| Env var | If unset from a worktree |
|---|---|
| `KITCHENOS_VAULT` | `normalize_recipes.py` exits — it refuses to report an empty corpus as clean |
| `KITCHENOS_DB` | `backfill_nutrition.py` exits — `inventory_db.connect()` would otherwise *create* an empty `data/kitchenos.db`, resolve nothing, and rewrite every recipe at ~0.3 coverage |

Both guards were added after the second failure mode happened for real on
2026-08-01: a backfill run from `.worktrees/` took three recipes from coverage
1.0 to 0.33/0.55/0.70 and one from 357 kcal to **7**, and reported
`Updated: 3 / Failed: 0`. Set both:

```bash
export KITCHENOS_VAULT=~/Dev/KitchenOS/vault/KitchenOS
export KITCHENOS_DB=~/Dev/KitchenOS/data/kitchenos.db
```

If a backfill does write garbage, `Recipes/.history/` holds a timestamped
snapshot taken immediately before each write — that is the recovery path.

### Recipe repair: bodies and missing frontmatter

Two re-runnable repair passes over `Recipes/*.md`. Both back up each file via
`lib/backup.create_backup` before writing, and both are no-ops on a corpus
that's already clean — **always `--dry-run` first.**

`clean_recipe_tails.py` strips duplicated `*Extracted from …*` footers and
loose `key: null` YAML that a past template-refresh bug appended into the
markdown body (Obsidian renders those as literal text; Dataview ignores
them). The template puts the source footer last, so everything after the
*first* footer is duplicated tail — but a file is only truncated when every
line of that tail is provably junk. A tail containing prose is reported as
`SKIP` and left alone, because that prose may be a note you wrote.

```bash
.venv/bin/python scripts/clean_recipe_tails.py --dry-run
.venv/bin/python scripts/clean_recipe_tails.py
```

`enrich_recipes.py` fills *missing* frontmatter with Haiku and flags internal
inconsistencies. Strictly additive: a field is written only when its current
value is absent, null, or a known junk placeholder (`"null"`, `"0 seconds"`,
`"Not explicitly mentioned"`). An existing good value is never overwritten —
a small model guessing over curated data is how a recipe library silently
rots. Needs `ANTHROPIC_API_KEY`.

Two guards worth knowing before you widen its scope:

- **`nut-free`, `gluten-free` and `dairy-free` are never auto-filled.** A
  wrong `vegetarian` is a bad dinner; a wrong `nut-free` is a medical event,
  and a small model reading a partial ingredient list cannot clear a recipe
  of trace allergens. Those stay empty until a human sets them.
- **Consistency problems are reported, not applied.** The model is asked for
  ingredients used in steps but absent from the table (and vice versa), plus
  implausible quantities — it is never asked to edit ingredients or steps.
- **An uncooked recipe settles as `cook_time: no cooking`.** Every honest way
  of saying "not cooked" (`0 minutes`, `none`, `n/a`) is also how the old
  extractor wrote *I don't know*, so without a distinct value a no-cook recipe
  could never satisfy `cook_time`: it was re-asked on every run, costing an API
  call each time, and could never reach `complete`. The model now returns the
  literal `no cooking`, and only that exact string is accepted — a vague
  `none` is still rejected, so "no cook step" stays distinguishable from "don't
  know". `cook_time` is additionally never asked for the dish types in
  `NO_COOK_DISH_TYPES` (`drink`, `snack`). That set is deliberately tiny:
  measured across the corpus, 77% of desserts, 70% of dips and 62% of sauces
  carry a real cook time, so a baked queso keeps being asked.
- **`enrich_none` records fields that have no value.** `protein` and `dietary`
  hit the same trap, but their answer can't live in the field: `protein` is one
  of `recipe_index.FILTER_FIELDS` and is rendered as an Obsidian tag, so a
  sentinel there would become a "none" filter chip and a `#none` tag, and
  `dietary` is itself a tag vocabulary. `dietary: []` can't carry the meaning
  either — the recipe template writes an empty list for every new recipe, so it
  can't distinguish "nothing applies" from "never asked". Both are therefore
  recorded in an `enrich_none: [protein]` frontmatter list, and fields named
  there are not re-asked. **This list is sticky**, so a wrong entry
  permanently suppresses a real value — keep the prompt's wording for these
  neutral. Telling the model "an ordinary meat dish usually qualifies for none
  of them" was enough to make it drop a legitimate `high-protein` tag from
  three meat dishes that had earned it.

```bash
.venv/bin/python scripts/enrich_recipes.py --dry-run --limit 10
.venv/bin/python scripts/enrich_recipes.py --only-servings   # servings drives per-serving nutrition
.venv/bin/python scripts/enrich_recipes.py --out /tmp/enrich-report.json
```

---

### Score local models on the gold command set

    .venv/bin/python scripts/score_command_models.py qwen2.5:3b granite4.1:8b

Run before changing `lib/command/decider.DEFAULT_MODEL` or any prompt in that file. The
`WRONG` column must be 0. Run it while nothing else is using Ollama.

---

### Score local models on staple links

```bash
.venv/bin/python scripts/score_staple_links.py                        # the default model
.venv/bin/python scripts/score_staple_links.py mistral:7b qwen3.5:9b
```

Run before changing the model (`KITCHENOS_LINK_MODEL` overrides it) or
`prompts/staple_links.py`. WRONG is the column that matters: a wrong link hides
something from the shopping list. The first call can take over a minute while the
model loads. Links themselves need no command: the API decides new names after an
add, and the hourly receipt job does whatever is left, including the first
backfill. See and undo them with the `list_staples` / `set_staple_match` tools.

### Give every freezer row its six months (one-off)

```bash
.venv/bin/python scripts/repair_frozen_expiry.py           # dry run
.venv/bin/python scripts/repair_frozen_expiry.py --apply
```

Rows added before frozen food had its own window kept a fresh-food date, a short
guess, or no date. New rows, moves to the freezer and the Freeze button all date
themselves; this fixes what is already stored. Anything you deliberately gave a
date under six months is changed too, so read the dry run first.

### Remote MCP connector (claude.ai / Claude app)

`remote_mcp_server.py` serves the MCP tools over Streamable HTTP at
`https://<mac>.ts.net/mcp` so claude.ai's servers can call them without a
local session. Pieces:

- **Server**: `com.kitchenos.mcp-remote` LaunchAgent → `127.0.0.1:8765` only.
  Logs: `~/Library/Logs/KitchenOS/mcp-remote.log`. Process title
  `kitchenos-mcp-remote` (so `pkill -f kitchenos-api` never matches it — and
  never use that pattern anyway).
- **Public HTTPS**: Tailscale Funnel, **path by path, never `/`**:
  - **443** — what Claude's servers call (they reach no other port):
    `/mcp`, `/token`, `/register`, `/revoke`,
    `/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource/mcp`.
  - **10000** — the sign-in page your browser opens: `/authorize`, `/login`.
    On the LAN/tailnet, 443 on this host is the Home Gateway's Caddy, so a
    sign-in page on 443 would 404 from home; Tailscale answers :10000 everywhere.
    Metadata advertises `authorization_endpoint` on :10000 (`KITCHENOS_MCP_BROWSER_URL`).
  - Add one path: `tailscale funnel --bg --yes --https=443 --set-path /mcp http://127.0.0.1:8765/mcp`.
    Remove one: `tailscale funnel --https=443 --set-path /mcp off`. **Never**
    `--https=443 off` or `--https=10000 off` — Voice Practice shares both ports.
  - Port map of record: `~/Dev/dotfiles/docs/home-web-gateway.md` → "Port map".
- **Auth**: OAuth 2.1 + PKCE + dynamic client registration (`lib/mcp_oauth.py`).
  Redirects allowlisted to Claude's callbacks (+ loopback for the Inspector).
  Sign-in is a passphrase page; 5 wrong tries lock it for 15 minutes. State and
  the scrypt hash live in `~/Library/Application Support/KitchenOS MCP/state`
  (0700). Access tokens 1 h, refresh 30 d (rotating).

- **Personal tools** (targets, schedule, food log) read and write the vault
  directly — `lib/food_log.py`, `lib/my_schedule.py` — not through the API:
  - `My Macros.md` frontmatter: `calories`, `protein`, `carbs`, `fat`, `fiber`, `water_oz`.
  - `My Schedule.md` frontmatter `cook_minutes_mon` … `cook_minutes_sun`, plus a
    "Fixed commitments" bullet list; merged with the synced planning calendar (fresh < 6 h).
  - `Food Log/YYYY-MM-DD.md`: the `## Entries` table, `## Notes` bullets and
    `water_oz` are the source of truth (edit them in Obsidian); frontmatter totals
    are recomputed on every write; other `##` sections are kept. Free-text foods
    are estimated with the recipe nutrition engine (FDC) and stored with a
    confidence; unmatched lines are left for Claude's estimate (`claude-estimate`).
  - The deploy script passes only `KITCHENOS_VAULT` / `KITCHENOS_DB` (read from the
    API's `private/api.env`) into the service; the MCP process never loads an env file.

Operator commands (from the staged release):

```bash
cd "$HOME/Library/Application Support/KitchenOS MCP/current"
KITCHENOS_MCP_STATE_DIR="$HOME/Library/Application Support/KitchenOS MCP/state" \
  ~/Dev/KitchenOS/.venv/bin/python remote_mcp_server.py set-passphrase   # or: status | revoke-all
```

**Deploy** a merged commit (never a worktree): from a checkout,
`scripts/deploy_remote_mcp.sh <full-sha>` — refuses SHAs not on `origin/main`,
`git archive`s into `releases/<sha>`, repoints `current`, renders
`ops/com.kitchenos.mcp-remote.plist`, and re-bootstraps only that label, then
waits for `/healthz`. It never touches `com.kitchenos.api`. Python defaults to
`~/Dev/KitchenOS/.venv` (`KITCHENOS_MCP_PYTHON` overrides).

**Testing without real data**: run `api_server` against copies
(`KITCHENOS_VAULT`, `KITCHENOS_DB`, `KITCHENOS_ITEM_ALIASES`,
`KITCHENOS_STORAGE_TABLE`, bound to 127.0.0.1, Reminders stubbed), then
`remote_mcp_server.py serve` with `KITCHENOS_MCP_PUBLIC_URL=http://localhost:<port>`
and `KITCHENOS_MCP_API_BASE` pointing at it. Drive it with
`npx @modelcontextprotocol/inspector --cli <url>/mcp --transport http --header "Authorization: Bearer …"`.
For stdio, pass env with `--cli -e KEY=VAL` — the Inspector does **not**
inherit your shell environment, so without `-e` a local server hits the live API.

## 2. LaunchAgents (all 9)

All 9 agents use the labels below. The API can be deployed through the reviewed
release procedure below; the other jobs follow this legacy installation pattern.
Agents run as `~/Library/LaunchAgents/com.kitchenos.<name>.plist`, with
`ops/com.kitchenos.<name>.plist` in the repo as the canonical source —
**edit the repo copy, then re-copy it to `~/Library/LaunchAgents/` and
reload**, don't hand-edit the installed copy. General pattern:

```bash
cp ops/com.kitchenos.<name>.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.<name>.plist

# restart (after any change to the plist or the script it runs)
launchctl unload ~/Library/LaunchAgents/com.kitchenos.<name>.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.<name>.plist
```

### Reviewed API releases for the shared gateway

The gateway API deployment uses `scripts/deploy_api.py`, independently of the dirty
primary checkout. **Do not copy feature source into that checkout or install its
checked-in API plist after switching to this release path.** The other eight jobs
retain their existing deployment process. This is API-only deployment, not a
migration of every KitchenOS scheduled workflow.

First complete the [gateway network prerequisites](https://github.com/SlowSpeedChase/dotfiles/blob/main/docs/home-web-gateway.md):
verify the enabled router reservation, active interface, and split-DNS-only upstreams
before configuring environments, merging, deploying or activating the gateway.
Use the exact reviewed/merged commit SHA, from a clean feature or separate release
checkout. The deployer uses `git archive`; dirty and untracked files are excluded.

Prepare a private external environment file (mode `0600`) without printing it.
Preserve the existing API token and all unrelated credentials/settings. It must set
`KITCHENOS_API_TOKEN` to a nonempty value (retain it for native clients), and explicit absolute paths for
`KITCHENOS_DB`, `KITCHENOS_VAULT`, `KITCHENOS_STORAGE_TABLE`, and
`KITCHENOS_ITEM_ALIASES` to the existing data.
These paths must exist outside the release runtime. Preserve the current storage
table and learned `config/item_aliases.json` cache in external shared locations
and configure these paths before staging; do not reset them from repository defaults.
Ensure API and scheduled receipt jobs use the same shared data paths when migrating
those files; otherwise keep their existing locations until a coordinated move. Set the canonical `KITCHENOS_WEB_BASE_URL`.
No deployment step initializes, migrates, copies, or restores the DB or vault.

**Ship check first.** `stage` refuses a commit that has no passing ship check:

    .venv/bin/python scripts/ship_check.py

It runs the unit suite and the browser suite on the checked-out commit (the tree
must be clean) and records a pass for that exact SHA. It needs Chromium and local port binding (so run it outside a sandbox) and takes about 8 minutes; its `--dir` must match `deploy_api.py stage --ship-check-dir` when either is non-default. In an emergency, stage with
`--skip-ship-check "<reason>"`; the reason is written into the release's
`release.json`.

Run from the reviewed checkout, substituting its full approved SHA and the private
config path. `stage` creates a separate venv and installs the reviewed requirements;
it does not start services. Existing requirements are version ranges, so retain the
created venv with the release for reproducible rollback.

```bash
reviewed_sha='REPLACE_WITH_FULL_REVIEWED_SHA'
private_env='/absolute/path/to/private.env'
python3.11 scripts/deploy_api.py stage --sha "$reviewed_sha" \
  --python "$(command -v python3.11)" --env-file "$private_env"
release="$HOME/Library/Application Support/KitchenOS API/releases/$reviewed_sha"
plutil -lint "$release/api.plist"
~/Dev/dotfiles/dev/bin/check-agent-names "$release/api.plist"
# Inspect the candidate's paths and named launcher; never display .env.
python3.11 scripts/deploy_api.py activate --sha "$reviewed_sha"
```

Activation checks the release's private configuration, backs up the installed
`com.kitchenos.api` plist and its load state, then stops only that job and installs
the release-specific named `KitchenOS · API` shim. It requires `/health` to return
HTTP 200 with the exact `X-KitchenOS-Release` SHA and a forwarded remote
`GET /api/recipes` to return HTTP 401 without sending a token. When the owner explicitly sets `KITCHENOS_AUTH_MODE=open` in the private environment, the probe instead requires HTTP 200: ordinary browsers may read and change KitchenOS without a token or Siri session, including browsers carrying expired viewing cookies. Keep network reachability limited to the intended users. Restart the API after changing this setting. A stale process,
missing token, or partial bootstrap fails acceptance and restores the previous
plist/load state. After each stop, the deployer waits for launchd to report the job
fully removed before loading either the reviewed or rollback plist. The journal and
rollback data contain paths/SHAs, never secrets.
The process binds `0.0.0.0:5001`, preserving direct private-network diagnostics.

```bash
python3.11 scripts/deploy_api.py rollback
```

Rollback restores the exact saved plist (including the initial dirty-checkout
launcher), without changing any checkout files. It restores whether the old job
was loaded. It does not undo application data mutations. If rollback reports an
incomplete recovery, retain `activation-state.json` and retry after resolving the
launchd/filesystem failure. Stage/activate/rollback commands serialize on a runtime
lock. For a subsequent deployment, roll back the existing activation first; this
first-release tool refuses to overwrite an active recovery baseline.

The October 2026 recipe Obsidian-link repair uses a separate runtime root,
`~/Library/Application Support/KitchenOS API/rollouts/recipe-obsidian-link`,
so activation preserves the gateway's original recovery journal and backs up
the currently running reviewed release as the repair's immediate rollback
target. Use that same root for the repair's deployment status, logs and rollback:

```bash
.venv/bin/python scripts/deploy_api.py rollback \
  --runtime-root "$HOME/Library/Application Support/KitchenOS API/rollouts/recipe-obsidian-link"
```

Changing the responsible executable can require TCC grants against the new shim.
Check normal API functionality, background-agent names, and any required TCC access
after approved deployment; a synthetic probe does not establish these. Keep the
previous runtime, venv and backups through gateway/device/reboot acceptance.
The next successful activation prunes anything older than that previous runtime.
Run approved artifact generation from this release using the same external config
only after both canonical gateway origins pass.

#### Old releases are pruned automatically

Each release is about 570 MB, mostly its venv. After a successful `activate`,
the deployer deletes superseded releases across the main runtime and every
`rollouts/<name>` root. It keeps:

- the **live** release (named by the installed plist) and its **immediate rollback target**;
- anything staged but never activated, or whose activation did not finish;
- every root's logs, journal and plist backups.

If it cannot identify both kept releases it deletes nothing. A cleanup problem
prints a warning and does not fail the deploy. Only one step of rollback is
available: `rollback` on an older root refuses, leaving the service running,
because its target has been pruned.

```bash
.venv/bin/python scripts/deploy_api.py prune           # list only
.venv/bin/python scripts/deploy_api.py prune --apply   # delete
```

### Launchers (`ops/agents/` and `.venv/bin/`)

No plist points at `.venv/bin/python` directly. Each one's `ProgramArguments[0]`
is a launcher named for what the agent *does* — `KitchenOS · Batch Extract`,
and so on.

This is because macOS names each row in **System Settings → Login Items &
Extensions → Background App Activity** after the basename of
`ProgramArguments[0]`. Pointing nine plists at the venv interpreter produced
nine indistinguishable rows called `python`, alongside Selene's dozen called
`node`. The launchd `Label` is recorded (verify with `sfltool dumpbtm`) but is
never displayed, and there is no plist key that overrides the name.

The launchers are generated and validated by:

```bash
./scripts/make-agent-launchers.sh
```

Re-run it after rebuilding `.venv` or adding an agent. It rewrites every
launcher from its manifest, then fails if any `ops/*.plist` still points at a
bare interpreter or at a launcher that doesn't exist.

#### Two kinds, and when you need which

**`shim`** — a bash script in `ops/agents/` that execs the venv interpreter by
full path. The default. It must be a real script, not a bare symlink to
`.venv/bin/python`: CPython locates `pyvenv.cfg` relative to the invoked
executable's directory, so a symlink outside `.venv/bin/` silently drops the
venv's `site-packages` and the agent runs against system Python.

**`binary`** — a signed *copy* of the interpreter in `.venv/bin/`, named for the
Settings row. **Required for any agent that needs a TCC grant** (Full Disk
Access, Calendar, Reminders-store reads). A shim cannot hold one: `exec`
replaces the process image, so the process macOS evaluates is the interpreter,
not the shim, and TCC binds to signed executables rather than to shell scripts.
macOS will *accept* a bash script into the Full Disk Access list and then never
match it — which is how `batch-extract` stayed denied through 77 logged
failures while the list showed it as granted. Only `KitchenOS · Batch Extract`
uses this today, because share-sheet URLs live in the Reminders Core Data store
(see `lib/reminders_url.py`).

The copy is re-signed ad hoc so it has its own code identity — granting it must
not silently grant every other script run by the same Python. It lives inside
`.venv/bin/` so `pyvenv.cfg` still resolves; a copy anywhere else would not.
The generator verifies this by running the copy and asserting `sys.prefix`.

Because `.venv/` is git-ignored, a venv rebuild removes the binary launcher.
Re-run the generator. Identical bytes re-sign to the same cdhash, so an existing
Full Disk Access grant survives a regeneration — but check it, since a TCC
denial presents as an empty result, never as an error.

Adding an agent: add a line to the `LAUNCHERS` manifest in
`scripts/make-agent-launchers.sh` (`<display name>|<kind>|<program>|<args...>`),
run it, and point the new plist's `ProgramArguments` at the generated launcher.
For a `binary` launcher the script path is `ProgramArguments[1]`, because the
launcher itself is the interpreter.

#### Every plist must declare a PATH

launchd hands a job a **bare `PATH`** that excludes `/opt/homebrew/bin`. Any
agent that shells out to a Homebrew binary therefore can't find it — and the
failure is never an error, only a quality loss or a silent no-op. It has bitten
twice:

- **yt-dlp could not find `ffmpeg`/`ffprobe`**, so every Instagram extraction
  fell back to *"No transcript available; using caption only"* — 12 times in a
  single run. Caption-only extraction is what produces the malformed ingredient
  rows the validator then has to repair (`1 whole @legion cookie butter flavor
  (code RAHUL)`), which feeds straight into the nutrition problems.
- **`scripts/analyze_failures.sh` could not find `claude`**, so 276 of 277
  spawns died on "claude CLI not found" while `batch_extract` printed "Analysis
  agent triggered in background" regardless.

Every `ops/com.kitchenos.*.plist` now sets:

```xml
<key>EnvironmentVariables</key>
<dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
</dict>
```

`scripts/make-agent-launchers.sh` fails if any plist omits it or omits
`/opt/homebrew/bin` from it, so a new agent cannot reintroduce the bug.

> **PlistBuddy and `plutil` drop XML comments.** Editing a plist with either
> silently strips the rationale comments from it. Restore them by hand, or rely
> on this document — which is why the explanations live here too.

### com.kitchenos.api

API server for iOS Shortcut / Siri / native-app integration. Runs
`api_server.py` on port 5001, accessible via Tailscale. **`KeepAlive: true`**
— if the process is killed it auto-relaunches. `RunAtLoad: true`.

```bash
cp ops/com.kitchenos.api.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist

tail -f logs/server.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.api.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist

# manual test run
.venv/bin/python api_server.py
```

See "API restart caveat" below — this is the one that most often serves
stale code after an edit.

### com.kitchenos.batch-extract

Processes YouTube, Instagram, and web recipe URLs from the "Recipies to
Process" iOS Reminders list. Runs `batch_extract.py` hourly, at `:10` past
each hour (`RunAtLoad: true`).

Failed URLs remain queued for up to five attempts. After the fifth failure,
the agent **leaves the reminder unchecked**, prefixes its title with `⚠ ` and
writes the last error and the date into its notes, and records the item in
`logs/dead_letter.json` (one record per URL); attempt state lives in
`logs/retry_tracker.json`. A flagged reminder is skipped on later runs (not
retried, not counted in the run's `total`) until you remove the `⚠ ` from its
title, which gives it a fresh retry count. If flagging itself fails the reminder
stays unchecked and is retried. A link that later imports is dropped from the
dead-letter file. `--dry-run` writes neither file and never changes Reminders.
The API reads the dead-letter file for `/recent`'s "Couldn't import" section;
because the API runs from a release directory, set `KITCHENOS_BATCH_LOGS` in
`.env` to the batch job's `logs/` directory (an absolute path; only
`dead_letter.json` follows it, the retry tracker and `logs/runs` do not). Each
record notes whether the reminder was flagged. A record is cleared when the
link imports in a later run or through `POST /extract`, and `/recent` hides any
whose URL is already some recipe's `source_url`. A malformed dead-letter file
is read as empty and moved aside to `dead_letter.json.corrupt-<time>` on the
next write.

Known limits: any reminder whose title starts with `⚠` is skipped until the
prefix is removed; whether saving a title/notes change keeps a share-sheet
reminder's rich-link attachment is unverified (check once by hand); an empty
"Untitled Recipe" save from a wrong-page match still counts as success.

```bash
cp ops/com.kitchenos.batch-extract.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.batch-extract.plist

tail -f logs/batch_extract.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.batch-extract.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.batch-extract.plist

.venv/bin/python batch_extract.py
```

Requires **Full Disk Access** (System Settings → Privacy & Security → Full Disk
Access) so `lib/reminders_url.py` can read the Reminders SQLite store directly
to recover share-sheet rich-link URLs. The grant does not follow the repo, so it
has to be redone after a machine rebuild or a recreated `.venv`.

Grant it to exactly this path (⇧⌘G in the file picker to paste it):

```
/Users/chaseeasterling/Dev/KitchenOS/.venv/bin/KitchenOS · Batch Extract
```

That file is a signed copy of the Python interpreter — the `binary` launcher
kind described above — and it is what launchd runs *as the process*, so the
grant binds to it.

**Do not grant the bash shim in `ops/agents/`.** That was this runbook's advice
until 2026-08-02 and it is wrong: macOS accepts a shell script into the Full
Disk Access list and then never matches it, because `exec` replaces the process
image with the interpreter before any protected read happens. The list shows it
as granted while every run is denied — 77 consecutive failures were logged that
way. Granting `.venv/bin/python` instead *does* work, but it hands Full Disk
Access to every script run by that shared interpreter, which is why the
dedicated copy exists.

Manual `.venv/bin/python batch_extract.py` runs from a terminal inherit the
terminal's own grant, so "it works when I run it by hand" proves nothing about
the agent.

Without it, a share-sheet reminder resolves no URL, is reported as an invalid
URL, and is left unchecked to be retried forever. **The denial does not raise:**
TCC hands a launchd job an empty directory listing, so the code sees "no stores"
rather than an error. `lib/reminders_url.py` now logs a warning naming Full Disk
Access whenever that happens — check `logs/batch_extract.log` for
`No Reminders store files` before assuming the list is simply full of junk
entries. Run `.venv/bin/python batch_extract.py` from a terminal to confirm:
an interactive run inherits the terminal's access and resolves the same
reminders the LaunchAgent cannot.

### com.kitchenos.calendar-sync

Syncs meal plans to the ICS calendar file. Runs `sync_calendar.py` daily at
6:05am — 5 minutes after `mealplan` so it picks up that day's freshly
generated plan (`RunAtLoad: true`).

```bash
cp ops/com.kitchenos.calendar-sync.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.calendar-sync.plist

tail -f logs/calendar_sync.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.calendar-sync.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.calendar-sync.plist

.venv/bin/python sync_calendar.py
```

Output ICS file: `{Obsidian Vault}/meal_calendar.ics`, also served at
`https://chases-mac-mini.taila69703.ts.net:8445/calendar.ics`.

### com.kitchenos.mac-app

Opens `~/Applications/KitchenOS Native.app` at login via
`scripts/launch_mac_app.sh`. Calendar availability syncs only while that app
runs. It uses `open`, so the app keeps its own Calendar/Reminders identity and an
already-running copy is reused. It retries every 60s if the launch command
fails. It does **not** restart the app after a quit or crash.

Installing it opens the app immediately. Verify with a reboot, then check for
`POST /api/cooking-availability` in the API log.

```bash
cp ops/com.kitchenos.mac-app.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.mac-app.plist

tail -f logs/mac_app.log

# remove
launchctl unload ~/Library/LaunchAgents/com.kitchenos.mac-app.plist
rm ~/Library/LaunchAgents/com.kitchenos.mac-app.plist
```

### com.kitchenos.cleanup-icloud-old

Runs `scripts/cleanup_old_icloud.sh` (a bash script, not Python) once a
year — `StartCalendarInterval` fires May 2 at 10:00am. No `RunAtLoad`. This
is the only one of the 7 not invoked via `.venv/bin/python`.

```bash
cp ops/com.kitchenos.cleanup-icloud-old.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.cleanup-icloud-old.plist

tail -f logs/cleanup_old_icloud.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.cleanup-icloud-old.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.cleanup-icloud-old.plist

# manual test run
bash scripts/cleanup_old_icloud.sh
```

### com.kitchenos.dashboard-update

Runs `scripts/update_dashboard_canvas.py` daily at 6:15am, after `mealplan` (6:00) and
`calendar-sync` (6:05). No `RunAtLoad`. It is the **reliable daily refresh for
`Cook Now.md`**, which otherwise only changes with the inventory or a receipt, and it
refreshes Home. (The script's name is historical: Home replaced the canvas it repointed.)

```bash
cp ops/com.kitchenos.dashboard-update.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.dashboard-update.plist

tail -f logs/dashboard_update.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.dashboard-update.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.dashboard-update.plist

.venv/bin/python scripts/update_dashboard_canvas.py
```

### com.kitchenos.enrich

Fills missing recipe frontmatter nightly at **3am**, so a newly extracted
recipe is enriched without anyone remembering to run anything. Runs
`scripts/enrich_recipes.py` for real (it writes, and backs each file up to
`Recipes/.history/` first). No `RunAtLoad` — installing it does not trigger a
run.

The nightly cost is near zero on a settled library: a recipe with nothing
missing short-circuits to `complete` before any API call, so a night with no
new recipes makes **no requests at all**. Only genuinely new or incomplete
recipes cost anything.

```bash
cp ops/com.kitchenos.enrich.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.enrich.plist

tail logs/enrich.log                  # last run's console output
cat logs/enrich-latest.json           # per-recipe report, incl. consistency flags
```

**This cannot be a Claude Code cloud routine.** Cloud agents get a fresh git
clone and no local filesystem — and `vault/` is git-ignored, so a cloud run
would find *zero* recipes, make no changes, and print a clean summary. It has
to be a local agent for the same reason the batch-extract job does.

### com.kitchenos.mealplan

Auto-generates weekly meal plan templates 2 weeks in advance. Runs
`generate_meal_plan.py` daily at 6:00am. No `RunAtLoad` — reloading the
agent does not trigger an immediate run, it only fires at the next 6:00am
`StartCalendarInterval`.

It is also the **daily inventory self-clean**: every run (not only the one
that creates a new plan file) calls `refresh_inventory_views()` — `prune_expired()`
(drops perishables more than `PRUNE_GRACE_DAYS` = 3 days past their date) then
rewrites `Use It Up.md` and `Cook Now.md`. `/system-health → expiry_pruning`
measures the same threshold. Look for `Aged out N expired item(s)` or
`inventory self-clean failed` in `logs/meal_plan_generator.log`.

```bash
cp ops/com.kitchenos.mealplan.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.mealplan.plist

tail -f logs/meal_plan_generator.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.mealplan.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.mealplan.plist

.venv/bin/python generate_meal_plan.py
```

Files are created in `{Obsidian Vault}/Meal Plans/2026-W03.md`.

### com.kitchenos.receipt-ingest

Ingests HEB receipt emails (and, at its tail, CSA produce-share
newsletters) from Gmail. Runs `ingest_receipts.py` hourly, at `:25` past
each hour (`RunAtLoad: true`). Parses with the Claude API (Opus, when
`ANTHROPIC_API_KEY` is set; Ollama fallback), records trips/purchases in
`data/kitchenos.db`, updates inventory, then regenerates `Inventory.md` and
`Price Tracker.md`.

```bash
cp ops/com.kitchenos.receipt-ingest.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.receipt-ingest.plist

tail -f logs/receipt_ingest.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.receipt-ingest.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.receipt-ingest.plist

.venv/bin/python ingest_receipts.py
```

### com.kitchenos.vault-sync

Keeps the vault in **Obsidian Sync** with no Obsidian window open, using the official
`obsidian-headless` client (open beta, version pinned in `scripts/vault_sync.py`, installed
under `~/Library/Application Support/KitchenOS Sync/`). Needs an active Obsidian Sync plan.

`com.kitchenos.vault-sync-check` runs every 15 minutes. It puts right plan notes
and `Inventory.md` that were edited or went stale (`lib/generated_notes.py`; a typed plan note
is copied to `.history/` first), refreshes Home (below), takes the
day's backup (newest 14
kept, in `KitchenOS Sync/backups/`), compares every note and photo with the cloud copy, and
adds one Reminder to the **KitchenOS** list per outage. `/system-health` shows the same check.

First setup, in this order:

```bash
.venv/bin/python scripts/vault_sync.py install
.venv/bin/python scripts/vault_sync.py login       # asks for your Obsidian password
.venv/bin/python scripts/vault_sync.py rehearse    # cloud copy into a spare folder + report
# Decide about the "only in the cloud" files: they come back when syncing starts.
# In the Obsidian app on this Mac: Settings → Sync → disconnect this vault.
.venv/bin/python scripts/vault_sync.py connect     # backs up, then links the live vault
cp ops/com.kitchenos.vault-sync.plist ops/com.kitchenos.vault-sync-check.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.vault-sync.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.vault-sync-check.plist
```

```bash
.venv/bin/python scripts/vault_sync.py status      # do the two copies match?
tail -f logs/vault_sync.log
launchctl kickstart -k gui/$(id -u)/com.kitchenos.vault-sync
```

**Never run this and the desktop app's Sync on the same Mac.** Obsidian warns it can cause
conflicts. To restore: stop the job first, then unpack a backup.

### Planning from Obsidian

Needs Tailscale on the device; browsing does not.

- Every recipe note opens with **Plan it**, which opens `/add-to-meal-plan`: the next seven
  days by meal, one tap, with Undo. New and refreshed recipes get it from the template.
- `Plan.md` embeds the live planner, filling the note's pane (`home_note.render_plan`). Home
  links to it. Blank means the device cannot reach the server: turn on Tailscale.

```bash
.venv/bin/python scripts/add_plan_buttons.py            # recipes missing a current button
.venv/bin/python scripts/add_plan_buttons.py --apply    # add it; repair old tool addresses
```

A meal typed into a plan note is not a plan: the next check removes it.

### Home and recipe pictures in Obsidian

`Home.md` and `Dashboards/Recipe Cards.base` are generated by `lib/home_note.py`; recipes
without a photo get a drawn card in `Recipes/Images/Cards/`. `vault-sync-check` refreshes all
of it every 15 minutes, so a plan change made on the website can take that long to show.

```bash
.venv/bin/python scripts/fetch_recipe_photos.py            # list recipes that could get one
.venv/bin/python scripts/fetch_recipe_photos.py --apply    # download and attach
.venv/bin/python scripts/retire_old_dashboards.py          # one-time tidy; preview first
```

To add your own photo: put `<recipe name>.jpg` in `Recipes/Images/` and run
`fetch_recipe_photos.py --apply`. The drawn card goes away by itself.

Two settings live on each device and are not synced by the server: turn **off** the
`hide-recipe-images` snippet (Settings → Appearance) to see photos inside recipes, and point
the Homepage plugin at `Home`.

### com.kitchenos.verdict-nudge

The one recurring cue in the system: asks "how did that go?" about a recent
cook that has no verdict yet. Runs `scripts/nudge_verdicts.py` daily at
**20:15** — after dinner and cleanup, while the meal is still recallable, and
before the late-evening window `My Meal System.md` identifies as the hard one.
No `RunAtLoad`. **Stays silent unless there is something to answer** — see
`lib/verdict_nudge.py` for why that restraint is load-bearing.

```bash
cp ops/com.kitchenos.verdict-nudge.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.kitchenos.verdict-nudge.plist

tail -f logs/verdict_nudge.log

launchctl unload ~/Library/LaunchAgents/com.kitchenos.verdict-nudge.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.verdict-nudge.plist

.venv/bin/python scripts/nudge_verdicts.py --dry-run   # show, send nothing
```

### Reload them all at once

`scripts/reload_launch_agents.sh` boots out and re-bootstraps every installed
`com.kitchenos.*` agent, discovering them from `~/Library/LaunchAgents/` rather
than a hardcoded list. **Run it from a Terminal in your GUI session** — user
agents live in the `gui/<uid>` domain and can't be managed from an SSH session
or Claude Code's Bash tool.

---

## 3. Caveats

### API restart (load-bearing)

`api_server.py` imports `lib/*` modules **once at process startup**. After
editing `api_server.py` itself, or any `lib/` module the API imports, you
**must**:

```bash
launchctl unload ~/Library/LaunchAgents/com.kitchenos.api.plist
launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist
```

Skipping this means the running process keeps serving the **old** in-memory
code. Symptoms look like data bugs (wrong values, missing fields, stale
logic, 500s) but are actually a stale process — always restart the API
before debugging further when behavior doesn't match the code you just
edited.

### setproctitle

The LaunchAgent services self-rename their process title via `setproctitle`
to `kitchenos-*` (e.g. the API server becomes `kitchenos-api`). This means
`pgrep -f <script>.py` (e.g. `pgrep -f api_server.py`) **no longer
matches** — use the renamed title instead:

```bash
pgrep -fl kitchenos-api
```

The `api` service additionally has `KeepAlive: true` — killing the process
(`kill <pid>`) triggers an automatic relaunch by launchd, which is a valid
way to force-restart it without unload/load, but `launchctl unload`/`load`
is the safer/explicit path when you specifically need to guarantee the code
was reloaded.

---

## 4. Health checks

```bash
# API liveness
curl http://localhost:5001/health

# Tail the API log for recent activity/errors
tail logs/server.log

# Confirm the running process actually restarted after a code change:
# compare process start time to the source file's mtime — if the process
# started before your last edit, it's serving stale code.
ps -o lstart= -p "$(pgrep -f kitchenos-api)"
stat -f '%Sm' api_server.py
```

If `ps -o lstart` predates the mtime of `api_server.py` (or any `lib/`
module it imports), reload per the API restart caveat above.

---

## 5. Failure-analysis agent

When `batch_extract.py` encounters failures, it writes a structured JSON log
to `failures/` and triggers `scripts/analyze_failures.sh` in the background.
The script invokes `claude -p` to:

1. Analyze the failure log
2. Skip transient (network) errors
3. Reproduce and fix code bugs
4. Open a PR for review

**Failure log location:** `failures/YYYY-MM-DD-HHMMSS.json` (auto-cleaned
after 30 days).

**Error categories:**

| Category | Meaning | Agent action |
|----------|---------|---------------|
| `network` | Transient connectivity | Skip |
| `ollama` | Ollama infrastructure | Check config |
| `youtube` | Video/transcript issue | Improve fallbacks |
| `parsing` | Code bug | Create fix |
| `io` | File/permission issue | Flag for review |
| `unknown` | Unrecognized | Investigate |

**Manual trigger:**

```bash
scripts/analyze_failures.sh failures/2026-02-13-061000.json
```

---

## 6. QuickAdd setup (Obsidian)

The "Add Ingredients" button in shopping lists requires QuickAdd plugin
configuration:

1. Settings → QuickAdd → Add Choice → name: `Add Ingredients to Shopping
   List` → type: Capture
2. Configure the Capture:
   - **Capture To:** Active file
   - **Insert at:** Bottom of file
   - **Capture format:** Enabled
3. Format template: `{{VALUE:Paste ingredients (one per line):}}`
4. Add format function to transform lines to checkboxes:
   ```javascript
   return value
     .split('\n')
     .map(line => line.trim())
     .filter(line => line.length > 0)
     .map(line => `- [ ] ${line}`)
     .join('\n');
   ```

---

## 7. Running the test suite

From the repo root:

```bash
.venv/bin/python -m pytest
```

Tests never touch the real `data/kitchenos.db` — the `tmp_db` fixture in
`tests/conftest.py` points DB access at a temp file via the `KITCHENOS_DB`
env var for the duration of the test (all SQLite access goes through
`lib/inventory_db.py`, so this fixture is sufficient to isolate every test).
See `lib/CLAUDE.md` for `lib/`-specific conventions.

---

## 8. Native app build / sign / deploy

The live procedure for building, signing, and installing the native
KitchenOSSiri (iOS/macOS) app — the sole home for these deploy commands.

**Signing:** free personal Apple developer team **`XZJ6358HHF`**.
`DEVELOPMENT_TEAM: XZJ6358HHF` is pinned in `project.yml`'s base settings
because `xcodegen generate` regenerates the gitignored `.xcodeproj` on every
run and wipes any team set via the Xcode GUI — pinning it in `project.yml`
is the only way the signing team survives regeneration.

**Deploy:**

```bash
xcodegen generate
xcodebuild build -scheme KitchenOSSiri -destination 'platform=iOS,id=AC76BD14-9BDF-50F9-9087-3E7229EBF38D' -allowProvisioningUpdates
xcrun devicectl device install app --device AC76BD14-9BDF-50F9-9087-3E7229EBF38D <Debug-iphoneos/KitchenOS.app>
# macOS: build -destination 'platform=macOS' then `open` the .app
```

**iOS free-team caveat:** device provisioning typically requires renewal after
about seven days; reinstall via the same `xcodebuild` + `devicectl` steps above
when needed. Do not infer a Mac signing lifetime from this iOS limitation; verify
the actual Mac bundle's signature, entitlements and launch persistence separately. First launch on the iPad after a fresh install may require
trusting the developer certificate: Settings → General → VPN & Device
Management → trust developer.

### Mac Apple integration

**Delivery status:** all five Mac actions passed separate Xcode 27
`AppIntentsTesting` runs against the signed, distinct test app and isolated
port-5051 API. The user completed the password prompt locally; only Apple-signed
`com.apple.dt.Xcode-Helper` was enabled in Device Control and Data Access. The
signed test bundle reports `TeamIdentifier=XZJ6358HHF` and contains all five
discoverable action records. All five appeared in the live Shortcuts library on
the earlier ad-hoc installation; that library search has not been repeated on the
current signed build. One shopping action also reached the API through Shortcuts.

The isolated test exposed a cooking history/reschedule bug, fixed in reviewed
`4bb7260`: an eligible uncooked scheduled cook starts a new active export ahead
of inherited history; cooked history stays frozen. Recorded verification is
4,601 Python tests passed (1 skipped, 137 deselected, nine unchanged warnings).
The preceding 172 Swift tests and unsigned macOS/iOS Simulator builds remain the
native checkpoint; they were not rerun for this Python-only fix.

Action-method passes prove invocation. After adding the missing temporary prep
fixture and restarting only the isolated API from the reviewed fix, background
sync created and acknowledged prep generation 2 and cooking generation 4 in the
exact dedicated destinations. These exports were not created inside the original
action methods. Bridge locators/observations and freshly refreshed native Settings
confirm active exports and zero queued/conflict/unavailable counts. A later
EventKit read-back independently observed all three current exports as present,
without issues, in their exact destinations. The current prep/calendar items
were not visually rechecked in Apple apps. Production port
5001, production deployment, Siri, iPhone and personal-device acceptance remain
outside this run. See the [isolated Mac mini acceptance
report](../.superpowers/sdd/2026-10-08-mac-apple-integration/device-acceptance-2026-10-22.md)
for exact evidence, historical checkpoints and remaining limits.

**Set up one owner and explicit weeks:**

1. On the server Mac, use its local KitchenOS API in native app settings. Configure
   `KITCHENOS_API_TOKEN` and the app credential for remote clients as appropriate.
   Bearer access does not authorize a remote Apple writer: ownership, observations,
   work, acknowledgement and owned cleanup also require actual localhost access.
2. Open **Settings → Apple integration → Connect Apple integration**. Connection
   records the owner and reads status; it does not activate or publish history.
3. Under **Send a week**, select shopping, prep or cooking. Use the foreground
   **Allow Reminders access** / **Allow Calendar access** button. Full access is
   required for reconciliation. Denying one domain leaves the other available.
4. Choose an exact writable destination, or **Create destination**. Shopping and
   prep lists are separate selections; cooking has a calendar. IDs are stored,
   so a rename remains the same destination. Missing/read-only selections require
   a new explicit choice; there is no automatic substitute. **Default Reminders
   list** saves one shopping list for every week that has no list of its own;
   weeks already sent keep theirs.
5. Choose **Week containing** (shown as a date range), then send shopping/prep or
   sync the cooking calendar for that week. Explicit shopping activation generates
   a missing list with pantry credit and migrates legacy row IDs through the normal
   save flow, without spending inventory. Resolve malformed notes before retrying.
   Explicitly refresh stale prep tasks from the plan. Polling never generates or
   migrates shopping notes or runs task inference. Cooking exports only
   eligible uncooked, single-recipe cooks with valid timed schedules.

**Read the result:** created/updated/removed counts reflect acknowledged Apple
operations; queued means work remains. Unavailable can mean permission loss,
missing/read-only destination, incomplete store visibility, offline server, or a
missing/stale source. It does not mean the source was deleted. Check connection,
permission, destination and source, then **Sync now**. Reports show conflicts and
last success. **Last successful sync** advances after a complete fresh pass with
all active scopes readable, no remaining work and no conflicts, including a pass
that needed no writes. Reading status or finishing only part of a pass does not
advance it. An aggregate success count across active weeks does not certify one
selected item. A synchronized week's send can report zero queued; archived weeks
require explicit reactivation in the Mac app before sending. Shopping completion
records purchase progress without changing inventory, purchases, trips or cooking history.

**Review conflicts:** Settings shows recorded KitchenOS and Apple values and
only the choices currently supported. Keep KitchenOS or Keep Apple resolves a
supported field conflict. Keep Apple item separate detaches without deleting.
For a shopping conflict, compare **Edited list item** with **Generated demand**.
When generated demand is active, **Accept quantity and reopen** replaces the edited
amount with the displayed generated amount and reopens the checkbox. When demand
is **No longer needed**, **Remove item from shopping list** removes that row and
retires its Apple link; unchanged incomplete reminders may be removed, while
completed reminders stay as history. **Keep as a separate manual shopping item**
preserves the edited text and completion under a new identity. Hand-edited amounts
and completed checkboxes remain preserved until that explicit review. Malformed
generated demand or conflict metadata leaves the shopping source unavailable for
manual correction; it cannot transfer a new ingredient onto an old linked ID.
Retiring a source removes only an unchanged, incomplete Apple object; concurrent
Apple edits remain for separation or explicit owned-item removal. A completion
observed after retirement freezes the old reminder as history and closes its
obsolete retirement conflict, while other conflicts remain for review. Reopening
it later cannot resume deletion, and reappearing demand gets a new incomplete
export. Unsupported Calendar edits (cross-week, all-day, recurring or invalid
15-minute time/duration) need correction or separation; they never silently move
the ledger. Due overrides change reminder timing, not meal dates or instructions.

**Lifecycle and ownership:** **Pause sync** suspends writes; **Resume sync**
reconciles. **Archive this week's sync** stops that scope while preserving Apple
items. **Disconnect** preserves source/Apple data and invalidates the old owner
context; pending operations must first settle. To replace an owner, stop the old
writer, finish its pending work and disconnect before connecting the replacement.
An owner generation cannot fence a write already in flight to EventKit. Existing
markers recover links; matching titles never establish ownership.

The app must remain running with the API. Closing its last window keeps its
coordinator alive; quitting or sleeping delays sync until launch/wake. Launch at
login is optional. iOS displays status and linked source views and is not another
writer. After changing the configured server, restart the Mac app before writing
against the new server. Native mode remains configured after disconnect, so legacy
senders still queue rather than falling back to AppleScript.

Saving the two availability calendars or tapping **Refresh availability**
reconciles already active native scopes before the busy snapshot. It does not
activate an archived week. Only currently linked cooking tokens are excluded
from external busy time; a Keep Manual or archived Apple event remains busy.
Disconnected or paused native sync performs no Apple writes, while the
availability refresh can still report the existing Apple calendars.

**Use Mac Shortcuts:** add an action from KitchenOS in the Mac action library,
choose its parameters, save a named shortcut, then run it. The five actions are
Send Shopping List to Reminders, Send Prep Tasks to Reminders, Sync Cooking
Calendar, Schedule Cooking, and Sync KitchenOS. The first three activate the
chosen week/domain; Sync KitchenOS touches already active scopes. Schedule Cooking
uses an existing cook ID and saves its ledger schedule; first placement needs
servings, while existing portions stay unchanged. It syncs only when that cooking
week is already active. Setup needs continue in the foreground and require rerun.
No automatic Mac phrases are registered. All five actions appeared in the live
Mac library on the earlier ad-hoc installation. The current signed package has
all five metadata records, and a named shopping shortcut reached the isolated
API on that build. All five signed-app `AppIntentsTesting` methods subsequently
passed; later EventKit read-back found the three current exports present without
issues in their exact test destinations. The other four actions have not been run
as named shortcuts inside the Shortcuts app. All-five live action-library search
on the current signed build and direct Apple UI verification of the current prep
and cooking exports remain pending.

**Recovery limits:** an interrupted first Apple save is recovered by marker when
found. Calendar recovery scans finite windows plus known identifiers; an event
moved beyond all recovery windows before its first acknowledgement may be
exported twice. Previously linked unlocatable Calendar events remain unavailable,
so deleting an event in Calendar is not reliably recognized as unscheduling by the
current adapter. Use KitchenOS's reservation removal when explicit unscheduling
is needed. A reminder deletion also needs prior in-process visibility evidence;
a cold restart cannot prove absence. EventKit has no atomic hash-checked save or
remote sync-completeness guarantee. External note editors do not share the server
lock: an edit between hash check and replacement can be lost if never observed.
Avoid editing the same linked field simultaneously while resolving an issue.
If a source changes while an Apple save is finishing, the bridge retains the save
proof and verifies the same owned marker after fresh work, including when the
source has become archived or history and when Apple fields have changed.
Successful recovery shows a conflict for review and preserves the newer
KitchenOS source and the current Apple values. A note edit on an incomplete
retired item also requires review; EventKit rechecks notes before any deletion.
Suppressed exports are terminal until explicitly restored or cleaned up.
Lost server
responses retry the same proof; a rejected stale observation triggers a new scan
on the next sync while preserving the saved acknowledgement. Missing/unreadable
objects remain pending instead of being adopted. A crash after Apple deletion but
before acknowledgement can require manual review; the bridge will not invent
deletion proof.

**Remaining dedicated acceptance and cleanup:** continue only with the
separately named test shopping/prep lists and test cooking calendar. The isolated
run covered all five action invocations, completion/reopening, prep due clear/date
handling, same-week Calendar move/resize, explicit unschedule, restart replay and
last-window sync. Current prep generation 2 and cooking generation 4 still need
direct Apple-app visual verification. Signed-build live library search, Siri,
iPhone/personal-device acceptance, denied permissions, missing destinations,
foreign same-title items, identifier churn, provider persistence, preservation of
alarms/user notes, and sleep/wake/quit behavior remain acceptance work. The distinct
test shortcut remains; cleanup has not been claimed.
Record results before using **Remove
owned Apple item** on individually selected test exports. Cleanup rechecks exact
ownership/revision/hash; never clear a whole list/calendar or delete foreign items.
A changed object needs fresh review/selection. Archive alone does not remove it.

**Rollback for a separately authorized rollout:** pause and stop the native writer
before restoring a prior app/API pair. Preserve the current DB with SQLite's backup
API and copy vault/source notes and the app bundle to timestamped backups; copying
only a live `.db` can omit WAL state. Keep integration journals/markers for recovery,
and do not drop tables or switch to legacy senders to work around pending work.
If restoring an older DB snapshot is necessary, restore a consistent vault snapshot
and review Apple objects before re-enabling a writer, since Apple is not part of the
backup transaction. Mac deployment belongs at `~/Applications/KitchenOS Native.app`;
preserve the separate Safari app at `~/Applications/KitchenOS.app`. Verify the chosen
bundle's actual signature/entitlements and deployment floor before any future
installation. API library changes need the normal production restart at that
future deployment boundary; no restart is part of this delivery.

---

## 9. Retired Claude web bridge

KitchenOS no longer renders a Launch Claude/Notes widget and does not register
`/api/claude-send` or `/api/claude-notes`. Do not document or depend on an HTTP,
tailnet, or page-UI route for those actions.

`lib/claude_notes.py` and `lib/claude_send.py` remain dormant, unregistered
implementation modules with their unit tests. They are not a server interface;
keep them that way unless a separately reviewed feature defines an authenticated
surface and its operating contract.

## 10. Completing work

When finishing a feature or fix, follow this checklist before committing.

### 1. Verify

- [ ] Run `extract_recipe.py --dry-run` with a test video (if extraction
      logic changed)
- [ ] Check for Python errors or warnings
- [ ] Verify Ollama is responding correctly (`curl
      http://localhost:11434/api/tags`)
- [ ] Run the test suite: `.venv/bin/python -m pytest`

### 2. Test end-to-end (if applicable)

- [ ] Run full extraction: `.venv/bin/python extract_recipe.py "VIDEO_URL"`
- [ ] Check the recipe file was created in the Obsidian vault
- [ ] Open in Obsidian — verify frontmatter and content look correct

### 3. Update documentation (required)

Review the change against the table below, update the doc(s) it maps to,
and if nothing applies, confirm why (e.g. "refactor only, no
architecture/API/CLI changes").

**Which doc to update — new doc homes:**

| Change type | Update this |
|-------------|-------------|
| Architecture change (pipeline flow, AI stack, new core component) | `docs/ARCHITECTURE.md` |
| New HTTP route or MCP tool | `docs/API.md` |
| New browsable HTML page | `SECTIONS` in `lib/web_dashboard.py`, then run `scripts/generate_web_dashboard.py` + `scripts/sync_safari_bookmarks.py --apply` |
| New CLI command, LaunchAgent/service, or operational procedure | `docs/OPERATIONS.md` (this file) |
| Roadmap / future-enhancement idea | `docs/ROADMAP.md` |
| User-facing change (setup, usage, configuration) | `README.md` |
| New `lib/` convention | `lib/CLAUDE.md` |
| Lessons learned | `docs/history/ORIGINS.md` → "Lessons learned" |

Do not re-embed the full HTTP route table here — link to `docs/API.md`,
which is the single canonical route/tool reference.

### 4. Commit

**Do not commit until step 3 is complete.**

```bash
git add -A
git commit -m "feat/fix/docs: description

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

### 5. Update roadmap

- [ ] Mark completed features as done in `docs/ROADMAP.md` (move to
      "Completed" or remove)
- [ ] Add any new ideas discovered during implementation

### Connect cooking opportunities to Apple Calendar

On the Mac running the KitchenOS server (with its connection set to localhost), open **Settings → Cooking opportunities → Connect Calendar** and approve Apple's Calendar access prompt. Select the intended iCloud calendar under **Commitments** and **Time Blocking** under **Flexible**, then choose **Save calendars and refresh**. Select two distinct calendars; source names distinguish duplicate titles. Reading events requires Apple's full-access permission. The availability reader does not modify events in the selected source calendars. Separately, an explicitly activated native cooking scope publishes owned cooking events to its chosen destination calendar, as described under **Mac Apple integration**.

Keep that Mac's KitchenOS app open for automatic five-minute updates. It publishes date/status summaries for the next 35 days alongside a detailed planning snapshot containing event titles and times, stored locally on the KitchenOS server. Calendar syncing is available only on macOS with a localhost connection; iPhones, iPads, and remote Macs display the server's results. The web and native planners refresh labels every minute while active. After six hours without a successful sync, availability becomes unknown. Missing calendars or revoked permission clear the summary on the next successful server contact; if offline, the six-hour expiry still applies. Disconnect clears the server snapshot and retries while the app stays open if offline.

Noon to local midnight is the cooking window, using the syncing device's timezone. Morning-only events, free events, cancelled events, and declined invitations are ignored. Busy all-day events count. A commitment wins over a flexible block. These labels are suggestions; they do not prevent placing a meal or automatically reschedule cooks.

### Using calendar meal planning

Open Meal Planner and choose **Calendar**, or **Plan with calendar** in the native
Meal Plan/Planner Board. Keep KitchenOS Native open on the server Mac for calendar
sync every five minutes. The selected iCloud calendar contains commitments;
Time Blocking is flexible. Names and times stay on the local KitchenOS server.
All-day events start with **Needs your choice**: choose **Blocks cooking** or
**Background information** for that occurrence. A new occurrence needs its own
choice. Saving different calendars or disconnecting clears stored details and
choices; failed clears retry on the next sync. After six hours, event details are
hidden until refreshed. Meal scheduling still works manually while disconnected.

Choose an unscheduled meal, review an opening, adjust date/time/duration/servings,
and choose **Schedule meal**. Missing recipe timing uses an editable 90-minute
planning estimate. Reservations stay within the displayed week. Existing meals
can be selected to reserve or revise their cooking time; serving amounts and
leftovers remain unchanged. Scheduled time is stored in the KitchenOS ledger.
When that week’s native cooking scope is explicitly active and the bridge can
sync, eligible uncooked single-recipe schedules export as owned events to its
chosen Apple Calendar destination. Without an active scope, saving a reservation
does not publish an Apple event.

Deploy Python/template/static changes together and restart `com.kitchenos.api`.
Build and install the native target as `~/Applications/KitchenOS Native.app`;
`~/Applications/KitchenOS.app` is a separate Safari web app. Back up the app and
SQLite with SQLite's backup API before replacement. Native app and API must both
be updated for detailed sync. The first install never chooses an all-day meaning,
schedules an existing real meal, or activates publication automatically. Choose
the destination and explicitly activate a cooking week through **Sync Cooking
Calendar** when you want its eligible schedules exported.

### Siri opens a recipe or meal-plan day in the browser

Update the API, templates, static files, and native app together. Run the Swift
suite, Python suite, and explicit `tests/e2e/test_siri_web_navigation.py`,
`test_planning_calendar.py`, and `test_planner_touch.py` browser tests before
release. Build both macOS and iOS targets; builds alone do not verify Siri's
foreground continuation or the device's default browser.

Install the native Mac product at `~/Applications/KitchenOS Native.app` after
backing it up. Preserve the separate Safari app at `~/Applications/KitchenOS.app`.
Install the signed iOS product using the procedure above. Stage and activate
the reviewed API commit using the separate-release procedure in section 2;
activation restarts only `com.kitchenos.api`. Do not deploy from the dirty main
checkout or replace the active release in place. Existing
viewing grants end on restart or token rotation; ask Siri to open the page
again to obtain a fresh grant.

Use the Ask KitchenOS shortcut, for example:

- “Show the recipe for Rice & Beans.”
- “Find a chicken recipe and show it.”
- “Open Friday's meal plan.”
- “Show tomorrow's meals.”

An ordinary question still receives a spoken answer. A bare weekday means
that day in the current Monday–Sunday ISO week; “Friday next week” selects the
following week. Ambiguous “next Friday” requires clarification. “Open that”
in a new invocation has no remembered recipe and requires a named target.
A combined add-and-show request opens only after the existing write
confirmation succeeds.

The resulting browser session is labeled for viewing and lasts 15 minutes.
Local recipe scaling and navigation work; saved edits are disabled. The cookie
remains for 24 hours to keep expired sessions restricted. Do not clear it as an
expiry workaround. `/browser/open` needs a short-lived fragment and is not a
bookmark; bookmark the ordinary recipe or planner URL instead. Such a bookmark
does not renew expired viewing access.

The configured API origin must be a root HTTP(S) URL without credentials,
query, fragment, or proxy prefix. The existing canonical HTTPS gateway is preserved and uses Secure cookies.
Direct private HTTP connections still work without Secure. Phones use the
existing LAN/Tailscale gateway path and the configured native credential.
If a handoff fails, check API reachability and native connection settings, then
request a fresh handoff. Do not paste a bearer token into a browser URL.

On physical devices verify a named recipe, a selected recipe from a search,
a weekday, tomorrow across a week boundary, and an empty day. Confirm content
is visible, default-browser dispatch works, and locked-device behavior is
acceptable. Verify expired/replayed codes and ambiguous targets without
creating or changing real meals. Record physical checks separately from
unit/browser tests and build results.
