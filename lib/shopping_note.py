"""Shopping row identities and the single generation/confirmation writer.

Reads never migrate notes. Explicit saves assign identities to legacy/manual
rows and preserve checked progress, duplicates, and inventory-only bullets.
"""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import re
from uuid import uuid4

from lib import paths
from lib.apple_integration.models import RevisionConflict, canonical_json
from lib.ingredient_aggregator import (
    convert_to_base_unit,
    format_ingredient,
    get_unit_family,
    parse_amount_to_float,
    unit_compatibility,
)
from lib.ingredient_normalizer import normalize_name
from lib.ingredient_parser import parse_ingredient_best
from lib.note_mutation import content_hash, mutate_note
from lib.safe_paths import ROLLING, shopping_list_path

_MARKER = re.compile(
    r"\s*<!-- kitchenos-item:((?:gen|manual):[A-Za-z0-9_-]{1,64}) -->\s*$"
)
_METADATA = re.compile(r"<!-- kitchenos-shopping-v3:([A-Za-z0-9_=-]+) -->")
_LEGACY = re.compile(r"<!-- kitchenos-generated-items(-v2)?:([A-Za-z0-9_=-]+) -->")
_CHECK = re.compile(r"^- \[([ xX])\] (.*)$")


@dataclass(frozen=True)
class ShoppingRow:
    id: str
    kind: str
    text: str
    completed: bool
    identity: str | None
    # Only manual rows carry a tag; "fallback" marks a below-par staple.
    tag: str | None = None


FALLBACK_TAG = "fallback"


@dataclass
class ShoppingDocument:
    rows: list[ShoppingRow]
    content_hash: str
    metadata: dict = field(default_factory=dict)
    issues: dict[str, str] = field(default_factory=dict)


def strip_item_marker(text: str) -> str:
    """Keep hidden IDs out of legacy displays and one-way Reminders exports."""
    return _MARKER.sub("", text).strip()


def _decode(payload):
    return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))


def _encode(payload):
    return base64.urlsafe_b64encode(canonical_json(payload).encode("utf-8")).decode(
        "ascii"
    )


def generated_identity(line: dict) -> str:
    """Identity is ingredient plus aggregator bucket, never rendered quantity."""
    needed = line.get("needed") or line.get("to_buy") or {}
    unit = needed.get("unit") or ""
    family = get_unit_family(unit)
    if parse_amount_to_float(needed.get("amount")) is None:
        family = "no_amount"
    elif family == "other":
        family += ":" + unit.lower()
    return canonical_json([normalize_name(line.get("item") or ""), family])


def _text_identity(text):
    parsed = parse_ingredient_best(text)
    return generated_identity({"item": parsed.get("item") or text, "needed": parsed})


def _id(identity):
    return "gen:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def parse_document(content: str) -> ShoppingDocument:
    """Parse rows without assigning IDs. Duplicate/malformed markers fail closed."""
    matches = list(_METADATA.finditer(content))
    metadata = {}
    try:
        if len(matches) > 1 or ("kitchenos-shopping-v3:" in content and not matches):
            raise ValueError()
        if matches:
            metadata = _decode(matches[0][1])
            if not isinstance(metadata, dict) or not isinstance(
                metadata.get("rows"), dict
            ):
                raise ValueError()
    except (ValueError, UnicodeError, TypeError) as exc:
        raise RevisionConflict("Shopping metadata cannot be safely parsed") from exc
    rows, seen, issues = [], set(), {}
    for line in content.splitlines():
        check = _CHECK.fullmatch(line)
        if not check:
            if "kitchenos-item:" in line:
                raise RevisionConflict("Item marker is outside a checkbox")
            continue
        raw, completed = check[2], check[1].lower() == "x"
        marker = _MARKER.search(raw)
        if "kitchenos-item:" in raw and (
            not marker or raw.count("kitchenos-item:") != 1
        ):
            raise RevisionConflict("Malformed item marker")
        text = strip_item_marker(raw)
        if not text:
            continue
        ident = marker[1] if marker else ""
        if ident and ident in seen:
            raise RevisionConflict("Duplicate shopping item ID")
        seen.add(ident)
        snapshot = metadata.get("rows", {}).get(ident, {})
        if not isinstance(snapshot, dict):
            raise RevisionConflict("Invalid row snapshot")
        kind = ident.split(":", 1)[0] if ident else "legacy"
        identity = snapshot.get("identity")
        if ident and not snapshot:
            raise RevisionConflict("Marked row has no identity snapshot")
        if kind == "gen":
            if not isinstance(identity, str) or _id(identity) != ident:
                raise RevisionConflict("Generated ID does not match its identity")
            if _text_identity(text) != snapshot.get("text_identity"):
                issues[ident] = "shopping_identity_changed"
            elif text != snapshot.get("text"):
                issues[ident] = "shopping_amount_changed"
        if "conflict" in snapshot:
            conflict = snapshot["conflict"]
            if (
                kind != "gen"
                or not isinstance(conflict, str)
                or conflict
                not in {"shopping_amount_changed", "shopping_identity_changed"}
            ):
                raise RevisionConflict("Invalid shopping conflict marker")
            issues.setdefault(ident, conflict)
        tag = snapshot.get("tag") if kind == "manual" else None
        if tag is not None and tag != FALLBACK_TAG:
            raise RevisionConflict("Unknown shopping row tag")
        rows.append(ShoppingRow(ident, kind, text, completed, identity, tag))
    return ShoppingDocument(rows, content_hash(content), metadata, issues)


