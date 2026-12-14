# Day Totals v2, Slice T1: the One Source and the Planner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One read-only source, `lib/day_summary.for_dates`, gives every day's calories, protein, carbs and fat against the whole-day targets (with the two flags, the rough mark, meals planned and what was not counted), served at `GET /api/day-macros` and on the week board, and the planner day row, the week note and the connector's week text print it.

**Architecture:** `lib/day_summary.py` grows `for_dates(dates, vault_path, recipes_dir)`: each ISO week the dates touch is classed by one rule (`serving_ledger.week_owner`, shared with the shopping list); ledger weeks reuse `serving_ledger.day_totals` unchanged, markdown weeks count every entry with the same label rule (`nutrition_quality.label_macros`); targets come from one reader (`macro_targets.read_targets`) with no defaults; totals are rounded once, half up. The browser prints Day records through one shared script, `static/day-macros.js`; the week note and the connector print the record's `text`.

**Tech Stack:** Python 3 / Flask (`api_server.py`), pytest, Playwright (`tests/e2e`, marker `e2e`), vanilla JS in `templates/meal_planner.html` and `static/`.

## Global Constraints

Binding project rules (verbatim):

- Targets are never invented: a key that is absent, empty, zero or not a number is None; no default numbers.
- Whole-day targets only; the `target` (share-of-day) and `short` keys of today's summary are removed with their callers.
- Labels: solid and rough count (rough marks the day rough); none is left out, named with a reason code, day marked incomplete. Do not change how a recipe gets its label.
- `protein_low`: protein target set AND breakfast, lunch and dinner all planned AND total < 0.9 × target. `calories_over`: calorie target set AND day planned AND total > 1.1 × target.
- Rounding happens once, in the source, half up, to whole numbers. No template or script rounds a macro.
- No page render may block on an LLM; the source never calls a model and never writes.
- Week id is a key, never a label. Cook cards move only through the ledger API. Shopping `items` stay purchase-only.
- New routes need `@covers` on a browser test; `coverage_gaps.txt` may only shrink.
- Never touch port 5001, the live vault or the live DB; tests work on copies. Never `pkill -f kitchenos-api`.
- Tests: `.venv/bin/python -m pytest -q` (unit), `tests/e2e -m e2e` (browser), gate `KITCHENOS_NO_LLM=1 .venv/bin/python scripts/ship_check.py`.
- Every commit message ends with the Co-Authored-By trailer above.

The trailer is exactly: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Nothing is pushed.

Slice-specific rules:

- **Requirements.** `docs/superpowers/specs/2026-12-13-day-totals-vs-targets-design-v2.md` (branch `docs/track-t-redesign`). This plan is slice **T1** only.
- **Scope.** T1 changes the planner day row, the week note (`lib/week_view.py`) and the connector's `nutrition_by_day` (week path). Plan-week, meal calendar, `/current/meal-plan`, print, shopping list, `/api/window`, `/api/nutrition`, the dashboard note and `day_macro_gap` keep their current numbers (see "Deferred to T2/T3").
- **Day record** (every task uses exactly these keys):

  ```python
  {
    "date": "2026-12-09",
    "planned": True,                    # False: nothing on this day (or the week could not be read)
    "totals": {"calories": 1901, "protein": 111, "carbs": 161, "fat": 66},  # ints; None when not planned
    "targets": {"calories": 2000, "protein": 150, "carbs": None, "fat": 70},  # whole-day; None = not set
    "flags": {"protein_low": True, "calories_over": False},
    "rough": False,                     # at least one COUNTED recipe is labelled rough
    "rough_recipes": [],                # names, first-appearance order
    "incomplete": False,                # at least one recipe left out
    "excluded": [{"recipe": "Total Batch", "reason": "servings_unknown",
                  "why": "no serving count — this is the whole batch"}],
    "meals_planned": 3,                 # of the four slots
    "meals_total": 4,
    "text": "1901 / 2000 kcal · 111 / 150 g protein · 161 g carbs · 66 / 70 g fat · protein low · no target set: carbs · 3 of 4 meals planned",
    # "error": "unreadable"            # present only when the day's week could not be read
  }
  ```

  `reason` is the first reason code from `label_macros`; `why` is `nutrition_quality.reason_text(codes)` (the one code-to-words table, `REASON_TEXT`).
- `for_dates(...)` returns `{"targets": {4 keys}, "days": {iso: Day}}` with `days` in the order given. `GET /api/day-macros` adds `"dates": [iso, ...]` (Flask sorts JSON object keys, so order travels in `dates`).
- Work in the implementation worktree only. Git commands there need to run outside the sandbox.

---

## File Structure

| File | Status | Responsibility |
|---|---|---|
| `lib/macro_targets.py` | Modify | `read_frontmatter`, `read_targets` (the one target reader, no defaults); `load_macro_targets` and `load_slot_shares` become callers of it. |
| `lib/food_log.py` | Modify | `load_targets` becomes a thin caller of `read_targets`. |
| `lib/serving_ledger.py` | Modify | `week_owner` (the one week-classing rule); `week_board` gains `day_macros`, loses `day_summary`. |
| `lib/shopping_list_generator.py` | Modify | `generate_shopping_list_for_dates` uses `week_owner` (no behaviour change). |
| `lib/day_summary.py` | Modify | The one source: `round_half_up`, `week_dates`, `flags`, `day_text`, `for_dates`, `for_week`. The share-of-day summary is deleted in Task 8. |
| `api_server.py` | Modify | `GET /api/day-macros`. |
| `static/day-macros.js` | Create | `window.KitchenDayMacros.renderDay(day)`: one browser renderer for a Day record. No arithmetic. |
| `static/day-macros.css` | Create | The look of that renderer, on any page. |
| `static/README.md` | Modify | List the two new written-here files. |
| `templates/meal_planner.html` | Modify | Day row prints `weekBoard.day_macros` through the shared renderer; refreshes after a markdown save. |
| `lib/week_view.py` | Modify | The week note's `Totals:` line is the Day's `text` (a snapshot). |
| `lib/mcp_tools.py` | Modify | `day_macros(week=None, start=None)` → `GET /api/day-macros`. |
| `mcp_server.py` | Modify | `get_meal_plan` `nutrition_by_day` from `/api/day-macros`. |
| `tests/test_macro_targets.py`, `tests/test_food_log.py` | Modify | Target reader tests. |
| `tests/test_serving_ledger.py` | Modify | `week_owner` tests. |
| `tests/test_day_summary_source.py` → `tests/test_day_summary.py` | Create, then replace | Source tests on hand-computed fixtures (renamed over the old file in Task 8). |
| `tests/test_totals_helper.py` | Create | Unit tests of the totals-rule helper. |
| `tests/test_api_day_macros.py` | Create | Endpoint and week-board unit tests. |
| `tests/test_week_view.py`, `tests/test_mcp_tools.py` | Modify | Week note and connector text. |
| `tests/test_day_totals_guards.py` | Create | No rounding outside the source; no default target in T1 modules. |
| `tests/e2e/_totals.py` | Create | `assert_same_totals`, `surface_from_records`, `parse_rendered_cells`, `read_rendered_days`, `read_day_macros`. |
| `tests/e2e/conftest.py` | Modify | `_boot_pinned` (shared boot), `totals_server` fixture and its truth data. |
| `tests/e2e/test_day_totals.py` | Create | Browser tests: endpoint, week board, planner row. |
| `tests/e2e/test_weekly_loop.py`, `tests/e2e/_golden_ui.py` | Modify | Read the new day-row markup. |
| `CLAUDE.md`, `docs/API.md` | Modify | Document the source, the endpoint, the board key. |

---

### Task 0: Branch and baseline

**Files:** none changed.

**Interfaces:** Consumes nothing. Produces the worktree `/Users/chaseeasterling/Dev/KitchenOS/.worktrees/day-totals-t1` on branch `feat/day-totals-t1`.

- [ ] Fetch: `git -C /Users/chaseeasterling/Dev/KitchenOS fetch origin`
- [ ] Create the worktree from fresh main: `git -C /Users/chaseeasterling/Dev/KitchenOS worktree add .worktrees/day-totals-t1 -b feat/day-totals-t1 origin/main`
- [ ] Bring the spec and this plan in (every commit carries the trailer, merges too): `cd /Users/chaseeasterling/Dev/KitchenOS/.worktrees/day-totals-t1 && git merge --no-ff --no-commit docs/track-t-redesign && git commit -m "Merge docs/track-t-redesign (Track T v2 spec and T1 plan)" -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"`
- [ ] If the worktree has no `.venv`: `ln -s /Users/chaseeasterling/Dev/KitchenOS/.venv .venv` (never `git add` it; every commit below adds named paths only).
- [ ] Check whether the other session moved the anchors this plan quotes: `git log --oneline 895a0ef..origin/main -- lib/day_summary.py lib/serving_ledger.py templates/meal_planner.html lib/week_view.py mcp_server.py`. If anything is listed, re-read those files before each task and apply each step to the current text (same intent, new anchors).
- [ ] Baseline: `.venv/bin/python -m pytest -q 2>&1 | tail -3` — record the pass/fail counts; every later "expected pass" means "no new failures against this baseline".

---

### Task 1: One target reader, no defaults

**Files:**
- Modify: `lib/macro_targets.py`
- Modify: `lib/food_log.py` (`load_targets`, around line 336)
- Test: `tests/test_macro_targets.py`, `tests/test_food_log.py`

**Interfaces:**
- Consumes: nothing new.
- Produces:
  ```python
  # lib/macro_targets.py
  DAILY_KEYS = ("calories", "protein", "carbs", "fat")
  def read_frontmatter(vault_path: Path) -> dict[str, str]: ...   # never raises; {} when unreadable
  def read_targets(vault_path: Path, keys: tuple[str, ...] = DAILY_KEYS) -> dict[str, int | float | None]: ...
  def load_macro_targets(vault_path: Path) -> Optional[NutritionData]: ...  # unchanged contract (0 for unset; None for no file)
  # lib/food_log.py
  def load_targets() -> dict: ...  # six keys; unset/zero/bad -> None
  ```

- [ ] **Step 1: Write the failing tests.** In `tests/test_macro_targets.py`, change the import block to:

  ```python
  from lib.macro_targets import (
      DAILY_KEYS,
      DEFAULT_SLOT_SHARES,
      load_macro_targets,
      load_slot_shares,
      read_targets,
  )
  ```

  and append:

  ```python
  class TestReadTargets:
      """The one reader. Absent, empty, zero, negative or non-numeric is None."""

      def _vault(self, tmp_path, fm):
          (tmp_path / "My Macros.md").write_text(f"---\n{fm}\n---\n# x\n")
          return tmp_path

      def _raw(self, tmp_path, text):
          (tmp_path / "My Macros.md").write_bytes(text.encode("utf-8"))
          return tmp_path

      def test_full_file(self, tmp_path):
          v = self._vault(tmp_path, "calories: 2300\nprotein: 190\ncarbs: 228\nfat: 70")
          assert read_targets(v) == {"calories": 2300, "protein": 190, "carbs": 228, "fat": 70}
          assert all(isinstance(x, int) for x in read_targets(v).values())

      def test_missing_file_is_all_none(self, tmp_path):
          assert read_targets(tmp_path) == {k: None for k in DAILY_KEYS}

      @pytest.mark.parametrize("key", DAILY_KEYS)
      def test_each_key_absent_is_none(self, tmp_path, key):
          lines = "\n".join(f"{k}: 10" for k in DAILY_KEYS if k != key)
          out = read_targets(self._vault(tmp_path, lines))
          assert out[key] is None
          assert all(out[k] == 10 for k in DAILY_KEYS if k != key)

      @pytest.mark.parametrize("raw,expected", [
          ("2200", 2200), ('"2200"', 2200), ("'2200'", 2200), ("2200 # note", 2200),
          ("2200.0", 2200), ("64.5", 64.5),
          ("", None), ('""', None), ("0", None), ("-5", None), ("true", None),
          ("nan", None), (".inf", None), ("lots", None), ("160g", None), ("2,200", None),
      ])
      def test_coercion(self, tmp_path, raw, expected):
          v = self._raw(tmp_path, f"---\ncalories: 1\nprotein: {raw}\n---\n")
          out = read_targets(v)
          assert out["protein"] == expected and type(out["protein"]) is type(expected)
          assert out["calories"] == 1

      def test_float_kept_for_extra_keys(self, tmp_path):
          v = self._vault(tmp_path, "water_oz: 64.5\nfiber: 38.0")
          assert read_targets(v, ("water_oz", "fiber")) == {"water_oz": 64.5, "fiber": 38}

      def test_one_odd_line_never_unsets_a_good_key(self, tmp_path):
          v = self._raw(tmp_path, "---\nnote: eat more: protein\ncalories: 2200\n"
                                  "- stray\n  indented: 5\nprotein: 180\n---\n")
          assert read_targets(v) == {"calories": 2200, "protein": 180, "carbs": None, "fat": None}

      @pytest.mark.parametrize("text", [
          "", "calories: 2200\n", "---\ncalories: 2200\n",        # no frontmatter / unclosed
          "---\n----\ncalories: 2200\n",                           # four dashes is not a delimiter
      ])
      def test_no_closed_frontmatter_is_all_none(self, tmp_path, text):
          assert read_targets(self._raw(tmp_path, text)) == {k: None for k in DAILY_KEYS}

      def test_crlf_and_trailing_space_on_delimiters(self, tmp_path):
          v = self._raw(tmp_path, "--- \r\ncalories: 2200\r\nprotein: 180\r\n---  \r\n# x\r\n")
          assert read_targets(v)["calories"] == 2200 and read_targets(v)["protein"] == 180

      def test_unreadable_file_never_raises(self, tmp_path):
          (tmp_path / "My Macros.md").write_bytes(b"\xff\xfe---\n\x00")
          assert read_targets(tmp_path) == {k: None for k in DAILY_KEYS}

      def test_load_macro_targets_keeps_its_contract(self, tmp_path):
          # Its callers (print, dashboard, suggester) still do arithmetic on it:
          # an unset or unreadable key stays 0 there until T2/T3 move them.
          t = load_macro_targets(self._vault(tmp_path, "calories: 2000\nprotein: lots"))
          assert t.calories == 2000 and t.protein == 0 and t.carbs == 0

      def test_slot_shares_use_the_same_reader(self, tmp_path):
          v = self._raw(tmp_path, "--- \nnote: a: b\nshare_breakfast: 0.4 # big\n"
                                  "share_lunch: \"0.2\"\nshare_dinner: 0.3\nshare_snack: 0.1\n---\n")
          assert load_slot_shares(v).shares == {
              "breakfast": 0.4, "lunch": 0.2, "snack": 0.1, "dinner": 0.3}
  ```

  In `tests/test_food_log.py`, inside `class TestTargets`, after `test_missing_keys_are_none_not_zero`, add:

  ```python
      def test_zero_and_bad_values_are_none(self, vault):
          (vault / "My Macros.md").write_text(
              "---\ncalories: 0\nprotein: lots\nfat: -3\nwater_oz: 64.5\n---\n")
          assert fl.load_targets() == {"calories": None, "protein": None, "carbs": None,
                                       "fat": None, "fiber": None, "water_oz": 64.5}
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_macro_targets.py tests/test_food_log.py` — expected: `ImportError: cannot import name 'DAILY_KEYS'` (collection error), and after that `test_zero_and_bad_values_are_none` fails (`calories` is `0`).

