"""The ship check records a pass only for a clean tree whose two suites pass."""
import json
import subprocess
from pathlib import Path

import pytest

from scripts import deploy_api as deploy
from scripts import ship_check as sc

SHA = "a" * 40


def make_runner(*, dirty="", unit=0, e2e=0, calls=None):
    def runner(args):
        if calls is not None:
            calls.append(args)
        if args[:1] == ["git"] and "rev-parse" in args:
            return subprocess.CompletedProcess(args, 0, SHA + "\n", "")
        if args[:1] == ["git"] and "status" in args:
            return subprocess.CompletedProcess(args, 0, dirty, "")
        code = e2e if "tests/e2e" in args else unit
        return subprocess.CompletedProcess(args, code, "", "")
    return runner


def test_a_clean_passing_commit_is_recorded(tmp_path):
    path = sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner())
    assert path == deploy.record_path(tmp_path, SHA)
    assert json.loads(path.read_text())["result"] == "passed"
    assert deploy.has_passed(tmp_path, SHA)


def test_both_suites_run_and_the_browser_suite_is_selected(tmp_path):
    calls = []
    sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(calls=calls))
    pytest_calls = [c for c in calls if "pytest" in c]
    assert len(pytest_calls) == 2
    assert pytest_calls[1][-4:] == ["tests/e2e", "-m", "e2e", "-q"]


def test_uncommitted_changes_are_refused(tmp_path):
    with pytest.raises(sc.ShipCheckFailed, match="uncommitted"):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(dirty=" M api_server.py\n"))
    assert not deploy.record_path(tmp_path, SHA).exists()


@pytest.mark.parametrize("failing", [{"unit": 1}, {"e2e": 1}])
def test_a_failing_suite_leaves_no_record(tmp_path, failing):
    with pytest.raises(sc.ShipCheckFailed):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(**failing))
    assert not deploy.has_passed(tmp_path, SHA)


def test_a_failure_removes_an_older_pass_for_the_same_commit(tmp_path):
    sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner())
    with pytest.raises(sc.ShipCheckFailed):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), make_runner(e2e=1))
    assert not deploy.has_passed(tmp_path, SHA)


def test_head_moving_during_the_suites_is_refused(tmp_path):
    heads = iter([SHA, "b" * 40])

    def runner(args):
        if args[:1] == ["git"] and "rev-parse" in args:
            return subprocess.CompletedProcess(args, 0, next(heads) + "\n", "")
        return make_runner()(args)
    with pytest.raises(sc.ShipCheckFailed, match="HEAD moved"):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), runner)
    assert not deploy.record_path(tmp_path, SHA).exists()


def test_the_tree_going_dirty_during_the_suites_is_refused(tmp_path):
    states = iter(["", " M api_server.py\n"])

    def runner(args):
        if args[:1] == ["git"] and "status" in args:
            return subprocess.CompletedProcess(args, 0, next(states), "")
        return make_runner()(args)
    with pytest.raises(sc.ShipCheckFailed, match="changed while"):
        sc.ship_check(Path("/src"), tmp_path, Path("/py"), runner)
    assert not deploy.record_path(tmp_path, SHA).exists()


def test_pytest_addopts_is_not_passed_to_the_suites(monkeypatch):
    seen = {}

    def fake_run(args, **kwargs):
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    monkeypatch.setenv("KITCHENOS_NO_LLM", "1")
    monkeypatch.setattr(sc.subprocess, "run", fake_run)
    sc.run(["/py", "-m", "pytest"])
    assert "PYTEST_ADDOPTS" not in seen["env"]
    assert seen["env"]["KITCHENOS_NO_LLM"] == "1"
