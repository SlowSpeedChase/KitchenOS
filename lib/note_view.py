"""Render KitchenOS's own generated vault notes as phone-readable HTML.

`/current/meal-plan` and `/current/shopping-list` used to 302 to
``obsidian://open?vault=…``. From a phone browser that either dead-ends or ejects
you into another app, so two of the six "Plan & cook" entries were unusable on the
device this project exists for. They render here instead, keeping an explicit
"Open in Obsidian" link for desktop use.

This is **not** a general Markdown renderer and must not grow into one — KitchenOS
has exactly one runtime dependency (Flask) and adding a Markdown library to display
two files we generate ourselves would be a poor trade. It handles the narrow syntax
that `templates/shopping_list_template.py` and `templates/meal_plan_template.py`
actually emit: ATX headings, task-list items, blockquotes, wikilinks, and the
```button fence. Anything else falls through as an escaped paragraph, which is the
right failure: unknown syntax shows up as visible text rather than vanishing.

Checkbox state is rendered **read-only, exactly as the note has it**. Making the
boxes tickable in the browser would create a second source of truth for what's
already in the cart, diverging from the note the moment either side is touched —
and "the vault note is the truth" is a load-bearing invariant here.
"""

from __future__ import annotations

import re
from html import escape
from typing import Optional
from urllib.parse import quote

