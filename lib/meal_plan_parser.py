"""Parse meal plan markdown files.

Extracts recipe links from weekly meal plan files for calendar generation.
"""

import math
import re
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple, Optional

from lib import note_buttons


class MealEntry(NamedTuple):
    """A recipe or meal reference in a meal plan with optional servings multiplier.

    `kind` is either "recipe" (a normal `[[Recipe]]` link) or "meal"
    (a `[[Meal: Bundle]]` link that expands to multiple sub-recipes).
    `sub_recipes` is empty for recipe entries; populated by `flatten_to_recipes()`
    for meal entries.
    ``for_others``: the ledger's week note marked this dish as made for other
    people. ``eaten`` is then what the user eats (often 0); None means ``servings``.
    ``leftover``: servings of a dish cooked at another slot, so nothing to cook here.
    """
    name: str
    servings: float = 1.0
    kind: str = "recipe"
    sub_recipes: tuple = ()
    for_others: bool = False
    eaten: Optional[float] = None
    leftover: bool = False


# week_view's line under a dish made for other people.
_FOR_OTHERS = re.compile(r"\n> For others: [\d.]+(?: · You eat: ([\d.]+))?")
# week_view's suffix on servings of a dish cooked at another slot.
_LEFTOVER = re.compile(r"\s*\(leftover\b")


def fmt_mult(x: float) -> str:
    """Format a multiplier: whole numbers without a decimal point."""
    x = float(x)
    return str(int(x)) if x == int(x) else f"{x:g}"


def get_week_start_date(year: int, week: int) -> date:
    """Get the Monday of a given ISO week."""
    # ISO week 1 contains Jan 4
    jan4 = date(year, 1, 4)
    # Find Monday of week 1
    week1_monday = jan4 - timedelta(days=jan4.weekday())
    # Add weeks
    return week1_monday + timedelta(weeks=week - 1)


def extract_meals_for_day(section: str, *, all_entries: bool = False) -> dict:
    """Extract references from the four recognized meal slots in a day.

    Args:
        section: Markdown section for a single day
        all_entries: Return a list per slot instead of its first entry.

    Returns:
        Slot dict of MealEntry/None, or lists (empty when absent) with all_entries.
    """
    meals = {slot: [] if all_entries else None
             for slot in ('breakfast', 'lunch', 'snack', 'dinner')}

    for meal_type in ['breakfast', 'lunch', 'snack', 'dinner']:
        pattern = rf'###\s+{meal_type}\s*\n(.*?)(?=###|\Z)'
        match = re.search(pattern, section, re.IGNORECASE | re.DOTALL)
        if match:
            content = match.group(1).strip()
            # Match either `[[Recipe]]` or `[[Meal: Bundle Name]]`, with optional xN
            for link_match in re.finditer(r'\[\[(Meal:\s*)?([^\]]+)\]\]\s*(?:x([\d.]+))?', content):
                kind = "meal" if link_match.group(1) else "recipe"
                name = link_match.group(2).strip()
                servings = float(link_match.group(3)) if link_match.group(3) else 1.0
                mark = _FOR_OTHERS.match(content, link_match.end())
                entry = MealEntry(
                    name=name, servings=servings, kind=kind, for_others=bool(mark),
                    eaten=float(mark.group(1) or 0) if mark else None,
                    leftover=bool(_LEFTOVER.match(content, link_match.end())))
                if all_entries:
                    meals[meal_type].append(entry)
                else:
                    meals[meal_type] = entry
                    break

    return meals


