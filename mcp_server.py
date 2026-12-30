#!/usr/bin/env python3
"""KitchenOS MCP Server.

One set of tools, two servers:

- **Local** (``python mcp_server.py``): stdio, for Claude Desktop on this Mac.
  Every tool, including the Mac-only ``create_things_task`` and the legacy
  ``update_meal_plan``.
- **Remote** (``remote_mcp_server.py``): Streamable HTTP behind OAuth, for
  claude.ai / Claude app custom connectors. ``REMOTE_TOOLS`` only.

Every kitchen tool is a thin formatter over ``lib/mcp_tools.py``, which calls the
KitchenOS HTTP API on loopback. The personal tools (targets, schedule, food log)
format ``lib/food_log.py`` / ``lib/my_schedule.py``, which own their vault notes.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from datetime import date
import json

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from lib.mcp_tools import (
    check_api_health,
    extract_recipe as _extract_recipe,
    save_recipe as _save_recipe,
    search_recipes as _search_recipes,
    get_recipe as _get_recipe,
    set_pairings as _set_pairings,
    get_meal_plan as _get_meal_plan,
    get_meal_window as _get_meal_window,
    day_macros as _day_macros,
    update_meal_plan as _update_meal_plan,
    generate_shopping_list as _generate_shopping_list,
    send_to_reminders as _send_to_reminders,
    apple_integration_status as _apple_integration_status,
    set_default_reminders_list as _set_default_reminders_list,
    create_things_task as _create_things_task,
    add_to_inventory as _add_to_inventory,
    list_inventory as _list_inventory,
    remove_from_inventory as _remove_from_inventory,
    update_inventory_item as _update_inventory_item,
    use_it_up as _use_it_up,
    cook_recipe as _cook_recipe,
    find_recipes_by_ingredients as _find_recipes_by_ingredients,
    cook_now as _cook_now,
    get_saved_shopping_list as _get_saved_shopping_list,
    preview_shopping_list as _preview_shopping_list,
    set_shopping_item_checked as _set_shopping_item_checked,
    _list_version,
    add_shopping_item as _add_shopping_item,
    refresh_stale_living_list as _refresh_stale_living_list,
)

API_DOWN_MSG = (
    "ERROR: KitchenOS API server is not running at localhost:5001. "
    "Nothing was saved. Start it with: launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist"
)


def _week(week: str | None) -> str:
    """The given list key, or the current ISO week ("2026-W49").

    "rolling" is the next-7-days list; it passes through unchanged because the
    API alone knows what today is.
    """
    if week:
        week = week.strip()
        return "rolling" if week.lower() == "rolling" else week
    iso = date.today().isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _label(week: str) -> str:
    """How a list key reads in a reply: the ISO week, or "next 7 days"."""
    return "next 7 days" if week == "rolling" else week


def _stale_note(note: str | None) -> str:
    """The reply's last line when a stale next-7-days list could not be rebuilt."""
    return f"\nNote: this next-7-days list was {note}." if note else ""


def _require_api() -> str | None:
    """Return error message if API is down, None if healthy."""
    if not check_api_health():
        return API_DOWN_MSG
    return None


# Extraction runs a full pipeline (fetch, transcript, local LLM) and can take
# minutes — longer than MCP clients wait for a tool call (the Inspector gives up
# at 60 s). It runs on a worker; the tool waits EXTRACT_WAIT_S, then reports it
# as still running. The API's own 5-minute subprocess timeout still bounds it.
EXTRACT_WAIT_S = 45
_extract_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="extract")


def _extract_message(result: dict) -> str:
    if result.get("status") == "success":
        return f"Recipe saved: {result['recipe']}"
    if result.get("status") == "exists":
        return f"Recipe already in the library: {result['recipe']}. Nothing new was saved."
    msg = result.get("message", "Unknown error")
    # Older API builds reported a duplicate as an error carrying only library
    # warnings; the API now answers "exists" itself (above), so this stays only
    # as a fallback for a release that predates it.
    if "Warning" in msg and "Error" not in msg and "Traceback" not in msg:
        return ("Extraction finished without saving a new recipe — most likely it is already "
                "in the library. Check with search_recipes.")
    return f"Error: {msg}"


def extract_recipe(url: str) -> str:
    """Extract a recipe from a YouTube, Instagram or recipe-page URL and save it to the vault.

    Can take a few minutes. If it isn't done within ~45 seconds this returns
    "still extracting"; it keeps running, and the recipe then shows up in
    search_recipes.

    Args:
        url: Video or recipe page URL (e.g., https://www.youtube.com/watch?v=abc123)
    """
    if err := _require_api():
        return err
    future = _extract_pool.submit(_extract_recipe, url)
    try:
        return _extract_message(future.result(timeout=EXTRACT_WAIT_S))
    except FuturesTimeout:
        return (f"Still extracting {url} in the background (this can take up to 5 minutes). "
                "Check search_recipes in a few minutes to see the saved recipe.")


def save_recipe(
    recipe_name: str,
    ingredients: list[dict],
    instructions: list[dict],
    description: str = "",
    servings: int = 4,
    cuisine: str = None,
    protein: str = None,
    dish_type: str = None,
    difficulty: str = None,
    prep_time: str = None,
    cook_time: str = None,
    pairs_with: list[str] = None,
) -> str:
    """Save a recipe to KitchenOS from structured data.

    Use this when a recipe comes up in conversation (not from YouTube).

    Args:
        recipe_name: Name of the recipe
        ingredients: List of ingredients, each with keys: amount, unit, item
        instructions: List of steps, each with keys: step (number), text, time (optional)
        description: Brief description of the dish
        servings: Number of servings
        cuisine: Cuisine type (e.g., Italian, Mexican)
        protein: Main protein (e.g., chicken, beef, tofu)
        dish_type: Type of dish (e.g., main, side, dessert)
        difficulty: easy, medium, or hard
        prep_time: Prep time string (e.g., "15 min")
        cook_time: Cook time string (e.g., "30 min")
        pairs_with: Exact names of saved recipes that go with this one (e.g. sides).
            An unknown name saves nothing. Leave out to keep an existing recipe's pairings.
    """
    if err := _require_api():
        return err
    data = {
        "recipe_name": recipe_name,
        "description": description,
        "servings": servings,
        "cuisine": cuisine,
        "protein": protein,
        "dish_type": dish_type,
        "difficulty": difficulty,
        "prep_time": prep_time,
        "cook_time": cook_time,
        "ingredients": ingredients,
        "instructions": instructions,
    }
    if pairs_with is not None:
        data["pairs_with"] = pairs_with
    result = _save_recipe(data)
    if result.get("status") == "success":
        return f"Recipe saved: {result['recipe_name']}"
    return f"Error: {result.get('error', 'Unknown error')}"


def search_recipes(
    query: str = None,
    cuisine: str = None,
    protein: str = None,
    ingredient: str = None,
    limit: int = 50,
) -> str:
    """Search the KitchenOS recipe library.

    All filters are optional and combine. With no filters, lists recipes.

    Args:
        query: Text to match against recipe names (e.g., "chili")
        cuisine: Filter by cuisine (e.g., Italian, Indian)
        protein: Filter by protein (e.g., chicken, beef)
        ingredient: Only recipes whose ingredient list mentions this (e.g., "chickpea")
        limit: Max recipes to list (default 50)
    """
    if err := _require_api():
        return err
    results = _search_recipes(query=query, cuisine=cuisine, protein=protein, ingredient=ingredient)
    if not results:
        return "No recipes found matching your criteria."
    lines = []
    for r in results[:max(1, limit)]:
        bits = [b for b in (r.get("cuisine"), r.get("protein"), r.get("dish_type"), r.get("total_time")) if b]
        lines.append(f"- {r['name']}" + (f" ({', '.join(str(b) for b in bits)})" if bits else ""))
    more = f"\n…and {len(results) - limit} more; narrow the search." if len(results) > limit else ""
    return f"Found {len(results)} recipes:\n" + "\n".join(lines) + more


