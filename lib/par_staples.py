"""Par-level staples: items that are always kept stocked.

A par staple is ``(name, quantity, unit, category)`` — e.g. "Greek yogurt
cups, 4 ct, dairy". When a week's shopping list is generated, every staple
whose inventory is below par is added as a **manual** row tagged ``fallback``
(see ``shopping_note.save_shopping_note(fallback_items=...)``), so the week
always has something easy to eat even when the meal plan falls through.

Not to be confused with ``config/pantry_staples.json``: those are ingredients
*assumed* on hand for recipe matching (salt, oil, cumin) and are never bought
from a par. These live in the ``par_staples`` table of ``data/kitchenos.db``
(created and seeded once by ``inventory_db._ensure_par_staples``).

On-hand quantity is read from the same pantry view the shopping list uses
(``pantry.load_pantry()``: expired rows excluded, rows summed across
locations), matched by exact ``normalize_name`` or by a remembered link
(``staple_links``: "Chicken pot stickers" counts as "frozen potstickers"). A
matching package (a bag, a box) covers a par it reaches by itself, so one bag
meets a par of 1; against a larger count its contents are unknown. A matching row whose unit cannot be compared to the
par's unit (``unit_compatibility`` → None) makes the on-hand amount
*unknown*, and an unknown staple is not added: the fallback list is an
additive convenience, and a row it cannot justify is a chore, not a help.
"""

from __future__ import annotations

import math
import re

from lib import inventory_db as db
from lib.ingredient_aggregator import (
    convert_to_base_unit,
    format_ingredient,
    get_unit_family,
    parse_amount_to_float,
    unit_compatibility,
)
from lib.ingredient_normalizer import normalize_name
from lib.inventory import CATEGORIES

FALLBACK_TAG = "fallback"
MAX_NAME = 80
MAX_UNIT = 16


def _clean_name(name) -> str:
    cleaned = re.sub(r"\s+", " ", name.strip()) if isinstance(name, str) else ""
    if not cleaned:
        raise ValueError("Staple name is required")
    if len(cleaned) > MAX_NAME:
        raise ValueError(f"Staple name is longer than {MAX_NAME} characters")
    if "<!--" in cleaned or "-->" in cleaned or "[" in cleaned or "]" in cleaned:
        raise ValueError("Staple name may not contain markup")
    return cleaned


def _clean_quantity(quantity) -> float:
    try:
        value = float(quantity)
    except (TypeError, ValueError):
        raise ValueError("Par quantity must be a number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Par quantity must be greater than zero")
    return value


def _clean_unit(unit) -> str:
    cleaned = (
        (unit or "").strip().lower() if isinstance(unit, (str, type(None))) else None
    )
    if cleaned is None:
        raise ValueError("Unit must be text")
    cleaned = cleaned or "ct"
    if len(cleaned) > MAX_UNIT or not re.fullmatch(r"[a-z][a-z .]*", cleaned):
        raise ValueError("Unit must be a short word like ct, lb, oz or gal")
    return cleaned


def _clean_category(category) -> str:
    cleaned = (
        (category or "other").strip().lower()
        if isinstance(category, (str, type(None)))
        else ""
    )
    if cleaned not in CATEGORIES:
        raise ValueError(f"Category must be one of: {', '.join(CATEGORIES)}")
    return cleaned


def list_staples() -> list[dict]:
    """Every par staple, ordered by category then name."""
    return db.fetch_par_staples()


def add_staple(name, quantity, unit="ct", category="other") -> tuple[dict, bool]:
    """Add a staple, or update the par of an existing one (matched by name).

    Returns ``(staple, created)``. Raises ValueError on invalid input.
    """
    staple = {
        "name": _clean_name(name),
        "quantity": _clean_quantity(quantity),
        "unit": _clean_unit(unit),
        "category": _clean_category(category),
    }
    created = db.upsert_par_staple(**staple)
    staple["key"] = db.par_staple_key(staple["name"])
    return staple, created