def row_recipe_sources(content: str, sources: dict[str, list[str]]) -> dict[str, list[str]]:
    """Row id → recipes that need it, for a saved note's purchase rows.

    Generated rows match through their identity snapshot; manual and legacy
    rows fall back to parsing their text, which also catches a hand-typed
    ingredient a recipe happens to use. Rows with no match are left out.
    A note that cannot be parsed yields nothing: the links are decoration.
    """
    from lib.shopping_list_generator import ingredient_key

    try:
        document = parse_document(content)
    except Exception:
        return {}
    out: dict[str, list[str]] = {}
    for row in document.rows:
        key = None
        if row.identity:
            try:
                key = json.loads(row.identity)[0]
            except (ValueError, TypeError, IndexError, KeyError):
                key = None
        if not key:
            parsed = parse_ingredient_best(row.text)
            key = ingredient_key(parsed.get("item") or row.text)
        if key and sources.get(key):
            out[row.id] = sources[key]
    return out


def read_shopping_note(week: str) -> ShoppingDocument:
    path = shopping_list_path(paths.shopping_lists_dir(), week)
    return parse_document(path.read_bytes().decode("utf-8"))


def _render(week, rows, snapshots, inventory_matches, metadata=None):
    """``metadata`` is the prior note's top level; keys other than rows survive."""
    from templates.shopping_list_template import generate_shopping_list_markdown

    return generate_shopping_list_markdown(
        week,
        [],
        inventory_matches=inventory_matches,
        generated_items=[r.text for r in rows if r.kind == "gen"],
        shopping_rows=rows,
        shopping_metadata=_encode({**(metadata or {}), "rows": snapshots}),
    )


