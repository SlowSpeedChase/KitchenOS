"""Planning from a recipe note: the button, one tap, and the plan the website shows."""
from __future__ import annotations

import re
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest
import requests

from lib import home_note
from lib.web_origin import web_origin
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e


def _a_recipe(live_server) -> str:
    resp = requests.get(live_server.url("/api/recipes"), timeout=60).json()
    return (resp if isinstance(resp, list) else resp["recipes"])[0]["name"]


def _cooks(live_server, name, day, slot):
    week = date.fromisoformat(day).strftime("%G-W%V")
    board = requests.get(live_server.url(f"/api/week-board/{week}"), timeout=30).json()
    return [c for c in board["cooks"]
            if (c["recipe"], c["date"], c["meal"]) == (name, day, slot)]


@pytest.fixture
def another_origin():
    """Serve one HTML page from its own port. A page faked with ``page.route`` counts as
    public, and the browser will not let a public page frame a local one."""
    servers = []

    def serve(body: str) -> str:
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<!DOCTYPE html><body>{body}</body>".encode())

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/"
    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


@covers("/add-to-meal-plan", "/api/cooks/<int:cook_id>")
def test_one_tap_plans_it_and_undo_takes_it_back(live_server, page, page_errors):
    name = _a_recipe(live_server)
    page.set_viewport_size({"width": 820, "height": 1180})
    page.goto(live_server.url(f"/add-to-meal-plan?recipe={quote(name)}.md"))
    cell = page.locator("button.pick").nth(5 * 4 + 2)  # five days on, snack
    day, slot = cell.get_attribute("value").split()
    before = len(_cooks(live_server, name, day, slot))
    cell.click()

    page.wait_for_selector("#undo")
    assert name in page.locator("#done").inner_text()
    assert not re.search(r"\d{4}-W\d\d", page.locator("body").inner_text())
    assert len(_cooks(live_server, name, day, slot)) == before + 1

    page.click("#undo")
    page.wait_for_function("document.getElementById('done').textContent.includes('Removed')")
    assert len(_cooks(live_server, name, day, slot)) == before
    assert page_errors == []


@covers("/add-to-meal-plan")
def test_the_week_fits_a_phone(live_server, page, page_errors):
    page.set_viewport_size({"width": 375, "height": 700})
    page.goto(live_server.url(f"/add-to-meal-plan?recipe={quote(_a_recipe(live_server))}"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator("button.pick").count() == 28
    assert page_errors == []


@covers("/meal-planner")
def test_the_plan_note_embeds_a_planner_that_can_change_the_plan(
        live_server, page, another_origin):
    """The note's own HTML, framed by a page of another origin as Obsidian does."""
    frame_html = next(ln for ln in home_note.render_plan().splitlines() if "<iframe" in ln)
    page.set_viewport_size({"width": 820, "height": 1180})
    # How Obsidian holds a note: the scrolling pane, and a narrow column inside it.
    page.goto(another_origin(
        '<div id="pane" style="position:relative;overflow:auto;width:700px;height:900px">'
        f'<div style="max-width:400px;margin:auto">'
        f'{frame_html.replace(web_origin(), live_server.base_url)}</div></div>'))
    assert page.locator("iframe").bounding_box() == page.locator("#pane").bounding_box()
    planner = page.frame_locator("iframe")
    planner.locator(".recipe-card").first.wait_for(timeout=20_000)
    inner = next(f for f in page.frames if f.url.startswith(live_server.base_url))
    name = _a_recipe(live_server)
    day = date.today().isoformat()
    made = inner.evaluate("""async ([recipe, week, date]) => {
        const r = await fetch('/api/cooks', {method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({recipe, week, date, meal: 'snack', scale: 1,
                                  servings_produced: 4})});
        return [r.status, (await r.json()).id];
    }""", [name, date.today().strftime("%G-W%V"), day])
    assert made[0] in (200, 201)
    assert made[1] in [c["id"] for c in _cooks(live_server, name, day, "snack")]
    requests.delete(live_server.url(f"/api/cooks/{made[1]}"), timeout=30)