def sub_multiplier(outer: float, sub_servings) -> float:
    """Effective multiplier for one sub-recipe of a meal placed at ``outer`` scale.

    The single authority on this arithmetic. Two callers walk meal bundles and
    both need the same answer — :func:`flatten_to_recipes` here, and
    ``shopping_list_generator.extract_recipe_links`` — and they shipped as
    independent copies that both truncated ``1.5`` to ``1``. Keep it one rule:
    a fractional sub-serving that the planner honours but the shopping list
    rounds down is a silent under-buy at the store.

    A missing, unparseable or non-positive ``sub_servings`` counts as 1.0 —
    matching ``meal_loader``'s forgiving read of the same field.
    """
    try:
        sub = float(sub_servings)
    except (TypeError, ValueError):
        sub = 1.0
    if not math.isfinite(sub) or sub <= 0:
        sub = 1.0
    return float(outer) * sub


def flatten_to_recipes(entries, meals_dir: Optional[Path] = None) -> list[MealEntry]:
    """Expand any meal entries to their sub-recipes; pass recipe entries through.

    Multiplies the outer entry's `servings` through to each sub-recipe's
    own per-sub-recipe `servings` override. Unknown meal references (file
    missing) are emitted as-is so callers can surface a warning.

    Accepts a single `MealEntry`, a list of them, or `None` (returns []).
    """
    if entries is None:
        return []
    if isinstance(entries, MealEntry):
        entries = [entries]

    # Lazy import to avoid pulling meal_loader unless we hit a meal entry
    _loader = None

    flat: list[MealEntry] = []
    for entry in entries:
        if entry is None:
            continue
        if entry.kind != "meal":
            flat.append(entry)
            continue
        if _loader is None:
            from lib import meal_loader as _loader  # noqa: WPS433
        meal = _loader.load_meal(entry.name, meals_dir=meals_dir)
        if meal is None or not meal.sub_recipes:
            flat.append(entry)
            continue
        for sub in meal.sub_recipes:
            flat.append(
                MealEntry(
                    name=sub.recipe,
                    servings=sub_multiplier(entry.servings, sub.servings),
                    kind="recipe",
                )
            )
    return flat


def insert_recipe_into_meal_plan(content: str, day: str, meal: str, recipe_name: str) -> str:
    """Insert a recipe wikilink into a meal plan at the specified day and meal slot.

    Args:
        content: Full markdown content of meal plan file
        day: Day name (e.g. "Monday") - case insensitive
        meal: Meal type (e.g. "Dinner") - case insensitive
        recipe_name: Recipe name to insert as [[wikilink]]

    Returns:
        Updated markdown content

    Raises:
        ValueError: If day or meal section not found
    """
    day_title = day.strip().title()
    meal_title = meal.strip().title()

    # Find the day section
    day_pattern = rf'(## {day_title}\s+\([^)]+\))'
    day_match = re.search(day_pattern, content, re.IGNORECASE)
    if not day_match:
        raise ValueError(f"Day '{day_title}' not found in meal plan")

    # Find the meal subsection within the day section
    day_start = day_match.start()

    # Find the meal header after this day
    meal_pattern = rf'(### {meal_title})\s*\n'
    meal_match = re.search(meal_pattern, content[day_start:], re.IGNORECASE)
    if not meal_match:
        raise ValueError(f"Meal '{meal_title}' not found under {day_title}")

    # Position right after the meal header line (first \n after ### Meal)
    header_line_end = day_start + meal_match.start() + len(meal_match.group(1)) + 1
    insert_pos = header_line_end

    # Find the next section header (### or ##) after the meal header
    next_section = re.search(r'^###?\s', content[insert_pos:], re.MULTILINE)
    if next_section:
        section_end = insert_pos + next_section.start()
    else:
        section_end = len(content)

    # Get existing content in this slot
    existing = content[insert_pos:section_end].strip()

    # Build the new content for this slot
    if existing:
        new_slot = f"{existing}\n[[{recipe_name}]]\n"
    else:
        new_slot = f"[[{recipe_name}]]\n"

    # Replace the slot content
    return content[:insert_pos] + new_slot + content[section_end:]


