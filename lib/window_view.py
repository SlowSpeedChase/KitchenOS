"""The window read model: seven days from a start date, as plain JSON.

Every read-only page and tool that shows "today + 6 days" reads this one
payload, so they cannot disagree about which days, meals or weeks are in the
window. Storage stays keyed by ISO week; each day carries the week that owns
it so a caller can address a write.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

_MEAL_ORDER = ("breakfast", "lunch", "snack", "dinner")


def parse_start(raw: str | None) -> date:
    """'YYYY-MM-DD' or 'today' -> date. None/'' -> today().

    ValueError on anything else, and when start + 6 days overflows.
    """
    from lib.today import today
    raw = (raw or "").strip()
    if not raw or raw == "today":
        start = today()
    else:
        start = date.fromisoformat(raw)  # ValueError on anything else
    try:
        start + timedelta(days=6)
    except OverflowError as exc:
        raise ValueError("start date too late") from exc
    return start


def window_payload(start: date, vault_path: Path, recipes_dir: Path) -> dict:
    """Seven days from ``start``, JSON-safe. Never raises FileNotFoundError."""
    from lib import print_week
    from lib.today import today

    dates = print_week.window_dates(start)
    try:
        packet = print_week.build_window_packet(
            start, vault_path, recipes_dir, include_tasks=False, include_recipes=False)
    except FileNotFoundError:
        packet = None

    by_date = {d["date"]: d for d in (packet or {}).get("days", [])}
    days = []
    for d in dates:
        iso = d.isoformat()
        src = by_date.get(iso) or {}
        slots = src.get("slots") or {}
        meals = [{"meal": meal, **item}
                 for meal in _MEAL_ORDER for item in slots.get(meal, [])]
        days.append({
            "date": iso,
            "day": print_week._DAY_NAMES[d.weekday()],
            "week": d.strftime("%G-W%V"),
            "meals": meals,
            "totals": src.get("macros"),
        })

    return {
        "start": start.isoformat(),
        "today": today().isoformat(),
        "label": print_week.format_window_label(dates),
        "dates": [d.isoformat() for d in dates],
        "planned": packet is not None,
        "week_sources": (packet or {}).get("week_sources", {}),
        "targets": (packet or {}).get("targets", {}),
        "days": days,
        "warnings": (packet or {}).get("warnings", []),
    }


def _meal_line(meal: dict) -> str:
    """One meal as a line the weekly note's own syntax would use."""
    label = f"**{meal['meal'].capitalize()}:** "
    name = " ".join(str(meal.get("name", "")).replace("[", "").replace("]", "").split())
    kind = meal.get("kind", "recipe")
    if kind == "recipe":
        text = f"[[{name}]]"
    elif kind == "meal":
        text = f"[[Meal: {name}]]"  # a bundle: note_view renders it as plain text
    else:
        text = name
    servings = meal.get("servings") or 1
    if servings != 1:
        text += f" x{servings:g}"
    return label + text


def window_day_markdown(day: dict) -> str:
    """One day of the window: a heading, its meals, or a note that none are planned."""
    d = date.fromisoformat(day["date"])
    lines = [f"## {day['day']} {d.strftime('%b')} {d.day}", ""]
    if day["meals"]:
        for meal in day["meals"]:
            lines += [_meal_line(meal), ""]
    else:
        lines += ["_Nothing planned_", ""]
    return "\n".join(lines)


def window_markdown(payload: dict) -> str:
    """The window as the narrow markdown ``note_view.render`` understands."""
    return "\n".join(window_day_markdown(d) for d in payload["days"])