def save_shopping_note(
    week: str,
    generated_lines: list[dict],
    inventory_matches: list[dict | str],
    selected_items: list[str] | None = None,
    fallback_items: list[dict] | None = None,
) -> ShoppingDocument:
    """Save generated demand and preserve explicit manual and completed rows.

    Selection is a multiset: identical manual additions are never collapsed.
    A selected title without structured generation evidence is manual.

    ``fallback_items`` (``[{"key", "text"}]`` from ``par_staples.fallback_items``)
    reconciles the manual rows tagged ``fallback``: one row per below-par
    staple. A checked fallback row is kept and never re-added (it was bought
    this week); an unchecked one is refreshed to the current shortfall, or
    dropped once the staple is back at par. ``None`` leaves fallback rows
    exactly as they are, like any other manual row.
    """
    from lib.shopping_list_generator import (
        shopping_sections,
        extract_legacy_manual_items,
    )

    if week == ROLLING:
        # The living list has its own merge, which never sets a conflict marker.
        raise ValueError("The living list is saved by living_list.save_living_note")
    path = shopping_list_path(paths.shopping_lists_dir(), week)
    try:
        before = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        before = ""
    if selected_items is not None and (
        not isinstance(selected_items, list)
        or any(
            not isinstance(x, str) or "\n" in x or "<!--" in x for x in selected_items
        )
    ):
        raise ValueError("Selected items must be single-line text")
    dict_matches = [m for m in inventory_matches if isinstance(m, dict)]
    inventory_matches = [m for m in inventory_matches if not isinstance(m, dict)]
    if dict_matches:
        inventory_matches += shopping_sections(dict_matches)["inventory_matches"]
    if any(not isinstance(x, str) or "\n" in x for x in inventory_matches):
        raise ValueError("Inventory matches must be single-line text")
    if fallback_items is not None:
        wanted = wanted_from(fallback_items)

    def transform(content):
        old = parse_document(content)
        if any(issue == "shopping_identity_changed" for issue in old.issues.values()):
            raise RevisionConflict(
                "Generated shopping identity changed; preserve and resolve the note"
            )
        old_by_id = {r.id: r for r in old.rows if r.id}
        snapshots = dict(old.metadata.get("rows", {}))
        # A hand-edited checked amount may already match the new demand. Keep
        # its unresolved evidence before replacing the generated text snapshot.
        for row_id, issue in old.issues.items():
            snapshot = dict(snapshots[row_id])
            snapshot["conflict"] = issue
            snapshot.setdefault("previous_text", snapshot["text"])
            snapshots[row_id] = snapshot
        purchase = []
        for line in generated_lines:
            identity = generated_identity(line)
            ident = _id(identity)
            texts = shopping_sections([line])["purchase"]
            if texts:
                if any(r.id == ident for r in purchase):
                    raise RevisionConflict(
                        "Ambiguous duplicate generated ingredient bucket"
                    )
                purchase.append(ShoppingRow(ident, "gen", texts[0], False, identity))
        legacy_match = _LEGACY.search(content)
        previous = None
        if legacy_match:
            try:
                decoded = _decode(legacy_match[2])
                if not isinstance(decoded, list) or any(
                    not isinstance(x, str) for x in decoded
                ):
                    raise ValueError("Expected generated-item list")
                previous = Counter(decoded)
            except (TypeError, ValueError, UnicodeError):
                raise RevisionConflict("Legacy provenance is malformed")
        selected = Counter(selected_items) if selected_items is not None else None
        manual = []
        # Assign provenance once, during explicit save only.
        current_texts = {
            text
            for line in generated_lines
            for text in (
                format_ingredient(
                    {"item": line.get("item", ""), **(line.get("needed") or {})}
                ),
                *shopping_sections([line])["purchase"],
            )
        }
        claimed = set(old_by_id)
        for row in old.rows:
            if row.id:
                if row.kind == "manual":
                    manual.append(row)
                continue
            generated = bool(previous is not None and previous[row.text] > 0)
            if generated:
                previous[row.text] -= 1
            elif previous is None:
                generated = row.text in current_texts
            if not generated and (previous is None or not legacy_match[1]):
                generated = not extract_legacy_manual_items([row.text], generated_lines)
            if generated:
                identity = _text_identity(row.text)
                ident = _id(identity)
                if ident not in claimed:
                    migrated = ShoppingRow(
                        ident, "gen", row.text, row.completed, identity
                    )
                    old_by_id[ident] = migrated
                    claimed.add(ident)
                else:
                    manual.append(
                        ShoppingRow(
                            "manual:" + uuid4().hex,
                            "manual",
                            row.text,
                            row.completed,
                            None,
                        )
                    )
            else:
                manual.append(
                    ShoppingRow(
                        "manual:" + uuid4().hex, "manual", row.text, row.completed, None
                    )
                )
        result = []
        for row in purchase:
            if selected is not None:
                if selected[row.text] <= 0:
                    continue
                selected[row.text] -= 1
            prior = old_by_id.get(row.id)
            was_retired = snapshots.get(row.id, {}).get("retired") is True
            completed = prior.completed if prior and not was_retired else False
            # Preserve hand-edited text while retaining the new generated
            # demand separately for an explicit Keep KitchenOS resolution.
            edited = prior is not None and not was_retired and row.id in old.issues
            text = prior.text if edited else row.text
            result.append(ShoppingRow(row.id, row.kind, text, completed, row.identity))
            snap = dict(snapshots.get(row.id, {}))
            if was_retired:
                snap.pop("conflict", None)
                snap.pop("previous_text", None)
            if prior and completed and prior.text != row.text:
                snap["conflict"] = "shopping_amount_changed"
                snap.setdefault("previous_text", prior.text)
            snap.update(
                identity=row.identity,
                text=row.text,
                text_identity=_text_identity(row.text),
                retired=False,
            )
            snapshots[row.id] = snap
        result_ids = {r.id for r in result}
        # Checked history and unresolved hand edits remain visible even when
        # generated demand disappears; regeneration must not discard evidence.
        for row in old_by_id.values():
            if (
                row.kind == "gen"
                and (row.completed or row.id in old.issues)
                and row.id not in result_ids
            ):
                result.append(row)
                snapshots[row.id] = {
                    **snapshots.get(row.id, {}),
                    "identity": row.identity,
                    "text": row.text,
                    "text_identity": _text_identity(row.text),
                    "retired": True,
                }
        staple_of = {
            row.id: snapshots.get(row.id, {}).get("staple")
            for row in manual
            if row.tag == FALLBACK_TAG
        }
        if fallback_items is not None:
            manual, staple_of = _reconcile_fallbacks(manual, staple_of, wanted, result)
        result.extend(manual)
        for row in manual:
            if selected is not None and selected[row.text] > 0:
                selected[row.text] -= 1
        if selected is not None:
            for text in selected_items:
                if selected[text] > 0:
                    result.append(
                        ShoppingRow(
                            "manual:" + uuid4().hex, "manual", text, False, None
                        )
                    )
                    selected[text] -= 1
        for row in result:
            if row.kind == "manual":
                snapshots[row.id] = {"identity": None, "text": row.text}
                if row.tag == FALLBACK_TAG:
                    snapshots[row.id].update(tag=row.tag, staple=staple_of.get(row.id))
        snapshots = {r.id: snapshots[r.id] for r in result}
        return _render(week, result, snapshots, inventory_matches, old.metadata)

    mutate_note(path, content_hash(before), transform, str(uuid4()))
    return read_shopping_note(week)