- [ ] **Step 3: Implement.** Replace `lib/macro_targets.py` with:

  ```python
  """My Macros.md: the user's daily targets and how a day splits across slots.

  ``read_targets`` is the one reader. A target that is absent, empty, zero,
  negative or not a plain number is None: an unreadable number is "not set",
  never guessed, and there are no default targets anywhere.
  """

  from __future__ import annotations

  import math
  import re
  from pathlib import Path
  from typing import NamedTuple, Optional

  from lib.nutrition import NutritionData
  from lib.serving_ledger import MEALS

  #: How a day's target splits across the four slots when My Macros.md is silent.
  #: Used only by the planner's meal editor (a plate against its slot's share).
  DEFAULT_SLOT_SHARES = {
      "breakfast": 0.25,
      "lunch": 0.30,
      "dinner": 0.35,
      "snack": 0.10,
  }

  #: Tolerance on "the four shares sum to 1.0" before we rescale them.
  SHARE_SUM_TOLERANCE = 0.01

  #: The four macros every daily target covers.
  DAILY_KEYS = ("calories", "protein", "carbs", "fat")

  _DELIM = re.compile(r"^---[ \t]*$")
  _KEY_LINE = re.compile(r"^(\w+):[ \t]*(.*)$")
  _QUOTED = re.compile(r"""^(["'])(.*?)\1[ \t]*(?:#.*)?$""")
  _COMMENT = re.compile(r"[ \t]+#.*$")
  _NUMBER = re.compile(r"^(?:\d+\.?\d*|\.\d+)$")


  def read_frontmatter(vault_path: Path) -> dict[str, str]:
      """The top-level ``key: value`` lines of My Macros.md's frontmatter, as strings.

      The note is hand-edited, so this is a tolerant per-line scan, not a YAML
      load: one odd line never costs a good key. The frontmatter is the span
      between a first line and the next line that are each exactly ``---``
      (trailing spaces/tabs allowed). Indented lines, comments and lines that are
      not ``key: value`` are skipped; inline ``# comments`` and one pair of
      surrounding quotes are removed; a repeated key keeps its last value.
      Missing, unreadable or frontmatter-less file: {}. Never raises.
      """
      try:
          text = (Path(vault_path) / "My Macros.md").read_text(encoding="utf-8")
          lines = text.lstrip("﻿").splitlines()
          if not lines or not _DELIM.match(lines[0]):
              return {}
          end = next((i for i in range(1, len(lines)) if _DELIM.match(lines[i])), None)
          if end is None:
              return {}
          out: dict[str, str] = {}
          for line in lines[1:end]:
              m = _KEY_LINE.match(line)
              if not m:
                  continue
              raw = m.group(2).strip()
              q = _QUOTED.match(raw)
              out[m.group(1)] = q.group(2).strip() if q else _COMMENT.sub("", raw).strip()
          return out
      except Exception:
          return {}


  def _target_value(raw: str | None) -> int | float | None:
      """A positive plain decimal ("2200", "64.5", "2200.0"); anything else is None."""
      if raw is None or not _NUMBER.match(raw):
          return None
      value = float(raw)
      if not math.isfinite(value) or value <= 0:
          return None
      return int(value) if value == int(value) else value


  def read_targets(vault_path: Path,
                   keys: tuple[str, ...] = DAILY_KEYS) -> dict[str, int | float | None]:
      """The one reader for My Macros.md. Each key is read on its own; a key that
      is absent, empty, zero, negative or not a plain number (``160g``,
      ``2,200``, ``true``) is None. Never raises."""
      fm = read_frontmatter(vault_path)
      return {k: _target_value(fm.get(k)) for k in keys}


  def load_macro_targets(vault_path: Path) -> Optional[NutritionData]:
      """Daily targets as ``NutritionData``, or None when My Macros.md does not exist.

      A thin caller of :func:`read_targets`. It still reports an unset key as 0
      because its callers (print_week, nutrition_dashboard, cook_now,
      /api/suggest-meal, /api/macro-targets) do arithmetic on it; that zero goes
      when those callers move to lib/day_summary in Track T slices T2/T3. New
      code reads :func:`read_targets`.
      """
      if not (Path(vault_path) / "My Macros.md").exists():
          return None
      t = read_targets(vault_path)
      return NutritionData(**{k: int(t[k] or 0) for k in DAILY_KEYS})


  class SlotShares(NamedTuple):
      """A day's target split across the four meal slots.

      ``normalized`` is True when the file's own numbers didn't sum to 1.0 and were
      rescaled — surfaced to the UI so it can say so out loud rather than quietly
      reinterpreting what the user wrote.
      """
      shares: dict[str, float]
      normalized: bool


  def load_slot_shares(vault_path: Path) -> SlotShares:
      """Load per-slot target shares from My Macros.md.

      Read from four *flat* keys — ``share_breakfast``, ``share_lunch``,
      ``share_dinner``, ``share_snack`` — through :func:`read_frontmatter`, which
      only takes top-level (unindented) lines, so a nested block's children are
      ignored. Only the planner's meal editor uses these; a day's totals are
      compared to the whole-day target.

      Missing file, missing keys and unparseable values all fall back to
      :data:`DEFAULT_SLOT_SHARES` per slot. When the four don't sum to 1.0 within
      :data:`SHARE_SUM_TOLERANCE` they are rescaled proportionally and
      ``normalized`` is True.
      """
      frontmatter = read_frontmatter(vault_path)

      shares: dict[str, float] = {}
      for slot in MEALS:
          raw = frontmatter.get(f"share_{slot}")
          try:
              value = float(raw)
          except (TypeError, ValueError):
              value = DEFAULT_SLOT_SHARES[slot]
          if value <= 0:
              value = DEFAULT_SLOT_SHARES[slot]
          shares[slot] = value

      total = sum(shares.values())
      if abs(total - 1.0) > SHARE_SUM_TOLERANCE:
          shares = {slot: value / total for slot, value in shares.items()}
          return SlotShares(shares=shares, normalized=True)

      return SlotShares(shares=shares, normalized=False)
  ```

  In `lib/food_log.py`, replace the body of `load_targets` (the whole function under `# ----- targets -----`) with:

  ```python
  def load_targets() -> dict:
      """Daily targets from ``My Macros.md`` (calories/protein/carbs/fat/fiber/water_oz).

      Read by ``macro_targets.read_targets``, the one reader: a key that is absent,
      empty, zero or not a number is None, never a default.
      """
      from lib.macro_targets import read_targets
      return read_targets(paths.vault_root(),
                          ("calories", "protein", "carbs", "fat", "fiber", "water_oz"))
  ```

- [ ] **Step 4: Run and see them pass.** `.venv/bin/python -m pytest -q tests/test_macro_targets.py tests/test_food_log.py tests/test_cook_now.py tests/test_nutrition_dashboard.py tests/test_print_week.py` — expected: all pass (the last three only prove the `load_macro_targets` callers are undisturbed; skip any of those files that does not exist).

- [ ] **Step 5: Commit.**

  ```bash
  git add lib/macro_targets.py lib/food_log.py tests/test_macro_targets.py tests/test_food_log.py
  git commit -m "feat(targets): one reader for My Macros.md, no invented targets" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 2: One rule for who owns a week

**Files:**
- Modify: `lib/serving_ledger.py` (new function after `placements_for_week`, around line 812)
- Modify: `lib/shopping_list_generator.py` (`generate_shopping_list_for_dates`, the `for week in weeks:` loop around line 612)
- Test: `tests/test_serving_ledger.py`

**Interfaces:**
- Consumes: `serving_ledger.cooks_for_week(week)`, `serving_ledger.placements_for_week(week)`, `paths.meal_plans_dir()`.
- Produces:
  ```python
  def week_owner(week: str, plans_dir: Path | None = None) -> Optional[str]:
      """"ledger" | "links" | None"""
  ```

- [ ] **Step 1: Write the failing tests.** Append to `tests/test_serving_ledger.py`:

  ```python
  # --- week_owner: the one classing rule (shopping list and day totals) ------

  def test_week_owner_is_links_then_ledger_then_none(tmp_db, tmp_vault):
      plans = tmp_vault / "Meal Plans"
      plans.mkdir(parents=True)
      assert sl.week_owner("2026-W50") is None                       # nothing planned
      (plans / "2026-W50.md").write_text("## Monday (Dec 7)\n### Dinner\n[[Chili]]\n")
      assert sl.week_owner("2026-W50") == "links"                    # hand-written plan
      sl.create_cook(recipe="Chili", week="2026-W50", servings_produced=2.0,
                     date="2026-12-07", meal="dinner")
      assert sl.week_owner("2026-W50") == "ledger"                   # file is now a mirror


  def test_week_owner_counts_a_leftover_from_another_week(tmp_db, tmp_vault):
      cook = sl.create_cook(recipe="Chili", week="2026-W49", servings_produced=4.0,
                            date="2026-12-06", meal="dinner")
      sl.add_placement(cook["id"], "slot", 1.0, date="2026-12-08", meal="lunch")
      assert sl.week_owner("2026-W50") == "ledger"


  def test_week_owner_takes_a_plans_dir(tmp_db, tmp_path):
      (tmp_path / "2026-W50.md").write_text("x")
      assert sl.week_owner("2026-W50", tmp_path) == "links"
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_serving_ledger.py -k week_owner` — expected: `AttributeError: module 'lib.serving_ledger' has no attribute 'week_owner'`.

- [ ] **Step 3: Implement.** In `lib/serving_ledger.py`, directly after the end of `placements_for_week` (before `def planned_meals_for_week`), add:

  ```python
  def week_owner(week: str, plans_dir=None) -> Optional[str]:
      """Who owns an ISO week's plan: ``"ledger"``, ``"links"`` (markdown) or ``None``.

      The one classing rule (the shopping list and ``lib/day_summary`` both call
      it). A week with any ledger cook or slot placement is ledger-owned, and its
      markdown file, if any, is only a mirror that is never read as a plan. Any
      other week is markdown-owned when its plan file exists, and ``None``
      (nothing planned) when it does not. ``plans_dir`` defaults to the vault's
      ``Meal Plans``, resolved per call so a vault override is honoured.
      """
      if cooks_for_week(week) or placements_for_week(week):
          return "ledger"
      if plans_dir is None:
          from lib import paths
          plans_dir = paths.meal_plans_dir()
      return "links" if (plans_dir / f"{week}.md").exists() else None
  ```

  In `lib/shopping_list_generator.py`, inside `generate_shopping_list_for_dates`, replace:

  ```python
      for week in weeks:
          cooks = serving_ledger.cooks_for_week(week)
          if cooks or serving_ledger.placements_for_week(week):
              week_sources[week] = "ledger"
              for c in cooks:
  ```

  with:

  ```python
      for week in weeks:
          owner = serving_ledger.week_owner(week)
          if owner is None:
              continue  # no plan for this week: it contributes nothing
          week_sources[week] = owner
          if owner == "ledger":
              for c in serving_ledger.cooks_for_week(week):
  ```

  and replace (a few lines below, after the comment about `parse_week_string`):

  ```python
          path = paths.meal_plans_dir() / f"{week}.md"
          if not path.exists():
              continue  # no plan for this week: it contributes nothing
          week_sources[week] = "links"
          year, num = int(week[:4]), int(week.split("-W")[1])
  ```

  with:

  ```python
          path = paths.meal_plans_dir() / f"{week}.md"
          year, num = int(week[:4]), int(week.split("-W")[1])
  ```

  (The body of the ledger branch — `if _cook_counts_for_dates(c, wanted): ...` and its `continue` — is unchanged.)

- [ ] **Step 4: Run and see them pass.** `.venv/bin/python -m pytest -q tests/test_serving_ledger.py tests/test_shopping_list_generator.py tests/test_living_list.py tests/test_living_list_api.py` — expected: all pass.

- [ ] **Step 5: Commit.**

  ```bash
  git add lib/serving_ledger.py lib/shopping_list_generator.py tests/test_serving_ledger.py
  git commit -m "refactor(ledger): one week_owner rule, shared by the shopping list" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 3: The one source — `for_dates`

**Files:**
- Modify: `lib/day_summary.py` (new imports at the top; new section appended; the old share-of-day code stays until Task 8)
- Test: `tests/test_day_summary_source.py` (create)

**Interfaces:**
- Consumes: `macro_targets.read_targets(vault) -> {4 keys}`; `serving_ledger.week_owner(week, plans_dir)`; `serving_ledger.day_totals(week, recipes_dir) -> {iso: {calories, protein, carbs, fat (floats), excluded: [names], rough: [{recipe, reason}], slots: [...]}}`; `serving_ledger.recipe_macros(name, recipes_dir) -> dict | None`; `nutrition_quality.label_macros(macros) -> (label, codes)`; `nutrition_quality.reason_text(codes) -> str`; `meal_plan_parser.parse_meal_plan(text, year, week, all_entries=True)`, `flatten_to_recipes(entries, meals_dir=...)`.
- Produces (in `lib/day_summary.py`):
  ```python
  MACROS = ("calories", "protein", "carbs", "fat")
  MAIN_MEALS = ("breakfast", "lunch", "dinner")
  PROTEIN_LOW_RATIO = 0.9
  CALORIES_OVER_RATIO = 1.1
  UNITS = {"calories": "kcal", "protein": "g protein", "carbs": "g carbs", "fat": "g fat"}
  def round_half_up(value: float) -> int: ...
  def week_dates(week: str) -> list[date]: ...           # ValueError on a bad week id
  def flags(totals: dict | None, targets: dict, slots) -> dict: ...
  def day_text(day: dict) -> str: ...
  def for_dates(dates: list[date], vault_path: Path, recipes_dir: Path) -> dict: ...
  ```
  `for_dates` returns `{"targets": {...}, "days": {iso: Day}}` — the Day shape in Global Constraints.