def remove_staple(name) -> dict | None:
    """Remove a staple by name; returns it, or None if there was no such staple."""
    return db.delete_par_staple(_clean_name(name))


def _is_package(unit) -> bool:
    from lib.pantry import _PACKAGE_UNITS  # lazy: pantry pulls in the recipe matcher

    return (unit or "").lower().strip() in _PACKAGE_UNITS


def on_hand(staple: dict, pantry: list[dict]) -> float | None:
    """Amount of ``staple`` in stock, in the staple's unit; None if unknowable.

    ``pantry`` is ``pantry.load_pantry()`` output: ``[{item, amount, unit}]``.
    """
    names = {normalize_name(staple["name"]), *staple.get("linked_items", ())}
    unit = staple["unit"]
    family = get_unit_family(unit)
    total = packages = 0.0
    unknown = False
    for row in pantry or []:
        if normalize_name(row.get("item") or "") not in names:
            continue
        amount = parse_amount_to_float(row.get("amount"))
        if amount is None:
            unknown = True
            continue
        how = unit_compatibility(row.get("unit") or "", unit)
        if how == "convert":
            base = convert_to_base_unit(amount, row.get("unit") or "", family)
            total += base / convert_to_base_unit(1.0, unit, family)
        elif how == "one_to_one":
            total += amount
        elif family not in ("volume", "weight") and _is_package(row.get("unit")):
            packages += amount
        else:
            unknown = True
    if packages:
        if total + packages >= staple["quantity"]:
            return total + packages
        unknown = True
    if unknown and total < staple["quantity"]:
        return None
    return total


def _format_amount(amount: float, unit: str) -> str:
    if get_unit_family(unit) in ("volume", "weight"):
        rounded = round(amount, 2)
    else:
        # Count-style units are bought whole: 2.5 cups short of a 4-cup par is 3.
        rounded = math.ceil(amount - 1e-9)
    return f"{rounded:g}"


def below_par(pantry: list[dict], staples: list[dict] | None = None) -> list[dict]:
    """Staples whose inventory is below par, with the shortfall to buy.

    Each result: ``{key, name, quantity, unit, category, on_hand, to_buy, text}``
    where ``text`` is the shopping-list line (e.g. "Greek yogurt cups ×3").
    """
    out = []
    for staple in list_staples() if staples is None else staples:
        have = on_hand(staple, pantry)
        # Unit tables round (128 fl oz is 0.9999995 gal), so allow 0.1%.
        if have is None or have >= staple["quantity"] * (1 - 1e-3):
            continue
        short = staple["quantity"] - have
        amount = _format_amount(short, staple["unit"])
        out.append(
            {
                **staple,
                "on_hand": have,
                "to_buy": float(amount),
                "text": _line(staple["name"], amount, staple["unit"]),
            }
        )
    return out


def _line(name: str, amount: str, unit: str) -> str:
    """The shopping row: "Greek yogurt cups ×3", "rotisserie chicken", "0.5 gal milk".

    Count units read as a multiplier because "3 cts Greek yogurt cups" is what
    format_ingredient would print, and nobody shops for "cts".
    """
    if get_unit_family(unit) in ("volume", "weight"):
        return format_ingredient({"item": name, "amount": amount, "unit": unit})
    return name if amount == "1" else f"{name} ×{amount}"


def fallback_items(pantry: list[dict] | None) -> list[dict] | None:
    """The ``fallback_items`` argument for ``save_shopping_note``.

    None (leave existing fallback rows alone) when there is no inventory to
    compare against, or when the staples cannot be read — a staples problem
    must never block generating the week's list.
    """
    if pantry is None:
        return None
    try:
        return [
            {"key": s["key"], "text": s["text"], "to_buy": s["to_buy"], "unit": s["unit"]}
            for s in below_par(pantry)
        ]
    except Exception:  # additive feature: log and degrade
        import logging

        logging.getLogger(__name__).exception("Par staples unavailable")
        return None