def _single_line(text) -> bool:
    return (
        isinstance(text, str)
        and bool(text.strip())
        and "\n" not in text
        and "\r" not in text
        and "<!--" not in text
        and "-->" not in text
    )


_TIMES = re.compile(r"\s*×\s*\d+(?:\.\d+)?\s*$")


def names_staple(text, key) -> bool:
    """Does the list line ``text`` name the par staple ``key``?

    Same identity rule as the par check (``normalize_name``), tried on the
    whole line and on the item parsed out of it, so "frozen potstickers" and
    "1 bag frozen potstickers" both name the staple "frozen potstickers".
    """
    target = normalize_name(key)
    if not target or not text:
        return False
    # The fallback row itself reads "name ×N" when the par is more than one.
    text = _TIMES.sub("", text)
    item = parse_ingredient_best(text).get("item") or text
    return target in (normalize_name(text), normalize_name(item))


class Wanted(dict):
    """``{staple key: fallback row text}``, plus ``shortfalls``: ``{key: (amount, unit)}``.

    The shortfall (par minus on hand) is what the fallback row asks for; it
    comes from the ``to_buy`` and ``unit`` of each ``fallback_items`` entry and
    is absent for a caller that sends only key and text.
    """

    shortfalls: dict


def wanted_from(fallback_items) -> Wanted:
    wanted = Wanted()
    wanted.shortfalls = {}
    for f in fallback_items:
        key, text = (f.get("key"), f.get("text")) if isinstance(f, dict) else (None, None)
        if not isinstance(key, str) or not key or not _single_line(text):
            raise ValueError("Fallback items need a key and single-line text")
        if key in wanted:
            continue
        wanted[key] = text
        amount, unit = f.get("to_buy"), f.get("unit")
        if (isinstance(amount, (int, float)) and not isinstance(amount, bool)
                and amount > 0 and amount == amount and amount != float("inf")
                and isinstance(unit, str)):
            wanted.shortfalls[key] = (float(amount), unit)
    return wanted


_STARTS_WITH_AMOUNT = re.compile(r"\s*(?:\.?\d|[¼½¾⅓⅔⅛⅜⅝⅞])")
_LEADING_POINT = re.compile(r"^(\s*)\.(?=\d)")
# A count with no unit of its own ("3 garlic", "garlic ×3"). Every named count
# unit (clove, slice, piece, bunch...) is a different thing and is NOT one.
_BARE_COUNT = {"", "whole", "ct", "count", "ea", "each"}


