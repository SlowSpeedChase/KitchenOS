#!/usr/bin/env python3
"""Keep the Obsidian vault in Obsidian Sync without the desktop app.

    install    install the pinned obsidian-headless
    login      sign in to Obsidian (asks for the password itself; nothing is stored here)
    rehearse   download the cloud copy into a spare folder and report the differences
    connect    back up, then link the live vault (does not start syncing)
    run        guard, then sync continuously (the LaunchAgent runs this)
    check      put right edited or stale notes, refresh Home, daily backup, parity check, and one Reminder per outage
    status     print the parity check

See docs/OPERATIONS.md, "com.kitchenos.vault-sync".
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import generated_notes, health_assertions, home_note, paths, vault_sync  # noqa: E402

#: Beta software holding delete rights over the vault: upgrade on purpose, after
#: re-checking the facts listed in lib/vault_sync.py.
OB_VERSION = "0.0.14"
BASE = Path.home() / "Library/Application Support/KitchenOS Sync"
OB = BASE / "node_modules/obsidian-headless/cli.js"
REHEARSAL = BASE / "rehearsal"
BACKUPS = BASE / "backups"
LAST_GOOD = BASE / "last-good.json"
ALERT_STATE = BASE / "alert.json"
DEVICE = "KitchenOS Mac mini"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        sys.exit("node was not found on PATH")
    return node


def _ob(*args: str) -> None:
    """Run ob attached to this terminal, so it can ask for passwords directly."""
    if not OB.exists():
        sys.exit("obsidian-headless is not installed. Run: scripts/vault_sync.py install")
    subprocess.run([_node(), str(OB), *args], check=True)


def install(_args) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    subprocess.run(["npm", "install", "--prefix", str(BASE), "--no-fund", "--no-audit",
                    "--save-exact", f"obsidian-headless@{OB_VERSION}"], check=True)
    _ob("--version")


def login(_args) -> None:
    _ob("login")
    _ob("sync-list-remote")


def rehearse(args) -> None:
    live = paths.vault_root()
    if vault_sync.find_link(live):
        sys.exit("The live vault is already connected, so a rehearsal would share its state.")
    # ob keeps one state per cloud vault. Unlinking on the way out matters: left behind,
    # the live vault would start from the rehearsal's record and read every
    # cloud-only file as "deleted here", removing it from the cloud.
    if vault_sync.find_link(REHEARSAL):
        _ob("sync-unlink", "--path", str(REHEARSAL))
    shutil.rmtree(REHEARSAL, ignore_errors=True)
    REHEARSAL.mkdir(parents=True)
    _ob("sync-setup", "--vault", args.vault, "--path", str(REHEARSAL),
        "--device-name", f"{DEVICE} (rehearsal)")
    try:
        _ob("sync-config", "--path", str(REHEARSAL), "--mode", "pull-only")
        _ob("sync", "--path", str(REHEARSAL))
        link = vault_sync.find_link(REHEARSAL)
        diff = vault_sync.compare(live, vault_sync.cloud_hashes(link))
    finally:
        _ob("sync-unlink", "--path", str(REHEARSAL))
    report = BASE / "rehearsal-report.json"
    report.write_text(json.dumps(vars(diff), indent=2, ensure_ascii=False))
    print(f"\nOnly in the cloud (would come back): {len(diff.only_cloud)}")
    for rel in diff.only_cloud[:40]:
        print(f"  {rel}")
    print(f"Only on this Mac (would upload):     {len(diff.only_local)}")
    print(f"Different (newest wins):             {len(diff.different)}")
    print(f"\nNothing in the live vault was changed. Full list: {report}")


def connect(args) -> None:
    live = paths.vault_root()
    if not (BASE / "rehearsal-report.json").exists():
        sys.exit("Run rehearse first.")
    if vault_sync.find_link(live):
        sys.exit("The live vault is already connected.")
    if vault_sync.find_link(REHEARSAL):
        sys.exit("A rehearsal is still linked. Run rehearse again before connecting.")
    problem = vault_sync.refusal(live, _last_good())
    if problem:
        sys.exit(f"Refusing to connect: {problem}")
    print(f"Backed up to {vault_sync.backup(live, BACKUPS)}")
    _ob("sync-setup", "--vault", args.vault, "--path", str(live), "--device-name", DEVICE)
    print("Connected. Nothing has synced yet; the LaunchAgent starts it.")


def _last_good():
    try:
        return json.loads(LAST_GOOD.read_text())["recipes"]
    except (OSError, ValueError, KeyError):
        return None


def run(_args) -> None:
    live = paths.vault_root()
    problem = vault_sync.refusal(live, _last_good())
    if not problem and not vault_sync.find_link(live):
        problem = "the vault is not connected to Obsidian Sync (run connect)"
    if problem:
        # Exit non-zero and let launchd retry: check raises the alert.
        sys.exit(f"{time.strftime('%F %T')} Not syncing: {problem}")
    LAST_GOOD.write_text(json.dumps({"recipes": vault_sync.recipe_count(live)}))
    sys.stdout.flush()
    node = _node()
    os.execv(node, [node, str(OB), "sync", "--continuous", "--path", str(live)])


def _refresh_home(live: Path) -> None:
    """Home shows the plan, the pantry and new recipes; every source changes separately, so
    it is refreshed here rather than from each of them."""
    try:
        problem = vault_sync.refusal(live, _last_good())
        if problem:
            print(f"Home skipped: {problem}")
        elif changed := home_note.write():
            print(f"Home refreshed: {changed} file(s)")
    except Exception as e:  # noqa: BLE001 - must not stop the parity check below
        print(f"Warning: Home refresh failed: {e}")


def _restore_edited(live: Path) -> None:
    try:
        if vault_sync.refusal(live, _last_good()):
            return  # _refresh_home reports it
        if names := generated_notes.restore_edited():
            print(f"Notes put right: {', '.join(names)}")
    except Exception as e:  # noqa: BLE001 - must not stop the parity check below
        print(f"Warning: edited notes were not checked: {e}")


def check(_args) -> None:
    live = paths.vault_root()
    _restore_edited(live)
    _refresh_home(live)
    if not list(BACKUPS.glob(f"vault-{date.today().isoformat()}T*.tar.gz")):
        try:
            # Never rotate good backups out in favour of a damaged vault.
            problem = vault_sync.refusal(live, _last_good())
            print(f"Backup skipped: {problem}" if problem
                  else f"Backed up to {vault_sync.backup(live, BACKUPS)}")
        except OSError as e:
            print(f"Warning: backup failed: {e}")
    result = health_assertions.check_vault_sync(live)
    print(f"{time.strftime('%F %T')} {result['status']}: {result['detail']}")

    def deliver(text):
        from lib.reminders import add_to_reminders
        add_to_reminders([text], list_name="KitchenOS")

    vault_sync.alert_if_needed(result, ALERT_STATE, deliver)


def status(_args) -> None:
    result = health_assertions.check_vault_sync(paths.vault_root())
    print(f"{result['status']}: {result['detail']}")
    if result["fix"]:
        print(result["fix"])
    sys.exit(0 if result["status"] == health_assertions.OK else 1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for fn in (install, login, rehearse, connect, run, check, status):
        p = sub.add_parser(fn.__name__)
        p.set_defaults(fn=fn)
        if fn in (rehearse, connect):
            p.add_argument("--vault", default="KitchenOS", help="cloud vault name or id")
    args = ap.parse_args()
    try:
        args.fn(args)
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)


if __name__ == "__main__":
    main()