def get_recipe(name: str) -> str:
    """Get full details of a specific recipe, including pairs_with: the recipes
    that go with it (pairs_with_missing lists any no longer in the library).

    Args:
        name: Recipe name (e.g., "Butter Chicken")
    """
    if err := _require_api():
        return err
    result = _get_recipe(name)
    if "error" in result:
        return f"Error: {result['error']}"
    return json.dumps(result, indent=2)


def set_pairings(recipe: str, pairs_with: list[str]) -> str:
    """Set which recipes go with a recipe, usually the sides for a main.

    Replaces the whole list: to add one, call get_recipe first and pass its
    pairs_with plus the new name. An empty list clears it. One-way: the side's
    own recipe is not changed. If any name is unknown, nothing is written.

    Args:
        recipe: exact recipe name (use search_recipes if unsure).
        pairs_with: exact names of the recipes that go with it.
    """
    if err := _require_api():
        return err
    name, msg = _exact_recipe(recipe)
    if msg:
        return f"Not changed: {msg}"
    result = _set_pairings(name, pairs_with)
    if "error" in result:
        return f"Not changed: {result['error']}"
    if not result["pairs_with"]:
        return f"{name} has no pairings now."
    return f"{name} pairs with: {'; '.join(result['pairs_with'])}"


def get_meal_plan(week: str = None, start: str = None) -> str:
    """View the meal plan for a whole ISO week, or for the next seven days.

    Use start="today" for today plus the six days after it (it can span two
    ISO weeks). Use week for one whole ISO week. Give one of them, not both.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
        start: First day of a seven-day window: "YYYY-MM-DD" or "today".
    """
    if start and week:
        return "Error: give either week or start, not both"
    if err := _require_api():
        return err
    if start:
        result = _get_meal_window(start.strip())
        if "error" in result:
            return f"Error: {result['error']}"
        return json.dumps(result, indent=2)
    week = _week(week)
    result = _get_meal_plan(week)
    if "error" in result:
        return f"Error: {result['error']}"
    # Per-day totals against the whole-day targets, from the one source
    # (GET /api/day-macros), in plain words ("~" = includes a rough estimate).
    days = (_day_macros(week=week) or {}).get("days") or {}
    estimates = {d: day["text"] for d, day in sorted(days.items()) if day.get("text")}
    if estimates and isinstance(result, dict):
        result["nutrition_by_day"] = estimates
    return json.dumps(result, indent=2)


def update_meal_plan(week: str, days: list[dict]) -> str:
    """Update the meal plan for a given week.

    Each day should have: day, date, breakfast, lunch, dinner.
    Each meal is either null or {name: "Recipe Name", servings: 1}.

    Args:
        week: Week identifier (e.g., "2026-W11")
        days: List of day objects with meal assignments
    """
    if err := _require_api():
        return err
    result = _update_meal_plan(week, days)
    if result.get("status") == "saved":
        return f"Meal plan saved for {week}"
    return f"Error: {result.get('error', 'Unknown error')}"


def generate_shopping_list(week: str = None) -> str:
    """Generate (and save) the week's shopping/grocery list from its meal plan.

    week="rolling" builds the next-7-days list (today plus six days) instead.

    Compares the plan against inventory; items already on hand are listed for
    review, not to buy. Every staple (see list_staples) whose inventory is
    below par is added as a manual row tagged "fallback". Regenerating keeps
    manual rows and checked state.

    Args:
        week: ISO week, e.g. "2026-W49", or "rolling" for the next-7-days list
            (today plus six days). Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _generate_shopping_list(week)
    if result.get("success"):
        msg = f"Shopping list generated: {result['item_count']} items from {len(result.get('recipes', []))} recipes"
        if week == "rolling" and result.get("label"):
            msg += f" for {result['label']}"
        if result.get("fallback_count"):
            msg += f" (incl. {result['fallback_count']} below-par staples tagged fallback)"
        return msg
    return f"Error: {result.get('error', 'Unknown error')}"


def send_to_reminders(week: str = None) -> str:
    """Send the shopping list for a week to Apple Reminders.

    Uses the list picked for that week, otherwise the saved default. With neither,
    returns the user's list names and sends nothing: ask which one to use, then
    call set_default_reminders_list. The next-7-days list (week="rolling") cannot
    be sent to Reminders yet; that is reported as an error.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _send_to_reminders(week)
    if result.get("needs_list"):
        return (f"{result['error']} Nothing was sent.\n{_reminders_lists(result['lists'])}\n"
                "Choose one with set_default_reminders_list, then send again.")
    if result.get("success") and result.get("native"):
        target = result.get("list") or "Reminders"
        if not result["queued"]:
            return f"{target} is up to date for {week}; nothing left to send."
        return (f"Queued {result['queued']} change(s) for {target} ({week}). The Mac app "
                "delivers them; delivery is not yet confirmed.")
    if result.get("success"):
        return f"Sent {result['items_sent']} items to Reminders (skipped {result.get('items_skipped', 0)} already checked)"
    return f"Error: {result.get('error', 'Unknown error')}"


def _reminders_lists(names) -> str:
    if not names:
        return "The Mac app has not reported any Reminders lists; open KitchenOS on the Mac."
    return "Reminders lists:\n" + "\n".join(f"- {name}" for name in names)


def get_default_reminders_list() -> str:
    """Show the default Apple Reminders list for shopping, and the available lists."""
    if err := _require_api():
        return err
    status = _apple_integration_status()
    if status.get("error"):
        return f"Error: {status['error']}"
    default = status.get("defaults", {}).get("shopping")
    head = (f"Default Reminders list: {default['title']}" if default
            else "No default Reminders list is set.")
    names = [d["title"] for d in status.get("destinations", {}).get("shopping", [])]
    return f"{head}\n{_reminders_lists(names)}"


def set_default_reminders_list(name: str) -> str:
    """Set the Apple Reminders list every week's shopping list goes to by default.

    A list picked for one week in the Mac app still wins for that week, and weeks
    already sent keep their list. Sends nothing by itself.

    Args:
        name: Name of an existing Reminders list (case-insensitive exact match).
    """
    if err := _require_api():
        return err
    result = _set_default_reminders_list(name)
    if result.get("default"):
        return f"Default Reminders list is now {result['default']['title']}."
    return f"Error: {result.get('error', 'Unknown error')}"


def add_to_inventory(items: list[dict], trip: dict = None) -> str:
    """Add items to the kitchen inventory. Optionally record the shopping trip
    so prices land in the price-history ledger.

    Use this after parsing a receipt photo or grocery email. Each item dict
    should have:
        - name: Normalized item name (e.g., "Whole milk", not "GV WHL MLK")
        - quantity: Numeric quantity (default 1)
        - unit: Unit of measure (gal, lb, oz, ct, etc.)
        - category: produce, dairy, meat, seafood, pantry, frozen, bakery,
                    beverages, household, other
        - location: fridge, freezer, pantry, counter, other (default pantry)
        - purchased: Date in YYYY-MM-DD format (optional)
        - expires: YYYY-MM-DD, only if the user gave one. Otherwise leave it
                   out: it is filled in, and frozen food gets a longer date.
        - source: receipt, manual, or claude (default claude)
        - notes: Optional context (e.g., raw receipt line)
        - unit_price: price per unit in dollars (optional, e.g. 5.49)
        - line_total: total dollars for the line (optional)

    Items matching by (name, unit, location) merge — quantities sum.

    Args:
        items: List of item dicts.
        trip: Optional dict — include when parsing a receipt with visible
            prices so they land in the price-history ledger:
            - date: YYYY-MM-DD
            - store: e.g. "HEB"
            - total: receipt grand total in dollars
            - source_id: any stable id for dedup (e.g. "photo-<date>-<store>")
            - source: "photo" (default)
    """
    if err := _require_api():
        return err
    result = _add_to_inventory(items, trip=trip)
    if result.get("status") == "ok":
        return (
            f"Inventory updated: {result['added']} added, "
            f"{result['merged']} merged ({result['total']} total)"
        )
    return f"Error: {result.get('message', result.get('error', 'Unknown error'))}"