def _row_amount(row):
    """``(amount, unit)`` a list row asks for, ``"none"`` when it states no
    amount, or None when it has one that cannot be read."""
    text = row.text or ""
    times = _TIMES.search(text)
    if times:  # "frozen potstickers ×2": a count of the staple itself
        return float(re.search(r"[\d.]+", times.group()).group()), "ct"
    if not _STARTS_WITH_AMOUNT.match(text):
        return "none"
    parsed = parse_ingredient_best(_LEADING_POINT.sub(r"\g<1>0.", _TIMES.sub("", text)))
    amount = parse_amount_to_float(parsed.get("amount"))
    if amount is None:
        return None
    return amount, parsed.get("unit") or ""


def _covers(wanted, key, rows) -> bool:
    """Do the non-fallback ``rows`` that name staple ``key`` cover its whole shortfall?

    A manual row with no amount ("frozen potstickers") covers on its own: the
    shopper listed the item. Otherwise the amounts of the rows naming it, in
    the shortfall's unit or one the project's own converter reads exactly
    (``unit_compatibility``), are summed and must reach the shortfall. Units
    that cannot be compared count for nothing, so the fallback row stays.
    """
    named = [r for r in rows if r.tag != FALLBACK_TAG and names_staple(r.text, key)]
    if not named:
        return False
    if any(r.kind == "manual" and _row_amount(r) == "none" for r in named):
        return True
    short = getattr(wanted, "shortfalls", {}).get(key)
    if short is None:
        return False
    need, unit = short
    family = get_unit_family(unit)
    have = 0.0
    for r in named:
        got = _row_amount(r)
        if not isinstance(got, tuple):
            continue
        amount, row_unit = got
        if unit_compatibility(row_unit, unit) == "convert":
            have += convert_to_base_unit(amount, row_unit, family) / convert_to_base_unit(
                1.0, unit, family)
        elif (row_unit.lower() == unit.lower()
              or (row_unit.lower() in _BARE_COUNT and unit.lower() in _BARE_COUNT)):
            # 3 cloves of garlic is not 3 garlic: only the same unit, or a bare
            # count against a bare-count shortfall, counts. Hiding a staple the
            # shopper needs is the worse error, so anything else keeps the row.
            have += amount
    return have >= need * (1 - 1e-3)  # unit tables round, as in par_staples


def covered_staples(wanted, rows) -> set:
    """Keys of the wanted fallback staples the non-fallback ``rows`` fully cover.

    A checked row still counts: it was bought, and the inventory still reads
    short until the receipt is confirmed, so a fresh fallback row would only
    ask for the same thing again.
    """
    return {k for k in wanted if _covers(wanted, k, rows)}


def _reconcile_fallbacks(manual, staple_of, wanted, others=()):
    """One fallback row per below-par staple; see save_shopping_note.

    ``others`` are the list's generated rows. A staple whose whole shortfall
    the non-fallback rows (generated or manual) already cover gets no fallback
    row, and an unchecked one is dropped; a checked fallback row is never
    removed. A fallback row that stays beside a partial row keeps asking for
    the FULL shortfall, not the remainder: the partial row's recipe gets cooked
    from it, and the staple still has to be restocked to par.
    """
    covered = covered_staples(wanted, [*others, *manual])
    kept, seen = [], set()
    for row in manual:
        if row.tag != FALLBACK_TAG:
            kept.append(row)
            continue
        key = staple_of.get(row.id)
        if row.completed:
            kept.append(row)
            seen.add(key)
        elif key in wanted and key not in covered and key not in seen:
            kept.append(replace(row, text=wanted[key]))
            seen.add(key)
        # else: back at par, removed as a staple, a duplicate, or already
        # named by a plain row — drop it.
    for key, text in wanted.items():
        if key not in seen and key not in covered:
            row = ShoppingRow(
                "manual:" + uuid4().hex, "manual", text, False, None, FALLBACK_TAG
            )
            kept.append(row)
            staple_of[row.id] = key
    return kept, staple_of


MAX_ITEM_TEXT = 200


