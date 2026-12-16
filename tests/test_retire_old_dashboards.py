"""The one-time vault tidy: nothing lost, and safe to run twice."""
import json
import os

from scripts.retire_old_dashboards import POINTER, retire

PLAN = ("# Plan\n\n```button\nname Generate Shopping List\ntype link\n"
        "action kitchenos://generate-shopping-list?week=2026-W51\n```\n\n[[Stew]] x2\n")


def _vault(v):
    for d in ("Dashboards", "Meal Plans", "Shopping Lists"):
        (v / d).mkdir()
    (v / "Home.canvas").write_text("old home")
    (v / "Dashboards/Discover.md").write_text("old discover")
    (v / "Dashboards/On Track.md").write_text("keep")
    (v / POINTER).write_text("old canvas")
    (v / "Meal Plans/2026-W51.md").write_text(PLAN)
    return v


def test_preview_changes_nothing(tmp_path):
    v = _vault(tmp_path)
    assert len(retire(v, apply=False)) == 4
    assert (v / "Home.canvas").exists() and not (v / "_Archive").exists()
    assert "kitchenos://" in (v / "Meal Plans/2026-W51.md").read_text()


def test_originals_are_archived_and_the_startup_page_still_opens(tmp_path):
    v = _vault(tmp_path)
    retire(v, apply=True)
    old = v / "_Archive/dashboards"
    assert (old / "Home.canvas").read_text() == "old home"
    assert (old / "KitchenOS Dashboard.canvas").read_text() == "old canvas"
    assert (v / "Dashboards/On Track.md").read_text() == "keep"
    assert json.loads((v / POINTER).read_text())["nodes"][0]["file"] == "Home.md"
    assert retire(v, apply=True) == []
    assert (old / "KitchenOS Dashboard.canvas").read_text() == "old canvas"


def test_plan_notes_keep_their_meals_backup_and_task_ticks(tmp_path):
    v = _vault(tmp_path)
    plan, tasks = v / "Meal Plans/2026-W51.md", v / "Meal Plans/2026-W51.tasks.json"
    tasks.write_text("{}")
    os.utime(plan, (1000, 1000))
    os.utime(tasks, (2000, 2000))
    retire(v, apply=True)
    assert "[[Stew]] x2" in plan.read_text() and "kitchenos://" not in plan.read_text()
    assert next((v / "Meal Plans/.history").glob("*.md")).read_text() == PLAN
    assert tasks.stat().st_mtime >= plan.stat().st_mtime
