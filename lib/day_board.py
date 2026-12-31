"""The day board: seven day rows from a start date, and the moves made on them.

One job: decide where each serving goes. Storage stays keyed by ISO week; this
module reads the weeks a window touches and addresses every tile by
``(cook_id, date, meal)``, so the page never handles placement ids.

Spec: docs/superpowers/specs/2026-12-30-day-board-design.md
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from lib import serving_ledger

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
