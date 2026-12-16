"""Buttons in generated plan and shopping notes.

They open the website page that does the job. The old ``kitchenos://`` links needed a
helper app that exists on no device, and never could have worked on an iPad.
``lib/note_view`` recognises these addresses and renders real buttons on that page.
"""
from __future__ import annotations

import re

from lib.web_origin import web_origin

#: On the shopping-list page, says which of its two jobs the button meant.
SEND = "#send-to-reminders"


def _button(name: str, week: str, anchor: str = "") -> list[str]:
    return ["```button", f"name {name}", "type link",
            f"action {web_origin()}/current/shopping-list?week={week}{anchor}", "```"]


def shopping_list(week: str) -> list[str]:
    """For a meal plan: open that week's list, or the page that generates it."""
    return _button("Shopping List", week)


def send_to_reminders(week: str) -> list[str]:
    """For a shopping list: open the page that checks off, adds and sends."""
    return _button("Check Off or Send to Reminders", week, SEND)


_BLOCK = r"```button\n(?:(?!```).*\n)*?"
_OLD_PLAN = re.compile(_BLOCK + r"action kitchenos://generate-shopping-list\?week=([\w-]+)\n```")
_OLD_SEND = re.compile(_BLOCK + r"action kitchenos://send-to-reminders\?week=([\w-]+)\n```")
_OLD_ADD = re.compile(_BLOCK + r"action QuickAdd: Add Ingredients to Shopping List\n```\n*")


def modernize(text: str) -> str:
    """Replace the dead buttons of an existing note, leaving everything else alone."""
    if "kitchenos://" not in text:
        return text
    text = _OLD_ADD.sub("", text)
    text = _OLD_PLAN.sub(lambda m: "\n".join(shopping_list(m[1])), text)
    return _OLD_SEND.sub(lambda m: "\n".join(send_to_reminders(m[1])), text)