def list_inventory(category: str = None, location: str = None) -> str:
    """List items in the kitchen inventory.

    Args:
        category: Filter by category (produce, dairy, meat, etc.)
        location: Filter by location (fridge, freezer, pantry, etc.)
    """
    if err := _require_api():
        return err
    items = _list_inventory(category=category, location=location)
    if not items:
        return "No items in inventory matching those filters."
    lines = []
    for it in items:
        lines.append(
            f"- {it.get('name')}: {it.get('quantity')} {it.get('unit', '')} "
            f"({it.get('category')}, {it.get('location')})"
        )
    return f"{len(items)} items:\n" + "\n".join(lines)


def remove_from_inventory(name: str, location: str = None) -> str:
    """Remove an item from inventory (e.g., when used up).

    Args:
        name: Item name
        location: Optional location to disambiguate
    """
    if err := _require_api():
        return err
    result = _remove_from_inventory(name, location=location)
    status = result.get("status")
    if status == "removed":
        return f"Removed {name} from inventory"
    if status == "not_found":
        return f"Item not found: {name}"
    return f"Error: {result.get('message', 'Unknown error')}"


def update_inventory_item(
    name: str, quantity: float, location: str = None
) -> str:
    """Update the quantity of an inventory item.

    Args:
        name: Item name
        quantity: New quantity (e.g., 0.5 for half-used)
        location: Optional location to disambiguate
    """
    if err := _require_api():
        return err
    result = _update_inventory_item(name, quantity, location=location)
    status = result.get("status")
    if status == "updated":
        return f"Updated {name} to {quantity}"
    if status == "not_found":
        return f"Item not found: {name}"
    return f"Error: {result.get('message', 'Unknown error')}"


def create_things_task(title: str, notes: str = None) -> str:
    """Create a task in Things 3 for KitchenOS follow-up.

    Use this for reminders like "Review new recipe", "Meal plan next week", etc.

    Args:
        title: Task title
        notes: Optional notes (can include links)
    """
    result = _create_things_task(title, notes=notes)
    return f"Things task created: {result['title']}"


def use_it_up(limit: int = 10) -> str:
    """Suggest recipes to cook that use up food about to expire, to avoid waste.

    Answers "what can I make to use up what's expiring?". Staples (milk, butter,
    flour, …) are excluded; only at-risk perishables are considered.

    Args:
        limit: Max number of recipe suggestions to return (default 10)
    """
    if err := _require_api():
        return err
    data = _use_it_up(limit=limit)
    at_risk = data.get("at_risk", [])
    suggestions = data.get("suggestions", [])
    if not at_risk:
        return "Nothing expiring soon — your fridge is in good shape. ✅"

    risk_lines = "\n".join(
        f"  - {r['name']} ({r['status']}, expires {r['expires']})" for r in at_risk
    )
    if not suggestions:
        return f"At risk:\n{risk_lines}\n\nNo recipes in your library use these — time to improvise."
    cook_lines = "\n".join(
        f"  - {s['recipe']} — uses {', '.join(u['name'] for u in s['uses'])}"
        for s in suggestions
    )
    return f"At risk ({len(at_risk)}):\n{risk_lines}\n\nCook these to use them up:\n{cook_lines}"


def cook_recipe(recipe: str, servings: float = 1.0) -> str:
    """Mark a recipe as cooked — subtract its ingredients from the inventory.

    Use when the user says they made/cooked a recipe, so partial-package
    leftovers stay accurate. Staples (milk, butter, flour…) are not decremented.

    Args:
        recipe: Recipe name (matches the recipe file, e.g. "Ham Cheddar Biscuits")
        servings: Batch multiplier if more than the base recipe was made (default 1)
    """
    if err := _require_api():
        return err
    r = _cook_recipe(recipe, servings=servings)
    if r.get("error"):
        return f"Error: {r['error']}"
    # Report all four buckets, not just `consumed`. Since the container gate
    # landed, `use_recorded` is the dominant outcome by an order of magnitude
    # (453 ingredient lines across 89 rows, against 19 decrements), so reading
    # only `consumed` would answer "Nothing to decrement" for almost every cook
    # that did in fact touch the inventory — the same defect the web toast had.
    consumed = r.get("consumed", [])
    used = r.get("use_recorded", [])
    untracked = r.get("not_tracked", [])
    staples = r.get("skipped_staples", [])

    if not (consumed or used or untracked or staples):
        return f"Cooked {recipe}. Nothing tracked to decrement."

    lines = []
    for c in consumed:
        unit = c.get("unit") or ""
        if c.get("depleted"):
            lines.append(f"  - {c['item']}: used up (was {c['before']:g} {unit})")
        else:
            lines.append(f"  - {c['item']}: {c['before']:g} → {c['after']:g} {unit} left")
    if used:
        # This bucket is wider than containers: it also holds lines whose units
        # don't convert and lines whose amount wouldn't parse.
        lines.append("  - marked used, not decremented (package, or amount not "
                     "convertible): "
                     + ", ".join(u["item"] for u in used[:8])
                     + (f" +{len(used) - 8} more" if len(used) > 8 else ""))
    if untracked:
        lines.append("  - not in inventory: " + ", ".join(untracked[:8])
                     + (f" +{len(untracked) - 8} more" if len(untracked) > 8 else ""))
    if staples:
        lines.append(f"  - {len(staples)} staple(s) assumed on hand")
    # Only claim an inventory update when a quantity actually changed. With the
    # container gate in place that is the minority case, so a fixed "Updated
    # inventory" header would misreport most cooks.
    header = (f"Cooked {recipe}. Updated inventory:" if consumed
              else f"Cooked {recipe}. No quantities changed:")
    return header + "\n" + "\n".join(lines)


def find_recipes_by_ingredients(ingredients: list[str], limit: int = 15) -> str:
    """Find recipes that use the most of a given set of ingredients.

    Answers "what can I make with chicken thighs, rice and spinach?". Ranked
    by overlap; pantry staples don't count toward the score.

    Args:
        ingredients: Ingredient names (e.g., ["chicken thighs", "rice"])
        limit: Max recipes to return (default 15)
    """
    if err := _require_api():
        return err
    result = _find_recipes_by_ingredients(ingredients, limit=limit)
    if "error" in result:
        return f"Error: {result['error']}"
    matches = result.get("matches", [])
    if not matches:
        return "No recipes share those ingredients."
    return f"{len(matches)} recipes:\n" + "\n".join(
        f"- {m['name']} — shares {', '.join(m.get('shared_ingredients', []))}" for m in matches)


def cook_now(limit: int = 10) -> str:
    """Recipes you can make right now, ranked by how much is already in the kitchen.

    Grouped (Mains, Sides, Desserts…). Shows what's missing for each.

    Args:
        limit: Max recipes per group (default 10)
    """
    if err := _require_api():
        return err
    result = _cook_now(limit=limit)
    if "error" in result:
        return f"Error: {result['error']}"
    recipes = result.get("recipes", [])
    if not recipes:
        return "Nothing in the library is cookable from what's on hand."
    groups: dict[str, list[str]] = {}
    for r in recipes:
        missing = r.get("missing") or []
        need = "have everything" if not missing else "missing " + ", ".join(
            (m if isinstance(m, str) else str(m.get("name", m))) for m in missing[:5])
        flags = " ⚠️ uses expiring food" if r.get("at_risk") else ""
        groups.setdefault(r.get("group") or "Other", []).append(
            f"  - {r['recipe']} ({r.get('have', '?')}/{r.get('total', '?')}; {need}){flags}")
    return "\n".join(f"{g}:\n" + "\n".join(lines) for g, lines in groups.items())


