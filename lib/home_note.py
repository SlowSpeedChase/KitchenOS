"""The picture-first front page in Obsidian: ``Home.md``, the cards base behind it, and
``Plan.md``, which holds the live planner.

``Dashboards/Recipe Cards.base`` holds every view; ``Home.md`` embeds them. Both are
generated, read-only views, rewritten by ``write`` when something they show changed
(``scripts/vault_sync.py check`` calls it every 15 minutes).

Obsidian cannot read the plan ledger or the inventory, so the server picks the recipes and
each view filters on that list of names. Views that only need a recipe's own fields (by
cuisine, by kind, newest) filter live, so a new recipe shows up at once.

Offline by design: pictures are vault files, never web addresses. ``Plan.md`` is the one
exception: changing the plan needs the server, so it needs Tailscale.
"""
from __future__ import annotations

import json
import random
import sys
import unicodedata
from datetime import date
from typing import Callable, Iterable, Optional

import yaml

from lib import cook_now, meal_loader, paths, recipe_cards, recipe_index, window_view
from lib.recipe_time import parse_minutes
from lib.seasonality import calculate_season_score
from lib.today import today as _today
from lib.web_origin import web_origin

BASE = "Recipe Cards.base"
PER_SECTION = 8
QUICK_MINUTES = 30
#: A cuisine with fewer recipes than this is reached through By Cuisine instead.
OWN_VIEW = 5
_KIND_ICONS = {"Mains": "🍽️", "Breakfast": "🍳", "Sides": "🥗", "Snacks": "🍿",
               "Desserts": "🍰", "Drinks": "🥤"}


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _q(value) -> str:
    """A value as a string literal in an Obsidian formula."""
    return json.dumps(_nfc(str(value)), ensure_ascii=False)


def _any_of(values) -> str:
    return "[" + ", ".join(_q(v) for v in values) + "]"


def _lookup(pairs, default: str) -> str:
    """Nested ifs: formulas have no dictionary and lists have no indexOf."""
    out = default
    for name, value in reversed(list(pairs)):
        out = f"if(file.basename == {_q(name)}, {value}, {out})"
    return out


def _quick_minutes(fm_total: Optional[int], prep, cook) -> Optional[int]:
    """The longer of the stated total and prep + cook: many totals leave the cooking out."""
    parts = [parse_minutes(prep), parse_minutes(cook)]
    summed = sum(parts) if all(p is not None for p in parts) else None
    known = [m for m in (fm_total, summed) if m]
    return max(known) if known else None


def _planned(day: date, known: set[str]) -> list[tuple[str, str]]:
    """(recipe, "Thursday lunch") for the next seven days, first appearance only."""
    payload = window_view.window_payload(day, paths.vault_root(), paths.recipes_dir())
    out: dict[str, str] = {}
    for d in payload["days"]:
        for meal in d["meals"]:
            names = [meal["name"]]
            if meal.get("kind") != "recipe":
                plate = meal_loader.load_meal(meal["name"])
                names = [s.recipe for s in plate.sub_recipes] if plate else []
            when = "Today" if d["date"] == day.isoformat() else d["day"]
            for name in names:
                if name in known:
                    out.setdefault(name, f"{when} {meal['meal']}")
    return list(out.items())


def _section(build: Callable[[], list]) -> list:
    """One broken source must not take the rest of Home down with it."""
    try:
        return build()
    except Exception as e:  # noqa: BLE001 - unattended; the section is left out
        print(f"Warning: a Home section could not be built: {e}", file=sys.stderr)
        return []


