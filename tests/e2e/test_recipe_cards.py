"""The words on an Obsidian recipe card, drawn in the box Obsidian gives them.

Obsidian sizes a card itself: a 24 px title row, then a 40 px row per property, each cut
off at its own edge. The card is ``contain: strict`` (checked in 1.14.4 and 1.15.1).
"""
from __future__ import annotations

import pytest

from lib import home_note

pytestmark = pytest.mark.e2e


def _card(title: str, caption: str) -> str:
    head, middle, tail = home_note._WORDS
    row = "position:absolute;left:0;right:0;overflow:hidden;"
    line = "height:24px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis"
    return (
        '<div class="card" style="position:relative;contain:strict;overflow:hidden;'
        'width:178px;height:218px;--bases-cards-background:#fff">'
        f'<div style="{row}top:142px;height:24px"><div style="{line}">'
        f"{head}{title}{middle}{caption}{tail}</div></div>"
        f'<div style="{row}top:174px;height:40px">Time<div style="{line}">{caption}</div>'
        "</div></div>")


def test_two_line_titles_are_whole_and_stay_on_their_own_card(page):
    page.set_content("<body style='font-family:sans-serif'>" + "".join(
        _card(t, "About 80 minutes") for t in
        ("Vegan Milk Bread", "Corn And Black Bean Scoopable Salad",
         "Cauliflower Steak With Butter Bean Purée And Chimichurri Sauce")))
    cards = page.locator(".card")
    for i, lines in enumerate((1, 2, 2)):
        card, words = cards.nth(i), cards.nth(i).locator("div[style*=fixed]")
        title, caption = (words.locator("> div").nth(n) for n in (0, 1))
        c, w, t, k = (x.bounding_box() for x in (card, words, title, caption))
        assert (w["x"], w["width"]) == (c["x"], c["width"])
        assert w["y"] + w["height"] == c["y"] + c["height"], "the words left their card"
        assert round(t["height"] / 18.75) == lines
        assert t["y"] + t["height"] <= k["y"], "the title runs into the caption"
        assert k["y"] + k["height"] <= c["y"] + c["height"]
    assert cards.nth(1).locator("div[style*=line-clamp]").evaluate(
        "e => e.scrollHeight <= e.clientHeight"), "a 35-letter title was cut"
