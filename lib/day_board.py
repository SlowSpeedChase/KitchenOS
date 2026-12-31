"""The day board: seven day rows from a start date, and the moves made on them.

One job: decide where each serving goes. Storage stays keyed by ISO week; this
module reads the weeks a window touches and addresses every tile by
``(cook_id, date, meal)``, so the page never handles placement ids.

Spec: docs/superpowers/specs/2026-12-30-day-board-design.md
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from lib import inventory_db, serving_ledger

#: Dish types that sit on the counter. Everything else is a meal that freezes.
#: Only 11 of 498 recipes carry ``freezes_well``, so the flag cannot decide alone.
COUNTER_TYPES = frozenset({
    "dessert", "snack", "bread", "drink", "sauce", "dip", "salad",
    "sauce or dressing",
})

_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday",
              "Friday", "Saturday", "Sunday")


def iso_week(day: date) -> str:
    return day.strftime("%G-W%V")


def keeps(recipe: str, recipes_dir: Path) -> str:
    """``"freeze"`` when leftovers get a Freeze button, ``"counter"`` when they
    just sit on hand. ``freezes_well`` wins; otherwise ``dish_type`` decides; a
    recipe with no file or no type is treated as a meal."""
    from lib.recipe_parser import parse_recipe_file
    front = {}
    try:
        path = Path(recipes_dir) / f"{recipe}.md"
        if path.exists():
            front = parse_recipe_file(path.read_text(encoding="utf-8"))["frontmatter"]
    except Exception:
        front = {}
    flag = front.get("freezes_well")
    if isinstance(flag, bool):
        return "freeze" if flag else "counter"
    dish = str(front.get("dish_type") or "").strip().lower()
    return "counter" if dish in COUNTER_TYPES else "freeze"


def _cook_view(cook: dict, recipes_dir: Path) -> dict:
    return {
        "id": cook["id"], "recipe": cook["recipe"], "week": cook["week"],
        "date": cook.get("date"), "meal": cook.get("meal"),
        "scale": cook["scale"], "servings_produced": cook["servings_produced"],
        "cooked_at": cook.get("cooked_at"), "left": cook["unassigned"],
        "keeps": keeps(cook["recipe"], recipes_dir),
    }


def board(start: date, recipes_dir: Path) -> dict:
    """Seven days from ``start``, JSON-safe."""
    from lib import print_week, week_view
    from lib.today import today

    dates = [start + timedelta(days=i) for i in range(7)]
    isos = [d.isoformat() for d in dates]
    weeks = list(dict.fromkeys(iso_week(d) for d in dates))

    cooks: dict[int, dict] = {}
    tiles: dict[str, list] = {iso: [] for iso in isos}
    piled: set[int] = set()
    for week in weeks:
        # Rows arrive in date order, and the weeks are in order, so the first
        # tile seen for a cook is its earliest in the window: the pill goes there.
        for row in serving_ledger.planned_meals_for_week(week):
            if row["date"] not in tiles:
                continue
            cook = cooks.get(row["cook_id"]) or serving_ledger.get_cook(row["cook_id"])
            if cook is None:        # deleted between the two reads
                continue
            cooks[cook["id"]] = cook
            first = cook["id"] not in piled and cook["unassigned"] > 0
            if first:
                piled.add(cook["id"])
            tiles[row["date"]].append({
                "cook_id": cook["id"], "recipe": cook["recipe"],
                "date": row["date"], "meal": row["meal"],
                "count": float(row["count"]), "cook_day": bool(row["anchor"]),
                "cooked": bool(cook.get("cooked_at")), "pile": first,
            })

    # Food cooked before the window has no tile, so its pill would vanish.
    # It ages out by itself: only this window's weeks and the week before.
    on_hand: list[int] = []
    for week in dict.fromkeys([iso_week(start - timedelta(days=7)), *weeks]):
        for cook in serving_ledger.cooks_for_week(week):
            if cook["id"] in cooks or cook["unassigned"] <= 0:
                continue
            if cook.get("date") and cook["date"] >= isos[0]:
                continue
            cooks[cook["id"]] = cook
            on_hand.append(cook["id"])
    on_hand.sort(key=lambda cid: (cooks[cid].get("date") or "", cid))

    legacy: dict[str, list] = {iso: [] for iso in isos}
    for week in weeks:
        for meal in week_view.markdown_meals(week):
            if meal["date"] in legacy:
                legacy[meal["date"]].append(
                    {key: meal[key] for key in ("meal", "name", "kind", "servings")})

    frozen = [{"cook_id": row["cook_id"], "recipe": row["recipe"],
               "count": float(row["count"])}
              for row in serving_ledger.freezer_contents()]

    return {
        "start": isos[0],
        "today": today().isoformat(),
        "dates": isos,
        "label": print_week.format_window_label(dates),
        "prev": (start - timedelta(days=7)).isoformat(),
        "next": (start + timedelta(days=7)).isoformat(),
        "days": [{"date": iso, "day": _DAY_NAMES[d.weekday()], "week": iso_week(d),
                  "tiles": tiles[iso], "legacy_meals": legacy[iso]}
                 for d, iso in zip(dates, isos)],
        "cooks": {str(cid): _cook_view(cook, recipes_dir) for cid, cook in cooks.items()},
        "on_hand": on_hand,
        "freezer": {"count": round(sum(item["count"] for item in frozen), 3),
                    "items": frozen},
    }


# --- moves -----------------------------------------------------------------

def target_dates(target: dict) -> list[str]:
    """The dates a move's target names. A route needs them before the move,
    to convert a hand-edited week first."""
    kind = (target or {}).get("kind")
    if kind == "day":
        return [target["date"]] if target.get("date") else []
    if kind == "spread":
        return [d for d in (target.get("dates") or []) if d]
    return []


def weeks_touched(cook: dict, extra_dates=()) -> set[str]:
    """Every ISO week whose view changes when this cook or its servings move."""
    weeks = {cook["week"]}
    for placement in cook.get("placements") or []:
        if placement.get("destination") == "slot" and placement.get("date"):
            weeks.add(iso_week(date.fromisoformat(placement["date"])))
    for iso in extra_dates:
        weeks.add(iso_week(date.fromisoformat(iso)))
    return weeks


def _day_text(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day.strftime('%a %b')} {day.day}"


def _servings(count: float) -> str:
    return f"{count:g} serving" + ("" if count == 1 else "s")


def _number(count) -> float:
    if count is None:
        raise ValueError("Say how many servings to move.")
    number = float(count)
    if number <= 0:
        raise ValueError("Say how many servings to move.")
    return number


def _placement(cook: dict, destination: str, day=None, meal=None):
    for placement in cook["placements"]:
        if (placement["destination"], placement["date"], placement["meal"]) == \
                (destination, day, meal) and placement["count"] > 0:
            return placement
    return None


def _apply(cook: dict, source: dict, target: dict, count) -> str:
    """Run one gesture through the ledger. Returns the status line."""
    ledger = serving_ledger
    cook_id, name = cook["id"], cook["recipe"]
    from_kind, to_kind = source.get("kind"), (target or {}).get("kind")
    meal_default = cook.get("meal") or "dinner"

    if from_kind == "tile":
        day, meal = source.get("date"), source.get("meal")
        here = _placement(cook, "slot", day, meal)
        is_cook_day = (cook.get("date"), cook.get("meal")) == (day, meal)
        if to_kind == "day":
            to_day, to_meal = target.get("date"), target.get("meal") or meal
            if not to_day:
                raise ValueError("A day needs a date.")
            if (to_day, to_meal) == (day, meal):
                raise ValueError("That is where it already is.")
            if is_cook_day and not cook.get("cooked_at"):
                ledger.move_cook(cook_id, to_day, to_meal, allow_week_change=True)
                return f"Moved {name} to {_day_text(to_day)}"
            if here is None:
                raise ValueError("Nothing on this tile to move.")
            ledger.move_servings(here["id"], here["count"], "slot", to_day, to_meal)
            return f"Moved {_servings(here['count'])} of {name} to {_day_text(to_day)}"
        if to_kind in ("freezer", "bin", "pile"):
            if here is None:
                raise ValueError("Nothing on this tile to move.")
            if to_kind == "freezer":
                ledger.move_servings(here["id"], here["count"], "freezer")
                return f"Froze {_servings(here['count'])} of {name}"
            if to_kind == "bin":
                ledger.move_servings(here["id"], here["count"], "trash")
                return f"Binned {_servings(here['count'])} of {name}"
            ledger.delete_placement(here["id"])
            return f"Took {name} off {_day_text(day)}"

    elif from_kind == "pile":
        if to_kind == "spread":
            dates = target_dates(target)
            if not dates:
                raise ValueError("Pick at least one day.")
            if len(dates) > cook["unassigned"]:
                raise ledger.OverplacementError(
                    f"Only {cook['unassigned']:g} left, not enough for {len(dates)} days.")
            for day in dates:
                ledger.add_placement(cook_id, "slot", 1.0, day, meal_default)
            return f"Put {name} on {len(dates)} days, 1 a day"
        number = _number(count)
        if to_kind == "day":
            if not target.get("date"):
                raise ValueError("A day needs a date.")
            ledger.add_placement(cook_id, "slot", number, target["date"],
                                 target.get("meal") or meal_default)
            return f"Put {_servings(number)} of {name} on {_day_text(target['date'])}"
        if to_kind == "freezer":
            ledger.add_placement(cook_id, "freezer", number)
            return f"Froze {_servings(number)} of {name}"
        if to_kind == "bin":
            ledger.add_placement(cook_id, "trash", number)
            return f"Binned {_servings(number)} of {name}"

    elif from_kind == "freezer":
        frozen = _placement(cook, "freezer")
        if frozen is None:
            raise ValueError("None of that is in the freezer.")
        number = _number(count)
        if to_kind == "day":
            if not target.get("date"):
                raise ValueError("A day needs a date.")
            ledger.move_servings(frozen["id"], number, "slot", target["date"],
                                 target.get("meal") or meal_default)
            return f"Put {_servings(number)} of {name} on {_day_text(target['date'])}"
        if to_kind == "bin":
            ledger.move_servings(frozen["id"], number, "trash")
            return f"Binned {_servings(number)} of {name}"

    raise ValueError(f"cannot move {from_kind} to {to_kind}")


def _snapshot(cook_id: int):
    from lib.command import log
    conn = inventory_db.connect()
    try:
        return log.snap_cook(conn, cook_id)
    finally:
        conn.close()


def move(source: dict, target: dict, count=None) -> dict:
    """Apply one board gesture and describe how to undo it.

    The undo record is the one ``lib.command.executor.undo`` accepts, so the
    board's Undo is the command bar's Undo: restore "before", refuse when the
    cook no longer matches "after". Any failure restores the cook exactly, so
    a spread that fails on its third day leaves no half-spread behind.
    """
    from lib.command import log

    cook_id = int((source or {}).get("cook_id") or 0)
    cook = serving_ledger.get_cook(cook_id)
    if cook is None:
        raise LookupError(f"cook {cook_id} not found")
    weeks = weeks_touched(cook, target_dates(target))
    before = _snapshot(cook_id)
    try:
        label = _apply(cook, source, target, count)
    except (ValueError, sqlite3.Error):
        with inventory_db.write_transaction() as conn:
            log.restore_cook(conn, cook_id, before)
        raise
    return {
        "label": label,
        "recipe": cook["recipe"],
        "weeks": weeks,
        "undo": {"cooks": {str(cook_id): {"before": before, "after": _snapshot(cook_id)}},
                 "inventory": None, "weeks": sorted(weeks),
                 "recipes": [cook["recipe"]]},
    }
