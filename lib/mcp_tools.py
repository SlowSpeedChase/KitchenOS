"""MCP tool implementations — wraps KitchenOS Flask API and Things 3."""

import os
import re
import subprocess
import uuid
from urllib.parse import quote

import requests

# Loopback by default; KITCHENOS_MCP_API_BASE points a test server at a scratch API.
API_BASE = os.environ.get("KITCHENOS_MCP_API_BASE", "http://localhost:5001")


def check_api_health() -> bool:
    """Check if the KitchenOS API server is running."""
    try:
        r = requests.get(f"{API_BASE}/health", timeout=5)
        return r.status_code == 200
    except requests.ConnectionError:
        return False


def extract_recipe(url: str) -> dict:
    """Extract recipe from a YouTube URL via the API."""
    try:
        r = requests.post(f"{API_BASE}/extract", json={"url": url}, timeout=310)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def save_recipe(recipe_data: dict) -> dict:
    """Save a recipe from structured data."""
    try:
        r = requests.post(f"{API_BASE}/api/recipes/save", json=recipe_data, timeout=60)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def search_recipes(query: str = None, cuisine: str = None, protein: str = None,
                   ingredient: str = None) -> list:
    """Search recipe library. Filters client-side from cached index.

    ``ingredient`` is matched server-side (``GET /api/recipes?ingredient=``).
    ``query`` matches the recipe name or its short display name.
    """
    params = {"ingredient": ingredient} if ingredient else None
    try:
        r = requests.get(f"{API_BASE}/api/recipes", params=params, timeout=10)
        recipes = r.json()
    except requests.exceptions.RequestException:
        return []

    if query:
        q = query.lower()
        recipes = [rec for rec in recipes
                   if q in rec.get("name", "").lower() or q in (rec.get("display_name") or "").lower()]
    if cuisine:
        c = cuisine.lower()
        recipes = [rec for rec in recipes if (rec.get("cuisine") or "").lower() == c]
    if protein:
        p = protein.lower()
        recipes = [rec for rec in recipes if (rec.get("protein") or "").lower() == p]

    return recipes


def get_recipe(name: str) -> dict:
    """Get full recipe details by name."""
    try:
        r = requests.get(f"{API_BASE}/api/recipes/{quote(name)}", timeout=10)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def set_pairings(recipe: str, pairs_with: list) -> dict:
    """Replace the list of recipes that ``recipe`` pairs with ([] clears it)."""
    try:
        r = requests.post(f"{API_BASE}/api/recipes/{quote(recipe, safe='')}/pairings",
                          json={"pairs_with": pairs_with}, timeout=15)
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    return data if r.status_code < 400 else {"error": data.get("error") or f"HTTP {r.status_code}"}


def get_meal_plan(week: str) -> dict:
    """Get meal plan for a given week (e.g., '2026-W11')."""
    try:
        r = requests.get(f"{API_BASE}/api/meal-plan/{week}", timeout=10)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def get_meal_window(start: str) -> dict:
    """Get the seven days starting at `start` (YYYY-MM-DD, or "today").

    "today" is passed through untouched: the API's clock resolves it.
    """
    try:
        r = requests.get(f"{API_BASE}/api/window", params={"start": start}, timeout=10)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def day_macros(week: str | None = None, start: str | None = None) -> dict:
    """Each day's macros against the whole-day targets: GET /api/day-macros.

    Give ``week`` ("YYYY-Www") or ``start`` ("YYYY-MM-DD" or "today", passed
    through for the API's clock to resolve).
    """
    params = {k: v for k, v in (("week", week), ("start", start)) if v is not None}
    try:
        r = requests.get(f"{API_BASE}/api/day-macros", params=params, timeout=15)
        return r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}