def add_manual_item(week: str, text: str) -> ShoppingRow:
    """Append one manual (one-off) row to the week's saved list; return it.

    Touches nothing else: generated rows, checked state and the
    "Inventory matches — verify" bullets are left byte-for-byte as they are.
    A week with no saved list gets a new note holding just this row.
    Identical text may be added twice — manual rows are a multiset.
    """
    if not _single_line(text) or len(text.strip()) > MAX_ITEM_TEXT:
        raise ValueError(
            f"Item must be one line of 1–{MAX_ITEM_TEXT} characters with no markup"
        )
    text = text.strip()
    if text.startswith(("- [", "#")):
        raise ValueError("Item text may not start with list or heading markup")
    path = shopping_list_path(paths.shopping_lists_dir(), week)
    if not path.exists():
        if week == ROLLING:
            from lib.living_list import create_empty_living_note

            create_empty_living_note()
        else:
            document = save_shopping_note(week, [], [], selected_items=[text])
            return next(
                r for r in document.rows if r.kind == "manual" and r.text == text
            )

    row_id = "manual:" + uuid4().hex

    def transform(content):
        doc = parse_document(content)
        marked = bool(doc.metadata)
        line = (
            f"- [ ] {text} <!-- kitchenos-item:{row_id} -->"
            if marked
            else f"- [ ] {text}"
        )
        lines = content.split("\n")
        try:
            header = next(
                i for i, l in enumerate(lines) if l.strip() == "## Need to purchase"
            )
        except StopIteration:
            lines[len(lines) :] = ["", "## Need to purchase", "", line, ""]
        else:
            insert = header + 1
            for i in range(header + 1, len(lines)):
                stripped = lines[i].strip()
                if stripped.startswith("#") or stripped == "---":
                    break
                if _CHECK.fullmatch(lines[i]):
                    insert = i + 1
            if insert == header + 1:
                # Empty section: keep one blank line under the heading.
                lines[insert:insert] = ["", line]
            else:
                lines.insert(insert, line)
        out = "\n".join(lines)
        if marked:
            rows = dict(doc.metadata["rows"])
            rows[row_id] = {"identity": None, "text": text}
            metadata = {**doc.metadata, "rows": rows}
            match = _METADATA.search(out)
            out = (
                out[: match.start()]
                + f"<!-- kitchenos-shopping-v3:{_encode(metadata)} -->"
                + out[match.end() :]
            )
        return out

    before = path.read_bytes().decode("utf-8")
    mutate_note(path, content_hash(before), transform, str(uuid4()))
    document = read_shopping_note(week)
    if any(r.id == row_id for r in document.rows):
        return next(r for r in document.rows if r.id == row_id)
    # Legacy (unmarked) note: the row has no id; return the last match.
    return [r for r in document.rows if r.text == text][-1]


def set_completed(content: str, row_id: str, completed: bool) -> str:
    """Replace only the exact unique ID; never search by visible title."""
    doc = parse_document(content)
    matches = [r for r in doc.rows if r.id == row_id]
    if len(matches) != 1 or row_id in doc.issues:
        raise RevisionConflict("Shopping row missing, ambiguous, or conflicted")
    lines = content.splitlines(keepends=True)
    for index, line in enumerate(lines):
        marker = _MARKER.search(line.rstrip("\r\n"))
        if marker and marker[1] == row_id:
            lines[index] = line[:3] + ("x" if completed else " ") + line[4:]
    out = "".join(lines)
    # Living list only (weekly notes never carry window_start): an untick
    # means nothing was bought, so a stale "bought" must not cover a later
    # tick. A reopened row keeps it: its extra is computed from it.
    snapshot = doc.metadata.get("rows", {}).get(row_id, {})
    if (
        not completed
        and "window_start" in doc.metadata
        and not snapshot.get("reopened")
        and ("bought" in snapshot or "bought_text" in snapshot)
    ):
        cleared = {
            k: v for k, v in snapshot.items() if k not in ("bought", "bought_text")
        }
        metadata = {
            **doc.metadata,
            "rows": {**doc.metadata["rows"], row_id: cleared},
        }
        match = _METADATA.search(out)
        out = (
            out[: match.start()]
            + f"<!-- kitchenos-shopping-v3:{_encode(metadata)} -->"
            + out[match.end() :]
        )
    return out
