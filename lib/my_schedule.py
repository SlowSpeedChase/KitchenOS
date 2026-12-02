"""The user's week for planning meals: cook/prep time per day + fixed commitments.

Two sources, merged per day:

- ``My Schedule.md`` (vault, hand-written): ``cook_minutes_mon`` … ``cook_minutes_sun``
  in the frontmatter, and a "Fixed commitments" bullet list in the body for
  regular things that aren't on the calendar.
- The planning-calendar snapshot already synced from Apple Calendar
  (``lib.planning_calendar``): timed events with a ``firm``/``flexible`` role —
  gym and swim sessions live there. The snapshot is only trusted while fresh
  (< 6 h old); a stale one is reported, not silently used.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Optional

import yaml

from lib import paths

FILENAME = "My Schedule.md"
DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_DAYS = 14


def load_file() -> dict:
    """{'cook_minutes': {mon: int|None, …}, 'commitments': [str], 'found': bool}."""
    p = paths.vault_root() / FILENAME
    out = {"cook_minutes": {k: None for k in DAY_KEYS}, "commitments": [], "found": p.exists()}
    if not p.exists():
        return out
    text = p.read_text(encoding="utf-8")
    fm, body = {}, text
    if text.startswith("---\n") and (end := text.find("\n---", 4)) != -1:
        try:
            fm = yaml.safe_load(text[4:end]) or {}
        except yaml.YAMLError:
            fm = {}
        body = text[end + 4:]
    for k in DAY_KEYS:
        try:
            v = fm.get(f"cook_minutes_{k}") if isinstance(fm, dict) else None
            out["cook_minutes"][k] = int(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            pass
    in_section = False
    for line in body.splitlines():
        if line.startswith("#"):
            in_section = "commitment" in line.lower()
            continue
        s = line.strip()
        if in_section and s.startswith(("- ", "* ")):
            item = s[2:].strip()
            if item and not item.startswith("("):
                out["commitments"].append(item)
    return out


def _calendar(dates: list[date]) -> dict:
    """Events per ISO date from the planning-calendar snapshot (fresh only)."""
    from lib.planning_calendar import read_week
    weeks = sorted({f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}" for d in dates})
    by_day: dict[str, list] = {d.isoformat(): [] for d in dates}
    meta = {"fresh": False, "synced_at": None, "coverage_end": None, "error": None}
    for wk in weeks:
        try:
            data = read_week(wk)
        except Exception as exc:  # calendar is optional context; never fail the schedule
            meta["error"] = f"calendar unavailable: {exc.__class__.__name__}"
            continue
        meta.update(fresh=data.get("fresh", False), synced_at=data.get("synced_at"),
                    coverage_end=data.get("coverage_end"))
        for e in data.get("events", []):
            start = datetime.fromisoformat(e["start"].replace("Z", "+00:00")).astimezone()
            end = datetime.fromisoformat(e["end"].replace("Z", "+00:00")).astimezone()
            day = start.date().isoformat()
            if day not in by_day:
                continue
            by_day[day].append({
                "title": e.get("title", ""), "role": e.get("role"), "all_day": e.get("all_day", False),
                "workout": is_workout(e.get("title", "")),
                "start": None if e.get("all_day") else start.strftime("%H:%M"),
                "end": None if e.get("all_day") else end.strftime("%H:%M"),
            })
    for events in by_day.values():
        events.sort(key=lambda ev: (not ev["all_day"], ev["start"] or ""))
    return {"days": by_day, **meta}


def get_schedule(start: Optional[str] = None, days: int = 7) -> dict:
    s = date.fromisoformat(start) if start else date.today()
    days = max(1, min(int(days or 7), MAX_DAYS))
    dates = [s + timedelta(days=i) for i in range(days)]
    f = load_file()
    cal = _calendar(dates)
    return {
        "schedule_file": FILENAME if f["found"] else None,
        "standing_commitments": f["commitments"],
        "calendar_fresh": cal["fresh"], "calendar_synced_at": cal["synced_at"],
        "calendar_error": cal["error"],
        "days": [{
            "date": d.isoformat(), "weekday": d.strftime("%A"),
            "cook_minutes": f["cook_minutes"][DAY_KEYS[d.weekday()]],
            "events": cal["days"][d.isoformat()],
        } for d in dates],
    }


_GYM_RE = re.compile(r"\b(gym|lift|lifting|swim|workout|training|run)\b", re.I)


def is_workout(title: str) -> bool:
    return bool(_GYM_RE.search(title or ""))
