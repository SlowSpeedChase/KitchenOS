"""Shared pytest fixtures."""
import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_web_origin(monkeypatch):
    """Public-link tests control both precedence layers, never shell config.

    Tests exercising an override set only that variable after this fixture;
    tests exercising the default start with neither variable present.
    """
    monkeypatch.delenv("KITCHENOS_WEB_BASE_URL", raising=False)
    monkeypatch.delenv("KITCHENOS_API_BASE", raising=False)


@pytest.fixture(autouse=True)
def _isolate_alias_override(monkeypatch):
    """A production shared-cache override must not escape per-test alias fixtures."""
    monkeypatch.delenv("KITCHENOS_ITEM_ALIASES", raising=False)


@pytest.fixture(autouse=True)
def _isolate_clock(monkeypatch):
    """No unit test inherits a clock pinned by the developer's shell.

    Tests that need a fixed day set KITCHENOS_TODAY themselves, after this.
    """
    monkeypatch.delenv("KITCHENOS_TODAY", raising=False)


@pytest.fixture(autouse=True)
def _isolate_paid_api_keys(monkeypatch):
    """No unit test inherits the developer's real paid-API keys.

    Lazily built clients read the key on first use, so a test that blanks
    only the client slot still dialed api.anthropic.com with the shell's key.
    Tests that need a key set a fake one themselves, after this.
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    # These three build their client at import, before any fixture can blank
    # the key, so a real one is already sitting in the slot. Tests that want a
    # client patch in a mock themselves, after this.
    from lib import food_resolver, meal_suggester, recipe_fit
    monkeypatch.setattr(meal_suggester, "anthropic_client", None)
    monkeypatch.setattr(recipe_fit, "anthropic_client", None)
    monkeypatch.setattr(food_resolver, "_anthropic_client", None)


@pytest.fixture
def tmp_vault(monkeypatch):
    """Point the vault at a temp dir for the duration of a test."""
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setenv("KITCHENOS_VAULT", tmp)
        yield Path(tmp)


@pytest.fixture
def tmp_db(monkeypatch, tmp_path):
    """Point the KitchenOS DB at a temp file for the duration of a test."""
    db = tmp_path / "test_kitchenos.db"
    monkeypatch.setenv("KITCHENOS_DB", str(db))
    yield db


@pytest.fixture(autouse=True)
def _isolate_db(request, monkeypatch, tmp_path):
    """Never let a test read or write the real data/kitchenos.db.

    Several suites exercise DB-backed code (nutrition_engine, food_db,
    food_resolver, fdc_local, the ledgers) without asking for `tmp_db`, so they
    were resolving KITCHENOS_DB to the developer's live database. That couples
    results to whatever the running API server, a backfill script, or a parallel
    pytest process happens to be doing — and lets a test *write* cache rows into
    real data.

    Tests that request `tmp_db` explicitly keep their own path; this only fills
    in for the ones that never thought about it.
    """
    if "tmp_db" in request.fixturenames:
        return
    monkeypatch.setenv("KITCHENOS_DB", str(tmp_path / "autouse_kitchenos.db"))


@pytest.fixture(autouse=True)
def _isolate_vault(request, monkeypatch, tmp_path):
    """Never let a test read or write the real Obsidian vault.

    The sibling of `_isolate_db`, and added for the same reason after the same
    thing happened: `/add-to-meal-plan` was changed to write through the ledger,
    whose regen resolves the vault via `paths.meal_plans_dir()` (the
    KITCHENOS_VAULT env var) rather than the `api_server.MEAL_PLANS_PATH`
    constant those tests were patching. Four tests therefore wrote
    `[[Pan-Seared Salmon]]` and `[[Test Recipe]]` into the developer's real
    2026-W18 and 2026-W07 plans. They were recoverable only because
    `lib/backup` had snapshotted them — the vault is not in git.

    Patching a module constant isolates one caller; isolating the env var
    isolates every path that resolves the vault, which is the only version of
    this guard that holds as code moves between the two.

    Tests that request `tmp_vault` keep their own directory; this only fills in
    for the ones that never thought about it.
    """
    if "tmp_vault" in request.fixturenames:
        return
    vault = tmp_path / "autouse_vault"
    (vault / "Meal Plans").mkdir(parents=True, exist_ok=True)
    (vault / "Recipes").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("KITCHENOS_VAULT", str(vault))


@pytest.fixture(autouse=True)
def _isolate_storage_table(monkeypatch, tmp_path):
    """Never let a test write the real config/storage_locations.json.

    Since a move teaches the table, *any* test that moves, freezes or bulk-moves
    a row now writes an override — and `save_table` rewrites the whole file with
    sorted keys. Without this, the ordinary move tests rewrote the developer's
    real config: they flipped `bread` from counter to pantry, injected their
    fixture item names, and reordered `by_category`, which then broke
    `test_category_fallback` on the next run.

    The real table is *copied* rather than replaced with empty tiers, because
    some tests legitimately depend on its contents. Reads see the real data;
    writes land on the copy. Tests wanting a known table monkeypatch TABLE_PATH
    themselves — their patch is applied after this one and wins.

    Sets the env var rather than patching the attribute, because
    `table_path()` checks the env var *first*: patching only the attribute would
    leave a stray KITCHENOS_STORAGE_TABLE in the environment silently overriding
    this fixture. Using the same knob also means any subprocess a future test
    spawns inherits the isolation, not just in-process code.
    """
    from lib import storage_locations

    real = storage_locations.TABLE_PATH
    copy = tmp_path / "storage_locations.json"
    if real.exists():
        copy.write_bytes(real.read_bytes())
    monkeypatch.setenv("KITCHENOS_STORAGE_TABLE", str(copy))


@pytest.fixture(autouse=True)
def _no_background_precompute(monkeypatch):
    """Keep prep-task precompute threads out of the suite.

    `_regen_weeks` spawns a daemon thread on every ledger mutation to rebuild
    the week's prep sidecar off-request. That is right in production and wrong
    in tests: the thread outlives the test and writes into `tmp_path` while
    pytest is removing it, which surfaced as a teardown
    `OSError: Directory not empty: 'Meal Plans'` in an unrelated move test.

    The precompute's own tests bind the real function at import time
    (`_REAL_PRECOMPUTE` in tests/test_api_ledger.py), so they are unaffected by
    this patch and still exercise the threading for real.
    """
    import api_server
    monkeypatch.setattr(api_server, "_precompute_tasks_async", lambda week: None)
    # Same reasoning for the shopping-list auto-sync thread. Its own tests bind
    # the real function at import (tests/test_shopping_auto_sync.py).
    monkeypatch.setattr(api_server, "_sync_shopping_list_async", lambda week: None)


@pytest.fixture(autouse=True)
def _no_staple_link_model(monkeypatch):
    """No test reaches a local model, or leaves a thread writing to a closed DB.

    Adding inventory queues a background pass and receipt ingest runs one, so
    unrelated tests would otherwise depend on whether Ollama is running.
    tests/test_staple_links.py binds the real functions at import.
    """
    from lib import staple_links
    monkeypatch.setattr(staple_links, "link_pending_async", lambda: None)
    monkeypatch.setattr(staple_links, "ask_model", lambda item, candidates: None)


@pytest.fixture(autouse=True)
def _no_background_packet_jobs(request, monkeypatch):
    """Keep packet workers from outliving unrelated tests and their temp data."""
    if request.node.path.name in {"test_cooking_packet_jobs.py", "test_cooking_packet_api.py"}:
        yield
        return
    from lib import cooking_packet_jobs
    def disabled(target):
        raise RuntimeError("Packet workers disabled outside focused tests")
    monkeypatch.setattr(cooking_packet_jobs, "_launch", disabled)
    cooking_packet_jobs.clear_operations()
    yield
    cooking_packet_jobs.clear_operations()


@pytest.fixture
def gold_kitchen(tmp_vault, tmp_db):
    """The fixed fake kitchen, built into this test's temp vault and DB."""
    from tests.gold import kitchen
    return kitchen.build()


@pytest.fixture(autouse=True)
def _apple_weeks_not_ended(monkeypatch):
    """Fixture weeks (2026-W41 and later) stay current unless a test says so.

    The ended-week auto-archive reads the real date; without this, fixed test
    weeks would silently archive once the calendar passes them.
    """
    from datetime import date
    from lib.apple_integration import service
    monkeypatch.setattr(service, "_today", lambda: date(2026, 1, 1))
