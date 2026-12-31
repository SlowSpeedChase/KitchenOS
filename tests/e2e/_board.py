"""Helpers for the day-board browser tests.

Every test owns a window of seven far-future dates, so a cook one test adds can
never show up on another test's board. Windows are 28 days apart because a test
may reach one week back (the On hand row) and one week forward (Later).
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import requests

IPAD_LANDSCAPE = {"width": 1180, "height": 820}
IPAD_PORTRAIT = {"width": 820, "height": 1180}

_FIRST = date(2031, 1, 6)       # a Monday


def window(n: int) -> list[str]:
    """Seven ISO dates for the test that claims window ``n``. One ``n`` per test."""
    first = _FIRST + timedelta(days=28 * n)
    return [(first + timedelta(days=i)).isoformat() for i in range(7)]


def add_cook(server, recipe: str, day: str, meal: str = "dinner",
             servings: float = 6, placed: float = 1) -> dict:
    made = requests.post(server.url("/api/cooks"), timeout=30, json={
        "recipe": recipe, "week": date.fromisoformat(day).strftime("%G-W%V"),
        "scale": 1.0, "servings_produced": servings, "date": day, "meal": meal,
        "initial_placement_count": placed})
    assert made.status_code == 201, made.text
    return made.json()


def _query(server, sql: str, args: tuple) -> list:
    conn = sqlite3.connect(server.db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def cook_row(server, cook_id: int):
    """``(week, date, meal, cooked_at, scale)`` as saved, or None once deleted."""
    rows = _query(server, "SELECT week, date, meal, cooked_at, scale FROM cooks"
                          " WHERE id = ?", (cook_id,))
    return rows[0] if rows else None


def placements(server, cook_id: int) -> dict:
    """``{(destination, date, meal): count}`` as saved."""
    return {(dest, day, meal): count for dest, day, meal, count in _query(
        server, "SELECT destination, date, meal, count FROM placements"
                " WHERE cook_id = ?", (cook_id,))}


def open_board(page, server, start: str, viewport: dict = IPAD_LANDSCAPE) -> None:
    page.set_viewport_size(viewport)
    page.goto(server.url(f"/meal-planner?view=board&start={start}"),
              wait_until="domcontentloaded")
    page.wait_for_selector(f'.db-row[data-date="{start}"]')


def finger_drag(page, source, target, steps: int = 8) -> None:
    """A real touch drag (pointerType "touch") between two elements' centres.

    Sent through the DevTools protocol because Playwright's touchscreen can
    only tap. Chromium turns these into the pointer events an iPad sends.
    """
    a, b = source.bounding_box(), target.bounding_box()
    x0, y0 = a["x"] + a["width"] / 2, a["y"] + a["height"] / 2
    x1, y1 = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
    cdp = page.context.new_cdp_session(page)

    def touch(kind, x=None, y=None):
        points = [] if x is None else [{"x": x, "y": y}]
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    touch("touchStart", x0, y0)
    for i in range(1, steps + 1):
        touch("touchMove", x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
    touch("touchEnd")
    cdp.detach()


def freezer_count(page) -> float:
    """The Freezer zone's count. The freezer is one for the whole server, so a
    test compares before and after instead of asserting an absolute number."""
    return float(page.locator("#db-freezer-count").inner_text())


def tile(page, cook_id: int, day: str):
    return page.locator(f'.db-tile[data-cook="{cook_id}"][data-date="{day}"]')


def pill(page, cook_id: int):
    return page.locator(f'.db-pill[data-cook="{cook_id}"]')


def row(page, day: str):
    return page.locator(f'.db-row[data-date="{day}"]')