def _picks(day: date) -> dict[str, list[tuple[str, str]]]:
    """Section -> [(recipe, caption)], chosen here because Obsidian cannot."""
    from lib import dislike_guard, serving_ledger
    from lib.meal_suggester import exclude_disliked
    from lib.recipe_parser import parse_recipe_file

    library = recipe_index.get_recipe_index(paths.recipes_dir(), include_ingredients=True)
    known = {r["name"] for r in library}
    liked = _section(lambda: exclude_disliked(library))
    meals = [r for r in liked if cook_now.meal_tier_for(r.get("dish_type")) == "meal"]

    def frontmatter(name):
        text = (paths.recipes_dir() / f"{name}.md").read_text(encoding="utf-8")
        return parse_recipe_file(text)["frontmatter"]

    items = {r["name"]: r.get("ingredient_items") or [] for r in library}

    def noted(picks):
        """Name any mild dislike in the caption: it may be suggested, never silently."""
        out = []
        for name, caption in picks:
            found = dislike_guard.mild_hits(items[name])
            out.append((name, f"{caption} · has {', '.join(found)}" if found else caption))
        return out

    def quick():
        out = []
        for r in meals:
            if not r.get("total_time_minutes"):
                continue
            fm = frontmatter(r["name"])
            minutes = _quick_minutes(r["total_time_minutes"], fm.get("prep_time"),
                                     fm.get("cook_time"))
            if minutes and minutes <= QUICK_MINUTES:
                out.append((r["name"], f"{minutes} min"))
        return noted(_todays(out, day, "quick"))

    def season():
        now = [(r["name"],) for r in meals if day.month in (r["peak_months"] or [])]
        out = []
        for (name,) in _todays(now, day, "season"):
            produce = [p for p in (frontmatter(name).get("seasonal_ingredients") or [])
                       if calculate_season_score([p], day.month)]
            out.append((name, ", ".join(produce[:2]).capitalize() or "In season"))
        return noted(out)

    def cook():
        result = cook_now.generate(recipe_index=liked, limit=PER_SECTION)
        return noted((r["recipe"], f"{round(r['coverage'] * 100)}% on hand")
                     for r in result["recipes"] if r["have"])

    def freezer():
        counts: dict[str, float] = {}
        for row in serving_ledger.freezer_contents():
            if row["recipe"] in known:
                counts[row["recipe"]] = counts.get(row["recipe"], 0) + float(row["count"])
        return [(n, f"{c:g} serving{'' if c == 1 else 's'}") for n, c in counts.items()]

    return {"This Week": _section(lambda: _planned(day, known)), "Cook Now": _section(cook),
            "Quick": _section(quick), "In Season": _section(season),
            "Freezer": _section(freezer)}


def _todays(candidates: list, day: date, salt: str) -> list:
    """A different handful each day, the same one all day."""
    candidates = sorted(candidates)
    return random.Random(f"{day.isoformat()}-{salt}").sample(
        candidates, min(PER_SECTION, len(candidates)))


#: The words on a card: the title on up to two lines, the caption under it. Obsidian gives a
#: title one line and cuts the rest, and changing that needs a CSS snippet on every device.
#: A card is ``contain: strict``, so ``fixed`` means "within this card" and escapes the
#: one-line box. The plain caption row stays in the view, hidden behind this block: it is
#: what makes the card tall enough.
_WORDS = ('<div style="position:fixed;left:0;right:0;bottom:0;height:76px;z-index:1;'
          'box-sizing:border-box;padding:8px 10px;background:var(--bases-cards-background);'
          'display:flex;flex-direction:column;justify-content:space-between;'
          'white-space:normal;line-height:1.25">'
          '<div style="font-size:15px;font-weight:600;color:var(--text-normal);'
          'display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;'
          'overflow:hidden;overflow-wrap:anywhere">', '</div>'
          '<div style="font-size:13px;font-weight:400;color:var(--text-muted);'
          'white-space:nowrap;overflow:hidden;text-overflow:ellipsis">', '</div></div>')


def _words(caption: str) -> str:
    """A formula for a whole card's text. ``caption``: the formula of its second line."""
    head, middle, tail = (_q(part) for part in _WORDS)
    return (f"html({head} + escapeHTML(formula.name) + {middle} + "
            f"escapeHTML({caption}) + {tail})")


