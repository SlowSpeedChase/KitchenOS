#!/usr/bin/env python3
"""Score local models on the staple-link gold set. Run before changing model or prompt.

    .venv/bin/python scripts/score_staple_links.py                  # the default model
    .venv/bin/python scripts/score_staple_links.py mistral:7b qwen3.5:9b

WRONG matters most: a wrong link hides something from the shopping list, while a
missed one only leaves today's behavior. Goes through the real shortlist and
validation, so it scores what the app would do.
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import staple_links


def score(gold: dict) -> dict:
    out = {"right": 0, "missed": [], "wrong": [], "calls": 0}
    for item, want in gold["items"].items():
        candidates = [s for s in gold["staples"] if staple_links.is_candidate(item, s)]
        got = None
        if candidates:
            out["calls"] += 1
            choice = staple_links.ask_model(item, candidates)
            got = None if choice in (None, staple_links.NO_MATCH) else candidates[choice]
        if got and got != want:
            out["wrong"].append((item, got))
        elif want and got != want:
            out["missed"].append(item)
        elif want:
            out["right"] += 1
    return out


if __name__ == "__main__":
    gold = json.loads((ROOT / "tests" / "gold" / "staple_links.json").read_text())
    links = sum(1 for want in gold["items"].values() if want)
    for model in sys.argv[1:] or [staple_links.DEFAULT_MODEL]:
        os.environ["KITCHENOS_LINK_MODEL"] = model
        started = time.time()
        r = score(gold)
        print(f"{model}: {r['right']}/{links} links found, {len(r['wrong'])} WRONG, "
              f"{r['calls']} calls in {time.time() - started:.0f}s")
        print(f"  wrong:  {r['wrong']}\n  missed: {r['missed']}")
