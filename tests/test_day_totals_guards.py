"""Track T guards: a day's macros are rounded once, in lib/day_summary, and no
T1 module invents a target. T2/T3 add their modules to the lists below."""
import ast
import re
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: Python modules that print a day's macros: only round_half_up may call round().
ROUNDING_MODULES = ["lib/day_summary.py", "lib/week_view.py"]
#: Files that may hold no default target. T2 adds lib/print_week.py; T3 adds
#: lib/nutrition_dashboard.py and lib/meal_suggester.py.
NO_DEFAULT_TARGETS = ["lib/day_summary.py", "lib/macro_targets.py", "lib/food_log.py",
                      "lib/week_view.py", "static/day-macros.js"]
_DEFAULT_MARKERS = ("_DEFAULT_TARGETS", "default targets", "DEFAULT_DAILY_PROTEIN",
                    "calories=2000", '"calories": 2000')


def _round_calls_outside_round_half_up(path: str) -> list[int]:
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "round_half_up":
            allowed |= {id(n) for n in ast.walk(node)}
    return [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id == "round" and id(n) not in allowed]


def test_only_round_half_up_rounds_a_macro():
    for path in ROUNDING_MODULES:
        assert _round_calls_outside_round_half_up(path) == [], \
            f"{path} rounds outside day_summary.round_half_up"


def _js_function(text: str, name: str) -> str:
    m = re.search(rf"function {name}\(.*?\n        \}}\n", text, re.S)
    assert m, f"{name} not found in the planner"
    return m.group(0)


def test_no_script_rounds_or_adds_a_day_macro():
    renderer = (REPO / "static" / "day-macros.js").read_text(encoding="utf-8")
    planner = (REPO / "templates" / "meal_planner.html").read_text(encoding="utf-8")
    for body in [renderer] + [_js_function(planner, n)
                              for n in ("renderDayTotals", "refreshDayTotals")]:
        assert not re.search(r"Math\.(round|floor|ceil|trunc)|toFixed|parseFloat|\+=", body), body[:80]


def test_no_t1_module_holds_a_default_target():
    for path in NO_DEFAULT_TARGETS:
        text = (REPO / path).read_text(encoding="utf-8")
        for marker in _DEFAULT_MARKERS:
            assert marker not in text, f"{path} holds a default target ({marker!r})"


def test_no_targets_note_means_no_targets(tmp_vault, tmp_db):
    from lib import day_summary, food_log, macro_targets
    assert set(macro_targets.read_targets(tmp_vault).values()) == {None}
    assert set(food_log.load_targets().values()) == {None}
    out = day_summary.for_dates([date(2026, 12, 14)], tmp_vault, tmp_vault / "Recipes")
    assert set(out["targets"].values()) == {None}


def test_the_share_of_day_summary_is_gone():
    from lib import day_summary, serving_ledger
    for name in ("day_summary", "headline", "notes", "text"):
        assert not hasattr(day_summary, name), f"day_summary.{name} is still there"
    assert not hasattr(serving_ledger, "_day_summaries")
    source = (REPO / "templates" / "meal_planner.html").read_text(encoding="utf-8")
    assert "weekBoard.day_summary" not in source and "sum.short" not in source
