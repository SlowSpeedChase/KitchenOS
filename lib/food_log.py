"""Daily food log: one Markdown note per day in the vault (``Food Log/YYYY-MM-DD.md``).

The note is meant to be read *and edited* in Obsidian, so the human-editable parts
are the source of truth and everything else is derived on every write:

- ``## Entries`` — a Markdown table, one row per meal/snack/drink. Source of truth.
- ``## Notes`` — bullet list of day-level notes (headache, skipped gym). Source of truth.
- ``water_oz`` in the frontmatter — the one scalar the log owns. Source of truth.
- Frontmatter totals (calories/protein/carbs/fat/fiber) and the ``> Totals`` line
  are recomputed from the table on every write, so a hand edit to the table is
  picked up by the next read and reflected by the next write.
- Any other ``## `` section a person adds is preserved verbatim.

Nutrition for free-text foods goes through the same gram-based engine recipes use
(``lib.nutrition_engine``: local USDA FDC, then cache/LLM pick). Whole items the
engine can't size ("a ham and cheese croissant") come back unmatched; the caller
(Claude) may then supply its own estimate, which is stored with
``source=claude-estimate`` and its own confidence. Fiber is only ever a caller
estimate — the engine does not compute it.

Separate from ``Food Notes/`` (food *observations*, generated elsewhere); this
module never reads or writes there.
"""
from __future__ import annotations

import fcntl
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import yaml

from lib import paths

LOG_DIRNAME = "Food Log"
SLOTS = ("breakfast", "lunch", "dinner", "snack", "drink", "other")
SOURCES = ("fdc", "recipe", "claude-estimate", "manual", "skipped", "partial")
MAX_RANGE_DAYS = 31
MACROS = ("calories", "protein", "carbs", "fat", "fiber")
COLUMNS = ("id", "time", "slot", "food", "kcal", "protein", "carbs", "fat", "fiber",
           "confidence", "source", "recipe", "notes")
CLAUDE_DEFAULT_CONFIDENCE = 0.5
RECIPE_DEFAULT_CONFIDENCE = 0.8

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_PIPE_SPLIT = re.compile(r"(?<!\\)\|")
_ID_RE = re.compile(r"^e(\d+)$")


class FoodLogError(ValueError):
    """A request the log refuses (bad date, unknown id, …); message is user-facing."""


# ----- model -----

@dataclass
class Entry:
    id: str
    time: str = ""
    slot: str = "other"
    food: str = ""
    calories: Optional[int] = None
    protein: Optional[int] = None
    carbs: Optional[int] = None
    fat: Optional[int] = None
    fiber: Optional[int] = None
    confidence: Optional[float] = None
    source: str = "manual"
    recipe: str = ""
    notes: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Day:
    date: date
    water_oz: float = 0
    entries: list[Entry] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    extra_sections: list[str] = field(default_factory=list)

    def totals(self) -> dict:
        out = {}
        for key in MACROS:
            vals = [getattr(e, key) for e in self.entries if getattr(e, key) is not None]
            out[key] = sum(vals) if vals else (0 if key != "fiber" else None)
        out["water_oz"] = self.water_oz
        out["unestimated_entries"] = [e.id for e in self.entries
                                      if e.calories is None and e.source != "skipped"]
        return out


# ----- paths & validation -----

def log_dir() -> Path:
    return paths.vault_root() / LOG_DIRNAME


def parse_date(value: Optional[str]) -> date:
    if value in (None, "", "today"):
        return date.today()
    if value == "yesterday":
        return date.today() - timedelta(days=1)
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise FoodLogError(f"Date must be YYYY-MM-DD (got {value!r})") from None


def _check_time(value: Optional[str]) -> str:
    value = (value or "").strip()
    if value and not _TIME_RE.match(value):
        raise FoodLogError(f"Time must be 24-hour HH:MM (got {value!r})")
    return value


def _check_slot(value: Optional[str]) -> str:
    value = (value or "other").strip().lower()
    if value not in SLOTS:
        raise FoodLogError(f"Meal slot must be one of {', '.join(SLOTS)} (got {value!r})")
    return value


