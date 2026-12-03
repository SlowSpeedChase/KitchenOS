"""The login agent that opens the native Mac app (never opens the real one)."""
import os
import plistlib
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "launch_mac_app.sh"
SHIM = REPO / "ops" / "agents" / "KitchenOS · Mac App"


def _run(tmp_path, *, app_exists=True, open_status=0):
    app = tmp_path / "Kitchen OS Test.app"
    if app_exists:
        app.mkdir()
    calls = tmp_path / "calls"
    fake = tmp_path / "open"
    fake.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{calls}"\nexit {open_status}\n')
    fake.chmod(0o755)
    env = {**os.environ, "KITCHENOS_MAC_APP": str(app), "KITCHENOS_OPEN_BIN": str(fake)}
    result = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True)
    return result, app, calls


def test_opens_the_app_in_the_background(tmp_path):
    result, app, calls = _run(tmp_path)
    assert result.returncode == 0
    assert calls.read_text().splitlines() == ["-g", "-a", str(app)]


def test_missing_app_fails_without_calling_open(tmp_path):
    result, _, calls = _run(tmp_path, app_exists=False)
    assert result.returncode != 0
    assert "app not found" in result.stdout
    assert not calls.exists()


def test_failed_open_is_a_failure_so_launchd_retries(tmp_path):
    result, _, _ = _run(tmp_path, open_status=7)
    assert result.returncode != 0
    assert "open failed (7)" in result.stdout


def test_plist_runs_the_named_shim_at_login_and_retries_only_failures():
    plist = plistlib.loads((REPO / "ops" / "com.kitchenos.mac-app.plist").read_bytes())
    assert plist["Label"] == "com.kitchenos.mac-app"
    assert [Path(a).name for a in plist["ProgramArguments"]] == [SHIM.name]
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert os.access(SHIM, os.X_OK)
