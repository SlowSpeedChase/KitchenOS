"""Fixtures for end-to-end browser tests.

These drive a *real* KitchenOS server, because the failures worth catching here
are the ones unit tests structurally cannot see: a route that returns 200 while
rendering an empty week, a dashboard link pointing at a note nothing ever
generated, a JS exception that silently kills a click handler.

Isolation: the server under test runs on its own port against **copies** of the
vault and the SQLite DB, so a test may click destructive buttons without
touching real inventory or meal plans. `lib/paths.py` reads `KITCHENOS_VAULT`
with `override=False`, and `lib/inventory_db.py` reads `KITCHENOS_DB`, so
passing both in the subprocess env is enough to redirect all writes.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
import requests

from tests.e2e._paths import data_root

#: The checkout under test — its api_server.py and config/ are what we exercise.
REPO = Path(__file__).resolve().parents[2]
#: Where the git-ignored vault/ and data/ actually live: always the main
#: worktree, so the suite runs from a branch worktree too.
DATA_ROOT = data_root(REPO)
BOOT_TIMEOUT_S = 30


@dataclass
class LiveServer:
    base_url: str
    vault: Path
    db: Path
    log: Path
    batch_logs: Path | None = None

    def url(self, path: str) -> str:
        return f"{self.base_url}{path}"


def _stop(proc: subprocess.Popen) -> None:
    """Terminate a server process, killing it if it will not exit."""
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _free_port() -> int:
    """Ask the OS for an unused port, then release it for the child to bind."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def live_server(tmp_path_factory) -> LiveServer:
    """A KitchenOS API server backed by throwaway copies of the vault and DB."""
    root = tmp_path_factory.mktemp("kitchenos-e2e")
    vault = root / "KitchenOS"
    # Skip Images/ (7.5 MB of blobs the tested flows never render), the Obsidian
    # config (machine state, not content), and .history/ (thousands of timestamped
    # backups left by the backfill scripts — pure copy cost, never read).
    shutil.copytree(
        DATA_ROOT / "vault" / "KitchenOS",
        vault,
        ignore=shutil.ignore_patterns("Images", ".obsidian", ".history"),
    )
    db = root / "kitchenos.db"
    shutil.copy2(DATA_ROOT / "data" / "kitchenos.db", db)
    # A move teaches the storage table, so the server *writes* this file. Copied
    # rather than pointed at the real one: otherwise the browser tests rewrite
    # the developer's config/storage_locations.json — observed, they injected
    # their fixture item names and reordered by_category. Copied rather than
    # left empty because plenty of routing depends on its real contents.
    storage_table = root / "storage_locations.json"
    shutil.copy2(REPO / "config" / "storage_locations.json", storage_table)

    # The batch importer's logs (dead_letter.json). A throwaway dir, so /recent
    # never reads the developer's real list of failed imports.
    batch_logs = root / "batch-logs"
    batch_logs.mkdir()

    port = _free_port()
    log = root / "server.log"
    env = {
        **os.environ,
        "KITCHENOS_VAULT": str(vault),
        "KITCHENOS_DB": str(db),
        "KITCHENOS_STORAGE_TABLE": str(storage_table),
        "KITCHENOS_BATCH_LOGS": str(batch_logs),
        "PORT": str(port),
        # Never let a test hit the paid APIs or a live LLM. Blank keys alone did
        # not achieve this: Ollama needs no key, so /prep and /recipe-card kept
        # reaching the local tier and the browser's 30 s navigation timeout raced
        # a model. lib/llm_gate refuses every tier, keyed or not.
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
        "KITCHENOS_NO_LLM": "1",
    }
    with open(log, "w") as logfile:
        proc = subprocess.Popen(
            [sys.executable, str(REPO / "api_server.py")],
            env=env, cwd=REPO, stdout=logfile, stderr=subprocess.STDOUT,
        )

    base_url = f"http://127.0.0.1:{port}"
    try:
        _await_health(proc, base_url, log)
        yield LiveServer(base_url=base_url, vault=vault, db=db, log=log,
                         batch_logs=batch_logs)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _await_health(proc: subprocess.Popen, base_url: str, log: Path) -> None:
    """Block until /health answers, failing loudly with the server log if not."""
    deadline = time.monotonic() + BOOT_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"server exited with code {proc.returncode} before serving:\n"
                f"{log.read_text()[-3000:]}"
            )
        try:
            if requests.get(f"{base_url}/health", timeout=2).status_code == 200:
                return
        except requests.RequestException:
            time.sleep(0.25)
    raise RuntimeError(
        f"server did not answer /health within {BOOT_TIMEOUT_S}s:\n"
        f"{log.read_text()[-3000:]}"
    )


