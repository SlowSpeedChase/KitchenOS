"""The batch importer's give-up file (``dead_letter.json``).

One reader/writer, shared by ``batch_extract`` (writes), the API (clears a
record when a link is imported by hand) and ``/recent`` (reads). Every read is
tolerant: a missing, unreadable, non-UTF-8 or non-list file is "no records",
never an exception. A *write* never overwrites a bad file silently — it moves
it aside to ``dead_letter.json.corrupt-<timestamp>`` first.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


def norm_url(url) -> str:
    """Key for comparing links: trimmed, no trailing slash."""
    return str(url or "").strip().rstrip("/")


def _load(path: Path):
    """Return (items, ok). ok is False when the file exists but is unusable."""
    try:
        items = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], True
    except (OSError, ValueError):  # JSONDecodeError and UnicodeDecodeError
        return [], False
    if not isinstance(items, list):
        return [], False
    return items, True


def read(path) -> list:
    """Records in the file; empty for anything unusable. Never raises, never moves files."""
    return _load(path)[0]


def _quarantine(path: Path) -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        os.replace(path, path.with_name(f"{path.name}.corrupt-{stamp}"))
    except OSError:
        pass


def _read_for_write(path: Path) -> list:
    items, ok = _load(path)
    if not ok:
        _quarantine(path)
    return items


def _write(path: Path, items: list) -> None:
    if not items:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _is(item, url) -> bool:
    return isinstance(item, dict) and norm_url(item.get("url")) == norm_url(url)


def add(path, entry: dict) -> dict:
    """Add a record, replacing any earlier one for the same URL. May raise OSError."""
    path = Path(path)
    items = [i for i in _read_for_write(path) if not _is(i, entry.get("url"))]
    items.append(entry)
    _write(path, items)
    return entry


def set_flagged(path, url, flagged: bool) -> bool:
    """Record whether the reminder was flagged. Best effort; never raises."""
    path = Path(path)
    try:
        items = _read_for_write(path)
        hit = False
        for i in items:
            if _is(i, url):
                i["flagged"] = bool(flagged)
                hit = True
        if hit:
            _write(path, items)
        return hit
    except Exception:
        return False


def clear_url(path, url) -> bool:
    """Drop the record for ``url``. Best effort; never raises. True if one was removed."""
    path = Path(path)
    try:
        items, ok = _load(path)
        if not ok:
            return False
        kept = [i for i in items if not _is(i, url)]
        if len(kept) == len(items):
            return False
        _write(path, kept)
        return True
    except Exception:
        return False
