"""The totals rule, stated once: every surface shows the source's numbers.

For a set of dates, the totals, targets, flags, rough mark, meals-planned count
and exclusions any surface shows equal the Day records lib/day_summary.for_dates
returns (GET /api/day-macros). Every Track T browser test calls assert_same_totals.
"""
from __future__ import annotations

import re

import requests

MACROS = ("calories", "protein", "carbs", "fat")
_FIELDS = ("totals", "targets", "flags", "rough", "meals_planned")
_NUM = re.compile(r"(\d+(?:\.\d+)?)(?: / (\d+(?:\.\d+)?))?")
_MEALS = re.compile(r"(\d+) of (\d+) meals planned")


def assert_same_totals(source_days: dict, *, on_surface: dict) -> None:
    """Fail unless ``on_surface`` covers exactly the source's dates, at least one
    day is planned, and each planned day shows every field equal to the source's.
    An unplanned source day must show no totals."""
    missing = sorted(set(source_days) - set(on_surface))
    extra = sorted(set(on_surface) - set(source_days))
    assert not missing, f"the surface is missing dates {missing}"
    assert not extra, f"the surface shows dates outside the source: {extra}"
    assert any(day["planned"] for day in source_days.values()), \
        "no day is planned: the check would pass on an empty plan"
    for iso in sorted(source_days):
        src, got = source_days[iso], on_surface[iso]
        if not src["planned"]:
            assert got.get("totals") is None, (
                f"{iso}: the source has nothing planned, the surface shows {got.get('totals')!r}")
            continue
        for field in _FIELDS:
            assert field in got, f"{iso}: the surface does not show {field}"
            assert got[field] == src[field], (
                f"{iso}: {field} is {got[field]!r} on the surface, source says {src[field]!r}")
        want = [e["recipe"] for e in src["excluded"]]
        assert list(got.get("excluded", [])) == want, (
            f"{iso}: excluded is {got.get('excluded')!r} on the surface, source says {want!r}")


def surface_from_records(days: dict) -> dict:
    """Day records (a JSON surface such as the week board) in on_surface shape."""
    return {iso: {"totals": d["totals"], "targets": d["targets"], "flags": d["flags"],
                  "rough": d["rough"], "meals_planned": d["meals_planned"],
                  "excluded": [e["recipe"] for e in d["excluded"]]}
            for iso, d in days.items()}


#: Reads every element matching the selector (a cell holding one renderDay output).
READ_DAYS_JS = """(selector) => [...document.querySelectorAll(selector)].map(root => {
    const meals = root.querySelector('.day-macros-meals');
    return {
        date: root.dataset.date,
        text: root.innerText.trim(),
        unreadable: !!root.querySelector('.day-macros-unreadable'),
        rough: !!root.querySelector('.day-macros-rough'),
        meals: meals ? meals.innerText : null,
        lines: [...root.querySelectorAll('.day-macros-line')].map(l => {
            const flag = l.querySelector('.day-macros-flag');
            return {macro: l.dataset.macro,
                    num: l.querySelector('.day-macros-num').innerText,
                    total: l.dataset.total,
                    target: l.hasAttribute('data-target') ? l.dataset.target : null,
                    flag: flag ? flag.innerText.trim() : null};
        }),
        excluded: [...root.querySelectorAll('.day-macros-excluded')].map(e => e.dataset.recipe),
    };
})"""


def _number(text: str):
    value = float(text)
    return int(value) if value == int(value) else value


def parse_rendered_cells(cells: list[dict]) -> dict:
    """READ_DAYS_JS output -> on_surface. Each number is read from the visible
    text and must agree with its data-total / data-target attribute."""
    out = {}
    for cell in cells:
        iso = cell["date"]
        if not cell["lines"]:
            assert not cell["unreadable"], f"{iso}: the page says it could not read the plan"
            assert cell["text"] == "—", f"{iso}: no numbers, and not '—': {cell['text']!r}"
            out[iso] = {"totals": None}
            continue
        totals, targets = {}, {}
        flags = {"protein_low": False, "calories_over": False}
        for line in cell["lines"]:
            macro = line["macro"]
            m = _NUM.fullmatch(line["num"].strip())
            assert m, f"{iso} {macro}: {line['num']!r} is not 'total' or 'total / target'"
            total = _number(m.group(1))
            target = None if m.group(2) is None else _number(m.group(2))
            assert _number(line["total"]) == total, (
                f"{iso} {macro}: data-total {line['total']!r} disagrees with {line['num']!r}")
            assert (line["target"] is None) == (target is None) and (
                target is None or _number(line["target"]) == target), (
                f"{iso} {macro}: data-target {line['target']!r} disagrees with {line['num']!r}")
            totals[macro], targets[macro] = total, target
            if macro == "protein":
                flags["protein_low"] = line["flag"] == "low"
            if macro == "calories":
                flags["calories_over"] = line["flag"] == "over"
        meals = _MEALS.fullmatch(cell["meals"].strip()) if cell["meals"] else None
        out[iso] = {"totals": totals, "targets": targets, "flags": flags,
                    "rough": cell["rough"],
                    "meals_planned": int(meals.group(1)) if meals else 4,
                    "excluded": list(cell["excluded"])}
    return out


def read_rendered_days(page, selector: str) -> dict:
    """What a page drawn by static/day-macros.js shows, per date, as on_surface."""
    return parse_rendered_cells(page.evaluate(READ_DAYS_JS, selector))


def read_day_macros(server, **params) -> dict:
    """GET /api/day-macros with ``params``; returns its ``days``."""
    response = requests.get(server.url("/api/day-macros"), params=params, timeout=30)
    assert response.status_code == 200, response.text
    return response.json()["days"]