@pytest.fixture
def page_errors(page):
    """Collect console errors and uncaught exceptions raised by the page.

    A silently-broken handler is the most common way one of these screens
    'works' in a smoke test and fails a human, so every test gets this.
    """
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(f"console: {m.text}"))
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    return errors


@pytest.fixture(scope="module")
def siri_server(tmp_path_factory) -> LiveServer:
    """Synthetic domain data behind real remote bearer/viewing-session checks."""
    root = tmp_path_factory.mktemp("kitchenos-siri-e2e")
    vault = root / "KitchenOS"
    for folder in ("Recipes", "Meal Plans", "Meals"):
        (vault / folder).mkdir(parents=True)
    (vault / "Recipes" / "Rice & Beans 100%.md").write_text(
        "---\ntitle: Rice & Beans 100%\nservings: 4\ndish_type: main\n"
        "nutrition_calories: 400\nnutrition_protein: 20\n"
        "nutrition_carbs: 60\nnutrition_fat: 10\n---\n# Rice & Beans 100%\n\n"
        "## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n"
        "| 1 | cup | rice |\n\n## Instructions\n\n1. Simmer the fixture rice until tender.\n"
    )
    storage = root / "storage_locations.json"
    shutil.copy2(REPO / "config" / "storage_locations.json", storage)
    port = _free_port()
    log = root / "server.log"
    db = root / "kitchenos.db"
    env = {**os.environ, "KITCHENOS_VAULT": str(vault), "KITCHENOS_DB": str(db),
           "KITCHENOS_STORAGE_TABLE": str(storage), "KITCHENOS_API_TOKEN": "siri-fixture-token",
           "KITCHENOS_NO_LLM": "1", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": ""}
    (root / "clock.txt").write_text(str(time.time()))
    # The remote address middleware is test-only; production auth is unchanged.
    runner = '''
from lib import inventory_db
with inventory_db.connect() as conn:
    c = conn.execute("INSERT INTO cooks(recipe,week,date,meal,scale,servings_produced) VALUES ('Rice & Beans 100%','2026-W42','2026-10-16','dinner',1,4)")
    conn.execute("INSERT INTO placements(cook_id,destination,date,meal,count) VALUES (?,'slot','2026-10-16','dinner',1)", (c.lastrowid,))
    conn.commit()
import api_server
from lib.browser_handoff import BrowserHandoffStore
from pathlib import Path
import os
clock_file = Path(os.environ['KITCHENOS_DB']).parent / 'clock.txt'
api_server.browser_handoff_store = BrowserHandoffStore(clock=lambda: float(clock_file.read_text()))
original = api_server.app.wsgi_app
def remote(environ, start_response):
    environ['REMOTE_ADDR'] = '198.51.100.9'
    return original(environ, start_response)
api_server.app.wsgi_app = remote
api_server.app.run(host='0.0.0.0', port=PORT, debug=False)
'''.replace("port=PORT", f"port={port}")
    with log.open("w") as logfile:
        proc = subprocess.Popen([sys.executable, "-c", runner], env=env, cwd=REPO,
                                stdout=logfile, stderr=subprocess.STDOUT)
    base_url = f"http://127.0.0.1:{port}"
    try:
        _await_health(proc, base_url, log)
        yield LiveServer(base_url, vault, db, log)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


#: A Friday. Its window, Dec 11-17, spans 2026-W50 and 2026-W51.
WINDOW_TODAY = "2026-12-11"

#: recipe -> (date it is planned/cooked, the one ingredient only it uses), so a
#: shopping line names its day. Window is Dec 11-17.
WINDOW_FACTS = {
    "Window Chili": ("2026-12-12", "kidney beans"),    # W50 ledger (in)
    "Past Stew": ("2026-12-09", "parsnips"),           # W50 ledger (before)
    "Window Tacos": ("2026-12-15", "corn tortillas"),  # W51 markdown (in)
    "Later Curry": ("2026-12-19", "coconut milk"),     # W51 markdown (after)
}
_WINDOW_RECIPES = {name: ingredient for name, (_, ingredient) in WINDOW_FACTS.items()}


def _window_recipe(name: str, ingredient: str) -> str:
    return (
        f"---\ntitle: {name}\nservings: 2\ndish_type: main\n"
        "nutrition_calories: 400\nnutrition_protein: 20\n"
        "nutrition_carbs: 60\nnutrition_fat: 10\n---\n"
        f"# {name}\n\n## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n"
        f"| 1 | cup | {ingredient} |\n\n## Instructions\n\n1. Chop the fixture ingredients.\n")


def _window_markdown_week() -> str:
    days = [("Monday", 14), ("Tuesday", 15), ("Wednesday", 16), ("Thursday", 17),
            ("Friday", 18), ("Saturday", 19), ("Sunday", 20)]
    dinner = {"Tuesday": "[[Window Tacos]]\n", "Saturday": "[[Later Curry]]\n"}
    body = "# Meal Plan - Week 51 (Dec 14 - Dec 20, 2026)\n\n"
    for name, num in days:
        body += (f"## {name} (Dec {num})\n### Breakfast\n\n### Lunch\n\n### Snack\n\n"
                 f"### Dinner\n{dinner.get(name, '')}\n### Notes\n\n")
    return body


def _await_window_tasks(vault: Path, recipes: tuple[str, ...], timeout_s: float = 30.0) -> None:
    """Block until W50's background prep precompute has settled with every
    recipe in ``recipes`` in its sidecar.

    Posting a cook rewrites the W50 markdown mirror and starts a precompute
    thread that writes ``2026-W50.tasks.json``; a second cook posted while one
    is in flight is skipped (``_PRECOMPUTING``), so the caller posts one cook,
    waits here, then posts the next. "Done" is: the sidecar holds a task for
    every named recipe and neither it nor the mirror changed for a full
    second. W51 is
    deliberately left without a sidecar: it is a hand-written markdown week,
    nothing precomputes it, and /prep builds its steps on the fly until a tick
    (the real write path) creates the file.
    """
    plans = vault / "Meal Plans"
    sidecar, mirror = plans / "2026-W50.tasks.json", plans / "2026-W50.md"

    def snapshot():
        try:
            return (sidecar.stat().st_mtime_ns, mirror.stat().st_mtime_ns,
                    all(name in text for name in recipes)
                    if (text := sidecar.read_text()) else False)
        except (OSError, ValueError):
            return None

    deadline = time.monotonic() + timeout_s
    last, stable_since = None, time.monotonic()
    while time.monotonic() < deadline:
        now = snapshot()
        if now != last:
            last, stable_since = now, time.monotonic()
        elif now and now[2] and time.monotonic() - stable_since >= 1.0:
            return
        time.sleep(0.1)
    raise RuntimeError(f"W50 prep tasks never settled (last state: {last})")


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


@pytest.fixture(scope="module")
def window_server(tmp_path_factory) -> LiveServer:
    """Clock pinned to WINDOW_TODAY; W50 ledger-owned, W51 markdown-owned."""
    root = tmp_path_factory.mktemp("kitchenos-window-e2e")
    vault = root / "KitchenOS"
    for folder in ("Recipes", "Meal Plans", "Meals", "Shopping Lists"):
        (vault / folder).mkdir(parents=True)
    for name, ingredient in _WINDOW_RECIPES.items():
        (vault / "Recipes" / f"{name}.md").write_text(_window_recipe(name, ingredient))
    (vault / "Meal Plans" / "2026-W51.md").write_text(_window_markdown_week())
    storage = root / "storage_locations.json"
    shutil.copy2(REPO / "config" / "storage_locations.json", storage)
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


#: The day board's kitchen: five recipes, no cooks. Each test adds its own cooks
#: in a window of its own (tests/e2e/_board.py), so tests cannot collide.
BOARD_RECIPES = {
    "Board Chili": "main", "Board Stew": "main", "Board Tacos": "main",
    "Board Cookies": "dessert", "Board Oats": "breakfast",
}


def _board_recipe(name: str, dish_type: str) -> str:
    return (
        f"---\ntitle: {name}\nservings: 6\ndish_type: {dish_type}\n---\n"
        f"# {name}\n\n## Ingredients\n\n| Amount | Unit | Ingredient |\n|---|---|---|\n"
        "| 1 | cup | board beans |\n\n## Instructions\n\n1. Cook it.\n")


@pytest.fixture(scope="module")
def board_server(tmp_path_factory) -> LiveServer:
    """A kitchen of its own for the day board, clock pinned to WINDOW_TODAY."""
    root = tmp_path_factory.mktemp("kitchenos-board-e2e")
    vault = root / "KitchenOS"
    for folder in ("Recipes", "Meal Plans", "Meals", "Shopping Lists"):
        (vault / folder).mkdir(parents=True)
    for name, dish_type in BOARD_RECIPES.items():
        (vault / "Recipes" / f"{name}.md").write_text(_board_recipe(name, dish_type))
    storage = root / "storage_locations.json"
    shutil.copy2(REPO / "config" / "storage_locations.json", storage)
    db = root / "kitchenos.db"
    log = root / "server.log"
    proc, base_url = _boot_pinned(vault, db, storage, log)
    try:
        yield LiveServer(base_url, vault, db, log)
    finally:
        _stop(proc)
