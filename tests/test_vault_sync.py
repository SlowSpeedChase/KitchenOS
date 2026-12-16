"""Obsidian parity: is the cloud copy the same as the vault, and can sync start safely?

The state database layout mirrors obsidian-headless 0.0.14 (`server_files` rows hold
JSON with path/hash/folder/deleted). No test talks to Obsidian or the real vault.
"""
import hashlib
import json
import os
import plistlib
import sqlite3
import tarfile
import time
import unicodedata
from pathlib import Path

import pytest

from lib import health_assertions as ha
from lib import vault_sync as vs

REPO = Path(__file__).resolve().parents[1]
OLD = time.time() - 3600


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _note(vault, rel, text="x", mtime=OLD):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    os.utime(p, (mtime, mtime))
    return p


def _link(home, vault, files, vault_id="abc"):
    """Write what `ob sync-setup` plus a sync leaves behind."""
    d = home / "sync" / vault_id
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps(
        {"vaultId": vault_id, "vaultName": "KitchenOS", "vaultPath": str(vault)}))
    db = sqlite3.connect(d / "state.db")
    db.execute("CREATE TABLE server_files (path TEXT PRIMARY KEY, data TEXT NOT NULL)")
    for path, row in files.items():
        data = {"path": path, "folder": False, "deleted": False, **row}
        db.execute("INSERT INTO server_files VALUES (?, ?)", (path, json.dumps(data)))
    db.commit()
    db.close()


def _beat(vault, age=0):
    lock = vault / ".obsidian" / ".sync.lock"
    lock.mkdir(parents=True, exist_ok=True)
    t = time.time() - age
    os.utime(lock, (t, t))


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    for i in range(10):
        _note(v, f"Recipes/R{i}.md", f"recipe {i}")
    return v


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


def _all_in_cloud(vault):
    return {f"Recipes/R{i}.md": {"hash": _sha(f"recipe {i}")} for i in range(10)}


class TestWhatSyncs:
    @pytest.mark.parametrize("rel", ["Recipes/A.md", "Home.canvas", "x/y.base", "i/a.JPG"])
    def test_notes_and_images_sync(self, rel):
        assert vs.syncable(rel)

    @pytest.mark.parametrize("rel", [
        "Recipes/.history/A_2026.md", "Shopping Lists/.2026-W50.md.lock",
        ".obsidian/app.json", "Meal Plans/2026-W50.tasks.json", "meal_calendar.ics"])
    def test_backups_locks_and_sidecars_do_not(self, rel):
        assert not vs.syncable(rel)


class TestCompare:
    def test_identical_copies_have_no_differences(self, vault, home):
        _link(home, vault, _all_in_cloud(vault))
        d = vs.compare(vault, vs.cloud_hashes(vs.find_link(vault, home)))
        assert (d.only_cloud, d.only_local, d.different) == ([], [], [])

    def test_names_each_kind_of_difference(self, vault, home):
        files = _all_in_cloud(vault)
        files["Recipes/R0.md"]["hash"] = "stale"
        del files["Recipes/R1.md"]
        files["Recipes/Old Name.md"] = {"hash": "z"}
        _link(home, vault, files)
        d = vs.compare(vault, vs.cloud_hashes(vs.find_link(vault, home)))
        assert d.different == ["Recipes/R0.md"]
        assert d.only_local == ["Recipes/R1.md"]
        assert d.only_cloud == ["Recipes/Old Name.md"]

    def test_deleted_and_folder_rows_are_not_cloud_files(self, vault, home):
        files = _all_in_cloud(vault)
        files["Recipes"] = {"folder": True, "hash": ""}
        files["Recipes/Gone.md"] = {"deleted": True, "hash": "z"}
        _link(home, vault, files)
        assert vs.compare(vault, vs.cloud_hashes(vs.find_link(vault, home))).only_cloud == []

    def test_accented_names_match_across_unicode_forms(self, vault, home):
        _note(vault, "Recipes/" + unicodedata.normalize("NFD", "Crème.md"), "c")
        files = _all_in_cloud(vault)
        files["Recipes/" + unicodedata.normalize("NFC", "Crème.md")] = {"hash": _sha("c")}
        _link(home, vault, files)
        d = vs.compare(vault, vs.cloud_hashes(vs.find_link(vault, home)))
        assert not (d.only_cloud or d.only_local or d.different)

    def test_a_file_still_being_uploaded_is_not_a_difference(self, vault, home):
        _link(home, vault, _all_in_cloud(vault))
        _note(vault, "Recipes/New.md", "n", mtime=time.time())
        cloud = vs.cloud_hashes(vs.find_link(vault, home))
        assert vs.compare(vault, cloud, grace_s=600).only_local == []
        assert vs.compare(vault, cloud).only_local == ["Recipes/New.md"]


class TestHealth:
    def test_matching_and_beating_is_ok(self, vault, home):
        _link(home, vault, _all_in_cloud(vault))
        _beat(vault)
        assert ha.check_vault_sync(vault, home)["status"] == ha.OK

    def test_never_set_up_is_unknown(self, vault, home):
        c = ha.check_vault_sync(vault, home)
        assert c["status"] == ha.UNKNOWN
        assert "not set up" in c["detail"]

    def test_another_vaults_link_does_not_count(self, vault, home, tmp_path):
        _link(home, tmp_path / "other", {})
        assert ha.check_vault_sync(vault, home)["status"] == ha.UNKNOWN

    def test_stopped_job_fails_even_when_files_match(self, vault, home):
        """Edits made on the iPad would not arrive, and nothing local would differ."""
        _link(home, vault, _all_in_cloud(vault))
        _beat(vault, age=3600)
        c = ha.check_vault_sync(vault, home)
        assert c["status"] == ha.FAILING
        assert "not running" in c["detail"]

    def test_running_but_not_uploading_fails_and_names_a_file(self, vault, home):
        """The October failure: everything looked fine and nothing was leaving."""
        files = _all_in_cloud(vault)
        del files["Recipes/R3.md"]
        _link(home, vault, files)
        _beat(vault)
        c = ha.check_vault_sync(vault, home)
        assert c["status"] == ha.FAILING
        assert "R3" in c["detail"]
        assert c["consequence"] and c["fix"]

    def test_it_is_part_of_system_health(self, vault, home, monkeypatch):
        monkeypatch.setenv("KITCHENOS_VAULT", str(vault))
        monkeypatch.setenv("KITCHENOS_SYNC_HOME", str(home))
        assert "vault_sync" in {c["id"] for c in ha.run_all()["checks"]}