def day_path(d: date) -> Path:
    return log_dir() / f"{d.isoformat()}.md"


# ----- Markdown (de)serialisation -----

def _cell(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text.replace("|", "\\|")


def _uncell(text: str) -> str:
    return text.strip().replace("\\|", "|")


def _num(text: str, kind=int):
    text = text.strip().replace(",", "")
    if text in ("", "-", "—", "?"):
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return round(value, 2) if kind is float else int(round(value))


def _parse_table(lines: list[str]) -> list[Entry]:
    rows = [l for l in lines if l.strip().startswith("|")]
    if len(rows) < 2:
        return []
    header = [_uncell(c).lower() for c in _PIPE_SPLIT.split(rows[0].strip().strip("|"))]
    header = ["calories" if h == "kcal" else h for h in header]
    entries = []
    for row in rows[1:]:
        inner = row.strip()[1:]
        if inner.endswith("|") and not inner.endswith("\\|"):
            inner = inner[:-1]
        cells = [_uncell(c) for c in _PIPE_SPLIT.split(inner)]
        if all(set(c) <= set("-: ") for c in cells):
            continue  # separator row
        data = dict(zip(header, cells))
        entry = Entry(
            id=data.get("id", "").strip(),
            time=data.get("time", "").strip(),
            slot=(data.get("slot", "") or "other").strip().lower(),
            food=data.get("food", "").strip(),
            calories=_num(data.get("calories", "")),
            protein=_num(data.get("protein", "")),
            carbs=_num(data.get("carbs", "")),
            fat=_num(data.get("fat", "")),
            fiber=_num(data.get("fiber", "")),
            confidence=_num(data.get("confidence", ""), float),
            source=(data.get("source", "") or "manual").strip(),
            recipe=data.get("recipe", "").strip().removeprefix("[[").removesuffix("]]"),
            notes=data.get("notes", "").strip(),
        )
        entries.append(entry)
    # Rows typed by hand may have no id; give them one so tools can address them.
    used = {int(m.group(1)) for e in entries if (m := _ID_RE.match(e.id))}
    nxt = max(used, default=0)
    for e in entries:
        if not _ID_RE.match(e.id):
            nxt += 1
            e.id = f"e{nxt}"
    return entries


def _split_frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            try:
                fm = yaml.safe_load(text[4:end]) or {}
            except yaml.YAMLError:
                fm = {}
            return (fm if isinstance(fm, dict) else {}), text[end + 4:].lstrip("\n")
    return {}, text


def parse_day(text: str, d: date) -> Day:
    fm, body = _split_frontmatter(text)
    day = Day(date=d)
    try:
        day.water_oz = float(fm.get("water_oz") or 0)
    except (TypeError, ValueError):
        day.water_oz = 0
    if day.water_oz == int(day.water_oz):
        day.water_oz = int(day.water_oz)
    sections: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for line in body.splitlines():
        if line.startswith("## "):
            current = (line[3:].strip(), [])
            sections.append(current)
        elif current is not None:
            current[1].append(line)
    for title, lines in sections:
        key = title.lower()
        if key == "entries":
            day.entries = _parse_table(lines)
        elif key == "notes":
            day.notes = [l.strip()[2:].strip() for l in lines if l.strip().startswith(("- ", "* "))]
        else:
            day.extra_sections.append("## " + title + "\n" + "\n".join(lines).strip("\n"))
    return day


def _fmt(v) -> str:
    return "" if v is None else str(v)


def render_day(day: Day, targets: Optional[dict] = None) -> str:
    t = day.totals()
    fm = {"type": "food-log", "date": day.date, "water_oz": day.water_oz}
    for key in MACROS:
        if t[key] is not None:
            fm[key] = t[key]
    fm["entries"] = len(day.entries)
    fm["tags"] = ["food-log"]
    out = ["---", yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip(), "---",
           f"# Food Log — {day.date.strftime('%A, %b')} {day.date.day}, {day.date.year}", "",
           "> " + totals_line(t, targets or {}), "",
           "## Entries", "",
           "| " + " | ".join(COLUMNS) + " |",
           "|" + "|".join("---" for _ in COLUMNS) + "|"]
    for e in sorted(day.entries, key=lambda e: (e.time or "99:99", _id_num(e.id))):
        cells = [e.id, e.time, e.slot, e.food, _fmt(e.calories), _fmt(e.protein), _fmt(e.carbs),
                 _fmt(e.fat), _fmt(e.fiber), "" if e.confidence is None else f"{e.confidence:.2f}",
                 e.source, f"[[{e.recipe}]]" if e.recipe else "", e.notes]
        out.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    out += ["", "## Notes", ""]
    out += [f"- {n}" for n in day.notes] or []
    for extra in day.extra_sections:
        out += ["", extra]
    return "\n".join(out).rstrip("\n") + "\n"


def _id_num(entry_id: str) -> int:
    m = _ID_RE.match(entry_id)
    return int(m.group(1)) if m else 0


def totals_line(t: dict, targets: dict) -> str:
    def part(label, key, unit=""):
        have = t.get(key)
        goal = targets.get(key)
        if have is None and goal is None:
            return None
        have_s = "—" if have is None else f"{have:g}" if isinstance(have, float) else str(have)
        return f"{label} {have_s}{unit}" + (f" / {goal:g}{unit}" if goal else "")
    bits = [part("kcal", "calories"), part("protein", "protein", " g"), part("carbs", "carbs", " g"),
            part("fat", "fat", " g"), part("fiber", "fiber", " g"), part("water", "water_oz", " oz")]
    line = "Totals: " + " · ".join(b for b in bits if b)
    if t.get("unestimated_entries"):
        line += f" (not estimated yet: {', '.join(t['unestimated_entries'])})"
    return line


# ----- I/O -----

@contextmanager
def _locked():
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / ".food-log.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read_day(d: date) -> Day:
    p = day_path(d)
    if not p.exists():
        return Day(date=d)
    return parse_day(p.read_text(encoding="utf-8"), d)


def write_day(day: Day) -> Path:
    p = day_path(day.date)
    text = render_day(day, load_targets())
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return p


@contextmanager
def _editing(d: date):
    with _locked():
        day = read_day(d)
        yield day
        write_day(day)


# ----- targets -----

def load_targets() -> dict:
    """Daily targets from ``My Macros.md`` (calories/protein/carbs/fat/fiber/water_oz).

    Missing keys come back as None, never 0, so "no target" isn't mistaken for "target 0".
    """
    p = paths.vault_root() / "My Macros.md"
    out = {k: None for k in ("calories", "protein", "carbs", "fat", "fiber", "water_oz")}
    if not p.exists():
        return out
    fm, _ = _split_frontmatter(p.read_text(encoding="utf-8"))
    for key in out:
        try:
            v = float(fm.get(key)) if fm.get(key) not in (None, "") else None
        except (TypeError, ValueError):
            v = None
        out[key] = (int(v) if v is not None and v == int(v) else v)
    return out


def compare(totals: dict, targets: dict) -> dict:
    """Per-macro {eaten, target, remaining, pct} for the keys that have a target."""
    out = {}
    for key in ("calories", "protein", "carbs", "fat", "fiber", "water_oz"):
        goal = targets.get(key)
        have = totals.get(key)
        if not goal:
            continue
        have_v = have or 0
        out[key] = {"eaten": have, "target": goal, "remaining": round(goal - have_v, 1),
                    "pct": round(100 * have_v / goal)}
    return out


# ----- estimation -----

def estimate_items(items: list[str]) -> dict:
    """Run free-text food lines through the recipe nutrition engine (servings=1).

    Returns calories/protein/carbs/fat, confidence, coverage and the unmatched lines.
    """
    from lib.ingredient_parser import parse_ingredient
    from lib.nutrition_engine import calculate_recipe_nutrition

    lines = [s.strip() for s in items if s and s.strip()]
    if not lines:
        return {"resolved": False, "unmatched": [], "coverage": 0.0}
    try:
        result = calculate_recipe_nutrition([parse_ingredient(l) for l in lines], 1)
    except Exception as exc:  # engine failure must not lose the user's entry
        return {"resolved": False, "unmatched": lines, "coverage": 0.0, "error": str(exc)}
    if result is None:
        return {"resolved": False, "unmatched": lines, "coverage": 0.0}
    total = result.total
    return {"resolved": True, "calories": int(round(total.calories)), "protein": int(round(total.protein)),
            "carbs": int(round(total.carbs)), "fat": int(round(total.fat)),
            "confidence": round(float(result.confidence) * float(result.coverage), 2),
            "coverage": round(float(result.coverage), 2), "unmatched": list(result.unmatched)}


def recipe_nutrition(name: str, servings: float) -> Optional[dict]:
    from lib.nutrition_dashboard import get_recipe_nutrition
    n = get_recipe_nutrition(name, paths.recipes_dir())
    if n is None:
        return None
    return {"calories": int(round(n.calories * servings)), "protein": int(round(n.protein * servings)),
            "carbs": int(round(n.carbs * servings)), "fat": int(round(n.fat * servings))}


def _apply_nutrition(entry: Entry, *, items, recipe_servings, given: dict,
                     given_confidence: Optional[float]) -> dict:
    """Fill entry macros. Order: caller numbers > recipe > FDC engine. Returns an info dict."""
    info: dict = {}
    has_given = any(given.get(k) is not None for k in ("calories", "protein", "carbs", "fat"))
    est = estimate_items(items) if items else None
    if est is not None:
        info["fdc"] = est
    if has_given:
        for k in MACROS:
            if given.get(k) is not None:
                setattr(entry, k, int(round(given[k])))
        entry.source = "claude-estimate"
        entry.confidence = round(given_confidence if given_confidence is not None
                                 else CLAUDE_DEFAULT_CONFIDENCE, 2)
        return info
    if given.get("fiber") is not None:
        entry.fiber = int(round(given["fiber"]))
    if entry.recipe:
        rn = recipe_nutrition(entry.recipe, recipe_servings or 1)
        if rn:
            for k, v in rn.items():
                setattr(entry, k, v)
            entry.source = "recipe"
            entry.confidence = RECIPE_DEFAULT_CONFIDENCE
            return info
        info["recipe_missing_nutrition"] = True
    if est and est.get("resolved"):
        for k in ("calories", "protein", "carbs", "fat"):
            setattr(entry, k, est[k])
        entry.confidence = est["confidence"]
        entry.source = "fdc" if not est["unmatched"] else "partial"
    return info


# ----- operations -----

def add_entry(*, date_: Optional[str], time: Optional[str], slot: Optional[str], food: str,
              items: Optional[list[str]] = None, recipe: Optional[str] = None,
              recipe_servings: Optional[float] = None, calories=None, protein=None, carbs=None,
              fat=None, fiber=None, confidence: Optional[float] = None, notes: str = "",
              skipped: bool = False) -> tuple[Entry, dict, Day]:
    d = parse_date(date_)
    food = (food or "").strip() or ", ".join(items or []) or (recipe or "")
    if not food and not skipped:
        raise FoodLogError("Describe what was eaten (food), or pass items or a recipe.")
    if confidence is not None and not 0 <= confidence <= 1:
        raise FoodLogError("Confidence must be between 0 and 1.")
    entry = Entry(id="", time=_check_time(time), slot=_check_slot(slot),
                  food=food or "skipped", recipe=(recipe or "").strip(), notes=(notes or "").strip())
    info: dict = {}
    if skipped:
        entry.source, entry.calories, entry.protein, entry.carbs, entry.fat = "skipped", 0, 0, 0, 0
        entry.confidence = 1.0
        if not food:
            entry.food = f"skipped {entry.slot}"
    else:
        info = _apply_nutrition(entry, items=items or [], recipe_servings=recipe_servings,
                                given=dict(calories=calories, protein=protein, carbs=carbs, fat=fat,
                                           fiber=fiber), given_confidence=confidence)
    with _editing(d) as day:
        entry.id = f"e{max((_id_num(e.id) for e in day.entries), default=0) + 1}"
        day.entries.append(entry)
    return entry, info, day


def _find(day: Day, entry_id: str) -> Entry:
    for e in day.entries:
        if e.id == (entry_id or "").strip():
            return e
    ids = ", ".join(e.id for e in day.entries) or "none"
    raise FoodLogError(f"No entry {entry_id!r} on {day.date} (entries: {ids}).")


def update_entry(*, date_: Optional[str], entry_id: str, **changes) -> tuple[Entry, dict, Day]:
    d = parse_date(date_)
    info: dict = {}
    with _locked():
        day = read_day(d)
        entry = _find(day, entry_id)
        if changes.get("time") is not None:
            entry.time = _check_time(changes["time"])
        if changes.get("slot") is not None:
            entry.slot = _check_slot(changes["slot"])
        for key in ("food", "notes"):
            if changes.get(key) is not None:
                setattr(entry, key, str(changes[key]).strip())
        if changes.get("recipe") is not None:
            entry.recipe = str(changes["recipe"]).strip()
        given = {k: changes.get(k) for k in MACROS}
        conf = changes.get("confidence")
        if conf is not None and not 0 <= conf <= 1:
            raise FoodLogError("Confidence must be between 0 and 1.")
        if changes.get("items") or (changes.get("recipe") and not any(v is not None for v in given.values())):
            info = _apply_nutrition(entry, items=changes.get("items") or [],
                                    recipe_servings=changes.get("recipe_servings"),
                                    given=given, given_confidence=conf)
        else:
            touched = False
            for k in MACROS:
                if given[k] is not None:
                    setattr(entry, k, int(round(given[k])))
                    touched = True
            if touched and any(given[k] is not None for k in ("calories", "protein", "carbs", "fat")):
                entry.source = "claude-estimate"
                entry.confidence = round(conf if conf is not None else CLAUDE_DEFAULT_CONFIDENCE, 2)
            elif conf is not None:
                entry.confidence = round(conf, 2)
        write_day(day)
    return entry, info, day


def delete_entry(*, date_: Optional[str], entry_id: str) -> tuple[Entry, Day]:
    d = parse_date(date_)
    with _locked():
        day = read_day(d)
        entry = _find(day, entry_id)
        day.entries.remove(entry)
        write_day(day)
    return entry, day


def log_water(*, date_: Optional[str], ounces: float, mode: str = "add") -> Day:
    d = parse_date(date_)
    if mode not in ("add", "set"):
        raise FoodLogError("Mode must be 'add' or 'set'.")
    if not isinstance(ounces, (int, float)) or ounces < 0 or ounces > 400:
        raise FoodLogError("Ounces must be between 0 and 400.")
    with _editing(d) as day:
        total = ounces if mode == "set" else day.water_oz + ounces
        day.water_oz = int(total) if float(total) == int(total) else round(total, 1)
    return day


def add_note(*, date_: Optional[str], note: str, time: Optional[str] = None) -> Day:
    d = parse_date(date_)
    note = " ".join((note or "").split())
    if not note:
        raise FoodLogError("Note is empty.")
    t = _check_time(time)
    with _editing(d) as day:
        day.notes.append(f"{t} — {note}" if t else note)
    return day


def read_range(start: Optional[str], end: Optional[str]) -> list[Day]:
    s = parse_date(start)
    e = parse_date(end) if end else s
    if e < s:
        s, e = e, s
    if (e - s).days + 1 > MAX_RANGE_DAYS:
        raise FoodLogError(f"Ask for at most {MAX_RANGE_DAYS} days at a time.")
    return [read_day(s + timedelta(days=i)) for i in range((e - s).days + 1)]