- [ ] **Step 1: Write the failing tests.** Create `tests/test_day_summary_source.py`:

  ```python
  """The one source for a day's macros (lib/day_summary.for_dates), on hand-computed fixtures.

  Fixture recipes (per serving; coverage 0.95 and servings 2 unless stated):
      Beef Bowl     cal 600  p 40  c 50  f 20
      Oatmeal       cal 301  p 21  c 31  f 11   (odd, so half a serving ends in .5)
      Chicken Rice  cal 450  p 30  c 40  f 15
      Stew          cal 500  p 30  c 50  f 15   coverage 0.5  -> rough (counted)
      Batch         cal 500  p 30  c 50  f 15   no servings   -> none  (not counted)
  2026-W50 is Mon Dec 7 .. Sun Dec 13 (ledger-owned below);
  2026-W51 is Mon Dec 14 .. Sun Dec 20 (markdown-owned below).
  """
  import logging
  import os
  from datetime import date, timedelta

  import pytest

  from lib import day_summary as ds
  from lib import serving_ledger as sl

  W50, W51 = "2026-W50", "2026-W51"
  NO_TARGETS = {"calories": None, "protein": None, "carbs": None, "fat": None}
  NO_FLAGS = {"protein_low": False, "calories_over": False}
  BATCH_WHY = "no serving count — this is the whole batch"


  def _recipe(recipes, name, *, cal=600, protein=40, carbs=50, fat=20,
              coverage=0.95, servings=2):
      lines = ["---", f'title: "{name}"']
      if cal is not None:
          lines += [f"nutrition_calories: {cal}", f"nutrition_protein: {protein}",
                    f"nutrition_carbs: {carbs}", f"nutrition_fat: {fat}"]
      if coverage is not None:
          lines.append(f"nutrition_coverage: {coverage}")
      if servings is not None:
          lines.append(f"servings: {servings}")
      lines += ["---", "", f"# {name}", ""]
      (recipes / f"{name}.md").write_text("\n".join(lines))


  @pytest.fixture
  def vault(tmp_vault, tmp_db):
      recipes = tmp_vault / "Recipes"
      for folder in ("Recipes", "Meal Plans", "Meals"):
          (tmp_vault / folder).mkdir()
      _recipe(recipes, "Beef Bowl", cal=600, protein=40, carbs=50, fat=20)
      _recipe(recipes, "Oatmeal", cal=301, protein=21, carbs=31, fat=11)
      _recipe(recipes, "Chicken Rice", cal=450, protein=30, carbs=40, fat=15)
      _recipe(recipes, "Stew", cal=500, protein=30, carbs=50, fat=15, coverage=0.5)
      _recipe(recipes, "Batch", cal=500, protein=30, carbs=50, fat=15, servings=None)
      return tmp_vault


  def _targets(vault, **kw):
      body = "".join(f"{k}: {v}\n" for k, v in kw.items())
      (vault / "My Macros.md").write_text(f"---\n{body}---\n\n# My Macros\n")


  def _plan(vault, week, text):
      (vault / "Meal Plans" / f"{week}.md").write_text(text)


  def _monday(**slots):
      """A W51 plan with only Monday Dec 14 filled: slot name -> markdown lines."""
      body = "## Monday (Dec 14)\n"
      for slot, content in slots.items():
          body += f"### {slot}\n{content}\n"
      return body


  def _run(vault, dates):
      return ds.for_dates(dates, vault, vault / "Recipes")


  def _one(vault, iso):
      return _run(vault, [d(iso)])["days"][iso]


  def _totals(day):
      t = day["totals"]
      return (t["calories"], t["protein"], t["carbs"], t["fat"])


  def d(s):
      return date.fromisoformat(s)


  def _ledger_week(vault):
      sl.create_cook(recipe="Beef Bowl", week=W50, servings_produced=4.0,
                     date="2026-12-07", meal="dinner")           # id 1, Mon dinner x1
      sl.create_cook(recipe="Oatmeal", week=W50, servings_produced=2.0,
                     date="2026-12-07", meal="breakfast")         # id 2, Mon breakfast x1
      sl.add_placement(1, "slot", 2.0, date="2026-12-09", meal="lunch")   # leftover, Wed x2
      sl.add_placement(2, "slot", 0.5, date="2026-12-08", meal="snack")   # Tue x0.5


  _MD_WEEK = (
      "## Monday (Dec 14)\n\n### breakfast\n[[Oatmeal]]\n[[Chicken Rice]]\n\n"
      "## Tuesday (Dec 15)\n\n### dinner\n[[Beef Bowl]] x2\n\n"
      "## Wednesday (Dec 16)\n\n### dinner\n[[Meal: Plate]] x2\n\n")


  def _markdown_week(vault):
      (vault / "Meals" / "Plate.meal.md").write_text(
          "---\ntype: meal\nname: Plate\nslot: dinner\nsub_recipes:\n"
          '  - recipe: "Beef Bowl"\n    servings: 1\n'
          '  - recipe: "Chicken Rice"\n    servings: 1.5\n---\n')
      _plan(vault, W51, _MD_WEEK)


  class TestRounding:
      @pytest.mark.parametrize("v,want", [(0.5, 1), (1.5, 2), (2.5, 3), (10.5, 11),
                                          (10.49, 10), (0.0, 0), (150.5, 151),
                                          (72.5, 73), (0.49999999, 0)])
      def test_half_up(self, v, want):
          assert ds.round_half_up(v) == want

      def test_float_noise_does_not_push_an_exact_half_down(self):
          assert 0.7 * 45 != 31.5                 # 31.499999999999996 as a float
          assert ds.round_half_up(0.7 * 45) == 32

      def test_negative_zero_is_zero(self):
          assert str(ds.round_half_up(-0.0)) == "0"

      def test_not_finite_raises(self):
          with pytest.raises(ValueError):
              ds.round_half_up(float("inf"))


  class TestWeekDates:
      def test_monday_first(self):
          assert ds.week_dates("2026-W50") == [d("2026-12-07") + timedelta(days=i) for i in range(7)]

      @pytest.mark.parametrize("bad", ["", "2026W50", "2026-W99", "2026-W00", "26-W50", None])
      def test_bad_week_is_value_error(self, bad):
          with pytest.raises(ValueError):
              ds.week_dates(bad)


  class TestLedgerWeek:
      def test_two_cooks_a_leftover_and_half_a_serving(self, vault):
          days = _run(vault, [d("2026-12-07"), d("2026-12-08"), d("2026-12-09")])["days"]
          assert all(day["planned"] is False for day in days.values())   # nothing placed yet
          _ledger_week(vault)
          days = _run(vault, [d("2026-12-07"), d("2026-12-08"), d("2026-12-09")])["days"]
          # Mon: Beef Bowl x1 + Oatmeal x1 = 901 / 61 / 81 / 31, breakfast + dinner
          assert _totals(days["2026-12-07"]) == (901, 61, 81, 31)
          assert days["2026-12-07"]["meals_planned"] == 2
          # Tue: Oatmeal x0.5 = 150.5 / 10.5 / 15.5 / 5.5 -> halves go up
          assert _totals(days["2026-12-08"]) == (151, 11, 16, 6)
          # Wed: leftover Beef Bowl x2 = 1200 / 80 / 100 / 40
          assert _totals(days["2026-12-09"]) == (1200, 80, 100, 40)
          for day in days.values():
              assert day["planned"] and not day["incomplete"] and not day["rough"]

      def test_a_mirror_markdown_file_is_never_read(self, vault):
          _ledger_week(vault)
          _plan(vault, W50, "## Monday (Dec 7)\n\n### dinner\n[[Chicken Rice]] x5\n\n")
          assert _totals(_one(vault, "2026-12-07")) == (901, 61, 81, 31)

      def test_labels_on_a_ledger_day(self, vault):
          sl.create_cook(recipe="Stew", week=W50, servings_produced=2.0,
                         date="2026-12-07", meal="lunch")
          sl.create_cook(recipe="Batch", week=W50, servings_produced=2.0,
                         date="2026-12-07", meal="dinner")
          day = _one(vault, "2026-12-07")
          assert _totals(day) == (500, 30, 50, 15)                 # Stew counted, Batch not
          assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
          assert day["incomplete"] is True
          assert day["excluded"] == [{"recipe": "Batch", "reason": "servings_unknown",
                                      "why": BATCH_WHY}]
          assert day["meals_planned"] == 2                         # an uncounted meal is planned


  class TestMarkdownWeek:
      def test_two_entries_xn_and_a_bundle(self, vault):
          _markdown_week(vault)
          days = _run(vault, [d("2026-12-14"), d("2026-12-15"), d("2026-12-16")])["days"]
          # Mon: two entries in one slot, Oatmeal + Chicken Rice = 751 / 51 / 71 / 26
          assert _totals(days["2026-12-14"]) == (751, 51, 71, 26)
          assert days["2026-12-14"]["meals_planned"] == 1
          # Tue: Beef Bowl x2 = 1200 / 80 / 100 / 40
          assert _totals(days["2026-12-15"]) == (1200, 80, 100, 40)
          # Wed: Plate x2 = Beef Bowl x2 + Chicken Rice x3 = 2550 / 170 / 220 / 85
          assert _totals(days["2026-12-16"]) == (2550, 170, 220, 85)

      def test_rounds_once_at_the_end_not_per_entry(self, vault):
          _plan(vault, W51, _monday(breakfast="[[Oatmeal]] x0.5\n[[Oatmeal]] x0.5\n[[Oatmeal]] x0.5"))
          # 1.5 servings: 451.5 / 31.5 / 46.5 / 16.5 -> 452 / 32 / 47 / 17
          # (rounding each half serving first would give 151 x 3 = 453 calories)
          assert _totals(_one(vault, "2026-12-14")) == (452, 32, 47, 17)

      def test_each_label(self, vault):
          _plan(vault, W51, _monday(breakfast="[[Oatmeal]]", lunch="[[Stew]]",
                                    dinner="[[Batch]]\n[[Ghost]]\n[[Batch]]"))
          day = _one(vault, "2026-12-14")
          assert _totals(day) == (801, 51, 81, 26)                 # Oatmeal (solid) + Stew (rough)
          assert day["rough"] is True and day["rough_recipes"] == ["Stew"]
          assert day["incomplete"] is True
          assert day["excluded"] == [
              {"recipe": "Batch", "reason": "servings_unknown", "why": BATCH_WHY},
              {"recipe": "Ghost", "reason": "missing", "why": "recipe not found"}]
          assert day["meals_planned"] == 3

      def test_a_day_with_only_an_uncounted_recipe_is_planned(self, vault):
          _plan(vault, W51, _monday(lunch="[[Batch]]"))
          day = _one(vault, "2026-12-14")
          assert day["planned"] is True and day["incomplete"] is True
          assert day["totals"] == {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}

      def test_bundle_equals_the_plate_card_times_its_servings(self, vault):
          from lib import meal_loader, meal_nutrition
          _recipe(vault / "Recipes", "Trio Base", cal=300, protein=5, carbs=40, fat=10)
          (vault / "Meals" / "Trio.meal.md").write_text(
              "---\ntype: meal\nname: Trio\nslot: dinner\nsub_recipes:\n"
              '  - recipe: "Trio Base"\n    servings: 3\n---\n')
          _plan(vault, W51, _monday(dinner="[[Meal: Trio]] x0.7"))
          card = meal_nutrition.meal_nutrition(
              meal_loader.load_meal("Trio", vault / "Meals"), vault / "Recipes")
          want = {k: ds.round_half_up(card[k] * 0.7) for k in ds.MACROS}
          assert want["protein"] == 11                              # 5 x 3 x 0.7 = 10.5
          assert _one(vault, "2026-12-14")["totals"] == want


  class TestAnyDates:
      def test_a_window_across_a_ledger_and_a_markdown_week(self, vault):
          _ledger_week(vault)
          _markdown_week(vault)
          dates = [d("2026-12-09") + timedelta(days=i) for i in range(7)]   # Wed 9 .. Tue 15
          out = _run(vault, dates)
          assert list(out["days"]) == [x.isoformat() for x in dates]
          assert [day["planned"] for day in out["days"].values()] == [
              True, False, False, False, False, True, True]
          assert _totals(out["days"]["2026-12-09"]) == (1200, 80, 100, 40)   # ledger
          assert _totals(out["days"]["2026-12-14"]) == (751, 51, 71, 26)     # markdown

      def test_a_day_alone_or_in_a_week_is_the_same_day(self, vault):
          _markdown_week(vault)
          _targets(vault, calories=2200, protein=160)
          one = _one(vault, "2026-12-16")
          week = _run(vault, ds.week_dates(W51))["days"]["2026-12-16"]
          assert one == week

      def test_the_order_given_is_kept(self, vault):
          assert list(_run(vault, [d("2026-12-16"), d("2026-12-14")])["days"]) == [
              "2026-12-16", "2026-12-14"]

      def test_an_unplanned_day_and_a_week_with_no_plan(self, vault):
          _markdown_week(vault)
          for iso in ("2026-12-17", "2026-12-28"):                  # empty day; W53 has no file
              day = _one(vault, iso)
              assert day["planned"] is False and day["totals"] is None
              assert day["flags"] == NO_FLAGS and day["excluded"] == []
              assert day["meals_planned"] == 0 and day["meals_total"] == 4
              assert day["text"] == "" and "error" not in day


  class TestTargets:
      def test_all_set(self, vault):
          _targets(vault, calories=2200, protein=160, carbs=210, fat=70)
          out = _run(vault, [d("2026-12-14")])
          want = {"calories": 2200, "protein": 160, "carbs": 210, "fat": 70}
          assert out["targets"] == want and out["days"]["2026-12-14"]["targets"] == want

      def test_no_file_is_all_none_never_a_default(self, vault):
          assert _run(vault, [d("2026-12-14")])["targets"] == NO_TARGETS

      @pytest.mark.parametrize("unset", ["calories", "protein", "carbs", "fat"])
      def test_each_unset_key_is_none(self, vault, unset):
          full = {"calories": 2200, "protein": 160, "carbs": 210, "fat": 70}
          full.pop(unset)
          _targets(vault, **full)
          got = _run(vault, [d("2026-12-14")])["targets"]
          assert got[unset] is None
          assert all(v is not None for k, v in got.items() if k != unset)


  class TestFlags:
      FULL_DAY = dict(breakfast="[[Pro]]", lunch="[[Pro]]", dinner="[[Pro]]")

      @pytest.fixture(autouse=True)
      def _pro(self, vault):
          _recipe(vault / "Recipes", "Pro", cal=300, protein=30, carbs=10, fat=10)
          _recipe(vault / "Recipes", "Big", cal=1100, protein=50, carbs=100, fat=40)

      @pytest.mark.parametrize("target,low", [(101, True), (100, False), (99, False)])
      def test_protein_low_boundary_on_a_full_day(self, vault, target, low):
          _targets(vault, protein=target)
          _plan(vault, W51, _monday(**self.FULL_DAY))
          day = _one(vault, "2026-12-14")
          # 90 g: 90/101 = 89.1% low; 90/100 = 90% exactly is not (strictly below); 90/99 not
          assert day["totals"]["protein"] == 90 and day["flags"]["protein_low"] is low

      @pytest.mark.parametrize("slots", [
          dict(dinner="[[Pro]] x3"),                               # dinner only
          dict(breakfast="[[Pro]]", dinner="[[Pro]] x2"),          # no lunch
          dict(breakfast="[[Pro]]", lunch="[[Pro]]", snack="[[Pro]]"),  # no dinner
      ])
      def test_protein_low_is_withheld_unless_breakfast_lunch_and_dinner_are_planned(self, vault, slots):
          _targets(vault, protein=200)
          _plan(vault, W51, _monday(**slots))
          day = _one(vault, "2026-12-14")
          assert day["totals"]["protein"] == 90                    # far under 0.9 x 200 = 180
          assert day["flags"]["protein_low"] is False

      @pytest.mark.parametrize("target,over", [(999, True), (1000, False), (1001, False)])
      def test_calories_over_boundary_on_any_planned_day(self, vault, target, over):
          _targets(vault, calories=target)
          _plan(vault, W51, _monday(dinner="[[Big]]"))
          day = _one(vault, "2026-12-14")
          # 1100: 1100/999 = 110.1% over; 1100/1000 = 110% exactly is not; 1100/1001 not
          assert day["totals"]["calories"] == 1100 and day["flags"]["calories_over"] is over

      def test_no_target_means_no_flag(self, vault):
          _plan(vault, W51, _monday(breakfast="[[Pro]]", lunch="[[Pro]]", dinner="[[Big]]"))
          assert _one(vault, "2026-12-14")["flags"] == NO_FLAGS

      def test_an_unplanned_day_has_no_flags(self, vault):
          _targets(vault, calories=2200, protein=160)
          assert _one(vault, "2026-12-14")["flags"] == NO_FLAGS

      def test_an_incomplete_day_still_gets_flags(self, vault):
          _targets(vault, protein=100)
          _plan(vault, W51, _monday(breakfast="[[Batch]]", lunch="[[Batch]]", dinner="[[Batch]]"))
          day = _one(vault, "2026-12-14")
          assert day["incomplete"] is True and day["flags"]["protein_low"] is True

      @pytest.mark.parametrize("servings,shown,low", [("1.59", 144, False), ("1.585", 143, True)])
      def test_flags_follow_the_rounded_number_shown(self, vault, servings, shown, low):
          _recipe(vault / "Recipes", "Pro40", cal=800, protein=40, carbs=50, fat=20)
          _targets(vault, protein=160)
          _plan(vault, W51, _monday(breakfast="[[Pro40]]", lunch="[[Pro40]]",
                                    dinner=f"[[Pro40]] x{servings}"))
          day = _one(vault, "2026-12-14")
          # 80 + 63.6 = 143.6 shows 144 (not below 144); 80 + 63.4 = 143.4 shows 143 (below)
          assert day["totals"]["protein"] == shown and day["flags"]["protein_low"] is low


  class TestMealsPlannedAndText:
      def test_text_against_targets(self, vault):
          _ledger_week(vault)
          _targets(vault, calories=2200, protein=160)
          assert _one(vault, "2026-12-07")["text"] == (
              "901 / 2200 kcal · 61 / 160 g protein · 81 g carbs · 31 g fat"
              " · no target set: carbs, fat · 2 of 4 meals planned")

      def test_text_names_rough_and_uncounted_recipes_and_the_flags(self, vault):
          _targets(vault, calories=400, protein=150, carbs=40, fat=10)
          _plan(vault, W51, _monday(lunch="[[Stew]]", dinner="[[Batch]]"))
          assert _one(vault, "2026-12-14")["text"] == (
              "~500 / 400 kcal · 30 / 150 g protein · 50 / 40 g carbs · 15 / 10 g fat"
              " · calories over · 2 of 4 meals planned · rough: Stew"
              f" · not counted: Batch ({BATCH_WHY})")

      def test_four_meals_planned_says_nothing_about_meals(self, vault):
          _plan(vault, W51, _monday(breakfast="[[Oatmeal]]", lunch="[[Oatmeal]]",
                                    snack="[[Oatmeal]]", dinner="[[Oatmeal]]"))
          day = _one(vault, "2026-12-14")
          assert day["meals_planned"] == 4 and "meals planned" not in day["text"]


  class TestRobustness:
      def test_an_unreadable_week_marks_its_days_and_the_other_week_is_fine(self, vault, caplog):
          _ledger_week(vault)
          (vault / "Meal Plans" / f"{W51}.md").write_bytes(b"\xff\xfe\x00 not utf-8 \x80\x81")
          with caplog.at_level(logging.WARNING):
              out = _run(vault, [d("2026-12-09"), d("2026-12-14"), d("2026-12-15")])
          for iso in ("2026-12-14", "2026-12-15"):
              day = out["days"][iso]
              assert day["planned"] is False and day["error"] == "unreadable"
              assert day["text"] == "couldn't read this day's plan"
          wed = out["days"]["2026-12-09"]
          assert "error" not in wed and _totals(wed) == (1200, 80, 100, 40)
          assert any(r.exc_info for r in caplog.records), "the failure is logged with its traceback"

      def test_a_non_finite_sum_is_unreadable_not_a_raise(self, vault):
          _plan(vault, W51, _monday(breakfast="[[Oatmeal]] x" + "9" * 400))
          assert _one(vault, "2026-12-14")["error"] == "unreadable"

      def test_malformed_servings_is_unreadable_not_a_raise(self, vault):
          _plan(vault, W51, _monday(dinner="[[Oatmeal]] x1.2.3"))
          assert _one(vault, "2026-12-14")["error"] == "unreadable"

      def test_a_bug_in_our_own_code_is_not_hidden(self, vault, monkeypatch):
          _markdown_week(vault)

          def boom(*a, **k):
              raise KeyError("our bug")

          monkeypatch.setattr(ds.serving_ledger, "recipe_macros", boom)
          with pytest.raises(KeyError):
              _run(vault, [d("2026-12-14")])

      def test_reads_only(self, vault):
          _ledger_week(vault)
          _markdown_week(vault)
          _targets(vault, calories=2200)

          def snap():
              return {os.path.join(r, f): os.stat(os.path.join(r, f)).st_mtime_ns
                      for r, _, fs in os.walk(vault) for f in fs}

          before = snap()
          _run(vault, [d("2026-12-07") + timedelta(days=i) for i in range(14)])
          assert snap() == before
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_day_summary_source.py` — expected: every test errors with `AttributeError: module 'lib.day_summary' has no attribute ...` (`round_half_up`, `week_dates`, `for_dates`).