def parse_meal_plan(content: str, year: int, week: int, *, all_entries: bool = False) -> list[dict]:
    """Parse meal plan markdown into structured day data.

    Args:
        content: Full markdown content of meal plan file
        year: ISO year
        week: ISO week number
        all_entries: Opt in to every entry per meal slot; default keeps the
            historical first-entry shape used by mutation/import callers.

    Returns:
        List of 7 dicts, one per day, with keys:
            - date: datetime.date
            - day: str (Monday, Tuesday, etc.)
            - breakfast: str or None
            - lunch: str or None
            - dinner: str or None
    """
    days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    week_start = get_week_start_date(year, week)
    result = []

    for i, day_name in enumerate(days):
        day_date = week_start + timedelta(days=i)

        # Find this day's section
        pattern = rf'##\s+{day_name}\s+\([^)]+\)(.*?)(?=##\s+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|\Z)'
        match = re.search(pattern, content, re.IGNORECASE | re.DOTALL)

        meals = {slot: [] if all_entries else None
                 for slot in ('breakfast', 'lunch', 'snack', 'dinner')}
        if match:
            meals = extract_meals_for_day(match.group(0), all_entries=all_entries)

        result.append({
            'date': day_date,
            'day': day_name,
            **meals
        })

    return result


def eaten_days(days: list[dict]) -> list[dict]:
    """An ``all_entries`` parse reduced to what the user eats.

    Returns the one-entry-per-slot shape: only the first entry the user eats is
    kept, any later dish in the slot is dropped. An ordinary dish keeps its
    ``xN`` as ``servings``. A dish made for others has ``servings`` set to what
    the user eats of it, and when that is nothing it does not hide the next dish.
    """
    out = []
    for day in days:
        row = dict(day)
        for slot in ("breakfast", "lunch", "snack", "dinner"):
            eaten = (e if e.eaten is None else e._replace(servings=e.eaten)
                     for e in day[slot] if e.eaten is None or e.eaten > 0)
            row[slot] = next(eaten, None)
        out.append(row)
    return out


def rebuild_meal_plan_markdown(week: str, days: list[dict]) -> str:
    """Rebuild meal plan markdown from structured data.

    Args:
        week: Week identifier like '2026-W09'
        days: List of 7 day dicts, each with keys:
            day, date (ISO string), breakfast, lunch, dinner
            Meal values are None or {"name": str, "servings": int}

    Returns:
        Complete meal plan markdown string
    """
    parts = week.split("-W")
    year = int(parts[0])
    week_num = int(parts[1])

    day_dates = [date.fromisoformat(d["date"]) for d in days]
    start_date = day_dates[0]
    end_date = day_dates[6]

    def fmt_date(d):
        return d.strftime("%b %-d")

    def fmt_meal(meal_data):
        if meal_data is None:
            return ""
        name = meal_data["name"]
        servings = meal_data.get("servings", 1)
        kind = meal_data.get("kind", "recipe")
        link = f"[[Meal: {name}]]" if kind == "meal" else f"[[{name}]]"
        if float(servings) != 1:
            return f"{link} x{fmt_mult(servings)}"
        return link

    lines = [
        f"# Meal Plan - {fmt_date(start_date)} - {fmt_date(end_date)}, {year}",
        "",
        *note_buttons.shopping_list(week),
        "",
    ]

    for day_data in days:
        d = date.fromisoformat(day_data["date"])
        day_name = day_data["day"]
        lines.append(f"## {day_name} ({fmt_date(d)})")
        lines.append("### Breakfast")
        lines.append(fmt_meal(day_data.get("breakfast")))
        lines.append("### Lunch")
        lines.append(fmt_meal(day_data.get("lunch")))
        lines.append("### Snack")
        lines.append(fmt_meal(day_data.get("snack")))
        lines.append("### Dinner")
        lines.append(fmt_meal(day_data.get("dinner")))
        lines.append("### Notes")
        lines.append("")
        lines.append("")

    return "\n".join(lines)
