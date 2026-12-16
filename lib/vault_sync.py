"""Is the copy of the vault in Obsidian Sync the same as the one on this Mac?

The server writes the vault directly, so the Mac's copy is always current. It reaches
other devices only through Obsidian Sync, which stopped when the desktop app was closed in
October 2026 and reported nothing for two months. ``obsidian-headless`` ("ob") now does
that job unattended; this module decides whether it is *working*, not merely running.

Facts read from the obsidian-headless 0.0.14 source (its docs do not state them). Re-check
them before changing the pinned version in ``scripts/vault_sync.py``:

- State lives in ``~/.obsidian-headless/sync/<vault id>/``: ``config.json`` names the local
  folder, ``state.db`` table ``server_files`` holds the SHA-256 of every cloud file.
- ``<vault>/.obsidian/.sync.lock`` has its mtime refreshed every second while it runs.
- Anything under a dot name is skipped. ``.json`` and other unknown types are skipped
  unless "unsupported" is switched on; leave it off (task sidecars are the server's).
- After the first sync, a file missing locally is deleted from the cloud. ``refusal``
  exists so an empty or unmounted vault cannot empty the cloud copy.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tarfile
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

_SYNCED_SUFFIXES = frozenset(
    ".md .canvas .base .bmp .png .jpg .jpeg .gif .svg .webp .avif .mp3 .wav .m4a .3gp "
    ".flac .ogg .oga .opus .mp4 .webm .ogv .mov .mkv .pdf".split())

#: The lock is refreshed every second; two minutes allows a restart or a sleeping disk.
HEARTBEAT_MAX_AGE_S = 120

#: A file this new may simply not have been uploaded yet.
UPLOAD_GRACE_S = 600

#: Consecutive failing checks before alerting, so a reboot does not send a Reminder.
ALERT_AFTER = 2


def sync_home() -> Path:
    """Where ob keeps its state. ``KITCHENOS_SYNC_HOME`` overrides it for tests."""
    raw = os.environ.get("KITCHENOS_SYNC_HOME")
    return Path(raw) if raw else Path.home() / ".obsidian-headless"


def syncable(rel: str) -> bool:
    parts = rel.split("/")
    if any(p.startswith(".") for p in parts):
        return False
    return Path(parts[-1]).suffix.lower() in _SYNCED_SUFFIXES


def _key(rel: str) -> str:
    """ob normalises paths to NFC with plain spaces; macOS may hand back NFD."""
    return unicodedata.normalize("NFC", rel.replace(" ", " ").replace(" ", " "))


def find_link(vault: Path, home: Optional[Path] = None) -> Optional[Path]:
    """ob's state directory for this vault, or None when it was never set up."""
    target = Path(vault).resolve()
    for config in sorted((Path(home) if home else sync_home()).glob("sync/*/config.json")):
        try:
            linked = json.loads(config.read_text(encoding="utf-8"))["vaultPath"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if Path(linked).resolve() == target:
            return config.parent
    return None


def cloud_hashes(link: Path) -> dict[str, str]:
    """path -> SHA-256 for every file the cloud holds, as ob last recorded it."""
    db = sqlite3.connect(f"file:{link / 'state.db'}?mode=ro", uri=True, timeout=5)
    try:
        rows = db.execute("SELECT data FROM server_files").fetchall()
    finally:
        db.close()
    out = {}
    for (data,) in rows:
        row = json.loads(data)
        if not row.get("folder") and not row.get("deleted") and syncable(row["path"]):
            out[_key(row["path"])] = row.get("hash") or ""
    return out


def local_files(vault: Path) -> dict[str, Path]:
    vault = Path(vault)
    out = {}
    for folder, dirs, names in os.walk(vault):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(vault).as_posix()
            if syncable(rel):
                out[_key(rel)] = path
    return out


@dataclass
class Differences:
    only_cloud: list[str] = field(default_factory=list)
    only_local: list[str] = field(default_factory=list)
    different: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.only_cloud or self.only_local or self.different)


def compare(vault: Path, cloud: dict[str, str], grace_s: float = 0) -> Differences:
    """Every file that is not identical in both places.

    Local files changed within ``grace_s`` are left out: they may be mid-upload.
    """
    local = local_files(vault)
    out = Differences(only_cloud=sorted(set(cloud) - set(local)))
    cutoff = time.time() - grace_s
    for rel, path in sorted(local.items()):
        try:
            if grace_s and path.stat().st_mtime > cutoff:
                continue
            if rel not in cloud:
                out.only_local.append(rel)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != cloud[rel]:
                out.different.append(rel)
        except FileNotFoundError:
            continue  # Replaced or removed while we were walking.
    return out


def heartbeat_age(vault: Path) -> Optional[float]:
    """Seconds since the sync job last proved it was alive, or None."""
    try:
        return max(0.0, time.time() - (Path(vault) / ".obsidian/.sync.lock").stat().st_mtime)
    except OSError:
        return None


def recipe_count(vault: Path) -> int:
    return len(list((Path(vault) / "Recipes").glob("*.md")))


def refusal(vault: Path, last_good: Optional[int]) -> Optional[str]:
    """Why sync must not start, or None. See the module docstring on deletions."""
    vault = Path(vault)
    if not (vault / "Recipes").is_dir():
        return f"the vault or its Recipes folder is missing: {vault}"
    count = recipe_count(vault)
    if count == 0:
        return f"the vault has no recipes: {vault}"
    if last_good and count < last_good / 2:
        return (f"the vault has {count} recipes but had {last_good} at the last start; "
                "syncing now could delete the rest from every device")
    return None


def backup(vault: Path, dest: Path, keep: int = 14) -> Path:
    """Write a complete ``vault-<time>.tar.gz`` and keep the newest ``keep``."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"vault-{datetime.now():%Y-%m-%dT%H-%M-%S-%f}.tar.gz"
    partial = out.with_suffix(".partial")
    try:
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(vault, arcname="vault",
                    filter=lambda i: None if i.name.endswith("/.sync.lock") else i)
        partial.rename(out)
    finally:
        partial.unlink(missing_ok=True)
    for old in sorted(dest.glob("vault-*.tar.gz"))[:-keep]:
        old.unlink()
    return out


def alert_if_needed(check: dict, state_file: Path, deliver: Callable[[str], None]) -> bool:
    """Send one message per outage. A failed send is retried on the next check."""
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        state = {}
    sent = False
    if check["status"] == "failing":
        state = {"failures": state.get("failures", 0) + 1, "alerted": state.get("alerted", False)}
        if state["failures"] >= ALERT_AFTER and not state["alerted"]:
            try:
                deliver(f"Obsidian is not up to date: {check['detail']}. "
                        "Open KitchenOS System Health for the fix.")
                state["alerted"] = sent = True
            except Exception as e:  # noqa: BLE001 - unattended; retried next run
                print(f"Warning: could not send the alert: {e}")
    elif check["status"] == "ok":
        state = {"failures": 0, "alerted": False}
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state))
    return sent
