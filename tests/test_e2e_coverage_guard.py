# tests/test_e2e_coverage_guard.py
"""Every web route has an interface test, or is on a list that can only shrink.

Runs in the default suite and needs no browser: it reads what the browser tests
*claim* (tests/e2e/coverage.py) and compares that to the app's real routes and
to the step IDs in docs/GOLDEN-FLOW.md.

A new route fails here until a test in tests/e2e carries @covers("<its rule>").
It cannot be added to coverage_gaps.txt: that list is bounded by BASELINE_GAPS.
"""
import re
from pathlib import Path

import api_server
from tests.e2e.coverage import collect_claims
from tests.e2e.coverage_baseline import BASELINE_GAPS

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "tests" / "e2e"
GAPS_FILE = E2E / "coverage_gaps.txt"
#: Not behaviour a person or Claude reaches: a liveness probe and file serving.
EXEMPT = {"/health", "/images/<path:filename>"}


def _routes() -> set[str]:
    return {r.rule for r in api_server.app.url_map.iter_rules() if r.endpoint != "static"}


def _gaps() -> dict[str, str]:
    out = {}
    for line in GAPS_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        route, _, reason = line.partition("|")
        out[route.strip()] = reason.strip()
    return out


CLAIMS = collect_claims(E2E)


def test_every_route_is_tested_exempt_or_a_known_gap():
    missing = _routes() - set(CLAIMS.routes) - EXEMPT - set(_gaps())
    assert not missing, (
        "routes with no interface test. Add @covers(...) to a test in tests/e2e "
        f"that drives each one: {sorted(missing)}")


def test_the_gap_list_only_shrinks():
    added = set(_gaps()) - BASELINE_GAPS
    assert not added, f"new gaps are not allowed; write the test instead: {sorted(added)}"


def test_the_gap_list_has_no_stale_entries():
    gaps = set(_gaps())
    stale = (gaps & set(CLAIMS.routes)) | (gaps - _routes())
    assert not stale, f"remove from coverage_gaps.txt (now tested, or gone): {sorted(stale)}"


def test_every_gap_says_why():
    blank = [r for r, why in _gaps().items() if not why]
    assert not blank, f"gap entries need 'route | reason': {blank}"


def test_claims_name_real_routes():
    unknown = set(CLAIMS.routes) - _routes()
    assert not unknown, {r: CLAIMS.routes[r] for r in sorted(unknown)}


def test_golden_steps_and_tests_match_one_to_one():
    doc = (REPO / "docs" / "GOLDEN-FLOW.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"\bGF-[A-Z]\d+\b", doc))
    claimed = set(CLAIMS.steps)
    assert documented - claimed == set(), f"golden steps with no test: {sorted(documented - claimed)}"
    assert claimed - documented == set(), f"tests for steps not in the document: {sorted(claimed - documented)}"
