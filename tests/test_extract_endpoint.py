"""POST /extract: a duplicate is not a failure, and a failure keeps its reason."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import api_server
import mcp_server


@pytest.fixture
def client():
    with api_server.app.test_client() as c:
        yield c


def _run(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


@patch("api_server.subprocess.run")
def test_saved_recipe_still_reports_success(run, client):
    run.return_value = _run(stdout="Fetching\nSAVED: /v/Recipes/Soup.md\n")
    r = client.post("/extract", json={"url": "https://example.com/soup"})
    assert r.status_code == 200
    assert r.get_json() == {"status": "success", "recipe": "Soup"}


@patch("api_server.subprocess.run")
def test_existing_recipe_is_200_exists_not_500(run, client):
    run.return_value = _run(
        stdout="Fetching\nRecipe already exists: /v/Recipes/Soup.md\n")
    r = client.post("/extract", json={"url": "https://example.com/soup"})
    assert r.status_code == 200
    body = r.get_json()
    assert body["status"] == "exists"
    assert body["recipe"] == "Soup"


@patch("api_server.subprocess.run")
def test_failure_prefers_stderr(run, client):
    run.return_value = _run(returncode=1, stdout="chatter\n",
                            stderr="Error: Instagram refused the Reel\n")
    r = client.post("/extract", json={"url": "https://example.com/x"})
    assert r.status_code == 500
    assert r.get_json()["message"] == "Error: Instagram refused the Reel"


@patch("api_server.subprocess.run")
def test_failure_falls_back_to_last_stdout_line(run, client):
    run.return_value = _run(returncode=1, stdout="step 1\nNo recipe found\n\n",
                            stderr="")
    r = client.post("/extract", json={"url": "https://example.com/x"})
    assert r.status_code == 500
    assert r.get_json()["message"] == "No recipe found"


@patch("api_server.subprocess.run")
def test_failure_with_no_output_keeps_the_generic_words(run, client):
    run.return_value = _run(returncode=1)
    r = client.post("/extract", json={"url": "https://example.com/x"})
    assert r.get_json()["message"] == "Extraction failed"


def test_mcp_reports_exists_as_already_in_library():
    msg = mcp_server._extract_message({"status": "exists", "recipe": "Soup"})
    assert "already in the library: Soup" in msg
    assert not msg.startswith("Recipe saved")
    assert not msg.startswith("Error")


def test_mcp_keeps_real_failure_message():
    msg = mcp_server._extract_message(
        {"status": "error", "message": "Error: Instagram refused the Reel"})
    assert msg.startswith("Error:")
    assert "Instagram refused" in msg


def test_add_recipe_page_handles_exists():
    with api_server.app.test_client() as c:
        body = c.get("/add-recipe").get_data(as_text=True)
    assert "'exists'" in body


# --- fix round 1: a saved or existing recipe clears its dead-letter record ---

def _seed(tmp_path, monkeypatch, urls):
    import json
    monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
    (tmp_path / "dead_letter.json").write_text(
        json.dumps([{"url": u, "error": "x"} for u in urls]))


def _left(tmp_path):
    import json
    return [i["url"] for i in json.loads((tmp_path / "dead_letter.json").read_text())]


@patch("api_server.subprocess.run")
def test_saved_extract_clears_that_urls_dead_letter(run, client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, ["https://a.example/1", "https://b.example/2"])
    run.return_value = _run(stdout="SAVED: /v/Recipes/Soup.md\n")
    client.post("/extract", json={"url": "https://a.example/1"})
    assert _left(tmp_path) == ["https://b.example/2"]


@patch("api_server.subprocess.run")
def test_exists_extract_clears_that_urls_dead_letter(run, client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, ["https://a.example/1"])
    run.return_value = _run(stdout="Recipe already exists: /v/Recipes/Soup.md\n")
    client.post("/extract", json={"url": "https://a.example/1"})
    assert not (tmp_path / "dead_letter.json").exists() or _left(tmp_path) == []


@patch("api_server.subprocess.run")
def test_failed_extract_keeps_the_dead_letter(run, client, tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, ["https://a.example/1"])
    run.return_value = _run(returncode=1, stderr="boom")
    client.post("/extract", json={"url": "https://a.example/1"})
    assert _left(tmp_path) == ["https://a.example/1"]


@patch("api_server.subprocess.run")
def test_clearing_failure_never_fails_the_request(run, client, tmp_path, monkeypatch):
    monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
    (tmp_path / "dead_letter.json").write_bytes(b"\xff\xfe")
    run.return_value = _run(stdout="SAVED: /v/Recipes/Soup.md\n")
    r = client.post("/extract", json={"url": "https://a.example/1"})
    assert r.status_code == 200 and r.get_json()["status"] == "success"
