# tests/e2e/_connector.py
"""Call KitchenOS connector tools the way Claude chat does, against the scratch server.

A child process, because lib/mcp_tools binds API_BASE at import and the vault
and DB paths are read from the environment at import too.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from tests.e2e.conftest import REPO

_MARK = "@@TOOLS@@"
_DRIVER = (
    "import json, sys, mcp_server\n"
    "out = [getattr(mcp_server, n)(**kw) for n, kw in json.loads(sys.argv[1])]\n"
    f"print({_MARK!r} + json.dumps(out))\n"
)


def run_tools(server, calls):
    env = {
        **os.environ,
        "KITCHENOS_MCP_API_BASE": server.base_url,
        "KITCHENOS_VAULT": str(server.vault),
        "KITCHENOS_DB": str(server.db),
        "KITCHENOS_NO_LLM": "1",
        "ANTHROPIC_API_KEY": "",
        "OPENAI_API_KEY": "",
    }
    done = subprocess.run(
        [sys.executable, "-c", _DRIVER, json.dumps(calls)],
        env=env, cwd=REPO, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(l for l in reversed(done.stdout.splitlines()) if l.startswith(_MARK))
    return json.loads(line[len(_MARK):])