def _view(name: str, filters: list[str], order: list[str], **extra) -> dict:
    view = {"type": "cards", "name": name}
    if filters:
        view["filters"] = {"and": filters}
    return {**view, "order": order, "image": "formula.photo", "imageFit": "cover",
            "imageAspectRatio": 0.75, "cardSize": 210, **extra}


_CAPTION = {"This Week": "when", "Cook Now": "have", "Quick": "time", "In Season": "season",
            "Freezer": "frozen"}
_CAPTION_LABEL = {"when": "Planned", "have": "Pantry", "time": "Time", "season": "Now",
                  "frozen": "Freezer"}


def _groups(library: list[dict]) -> tuple[dict, dict]:
    """Tidy cuisine -> raw values, kind -> raw values, biggest cuisine first."""
    cuisines: dict[str, dict] = {}
    kinds: dict[str, set] = {}
    for r in library:
        raw = r.get("cuisine")
        g = cuisines.setdefault(recipe_cards.kitchen(raw), {"n": 0, "raw": set()})
        g["n"] += 1
        if raw:
            g["raw"].add(str(raw))
        if r.get("dish_type"):
            kinds.setdefault(cook_now.group_for(r["dish_type"]), set()).add(str(r["dish_type"]))
    ordered = sorted(cuisines.items(), key=lambda kv: (kv[0] == recipe_cards.OTHER, -kv[1]["n"]))
    return dict(ordered), {k: kinds[k] for k in cook_now.DISH_TYPE_GROUPS if k in kinds}


def render(day: date, lost_photos: Iterable[str] = ()) -> tuple[str, str]:
    """(the base, the Home note). ``lost_photos``: recipes naming an image that is gone."""
    library = recipe_index.get_recipe_index(paths.recipes_dir())
    picks = _picks(day)
    cuisines, kinds = _groups(library)

    cuisine_formula = _q(recipe_cards.OTHER)
    for group, g in cuisines.items():
        if g["raw"] and group != recipe_cards.OTHER:
            cuisine_formula = (f"if({_any_of(sorted(g['raw']))}.contains(cuisine), "
                               f"{_q(group)}, {cuisine_formula})")
    usable = "banner"
    if lost := sorted(lost_photos):
        usable += f" && !{_any_of(lost)}.contains(file.basename)"
    formulas = {
        "photo": f'if({usable}, banner, '
                 'link("Recipes/Images/Cards/" + file.basename + ".svg"))',
        "name": "if(short_title, short_title, file.basename)",
        "kitchen": cuisine_formula,
        "card": _words('if(total_time, total_time.toString(), "")'),
    }
    views = []
    for section, rows in picks.items():
        if not rows:
            continue
        caption = _CAPTION[section]
        formulas[caption] = _lookup(((n, _q(c)) for n, c in rows), '""')
        formulas[f"{caption}_card"] = _words(f"formula.{caption}")
        formulas[f"{caption}_rank"] = _lookup(((n, i) for i, (n, _) in enumerate(rows)), "999")
        views.append(_view(
            section, [f"{_any_of(n for n, _ in rows)}.contains(file.basename)"],
            [f"formula.{caption}_card", f"formula.{caption}"],
            sort=[{"property": f"formula.{caption}_rank", "direction": "ASC"}]))
    newest = [{"property": "date_added", "direction": "DESC"},
              {"property": "file.name", "direction": "ASC"}]
    plain = ["formula.card", "note.total_time"]
    views.append(_view("Newest", [], plain, sort=newest, limit=PER_SECTION))
    views.append(_view("All Recipes", [], plain,
                       sort=[{"property": "file.name", "direction": "ASC"}]))
    views.append(_view("By Cuisine", [], plain,
                       groupBy={"property": "formula.kitchen", "direction": "ASC"}))
    own = [g for g, v in cuisines.items() if v["n"] >= OWN_VIEW and g != recipe_cards.OTHER]
    for group in own:
        views.append(_view(group, [f"formula.kitchen == {_q(group)}"], plain, sort=newest))
    for kind, raw in kinds.items():
        views.append(_view(kind, [f"{_any_of(sorted(raw))}.contains(dish_type)"], plain,
                           sort=newest))

    base = yaml.safe_dump({
        "filters": {"and": ['file.folder == "Recipes"', 'file.ext == "md"']},
        "formulas": formulas,
        "properties": {
            **{f"formula.{f}": {"displayName": "Recipe"}
               for f in formulas if f in ("name", "card") or f.endswith("_card")},
            "note.total_time": {"displayName": "Time"},
            **{f"formula.{c}": {"displayName": _CAPTION_LABEL[c]}
               for c in _CAPTION.values() if c in formulas},
        },
        "views": views,
    }, allow_unicode=True, sort_keys=False, width=10_000)
    return base, _home(picks, own, kinds)


