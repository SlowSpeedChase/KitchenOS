"""Track T slice T1: the one source over HTTP, the week board, the planner day row.

Expected values are hand-computed from the fixture (conftest TOTALS_*), never by
calling the code under test.
"""
from __future__ import annotations

import pytest
import requests

from tests.e2e._totals import (MACROS, assert_same_totals, read_day_macros,
                               read_rendered_days, surface_from_records)
from tests.e2e._window import window_dates
from tests.e2e.conftest import TOTALS_TARGETS, WINDOW_TODAY
from tests.e2e.coverage import covers

pytestmark = pytest.mark.e2e

#: date -> (totals, (protein_low, calories_over), rough, meals_planned, [(excluded, reason)])
EXPECTED = {
    # W50 (ledger). Wed: Oats + Wrap + Chili = 301+450+1150 / 21+30+60 / 31+40+90 /
    # 11+15+40. A full day; protein 111 < 0.9 x 150 = 135 -> low.
    "2026-12-09": ((1901, 111, 161, 66), (True, False), False, 3, []),
    # Thu: Stew (rough, counted) + Batch (no serving count, not counted).
    "2026-12-10": ((500, 30, 50, 15), (False, False), True, 2,
                   [("Total Batch", "servings_unknown")]),
    # Sat: Chili x2 = 2300 > 1.1 x 2000 -> over. Protein 120 < 135, but dinner only: no flag.
    "2026-12-12": ((2300, 120, 180, 80), (False, True), False, 1, []),
    # W51 (markdown). Mon: Oats x1.5 | Wrap | Plate (Wrap x1 + Oats x1.5):
    # 451.5 + 450 + 901.5 = 1803; 31.5 + 30 + 61.5 = 123 < 135 -> low (full day).
    "2026-12-14": ((1803, 123, 173, 63), (True, False), False, 3, []),
    # Tue: Oats x0.5 = 150.5 / 10.5 / 15.5 / 5.5 -> halves go up.
    "2026-12-15": ((151, 11, 16, 6), (False, False), False, 1, []),
    # Wed: Stew (rough) | Batch (not counted) + Ghost Recipe (no file).
    "2026-12-16": ((500, 30, 50, 15), (False, False), True, 2,
                   [("Total Batch", "servings_unknown"), ("Ghost Recipe", "missing")]),
}


def _expected(iso: str) -> dict:
    if iso not in EXPECTED:
        return {"planned": False, "totals": None}
    totals, (low, over), rough, meals, excluded = EXPECTED[iso]
    return {"planned": True, "totals": dict(zip(MACROS, totals)), "targets": TOTALS_TARGETS,
            "flags": {"protein_low": low, "calories_over": over}, "rough": rough,
            "meals_planned": meals,
            "excluded": [{"recipe": r, "reason": c} for r, c in excluded]}


@covers("/api/day-macros")
def test_the_source_matches_the_hand_computed_plan(totals_server):
    for query, first in (("week=2026-W50", "2026-12-07"), ("week=2026-W51", "2026-12-14"),
                         ("start=today", WINDOW_TODAY)):
        body = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30).json()
        assert body["dates"] == window_dates(first), query
        assert body["targets"] == TOTALS_TARGETS, query
        for iso in body["dates"]:
            want, got = _expected(iso), body["days"][iso]
            assert got["planned"] is want["planned"], (query, iso)
            assert got["totals"] == want["totals"], (query, iso)
            if not want["planned"]:
                continue
            for field in ("targets", "flags", "rough", "meals_planned"):
                assert got[field] == want[field], (query, iso, field)
            assert [{"recipe": e["recipe"], "reason": e["reason"]}
                    for e in got["excluded"]] == want["excluded"], (query, iso)
            assert got["incomplete"] is bool(want["excluded"]), (query, iso)
    for query in ("start=today&week=2026-W50", "start=tomorrow", "week=2026-W99"):
        bad = requests.get(totals_server.url(f"/api/day-macros?{query}"), timeout=30)
        assert bad.status_code == 400 and "error" in bad.json(), query


@covers("/api/day-macros", "/api/week-board/<week>")
@pytest.mark.parametrize("week", ["2026-W50", "2026-W51"])
def test_the_week_board_carries_the_source_days(totals_server, week):
    source = read_day_macros(totals_server, week=week)
    board = requests.get(totals_server.url(f"/api/week-board/{week}"), timeout=30).json()
    assert board["day_macros"]["targets"] == TOTALS_TARGETS
    assert_same_totals(source, on_surface=surface_from_records(board["day_macros"]["days"]))
    assert board["day_macros"]["days"] == source