- [ ] **Step 3: Implement.** In `lib/day_summary.py`, replace the import block:

  ```python
  from __future__ import annotations

  from typing import Optional
  ```

  with:

  ```python
  from __future__ import annotations

  import logging
  import math
  import re
  import sqlite3
  from datetime import date, timedelta
  from decimal import ROUND_HALF_UP, Decimal
  from pathlib import Path
  from typing import Optional

  from lib import macro_targets, nutrition_quality, serving_ledger

  logger = logging.getLogger(__name__)
  ```

  Then append to the end of `lib/day_summary.py`:

  ```python
  # ---------------------------------------------------------------------------
  # The one source (Track T). Every surface that shows a day's calories, protein,
  # carbs and fat prints a Day record from for_dates; none adds or rounds its own.
  # Pure reads: no model call, no write, and bad data never raises out of it.

  MACROS = ("calories", "protein", "carbs", "fat")
  MAIN_MEALS = ("breakfast", "lunch", "dinner")
  PROTEIN_LOW_RATIO = 0.9
  CALORIES_OVER_RATIO = 1.1
  UNITS = {"calories": "kcal", "protein": "g protein", "carbs": "g carbs", "fat": "g fat"}
  _WEEK_ID = re.compile(r"^\d{4}-W\d{2}$")
  #: What bad data or I/O raises while one week is read. A KeyError or TypeError
  #: is a bug in this module and is let out, not hidden as "unreadable".
  _UNREADABLE = (OSError, ValueError, sqlite3.Error)


  def round_half_up(value: float) -> int:
      """Whole number, halves up (2.5 -> 3, not banker's 2). The only rounding step.

      Float noise is removed first (0.7 x 45 is 31.499999999999996, not 31.5) by
      rounding to 9 places: far below any real macro, far above float error.
      """
      if not math.isfinite(value):
          raise ValueError(f"not a finite number: {value!r}")
      return int(Decimal(str(round(value, 9))).quantize(Decimal(1), rounding=ROUND_HALF_UP))


  def week_dates(week: str) -> list[date]:
      """The seven dates of ISO ``week`` (``YYYY-Www``), Monday first. ValueError if not a week."""
      if not isinstance(week, str) or not _WEEK_ID.match(week):
          raise ValueError(f"invalid week (expected YYYY-Www): {week!r}")
      first = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
      return [first + timedelta(days=i) for i in range(7)]


  def _week_id(d: date) -> str:
      year, week, _ = d.isocalendar()
      return f"{year}-W{week:02d}"


  def _acc() -> dict:
      return {"sums": {k: 0.0 for k in MACROS}, "slots": set(), "rough": [], "excluded": {}}


  def _check_finite(acc: dict) -> dict:
      """An absurd servings value can sum to infinity; that week is unreadable."""
      if not all(math.isfinite(v) for v in acc["sums"].values()):
          raise ValueError("non-finite macro total")
      return acc


  def _label(name: str, recipes_dir: Path, cache: dict) -> tuple:
      """``(label, reason codes, macros)`` for a recipe, through the one label rule."""
      if name not in cache:
          macros = serving_ledger.recipe_macros(name, recipes_dir)
          label, codes = nutrition_quality.label_macros(macros)
          cache[name] = (label, codes, macros)
      return cache[name]


  def _ledger_days(week: str, wanted: set, recipes_dir: Path, cache: dict) -> dict:
      """A ledger-owned week: ``serving_ledger.day_totals``, unchanged. Reason codes
      for what it left out come from the same label rule it applied."""
      out = {}
      for iso, row in serving_ledger.day_totals(week, recipes_dir).items():
          if iso not in wanted:
              continue
          acc = _acc()
          acc["sums"] = {k: float(row[k]) for k in MACROS}
          acc["slots"] = set(row.get("slots") or [])
          acc["rough"] = [r["recipe"] for r in row.get("rough") or []]
          acc["excluded"] = {name: _label(name, recipes_dir, cache)[1]
                             for name in row.get("excluded") or []}
          out[iso] = _check_finite(acc)
      return out


  def _markdown_days(week: str, wanted: set, vault_path: Path, recipes_dir: Path,
                     cache: dict) -> dict:
      """A markdown-owned week: every entry in every slot, bundles flattened,
      per-serving macros x the entry's servings, same label rule as the ledger."""
      from lib.meal_plan_parser import flatten_to_recipes, parse_meal_plan

      content = (vault_path / "Meal Plans" / f"{week}.md").read_text(encoding="utf-8")
      out = {}
      for day in parse_meal_plan(content, int(week[:4]), int(week[6:]), all_entries=True):
          iso = day["date"].isoformat()
          if iso not in wanted:
              continue
          acc = _acc()
          for slot in SLOTS:
              entries = flatten_to_recipes(day[slot], meals_dir=vault_path / "Meals")
              if entries:
                  acc["slots"].add(slot)
              for entry in entries:
                  label, codes, macros = _label(entry.name, recipes_dir, cache)
                  if label == "none":
                      acc["excluded"].setdefault(entry.name, codes)
                      continue
                  if label == "rough" and entry.name not in acc["rough"]:
                      acc["rough"].append(entry.name)
                  for k in MACROS:
                      acc["sums"][k] += macros[k] * float(entry.servings)
          if acc["slots"]:
              out[iso] = _check_finite(acc)
      return out


  def flags(totals: Optional[dict], targets: dict, slots) -> dict:
      """The two flags, on the rounded totals the user sees.

      ``protein_low``: protein target set, breakfast + lunch + dinner all planned,
      and total < 0.9 x target. ``calories_over``: calorie target set, day
      planned, and total > 1.1 x target. An incomplete or rough day still gets them.
      """
      planned = totals is not None
      protein, calories = targets.get("protein"), targets.get("calories")
      full = all(slot in slots for slot in MAIN_MEALS)
      return {
          "protein_low": bool(planned and protein and full
                              and totals["protein"] < PROTEIN_LOW_RATIO * protein),
          "calories_over": bool(planned and calories
                                and totals["calories"] > CALORIES_OVER_RATIO * calories),
      }


  def day_text(day: dict) -> str:
      """The Day as one plain sentence, for the connector and the week note."""
      if day.get("error"):
          return "couldn't read this day's plan"
      if not day["planned"]:
          return ""
      parts = []
      for k in MACROS:
          total, target = day["totals"][k], day["targets"][k]
          parts.append(f"{total} / {target} {UNITS[k]}" if target is not None
                       else f"{total} {UNITS[k]}")
      if day["rough"]:
          parts[0] = "~" + parts[0]
      if day["flags"]["protein_low"]:
          parts.append("protein low")
      if day["flags"]["calories_over"]:
          parts.append("calories over")
      unset = [k for k in MACROS if day["targets"][k] is None]
      if unset:
          parts.append("no target set: " + ", ".join(unset))
      if day["meals_planned"] < day["meals_total"]:
          parts.append(f"{day['meals_planned']} of {day['meals_total']} meals planned")
      if day["rough_recipes"]:
          parts.append("rough: " + ", ".join(day["rough_recipes"]))
      parts += [f"not counted: {e['recipe']} ({e['why']})" for e in day["excluded"]]
      return " · ".join(parts)


  def _day(iso: str, acc: Optional[dict], targets: dict, *, error: bool = False) -> dict:
      planned = acc is not None
      slots = acc["slots"] if planned else set()
      totals = {k: round_half_up(acc["sums"][k]) for k in MACROS} if planned else None
      excluded = [{"recipe": name, "reason": codes[0],
                   "why": nutrition_quality.reason_text(codes)}
                  for name, codes in acc["excluded"].items()] if planned else []
      day = {
          "date": iso,
          "planned": planned,
          "totals": totals,
          "targets": dict(targets),
          "flags": flags(totals, targets, slots),
          "rough": bool(planned and acc["rough"]),
          "rough_recipes": list(acc["rough"]) if planned else [],
          "incomplete": bool(excluded),
          "excluded": excluded,
          "meals_planned": sum(1 for slot in SLOTS if slot in slots),
          "meals_total": len(SLOTS),
      }
      if error:
          day["error"] = "unreadable"
      day["text"] = day_text(day)
      return day


  def for_dates(dates: list[date], vault_path: Path, recipes_dir: Path) -> dict:
      """``{"targets": {...}, "days": {"YYYY-MM-DD": Day}}`` for exactly these dates,
      in the order given, planned or not.

      Each ISO week the dates touch is classed by ``serving_ledger.week_owner``
      (the shopping list's rule): ledger-owned weeks come from
      ``serving_ledger.day_totals``, markdown-owned weeks from their plan file.
      A week that cannot be read gives its days ``"error": "unreadable"`` and is
      logged; the other weeks are unaffected.
      """
      vault_path, recipes_dir = Path(vault_path), Path(recipes_dir)
      targets = macro_targets.read_targets(vault_path)
      by_week: dict[str, set] = {}
      for d in dates:
          by_week.setdefault(_week_id(d), set()).add(d.isoformat())

      cache: dict = {}
      accs: dict = {}
      broken: set = set()
      for week, wanted in by_week.items():
          try:
              owner = serving_ledger.week_owner(week, vault_path / "Meal Plans")
              if owner == "ledger":
                  accs.update(_ledger_days(week, wanted, recipes_dir, cache))
              elif owner == "links":
                  accs.update(_markdown_days(week, wanted, vault_path, recipes_dir, cache))
          except _UNREADABLE:
              logger.exception("day_summary: could not read week %s", week)
              broken |= wanted

      days = {}
      for d in dates:
          iso = d.isoformat()
          days[iso] = _day(iso, None if iso in broken else accs.get(iso), targets,
                           error=iso in broken)
      return {"targets": dict(targets), "days": days}
  ```

- [ ] **Step 4: Run and see them pass.** `.venv/bin/python -m pytest -q tests/test_day_summary_source.py tests/test_day_summary.py tests/test_week_view.py` — expected: all pass (the old share-of-day tests still pass; nothing calls the new code yet).

- [ ] **Step 5: Commit.**

  ```bash
  git add lib/day_summary.py tests/test_day_summary_source.py
  git commit -m "feat(nutrition): day_summary.for_dates, the one source for a day's four macros" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 4: The totals rule, stated once

**Files:**
- Create: `tests/e2e/_totals.py`
- Test: `tests/test_totals_helper.py` (create)

**Interfaces:**
- Consumes: a Day record (Global Constraints).
- Produces (in `tests/e2e/_totals.py`):
  ```python
  def assert_same_totals(source_days: dict, *, on_surface: dict) -> None: ...
  def surface_from_records(days: dict) -> dict: ...          # Day records -> on_surface shape
  def parse_rendered_cells(cells: list[dict]) -> dict: ...   # raw cells from READ_DAYS_JS -> on_surface
  def read_rendered_days(page, selector: str) -> dict: ...   # a page drawn by static/day-macros.js
  def read_day_macros(server, **params) -> dict: ...         # GET /api/day-macros -> its "days"
  READ_DAYS_JS: str
  ```
  `on_surface` maps ISO date → `{"totals": {4 ints} | None, "targets": {4}, "flags": {2}, "rough": bool, "meals_planned": int, "excluded": [recipe names]}`; an unplanned day needs only `{"totals": None}`.

- [ ] **Step 1: Write the failing tests.** Create `tests/test_totals_helper.py`:

  ```python
  """tests/e2e/_totals: the totals rule, stated once, and the reader for rendered days."""
  import pytest

  from tests.e2e._totals import assert_same_totals, parse_rendered_cells, surface_from_records


  def _day(iso, planned=True, **over):
      day = {"date": iso, "planned": planned,
             "totals": {"calories": 1901, "protein": 111, "carbs": 161, "fat": 66} if planned else None,
             "targets": {"calories": 2000, "protein": 150, "carbs": None, "fat": 70},
             "flags": {"protein_low": planned, "calories_over": False},
             "rough": False, "rough_recipes": [], "incomplete": False, "excluded": [],
             "meals_planned": 3 if planned else 0, "meals_total": 4, "text": ""}
      day.update(over)
      return day


  SOURCE = {"2026-12-09": _day("2026-12-09"), "2026-12-10": _day("2026-12-10", planned=False)}


  def test_a_surface_showing_the_source_passes():
      assert_same_totals(SOURCE, on_surface=surface_from_records(SOURCE))


  def test_an_unplanned_day_needs_only_no_totals():
      surface = surface_from_records(SOURCE)
      surface["2026-12-10"] = {"totals": None}
      assert_same_totals(SOURCE, on_surface=surface)


  @pytest.mark.parametrize("field,value", [
      ("totals", {"calories": 1902, "protein": 111, "carbs": 161, "fat": 66}),
      ("targets", {"calories": 2000, "protein": 150, "carbs": 0, "fat": 70}),
      ("targets", {"calories": 2000, "protein": 150, "fat": 70}),
      ("flags", {"protein_low": False, "calories_over": False}),
      ("rough", True),
      ("meals_planned", 4),
      ("excluded", ["Total Batch"]),
  ])
  def test_any_difference_fails(field, value):
      surface = surface_from_records(SOURCE)
      surface["2026-12-09"][field] = value
      with pytest.raises(AssertionError, match=field):
          assert_same_totals(SOURCE, on_surface=surface)


  def test_a_field_the_surface_does_not_show_fails():
      surface = surface_from_records(SOURCE)
      del surface["2026-12-09"]["rough"]
      with pytest.raises(AssertionError, match="does not show rough"):
          assert_same_totals(SOURCE, on_surface=surface)


  def test_missing_or_extra_dates_fail():
      surface = surface_from_records(SOURCE)
      del surface["2026-12-10"]
      with pytest.raises(AssertionError, match="missing dates"):
          assert_same_totals(SOURCE, on_surface=surface)
      surface = surface_from_records(SOURCE)
      surface["2026-12-11"] = {"totals": None}
      with pytest.raises(AssertionError, match="outside the source"):
          assert_same_totals(SOURCE, on_surface=surface)


  def test_numbers_on_a_day_the_source_has_nothing_planned_fail():
      surface = surface_from_records(SOURCE)
      surface["2026-12-10"] = {"totals": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}}
      with pytest.raises(AssertionError, match="nothing planned"):
          assert_same_totals(SOURCE, on_surface=surface)


  def test_an_empty_plan_cannot_pass():
      empty = {"2026-12-10": _day("2026-12-10", planned=False)}
      with pytest.raises(AssertionError, match="no day is planned"):
          assert_same_totals(empty, on_surface=surface_from_records(empty))


  def _cell(**over):
      cell = {"date": "2026-12-09", "text": "...", "unreadable": False, "rough": True,
              "meals": "3 of 4 meals planned", "excluded": ["Total Batch"],
              "lines": [{"macro": m, "num": n, "total": t, "target": g, "flag": f}
                        for m, n, t, g, f in (
                            ("calories", "1901 / 2000", "1901", "2000", None),
                            ("protein", "111 / 150", "111", "150", "low"),
                            ("carbs", "161", "161", None, None),
                            ("fat", "66 / 70", "66", "70", None))]}
      cell.update(over)
      return cell


  def test_rendered_cells_read_as_the_surface():
      assert parse_rendered_cells([_cell()]) == {"2026-12-09": {
          "totals": {"calories": 1901, "protein": 111, "carbs": 161, "fat": 66},
          "targets": {"calories": 2000, "protein": 150, "carbs": None, "fat": 70},
          "flags": {"protein_low": True, "calories_over": False},
          "rough": True, "meals_planned": 3, "excluded": ["Total Batch"]}}


  def test_no_meals_note_means_four_and_a_dash_means_unplanned():
      got = parse_rendered_cells([_cell(meals=None),
                                  _cell(date="2026-12-10", lines=[], text="—")])
      assert got["2026-12-09"]["meals_planned"] == 4
      assert got["2026-12-10"] == {"totals": None}


  def test_an_attribute_disagreeing_with_the_visible_number_fails():
      cell = _cell()
      cell["lines"][0]["total"] = "1900"
      with pytest.raises(AssertionError, match="data-total"):
          parse_rendered_cells([cell])


  def test_an_unreadable_cell_fails():
      with pytest.raises(AssertionError, match="could not read"):
          parse_rendered_cells([_cell(lines=[], unreadable=True, text="couldn’t read")])
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_totals_helper.py` — expected: `ModuleNotFoundError: No module named 'tests.e2e._totals'`.

- [ ] **Step 3: Implement.** Create `tests/e2e/_totals.py`:

  ```python
  """The totals rule, stated once: every surface shows the source's numbers.

  For a set of dates, the totals, targets, flags, rough mark, meals-planned count
  and exclusions any surface shows equal the Day records lib/day_summary.for_dates
  returns (GET /api/day-macros). Every Track T browser test calls assert_same_totals.
  """
  from __future__ import annotations

  import re

  import requests

  MACROS = ("calories", "protein", "carbs", "fat")
  _FIELDS = ("totals", "targets", "flags", "rough", "meals_planned")
  _NUM = re.compile(r"(\d+(?:\.\d+)?)(?: / (\d+(?:\.\d+)?))?")
  _MEALS = re.compile(r"(\d+) of (\d+) meals planned")


  def assert_same_totals(source_days: dict, *, on_surface: dict) -> None:
      """Fail unless ``on_surface`` covers exactly the source's dates, at least one
      day is planned, and each planned day shows every field equal to the source's.
      An unplanned source day must show no totals."""
      missing = sorted(set(source_days) - set(on_surface))
      extra = sorted(set(on_surface) - set(source_days))
      assert not missing, f"the surface is missing dates {missing}"
      assert not extra, f"the surface shows dates outside the source: {extra}"
      assert any(day["planned"] for day in source_days.values()), \
          "no day is planned: the check would pass on an empty plan"
      for iso in sorted(source_days):
          src, got = source_days[iso], on_surface[iso]
          if not src["planned"]:
              assert got.get("totals") is None, (
                  f"{iso}: the source has nothing planned, the surface shows {got.get('totals')!r}")
              continue
          for field in _FIELDS:
              assert field in got, f"{iso}: the surface does not show {field}"
              assert got[field] == src[field], (
                  f"{iso}: {field} is {got[field]!r} on the surface, source says {src[field]!r}")
          want = [e["recipe"] for e in src["excluded"]]
          assert list(got.get("excluded", [])) == want, (
              f"{iso}: excluded is {got.get('excluded')!r} on the surface, source says {want!r}")


  def surface_from_records(days: dict) -> dict:
      """Day records (a JSON surface such as the week board) in on_surface shape."""
      return {iso: {"totals": d["totals"], "targets": d["targets"], "flags": d["flags"],
                    "rough": d["rough"], "meals_planned": d["meals_planned"],
                    "excluded": [e["recipe"] for e in d["excluded"]]}
              for iso, d in days.items()}


  #: Reads every element matching the selector (a cell holding one renderDay output).
  READ_DAYS_JS = """(selector) => [...document.querySelectorAll(selector)].map(root => {
      const meals = root.querySelector('.day-macros-meals');
      return {
          date: root.dataset.date,
          text: root.innerText.trim(),
          unreadable: !!root.querySelector('.day-macros-unreadable'),
          rough: !!root.querySelector('.day-macros-rough'),
          meals: meals ? meals.innerText : null,
          lines: [...root.querySelectorAll('.day-macros-line')].map(l => {
              const flag = l.querySelector('.day-macros-flag');
              return {macro: l.dataset.macro,
                      num: l.querySelector('.day-macros-num').innerText,
                      total: l.dataset.total,
                      target: l.hasAttribute('data-target') ? l.dataset.target : null,
                      flag: flag ? flag.innerText.trim() : null};
          }),
          excluded: [...root.querySelectorAll('.day-macros-excluded')].map(e => e.dataset.recipe),
      };
  })"""


  def _number(text: str):
      value = float(text)
      return int(value) if value == int(value) else value


  def parse_rendered_cells(cells: list[dict]) -> dict:
      """READ_DAYS_JS output -> on_surface. Each number is read from the visible
      text and must agree with its data-total / data-target attribute."""
      out = {}
      for cell in cells:
          iso = cell["date"]
          if not cell["lines"]:
              assert not cell["unreadable"], f"{iso}: the page says it could not read the plan"
              assert cell["text"] == "—", f"{iso}: no numbers, and not '—': {cell['text']!r}"
              out[iso] = {"totals": None}
              continue
          totals, targets = {}, {}
          flags = {"protein_low": False, "calories_over": False}
          for line in cell["lines"]:
              macro = line["macro"]
              m = _NUM.fullmatch(line["num"].strip())
              assert m, f"{iso} {macro}: {line['num']!r} is not 'total' or 'total / target'"
              total = _number(m.group(1))
              target = None if m.group(2) is None else _number(m.group(2))
              assert _number(line["total"]) == total, (
                  f"{iso} {macro}: data-total {line['total']!r} disagrees with {line['num']!r}")
              assert (line["target"] is None) == (target is None) and (
                  target is None or _number(line["target"]) == target), (
                  f"{iso} {macro}: data-target {line['target']!r} disagrees with {line['num']!r}")
              totals[macro], targets[macro] = total, target
              if macro == "protein":
                  flags["protein_low"] = line["flag"] == "low"
              if macro == "calories":
                  flags["calories_over"] = line["flag"] == "over"
          meals = _MEALS.fullmatch(cell["meals"].strip()) if cell["meals"] else None
          out[iso] = {"totals": totals, "targets": targets, "flags": flags,
                      "rough": cell["rough"],
                      "meals_planned": int(meals.group(1)) if meals else 4,
                      "excluded": list(cell["excluded"])}
      return out


  def read_rendered_days(page, selector: str) -> dict:
      """What a page drawn by static/day-macros.js shows, per date, as on_surface."""
      return parse_rendered_cells(page.evaluate(READ_DAYS_JS, selector))


  def read_day_macros(server, **params) -> dict:
      """GET /api/day-macros with ``params``; returns its ``days``."""
      response = requests.get(server.url("/api/day-macros"), params=params, timeout=30)
      assert response.status_code == 200, response.text
      return response.json()["days"]
  ```

- [ ] **Step 4: Run and see them pass.** `.venv/bin/python -m pytest -q tests/test_totals_helper.py` — expected: all pass.

- [ ] **Step 5: Commit.**

  ```bash
  git add tests/e2e/_totals.py tests/test_totals_helper.py
  git commit -m "test(e2e): assert_same_totals states the totals rule once" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 5: `GET /api/day-macros` and the week board's Day records