_H = re.compile(r"^(#{1,6})\s+(.*)$")
_TASK = re.compile(r"^\s*-\s+\[( |x|X)\]\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
_FENCE = re.compile(r"^```(\w*)\s*$")


def _inline(text: str) -> str:
    """Escape a line, then re-introduce the inline syntax we support.

    Order matters: escape first so note content can never inject markup, and only
    then substitute wikilinks — which become real recipe links, so a planned meal
    is one tap from the recipe that makes it.
    """
    out = escape(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)

    def link(m: re.Match) -> str:
        target, label = m.group(1), m.group(2) or m.group(1)
        # `[[Meal: X]]` names a composite plate, not a recipe, so /recipe/<X>
        # would be a guaranteed 404 — the plate has no page of its own. Legacy
        # weeks still carry this form (rebuild_meal_plan_markdown writes it), so
        # render the label as plain text rather than a link that cannot be
        # honoured. Same posture as dropping a button whose action has no route.
        if target.startswith("Meal:"):
            return label
        return f'<a class="wl" href="/recipe/{quote(target)}">{label}</a>'

    # The pattern runs against already-escaped text; [[ ]] and | survive escaping
    # untouched, so the match is unaffected.
    return _WIKILINK.sub(link, out)


#: The shopping note's verify section (templates/shopping_list_template.py).
_INV_HEADING = re.compile(r"^inventory matches\b", re.IGNORECASE)
#: A whole-line HTML comment: an author's note to Obsidian readers, never page text.
_COMMENT_LINE = re.compile(r"^\s*<!--.*-->\s*$")
#: "Assumed on hand — small amounts from packages you have: salt, oil"
_ON_HAND = re.compile(r"^assumed on hand\b[^:]*:\s*(.*)$", re.IGNORECASE)

#: Match-kind suffix (shopping_list_generator._inventory_match_note) →
#: (badge label, tone). Tone "ok" needs nothing from you; "check" wants a look
#: in the cupboard before you shop; "buy" means some still goes in the cart.
_INV_KINDS: list[tuple[str, str, str]] = [
    ("exact match; enough", "Covered", "ok"),
    ("assumed on hand", "On hand", "ok"),
    ("same food, other name", "Other name", "check"),
    ("related item", "Similar item", "check"),
    ("package quantity unknown", "Check amount", "check"),
    ("different units", "Different units", "check"),
    ("quantity unknown", "Check amount", "check"),
]
_STILL_NEEDED = re.compile(r"^exact match;\s*(.+?)\s+still needed$", re.IGNORECASE)


def _inventory_badge(kind: str) -> tuple[str, str]:
    m = _STILL_NEEDED.match(kind)
    if m:
        return f"Buy {m.group(1)} more", "buy"
    low = kind.lower()
    for prefix, label, tone in _INV_KINDS:
        if low.startswith(prefix):
            return label, tone
    return "Check it", "check"


def _inventory_row(text: str) -> str:
    """One inventory match as a two-line row with a status badge.

    Parses ``"{needed} → {inventory row} ({qty}) — {kind}"``. Anything that does
    not fit renders as plain text in the same row, so a new note format degrades
    to readable rather than vanishing.
    """
    m = _ON_HAND.match(text)
    if m:
        chips = "".join(f'<span class="chip">{_inline(x.strip())}</span>'
                        for x in m.group(1).split(", ") if x.strip())
        return ('<li class="inv-onhand"><div class="inv-what">Pantry basics, assumed on hand'
                f'</div><div class="chips">{chips}</div></li>')

    need, sep, rest = text.partition(" → ")
    have, dash, kind = rest.rpartition(" — ")
    if not (sep and dash):
        return f'<li><div class="inv-what">{_inline(text)}</div></li>'
    qty = ""
    if have.endswith(")") and " (" in have:
        have, _, qty = have.rpartition(" (")
        qty = qty[:-1]
    label, tone = _inventory_badge(kind)
    qty_html = f' <span class="inv-qty">· {_inline(qty)}</span>' if qty and qty != "1 ct" else ""
    return (f'<li class="inv-{tone}">'
            f'<div class="inv-main"><div class="inv-what">{_inline(need)}</div>'
            f'<div class="inv-have">You have: {_inline(have)}{qty_html}</div></div>'
            f'<span class="badge badge-{tone}">{escape(label)}</span></li>')


def render(markdown: str, week: Optional[str] = None) -> str:
    """Render one generated note as an HTML fragment."""
    html: list[str] = []
    in_list = False
    in_inventory = False
    fence: Optional[str] = None
    fenced: list[str] = []

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            html.append("</ul>")
            in_list = False

    # These comments are storage metadata, never visible ingredient text.
    markdown = re.sub(
        r"<!-- kitchenos-(?:item|shopping-v3|generated-items(?:-v2)?):[^>]* -->",
        "", markdown)
    for raw in markdown.splitlines():
        line = raw.rstrip()

        # --- fenced blocks ---
        m = _FENCE.match(line)
        if m and fence is None:
            close_list()
            fence = m.group(1) or "text"
            fenced = []
            continue
        if fence is not None:
            if line.strip() == "```":
                html.append(_render_fence(fence, fenced, week))
                fence = None
            else:
                fenced.append(line)
            continue

        if not line.strip():
            close_list()
            continue

        m = _H.match(line)
        if m:
            close_list()
            # The note's own H1 is dropped: the page already has a title, and two
            # competing headings at the top just wastes the phone's first screen.
            level = len(m.group(1))
            if level == 2:
                in_inventory = bool(_INV_HEADING.match(m.group(2)))
            if in_inventory and level == 2:
                html.append('<h2 class="inv-h">Already in your kitchen</h2>'
                            '<p class="inv-hint">Matched your inventory, so it’s off the '
                            'list. Anything not marked Covered is worth a quick look before you shop. '
                            'Nothing was taken out of inventory.</p>')
            elif level > 1:
                html.append(f"<h{level}>{_inline(m.group(2))}</h{level}>")
            continue

        if _COMMENT_LINE.match(line):
            continue

        m = _TASK.match(line)
        if m:
            if not in_list:
                html.append('<ul class="tasks">')
                in_list = True
            done = m.group(1).lower() == "x"
            cls = " class=\"done\"" if done else ""
            box = "☑" if done else "☐"
            html.append(f'<li{cls}><span class="box">{box}</span>'
                        f'<span>{_inline(m.group(2))}</span></li>')
            continue

        m = _QUOTE.match(line)
        if m:
            close_list()
            html.append(f'<blockquote>{_inline(m.group(1))}</blockquote>')
            continue

        m = _BULLET.match(line)
        if m and in_inventory:
            if not in_list:
                html.append('<ul class="inv">')
                in_list = True
            html.append(_inventory_row(m.group(1)))
            continue
        if m:
            if not in_list:
                html.append('<ul class="tasks">')
                in_list = True
            html.append(f'<li><span>{_inline(m.group(1))}</span></li>')
            continue

        close_list()
        html.append(f"<p>{_inline(line)}</p>")

    close_list()
    if fence is not None:                      # unterminated fence
        html.append(_render_fence(fence, fenced, week))
    return "\n".join(html)


# Obsidian button actions we can honour in a browser, mapped to the HTTP endpoint
# that does the same job. Both are `kitchenos://` URLs handled by a macOS helper app
# that no longer exists after the machine rebuild — and being macOS-only, neither
# ever worked from a phone. These are the dead triggers this renderer revives.
_BUTTON_ACTIONS = {
    "generate-shopping-list": ("gen", "Generate shopping list"),
    "send-to-reminders": ("remind", "Send to Reminders"),
}

_ACTION = re.compile(r"kitchenos://([a-z-]+)\?week=([\w-]+)")


def _render_fence(kind: str, lines: list[str], week: Optional[str]) -> str:
    """Render a fenced block. Known ``button`` actions become working HTML buttons.

    Dispatch is on the action the block actually declares — never on the page's own
    week. An earlier version fell back to "generate shopping list" whenever it
    couldn't parse an action, which made the shopping list's *three* buttons render
    as three identical Generate buttons, including the Obsidian ``type command``
    one that has no web equivalent at all.

    A button we can't honour renders as nothing. It would be a `QuickAdd:` command
    or another Obsidian-only action, and a dead control is worse than an absent one.
    """
    if kind != "button":
        return f"<pre>{escape(chr(10).join(lines))}</pre>"

    action = ""
    for ln in lines:
        if ln.strip().startswith("action "):
            action = ln.strip()[len("action "):].strip()

    m = _ACTION.search(action)
    if not m:
        return ""
    verb, wk = m.group(1), m.group(2)
    if verb not in _BUTTON_ACTIONS:
        return ""
    cls, label = _BUTTON_ACTIONS[verb]
    return f'<button class="{cls}" data-week="{escape(wk)}">{label}</button>'
