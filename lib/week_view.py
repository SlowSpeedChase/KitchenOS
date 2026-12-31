"""Render a week's meal-plan Markdown from the serving ledger.

The ledger (SQLite) is authoritative; this module regenerates the weekly
Markdown as a human-readable Obsidian view after every ledger mutation.
Weeks the ledger has never owned (no rows AND no plan file) are left
alone so legacy hand-edited plans and the link-scan shopping fallback
keep working; ``import_legacy_week`` converts a hand-edited week into
ledger cooks before the first mutation renders over it.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from lib import day_summary, note_buttons, paths, serving_ledger, stored_twice
from lib.meal_plan_parser import get_week_start_date, fmt_mult
from templates.meal_plan_template import format_week_range

MEALS = ("breakfast", "lunch", "snack", "dinner")
MEAL_LABELS = {"breakfast": "Breakfast", "lunch": "Lunch",
               "snack": "Snack", "dinner": "Dinner"}
_LINK = re.compile(r"\[\[([^\]|#]+)")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday",
             "Friday", "Saturday", "Sunday")


def _slot_lines(date_iso: str, meal: str, cooks: list[dict]) -> list[str]:
    lines: list[str] = []
    # A plate's members are consecutive here (cooks_for_week orders by id and a
    # bundle's rows are written in one transaction), so a caption is emitted
    # whenever the bundle changes.
    #
    # Deliberately NOT `[[Meal: X]] x1` as the slot's line. extract_meals_for_day
    # takes the *first* wikilink in a slot, so that form would parse back as a
    # meal and flatten_to_recipes would re-derive the sub-recipes from the
    # .meal.md file rather than from the ledger — if the plate has been edited
    # since it was placed, the week note would stop describing what is actually
    # on the board. A `>` line carries no wikilink and so is invisible to
    # extract_meals_for_day, import_legacy_week and extract_recipe_links alike.
    last_bundle = None
    for cook in cooks:
        if cook["date"] == date_iso and cook["meal"] == meal:
            bundle = cook.get("bundle_id")
            if bundle and bundle != last_bundle:
                lines.append(f"> Plate: {cook['bundle_name']}")
            last_bundle = bundle
            lines.append(f"[[{cook['recipe']}]] x{fmt_mult(cook['scale'])}")
            frozen = sum(p["count"] for p in cook["placements"]
                         if p["destination"] == "freezer")
            trashed = sum(p["count"] for p in cook["placements"]
                          if p["destination"] == "trash")
            summary = []
            if frozen:
                summary.append(f"Freezer: {fmt_mult(frozen)}")
            if trashed:
                summary.append(f"Trash: {fmt_mult(trashed)}")
            if cook["unassigned"] > 0:
                summary.append(f"Unassigned: {fmt_mult(cook['unassigned'])}")
            if summary:
                lines.append("> " + " · ".join(summary))
    # NOTE: "(leftover xN)" is display text; parse_meal_plan sees the link but not N — leftover-only slots round-trip with servings=1. Ledger weeks are re-rendered from the DB, so nothing is lost.
    for cook in cooks:
        for p in cook["placements"]:
            if (p["destination"] == "slot" and p["date"] == date_iso
                    and p["meal"] == meal
                    and not (cook["date"] == date_iso and cook["meal"] == meal)):
                lines.append(
                    f"[[{cook['recipe']}]] (leftover x{fmt_mult(p['count'])})")
    return lines


def render_week_markdown(week: str, recipes_dir) -> str:
    year, week_num = int(week[:4]), int(week.split("-W")[1])
    start = get_week_start_date(year, week_num)
    cooks = serving_ledger.cooks_for_week(week)
    # Leftovers from other weeks placed into this week's days:
    extra = serving_ledger.placements_for_week(week)
    known_ids = {c["id"] for c in cooks}
    foreign_cook_ids = {p["cook_id"] for p in extra
                        if p["cook_id"] not in known_ids}
    cooks += [serving_ledger.get_cook(cid) for cid in sorted(foreign_cook_ids)]
    # The day lines come from the one source (lib/day_summary). They are a
    # snapshot: Obsidian shows what was true when the ledger last changed. Only a
    # week the ledger holds gets them — the empty skeleton written after the last
    # cook is deleted must not pick up the old file's links as a plan.
    days: dict = {}
    if cooks:
        try:
            days = day_summary.for_week(week, recipes_dir)["days"]
        except Exception:
            days = {}   # a bad targets note or recipe must not stop the note being written

    def fmt_date(d):
        return d.strftime("%b %-d")

    end = start + timedelta(days=6)
    lines = [
        f"# Meal Plan - {format_week_range(week)}",
        "",
        *note_buttons.shopping_list(week),
        "",
    ]
    for i, day_name in enumerate(DAY_NAMES):
        d = start + timedelta(days=i)
        date_iso = d.isoformat()
        lines.append(f"## {day_name} ({fmt_date(d)})")
        for meal in MEALS:
            lines.append(f"### {MEAL_LABELS[meal]}")
            lines.extend(_slot_lines(date_iso, meal, cooks))
        lines.append("### Notes")
        day = days.get(date_iso)
        # A line with no [[wikilink]] is invisible to every reader of this file:
        # extract_meals_for_day, import_legacy_week and
        # shopping_list_generator.extract_recipe_links all match on links only.
        if day and day["planned"]:
            lines.append(f"Totals: {day['text']}")
        lines.append("")
        lines.append("")
    return "\n".join(lines)


def real_links(text: str) -> Counter:
    """The ``[[links]]`` of a plan file that can be a meal, by recipe identity.

    A ``[[X]] (leftover xN)`` line is this module's rendering of a placement,
    never a meal of the file's own, so it is not counted.
    """
    return Counter(stored_twice.same_recipe(name)
                   for line in text.splitlines() if "(leftover" not in line
                   for name in _LINK.findall(line))


def holds_hand_content(week: str, text: str) -> bool:
    """Whether a plan file holds anything the ledger's render would not
    reproduce: a real meal link, or a line (notes) the render lacks. Only such
    a file is worth a ``.history`` snapshot before it is replaced."""
    render = render_week_markdown(week, paths.recipes_dir())
    if text == render:
        return False
    if real_links(text) - real_links(render):
        return True
    return not set(text.splitlines()) <= set(render.splitlines())


def write_week_markdown(week: str, *, links_imported: bool = False,
                        backup: bool = True) -> None:
    """Regenerate the week's Markdown view from the ledger.

    A week the ledger has never owned (no rows AND no plan file) is
    skipped. When the plan file exists but the ledger just emptied (last
    cook deleted), the clean empty skeleton is written so stale cards and
    [[links]] don't linger (the link-scan grocery fallback would see
    phantom recipes).

    **No wipe.** The one rule for a file that holds meals the ledger may
    never have seen: the legacy import runs FIRST, before the mutation
    (``api_server._import_legacy_if_first_write``), and only then may the file
    be replaced. This is the lowest point every regeneration passes, so the
    rule is enforced here: when the new render would drop a real link of the
    current file (``real_links``; leftover lines don't count) and the caller
    does not pass ``links_imported=True`` — i.e. the import hook did not run
    for this week — the file is left alone, unchanged, and a warning is
    logged. A future route that forgets the hook leaves a stale file, never a
    wiped one. When the import did run, the file is replaced, and a backup is
    taken first exactly as the import hook takes it (``create_backup``);
    ``backup=False`` when the hook already snapshotted this file in the same
    request (one snapshot per week per request). A week that has cooks of its
    own after the change is replaced (with that backup) even without the
    hook: its file is the ledger's mirror by definition, and leaving it stale
    served an old plan to every reader of the file.

    Deciding this here without the hook is not possible: after the mutation,
    "the last cook of this week was just deleted" (its ``[[X]] x1`` line is the
    ledger's own) and "a mixed week lost its leftover" (``[[Oats]]`` was never
    imported) leave the same rows and the same file. Importing here instead
    would be wrong too: with the placement already gone, the written-back
    ``[[Stew]]`` line can no longer be recognised and would come back as a
    whole-batch cook.
    """
    import logging
    from lib.backup import create_backup
    from lib.note_mutation import mutation_lock

    plan_file = paths.meal_plans_dir() / f"{week}.md"
    # All writers, including ordinary API regeneration, serialize the complete
    # read/render/write. The Calendar drainer retains this same reentrant lock
    # until its queue acknowledgement, so an older render cannot overwrite it.
    with mutation_lock(plan_file):
        cooks = serving_ledger.cooks_for_week(week)
        placements = serving_ledger.placements_for_week(week)
        if not cooks and not placements and not plan_file.exists():
            return
        content = render_week_markdown(week, paths.recipes_dir())

        # Skip an identical rewrite. This is called from `_regen_weeks` on *every*
        # ledger mutation — including a PATCH that only records a make-again
        # verdict, which changes nothing in the rendered markdown. Rewriting the
        # same bytes still moves the mtime, and the prep-tasks sidecar is keyed on
        # `sidecar_mtime >= plan_mtime`, so each no-op write re-staled it and
        # re-armed a full LLM round trip on the next /prep visit (measured at
        # 25.7 s in that state). Same reasoning as `backup.write_note`'s no-op,
        # without the snapshot generated views don't want.
        try:
            current = plan_file.read_text(encoding="utf-8") if plan_file.exists() else None
        except (OSError, UnicodeDecodeError) as e:
            log = logging.getLogger(__name__)
            # Unreadable or not UTF-8: what it holds cannot be known. A week
            # with no cooks of its own may hold the only copy of a plan, so it
            # is left alone (no wipe). A week with cooks of its own has a
            # generated mirror: leaving it would serve a stale plan forever,
            # so it is snapshotted byte for byte (create_backup copies bytes)
            # and regenerated — even when no snapshot is possible.
            if not day_summary.has_own_cooks(week):
                log.warning("week view %s left alone: plan file unreadable (%s)", week, e)
                return
            if backup:
                try:
                    create_backup(plan_file)
                except OSError as be:
                    log.warning("week view %s: unreadable mirror replaced with no "
                                "backup possible (%s; %s)", week, e, be)
            plan_file.write_text(content, encoding="utf-8")
            return
        if current == content:
            return
        if current is not None and real_links(current) - real_links(content):
            # A week with cooks of its own (by week or date) is the ledger's: its
            # file is a generated mirror by definition (a link added to it by hand
            # was never a plan), so it is replaced — a stale mirror is what the
            # connector's get_meal_plan would serve. Only a week with no cooks of
            # its own can hold meals the ledger has never seen.
            if not links_imported and not day_summary.has_own_cooks(week):
                logging.getLogger(__name__).warning(
                    "week view %s left alone: it holds meals the ledger has not "
                    "imported (the import hook did not run for this write)", week)
                return
            if backup:
                create_backup(plan_file)

        plan_file.write_text(content, encoding="utf-8")


def recipe_base_servings(recipe_name: str) -> float:
    """Per-recipe servings from frontmatter, falling back to 4.

    Reads via a fresh ``paths.recipes_dir()`` call so tests that
    monkeypatch ``KITCHENOS_VAULT`` after import see the right directory.
    """
    from lib.recipe_parser import parse_recipe_file
    path = paths.recipes_dir() / f"{recipe_name}.md"
    if not path.exists():
        return 4.0
    try:
        fm = parse_recipe_file(path.read_text(encoding="utf-8"))["frontmatter"]
        servings = fm.get("servings")
        return float(servings) if servings else 4.0
    except Exception:
        return 4.0


def _legacy_entries(week: str):
    """(date, meal, entry, first) for each slot entry of the week's file:
    ``(leftover`` lines and written-back placements (``stored_twice``)
    excluded. ``import_legacy_week`` turns only the ``first`` entry of a slot
    into a cook (the historical one-entry-per-slot rule); the others are
    reported as not carried over."""
    from lib.meal_plan_parser import parse_meal_plan
    plan_file = paths.meal_plans_dir() / f"{week}.md"
    if not plan_file.exists():
        return
    year, week_num = int(week[:4]), int(week.split("-W")[1])
    content = plan_file.read_text(encoding="utf-8")
    content = "\n".join(line for line in content.splitlines()
                        if "(leftover" not in line)
    unmatched = stored_twice.placed(serving_ledger.placements_for_week(week))
    for day_data in parse_meal_plan(content, year, week_num, all_entries=True):
        date_iso = day_data["date"].isoformat()
        for meal in MEALS:
            kept = stored_twice.drop_written_back(
                day_data.get(meal) or [], date_iso, meal, unmatched)
            for i, entry in enumerate(kept):
                yield date_iso, meal, entry, i == 0


def unimported_meals(week: str) -> list[dict]:
    """The meals a mixed week's file holds that the ledger has not imported.

    Only for a week with slot placements (a foreign leftover) and no cooks of
    its own — the planner draws that week on the board, where these lines
    would otherwise be invisible. Read only: nothing is written on a page
    load. ``POST /api/week-board/<week>/convert`` imports those with
    ``carried_over`` true; every entry is listed, so one it will drop shows."""
    if day_summary.has_own_cooks(week):
        return []
    if not any(p.get("destination") == "slot"
               for p in serving_ledger.placements_for_week(week)):
        return []
    return [{"date": d, "meal": m, "name": e.name, "kind": e.kind,
             "servings": float(e.servings), "carried_over": first}
            for d, m, e, first in _legacy_entries(week)]


def markdown_meals(week: str) -> list[dict]:
    """The meals a week's plan file holds that the ledger does not.

    Empty for a week with cooks of its own: there the file is a generated
    mirror, and reading it back would show every meal twice. Read only.
    """
    if day_summary.has_own_cooks(week):
        return []
    return [{"date": d, "meal": m, "name": e.name, "kind": e.kind,
             "servings": float(e.servings)}
            for d, m, e, _first in _legacy_entries(week)]


def import_legacy_week(week: str, skipped: list | None = None) -> list[int]:
    """One-time conversion of a hand-edited week's Markdown to ledger cooks.

    Walks the week's plan file (if any) via parse_meal_plan and creates one
    cook per filled slot: scale = the entry's servings multiplier,
    servings_produced = recipe frontmatter servings x scale (fallback 4),
    all of it placed at that slot (legacy assumption: eaten there).
    Lines containing ``(leftover`` are display text this module renders
    for slot placements — they never represent a cook, so they are
    dropped before parsing. A plain ``[[X]]`` line that is one of the week's
    placements written back (a leftover stored twice, which the old grid save
    produced) is skipped too, by ``stored_twice.drop_written_back`` — the rule
    ``day_summary`` counts the same week by — so the leftover is not imported
    as a second, whole-batch cook. The first entry left in a slot is imported
    (the historical one-entry-per-slot shape). Callers must guard against
    weeks that already have cooks of their own; this function does not.
    A ``[[Meal: X]]`` entry becomes a *bundle* — one cook per sub-recipe that
    still knows which plate it came from. It used to flatten into N independent
    cooks, losing the bundle at the moment of conversion, so the board could
    never draw the plate it had just imported.
    Returns the created cook ids. A slot's further entries are not imported;
    each is appended to ``skipped`` (week, date, meal, name) so the caller can
    name it — the backup taken before the import still holds it.
    """
    from lib import meal_bundle, meal_loader
    from lib.meal_plan_parser import flatten_to_recipes
    imported: list[int] = []
    for date_iso, meal, entry, first in _legacy_entries(week):
        if not first:
            if skipped is not None:
                skipped.append({"week": week, "date": date_iso, "meal": meal,
                                "name": entry.name})
            continue
        if entry.kind == "meal":
            meal_def = meal_loader.load_meal(entry.name,
                                             meals_dir=paths.meals_dir())
            if meal_def is not None and meal_def.sub_recipes:
                # Each member is placed at its SHARE, not at its whole batch
                # like the plain path below. That difference is the point: a
                # plate of a 4-serving main and a half-batch side is one
                # plate, and placing everything reported 4 + 1 servings'
                # worth of macros where the plate is 1 + 0.5. This is a
                # visible number change on any legacy week holding a plate.
                bundle = serving_ledger.create_bundle(
                    meal_def.name,
                    meal_bundle.plan_bundle(meal_def, entry.servings),
                    week, date=date_iso, meal=meal)
                imported.extend(c["id"] for c in bundle["cooks"])
                continue
            # Unknown or empty meal: fall through, so it lands as one plain
            # cook named after the bundle — what flatten_to_recipes already
            # does with an unresolvable [[Meal: X]].

        for sub in flatten_to_recipes(entry, meals_dir=paths.meals_dir()):
            scale = float(sub.servings)
            servings_produced = recipe_base_servings(sub.name) * scale
            cook = serving_ledger.create_cook(
                recipe=sub.name, week=week, scale=scale,
                servings_produced=servings_produced,
                date=date_iso, meal=meal,
                initial_placement_count=servings_produced)
            imported.append(cook["id"])
    return imported