**Files:**
- Modify: `api_server.py` (new route after `api_window`, around line 1201)
- Modify: `lib/serving_ledger.py` (`week_board`, around line 968; `import logging` at the top)
- Modify: `tests/e2e/conftest.py` (`_boot_pinned`, `window_server` uses it, new `totals_server`)
- Test: `tests/test_api_day_macros.py` (create), `tests/e2e/test_day_totals.py` (create)

**Interfaces:**
- Consumes: `day_summary.for_dates`, `day_summary.week_dates` (Task 3); `_window_start_or_error(raw, json_errors=True) -> (date, None) | (None, response)`; `_resolve_recipes_dir()`; `paths.vault_root()`; `assert_same_totals`, `surface_from_records`, `read_day_macros` (Task 4).
- Produces:
  - `GET /api/day-macros?week=YYYY-Www` | `?start=YYYY-MM-DD|today` (default today) → `{"targets", "days", "dates"}`; both params, or a bad value → 400 `{"error"}`.
  - `serving_ledger.week_board(week, recipes_dir)` gains `"day_macros": {"targets", "days"} | None` (None when the source failed; `day_summary` and `day_totals` keys stay until Task 8 / T2).
  - `tests/e2e/conftest.py`: `_boot_pinned(vault, db, storage, log) -> (Popen, base_url)`, fixture `totals_server`, constants `TOTALS_RECIPES`, `TOTALS_TARGETS`, `TOTALS_LEDGER`, `TOTALS_PLATE`.

- [ ] **Step 1: Write the failing unit tests.** Create `tests/test_api_day_macros.py`:

  ```python
  """GET /api/day-macros and the week board's day_macros."""
  import pytest

  from api_server import app
  from lib import day_summary
  from lib import serving_ledger as sl

  W50_DATES = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10",
               "2026-12-11", "2026-12-12", "2026-12-13"]


  @pytest.fixture
  def client():
      app.config["TESTING"] = True
      with app.test_client() as c:
          yield c


  @pytest.fixture
  def vault(tmp_vault, tmp_db):
      for folder in ("Recipes", "Meal Plans"):
          (tmp_vault / folder).mkdir()
      (tmp_vault / "Recipes" / "Oatmeal.md").write_text(
          "---\ntitle: Oatmeal\nservings: 2\nnutrition_calories: 301\nnutrition_protein: 21\n"
          "nutrition_carbs: 31\nnutrition_fat: 11\nnutrition_coverage: 0.95\n---\n# Oatmeal\n")
      (tmp_vault / "My Macros.md").write_text("---\ncalories: 2000\nprotein: 150\n---\n")
      sl.create_cook(recipe="Oatmeal", week="2026-W50", servings_produced=2.0,
                     date="2026-12-09", meal="breakfast")
      return tmp_vault


  def test_week_gives_its_seven_days_in_order(client, vault):
      body = client.get("/api/day-macros?week=2026-W50").get_json()
      assert body["dates"] == W50_DATES
      assert body["targets"] == {"calories": 2000, "protein": 150, "carbs": None, "fat": None}
      wed = body["days"]["2026-12-09"]
      assert wed["totals"] == {"calories": 301, "protein": 21, "carbs": 31, "fat": 11}
      assert wed["meals_planned"] == 1 and body["days"]["2026-12-07"]["planned"] is False


  def test_start_gives_seven_days_from_that_date(client, vault):
      body = client.get("/api/day-macros?start=2026-12-09").get_json()
      assert body["dates"][0] == "2026-12-09" and len(body["dates"]) == 7
      assert body["days"]["2026-12-09"]["totals"]["calories"] == 301


  @pytest.mark.parametrize("query", ["?start=today", ""])
  def test_today_and_no_params_use_the_one_clock(client, vault, monkeypatch, query):
      monkeypatch.setenv("KITCHENOS_TODAY", "2026-12-09")
      body = client.get(f"/api/day-macros{query}").get_json()
      assert body["dates"][0] == "2026-12-09"


  @pytest.mark.parametrize("query", ["week=2026-W50&start=today", "start=tomorrow",
                                     "week=2026-W99", "week=", "week=2026W50"])
  def test_bad_requests_are_400(client, vault, query):
      resp = client.get(f"/api/day-macros?{query}")
      assert resp.status_code == 400 and "error" in resp.get_json()


  def test_the_week_board_carries_the_same_days(client, vault):
      board = client.get("/api/week-board/2026-W50").get_json()
      source = client.get("/api/day-macros?week=2026-W50").get_json()
      assert board["day_macros"] == {"targets": source["targets"], "days": source["days"]}
      assert board["day_totals"]["2026-12-09"]["calories"] == 301.0   # kept until T2


  def test_the_board_survives_a_failing_source(client, vault, monkeypatch):
      def boom(*a, **k):
          raise RuntimeError("boom")

      monkeypatch.setattr(day_summary, "for_dates", boom)
      board = client.get("/api/week-board/2026-W50").get_json()
      assert board["day_macros"] is None and board["cooks"]
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_api_day_macros.py` — expected: the endpoint tests fail with 404 (`resp.get_json()` is None / `TypeError: 'NoneType' object is not subscriptable`), the board tests with `KeyError: 'day_macros'`.

- [ ] **Step 3: Implement the route and the board key.** In `api_server.py`, between the end of `api_window` (`        start, paths.vault_root(), _resolve_recipes_dir()))`) and `def _packet_response(packet):`, add:

  ```python
  @app.route('/api/day-macros', methods=['GET'])
  @require_token
  def api_day_macros():
      """Each day's calories, protein, carbs and fat against the whole-day targets,
      from the one source (lib/day_summary.for_dates). ?start=YYYY-MM-DD|today gives
      seven days from that date (default today); ?week=YYYY-Www gives that week,
      Monday first. Both, or a bad value, is a 400. Read-only; never calls a model."""
      from lib import day_summary
      week = request.args.get('week')
      if week is not None:
          if request.args.get('start') is not None:
              return jsonify({'error': 'Use either ?week= or ?start=, not both.'}), 400
          try:
              dates = day_summary.week_dates(week)
          except ValueError:
              return jsonify({'error': 'Invalid week (expected YYYY-Www)'}), 400
      else:
          start, bad = _window_start_or_error(request.args.get('start'), json_errors=True)
          if bad:
              return bad
          dates = [start + timedelta(days=i) for i in range(7)]
      result = day_summary.for_dates(dates, paths.vault_root(), _resolve_recipes_dir())
      return jsonify({**result, 'dates': [d.isoformat() for d in dates]})

  ```

  In `lib/serving_ledger.py`, add `import logging` to the import block (after `import contextlib`). Replace `week_board` with:

  ```python
  def week_board(week: str, recipes_dir) -> dict:
      return {
          "week": week,
          "cooks": cooks_for_week(week),
          "planned_meals": planned_meals_for_week(week),
          "freezer": freezer_contents(),
          "day_totals": day_totals(week, recipes_dir),
          # The same totals in the cook's terms: vs the planned slots' target,
          # what is short, what is rough and why. See lib/day_summary.
          "day_summary": _day_summaries(week, recipes_dir),
          # The one source's Day records (lib/day_summary.for_dates): what the
          # planner day row prints. None when they could not be built.
          "day_macros": _day_macros(week, recipes_dir),
      }


  def _day_macros(week: str, recipes_dir):
      """The week's Day records, or None so a bad targets note or plan never takes
      the board down (the planner then says it could not read the plan)."""
      from lib import day_summary, paths
      try:
          out = day_summary.for_dates(day_summary.week_dates(week), paths.vault_root(),
                                      recipes_dir)
      except Exception:
          logging.getLogger(__name__).exception("week_board: day macros failed for %s", week)
          return None
      return {"targets": out["targets"], "days": out["days"]}
  ```

- [ ] **Step 4: Run the unit tests and see them pass, except the coverage guard.** `.venv/bin/python -m pytest -q tests/test_api_day_macros.py tests/test_api_ledger.py tests/test_e2e_coverage_guard.py` — expected: the new and ledger tests pass; `test_every_route_is_tested_exempt_or_a_known_gap` fails naming `/api/day-macros` (no `@covers` yet — the next steps add it).

- [ ] **Step 5: Add the fixture.** In `tests/e2e/conftest.py`, directly after `_await_window_tasks` (before `@pytest.fixture(scope="module")` / `def window_server`), add:

  ```python
  def _boot_pinned(vault: Path, db: Path, storage: Path, log: Path) -> tuple[subprocess.Popen, str]:
      """Start api_server.py against ``vault``/``db`` with the clock pinned to WINDOW_TODAY.

      _free_port() releases the port before the child binds it, so another
      process can take it in between ("Address already in use"): retry on a
      fresh port if the server dies before answering /health.
      """
      last_error: Exception | None = None
      for _attempt in range(3):
          port = _free_port()
          env = {**os.environ, "KITCHENOS_VAULT": str(vault), "KITCHENOS_DB": str(db),
                 "KITCHENOS_STORAGE_TABLE": str(storage), "PORT": str(port),
                 "KITCHENOS_TODAY": WINDOW_TODAY, "KITCHENOS_NO_LLM": "1",
                 "ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": ""}
          with log.open("w") as logfile:
              proc = subprocess.Popen([sys.executable, str(REPO / "api_server.py")],
                                      env=env, cwd=REPO, stdout=logfile,
                                      stderr=subprocess.STDOUT)
          base_url = f"http://127.0.0.1:{port}"
          try:
              _await_health(proc, base_url, log)
              return proc, base_url
          except RuntimeError as exc:
              last_error = exc
              exited = proc.poll() is not None
              _stop(proc)
              if not exited:  # a slow boot is not a port clash: do not retry it
                  raise
      raise last_error
  ```

  In `window_server`, replace everything from `    db = root / "kitchenos.db"` to the end of the function with:

  ```python
      db = root / "kitchenos.db"
      log = root / "server.log"
      proc, base_url = _boot_pinned(vault, db, storage, log)
      try:
          posted: list[str] = []
          for recipe in ("Window Chili", "Past Stew"):
              when = WINDOW_FACTS[recipe][0]
              made = requests.post(f"{base_url}/api/cooks", timeout=30, json={
                  "recipe": recipe, "week": "2026-W50", "scale": 1.0, "servings_produced": 2,
                  "date": when, "meal": "dinner", "initial_placement_count": 1})
              assert made.status_code == 201, made.text
              # One cook at a time: a precompute already in flight would skip the
              # next cook's, leaving its recipe out of the sidecar.
              posted.append(recipe)
              _await_window_tasks(vault, tuple(posted))
          yield LiveServer(base_url, vault, db, log)
      finally:
          _stop(proc)
  ```

  Append to the end of `tests/e2e/conftest.py`:

  ```python
  #: Track T's two-week plan (clock pinned to WINDOW_TODAY, a Friday). Per serving;
  #: servings 2 and coverage 0.95 unless stated. tests/e2e/test_day_totals.py holds
  #: the hand-computed totals.
  TOTALS_RECIPES = {
      "Total Oats": dict(calories=301, protein=21, carbs=31, fat=11),
      "Total Wrap": dict(calories=450, protein=30, carbs=40, fat=15),
      "Total Chili": dict(calories=1150, protein=60, carbs=90, fat=40),
      "Total Stew": dict(calories=500, protein=30, carbs=50, fat=15, coverage=0.5),     # rough
      "Total Batch": dict(calories=500, protein=30, carbs=50, fat=15, servings=None),   # none
  }
  #: carbs deliberately unset: every surface must say "no target set".
  TOTALS_TARGETS = {"calories": 2000, "protein": 150, "carbs": None, "fat": 70}
  #: 2026-W50, ledger-owned: (recipe, date, meal, servings placed), posted through /api/cooks.
  TOTALS_LEDGER = (
      ("Total Oats", "2026-12-09", "breakfast", 1),
      ("Total Wrap", "2026-12-09", "lunch", 1),
      ("Total Chili", "2026-12-09", "dinner", 1),
      ("Total Stew", "2026-12-10", "lunch", 1),
      ("Total Batch", "2026-12-10", "dinner", 1),
      ("Total Chili", "2026-12-12", "dinner", 2),
  )
  TOTALS_PLATE = ("---\ntype: meal\nname: Total Plate\nslot: dinner\nsub_recipes:\n"
                  '  - recipe: "Total Wrap"\n    servings: 1\n'
                  '  - recipe: "Total Oats"\n    servings: 1.5\n---\n')


  def _totals_recipe(name: str, m: dict) -> str:
      lines = ["---", f"title: {name}"]
      if m.get("servings", 2) is not None:
          lines.append(f"servings: {m.get('servings', 2)}")
      lines += ["dish_type: main",
                f"nutrition_calories: {m['calories']}", f"nutrition_protein: {m['protein']}",
                f"nutrition_carbs: {m['carbs']}", f"nutrition_fat: {m['fat']}",
                f"nutrition_coverage: {m.get('coverage', 0.95)}", "---",
                f"# {name}", "", "## Ingredients", "", "| Amount | Unit | Ingredient |",
                "|---|---|---|", "| 1 | cup | rice |", "", "## Instructions", "",
                "1. Cook the fixture.", ""]
      return "\n".join(lines)


  def _totals_markdown_week() -> str:
      """2026-W51, markdown-owned: two entries in a slot, a plate, a half serving,
      a rough recipe, a recipe with no serving count and one with no file."""
      filled = {
          ("Monday", "Breakfast"): "[[Total Oats]]\n[[Total Oats]] x0.5\n",
          ("Monday", "Lunch"): "[[Total Wrap]]\n",
          ("Monday", "Dinner"): "[[Meal: Total Plate]]\n",
          ("Tuesday", "Dinner"): "[[Total Oats]] x0.5\n",
          ("Wednesday", "Lunch"): "[[Total Stew]]\n",
          ("Wednesday", "Dinner"): "[[Total Batch]]\n[[Ghost Recipe]]\n",
      }
      body = "# Meal Plan - Week 51 (Dec 14 - Dec 20, 2026)\n\n"
      for name, num in (("Monday", 14), ("Tuesday", 15), ("Wednesday", 16), ("Thursday", 17),
                        ("Friday", 18), ("Saturday", 19), ("Sunday", 20)):
          body += f"## {name} (Dec {num})\n"
          for slot in ("Breakfast", "Lunch", "Snack", "Dinner"):
              body += f"### {slot}\n{filled.get((name, slot), '')}\n"
          body += "### Notes\n\n"
      return body


  @pytest.fixture(scope="module")
  def totals_server(tmp_path_factory) -> LiveServer:
      """Track T's fixture: W50 ledger-owned (TOTALS_LEDGER), W51 markdown-owned,
      targets with carbs unset, clock pinned to WINDOW_TODAY."""
      root = tmp_path_factory.mktemp("kitchenos-totals-e2e")
      vault = root / "KitchenOS"
      for folder in ("Recipes", "Meal Plans", "Meals", "Shopping Lists"):
          (vault / folder).mkdir(parents=True)
      for name, macros in TOTALS_RECIPES.items():
          (vault / "Recipes" / f"{name}.md").write_text(_totals_recipe(name, macros))
      (vault / "Meals" / "Total Plate.meal.md").write_text(TOTALS_PLATE)
      (vault / "Meal Plans" / "2026-W51.md").write_text(_totals_markdown_week())
      (vault / "My Macros.md").write_text(
          "---\n" + "".join(f"{k}: {v}\n" for k, v in TOTALS_TARGETS.items() if v is not None)
          + "---\n\n# My Macros\n")
      storage = root / "storage_locations.json"
      shutil.copy2(REPO / "config" / "storage_locations.json", storage)
      db, log = root / "kitchenos.db", root / "server.log"
      proc, base_url = _boot_pinned(vault, db, storage, log)
      try:
          for recipe, when, meal, placed in TOTALS_LEDGER:
              made = requests.post(f"{base_url}/api/cooks", timeout=30, json={
                  "recipe": recipe, "week": "2026-W50", "scale": 1.0, "servings_produced": 2,
                  "date": when, "meal": meal, "initial_placement_count": placed})
              assert made.status_code == 201, made.text
          yield LiveServer(base_url, vault, db, log)
      finally:
          _stop(proc)
  ```

