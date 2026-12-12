"""Shopping list template generation.

Creates markdown shopping list files with checkboxes and send button.
"""

import base64
import json

from templates.meal_plan_template import format_week_range


def generate_shopping_list_markdown(week: str, items: list[str],
                                    on_hand: list[str] | None = None,
                                    check_pantry: list[str] | None = None,
                                    inventory_matches: list[str] | None = None,
                                    generated_items: list[str] | None = None,
                                    shopping_rows=None, shopping_metadata: str | None = None) -> str:
    """Generate shopping list markdown.

    Args:
        week: Week identifier like '2026-W04'
        items: List of formatted ingredient strings — what to buy
        on_hand: Legacy compatibility input for confirmed inventory-credit notes.
        check_pantry: Legacy compatibility input for uncertain match notes.
        inventory_matches: Inventory-matched demand rendered as **plain bullets,
            never checkboxes**. `parse_shopping_list_file` collects every `- [ ]`
            line regardless of section, so a checkbox here would be sent to
            Reminders and return as a phantom manual item on regeneration.
        generated_items: Items produced from recipes, excluding preserved manual
            additions. Stored as encoded metadata so a later regeneration can
            distinguish provenance even when inventory removes a generated item.
        shopping_rows: Validated ShoppingRow records from the row-aware writer.
        shopping_metadata: Encoded v3 identity snapshots from that writer.

    Returns:
        Formatted markdown string
    """
    # The date range *is* the title — a week number identifies nothing to a human.
    # Falls back to the raw id only when the id is malformed.
    try:
        title = f"# Shopping List - {format_week_range(week)}"
    except ValueError:
        title = f"# Shopping List - {week}"

    lines = [
        title,
        "",
        f"Generated from [[{week}|Meal Plan]]",
    ]

    if generated_items is not None:
        payload = base64.urlsafe_b64encode(
            json.dumps(generated_items, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        lines.extend(["", f"<!-- kitchenos-generated-items-v2:{payload} -->"])

    if shopping_metadata is not None:
        lines.extend(["", f"<!-- kitchenos-shopping-v3:{shopping_metadata} -->"])

    lines.extend(["", "## Need to purchase", ""])

    # Add checklist items
    for item in items:
        lines.append(f"- [ ] {item}")

    for row in shopping_rows or []:
        checked = "x" if row.completed else " "
        lines.append(f"- [{checked}] {row.text} <!-- kitchenos-item:{row.id} -->")

    all_inventory_matches = list(inventory_matches or [])
    all_inventory_matches.extend(on_hand or [])
    all_inventory_matches.extend(check_pantry or [])
    if all_inventory_matches:
        lines.extend([
            "",
            "## Inventory matches — verify",
            "",
            "<!-- These ingredients matched inventory and are excluded from"
            " Reminders. Verify the actual amount and food form before shopping."
            " Nothing here was deducted from inventory. -->",
            "",
        ])
        lines.extend(f"- {note}" for note in all_inventory_matches)

    # Add buttons
    lines.extend([
        "",
        "---",
        "",
        "```button",
        "name Add Ingredients",
        "type command",
        "action QuickAdd: Add Ingredients to Shopping List",
        "```",
        "",
        "```button",
        "name Send to Reminders",
        "type link",
        f"action kitchenos://send-to-reminders?week={week}",
        "```",
        "",
    ])

    return '\n'.join(lines)


def generate_living_list_markdown(label: str, shopping_rows, shopping_metadata: str,
                                  inventory_matches: list[str] | None = None) -> str:
    """The living list, ``Shopping Lists/Next 7 Days.md``.

    Same row and metadata format as a weekly note, but titled by its window
    (``label`` from ``print_week.format_window_label``), with no meal-plan link
    and no Reminders button: a window has no week to link or send.
    """
    lines = [
        f"# Shopping List - Next 7 days ({label})",
        "",
        f"<!-- kitchenos-shopping-v3:{shopping_metadata} -->",
        "",
        "## Need to purchase",
        "",
    ]
    for row in shopping_rows:
        checked = "x" if row.completed else " "
        lines.append(f"- [{checked}] {row.text} <!-- kitchenos-item:{row.id} -->")
    if inventory_matches:
        lines.extend([
            "",
            "## Inventory matches — verify",
            "",
            "<!-- These ingredients matched inventory and are not on the list."
            " Verify the actual amount and food form before shopping."
            " Nothing here was deducted from inventory. -->",
            "",
        ])
        lines.extend(f"- {note}" for note in inventory_matches)
    lines.append("")
    return '\n'.join(lines)


def generate_filename(week: str) -> str:
    """Generate filename for shopping list.

    Args:
        week: Week identifier like '2026-W04'

    Returns:
        Filename like '2026-W04.md'
    """
    return f"{week}.md"
