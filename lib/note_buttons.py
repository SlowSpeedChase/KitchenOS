"""Buttons in generated plan, shopping and recipe notes.

They open the website page that does the job. The old ``kitchenos://`` links needed a
helper app that exists on no device, and never could have worked on an iPad.
``lib/note_view`` recognises these addresses and renders real buttons on that page.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from lib.web_origin import RETIRED_ORIGIN, web_origin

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


_ACTION = re.compile(r"^(?:> )?action .*$", re.MULTILINE)
_BLOCK = r"```button\n(?:(?!```).*\n)*?"
_OLD_PLAN = re.compile(_BLOCK + r"action kitchenos://generate-shopping-list\?week=([\w-]+)\n```")
_OLD_SEND = re.compile(_BLOCK + r"action kitchenos://send-to-reminders\?week=([\w-]+)\n```")
_OLD_ADD = re.compile(_BLOCK + r"action QuickAdd: Add Ingredients to Shopping List\n```\n*")


def current_addresses(text: str) -> str:
    """Point buttons at today's website address. The note's own words are never touched."""
    return _ACTION.sub(lambda m: RETIRED_ORIGIN.sub(lambda _: web_origin(), m[0]), text)


def modernize(text: str) -> str:
    """Replace the dead buttons of an existing note, leaving everything else alone."""
    text = current_addresses(text)
    if "kitchenos://" not in text:
        return text
    text = _OLD_ADD.sub("", text)
    text = _OLD_PLAN.sub(lambda m: "\n".join(shopping_list(m[1])), text)
    return _OLD_SEND.sub(lambda m: "\n".join(send_to_reminders(m[1])), text)


#: Plain HTML with its own style: the Buttons plugin and CSS snippets are set up per
#: device, and the server cannot put either on an iPad.
_PLAN_STYLE = ("display:block;padding:14px 20px;border-radius:12px;background:#b4532a;"
               "color:#fff;font-size:19px;font-weight:700;text-align:center;"
               "text-decoration:none")
_PLAN_LINE = re.compile(r'^<a class="kitchenos-plan"[^\n]*\n+', re.MULTILINE)
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)


def plan_it(filename: str) -> str:
    """The large button at the top of a recipe note: opens the one-tap plan page."""
    url = f"{web_origin()}/add-to-meal-plan?recipe={quote(filename, safe='')}"
    return f'<a class="kitchenos-plan" href="{url}" style="{_PLAN_STYLE}">📅 Plan it</a>\n\n'


def with_plan_button(text: str, filename: str) -> str:
    """A recipe note with exactly one, current Plan it button. No frontmatter: unchanged."""
    fm = _FRONTMATTER.match(text)
    if not fm:
        return text
    body = _PLAN_LINE.sub("", text[fm.end():], count=1).lstrip("\n")
    return f"{fm[0]}\n{plan_it(filename)}{body}"
