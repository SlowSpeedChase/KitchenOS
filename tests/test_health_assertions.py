"""Tests for the silent-failure assertions.

These exist because /system-health reported "ok" through ten simultaneous
silent failures — it checked whether things were running, not whether they
were working.
"""

import os
from pathlib import Path

import pytest

from lib import health_assertions as ha


def _run(total, succeeded):
    return {"total": total, "succeeded": succeeded, "failed": total - succeeded}


class TestCaptureQueue:
    def test_draining_queue_is_ok(self):
        c = ha.check_capture_queue([_run(3, 3), _run(2, 2), _run(1, 1)])
        assert c["status"] == ha.OK

    def test_repeated_zero_capture_runs_are_failing(self):
        """719 of 725 runs captured nothing and nothing said so."""
        c = ha.check_capture_queue([_run(7, 0), _run(7, 0), _run(7, 0)])
        assert c["status"] == ha.FAILING
        assert "21" in c["detail"]          # 3 runs x 7 attempts
        assert c["consequence"]
        assert c["fix"]

    def test_an_idle_queue_is_not_a_jam(self):
        """Nothing to process is not the same as failing to process."""
        c = ha.check_capture_queue([_run(0, 0), _run(0, 0), _run(0, 0)])
        assert c["status"] == ha.OK

    def test_one_bad_run_is_not_yet_a_jam(self):
        c = ha.check_capture_queue([_run(1, 0), _run(2, 2), _run(2, 2)])
        assert c["status"] == ha.OK

    def test_no_logs_is_unknown_not_ok(self):
        assert ha.check_capture_queue([])["status"] == ha.UNKNOWN

    def test_given_up_runs_are_not_progress(self):
        """Giving up on an item flags it for the user; it does not drain it."""
        logs = [
            {"total": 1, "succeeded": 0, "failed": 0, "dead_lettered": 1},
            {"total": 1, "succeeded": 0, "failed": 0, "dead_lettered": 1},
            {"total": 1, "succeeded": 0, "failed": 0, "dead_lettered": 1},
        ]
        c = ha.check_capture_queue(logs)
        assert c["status"] == ha.FAILING
        assert "gave up" in c["detail"]


class TestInstagramCookies:
    def test_configured_is_ok(self, monkeypatch):
        monkeypatch.setenv("INSTAGRAM_COOKIES_FROM_BROWSER", "safari")
        assert ha.check_instagram_cookies([])["status"] == ha.OK

    def test_unconfigured_with_recent_failures_is_failing(self, monkeypatch):
        monkeypatch.delenv("INSTAGRAM_COOKIES_FROM_BROWSER", raising=False)
        monkeypatch.delenv("INSTAGRAM_COOKIES_FILE", raising=False)
        c = ha.check_instagram_cookies(
            [{"error": "Could not fetch Instagram Reel metadata"}])
        assert c["status"] == ha.FAILING
        assert "instagram" in c["fix"].lower()

    def test_unconfigured_without_attempts_is_only_unknown(self, monkeypatch):
        monkeypatch.delenv("INSTAGRAM_COOKIES_FROM_BROWSER", raising=False)
        monkeypatch.delenv("INSTAGRAM_COOKIES_FILE", raising=False)
        assert ha.check_instagram_cookies([])["status"] == ha.UNKNOWN


class TestPrepSidecar:
    def test_fresh_sidecar_is_ok(self, tmp_path):
        (tmp_path / "2026-W31.md").write_text("plan", encoding="utf-8")
        sidecar = tmp_path / "2026-W31.tasks.json"
        sidecar.write_text("{}", encoding="utf-8")
        os.utime(sidecar, (10_000_000, 10_000_000))
        os.utime(tmp_path / "2026-W31.md", (9_000_000, 9_000_000))
        assert ha.check_prep_sidecar(tmp_path, "2026-W31")["status"] == ha.OK

    def test_stale_sidecar_is_failing(self, tmp_path):
        plan = tmp_path / "2026-W31.md"
        plan.write_text("plan", encoding="utf-8")
        sidecar = tmp_path / "2026-W31.tasks.json"
        sidecar.write_text("{}", encoding="utf-8")
        os.utime(sidecar, (9_000_000, 9_000_000))
        os.utime(plan, (10_000_000, 10_000_000))
        c = ha.check_prep_sidecar(tmp_path, "2026-W31")
        assert c["status"] == ha.FAILING
        assert "blank tab" in c["consequence"]

    def test_missing_plan_is_unknown(self, tmp_path):
        assert ha.check_prep_sidecar(tmp_path, "2026-W31")["status"] == ha.UNKNOWN