def get_shopping_list(week: str = None) -> str:
    """Show the saved shopping/grocery list for a week, with what's checked off.

    week="rolling" shows the next-7-days list, rebuilt first if it was built
    for an earlier day.

    Every row starts with a handle "#N" (its position in the list), and the
    header carries a list_version. To tick a row when two read the same, copy
    its printed line after the checkbox into check_off_shopping_item's `item`
    (e.g. "#2 frozen potstickers (fallback)"), or pass a bare "#N" together with
    this list_version.

    Args:
        week: ISO week, e.g. "2026-W49", or "rolling" for the next-7-days list
            (today plus six days). Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    note = _refresh_stale_living_list(week)
    result = _get_saved_shopping_list(week)
    if "error" in result:
        return f"{_label(week)}: {result['error']}"
    rows = result.get("rows", [])
    if not rows:
        return f"The {_label(week)} shopping list is empty." + _stale_note(note)
    todo = [r for r in rows if not r.get("completed")]
    done = [r for r in rows if r.get("completed")]
    # #N is the row's 1-based position as the API returns it (not its place in
    # this unchecked-first printout); check_off_shopping_item takes it.
    position = {id(r): i for i, r in enumerate(rows, 1)}

    def _line(r, box):
        tag = f" ({r['tag']})" if r.get("tag") else ""
        return f"- [{box}] #{position[id(r)]} {r['text']}{tag}"

    out = [f"Shopping list {_label(week)}: {len(todo)} to buy, {len(done)} checked off "
           f"(list_version {_list_version(result)})"]
    out += [_line(r, " ") for r in todo]
    out += [_line(r, "x") for r in done]
    return "\n".join(out) + _stale_note(note)


def preview_shopping_list(week: str = None) -> str:
    """Preview what a week's meal plan needs you to buy — without saving anything.

    week="rolling" previews the next-7-days list.

    Items already in inventory are listed separately so you can verify them.

    Args:
        week: ISO week, e.g. "2026-W49", or "rolling" for the next-7-days list
            (today plus six days). Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _preview_shopping_list(week)
    if result.get("error") or result.get("success") is False:
        return f"{_label(week)}: {result.get('error', 'Unknown error')}"

    def _txt(item):
        if isinstance(item, str):
            return item
        return item.get("to_buy_display") or item.get("display") or item.get("text") or item.get("name") or str(item)

    buy = result.get("purchase_items") or result.get("items") or []
    matches = result.get("inventory_matches") or []
    out = [f"Preview for {_label(week)} (not saved): {len(buy)} to buy"]
    out += [f"- {_txt(i)}" for i in buy]
    if matches:
        out.append(f"\nAlready in inventory — verify ({len(matches)}):")
        out += [f"- {_txt(m)}" for m in matches]
    fallbacks = result.get("fallback_items") or []
    if fallbacks:
        out.append(f"\nStaples below par — would be added, tagged fallback ({len(fallbacks)}):")
        out += [f"- {f['text']}" for f in fallbacks]
    return "\n".join(out)


def check_off_shopping_item(item: str, checked: bool = True, week: str = None,
                            list_version: str = None) -> str:
    """Check off (or un-check) an item on the saved shopping list.

    week="rolling" targets the next-7-days list, rebuilt first if it was built
    for an earlier day.

    Args:
        item: The item's text as shown on the list (e.g., "4 garlic cloves"),
            or a unique part of it ("garlic"). When two rows look alike (the
            same text twice, e.g. a staple "(fallback)" row and a regular row),
            copy the row's whole printed line from get_shopping_list, after the
            checkbox: "#12 frozen potstickers" or "#2 frozen potstickers
            (fallback)". It is refused, and nothing ticked, if row 12 no longer
            reads that way. A full row id also works. Text ending in "(fallback)"
            targets only the staple-fallback row.
        checked: True to check it off, False to un-check it (default True)
        week: ISO week, e.g. "2026-W49", or "rolling" for the next-7-days list
            (today plus six days). Defaults to the current week.
        list_version: Only with a bare "#N" as item: the list_version from
            get_shopping_list's header. A bare "#N" is refused without it, or
            when the list has changed since.
    """
    if err := _require_api():
        return err
    week = _week(week)
    note = _refresh_stale_living_list(week)
    result = _set_shopping_item_checked(week, item, checked=checked, list_version=list_version)
    if "error" in result:
        def _cand(c):
            tag = f" ({c['tag']})" if c.get("tag") else ""
            return f"- {c['handle']} {c['text']}{tag} [{'checked' if c['completed'] else 'unchecked'}]"

        extra = ("\nCandidates (pass the whole '#N text' line as item):\n"
                 + "\n".join(_cand(c) for c in result["candidates"])
                 if result.get("candidates") else "")
        return f"Error: {result['error']}{extra}" + _stale_note(note)
    return (f"{'Checked off' if checked else 'Un-checked'}: {result['item']} ({_label(week)})"
            + _stale_note(note))