class TestStartGuard:
    """A file missing locally is deleted from the cloud, so an empty vault empties it."""

    def test_normal_vault_may_start(self, vault):
        assert vs.refusal(vault, last_good=10) is None

    def test_missing_vault_is_refused(self, tmp_path):
        assert "missing" in vs.refusal(tmp_path / "nope", last_good=10)

    def test_vault_that_lost_most_recipes_is_refused(self, vault):
        assert "10" in vs.refusal(vault, last_good=100)

    def test_first_start_still_needs_recipes(self, tmp_path):
        (tmp_path / "v" / "Recipes").mkdir(parents=True)
        assert vs.refusal(tmp_path / "v", last_good=None)


class TestBackup:
    def test_backup_restores_and_includes_history(self, vault, tmp_path):
        _note(vault, "Recipes/.history/R0_old.md", "older")
        out = vs.backup(vault, tmp_path / "b")
        with tarfile.open(out) as t:
            t.extractall(tmp_path / "r", filter="data")
        assert (tmp_path / "r/vault/Recipes/R0.md").read_text() == "recipe 0"
        assert (tmp_path / "r/vault/Recipes/.history/R0_old.md").exists()

    def test_keeps_the_newest_only(self, vault, tmp_path):
        d = tmp_path / "b"
        for _ in range(4):
            last = vs.backup(vault, d, keep=2)
        left = sorted(d.iterdir())
        assert len(left) == 2 and last in left

    def test_a_failed_backup_leaves_no_half_file(self, vault, tmp_path, monkeypatch):
        monkeypatch.setattr(tarfile.TarFile, "add",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            vs.backup(vault, tmp_path / "b")
        assert list((tmp_path / "b").iterdir()) == []


class TestAlerts:
    def _run(self, tmp_path, statuses, deliver=None):
        sent = []
        for s in statuses:
            vs.alert_if_needed({"status": s, "detail": "2 files behind"},
                               tmp_path / "alert.json", deliver or sent.append)
        return sent

    def test_one_blip_is_silent(self, tmp_path):
        assert self._run(tmp_path, ["failing", "ok", "failing", "ok"]) == []

    def test_an_outage_alerts_once(self, tmp_path):
        assert len(self._run(tmp_path, ["failing"] * 6)) == 1

    def test_a_second_outage_alerts_again(self, tmp_path):
        assert len(self._run(tmp_path, ["failing"] * 3 + ["ok"] + ["failing"] * 3)) == 2

    def test_failed_delivery_is_retried(self, tmp_path):
        calls = []

        def flaky(text):
            calls.append(text)
            if len(calls) == 1:
                raise OSError("Reminders unavailable")
        self._run(tmp_path, ["failing"] * 4, flaky)
        assert len(calls) == 2


@pytest.mark.parametrize("job,name", [
    ("vault-sync", "KitchenOS · Vault Sync"),
    ("vault-sync-check", "KitchenOS · Vault Sync Check")])
def test_jobs_are_named_and_launchable(job, name):
    plist = plistlib.loads((REPO / "ops" / f"com.kitchenos.{job}.plist").read_bytes())
    assert Path(plist["ProgramArguments"][0]).name == name
    assert "/opt/homebrew/bin" in plist["EnvironmentVariables"]["PATH"]
    assert os.access(REPO / "ops" / "agents" / name, os.X_OK)


def test_sync_job_restarts_when_it_stops():
    plist = plistlib.loads((REPO / "ops/com.kitchenos.vault-sync.plist").read_bytes())
    assert plist["KeepAlive"] is True and plist["RunAtLoad"] is True
    assert plist["ThrottleInterval"] >= 30


def test_a_home_failure_does_not_stop_the_parity_check(tmp_path, monkeypatch, capsys):
    from scripts import vault_sync as job
    (tmp_path / "Recipes").mkdir()
    (tmp_path / "Recipes/A.md").write_text("x")
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    for name in ("BACKUPS", "LAST_GOOD", "ALERT_STATE"):
        monkeypatch.setattr(job, name, tmp_path / ".state" / name)
    monkeypatch.setattr(job.vault_sync, "backup", lambda *a, **k: "backup")
    monkeypatch.setattr(job.home_note, "write", lambda: 1 / 0)
    monkeypatch.setattr(job.health_assertions, "check_vault_sync",
                        lambda v: {"status": "ok", "detail": "same", "fix": None})
    job.check(None)
    out = capsys.readouterr().out
    assert "Home refresh failed" in out and "ok: same" in out


def test_home_is_not_rebuilt_from_a_damaged_vault(tmp_path, monkeypatch, capsys):
    from scripts import vault_sync as job
    monkeypatch.setattr(job, "LAST_GOOD", tmp_path / "none")
    monkeypatch.setattr(job.home_note, "write", lambda: pytest.fail("wrote"))
    job._refresh_home(tmp_path)
    assert "Home skipped" in capsys.readouterr().out