def _link(view: str, label: str) -> str:
    return f"[[{BASE}#{view}|{label}]]"


def _home(picks: dict, cuisines: list[str], kinds: dict) -> str:
    def embed(title, section):
        return [f"## {title}", "", f"![[{BASE}#{section}]]", ""] if picks[section] else []

    lines = [
        "---", "type: home", "cssclasses:", "  - kitchen-home", "---", "",
        "%% Generated by KitchenOS (lib/home_note.py). Changes here are overwritten. %%", "",
        "**[[Plan|📅 Plan the week]]**", "",
        "**Browse** " + " · ".join(
            [_link(k, f"{_KIND_ICONS[k]} {k}") for k in kinds]
            + [_link("All Recipes", "📚 Everything")]), "",
    ]
    lines += embed("📅 This week", "This Week") or [
        "## 📅 This week", "",
        "Nothing planned yet. [[Plan|Open the planner]]", ""]
    lines += embed("🔥 Cook now", "Cook Now")
    lines += embed("⏱️ Quick today", "Quick")
    lines += embed("🌱 In season", "In Season")
    lines += embed("❄️ In the freezer", "Freezer")
    lines += ["## ✨ Newest", "", f"![[{BASE}#Newest]]", ""]
    lines += ["## 🌍 Around the world", "",
              " · ".join([_link(c, c) for c in cuisines]
                         + [_link("By Cuisine", "All cuisines")]), ""]
    return "\n".join(lines)


#: Fills the note's pane, not the narrow reading column: the nearest positioned ancestor in
#: Obsidian's reading view is the whole scroll area under the title bar. While editing,
#: each block contains its own contents: there the frame fills the wrapper, which therefore
#: needs a height. All inline, because snippets are set up per device.
_PLAN_FRAME = ('<div style="height:85vh"><iframe src="{url}" title="Meal planner" '
               'style="position:absolute;top:0;left:0;width:100%;height:100%;border:0">'
               '</iframe></div>')


def render_plan() -> str:
    """The live website planner inside a note. It changes the same plan the website shows."""
    return "\n".join([
        "---", "type: planner", "cssclasses:", "  - kitchen-plan", "---", "",
        "%% Generated by KitchenOS (lib/home_note.py). Changes here are overwritten. %%", "",
        # Behind the planner, so it is read only when the planner did not load.
        "Nothing here? Turn on Tailscale, then open this note again.", "",
        _PLAN_FRAME.format(url=f"{web_origin()}/meal-planner"), ""])


def write(day: Optional[date] = None) -> int:
    """Refresh the cards, the base, Home and Plan. Returns how many files changed.

    Generated views, so no ``.history`` snapshot. An unchanged file is not written: every
    write is an upload to every device.
    """
    if not any(paths.recipes_dir().glob("*.md")):
        return 0
    bare = recipe_cards.without_photo()
    changed = recipe_cards.sync_cards(bare)
    base, home = render(day or _today(), [n for n, fm in bare.items() if fm.get("banner")])
    for path, text in ((paths.vault_root() / "Dashboards" / BASE, base),
                       (paths.vault_root() / "Home.md", home),
                       (paths.vault_root() / "Plan.md", render_plan())):
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            changed += 1
    return changed