def update_meal_plan(week: str, days: list) -> dict:
    """Update meal plan for a given week."""
    try:
        r = requests.put(
            f"{API_BASE}/api/meal-plan/{week}",
            json={"days": days},
            timeout=10,
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def generate_shopping_list(week: str) -> dict:
    """Generate shopping list from meal plan."""
    try:
        r = requests.post(
            f"{API_BASE}/generate-shopping-list",
            json={"week": week},
            timeout=30,
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def send_to_reminders(week: str) -> dict:
    """Send shopping list to Apple Reminders."""
    try:
        r = requests.post(
            f"{API_BASE}/send-to-reminders",
            json={"week": week},
            timeout=30,
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def apple_integration_status() -> dict:
    """Native Apple integration status, including lists and saved defaults."""
    try:
        r = requests.get(f"{API_BASE}/api/apple-integration/status", timeout=10)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def set_default_reminders_list(name: str) -> dict:
    """Save the default shopping Reminders list by its exact name."""
    try:
        r = requests.put(
            f"{API_BASE}/api/apple-integration/defaults/shopping",
            json={"title": name},
            timeout=10,
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def add_to_inventory(items: list, trip: dict = None) -> dict:
    """Add items to the kitchen inventory, optionally recording a shopping trip."""
    payload = {"items": items}
    if trip:
        payload["trip"] = trip
    try:
        r = requests.post(
            f"{API_BASE}/api/inventory/add", json=payload, timeout=15
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def list_inventory(category: str = None, location: str = None) -> list:
    """List inventory items with optional filters."""
    params = {}
    if category:
        params["category"] = category
    if location:
        params["location"] = location
    try:
        r = requests.get(f"{API_BASE}/api/inventory", params=params, timeout=10)
        return r.json()
    except requests.exceptions.RequestException:
        return []


def remove_from_inventory(name: str, location: str = None) -> dict:
    """Remove an item from inventory."""
    body = {"name": name}
    if location:
        body["location"] = location
    try:
        r = requests.post(
            f"{API_BASE}/api/inventory/remove", json=body, timeout=10
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def update_inventory_item(
    name: str, quantity: float, location: str = None
) -> dict:
    """Update an inventory item's quantity."""
    body = {"name": name, "quantity": quantity}
    if location:
        body["location"] = location
    try:
        r = requests.post(
            f"{API_BASE}/api/inventory/update", json=body, timeout=10
        )
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"API request failed: {e}"}


def create_things_task(title: str, notes: str = None) -> dict:
    """Create a task in Things 3 via URL scheme."""
    params = [f"title={quote(title)}", "list=KitchenOS"]
    if notes:
        params.append(f"notes={quote(notes)}")

    url = f"things:///add?{'&'.join(params)}"
    subprocess.run(["open", url], check=True)
    return {"status": "created", "title": title}


def use_it_up(limit: int = 10) -> dict:
    """Recipes that use up at-risk (expiring) inventory so nothing is wasted."""
    try:
        r = requests.get(f"{API_BASE}/api/use-it-up", params={"limit": limit}, timeout=15)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": str(e), "at_risk": [], "suggestions": []}


def cook_recipe(recipe: str, servings: float = 1.0) -> dict:
    """Mark a recipe cooked — decrement its ingredients from inventory."""
    try:
        r = requests.post(f"{API_BASE}/api/cook",
                          json={"recipe": recipe, "servings": servings}, timeout=20)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": str(e), "consumed": []}


def find_recipes_by_ingredients(ingredients: list, limit: int = 15) -> dict:
    """Rank recipes by how many of the given ingredients they share."""
    try:
        r = requests.post(f"{API_BASE}/api/recipes/by-ingredients",
                          json={"ingredients": ingredients, "limit": limit}, timeout=30)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def cook_now(limit: int = 10) -> dict:
    """Recipes ranked by how much of what they need is already on hand."""
    try:
        r = requests.get(f"{API_BASE}/api/cook-now", params={"limit": limit}, timeout=30)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}", "recipes": []}


def get_saved_shopping_list(week: str) -> dict:
    """The week's saved shopping list note: rows with ids and checked state."""
    try:
        r = requests.get(f"{API_BASE}/api/shopping-list/saved/{quote(week)}", timeout=10)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def refresh_stale_living_list(week: str) -> str | None:
    """Rebuild the next-7-days list first when the saved one is for an earlier day.

    Only for ``week == "rolling"``: the same explicit rebuild request the page
    makes (``POST /generate-shopping-list``); the API alone knows what today
    is. A missing note is left missing. Returns None when the list is current
    or was rebuilt, else a note for the reply: "built for <label>; could not
    update: <reason>" (the caller goes on with the stale list).
    """
    if week != "rolling":
        return None
    doc = get_saved_shopping_list(week)
    if "error" in doc or not doc.get("stale"):
        return None
    result = generate_shopping_list(week)
    if result.get("success"):
        return None
    reason = result.get("error") or result.get("message") or "unknown error"
    return f"built for {doc.get('label') or 'an earlier day'}; could not update: {reason}"


# The note a living-list row may carry after its amount: "(extra; …)" or
# "(ticked earlier for …)". A needle is matched against the text without it.
_ROW_NOTE = re.compile(r"\s\((?:extra; |ticked earlier for ).*\)$")


def _row_match_text(text: str) -> str:
    return _ROW_NOTE.sub("", text or "").strip().lower()


def preview_shopping_list(week: str) -> dict:
    """What the week's plan would need to buy, compared to inventory. Writes nothing."""
    try:
        r = requests.post(f"{API_BASE}/api/shopping-list/preview",
                          json={"week": week, "use_pantry": True}, timeout=30)
        return r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}


def add_shopping_item(week: str, text: str) -> dict:
    """Append one one-off (manual) row to the week's saved shopping list."""
    try:
        r = requests.post(f"{API_BASE}/api/shopping-list/saved/{quote(week)}/items",
                          json={"text": text}, timeout=15)
        return r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}


_POSITION = re.compile(r"#\s*(\d+)(?:\s+(.+))?$", re.DOTALL)
_TAG_SUFFIX = re.compile(r"\s*\(\s*(fallback)\s*\)$", re.IGNORECASE)
_CHECKBOX = re.compile(r"^-\s*\[[ xX]\]\s*")
VERSION_LEN = 8


def _list_version(doc: dict) -> str:
    """Short form of the list's content hash, printed by get_shopping_list."""
    return str(doc.get("content_hash") or "")[:VERSION_LEN]


def _printed(row: dict) -> str:
    """The row as get_shopping_list prints it after its handle."""
    tag = f" ({row['tag']})" if row.get("tag") else ""
    return f"{row.get('text') or ''}{tag}"


def _candidate(position: int, row: dict) -> dict:
    """What a caller needs to tell two same-looking rows apart."""
    return {"handle": f"#{position}", "text": row.get("text"), "tag": row.get("tag"),
            "completed": bool(row.get("completed"))}


def set_shopping_item_checked(week: str, item: str, checked: bool = True,
                              list_version: str | None = None) -> dict:
    """Check (or uncheck) one row of the saved shopping list.

    ``item`` is one of:
    - a line copied from ``get_shopping_list`` after its checkbox, handle and
      all (``#3 frozen potstickers``, ``#2 frozen potstickers (fallback)``):
      row N must still read that way, else the list changed and nothing is
      ticked;
    - a bare ``#N`` (1-based position in the rows the API returns), which needs
      ``list_version`` (printed in get_shopping_list's header) and is refused if
      the list has changed since;
    - a row id (``gen:…``/``manual:…``);
    - text that identifies exactly one row (case-insensitive; an exact text
      match wins over a substring match; a living-list row's trailing
      "(extra; …)" / "(ticked earlier for …)" note is not searched). Text ending
      in "(fallback)" matches only staple-fallback rows.
    The write also carries the list's current content hash, so an edit made
    during the call is refused (409) rather than overwritten.
    """
    doc = get_saved_shopping_list(week)
    if "error" in doc:
        return doc
    rows = doc.get("rows", [])
    numbered = list(enumerate(rows, 1))
    # A pasted printed line may still carry its checkbox.
    query = _CHECKBOX.sub("", item.strip(), count=1).strip()
    needle = query.lower()
    by_position = _POSITION.fullmatch(query)
    if by_position:
        n = int(by_position.group(1))
        pasted = (by_position.group(2) or "").strip()
        if not 1 <= n <= len(rows):
            return {"error": f"No row #{n}; the list has {len(rows)} rows (#1 to #{len(rows)}). "
                             "If the list changed, read it again with get_shopping_list"}
        if pasted:
            if pasted.lower() != _printed(rows[n - 1]).strip().lower():
                return {"error": f"Row #{n} no longer reads '{pasted}': the list changed, "
                                 "read it again with get_shopping_list"}
        elif not list_version:
            return {"error": f"A bare '#{n}' can pick the wrong row if the list changed. "
                             "Pass the printed line (e.g. '#N text') as item, or pass "
                             "list_version from get_shopping_list's header"}
        elif str(list_version).strip().lower() != _list_version(doc).lower():
            return {"error": "The list changed since you read it (list_version no longer "
                             "matches): read it again with get_shopping_list"}
        matches = [rows[n - 1]]
    else:
        pool = numbered
        by_id = [(i, r) for i, r in numbered if r.get("id") == query]
        matches = by_id
        if not matches:
            matches = [(i, r) for i, r in pool if (r.get("text") or "").strip().lower() == needle]
        tag_match = _TAG_SUFFIX.search(needle)
        if not matches and tag_match and needle[:tag_match.start()].strip():
            needle = needle[:tag_match.start()].strip()
            pool = [(i, r) for i, r in numbered if r.get("tag") == "fallback"]
        if not matches:
            matches = [(i, r) for i, r in pool if (r.get("text") or "").strip().lower() == needle]
        if not matches:
            matches = [(i, r) for i, r in pool if _row_match_text(r.get("text")) == needle]
        if not matches:
            # Never inside an "(extra; …)" note: "4 cups flour" must not match
            # "2 cups flour (extra; 4 cups flour already bought)".
            matches = [(i, r) for i, r in pool
                       if needle and needle in _row_match_text(r.get("text"))]
        if not matches:
            return {"error": f"No shopping list row matches '{item}'"}
        if len(matches) > 1:
            return {"error": f"'{item}' matches {len(matches)} rows; be more specific "
                             "or pass its '#N text' line",
                    "candidates": [_candidate(i, r) for i, r in matches[:10]]}
        matches = [matches[0][1]]
    row = matches[0]
    if not row.get("id"):
        return {"error": f"Row '{row.get('text')}' has no stable id yet; open the list in KitchenOS once"}
    try:
        r = requests.post(
            f"{API_BASE}/api/shopping-list/saved/{quote(week)}/completion",
            json={"row_id": row["id"], "completed": bool(checked),
                  "expected_hash": doc["content_hash"], "operation_id": str(uuid.uuid4())},
            timeout=15,
        )
        result = r.json()
    except requests.exceptions.RequestException as e:
        return {"error": f"API request failed: {e}"}
    if "error" in result:
        return result
    return {"status": "updated", "item": row.get("text"), "checked": bool(checked)}


# ----- meal planner (serving ledger) -----
# Planner writes go through the ledger API — POST /api/cooks, /api/placements,
# DELETE /api/cooks/<id>, /api/placements/<id> — never the legacy meal-plan PUT,
# which rewrites a week without scales (CLAUDE.md: "A cook card moves only
# through the ledger API").

def _iso_week(date_str: str) -> str:
    from datetime import date as _d
    y, w, _ = _d.fromisoformat(date_str).isocalendar()
    return f"{y}-W{w:02d}"


def week_board(week: str) -> dict:
    try:
        r = requests.get(f"{API_BASE}/api/week-board/{week}", timeout=15)
        return r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}


def _api_error(data: dict, status: int) -> dict:
    """An error reply that keeps the conversion report: a write can convert a
    week (the import hook runs first) and still fail afterwards."""
    out = {"error": data.get("error") or f"HTTP {status}"}
    for key in ("converted_weeks", "converted_message", "skipped_meals"):
        if key in data:
            out[key] = data[key]
    return out


def plan_cook(recipe: str, date: str, meal: str, servings_produced=None, notes=None,
              for_others: bool = False, servings_to_eat=None) -> dict:
    eat = servings_to_eat if servings_to_eat is not None else (0.0 if for_others else 1.0)
    body = {"recipe": recipe, "week": _iso_week(date), "date": date, "meal": meal, "scale": 1.0,
            "initial_placement_count": float(eat)}
    if for_others:
        body["for_others"] = True
    if servings_produced is not None:
        body["servings_produced"] = float(servings_produced)
    if notes:
        body["notes"] = notes
    try:
        r = requests.post(f"{API_BASE}/api/cooks", json=body, timeout=30)
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    if r.status_code >= 400 or "error" in data:
        return _api_error(data, r.status_code)
    data["_duplicate"] = r.status_code == 200
    return data


def place_leftover(cook_id: int, date: str, meal: str, count: float = 1.0) -> dict:
    try:
        r = requests.post(f"{API_BASE}/api/placements", timeout=30, json={
            "cook_id": cook_id, "destination": "slot", "count": float(count), "date": date, "meal": meal})
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    if r.status_code >= 400 or "error" in data:
        return _api_error(data, r.status_code)
    return data


def set_for_others(cook_id: int, for_others: bool, servings_to_eat=None) -> dict:
    body = {"for_others": bool(for_others)}
    if servings_to_eat is not None:
        body["servings_to_eat"] = servings_to_eat
    try:
        r = requests.patch(f"{API_BASE}/api/cooks/{cook_id}", json=body, timeout=30)
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    return data if r.status_code < 400 and "error" not in data else _api_error(data, r.status_code)


def delete_cook(cook_id: int) -> dict:
    try:
        r = requests.delete(f"{API_BASE}/api/cooks/{cook_id}", timeout=30)
        data = r.json()
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    return data if r.status_code < 400 else _api_error(data, r.status_code)


def delete_placement(placement_id: int) -> dict:
    try:
        r = requests.delete(f"{API_BASE}/api/placements/{placement_id}", timeout=30)
        data = r.json() if r.content else {}
    except (requests.exceptions.RequestException, ValueError) as e:
        return {"error": f"API request failed: {e}"}
    return data if r.status_code < 400 else _api_error(data, r.status_code)
