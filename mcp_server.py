#!/usr/bin/env python3
"""KitchenOS MCP Server.

One set of tools, two servers:

- **Local** (``python mcp_server.py``): stdio, for Claude Desktop on this Mac.
  Every tool, including the Mac-only ``create_things_task`` and the legacy
  ``update_meal_plan``.
- **Remote** (``remote_mcp_server.py``): Streamable HTTP behind OAuth, for
  claude.ai / Claude app custom connectors. ``REMOTE_TOOLS`` only.

Every tool is a thin formatter over ``lib/mcp_tools.py``, which calls the
KitchenOS HTTP API on loopback — no kitchen logic lives here.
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
    get_meal_plan as _get_meal_plan,
    update_meal_plan as _update_meal_plan,
    generate_shopping_list as _generate_shopping_list,
    send_to_reminders as _send_to_reminders,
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
)

API_DOWN_MSG = (
    "ERROR: KitchenOS API server is not running at localhost:5001. "
    "Nothing was saved. Start it with: launchctl load ~/Library/LaunchAgents/com.kitchenos.api.plist"
)


def _week(week: str | None) -> str:
    """The given ISO week, or the current one ("2026-W49")."""
    if week:
        return week.strip()
    iso = date.today().isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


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
    msg = result.get("message", "Unknown error")
    # The extractor exits cleanly without a SAVED line when the recipe exists,
    # and the API then reports its stderr — usually just library warnings.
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
    """Get full details of a specific recipe.

    Args:
        name: Recipe name (e.g., "Butter Chicken")
    """
    if err := _require_api():
        return err
    result = _get_recipe(name)
    if "error" in result:
        return f"Error: {result['error']}"
    return json.dumps(result, indent=2)


def get_meal_plan(week: str = None) -> str:
    """View the meal plan for a given week.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _get_meal_plan(week)
    if "error" in result:
        return f"Error: {result['error']}"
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

    Compares the plan against inventory; items already on hand are listed for
    review, not to buy. Regenerating keeps manual rows and checked state.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _generate_shopping_list(week)
    if result.get("success"):
        return f"Shopping list generated: {result['item_count']} items from {len(result.get('recipes', []))} recipes"
    return f"Error: {result.get('error', 'Unknown error')}"


def send_to_reminders(week: str = None) -> str:
    """Send the shopping list for a week to Apple Reminders.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _send_to_reminders(week)
    if result.get("success"):
        return f"Sent {result['items_sent']} items to Reminders (skipped {result['items_skipped']} already checked)"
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

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _get_saved_shopping_list(week)
    if "error" in result:
        return f"{week}: {result['error']}"
    rows = result.get("rows", [])
    if not rows:
        return f"The {week} shopping list is empty."
    todo = [r for r in rows if not r.get("completed")]
    done = [r for r in rows if r.get("completed")]
    out = [f"Shopping list {week}: {len(todo)} to buy, {len(done)} checked off"]
    out += [f"- [ ] {r['text']}" for r in todo]
    out += [f"- [x] {r['text']}" for r in done]
    return "\n".join(out)


def preview_shopping_list(week: str = None) -> str:
    """Preview what a week's meal plan needs you to buy — without saving anything.

    Items already in inventory are listed separately so you can verify them.

    Args:
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _preview_shopping_list(week)
    if result.get("error") or result.get("success") is False:
        return f"{week}: {result.get('error', 'Unknown error')}"

    def _txt(item):
        if isinstance(item, str):
            return item
        return item.get("to_buy_display") or item.get("display") or item.get("text") or item.get("name") or str(item)

    buy = result.get("purchase_items") or result.get("items") or []
    matches = result.get("inventory_matches") or []
    out = [f"Preview for {week} (not saved): {len(buy)} to buy"]
    out += [f"- {_txt(i)}" for i in buy]
    if matches:
        out.append(f"\nAlready in inventory — verify ({len(matches)}):")
        out += [f"- {_txt(m)}" for m in matches]
    return "\n".join(out)


def check_off_shopping_item(item: str, checked: bool = True, week: str = None) -> str:
    """Check off (or un-check) an item on the saved shopping list.

    Args:
        item: The item's text as shown on the list (e.g., "4 garlic cloves"),
            or a unique part of it ("garlic").
        checked: True to check it off, False to un-check it (default True)
        week: ISO week, e.g. "2026-W49". Defaults to the current week.
    """
    if err := _require_api():
        return err
    week = _week(week)
    result = _set_shopping_item_checked(week, item, checked=checked)
    if "error" in result:
        extra = ("\nCandidates:\n" + "\n".join(f"- {c}" for c in result["candidates"])
                 if result.get("candidates") else "")
        return f"Error: {result['error']}{extra}"
    return f"{'Checked off' if checked else 'Un-checked'}: {result['item']} ({week})"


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
    # changes data
    (save_recipe, _rw("Save recipe"), True),
    (extract_recipe, _rw("Extract recipe from URL", open_world=True), True),
    (generate_shopping_list, _rw("Generate shopping list", idempotent=True), True),
    (check_off_shopping_item, _rw("Check off shopping item", idempotent=True), True),
    (send_to_reminders, _rw("Send shopping list to Reminders", idempotent=True), True),
    (add_to_inventory, _rw("Add to inventory"), True),
    (update_inventory_item, _rw("Update inventory quantity", destructive=True, idempotent=True), True),
    (remove_from_inventory, _rw("Remove from inventory", destructive=True, idempotent=True), True),
    (cook_recipe, _rw("Mark recipe cooked", destructive=True), True),
    # local only — see REMOTE_EXCLUDED_REASONS
    (update_meal_plan, _rw("Update meal plan", destructive=True), False),
    (create_things_task, _rw("Create Things task", open_world=True), False),
]

REMOTE_EXCLUDED_REASONS = {
    "update_meal_plan": "Legacy PUT writes scale-less Markdown over ledger-authored cooks, "
                        "wiping their scales (CLAUDE.md: 'A cook card moves only through the ledger API').",
    "create_things_task": "Opens a things:/// URL on the Mac; meaningless from a phone or claude.ai.",
}

REMOTE_TOOLS = frozenset(fn.__name__ for fn, _, remote in TOOLS if remote)

INSTRUCTIONS = (
    "KitchenOS is the user's home-kitchen system: recipes (an Obsidian vault), weekly meal "
    "plans, weekly shopping lists (ISO weeks like 2026-W49; tools default to the current week) "
    "and a kitchen inventory (fridge, freezer, pantry). Prefer the read-only tools to answer "
    "questions. Tools that change data say so in their annotations; confirm with the user "
    "before removing inventory or marking a recipe cooked."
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