- [ ] **Step 6: Write the browser tests.** Create `tests/e2e/test_day_totals.py`:

  ```python
  """Track T slice T1: the one source over HTTP, the week board, the planner day row.

  Expected values are hand-computed from the fixture (conftest TOTALS_*), never by
  calling the code under test.
  """
  from __future__ import annotations

  import pytest
  import requests

  from tests.e2e._totals import (MACROS, assert_same_totals, read_day_macros,
                                 read_rendered_days, surface_from_records)
  from tests.e2e._window import window_dates
  from tests.e2e.conftest import TOTALS_TARGETS, WINDOW_TODAY
  from tests.e2e.coverage import covers

  pytestmark = pytest.mark.e2e

  #: date -> (totals, (protein_low, calories_over), rough, meals_planned, [(excluded, reason)])
  EXPECTED = {
      # W50 (ledger). Wed: Oats + Wrap + Chili = 301+450+1150 / 21+30+60 / 31+40+90 /
      # 11+15+40. A full day; protein 111 < 0.9 x 150 = 135 -> low.
      "2026-12-09": ((1901, 111, 161, 66), (True, False), False, 3, []),
      # Thu: Stew (rough, counted) + Batch (no serving count, not counted).
      "2026-12-10": ((500, 30, 50, 15), (False, False), True, 2,
                     [("Total Batch", "servings_unknown")]),
      # Sat: Chili x2 = 2300 > 1.1 x 2000 -> over. Protein 120 < 135, but dinner only: no flag.
      "2026-12-12": ((2300, 120, 180, 80), (False, True), False, 1, []),
      # W51 (markdown). Mon: Oats x1.5 | Wrap | Plate (Wrap x1 + Oats x1.5):
      # 451.5 + 450 + 901.5 = 1803; 31.5 + 30 + 61.5 = 123 < 135 -> low (full day).
      "2026-12-14": ((1803, 123, 173, 63), (True, False), False, 3, []),
      # Tue: Oats x0.5 = 150.5 / 10.5 / 15.5 / 5.5 -> halves go up.
      "2026-12-15": ((151, 11, 16, 6), (False, False), False, 1, []),
      # Wed: Stew (rough) | Batch (not counted) + Ghost Recipe (no file).
      "2026-12-16": ((500, 30, 50, 15), (False, False), True, 2,
                     [("Total Batch", "servings_unknown"), ("Ghost Recipe", "missing")]),
  }


  def _expected(iso: str) -> dict:
      if iso not in EXPECTED:
          return {"planned": False, "totals": None}
      totals, (low, over), rough, meals, excluded = EXPECTED[iso]
      return {"planned": True, "totals": dict(zip(MACROS, totals)), "targets": TOTALS_TARGETS,
              "flags": {"protein_low": low, "calories_over": over}, "rough": rough,
              "meals_planned": meals,
              "excluded": [{"recipe": r, "reason": c} for r, c in excluded]}


  @covers("/api/day-macros")
  def test_the_source_matches_the_hand_computed_plan(totals_server):
      for query, first in (("week=2026-W50", "2026-12-07"), ("week=2026-W51", "2026-12-14"),
                           ("start=today", WINDOW_TODAY)):
          body = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30).json()
          assert body["dates"] == window_dates(first), query
          assert body["targets"] == TOTALS_TARGETS, query
          for iso in body["dates"]:
              want, got = _expected(iso), body["days"][iso]
              assert got["planned"] is want["planned"], (query, iso)
              assert got["totals"] == want["totals"], (query, iso)
              if not want["planned"]:
                  continue
              for field in ("targets", "flags", "rough", "meals_planned"):
                  assert got[field] == want[field], (query, iso, field)
              assert [{"recipe": e["recipe"], "reason": e["reason"]}
                      for e in got["excluded"]] == want["excluded"], (query, iso)
              assert got["incomplete"] is bool(want["excluded"]), (query, iso)
      for query in ("start=today&week=2026-W50", "start=tomorrow", "week=2026-W99"):
          bad = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30)
          assert bad.status_code == 400 and "error" in bad.json(), query


  @covers("/api/day-macros", "/api/week-board/<week>")
  @pytest.mark.parametrize("week", ["2026-W50", "2026-W51"])
  def test_the_week_board_carries_the_source_days(totals_server, week):
      source = read_day_macros(totals_server, week=week)
      board = requests.get(totals_server.url(f"/api/week-board/{week}"), timeout=30).json()
      assert board["day_macros"]["targets"] == TOTALS_TARGETS
      assert_same_totals(source, on_surface=surface_from_records(board["day_macros"]["days"]))
      assert board["day_macros"]["days"] == source
  ```

  (`read_rendered_days` is imported now and used by Task 6's tests in this file.)

- [ ] **Step 7: Run and see everything pass.** `.venv/bin/python -m pytest -q tests/test_api_day_macros.py tests/test_api_ledger.py tests/test_e2e_coverage_guard.py` then `.venv/bin/python -m pytest -q tests/e2e -m e2e -k "day_totals or window"` — expected: all pass (the window tests prove `_boot_pinned` changed nothing for `window_server`).

- [ ] **Step 8: Commit.**

  ```bash
  git add api_server.py lib/serving_ledger.py tests/test_api_day_macros.py \
    tests/e2e/conftest.py tests/e2e/test_day_totals.py
  git commit -m "feat(api): GET /api/day-macros; the week board carries the Day records" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 6: The planner day row prints the source

**Files:**
- Create: `static/day-macros.js`, `static/day-macros.css`
- Modify: `static/README.md` (Contents table)
- Modify: `templates/meal_planner.html` (head; CSS ~lines 674–702 and ~2064–2065; grid build ~2675; `renderDayTotals` ~3459; after `loadWeekBoard` ~3612; `saveMealPlan` ~4310; comment ~2453)
- Modify: `tests/e2e/test_weekly_loop.py` (~line 457), `tests/e2e/_golden_ui.py` (`TOTALS_KCAL`)
- Test: `tests/e2e/test_day_totals.py` (append)

**Interfaces:**
- Consumes: `weekBoard.day_macros = {"targets", "days": {iso: Day}} | null` (Task 5); `read_rendered_days`, `assert_same_totals`, `read_day_macros` (Task 4); fixture `totals_server` (Task 5).
- Produces: `window.KitchenDayMacros.renderDay(day) -> string` (HTML). Markup contract: a planned day is `<div class="day-macros" data-date>` holding four `.day-macros-line[data-macro][data-total][data-target?]` each with `.day-macros-num` ("total" or "total / target") and an optional `.day-macros-flag` ("low" on protein, "over" on calories); `.day-macros-rough` ("~") on the calories line when rough; `⚠ incomplete` (`.day-macros-warn`) on the calories line when incomplete; notes `.day-macros-no-target`, `.day-macros-meals` ("N of 4 meals planned", only when N < 4), `.day-macros-rough-note`, `.day-macros-excluded[data-recipe]`. Unplanned: `<span class="day-macros-empty">—</span>`. Missing/`error` record: `.day-macros-unreadable`. Planner cells are `.totals-cell[data-day][data-date]`.

- [ ] **Step 1: Write the failing browser tests.** Append to `tests/e2e/test_day_totals.py`:

  ```python
  _ROW = ".totals-cell[data-date]"
  _DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


  def _open_planner(page, server, week, *, planned=True):
      page.goto(server.url(f"/meal-planner?week={week}"), wait_until="domcontentloaded")
      page.wait_for_function(
          "document.querySelectorAll('.totals-cell[data-date]').length === 7"
          + (" && document.querySelector('.totals-cell .day-macros-line')" if planned else ""),
          timeout=15_000)


  def _cell_text(page, iso):
      return page.locator(f'.totals-cell[data-date="{iso}"]').inner_text()


  @covers("/meal-planner", "/api/day-macros", "/api/week-board/<week>")
  @pytest.mark.parametrize("week", ["2026-W50", "2026-W51"])
  def test_the_planner_day_row_prints_the_source(totals_server, page, page_errors, week):
      source = read_day_macros(totals_server, week=week)
      _open_planner(page, totals_server, week)
      assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
      # Each cell sits in its own day's column and says that day's date.
      pairs = page.evaluate("[...document.querySelectorAll('.totals-cell[data-date]')]"
                            ".map(c => [c.dataset.day, c.dataset.date])")
      assert pairs == [list(p) for p in zip(_DAY_NAMES, sorted(source))]
      if week == "2026-W50":
          thu = _cell_text(page, "2026-12-10")
          for words in ("not counted: Total Batch", "⚠ incomplete", "rough: Total Stew",
                        "no target set: carbs", "2 of 4 meals planned"):
              assert words in thu, (words, thu)
          assert "over" in _cell_text(page, "2026-12-12")
      else:  # markdown-owned: real numbers, not "—"
          mon = _cell_text(page, "2026-12-14")
          assert "1803 / 2000" in mon and "low" in mon and "3 of 4 meals planned" in mon
          assert "Ghost Recipe" in _cell_text(page, "2026-12-16")
      # The row fits: nothing pushes the grid sideways.
      assert page.evaluate(
          "[...document.querySelectorAll('.totals-cell')].every(c => c.scrollWidth <= c.clientWidth + 1)")
      assert page_errors == []


  @covers("/meal-planner", "/api/week-board/<week>")
  def test_a_board_without_day_records_says_it_could_not_read_the_plan(totals_server, page, page_errors):
      def without_records(route):
          response = route.fetch()
          body = response.json()
          body["day_macros"] = None
          route.fulfill(response=response, json=body)

      page.route("**/api/week-board/**", without_records)
      _open_planner(page, totals_server, "2026-W50", planned=False)
      page.wait_for_selector(".totals-cell[data-date='2026-12-09'] .day-macros-unreadable",
                             timeout=15_000)
      assert page.locator(".totals-cell .day-macros-line").count() == 0
      assert page_errors == []


  @covers("/meal-planner", "/api/meal-plan/<week>", "/api/week-board/<week>", "/api/day-macros")
  def test_a_save_in_a_markdown_week_refreshes_the_day_row(totals_server, page, page_errors):
      """Keep this LAST in the module: it rewrites W51 (restored afterwards)."""
      plan = totals_server.vault / "Meal Plans" / "2026-W51.md"
      original = plan.read_text()
      try:
          _open_planner(page, totals_server, "2026-W51")
          card = page.locator('.grid-cell[data-day="Tuesday"][data-meal="dinner"] .grid-card')
          assert card.count() == 1
          card.hover()
          with page.expect_response(lambda r: r.request.method == "PUT"
                                    and "/api/meal-plan/2026-W51" in r.url) as saved:
              card.locator(".remove-btn").click()
          assert saved.value.ok
          source = read_day_macros(totals_server, week="2026-W51")
          assert source["2026-12-15"]["planned"] is False        # the removal emptied Tuesday
          page.wait_for_function("""() => {
              const c = document.querySelector('.totals-cell[data-date="2026-12-15"]');
              return !!c && !c.querySelector('.day-macros-line') && c.innerText.trim() === '\\u2014';
          }""", timeout=10_000)
          assert_same_totals(source, on_surface=read_rendered_days(page, _ROW))
          assert not page.evaluate("document.body.classList.contains('board-mode')")
          assert page_errors == []
      finally:
          plan.write_text(original)
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/e2e -m e2e -k "planner_day_row or could_not_read or refreshes_the_day_row"` — expected: timeouts waiting for `.totals-cell[data-date]` (cells have no `data-date` yet).

- [ ] **Step 3: Create the shared renderer.** `static/day-macros.js`:

  ```js
  /* static/day-macros.js — one browser renderer for a Day record from lib/day_summary.
   *
   * Pages that draw a day's calories, protein, carbs and fat feed this the Day records
   * they were given (GET /api/day-macros, the week board's day_macros) and insert what
   * it returns. It does no arithmetic and no rounding: every number is printed exactly
   * as the server sent it. Tests read data-macro / data-total / data-target and the
   * visible text (tests/e2e/_totals.py READ_DAYS_JS).
   */
  (() => {
    const UNITS = {calories: 'kcal', protein: 'g protein', carbs: 'g carbs', fat: 'g fat'};
    const FLAGS = {calories: ['calories_over', 'over'], protein: ['protein_low', 'low']};
    const esc = value => String(value).replace(/[&<>"']/g, c => (
      {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    const isSet = value => value !== null && value !== undefined;

    function line(day, macro) {
      const total = esc(day.totals[macro]);
      const target = isSet(day.targets[macro]) ? esc(day.targets[macro]) : null;
      const flag = FLAGS[macro] && day.flags[FLAGS[macro][0]] ? FLAGS[macro][1] : '';
      const rough = macro === 'calories' && day.rough
        ? '<span class="day-macros-rough" title="Includes a rough estimate">~</span>' : '';
      const warn = macro === 'calories' && day.incomplete
        ? ' <span class="day-macros-warn" title="Some recipes were not counted">⚠ incomplete</span>' : '';
      return `<div class="day-macros-line${flag ? ' is-' + flag : ''}" data-macro="${macro}"` +
        ` data-total="${total}"${target === null ? '' : ` data-target="${target}"`}>` +
        `${rough}<span class="day-macros-num">${total}${target === null ? '' : ' / ' + target}</span>` +
        ` ${UNITS[macro]}${flag ? ` <span class="day-macros-flag">${flag}</span>` : ''}${warn}</div>`;
    }

    function notes(day) {
      const out = [];
      const unset = Object.keys(UNITS).filter(m => !isSet(day.targets[m]));
      if (unset.length) {
        out.push(`<div class="day-macros-note day-macros-no-target">no target set: ${esc(unset.join(', '))}</div>`);
      }
      if (day.meals_planned < day.meals_total) {
        out.push(`<div class="day-macros-note day-macros-meals">${esc(day.meals_planned)} of ${esc(day.meals_total)} meals planned</div>`);
      }
      if (day.rough_recipes.length) {
        out.push(`<div class="day-macros-note day-macros-rough-note">rough: ${esc(day.rough_recipes.join(', '))}</div>`);
      }
      day.excluded.forEach(e => out.push(
        `<div class="day-macros-note day-macros-excluded" data-recipe="${esc(e.recipe)}">` +
        `not counted: <span class="day-macros-recipe">${esc(e.recipe)}</span> — ${esc(e.why)}</div>`));
      return out.join('');
    }

    /** HTML for one Day record. A missing record or one with `error` says it could not be read. */
    function renderDay(day) {
      if (!day || day.error) {
        return '<div class="day-macros day-macros-unreadable">couldn’t read this day’s plan</div>';
      }
      if (!day.planned || !day.totals) return '<span class="day-macros-empty">—</span>';
      return `<div class="day-macros" data-date="${esc(day.date)}">` +
        Object.keys(UNITS).map(m => line(day, m)).join('') + notes(day) + '</div>';
    }

    window.KitchenDayMacros = {renderDay};
  })();
  ```

  `static/day-macros.css`:

  ```css
  /* static/day-macros.css — the look of static/day-macros.js's output, on any page. */
  .day-macros { overflow-wrap: anywhere; }
  .day-macros-line { font-size: 11px; line-height: 1.3; color: var(--text-muted); }
  .day-macros-line[data-macro="calories"] { font-weight: 600; font-size: 13px; color: var(--text); }
  .day-macros-line.is-low, .day-macros-line.is-over { color: var(--danger); }
  .day-macros-flag { font-weight: 700; }
  .day-macros-warn { color: var(--danger); font-weight: 400; font-size: 10px; }
  .day-macros-note { font-size: 10px; line-height: 1.25; color: var(--text-muted); margin-top: 2px; }
  .day-macros-excluded { color: var(--danger); }
  .day-macros-empty, .day-macros-unreadable { color: var(--text-muted); font-size: 12px; }
  ```

  In `static/README.md`, add two rows to the Contents table after the `dashboard.js` row:

  ```markdown
  | `day-macros.js` | — | written here (one renderer for a day's macros, Track T) | — |
  | `day-macros.css` | — | written here (its look) | — |
  ```

- [ ] **Step 4: Switch the planner.** In `templates/meal_planner.html`:

  1. After `    <script src="/static/sortable.min.js"></script>` add:

     ```html
         <link rel="stylesheet" href="/static/day-macros.css">
         <script src="/static/day-macros.js"></script>
     ```

  2. Delete the five rules `.totals-cell .totals-empty`, `.totals-cell .totals-kcal`, `.totals-cell .totals-macros`, `.totals-cell .totals-warn` and `.totals-cell .totals-excluded` (with the "Named exclusions" comment above the last one) — the block that follows `.totals-cell { ... }`, about lines 674–702. Keep `.totals-cell { ... }` itself.

  3. In the narrow-screen block, replace:

     ```css
                 #grid > .totals-cell .totals-kcal { font-size: 14px; }
                 #grid > .totals-cell .totals-macros { font-size: 13px; }
     ```

     with:

     ```css
                 #grid > .totals-cell .day-macros-line[data-macro="calories"] { font-size: 14px; }
                 #grid > .totals-cell .day-macros-line { font-size: 13px; }
                 #grid > .totals-cell .day-macros-note { font-size: 12px; }
     ```

  4. Replace the comment `        let weekBoard = null;           // { week, cooks, freezer, day_totals } from GET /api/week-board/<week>` with `        let weekBoard = null;           // { week, cooks, freezer, day_macros, ... } from GET /api/week-board/<week>`.

  5. In the "Daily totals row" grid build, replace:

     ```js
                     cell.className = 'totals-cell';
                     cell.dataset.day = day;
                     cell.innerHTML = '<span class="totals-empty">—</span>';
     ```

     with:

     ```js
                     cell.className = 'totals-cell';
                     cell.dataset.day = day;
                     cell.dataset.date = dayDates[day] || '';
                     cell.innerHTML = '<span class="day-macros-empty">—</span>';
     ```

  6. Replace the whole `function renderDayTotals() { ... }` with:

     ```js
             // The day row prints the Day records the week board carries
             // (lib/day_summary, through static/day-macros.js): no arithmetic, no rounding.
             function renderDayTotals() {
                 const records = weekBoard && weekBoard.day_macros ? weekBoard.day_macros.days : null;
                 DAYS.forEach(day => {
                     const cell = document.querySelector(`.totals-cell[data-day="${day}"]`);
                     if (!cell) return;
                     const iso = dayDates[day];
                     cell.dataset.date = iso || '';
                     // No board: nothing is known, "—" is all there is to say. A board without
                     // records (the server could not build them) may well have meals, so
                     // renderDay(null) says it could not read the plan.
                     cell.innerHTML = weekBoard
                         ? window.KitchenDayMacros.renderDay(records ? records[iso] : null)
                         : '<span class="day-macros-empty">—</span>';
                 });
             }
     ```

  7. Directly after the end of `async function loadWeekBoard(week) { ... }` add:

     ```js
             // A markdown-week save changes the day's numbers but does not reload the
             // board. Refetch it and repaint ONLY the totals row: no cards, no board-mode
             // flip, no focus change. A failed or superseded refresh changes nothing.
             async function refreshDayTotals(week) {
                 const gen = boardLoadGen;
                 try {
                     const resp = await fetch(`/api/week-board/${week}`);
                     if (!resp.ok) return;
                     const fresh = await resp.json();
                     if (gen !== boardLoadGen || week !== currentWeek || !weekBoard) return;
                     if (fresh && fresh.cooks && fresh.cooks.length > 0) return;  // now board-backed: a full load decides
                     weekBoard.day_macros = fresh.day_macros;
                     renderDayTotals();
                 } catch (err) {
                     console.warn('day totals refresh failed', err);
                 }
             }
     ```

  8. In `saveMealPlan`, replace:

     ```js
                         body: JSON.stringify({ week: currentWeek, days })
                     });

                     showToast(response.ok ? 'Saved' : 'Failed to save', response.ok ? 'success' : 'error');
     ```

     with:

     ```js
                         body: JSON.stringify({ week: currentWeek, days })
                     });

                     showToast(response.ok ? 'Saved' : 'Failed to save', response.ok ? 'success' : 'error');
                     if (response.ok) refreshDayTotals(currentWeek);
     ```

- [ ] **Step 5: Point the older browser tests at the new markup.** In `tests/e2e/_golden_ui.py` replace `TOTALS_KCAL = ".totals-kcal"` with `TOTALS_KCAL = '.day-macros-line[data-macro="calories"]'`. In `tests/e2e/test_weekly_loop.py`, in `test_a_plate_lands_in_the_day_totals_row`, replace:

  ```python
      cell = page.locator('.totals-cell[data-day="Wednesday"] .totals-kcal')
      cell.wait_for(timeout=15_000)
      text = cell.inner_text()
      actual = int("".join(ch for ch in text.split("kcal")[0] if ch.isdigit()))
  ```

  with:

  ```python
      cell = page.locator('.totals-cell[data-day="Wednesday"] .day-macros-line[data-macro="calories"]')
      cell.wait_for(timeout=15_000)
      text = cell.inner_text()
      actual = int(cell.get_attribute("data-total"))
      assert str(actual) in text, f"data-total {actual} is not what the row shows: {text!r}"
  ```

- [ ] **Step 6: Run and see them pass.** `.venv/bin/python -m pytest -q tests/e2e -m e2e -k "day_totals or weekly_loop or golden_flow or mobile_layout"` — expected: all pass. Then `.venv/bin/python -m pytest -q` — expected: no new failures.

- [ ] **Step 7: Commit.**

  ```bash
  git add static/day-macros.js static/day-macros.css static/README.md templates/meal_planner.html \
    tests/e2e/test_day_totals.py tests/e2e/test_weekly_loop.py tests/e2e/_golden_ui.py
  git commit -m "feat(planner): the day row prints the one source, four macros vs whole-day targets" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 7: The week note and the connector's week text

**Files:**
- Modify: `lib/week_view.py` (`render_week_markdown`, imports)
- Modify: `lib/mcp_tools.py` (new `day_macros` after `get_meal_window`, ~line 98)
- Modify: `mcp_server.py` (import list ~line 31; `get_meal_plan` ~line 248)
- Test: `tests/test_week_view.py`, `tests/test_mcp_tools.py`

**Interfaces:**
- Consumes: `day_summary.for_dates`, `day_summary.week_dates` (Task 3); `GET /api/day-macros` (Task 5).
- Produces:
  ```python
  # lib/mcp_tools.py
  def day_macros(week: str | None = None, start: str | None = None) -> dict: ...  # /api/day-macros JSON or {"error"}
  ```
  The week note's day section carries one line `Totals: <Day.text>` for every planned day; `get_meal_plan(week=...)` sets `nutrition_by_day = {iso: Day.text}` for planned days.

- [ ] **Step 1: Write the failing tests.** In `tests/test_week_view.py`, replace the bodies of these three tests:

  ```python
  def test_a_rough_day_shows_its_number_and_why(tmp_db, tmp_vault):
      recipes = tmp_vault / "Recipes"
      _write(recipes, "Mystery Soup", LOW_COVERAGE_MD)
      sl.create_cook(recipe="Mystery Soup", week="2026-W28", scale=1.0,
                     servings_produced=4.0, date="2026-07-07", meal="dinner")
      md = week_view.render_week_markdown("2026-W28", recipes)
      assert ("Totals: ~500 kcal · 30 g protein · 40 g carbs · 20 g fat"
              " · no target set: calories, protein, carbs, fat · 1 of 4 meals planned"
              " · rough: Mystery Soup") in md


  def test_a_day_with_only_an_uncounted_recipe_says_so(tmp_db, tmp_vault):
      recipes = tmp_vault / "Recipes"
      _write(recipes, "Big Batch", LOW_COVERAGE_MD.replace("title: Mystery Soup", "title: Big Batch")
                                                  .replace("servings: 4", "servings:"))
      sl.create_cook(recipe="Big Batch", week="2026-W28", scale=1.0,
                     servings_produced=4.0, date="2026-07-07", meal="dinner")
      md = week_view.render_week_markdown("2026-W28", recipes)
      assert "Totals: 0 kcal" in md
      assert "not counted: Big Batch (no serving count" in md, \
          "an all-excluded day rendered no explanation at all"


  def test_a_sound_day_gets_no_excludes_line(tmp_db, tmp_vault):
      recipes = tmp_vault / "Recipes"
      _write(recipes, "Chili", LOW_COVERAGE_MD.replace("title: Mystery Soup", "title: Chili")
                                              .replace("nutrition_coverage: 0.4",
                                                       "nutrition_coverage: 0.95"))
      (tmp_vault / "My Macros.md").write_text("---\ncalories: 2000\nprotein: 150\n---\n")
      sl.create_cook(recipe="Chili", week="2026-W28", scale=1.0,
                     servings_produced=4.0, date="2026-07-07", meal="dinner")
      md = week_view.render_week_markdown("2026-W28", recipes)
      assert "not counted" not in md
      assert "Totals: 500 / 2000 kcal · 30 / 150 g protein · 40 g carbs · 20 g fat" in md
  ```

  and in `test_write_week_markdown_writes_empty_skeleton_when_ledger_empties`, after `assert "[[Chili]]" not in text`, add:

  ```python
      assert "Totals:" not in text, "the skeleton picked up the old file's plan as totals"
  ```

  In `tests/test_mcp_tools.py`, inside `class TestGetMealWindow`, add:

  ```python
      @patch('lib.mcp_tools.requests.get')
      def test_week_text_comes_from_the_one_source(self, mock_get):
          import mcp_server

          def answer(url, **kwargs):
              if url.endswith("/api/day-macros"):
                  assert kwargs["params"] == {"week": "2026-W11"}
                  body = {"days": {"2026-03-09": {"text": "1901 / 2000 kcal · 3 of 4 meals planned"},
                                   "2026-03-10": {"text": ""}}}
              else:
                  body = {"week": "2026-W11"}
              return MagicMock(status_code=200, json=lambda: body)

          mock_get.side_effect = answer
          with patch.object(mcp_server, "_require_api", return_value=None):
              out = json.loads(mcp_server.get_meal_plan(week="2026-W11"))
          assert out["nutrition_by_day"] == {"2026-03-09": "1901 / 2000 kcal · 3 of 4 meals planned"}
          urls = [c.args[0] for c in mock_get.call_args_list]
          assert not any("/api/week-board/" in u for u in urls)
  ```

  (If `json` is not imported at the top of `tests/test_mcp_tools.py`, add `import json`.)

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_week_view.py tests/test_mcp_tools.py` — expected: the three week-note tests fail on the new `Totals:` wording; the skeleton test passes or fails depending on the old code (it is a guard for the new code); the connector test fails (`KeyError: 'nutrition_by_day'` — the old code read the week board).

- [ ] **Step 3: Implement the week note.** In `lib/week_view.py` change the import `from lib import day_summary, macro_targets, paths, serving_ledger` to `from lib import day_summary, paths, serving_ledger`. In `render_week_markdown`, replace:

  ```python
      totals = serving_ledger.day_totals(week, recipes_dir)
      try:
          vault = paths.vault_root()
          targets = macro_targets.load_macro_targets(vault)
          shares = macro_targets.load_slot_shares(vault).shares
      except Exception:
          targets, shares = None, {}
  ```

  with:

  ```python
      # The day lines come from the one source (lib/day_summary). They are a
      # snapshot: Obsidian shows what was true when the ledger last changed. Only a
      # week the ledger holds gets them — the empty skeleton written after the last
      # cook is deleted must not pick up the old file's links as a plan.
      days: dict = {}
      if cooks:
          try:
              days = day_summary.for_dates(
                  day_summary.week_dates(week), paths.vault_root(), recipes_dir)["days"]
          except Exception:
              days = {}   # a bad targets note or recipe must not stop the note being written
  ```

  and replace this block (it sits between `lines.append("### Notes")` and the two `lines.append("")`):

  ```python
          t = totals.get(date_iso)
          if t and any(t[k] for k in ("calories", "protein", "carbs", "fat")):
              # `~` marks a total that includes a rough estimate (2026-12: rough
              # numbers are counted and labelled, no longer left out).
              mark = "~" if t["incomplete"] else ""
              lines.append(
                  f"Totals: {mark}{round(t['calories'])} kcal ·"
                  f" {round(t['protein'])}p / {round(t['carbs'])}c /"
                  f" {round(t['fat'])}f")
          # Separately, and NOT inside the branch above: a day whose only recipe
          # has no number totals zero, so the Totals line does not render at all —
          # the notes are then the one thing worth saying about the day.
          #
          # A blockquote with no [[wikilink]] is invisible to every reader of this
          # file: extract_meals_for_day, import_legacy_week and
          # shopping_list_generator.extract_recipe_links all match on links only.
          if t:
              for note in day_summary.notes(day_summary.day_summary(t, targets, shares)):
                  lines.append(f"> {note}")
  ```

  with:

  ```python
          day = days.get(date_iso)
          # A line with no [[wikilink]] is invisible to every reader of this file:
          # extract_meals_for_day, import_legacy_week and
          # shopping_list_generator.extract_recipe_links all match on links only.
          if day and day["planned"]:
              lines.append(f"Totals: {day['text']}")
  ```

- [ ] **Step 4: Implement the connector text.** In `lib/mcp_tools.py`, after `get_meal_window`, add:

  ```python
  def day_macros(week: str | None = None, start: str | None = None) -> dict:
      """Each day's macros against the whole-day targets: GET /api/day-macros.

      Give ``week`` ("YYYY-Www") or ``start`` ("YYYY-MM-DD" or "today", passed
      through for the API's clock to resolve).
      """
      params = {k: v for k, v in (("week", week), ("start", start)) if v is not None}
      try:
          r = requests.get(f"{API_BASE}/api/day-macros", params=params, timeout=15)
          return r.json()
      except (requests.exceptions.RequestException, ValueError) as e:
          return {"error": f"API request failed: {e}"}
  ```

  In `mcp_server.py` add `    day_macros as _day_macros,` to the `from lib.mcp_tools import (...)` list (after `get_meal_window as _get_meal_window,`), and in `get_meal_plan` replace:

  ```python
      # Per-day estimate in plain words: what is planned vs the planned slots'
      # target, what is short, which recipes are rough and why ("~" = rough).
      from lib import mcp_tools as mt
      summaries = (mt.week_board(week) or {}).get("day_summary") or {}
      estimates = {d: s["text"] for d, s in sorted(summaries.items()) if s.get("text")}
  ```

  with:

  ```python
      # Per-day totals against the whole-day targets, from the one source
      # (GET /api/day-macros), in plain words ("~" = includes a rough estimate).
      days = (_day_macros(week=week) or {}).get("days") or {}
      estimates = {d: day["text"] for d, day in sorted(days.items()) if day.get("text")}
  ```

- [ ] **Step 5: Run and see them pass.** `.venv/bin/python -m pytest -q tests/test_week_view.py tests/test_mcp_tools.py tests/test_meal_bundle.py` — expected: all pass.

- [ ] **Step 6: Commit.**

  ```bash
  git add lib/week_view.py lib/mcp_tools.py mcp_server.py tests/test_week_view.py tests/test_mcp_tools.py
  git commit -m "feat(nutrition): week note and connector week text print the one source" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 8: Remove the share-of-day summary; guard the rules

**Files:**
- Modify: `lib/day_summary.py` (delete `day_summary`, `headline`, `notes`, `text`, the old `for_week`; new `for_week`; module docstring)
- Modify: `lib/serving_ledger.py` (`week_board` drops `day_summary`; delete `_day_summaries`; `_day_macros` calls `for_week`; `day_totals` docstring line about `slots`)
- Modify: `lib/week_view.py` (call `for_week`)
- Delete: `tests/test_day_summary.py`; rename `tests/test_day_summary_source.py` → `tests/test_day_summary.py`
- Test: `tests/test_day_totals_guards.py` (create)

**Interfaces:**
- Consumes: everything from Tasks 3–7.
- Produces:
  ```python
  def for_week(week: str, recipes_dir, vault_path=None) -> dict:   # == for_dates(week_dates(week), ...)
  ```
  `week_board(...)` keys: `week, cooks, planned_meals, freezer, day_totals, day_macros` (no `day_summary`).

- [ ] **Step 1: Write the failing guard tests.** Create `tests/test_day_totals_guards.py`:

  ```python
  """Track T guards: a day's macros are rounded once, in lib/day_summary, and no
  T1 module invents a target. T2/T3 add their modules to the lists below."""
  import ast
  import re
  from datetime import date
  from pathlib import Path

  REPO = Path(__file__).resolve().parents[1]

  #: Python modules that print a day's macros: only round_half_up may call round().
  ROUNDING_MODULES = ["lib/day_summary.py", "lib/week_view.py"]
  #: Files that may hold no default target. T2 adds lib/print_week.py; T3 adds
  #: lib/nutrition_dashboard.py and lib/meal_suggester.py.
  NO_DEFAULT_TARGETS = ["lib/day_summary.py", "lib/macro_targets.py", "lib/food_log.py",
                        "lib/week_view.py", "static/day-macros.js"]
  _DEFAULT_MARKERS = ("_DEFAULT_TARGETS", "default targets", "DEFAULT_DAILY_PROTEIN",
                      "calories=2000", '"calories": 2000')


  def _round_calls_outside_round_half_up(path: str) -> list[int]:
      tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
      allowed = set()
      for node in ast.walk(tree):
          if isinstance(node, ast.FunctionDef) and node.name == "round_half_up":
              allowed |= {id(n) for n in ast.walk(node)}
      return [n.lineno for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
              and n.func.id == "round" and id(n) not in allowed]


  def test_only_round_half_up_rounds_a_macro():
      for path in ROUNDING_MODULES:
          assert _round_calls_outside_round_half_up(path) == [], \
              f"{path} rounds outside day_summary.round_half_up"


  def _js_function(text: str, name: str) -> str:
      m = re.search(rf"function {name}\(.*?\n        \}}\n", text, re.S)
      assert m, f"{name} not found in the planner"
      return m.group(0)


  def test_no_script_rounds_or_adds_a_day_macro():
      renderer = (REPO / "static" / "day-macros.js").read_text(encoding="utf-8")
      planner = (REPO / "templates" / "meal_planner.html").read_text(encoding="utf-8")
      for body in [renderer] + [_js_function(planner, n)
                                for n in ("renderDayTotals", "refreshDayTotals")]:
          assert not re.search(r"Math\.(round|floor|ceil|trunc)|toFixed|parseFloat|\+=", body), body[:80]


  def test_no_t1_module_holds_a_default_target():
      for path in NO_DEFAULT_TARGETS:
          text = (REPO / path).read_text(encoding="utf-8")
          for marker in _DEFAULT_MARKERS:
              assert marker not in text, f"{path} holds a default target ({marker!r})"


  def test_no_targets_note_means_no_targets(tmp_vault, tmp_db):
      from lib import day_summary, food_log, macro_targets
      assert set(macro_targets.read_targets(tmp_vault).values()) == {None}
      assert set(food_log.load_targets().values()) == {None}
      out = day_summary.for_dates([date(2026, 12, 14)], tmp_vault, tmp_vault / "Recipes")
      assert set(out["targets"].values()) == {None}


  def test_the_share_of_day_summary_is_gone():
      from lib import day_summary, serving_ledger
      for name in ("day_summary", "headline", "notes", "text"):
          assert not hasattr(day_summary, name), f"day_summary.{name} is still there"
      assert not hasattr(serving_ledger, "_day_summaries")
      source = (REPO / "templates" / "meal_planner.html").read_text(encoding="utf-8")
      assert "weekBoard.day_summary" not in source and "sum.short" not in source
  ```

- [ ] **Step 2: Run and see them fail.** `.venv/bin/python -m pytest -q tests/test_day_totals_guards.py` — expected: `test_the_share_of_day_summary_is_gone` fails (`day_summary.day_summary is still there`); the others pass already (they pin what Tasks 1–7 achieved).

- [ ] **Step 3: Implement the removal.** Replace `lib/day_summary.py`'s module docstring with:

  ```python
  """One day of the plan: calories, protein, carbs and fat against the whole-day targets.

  ``for_dates`` is the one source (Track T). For any list of dates it returns one
  Day record per date: whole-number totals (rounded once, half up), the user's
  whole-day targets (None when not set — never invented), the two flags, whether a
  rough estimate was counted, how many of the four meals are planned, and which
  recipes were not counted and why. Every surface — the planner row, the week note,
  the connector, and (from T2/T3) every other page — prints these records and adds
  nothing of its own. Pure reads: no model call, no write.
  """
  ```

  Delete the old share-of-day code: the functions `day_summary`, `headline`, `notes`, `text` and the old `for_week` (everything between `SLOTS = (...)` and the `# ----...` "The one source" banner), keeping `SLOTS = ("breakfast", "lunch", "snack", "dinner")`. Append at the end of the file:

  ```python
  def for_week(week: str, recipes_dir, vault_path=None) -> dict:
      """``for_dates`` for the seven days of ISO ``week``, Monday first."""
      from lib import paths
      return for_dates(week_dates(week), vault_path or paths.vault_root(), recipes_dir)
  ```

  In `lib/serving_ledger.py`, replace `week_board`, `_day_macros` and `_day_summaries` with:

  ```python
  def week_board(week: str, recipes_dir) -> dict:
      return {
          "week": week,
          "cooks": cooks_for_week(week),
          "planned_meals": planned_meals_for_week(week),
          "freezer": freezer_contents(),
          # Raw float sums; the meal calendar still reads them until Track T slice T2.
          "day_totals": day_totals(week, recipes_dir),
          # The one source's Day records (lib/day_summary): what the planner day row
          # prints. None when they could not be built.
          "day_macros": _day_macros(week, recipes_dir),
      }


  def _day_macros(week: str, recipes_dir):
      """The week's Day records, or None so a bad targets note or plan never takes
      the board down (the planner then says it could not read the plan)."""
      from lib import day_summary
      try:
          out = day_summary.for_week(week, recipes_dir)
      except Exception:
          logging.getLogger(__name__).exception("week_board: day macros failed for %s", week)
          return None
      return {"targets": out["targets"], "days": out["days"]}
  ```

  In the `day_totals` docstring replace

  ```
      - ``slots`` — the meal slots that have something placed, which is what
        ``lib/day_summary`` compares the total against.
  ```

  with

  ```
      - ``slots`` — the meal slots that have something placed, which
        ``lib/day_summary`` counts as the day's meals planned.
  ```

  In `lib/week_view.py`, replace

  ```python
              days = day_summary.for_dates(
                  day_summary.week_dates(week), paths.vault_root(), recipes_dir)["days"]
  ```

  with

  ```python
              days = day_summary.for_week(week, recipes_dir)["days"]
  ```

  Then the tests:

  ```bash
  git rm tests/test_day_summary.py
  git mv tests/test_day_summary_source.py tests/test_day_summary.py
  ```

- [ ] **Step 4: Check nothing still calls what was removed.** `grep -rn "day_summary\.\(day_summary\|headline\|notes\|text\)\|\"day_summary\"\|_day_summaries\|\.short\b" --include=*.py --include=*.html --include=*.js lib api_server.py mcp_server.py templates static tests` — expected: no output (a hit in `tests/` other than the guard file is a test to update the same way as Task 7).

- [ ] **Step 5: Run and see everything pass.** `.venv/bin/python -m pytest -q` — expected: no new failures against the Task 0 baseline. Then `.venv/bin/python -m pytest -q tests/e2e -m e2e -k "day_totals or weekly_loop or golden_flow"` — expected: all pass.

- [ ] **Step 6: Commit.**

  ```bash
  git add lib/day_summary.py lib/serving_ledger.py lib/week_view.py tests/test_day_summary.py \
    tests/test_day_totals_guards.py
  git commit -m "refactor(nutrition): remove the share-of-day summary; guard one rounding step and no defaults" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

---

### Task 9: Docs, merge main, ship check, before/after — then stop

**Files:**
- Modify: `CLAUDE.md` (the "An uncertain nutrition number is shown as rough" bullet, its last sentence)
- Modify: `docs/API.md` (route table: after the `/api/window` row; the `/api/week-board/<week>` row)

**Interfaces:**
- Consumes: the finished branch.
- Produces: docs; a merge of fresh `origin/main`; a passing ship-check record for HEAD; a before/after table for the human stop (not committed).

- [ ] **Step 1: CLAUDE.md.** In the bullet that begins "**An uncertain nutrition number is shown as rough; only a missing or known-wrong one is left out.**", replace its last sentence ("`lib/day_summary` turns a day's total into the cook's terms (...) and is what the planner cell, week note, print page and connector render.") with:

  ```markdown
  `lib/day_summary.for_dates` is the one source for a day's calories, protein, carbs and fat against the **whole-day** targets (`macro_targets.read_targets`; an unset, zero or unreadable key is `None`, never a default), with two flags (`protein_low`: breakfast, lunch and dinner planned and protein under 90% of target; `calories_over`: over 110%), the rough mark, the meals-planned count and what was not counted, with a reason code. It rounds once, half up (`round_half_up`); no surface rounds or adds. A week is classed ledger- or markdown-owned by `serving_ledger.week_owner`, the shopping list's rule. Served by `GET /api/day-macros` and the week board's `day_macros`; the planner day row (`static/day-macros.js`), the week note's `Totals:` line (a snapshot written when the ledger changes) and the connector's `nutrition_by_day` print it. Plan-week, the meal calendar, `/current/meal-plan`, print, the shopping list, `/api/window`, `/api/nutrition`, the dashboard note and `day_macro_gap` move to it in Track T slices T2 and T3.
  ```

- [ ] **Step 2: docs/API.md.** After the `/api/window` row add:

  ```markdown
  | `/api/day-macros` 🔒 | GET | Each day's calories, protein, carbs and fat against the whole-day targets, from the one source (`lib/day_summary.for_dates`). `?week=YYYY-Www` (Monday first) or `?start=YYYY-MM-DD\|today` (seven days; default today, resolved by `lib.today`); both, or a bad value, is a 400 `{error}`. Returns `{targets, dates, days}`; `targets` is `{calories, protein, carbs, fat}` with `null` for a target that is not set (never a default); each day is `{date, planned, totals, targets, flags: {protein_low, calories_over}, rough, rough_recipes, incomplete, excluded: [{recipe, reason, why}], meals_planned, meals_total, text}` (`totals` whole numbers, rounded once half up, `null` when nothing is planned; `error: "unreadable"` only when the day's week could not be read). `protein_low` needs breakfast, lunch and dinner planned. Ledger-owned weeks count placed servings; markdown-owned weeks count every entry in every slot. Read-only; never calls a model. |
  ```

  and replace the `/api/week-board/<week>` row's description with:

  ```markdown
  Serving-ledger board view of a week (`serving_ledger.week_board`) — cooks and their placements, `planned_meals`, `freezer`, `day_totals` (raw float sums; the meal calendar reads them until Track T slice T2) and `day_macros: {targets, days}` (the same Day records as `/api/day-macros?week=`, or `null` when they could not be built; the planner day row prints them). The old `day_summary` key is gone. |
  ```

- [ ] **Step 3: Commit the docs.**

  ```bash
  git add CLAUDE.md docs/API.md
  git commit -m "docs: the one source for day totals, /api/day-macros, the board's day_macros" \
    -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"
  ```

- [ ] **Step 4: Merge fresh main.** `git fetch origin && git merge --no-ff --no-commit origin/main`. If it conflicts in `lib/day_summary.py`, `lib/serving_ledger.py` or `templates/meal_planner.html` (another session edits them): keep main's changes and this branch's, with these fixed points — the day row is `renderDayTotals` through `KitchenDayMacros.renderDay`; `week_board` has `day_macros` and no `day_summary`; `day_summary` holds no share-of-day code; any new caller main added of a removed name (`day_summary.day_summary/headline/notes/text`, board `day_summary`) is switched to the Day record the same way Task 7 switched the week note. Then `git add` the resolved files and `git commit -m "Merge origin/main into feat/day-totals-t1" -m "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"`. Re-run `.venv/bin/python -m pytest -q` before the ship check.

- [ ] **Step 5: Ship check on the merged HEAD.** `KITCHENOS_NO_LLM=1 .venv/bin/python scripts/ship_check.py` — expected: unit and browser suites pass and a record is written for HEAD. A failure is fixed on the branch (new commit with the trailer) and the check re-run.

- [ ] **Step 6: Before/after on a COPY of real data (not committed).** Read-only copies only; the live vault, the live DB and port 5001 are never touched.

  ```bash
  MAIN=/Users/chaseeasterling/Dev/KitchenOS
  PY=$MAIN/.venv/bin/python
  COPY=$(mktemp -d "$TMPDIR/t1-before-after.XXXX")
  rsync -a --exclude Images --exclude .obsidian --exclude .history "$MAIN/vault/KitchenOS/" "$COPY/vault/"
  cp "$MAIN/data/kitchenos.db" "$COPY/kitchenos.db"
  git -C "$MAIN" worktree add --detach "$COPY/before" origin/main
  cat > "$COPY/before.py" <<'EOF'
  from datetime import timedelta
  from lib import paths, serving_ledger
  from lib.today import today
  for d in (today(), today() + timedelta(days=7)):
      y, w, _ = d.isocalendar(); week = f"{y}-W{w:02d}"
      b = serving_ledger.week_board(week, paths.recipes_dir())
      print("##", week)
      for iso in sorted(set(b["day_totals"]) | set(b.get("day_summary") or {})):
          t, s = b["day_totals"].get(iso) or {}, (b.get("day_summary") or {}).get(iso) or {}
          row = " ".join(f"{round(t.get(k, 0))}{u}" for k, u in
                         (("calories", "kcal"), ("protein", "p"), ("carbs", "c"), ("fat", "f")))
          print(iso, "|", row if t else "—", "|", s.get("text", ""))
  EOF
  cat > "$COPY/after.py" <<'EOF'
  from datetime import timedelta
  from lib import day_summary, paths
  from lib.today import today
  for d in (today(), today() + timedelta(days=7)):
      y, w, _ = d.isocalendar(); week = f"{y}-W{w:02d}"
      out = day_summary.for_week(week, paths.recipes_dir())
      print("##", week, "targets", out["targets"])
      for iso, day in out["days"].items():
          print(iso, "|", day["text"] or "—")
  EOF
  # PYTHONPATH picks which checkout's lib/ is imported (a script's own folder is $COPY).
  (cd "$COPY/before" && PYTHONPATH="$COPY/before" KITCHENOS_VAULT="$COPY/vault" KITCHENOS_DB="$COPY/kitchenos.db" KITCHENOS_NO_LLM=1 "$PY" "$COPY/before.py") > "$COPY/before.txt"
  BRANCH=/Users/chaseeasterling/Dev/KitchenOS/.worktrees/day-totals-t1
  (cd "$BRANCH" && PYTHONPATH="$BRANCH" KITCHENOS_VAULT="$COPY/vault" KITCHENOS_DB="$COPY/kitchenos.db" KITCHENOS_NO_LLM=1 "$PY" "$COPY/after.py") > "$COPY/after.txt"
  git -C "$MAIN" worktree remove --force "$COPY/before"
  ```

  Note for the table: on old main a markdown-owned week has no `day_totals`, so its planner row read "—" whatever was planned; say so beside those days. Build a short per-day table (date | old row | new row) from `before.txt` and `after.txt`, and list every day whose totals changed and why (more than one entry in a slot, a recipe now named "not counted", share-of-day "short by" gone, targets now whole-day).

- [ ] **Step 7: STOP.** Report to the user: what the planner row now shows, the before/after table for this week and next, test counts, the ship-check SHA, review findings, and the "Deferred to T2/T3" and "Decisions for the human" lists below. Nothing is pushed, merged or deployed without their say-so.

---

## Deferred to T2/T3

- **`print_week._DEFAULT_TARGETS` (2000/150/200/65) and its "using default targets" warning** — T2. Removing it changes the print page's arithmetic (`_targets_dict` feeds the packet's per-day comparisons), and print moves to the source in T2 anyway; deleting it alone in T1 would need a "no target" render path on print that T2 rewrites.
- **`nutrition_dashboard.compute_dashboard`'s `NutritionData(2000, 150, 200, 65)` default** — T3, with the dashboard note's move to the source and `compute_dashboard`'s arithmetic deletion.
- **`load_macro_targets`'s 0-for-unset** — kept (now read through `read_targets`) because print, the dashboard, `/api/suggest-meal` (`day_macro_gap`), `cook_now.meal_protein_target` and `/api/macro-targets` do arithmetic on it. Each loses it when it moves (T2: print; T3: dashboard, `day_macro_gap`). `/api/macro-targets` and the meal editor's reference line keep it until then.
- **`/api/window` Day records** — T2, with the window pages that read them (plan-week, meal calendar, `/current/meal-plan`).
- **Dropping the week board's `day_totals` key** — T2, once `templates/meal_calendar.html` (`board.day_totals`) has switched.
- **`get_meal_plan` carrying full Day records, for `week` and `start`, and its tool description saying the numbers are final** — T3. T1 only switches the week path's `nutrition_by_day` text.
- **The shared server-side renderer `render_day_macros(day, *, compact)`** — T2, the first slice with server-rendered surfaces. T1's renderer is the JS one.
- **Golden-flow GF-A4 / GF-B3 rewording** — T3. T1 only updates the shared selector (`_golden_ui.TOTALS_KCAL`) so those tests keep passing.
- **The guard lists** in `tests/test_day_totals_guards.py` (`ROUNDING_MODULES`, `NO_DEFAULT_TARGETS`) gain `lib/print_week.py` in T2 and `lib/nutrition_dashboard.py`, `lib/meal_suggester.py` in T3.

## Decisions for the human (raised at the stop)

- **`cook_now.DEFAULT_DAILY_PROTEIN_G`** is an invented protein target used as a ranking divisor for cook-now, outside Track T's surfaces. The spec's "no module holds a default target" would catch it; T1 leaves it alone. Decide whether T3 removes it or it is exempt.
- **`rough_recipes` is a list of names** (as the spec's Day shows). Today's planner row also gives each rough recipe's reason ("rough: Salmon Bowl (missing: salmon)"); the new row says only "rough: Salmon Bowl". Adding the reason back is a one-field change if wanted.
- **`excluded` entries carry `why`** (the plain words from `nutrition_quality.REASON_TEXT`) beside the spec's `reason` code, so the browser and the connector never keep a second code-to-words table.
- **A recipe file with no nutrition reads "recipe not found"**: `label_macros(None)` cannot tell no-file from no-numbers. Not changed (labels are out of scope).
- **`error: "unreadable"`** is an extra Day key, present only when a week's plan or ledger cannot be read; the row then says "couldn't read this day's plan" instead of "—".

## Risks

- **Another session edits `lib/day_summary.py`, `lib/serving_ledger.py` and `templates/meal_planner.html`.** Each task starts from the branch tip and re-reads its anchors (Task 0's `git log` check); Task 9 merges fresh `origin/main` before the ship check and lists the fixed points to keep when resolving.
- **Numbers change** on markdown weeks (every entry now counts; none-labelled recipes are named), wherever "short by" was shown, and in the week note's wording. The Task 9 before/after shows the user's own weeks.
- **`window_server` now boots through `_boot_pinned`.** Behaviour is the same; Task 5 runs the window browser tests to prove it.
- **The week board does more work** (Day records on every load, including the dashboard's multi-week fetch). It is file and SQLite reads only, no model; if it is slow on real data the before/after run will show it.
