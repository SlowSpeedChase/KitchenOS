#!/usr/bin/env python3
"""Daily refresh of the Obsidian views (6:15am, com.kitchenos.dashboard-update).

Cook Now.md and Home (``lib/home_note.py``). The name is historical: it used to repoint a
canvas dashboard that Home replaced, and the LaunchAgent still calls this path.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def refresh_cook_now() -> None:
    """This run is Cook Now.md's reliable daily refresh: the generate_meal_plan.py hook only
    fires when a new week file is created."""
    try:
        from lib import cook_now
        cook_now.write_note()
        print("Updated Cook Now.md")
    except Exception as e:
        print(f"Warning: Cook Now refresh failed: {e}", file=sys.stderr)


def refresh_home() -> None:
    try:
        from lib import home_note
        print(f"Home: {home_note.write()} file(s) changed")
    except Exception as e:
        print(f"Warning: Home refresh failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    try:
        import setproctitle
        setproctitle.setproctitle("kitchenos-dashboard-update")
    except ImportError:
        pass
    refresh_cook_now()
    refresh_home()