class TestNutritionPlausibility:
    def _recipe(self, d, name, kcal, protein):
        (d / f"{name}.md").write_text(
            f'---\ntitle: "{name}"\nnutrition_calories: {kcal}\n'
            f"nutrition_protein: {protein}\n---\n\n# {name}\n", encoding="utf-8")

    def test_clean_corpus_is_ok(self, tmp_path):
        self._recipe(tmp_path, "Chili", 500, 30)
        assert ha.check_nutrition_plausibility(tmp_path)["status"] == ha.OK

    def test_implausible_recipes_are_counted(self, tmp_path):
        self._recipe(tmp_path, "Chili", 500, 30)
        self._recipe(tmp_path, "Smoothie", 1440, 244)
        c = ha.check_nutrition_plausibility(tmp_path)
        assert c["status"] == ha.FAILING
        assert "1 of 2" in c["detail"]

    def test_empty_corpus_is_unknown(self, tmp_path):
        assert ha.check_nutrition_plausibility(tmp_path)["status"] == ha.UNKNOWN


class TestContract:
    """Every check must be actionable, and none may raise."""

    ALL = [
        lambda: ha.check_capture_queue([_run(7, 0), _run(7, 0), _run(7, 0)]),
        lambda: ha.check_instagram_cookies([{"error": "instagram"}]),
        lambda: ha.check_prep_sidecar(Path("/nonexistent"), "2026-W31"),
        lambda: ha.check_nutrition_plausibility(Path("/nonexistent")),
        lambda: ha.check_server_freshness(boot_time=0, code_root=Path(__file__).resolve().parents[1]),
    ]

    @pytest.mark.parametrize("make", ALL)
    def test_shape_is_complete(self, make):
        c = make()
        assert set(c) == {"id", "label", "status", "detail", "consequence", "fix"}
        assert c["status"] in (ha.OK, ha.FAILING, ha.UNKNOWN)
        assert c["label"] and c["detail"]

    @pytest.mark.parametrize("make", ALL)
    def test_a_failing_check_says_what_breaks(self, make):
        c = make()
        if c["status"] == ha.FAILING:
            assert c["consequence"], f"{c['id']} fails without naming a consequence"
            assert c["fix"], f"{c['id']} fails without naming a fix"

    def test_a_probe_that_raises_becomes_unknown_not_a_500(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ha, "check_inventory_consumption",
                            lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        out = ha.run_all(recipes_dir=tmp_path, meal_plans_dir=tmp_path,
                         week="2026-W31", run_logs=[], failure_logs=[])
        assert any(c["status"] == ha.UNKNOWN for c in out["checks"])
        assert out["ok"] + out["failing"] + out["unknown"] == len(out["checks"])


class TestShareSheetCapture:
    """Reads batch-extract's own log, because TCC grants are per-executable.

    Probing the Reminders store from inside the API server answers a question
    about the API server. The job that fails is batch-extract.
    """

    def test_denials_in_recent_runs_are_failing(self, tmp_path):
        log = tmp_path / "batch_extract.log"
        log.write_text(f"starting\n{ha.FDA_DENIAL_MARKER} blah\ndone\n",
                       encoding="utf-8")
        c = ha.check_share_sheet_capture(log)
        assert c["status"] == ha.FAILING
        assert "shim" in c["fix"]

    def test_clean_log_is_ok(self, tmp_path):
        log = tmp_path / "batch_extract.log"
        log.write_text("starting\nRecovered 3 share-sheet URL(s)\ndone\n",
                       encoding="utf-8")
        assert ha.check_share_sheet_capture(log)["status"] == ha.OK

    def test_old_denials_scroll_out_of_the_window(self, tmp_path):
        """A grant that was fixed must stop being reported as broken."""
        log = tmp_path / "batch_extract.log"
        log.write_text(f"{ha.FDA_DENIAL_MARKER}\n" + "ok\n" * 1000,
                       encoding="utf-8")
        assert ha.check_share_sheet_capture(log)["status"] == ha.OK

    def test_missing_log_is_unknown(self, tmp_path):
        assert ha.check_share_sheet_capture(
            tmp_path / "nope.log")["status"] == ha.UNKNOWN


class TestServerFreshness:
    """The API holds `lib/*` in memory for the life of the LaunchAgent.

    On 2026-08-22 a server three days older than its code placed a plate and
    wrote `scale=1.0` where `plan_bundle` on disk returns `scale=0.5`. No 500,
    no JS error, a card that looked right — only the ledger row disagreed. The
    per-member scale stepper was a dead click at the same time. Staleness had
    stopped announcing itself as a crash and started corrupting data, which is
    exactly the family of failure this module exists for.
    """

    def _tree(self, tmp_path, mtime):
        (tmp_path / "lib").mkdir()
        (tmp_path / "templates").mkdir()
        for rel in ("api_server.py", "lib/meal_bundle.py", "templates/meal_planner.html"):
            f = tmp_path / rel
            f.write_text("x")
            os.utime(f, (mtime, mtime))
        return tmp_path

    def test_code_older_than_the_process_is_ok(self, tmp_path):
        root = self._tree(tmp_path, mtime=1000)
        c = ha.check_server_freshness(boot_time=2000, code_root=root)
        assert c["status"] == ha.OK

    def test_code_newer_than_the_process_is_failing(self, tmp_path):
        root = self._tree(tmp_path, mtime=5000)
        c = ha.check_server_freshness(boot_time=2000, code_root=root)
        assert c["status"] == ha.FAILING
        assert c["consequence"] and c["fix"]

    def test_it_names_the_file_that_moved(self, tmp_path):
        """"Restart the server" is not actionable; "meal_bundle.py moved" is."""
        root = self._tree(tmp_path, mtime=1000)
        newest = root / "lib" / "meal_bundle.py"
        os.utime(newest, (9000, 9000))
        c = ha.check_server_freshness(boot_time=2000, code_root=root)
        assert c["status"] == ha.FAILING
        assert "meal_bundle.py" in c["detail"]

    def test_the_fix_is_the_command_that_works(self, tmp_path):
        root = self._tree(tmp_path, mtime=5000)
        c = ha.check_server_freshness(boot_time=2000, code_root=root)
        assert "com.kitchenos.api" in c["fix"]

    def test_a_tree_with_no_code_is_unknown_not_ok(self, tmp_path):
        c = ha.check_server_freshness(boot_time=2000, code_root=tmp_path)
        assert c["status"] == ha.UNKNOWN

    def test_it_is_wired_into_run_all(self, tmp_path):
        out = ha.run_all(recipes_dir=tmp_path, meal_plans_dir=tmp_path,
                         week="2026-W31", run_logs=[], failure_logs=[])
        assert any(c["id"] == "server_freshness" for c in out["checks"])

    def test_the_grace_window_forgives_jitter_but_not_an_edit(self, tmp_path):
        """It was 30s, which hid a save made seconds after a restart — the exact
        window in which someone is actively editing and has not restarted."""
        root = self._tree(tmp_path, mtime=1000)
        jitter = ha.check_server_freshness(boot_time=1000 - 2, code_root=root)
        assert jitter["status"] == ha.OK
        real = ha.check_server_freshness(boot_time=1000 - 60, code_root=root)
        assert real["status"] == ha.FAILING


class TestApiBilling:
    @pytest.fixture(autouse=True)
    def _no_real_failures_dir(self, tmp_path, monkeypatch):
        # The check falls back to <repo>/failures/*.json; never read the real one.
        (tmp_path / "lib").mkdir()
        monkeypatch.setattr(ha, "__file__", str(tmp_path / "lib" / "health_assertions.py"))
        return tmp_path

    def test_no_logs_is_ok(self):
        assert ha.check_api_billing([])["status"] == ha.OK

    def test_category_hits_fail(self):
        logs = [{"categories": {"api_billing": 2}}, {"categories": {"network": 1}}]
        result = ha.check_api_billing(logs)
        assert result["status"] == ha.FAILING
        assert "2 billing" in result["detail"]

    def test_pre_fix_raw_failure_text_is_caught(self, _no_real_failures_dir):
        import json
        d = _no_real_failures_dir / "failures"
        d.mkdir()
        (d / "f.json").write_text(json.dumps({"failures": [
            {"error": "Your credit balance is too low to access the Anthropic API"}]}))
        result = ha.check_api_billing([{"categories": {"unknown": 1}}])
        assert result["status"] == ha.FAILING

    def test_unrelated_failures_are_ok(self):
        assert ha.check_api_billing([{"categories": {"network": 3}}])["status"] == ha.OK


class TestCaptureQueueHeldItems:
    def test_ok_result_still_names_links_waiting_on_the_user(self):
        logs = [{"total": 0, "succeeded": 0, "dead_lettered": 0, "flagged_held": 2}]
        c = ha.check_capture_queue(logs)
        assert c["status"] == ha.OK
        assert "2 flagged" in c["detail"]

    def test_stuck_result_names_them_too(self):
        run = {"total": 1, "succeeded": 0, "dead_lettered": 0, "flagged_held": 3}
        c = ha.check_capture_queue([run, run, run])
        assert c["status"] == ha.FAILING and "3 flagged" in c["detail"]

    def test_no_held_items_adds_nothing(self):
        c = ha.check_capture_queue([{"total": 1, "succeeded": 1}])
        assert "flagged" not in c["detail"]