def add_shopping_item(item: str, week: str = None) -> str:
    """Add a one-off item to the saved shopping/grocery list (not from a recipe).

    Use for things like "paper towels" or "birthday candles". It is added as an
    unchecked manual row and survives regenerating the list. Creates the week's
    list if none is saved yet. week="rolling" adds to the next-7-days list
    (rebuilt first if it was built for an earlier day).

    Args:
        item: The item as it should appear, e.g. "paper towels" or "2 lemons".
        week: ISO week, e.g. "2026-W49", or "rolling" for the next-7-days list
            (today plus six days). Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    note = _refresh_stale_living_list(week)
    result = _add_shopping_item(week, item)
    if "error" in result:
        return f"Not added: {result['error']}" + _stale_note(note)
    return (f"Added to the {_label(week)} shopping list: {result['added']['text']}"
            + _stale_note(note))


# ----- Par staples -----
# Read/write the par_staples table directly (lib/par_staples.py), like the food
# log below: the tools are its only writer, and it keeps an unauthenticated
# write endpoint off the LAN.

def _fmt_qty(q: float) -> str:
    return f"{q:g}"


def list_staples() -> str:
    """List the staples kept always stocked, with par level and what's on hand.

    A staple below par is added to the week's shopping list (tagged "fallback")
    when the list is generated. "also counts" lists inventory items under other
    names that count toward it; change those with set_staple_match.
    """
    from lib import pantry, par_staples

    staples = par_staples.list_staples()
    if not staples:
        return "No staples set. Add one with add_staple."
    stock = pantry.load_pantry()
    out = [f"{len(staples)} staples (par level · on hand):"]
    for s in staples:
        have = par_staples.on_hand(s, stock)
        if have is None:
            status = "on hand: can't compare units"
        elif have < s["quantity"]:
            status = f"on hand {_fmt_qty(have)} — BELOW PAR"
        else:
            status = f"on hand {_fmt_qty(have)}"
        linked = f" · also counts: {', '.join(s['linked_items'])}" if s["linked_items"] else ""
        out.append(f"- {s['name']}: par {_fmt_qty(s['quantity'])} {s['unit']} [{s['category']}] · {status}{linked}")
    return "\n".join(out)


def set_staple_match(staple: str, item: str, matches: bool) -> str:
    """Say whether an inventory item counts toward a staple, or undo a wrong match.

    Use when list_staples shows a staple below par though a version of it is in
    stock ("pork gyoza" for "frozen potstickers"), or when its "also counts" list
    has something that is not really the same product. The answer is remembered
    and is never changed automatically.

    Args:
        staple: The staple's name, as shown by list_staples.
        item: The inventory item's name, as shown by list_inventory.
        matches: True if it counts toward the staple, False if it does not.
    """
    from lib import staple_links

    try:
        name = staple_links.decide(staple, item, matches)
    except ValueError as exc:
        return f"Not saved: {exc}. Use list_staples to see them."
    return f"{item} {'now counts' if matches else 'does not count'} as {name}."


def add_staple(name: str, quantity: float = 1, unit: str = "ct", category: str = "other") -> str:
    """Add a staple to keep always stocked, or change an existing staple's par.

    Args:
        name: e.g. "Greek yogurt cups". Matched to inventory by name; items
            that are the same product under another name are linked to it shortly
            after (see list_staples).
        quantity: Par level — keep at least this much on hand (default 1).
        unit: ct (default), lb, oz, gal, etc. Use the unit inventory records.
        category: produce, dairy, meat, seafood, pantry, frozen, bakery,
            beverages, household, other (default other).
    """
    from lib import par_staples, staple_links

    try:
        staple, created = par_staples.add_staple(name, quantity, unit, category)
    except ValueError as exc:
        return f"Not saved: {exc}"
    staple_links.link_pending_async()
    verb = "Added staple" if created else "Updated staple"
    return f"{verb}: {staple['name']} — par {_fmt_qty(staple['quantity'])} {staple['unit']} [{staple['category']}]"


def remove_staple(name: str) -> str:
    """Stop keeping a staple stocked. Does not touch inventory or the current list.

    Args:
        name: The staple's name (case-insensitive), as shown by list_staples.
    """
    from lib import par_staples

    try:
        removed = par_staples.remove_staple(name)
    except ValueError as exc:
        return f"Not removed: {exc}"
    if removed is None:
        return f"No staple named '{name}'. Use list_staples to see them."
    return f"Removed staple: {removed['name']}"


# ----- Nutrition targets, schedule, food log -----
# These read/write the vault directly (lib/food_log.py, lib/my_schedule.py) rather
# than via the HTTP API: the log is new, owned only by these tools, and keeping it
# off the API adds no unauthenticated write endpoint on the LAN.

def _fl():
    from lib import food_log
    return food_log


def _fmt_entry(e) -> str:
    macros = ("—" if e.calories is None else
              f"{e.calories} kcal, P {e.protein} / C {e.carbs} / F {e.fat}"
              + (f", fiber {e.fiber}" if e.fiber is not None else "") + " g")
    conf = "" if e.confidence is None else f", {e.source} conf {e.confidence:.2f}"
    bits = [f"{e.id} {e.time or '--:--'} {e.slot}: {e.food} — {macros}{conf}"]
    if e.recipe:
        bits.append(f"recipe [[{e.recipe}]]")
    if e.notes:
        bits.append(f"notes: {e.notes}")
    return " · ".join(bits)


def _fmt_day(day, targets) -> str:
    fl = _fl()
    t = day.totals()
    out = [f"{day.date.isoformat()} ({day.date.strftime('%A')})",
           fl.totals_line(t, targets)]
    out += [f"- {_fmt_entry(e)}" for e in sorted(day.entries, key=lambda e: e.time or "99:99")] or ["- (no entries)"]
    if day.notes:
        out.append("Day notes: " + "; ".join(day.notes))
    return "\n".join(out)


def _estimate_report(info: dict) -> str:
    est = info.get("fdc")
    msg = []
    if est and est.get("unmatched"):
        msg.append("FDC could not size: " + ", ".join(est["unmatched"])
                   + ". If you can estimate those, call update_food_log_entry with calories/protein/carbs/fat"
                   " (and a confidence) for this entry.")
    if info.get("recipe_missing_nutrition"):
        msg.append("That recipe has no nutrition data; pass items or an estimate.")
    return (" " + " ".join(msg)) if msg else ""


def get_nutrition_targets() -> str:
    """Daily nutrition targets: calories, protein, carbs, fat, fiber (g) and water (oz), from My Macros.md."""
    t = _fl().load_targets()
    if not any(v is not None for v in t.values()):
        return "No targets found (My Macros.md missing or empty)."
    labels = [("calories", "kcal"), ("protein", "g"), ("carbs", "g"), ("fat", "g"), ("fiber", "g"),
              ("water_oz", "oz")]
    lines = [f"- {k.replace('_oz', '')}: {t[k]} {u}" if t[k] is not None else f"- {k.replace('_oz', '')}: not set"
             for k, u in labels]
    return "Daily targets (My Macros.md):\n" + "\n".join(lines)


def get_schedule(start_date: str = None, days: int = 7) -> str:
    """Cooking/prep time available per day and fixed commitments (gym etc.) for planning meals.

    Combines My Schedule.md (cook minutes per weekday, standing commitments) with the
    calendar synced from Apple Calendar (firm vs flexible events; workouts flagged).

    Args:
        start_date: YYYY-MM-DD; defaults to today.
        days: how many days (1–14, default 7).
    """
    from lib.my_schedule import get_schedule as _get
    try:
        s = _get(start_date, days)
    except ValueError:
        return "start_date must be YYYY-MM-DD."
    out = []
    if not s["schedule_file"]:
        out.append("Note: My Schedule.md not found — cook minutes unknown.")
    if not s["calendar_fresh"]:
        out.append("Note: the calendar copy is stale or missing (synced "
                   f"{s['calendar_synced_at'] or 'never'}); events below may be incomplete.")
    if s["standing_commitments"]:
        out.append("Standing commitments: " + "; ".join(s["standing_commitments"]))
    for d in s["days"]:
        cm = "unknown" if d["cook_minutes"] is None else f"{d['cook_minutes']} min"
        out.append(f"\n{d['date']} {d['weekday']} — cook/prep time: {cm}")
        for ev in d["events"]:
            when = "all day" if ev["all_day"] else f"{ev['start']}–{ev['end']}"
            tag = " [workout]" if ev.get("workout") else ""
            out.append(f"  - {when} {ev['title']} ({ev['role']}){tag}")
        if not d["events"]:
            out.append("  - no calendar events")
    return "\n".join(out).strip()


def log_food(food: str, meal_slot: str = "other", date: str = None, time: str = None,
             items: list[str] = None, recipe: str = None, recipe_servings: float = None,
             calories: float = None, protein: float = None, carbs: float = None, fat: float = None,
             fiber: float = None, confidence: float = None, notes: str = None,
             skipped: bool = False) -> str:
    """Log a meal, snack or drink in the daily food log (vault: Food Log/YYYY-MM-DD.md).

    Nutrition, in order of preference: your explicit numbers (stored as claude-estimate
    with `confidence`, default 0.5) > a linked recipe's per-serving nutrition ×
    recipe_servings > an FDC estimate from `items`. Pass `items` as quantified lines
    ("12 oz coffee", "1 tbsp sugar", "1/2 banana"); lines FDC can't size are reported
    back so you can supply an estimate. Fiber is only stored when you give it.

    Args:
        food: what was eaten, in plain words.
        meal_slot: breakfast, lunch, dinner, snack, drink or other.
        date: YYYY-MM-DD (default today).
        time: 24-hour HH:MM, approximate is fine.
        items: quantified food lines for the FDC estimate.
        recipe: exact KitchenOS recipe name, if it was a recipe.
        recipe_servings: servings of that recipe eaten (default 1).
        calories, protein, carbs, fat, fiber: your estimate (g; kcal for calories).
        confidence: 0–1 for your estimate.
        notes: how it felt, timing, context.
        skipped: true to record a skipped meal (logs 0).
    """
    fl = _fl()
    try:
        entry, info, day = fl.add_entry(
            date_=date, time=time, slot=meal_slot, food=food, items=items, recipe=recipe,
            recipe_servings=recipe_servings, calories=calories, protein=protein, carbs=carbs,
            fat=fat, fiber=fiber, confidence=confidence, notes=notes or "", skipped=skipped)
    except fl.FoodLogError as exc:
        return f"Not logged: {exc}"
    return (f"Logged {entry.id} on {day.date}: {_fmt_entry(entry)}.{_estimate_report(info)}\n"
            + fl.totals_line(day.totals(), fl.load_targets()))


def get_food_log(date: str = None, end_date: str = None) -> str:
    """Food log entries for a day or a date range (max 31 days), with daily totals vs targets.

    Args:
        date: YYYY-MM-DD, "today" or "yesterday" (default today). Start of a range.
        end_date: YYYY-MM-DD for a range (inclusive).
    """
    fl = _fl()
    try:
        days = fl.read_range(date, end_date)
    except fl.FoodLogError as exc:
        return str(exc)
    targets = fl.load_targets()
    logged = [d for d in days if d.entries or d.notes or d.water_oz]
    if not logged:
        return f"Nothing logged {days[0].date}" + (f" to {days[-1].date}." if len(days) > 1 else ".")
    out = [_fmt_day(d, targets) for d in logged]
    if len(logged) > 1:
        n = len(logged)
        avg = {k: round(sum((d.totals()[k] or 0) for d in logged) / n)
               for k in ("calories", "protein", "carbs", "fat")}
        out.append(f"Average over {n} logged days: {avg['calories']} kcal, P {avg['protein']} / "
                   f"C {avg['carbs']} / F {avg['fat']} g")
    return "\n\n".join(out)


def update_food_log_entry(entry_id: str, date: str = None, food: str = None, meal_slot: str = None,
                          time: str = None, items: list[str] = None, recipe: str = None,
                          recipe_servings: float = None, calories: float = None,
                          protein: float = None, carbs: float = None, fat: float = None,
                          fiber: float = None, confidence: float = None, notes: str = None) -> str:
    """Change a food log entry. Only the fields you pass change.

    Passing `items` (or a new `recipe` without numbers) re-estimates nutrition;
    passing calories/protein/carbs/fat stores them as your estimate with `confidence`.

    Args:
        entry_id: e.g. "e2" (from get_food_log).
        date: the entry's day, YYYY-MM-DD (default today).
    """
    fl = _fl()
    try:
        entry, info, day = fl.update_entry(
            date_=date, entry_id=entry_id, food=food, slot=meal_slot, time=time, items=items,
            recipe=recipe, recipe_servings=recipe_servings, calories=calories, protein=protein,
            carbs=carbs, fat=fat, fiber=fiber, confidence=confidence, notes=notes)
    except fl.FoodLogError as exc:
        return f"Not changed: {exc}"
    return (f"Updated {entry.id} on {day.date}: {_fmt_entry(entry)}.{_estimate_report(info)}\n"
            + fl.totals_line(day.totals(), fl.load_targets()))


def delete_food_log_entry(entry_id: str, date: str = None) -> str:
    """Delete one food log entry. Confirm with the user first.

    Args:
        entry_id: e.g. "e2" (from get_food_log).
        date: the entry's day, YYYY-MM-DD (default today).
    """
    fl = _fl()
    try:
        entry, day = fl.delete_entry(date_=date, entry_id=entry_id)
    except fl.FoodLogError as exc:
        return f"Not deleted: {exc}"
    return f"Deleted {entry.id} ({entry.food}) from {day.date}."


def log_water(ounces: float, date: str = None, mode: str = "add") -> str:
    """Record water for a day, in fluid ounces.

    Args:
        ounces: amount to add (or the day's total with mode="set").
        date: YYYY-MM-DD (default today).
        mode: "add" (default) or "set".
    """
    fl = _fl()
    try:
        day = fl.log_water(date_=date, ounces=ounces, mode=mode)
    except fl.FoodLogError as exc:
        return f"Not logged: {exc}"
    goal = fl.load_targets().get("water_oz")
    return f"Water on {day.date}: {day.water_oz:g} oz" + (f" of {goal} oz." if goal else ".")


def add_food_log_note(note: str, date: str = None, time: str = None) -> str:
    """Add a day-level note to the food log (symptoms, energy, skipped workout, low water…).

    Args:
        note: the note.
        date: YYYY-MM-DD (default today).
        time: optional 24-hour HH:MM.
    """
    fl = _fl()
    try:
        day = fl.add_note(date_=date, note=note, time=time)
    except fl.FoodLogError as exc:
        return f"Not added: {exc}"
    return f"Noted on {day.date}: {day.notes[-1]}"


# ----- Meal planner (serving ledger) -----

PLAN_MEALS = ("breakfast", "lunch", "snack", "dinner")


def _check_slot_args(date_str, meal):
    from datetime import date as _d
    try:
        _d.fromisoformat((date_str or "").strip())
    except ValueError:
        return f"Date must be YYYY-MM-DD (got {date_str!r})."
    if (meal or "").strip().lower() not in PLAN_MEALS:
        return f"Meal must be one of {', '.join(PLAN_MEALS)} (got {meal!r})."
    return None


def _exact_recipe(name: str):
    """(exact recipe name, None) or (None, message with close matches)."""
    row, msg = _recipe_row(name)
    return (row["name"] if row else None), msg


def _recipe_row(name: str):
    """(the recipe's index row, None) or (None, message with close matches)."""
    name = (name or "").strip()
    if not name:
        return None, "Give a recipe name."
    results = _search_recipes(query=name)
    names = [r.get("name", "") for r in results]
    for r in results:
        if r.get("name", "").lower() == name.lower():
            return r, None
    if not names:
        return None, f"No recipe matches {name!r}. Use search_recipes to find the exact name."
    return None, (f"No recipe is named exactly {name!r}. Did you mean: "
                  + "; ".join(names[:5]) + "?")


def add_meal_to_plan(recipe: str, date: str, meal: str = "dinner", servings_made: float = None,
                     leftovers: list[dict] = None, notes: str = None,
                     include_pairings: bool = False, for_others: bool = False,
                     servings_to_eat: float = None) -> str:
    """Put a recipe on the meal planner: cooked on `date` for `meal`, optionally with leftovers.

    Uses the planner's own cook ledger (the same path as adding a meal in the app),
    so existing servings and scales are never overwritten. Confirm the plan with the
    user first. If the recipe has pairings (sides that go with it), the reply
    suggests them; include_pairings plans them too.

    Args:
        recipe: exact recipe name (use search_recipes if unsure).
        date: YYYY-MM-DD the dish is cooked and first eaten.
        meal: breakfast, lunch, snack or dinner (default dinner).
        servings_made: servings this cook produces (default: the recipe's servings).
        leftovers: extra servings to eat later, e.g. [{"date": "2026-12-03", "meal": "lunch"}];
            add "count" for more than one serving in a slot.
        notes: shown on the planner card (shopping reminders, prep tips).
        include_pairings: also plan every recipe this one pairs with, on the same
            date and meal, each at its own recipe's servings. Leftovers and notes
            apply to the main recipe only.
        for_others: true for food made for other people (a party, a gift). It is
            shopped for, printed and shown at full batch, but not counted as eaten.
        servings_to_eat: with for_others, servings the user will eat themselves
            on that date and meal (default 0).
    """
    from lib import mcp_tools as mt
    if err := _require_api():
        return err
    if msg := _check_slot_args(date, meal):
        return f"Not added: {msg}"
    if servings_to_eat is not None and not for_others:
        return "Not added: servings_to_eat needs for_others=true."
    for lo in leftovers or []:
        if not isinstance(lo, dict) or (msg := _check_slot_args(lo.get("date"), lo.get("meal"))):
            return f"Not added: leftover {lo!r}: {msg or 'needs date and meal'}"
    row, msg = _recipe_row(recipe)
    if msg:
        return f"Not added: {msg}"
    name = row["name"]
    extra = {"for_others": True, "servings_to_eat": servings_to_eat} if for_others else {}
    cook = mt.plan_cook(name, date.strip(), meal.strip().lower(), servings_made, notes, **extra)
    if "error" in cook:
        return " ".join(filter(None, [f"Not added: {cook['error']}", _converted_note(cook)]))
    out = [("Already on the plan" if cook.get("_duplicate") else "Added")
           + f": {name} — {cook['date']} {cook['meal']} (cook #{cook['id']}, makes "
           f"{cook.get('servings_produced', '?'):g} servings)"]
    placed_results = []
    placed = 0.0
    for lo in leftovers or []:
        p = mt.place_leftover(cook["id"], lo["date"].strip(), lo["meal"].strip().lower(),
                              float(lo.get("count", 1)))
        placed_results.append(p)
        out.append(f"- leftover {lo['date']} {lo['meal']}: "
                   + (f"not placed ({p['error']})" if "error" in p else "placed"))
        if "error" not in p:
            placed += float(lo.get("count", 1))
    if cook.get("for_others"):
        # The cook was read before its leftovers took their share.
        out.insert(1, f"- for others: {cook.get('for_others_servings', 0) - placed:g} servings")
    elif for_others:
        out.insert(1, "- not marked for others: it was already planned. "
                      "Use set_cook_for_others to mark it.")
    side_lines, side_cooks = _pairings(row.get("pairs_with") or [], date.strip(),
                                       meal.strip().lower(), include_pairings)
    out += side_lines
    for c in [cook, *side_cooks]:
        for hit in c.get("dislike_hits") or []:
            out.append(f"Heads up — contains something on the dislike list: {hit.get('item')}")
    if note := _converted_note(cook, *placed_results, *side_cooks):
        out.append(note)
    return "\n".join(out)


def _pairings(sides, date, meal, plan: bool):
    """(reply lines, API results) for a just-planned recipe's pairings: one line
    suggesting them, or each one planned in the same slot."""
    from lib import mcp_tools as mt
    if not sides:
        return [], []
    found = [(side, *_exact_recipe(side)) for side in sides]
    if not plan:
        names = [name for _, name, _ in found if name]
        return ([f"Pairs well with: {'; '.join(names)} (not planned). To plan one, add it as its "
                 "own recipe on the same date and meal; don't add the main again."] if names else []), []
    # Two mains can share a side, and a retry must not cook it twice.
    board = mt.week_board(mt._iso_week(date))
    slots = [(c.get("recipe", ""), p) for c in board.get("cooks") or [] for p in c.get("placements") or []
             if p.get("destination") == "slot"]
    slots += [(p.get("recipe", ""), p) for p in board.get("foreign_placements") or []]
    there = {recipe.lower() for recipe, p in slots if p.get("date") == date and p.get("meal") == meal}
    # A cook for others may have no servings placed, and is still planned there.
    there |= {c.get("recipe", "").lower() for c in board.get("cooks") or []
              if c.get("date") == date and c.get("meal") == meal}
    lines, cooks = [], []
    for side, name, msg in found:
        if not name:
            lines.append(f"- side {side}: not planned ({msg})")
            continue
        if name.lower() in there:
            lines.append(f"- side {name}: already planned there")
            continue
        cook = mt.plan_cook(name, date, meal, None, None)
        cooks.append(cook)
        lines.append(f"- side {name}: " + (
            f"not planned ({cook['error']})" if "error" in cook else
            f"added (cook #{cook['id']}, makes {cook['servings_produced']:g} servings)"))
    return lines, cooks


def _converted_note(*results) -> str:
    """One sentence when a write converted a week from the old markdown format
    (its meals became ledger cooks at whole batches): the API reports it as
    ``converted_message`` on the response."""
    msgs = [r["converted_message"] for r in results
            if isinstance(r, dict) and r.get("converted_message")]
    return f"Note: week {msgs[0]}" if msgs else ""


def set_cook_for_others(date: str, meal: str, recipe: str, for_others: bool = True,
                        servings_to_eat: float = None) -> str:
    """Mark a dish already on the planner as made for other people, or undo that.

    Food for others is still shopped for, printed and shown on its day at full
    batch, but only the servings the user eats count toward their nutrition.
    Leftovers planned on other dates and freezer servings are not changed.

    Args:
        date: YYYY-MM-DD the dish is cooked.
        meal: breakfast, lunch, snack or dinner.
        recipe: the recipe name as planned.
        for_others: true to mark it, false to put it back on the user's own plan.
        servings_to_eat: servings the user eats on that date and meal
            (default: 0 when marking, and 1, or what is left of the batch, when
            undoing). Repeating the same marker keeps the current servings.
    """
    from lib import mcp_tools as mt
    if err := _require_api():
        return err
    if msg := _check_slot_args(date, meal):
        return f"Not changed: {msg}"
    date, meal = date.strip(), meal.strip().lower()
    board = mt.week_board(mt._iso_week(date))
    if "error" in board:
        return f"Not changed: {board['error']}"
    hits = [c for c in board.get("cooks") or []
            if c.get("date") == date and c.get("meal") == meal
            and c.get("recipe", "").lower() == (recipe or "").strip().lower()]
    if not hits:
        return f"Not changed: Nothing cooked on {date} {meal} is named {recipe!r}."
    if len(hits) > 1:
        return f"Not changed: {len(hits)} cooks of {recipe!r} are in that slot; use the planner."
    cook = mt.set_for_others(hits[0]["id"], for_others, servings_to_eat)
    if "error" in cook:
        return f"Not changed: {cook['error']}"
    name = cook["recipe"]
    # Marking an already-marked cook keeps what you eat, so read it back.
    eaten = servings_to_eat if servings_to_eat is not None else sum(
        p["count"] for p in cook.get("placements") or []
        if p.get("destination") == "slot" and p.get("date") == date and p.get("meal") == meal)
    if not cook["for_others"]:
        return f"{name} on {date} {meal} is back on your own plan; you eat {eaten:g}."
    return (f"{name} on {date} {meal} is for others: {cook['for_others_servings']:g} of "
            f"{cook['servings_produced']:g} servings; you eat {eaten:g}.")


def remove_meal_from_plan(date: str, meal: str, recipe: str = None,
                          leftover: bool = None) -> str:
    """Take a planned meal off the planner. Confirm with the user first.

    If the slot is where the dish is cooked, the whole cook is removed, with its
    leftovers and freezer servings. If it is a leftover serving (from this week's
    cook or another week's), only that serving is removed. A meal already marked
    cooked is never removed. Neither is a dish for others with no serving of the
    user's in that slot, once it has servings in the freezer or thrown out.

    Args:
        date: YYYY-MM-DD.
        meal: breakfast, lunch, snack or dinner.
        recipe: recipe name, when the slot holds more than one dish.
        leftover: true to pick the leftover serving, false to pick the dish
            cooked in that slot — for a slot holding both of the same recipe.
    """
    from lib import mcp_tools as mt
    if err := _require_api():
        return err
    if msg := _check_slot_args(date, meal):
        return f"Not removed: {msg}"
    date, meal = date.strip(), meal.strip().lower()
    board = mt.week_board(mt._iso_week(date))
    if "error" in board:
        return f"Not removed: {board['error']}"
    hits = []
    for cook in board.get("cooks", []):
        if recipe and cook.get("recipe", "").lower() != recipe.strip().lower():
            continue
        here = [p for p in cook.get("placements", [])
                if p.get("destination") == "slot" and p.get("date") == date
                and p.get("meal") == meal]
        if (not here and cook.get("for_others")
                and cook.get("date") == date and cook.get("meal") == meal):
            here = [{"id": None}]   # for others, with no servings of its own
        hits += [(cook, p) for p in here]
    # Another week's leftover placed here: only that serving can be removed
    # here (the cook belongs to its own week), so it is never the cook's slot.
    for p in board.get("foreign_placements", []):
        if recipe and p.get("recipe", "").lower() != recipe.strip().lower():
            continue
        if p.get("date") == date and p.get("meal") == meal:
            hits.append(({"id": p.get("cook_id"), "recipe": p.get("recipe", ""),
                          "foreign": True}, p))
    def is_leftover(cook, p):
        return cook.get("foreign") or not (cook.get("date") == date and cook.get("meal") == meal)
    if leftover is not None:
        hits = [(c, p) for c, p in hits if bool(is_leftover(c, p)) == bool(leftover)]
    if not hits:
        return f"Nothing planned for {date} {meal}" + (f" named {recipe!r}." if recipe else ".")
    if len(hits) > 1:
        return ("More than one dish in that slot: "
                + "; ".join(c["recipe"] + (" (leftover)" if is_leftover(c, p) else "")
                            for c, p in hits)
                + ". Pass recipe to choose, or leftover=true for the leftover serving"
                " (leftover=false for the dish cooked there).")
    cook, p = hits[0]
    if cook.get("cooked_at"):
        return f"Not removed: {cook['recipe']} is already marked cooked; change it in the planner."
    if p.get("id") is None and any(q.get("destination") in ("freezer", "trash")
                                   for q in cook.get("placements", [])):
        return (f"Not removed: {cook['recipe']} has servings in the freezer or already thrown out; "
                "change it in the planner.")
    if not cook.get("foreign") and cook.get("date") == date and cook.get("meal") == meal:
        leftovers = [q for q in cook.get("placements", []) if q.get("id") != p.get("id")]
        r = mt.delete_cook(cook["id"])
        if "error" in r:
            return " ".join(filter(None, [f"Not removed: {r['error']}", _converted_note(r)]))
        extra = f" and its {len(leftovers)} leftover/freezer placement(s)" if leftovers else ""
        return " ".join(filter(None, [f"Removed {cook['recipe']} from {date} {meal}{extra}.",
                                      _converted_note(r)]))
    r = mt.delete_placement(p["id"])
    if "error" in r:
        return " ".join(filter(None, [f"Not removed: {r['error']}", _converted_note(r)]))
    return " ".join(filter(None, [f"Removed the leftover {cook['recipe']} serving from {date} {meal}.",
                                  _converted_note(r)]))


# ----- Registry -----

def _ro(title):
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False,
                           idempotentHint=True, openWorldHint=False)


def _rw(title, destructive=False, idempotent=False, open_world=False):
    return ToolAnnotations(title=title, readOnlyHint=False, destructiveHint=destructive,
                           idempotentHint=idempotent, openWorldHint=open_world)


# (function, annotations, exposed remotely?)
TOOLS = [
    # read-only
    (search_recipes, _ro("Search recipes"), True),
    (find_recipes_by_ingredients, _ro("Find recipes by ingredients"), True),
    (get_recipe, _ro("Get recipe"), True),
    (get_meal_plan, _ro("Get meal plan"), True),
    (get_shopping_list, _ro("Get shopping list"), True),
    (preview_shopping_list, _ro("Preview shopping list"), True),
    (list_inventory, _ro("List inventory / pantry"), True),
    (use_it_up, _ro("Use it up (expiring food)"), True),
    (cook_now, _ro("What can I cook now"), True),
    (get_nutrition_targets, _ro("Get nutrition targets"), True),
    (get_schedule, _ro("Get cooking schedule"), True),
    (get_food_log, _ro("Get food log"), True),
    (list_staples, _ro("List staples (par levels)"), True),
    (get_default_reminders_list, _ro("Get default Reminders list"), True),
    # changes data
    (save_recipe, _rw("Save recipe"), True),
    (set_pairings, _rw("Set recipe pairings", idempotent=True), True),
    (extract_recipe, _rw("Extract recipe from URL", open_world=True), True),
    (generate_shopping_list, _rw("Generate shopping list", idempotent=True), True),
    (check_off_shopping_item, _rw("Check off shopping item", idempotent=True), True),
    (add_shopping_item, _rw("Add item to shopping list"), True),
    (set_default_reminders_list, _rw("Set default Reminders list", idempotent=True), True),
    (send_to_reminders, _rw("Send shopping list to Reminders", idempotent=True), True),
    (add_to_inventory, _rw("Add to inventory"), True),
    (update_inventory_item, _rw("Update inventory quantity", destructive=True, idempotent=True), True),
    (remove_from_inventory, _rw("Remove from inventory", destructive=True, idempotent=True), True),
    (cook_recipe, _rw("Mark recipe cooked", destructive=True), True),
    (add_meal_to_plan, _rw("Add meal to plan"), True),
    (set_cook_for_others, _rw("Mark cook for others", idempotent=True), True),
    (remove_meal_from_plan, _rw("Remove meal from plan", destructive=True), True),
    (log_food, _rw("Log food"), True),
    (update_food_log_entry, _rw("Update food log entry", idempotent=True), True),
    (delete_food_log_entry, _rw("Delete food log entry", destructive=True, idempotent=True), True),
    (log_water, _rw("Log water"), True),
    (add_food_log_note, _rw("Add food log note"), True),
    (add_staple, _rw("Add or update staple", idempotent=True), True),
    (set_staple_match, _rw("Match item to staple", idempotent=True), True),
    (remove_staple, _rw("Remove staple", destructive=True, idempotent=True), True),
    # local only — see REMOTE_EXCLUDED_REASONS
    (update_meal_plan, _rw("Update meal plan", destructive=True), False),
    (create_things_task, _rw("Create Things task", open_world=True), False),
]

REMOTE_EXCLUDED_REASONS = {
    "update_meal_plan": "Legacy PUT writes scale-less Markdown over ledger-authored cooks, "
                        "wiping their scales (CLAUDE.md: 'A cook card moves only through the ledger API'). "
                        "Remote clients use add_meal_to_plan / remove_meal_from_plan instead.",
    "create_things_task": "Opens a things:/// URL on the Mac; meaningless from a phone or claude.ai.",
}

REMOTE_TOOLS = frozenset(fn.__name__ for fn, _, remote in TOOLS if remote)

INSTRUCTIONS = (
    "KitchenOS is the user's home-kitchen system: recipes (an Obsidian vault), weekly meal "
    "plans, weekly shopping lists (ISO weeks like 2026-W49; tools default to the current week) "
    "and a kitchen inventory (fridge, freezer, pantry). Prefer the read-only tools to answer "
    "questions. Tools that change data say so in their annotations; confirm with the user "
    "before removing inventory or marking a recipe cooked. It also holds the user's daily "
    "nutrition targets, cooking schedule (time per day, gym and other commitments) and a food "
    "log; use them to plan meals that fit the day, and confirm before deleting a log entry. "
    "get_meal_plan takes start=\"today\" for today plus the next six days instead of a whole week. "
    "The shopping-list tools also take week=\"rolling\" for the next-7-days list (today plus six "
    "days, kept current by KitchenOS); pass it through as is and do not work out dates. "
    "A recipe's pairs_with lists the recipes that go with it (sides for a main); "
    "add_meal_to_plan suggests them, or plans them with include_pairings. "
    "Staples are items kept always stocked at a par level; below-par staples are added to "
    "the generated shopping list as rows tagged fallback."
)


def build_server(remote: bool = False, **fastmcp_kwargs) -> FastMCP:
    """A FastMCP server with every tool (local) or ``REMOTE_TOOLS`` (remote)."""
    server = FastMCP("KitchenOS", instructions=INSTRUCTIONS, **fastmcp_kwargs)
    for fn, annotations, exposed in TOOLS:
        if remote and not exposed:
            continue
        server.add_tool(fn, title=annotations.title, annotations=annotations)
    return server


mcp = build_server()


if __name__ == "__main__":
    if not check_api_health():
        import sys
        print("Warning: KitchenOS API server is not running at localhost:5001", file=sys.stderr)
        print("Start it with: launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist", file=sys.stderr)
    mcp.run()
