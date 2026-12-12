"""Pages the Selene Home page links to: /add-recipe, /nutrition, bare /cooking-packet."""
from unittest.mock import patch

import pytest

import api_server


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("KITCHENOS_AUTH_MODE", "open")
    api_server.app.config["TESTING"] = True
    with api_server.app.test_client() as c:
        yield c


def test_add_recipe_page_renders_form(client):
    r = client.get("/add-recipe")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert 'id="add-form"' in body and "fetch('/extract'" in body
    assert 'href="/"' in body  # home chrome


@patch("lib.plan_week.current_week", return_value="2026-W49")
def test_nutrition_redirects_to_this_weeks_plan(_, client):
    r = client.get("/nutrition")
    assert r.status_code == 302 and r.headers["Location"].endswith("/plan-week?week=2026-W49")


def test_nutrition_passes_a_valid_week_and_drops_junk(client):
    assert client.get("/nutrition?week=2026-W50").headers["Location"].endswith("/plan-week?week=2026-W50")
    with patch("lib.plan_week.current_week", return_value="2026-W49"):
        assert client.get("/nutrition?week=<x>").headers["Location"].endswith("/plan-week?week=2026-W49")


def test_nutrition_start_redirects_to_the_window(client, monkeypatch):
    r = client.get("/nutrition?start=2026-12-11")
    assert r.status_code == 302 and r.headers["Location"].endswith("/plan-week?start=2026-12-11")
    assert client.get("/nutrition?start=today").headers["Location"].endswith("/plan-week?start=today")


def test_nutrition_junk_start_falls_back_to_this_week(client):
    with patch("lib.plan_week.current_week", return_value="2026-W49"):
        r = client.get("/nutrition?start=junk")
    assert r.headers["Location"].endswith("/plan-week?week=2026-W49")


@patch("lib.plan_week.current_week", return_value="2026-W49")
def test_bare_cooking_packet_opens_this_week(_, client):
    r = client.get("/cooking-packet")
    assert r.status_code == 200 and "2026-W49" in r.get_data(as_text=True)


def test_cooking_packet_still_rejects_bad_or_double_week(client):
    assert client.get("/cooking-packet?week=nope").status_code == 400
    assert client.get("/cooking-packet?week=2026-W49&week=2026-W50").status_code == 400


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "not a url", "https://", 42])
@patch("api_server.subprocess.run")
def test_extract_rejects_non_http_urls_before_running_anything(run, client, url):
    r = client.post("/extract", json={"url": url})
    assert r.status_code == 400 and run.call_count == 0
