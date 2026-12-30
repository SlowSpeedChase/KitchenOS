"""The window read model: seven days from a start date, as plain JSON.

Every read-only page and tool that shows "today + 6 days" reads this one
payload, so they cannot disagree about which days, meals or weeks are in the
window. Storage stays keyed by ISO week; each day carries the week that owns
it so a caller can address a write.
"""
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote

_MEAL_ORDER = ("breakfast", "lunch", "snack", "dinner")


def parse_start(raw: str | None) -> date:
    """'YYYY-MM-DD' or 'today' -> date. None/'' -> today().

    ValueError on anything else, when the window (or the ISO weeks it touches,
    which storage and the ledger key on) runs past the calendar, and for years
    before 1000 (a week id needs a four-digit year).
    """
    from lib.today import today
    raw = (raw or "").strip()
    if not raw or raw == "today":
        start = today()
    else:
        start = date.fromisoformat(raw)  # ValueError on anything else
    if start.year < 1000:
        raise ValueError("start date too early")
    try:
        end = start + timedelta(days=6)
        end + timedelta(days=6 - end.weekday())  # the last touched week's Sunday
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
        meals = [{"meal": meal, "for_others": False, **item}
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


def _meal_html(meal: dict) -> str:
    """One meal as the markup ``note_view`` produces for ``**Meal:** [[Recipe]]``.

    Built here rather than through note_view's wikilink syntax because that
    syntax cannot carry every recipe name: ``]]`` ends the link, ``|`` starts a
    label and ``*`` is bold. Escaping the name and encoding the href directly
    keeps the visible text and the link target exactly the stored name, and the
    href matches the meal calendar's ``encodeURIComponent`` one.
    """
    label = f"<strong>{escape(str(meal['meal']).capitalize())}:</strong> "
    name = str(meal.get("name") or "")
    kind = meal.get("kind", "recipe")
    if kind == "recipe" and name.strip():
        text = f'<a class="wl" href="/recipe/{quote(name, safe="")}">{escape(name)}</a>'
    else:
        # A bundle has no page of its own, plain text is plain text, and a
        # blank name has nothing to link to.
        text = escape(name)
    servings = meal.get("servings", 1)
    if meal.get("for_others"):
        from lib import for_others
        text += f" ({for_others.tag(servings)})"
    elif servings is not None and servings != 1:
        text += f" x{servings:g}"
    return f"<p>{label}{text}</p>"


def window_day_html(day: dict) -> str:
    """One day of the window: a heading, its meals, or a note that none are planned."""
    d = date.fromisoformat(day["date"])
    parts = [f"<h2>{escape(day['day'])} {d.strftime('%b')} {d.day}</h2>"]
    if day["meals"]:
        parts += [_meal_html(m) for m in day["meals"]]
    else:
        parts.append("<p>Nothing planned</p>")
    return "\n".join(parts)
