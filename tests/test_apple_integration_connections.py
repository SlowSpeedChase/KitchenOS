"""Apple integration must close every SQLite connection it opens.

``with sqlite3.connect(...) as conn`` commits but never closes, and on Python
3.11 a dropped connection waits for the cyclic garbage collector. The Mac app
polls these routes all day, so unclosed connections exhausted the API server's
256-file limit ("Too many open files").
"""

import ast
import gc
import os
from pathlib import Path

import pytest

import api_server

ROOT = Path(__file__).resolve().parents[1]
BASE = "/api/apple-integration"
OWNER = "00000000-0000-4000-8000-000000000001"
SOURCES = sorted((ROOT / "lib/apple_integration").glob("*.py")) + [
    ROOT / "lib/note_mutation.py"
]


def open_files():
    return len(os.listdir("/dev/fd"))


def test_polling_keeps_open_file_count_flat(tmp_db, tmp_vault):
    with api_server.app.test_client() as client:
        owner = client.post(BASE + "/owner", json={"owner_id": OWNER})
        assert owner.status_code == 200
        context = owner.json["context"]

        def poll():
            assert client.get(BASE + "/status").status_code == 200
            response = client.get(BASE + "/work", query_string=context)
            assert response.status_code == 200, response.json

        poll()  # warm caches and lazy imports
        gc.collect()
        gc.disable()  # otherwise a lucky collection hides the leak
        try:
            before = open_files()
            for _ in range(25):
                poll()
            after = open_files()
        finally:
            gc.enable()
            gc.collect()
    assert after <= before, f"leaked {after - before} file handles in 25 polls"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_connect_is_never_a_bare_context_manager(path):
    """Covers the paths the polling test does not reach."""
    bare = [
        node.lineno
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.With)
        for item in node.items
        if isinstance(item.context_expr, ast.Call)
        and isinstance(item.context_expr.func, ast.Attribute)
        and item.context_expr.func.attr == "connect"
    ]
    assert not bare, f"use `with closing(db.connect()) as conn, conn:` at lines {bare}"
