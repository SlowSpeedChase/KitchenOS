# Rolling window slice 3 — the living shopping list (as an option) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One shopping note, `Shopping Lists/Next 7 Days.md`, addressed by the list key `rolling`, that always covers today + 6 days, keeps ticks under five stated rules, and is reachable at `/current/shopping-list?start=today`. Weekly notes and the default page are untouched.

**Architecture:** A list key is either an ISO week or `rolling`; one function maps a key to its file. The living list has its own merge (`lib/living_list.py`) because its tick rules are the opposite of the weekly note's conflict behaviour; it reuses the note format, row identity, parser, tick and manual-row code unchanged. Contents come from `generate_shopping_list_for_dates(window_dates(today()))`. Reads never write: the page asks for a rebuild with an explicit POST when the note's stored start date is not today.

**Tech stack:** Flask (`api_server.py`), pytest, Playwright (`tests/e2e`), `mcp_server.py`.

Spec: `docs/superpowers/specs/2026-12-11-rolling-window-design.md`, "Shopping list — the living list".

## Global Constraints

- **Opt-in in this slice.** `/current/shopping-list` with no parameters, every weekly note, the home page's "To buy" popover, the planner's preview/confirm flow, the native app and the connector tools' defaults behave exactly as today. Defaults flip in slice 5.
- **List key.** `rolling` or an ISO week (`YYYY-Www`). `rolling` maps to `Shopping Lists/Next 7 Days.md`. A week id stays a key and never appears as visible text; the living list's label comes from `print_week.format_window_label`.
- **The living list always starts today.** `lib.today.today()` is the only clock. `/current/shopping-list?start=today` (or today's date) shows it; any other `start` is a 400; `start` with `week` is a 400.
- **Row identity is unchanged:** `shopping_note.generated_identity` (ingredient + unit bucket).
- **Tick rules** (the contract; Task 2 implements exactly these):
  1. A ticked row still needed for the same amount or less stays ticked, with no conflict.
  2. A ticked row whose needed amount grew after the tick comes back **unticked**, showing the extra amount and what was already bought. If the difference cannot be computed, it shows the full new amount with a "ticked earlier for X" note. A new need is never hidden behind an old tick.
  3. A ticked row no longer needed is removed at the next day roll (it stays, ticked, until then).
  4. A manual row stays until ticked; a ticked manual row is removed at the next day roll.
  5. Below-par staple rows (`tag: fallback`) follow `shopping_note._reconcile_fallbacks` unchanged and are exempt from rule 4.
- **The living list never produces a locked row.** It never sets the weekly note's `conflict` marker for an amount change.
- **Purchase-only.** Only `/api/shopping-list/confirm` decrements inventory, and it does not accept `rolling` in this slice.
- **Reads never write a note.** GET routes and page renders do not rebuild. A rebuild happens on an explicit POST or the existing plan-change trigger.
- **A failed build is never shown as an empty list.** `success: False` from the generator is reported as an error; it must not clear rows.
- **Reminders are out of scope** (slice 6): the living note has no Reminders button, `/send-to-reminders` rejects `rolling` with a clear 400, and nothing in `lib/apple_integration` learns the key.
- **Ticks in the living list and in weekly notes are separate.** Nothing copies between them.
- No page render may wait on an LLM. Every new route gets `@covers`; `tests/e2e/coverage_gaps.txt` may only shrink.
- Browser tests use `window_server` and `assert_same_window`; a shopping test asserts the build **succeeded and is non-empty**.
- Never touch port 5001, the live vault or the live DB. Never `pkill -f kitchenos-api`.
- Commit trailer: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Nothing is pushed.

## Facts the tasks rely on (verified at `5898f14`)

- `lib/safe_paths.py`: `parse_iso_week`, `shopping_list_path(root, week)`. `lib/note_mutation.py`: `mutate_note(path, expected_hash, transform, operation_id)`, `_known_path` accepts only `Shopping Lists/<YYYY-Www>.md`.
- `lib/shopping_note.py`: note format (`<!-- kitchenos-shopping-v3:<b64 {"rows": {id: snapshot}}> -->`, rows `- [x] text <!-- kitchenos-item:<id> -->`), `parse_document`, `read_shopping_note(week)`, `save_shopping_note(...)`, `set_completed`, `add_manual_item`, `_reconcile_fallbacks`, `generated_identity`, `_id`, `_text_identity`. `parse_document` flags a row whose visible text differs from its snapshot `text` / `text_identity`. `_render` writes only `{"rows": …}`; `save_shopping_note` rewrites manual snapshots to a fixed key set.
- No amount is stored numerically and no date is stored anywhere in a note today.
- `templates/shopping_list_template.generate_shopping_list_markdown(week, …)` writes the title, a `[[week|Meal Plan]]` line and a `kitchenos://send-to-reminders?week=` button.
- `lib/shopping_list_generator.py`: `generate_shopping_list_for_dates(dates, pantry)` → `{success, items, lines, inventory_matches, recipes, warnings, source, week_sources}` or `{success: False, error, week_sources: {}}`; each line has `item`, `needed{amount,unit}`, `to_buy`, `status`, `matched_inventory`.
- `api_server.py`: `_rebuild_shopping_list(week, use_pantry)`, `_sync_shopping_list_async(week)` (coalescing daemon thread; a `RevisionConflict` is logged and not retried), `_regen_weeks(*weeks)`, routes `/generate-shopping-list`, `/send-to-reminders`, `/current/shopping-list`, `/api/shopping-list/saved/<week>`, `…/completion`, `…/items`, `/api/shopping-list/preview`, `/api/shopping-list/confirm`; `_render_note_page`; `_window_start_or_error`.
- The page's tick script (`templates/note_view.html`) is driven by the context's `week` and the saved-payload shape. `lib/command/context.py` validates the shopping screen's `week` with `parse_iso_week`.
- `tests/e2e/conftest.py` `window_server`: today pinned to 2026-12-11; in-window ingredients kidney beans (Window Chili, Dec 12) and corn tortillas (Window Tacos, Dec 15); out-of-window parsnips and coconut milk.

---

### Task 0: Baseline

- [ ] Worktree `~/Dev/KitchenOS/.worktrees/living-list`, branch `feat/living-list`, from `c69be67`. `.venv/bin/python -m pytest -q 2>&1 | tail -3`; record in `.superpowers/sdd/progress.md`.

### Task 1: The list key

**Files:** Modify `lib/safe_paths.py`, `lib/note_mutation.py`, `lib/shopping_note.py` (only where a week is validated or turned into a path), `api_server.py` (the three `saved` routes), tests `tests/test_safe_paths.py` (or where `parse_iso_week` is tested), `tests/test_note_mutation.py`, `tests/test_native_item_ui_api.py`.

**Interfaces — Produces:**

```python
# lib/safe_paths.py
ROLLING = "rolling"
ROLLING_FILENAME = "Next 7 Days.md"

def parse_list_key(value) -> str:
    """'rolling' or a valid ISO week id, else ValueError."""

def shopping_list_path(root, key) -> Path:   # now accepts either key
```

- `note_mutation._known_path` accepts `Shopping Lists/Next 7 Days.md` and nothing else new.
- `read_shopping_note`, `set_completed` (through the completion route) and `add_manual_item` work with `rolling` when the file exists. `add_manual_item("rolling", …)` on a missing note creates it through the living save added in Task 2 — until Task 2 lands, it raises a clear error for `rolling`; Task 2 wires it.
- `GET /api/shopping-list/saved/rolling`, `POST …/saved/rolling/completion`, `POST …/saved/rolling/items` work; any other non-week string is still a 400.
- `parse_iso_week` itself is unchanged, so every other caller still rejects `rolling`.

**Steps:**
- [ ] Tests first: `parse_list_key` (rolling, a week, junk, `Rolling`, path tricks such as `../x`); the path; `_known_path` accepts the living file and still rejects a stray filename; saved GET 404 when the living note is absent, 200 with rows when present (write a small valid note in the test), completion and items on it; `parse_iso_week("rolling")` still raises.
- [ ] Implement. Run those files plus `tests/test_shopping_sync.py tests/test_api_endpoints.py tests/test_par_staples.py`.
- [ ] Commit: `feat(shopping): a list key can be an ISO week or rolling`.

### Task 2: The living merge

**Files:** Create `lib/living_list.py`, `tests/test_living_list.py`. Modify `templates/shopping_list_template.py` (a living-note header) and `lib/shopping_note.py` only to expose what the merge needs or to wire `add_manual_item` for a missing living note.

**Interfaces — Produces:**

```python
# lib/living_list.py
def save_living_note(generated_lines: list[dict], inventory_matches: list,
                     *, today: date, fallback_items: list | None) -> ShoppingDocument:
    """Rebuild Shopping Lists/Next 7 Days.md for the window starting `today`."""

def living_meta(doc: ShoppingDocument) -> dict:
    """{"window_start": "YYYY-MM-DD" | None}"""
```

**Stored state.** The metadata block gains a top-level `window_start` (ISO date of the last rebuild's window). Each generated row's snapshot gains:

- `amount`: the row's to-buy quantity at the last rebuild as `{"value": float, "unit": <the bucket's base unit>}`, or `None` when the bucket has no computable amount;
- `bought`: the quantity the user has already ticked for, same shape, or absent;
- `reopened`: `true` while the row is showing an extra amount after rule 2.

Check that `set_completed`, `add_manual_item` and `parse_document` preserve these keys and the top-level `window_start` on their own writes; where one does not, fix that writer and test it.

**The merge**, for each generated row identity, with `N` = the new to-buy amount, `S` = the prior snapshot, `done` = the prior row's tick:

| Prior state | Condition | Result |
|---|---|---|
| no prior row | — | new unticked row, text = full amount, `amount = N` |
| unticked, not reopened | — | unticked, text = full amount, `amount = N` |
| ticked | establish `B` = `S.bought` if present and not `S.reopened`, else `S.amount` | |
| ticked | `N ≤ B` (rule 1) | stays ticked, text = full new amount, `bought = B`, `amount = N`, `reopened` cleared |
| ticked | `N > B` (rule 2) | **unticked**, text = the extra (`N − B`) followed by a note naming what was already bought, `bought = B`, `amount = N`, `reopened = true` |
| ticked | amounts not computable and generated text unchanged | stays ticked |
| ticked | amounts not computable and generated text changed (rule 2 fallback) | **unticked**, text = full new amount with "ticked earlier for <old text>", `reopened = true` |
| unticked, reopened | `N ≤ S.bought` | ticked again, text = full amount, `reopened` cleared |
| unticked, reopened | `N > S.bought` | stays unticked, extra recomputed from `S.bought` |

Rows no longer generated:

| Prior state | Same day (`window_start == today`) | Day rolled |
|---|---|---|
| unticked generated row | removed | removed |
| ticked generated row (rule 3) | kept, ticked | removed |
| unticked manual row (rule 4) | kept | kept |
| ticked manual row (rule 4) | kept | removed |
| fallback-tagged row (rule 5) | `_reconcile_fallbacks` | `_reconcile_fallbacks` |

- A ticked generated row that returns after having been removed starts as a new unticked row.
- A row whose visible text was hand-edited so that the parser reports its identity changed is converted to a manual row with its tick kept (the weekly note raises instead; the living list must not get stuck).
- The extra amount and the "already bought" amount are shown in a sensible display unit using the same formatter the generator uses for a row's text; the visible text and the snapshot must agree so `parse_document` reports no issue on the note the merge just wrote. Assert that for every case.
- `generated_lines` empty with `success` true is a valid build (nothing to buy). The caller, not this function, decides what to do on `success: False`.
- The note's header: `# Shopping List - Next 7 days (<label>)`, no `[[…|Meal Plan]]` line, no Reminders button; verify bullets for inventory matches as in the weekly note.
- All of it happens inside one `mutate_note` call; on `RevisionConflict` (a tick landed mid-rebuild) retry once with a fresh read.

**Steps:**
- [ ] Tests first, one per table row above, each naming the rule it proves, plus: rule 2 then re-tick then growth again (bought becomes the re-ticked total); amount shrinks then grows back to the bought amount (stays ticked); a unit change inside one bucket (cups → tablespoons) compares correctly; a `no_amount` row; two rebuilds on the same day are idempotent (second changes nothing but leaves the file byte-identical or at least row-identical); day roll with nothing changed removes exactly the rule 3 and rule 4 rows; a fallback row ticked survives a roll; a hand-edited row becomes manual; a concurrent tick between read and write is not lost (simulate by ticking inside a patched transform, or by forcing one `RevisionConflict`); `parse_document` on every written note has no issues; `window_start` is written; the weekly `save_shopping_note` behaviour is unchanged (run its suite).
- [ ] Implement until green. Run `tests/test_living_list.py tests/test_shopping_sync.py tests/test_shopping_auto_sync.py tests/test_par_staples.py tests/test_shopping_list_template.py tests/test_note_mutation.py`.
- [ ] Commit: `feat(shopping): the living list merge and its tick rules`.

### Task 3: Building it, and when

**Files:** Modify `api_server.py` (`_rebuild_shopping_list`, `_sync_shopping_list_*`, `_regen_weeks`, `/generate-shopping-list`, `/api/shopping-list/preview`, `/api/shopping-list/confirm`, `/send-to-reminders`, `_saved_shopping_payload`), tests `tests/test_shopping_auto_sync.py`, `tests/test_api_endpoints.py`, new `tests/test_living_list_api.py`.

**Behaviour:**
- `_rebuild_shopping_list("rolling")`: pantry as today, `generate_shopping_list_for_dates(window_dates(today()), pantry)`, then `save_living_note(..., today=today(), fallback_items=par_fallback_items(pantry))`. On `success: False`: if no week in the window has any plan and the note exists, rebuild with no generated lines (the rules still apply — ticked rows wait for the roll); for any other failure return the error and write nothing.
- `POST /generate-shopping-list` and `POST /api/shopping-list/preview` accept `"week": "rolling"` (the field carries a list key). Their responses for `rolling` add `window_start` and `label`. Weekly behaviour is byte-for-byte unchanged.
- `POST /api/shopping-list/confirm` and `POST /send-to-reminders` with `rolling`: 400 with a message saying which later step adds it. They write nothing.
- The saved payload for `rolling` adds `window_start`, `label`, and `stale` (`window_start != today()`).
- Plan-change trigger: `_regen_weeks(*weeks)` also schedules a `rolling` sync when the living note **exists** and any regenerated week overlaps the current window. It never creates the note. The coalescing and never-raise guarantees hold; a held `RevisionConflict` is retried once.
- Inventory, receipts and staples changes do not trigger a rebuild today for weekly notes and do not for the living list either (unchanged scope).

**Steps:**
- [ ] Tests first, with `KITCHENOS_TODAY` pinned through `monkeypatch`: generate creates the note for a two-week mixed window and it contains only in-window ingredients; a second generate on the next pinned day rolls (rule 3/4 rows gone, `window_start` updated); a cook posted in an overlapping week triggers a rolling sync only when the note exists; a cook in a week outside the window does not; `success: False` with a generator error writes nothing; no plan in the window with an existing note keeps ticked rows; confirm and reminders reject `rolling` and leave inventory and the note untouched; saved payload fields; weekly generate/preview responses unchanged (compare to captured output).
- [ ] Implement. Run those files plus `tests/test_shopping_sync.py tests/test_par_staples.py tests/test_api_ledger.py`.
- [ ] Commit: `feat(shopping): build the living list on request and on plan changes`.

### Task 4: The page

**Files:** Modify `api_server.py` (`/current/shopping-list`, `_render_note_page` or a sibling), `templates/note_view.html`, `lib/note_view.py` if the header needs it, `lib/command/context.py`, tests `tests/test_api_endpoints.py`, `tests/test_page_chrome.py`, `tests/test_note_view.py`; create `tests/e2e/test_living_list.py`.

**Behaviour:**
- `/current/shopping-list?start=today` (or today's ISO date): renders the living note with the same chrome and tick script as a weekly note. Heading "Next 7 days", sub-label the window label. Uses `_window_start_or_error`; a `start` that is not today → 400 "the living list always starts today".
- The page carries the list key the tick script needs (`rolling`), today's date and the note's `window_start`, all rendered by the server.
- Missing note: an empty state with a "Build the list" button that POSTs `/generate-shopping-list {"week": "rolling"}` and reloads. Stale note (`window_start` is not today): the page shows the note and its script POSTs the rebuild **once**, then reloads; on failure it shows the error and leaves the stale note visible with a line saying which day it was built for. The GET itself never writes.
- A manual-add control is not added in this slice (the weekly page has none).
- Recipe links per row: show them if a dates version of `recipe_sources_for_week` is a small addition; otherwise omit them. Either way the page must not error.
- Cross links: the weekly page gains "Next 7 days" → `?start=today`; the living page gains "Whole week" → `/current/shopping-list` (this ISO week). No Reminders button on the living page.
- Command bar: the page must not 400 the command bar. Read `lib/command/context.py` and the commands that use the shopping screen's `week`; choose the smallest safe change (accept the key where a command can act on it, otherwise send a context without a week) and report what you chose.
- No week id in the page's visible text.

**Steps:**
- [ ] Route tests first: 200 with the living note; 400s; empty state; the GET leaves the file's bytes unchanged even when stale; weekly page unchanged apart from the one link.
- [ ] Browser tests in `tests/e2e/test_living_list.py` on `window_server`, `@covers("/current/shopping-list", "/generate-shopping-list", "/api/shopping-list/saved/<week>", "/api/shopping-list/saved/<week>/completion")` for whichever of those are not already claimed (check `collect_claims`; drop any from `coverage_gaps.txt` that this closes):
  1. Open `?start=today` with no note → press "Build the list" → rows include kidney beans and corn tortillas, exclude parsnips and coconut milk; map each row's ingredient to its recipe's date through `WINDOW_FACTS`, and call `assert_same_window` (`on_screen` = the window the page states, `in_data` from storage, `derived` = those dates). Assert the build response was `success: true` and the list non-empty.
  2. Tick kidney beans, reload → still ticked; the weekly note for 2026-W50 (if one exists) is unchanged.
  3. Rule 2 through the interface: with kidney beans ticked, add a second Window Chili cook inside the window through `/api/cooks`; wait for the rolling sync; reload → kidney beans is unticked and shows the extra and the already-bought amount.
  4. Stale note: rewrite the note's stored `window_start` to the day before (a test helper that edits the metadata block, since the server's clock cannot move), open the page → exactly one rebuild POST is observed, the page reloads, `window_start` is today.
- [ ] See each fail before implementing. Run `-k "living or window or dashboard or golden_flow_tail"`.
- [ ] Commit: `feat(shopping): the living list page`.

### Task 5: Connector

**Files:** Modify `mcp_server.py`, `lib/mcp_tools.py`, `tests/test_mcp_tools.py`, `tests/e2e/test_living_list.py`.

- `generate_shopping_list`, `get_shopping_list`, `preview_shopping_list`, `check_off_shopping_item`, `add_shopping_item` accept `week="rolling"` and say so in their descriptions ("the next-7-days list"). With no `week` they still use the current ISO week (the default flips in slice 5); do not compute dates in the MCP process.
- `send_to_reminders(week="rolling")` returns the API's 400 as a plain error.
- [ ] Unit tests first (mocked HTTP) for each tool with `rolling`; one browser-suite connector test on `window_server`: generate, read, check off kidney beans, read again.
- [ ] Commit: `feat(connector): shopping tools can act on the next-7-days list`.

### Task 6: Docs and trial ship check

- [ ] `docs/API.md`: the list key on each shopping route, the new response fields, the 400s. `CLAUDE.md`: one invariant bullet, "**The living shopping list.**" — key `rolling`, file `Next 7 Days.md`, built by `living_list.save_living_note` only, the five tick rules in one line each, never a locked row, GETs never rebuild, not known to Apple integration or `/confirm` yet.
- [ ] Full unit suite; `scripts/ship_check.py --dir "$TMPDIR/ship-checks-living-list"` (trial). Record results.
- [ ] Commit: `docs: the living shopping list`.

**STOP.** Report to the user: how to open it, what each tick rule does on screen, test counts, review findings, leftovers. Nothing is pushed, merged or deployed without their say-so.

## Not in this slice

- Making it the default anywhere; the home page popover; the planner's preview/confirm flow using it (slice 5).
- Reminders for the living list (slice 6); the native app.
- Rebuilding on inventory or staples changes (not done for weekly notes either).
- A manual-add control on the page.
