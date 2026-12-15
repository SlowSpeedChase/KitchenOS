"""Recipe pairings: the ``pairs_with`` frontmatter list.

A pairing is the exact name (filename stem) of another recipe that goes well
with this one, usually a side for a main. It is one-way: a main lists its sides,
and the side's own note says nothing. Names are checked when they are written
here; a name typed by hand in Obsidian, or whose recipe was later deleted, is
read as it stands and reported by ``missing``.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from pathlib import Path

from lib import backup, frontmatter
from lib.recipe_parser import parse_recipe_file

KEY = "pairs_with"

_WIKILINK_RE = re.compile(r"^\[\[([^\]|]+)(?:\|[^\]]*)?\]\]$")


class PairingError(ValueError):
    """The requested pairings can't be stored; the message says why."""


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).strip().casefold()


def read(fm: dict) -> list[str]:
    """The pairings in a parsed frontmatter dict, tolerating hand edits:
    a single name instead of a list, ``[[wikilinks]]``, blanks, repeats."""
    value = fm.get(KEY)
    out: dict[str, str] = {}
    for item in value if isinstance(value, list) else [value]:
        name = "" if item is None else str(item).strip()
        if link := _WIKILINK_RE.match(name):
            name = link.group(1).strip()
        if name:
            out.setdefault(_fold(name), name)
    return list(out.values())


def _library(recipes_dir: Path) -> dict[str, str]:
    return {_fold(p.stem): p.stem for p in Path(recipes_dir).glob("*.md")}


def missing(names: list[str], recipes_dir: Path) -> list[str]:
    """Which of ``names`` have no recipe in the library."""
    if not names:
        return []
    library = _library(recipes_dir)
    return [n for n in names if _fold(n) not in library]


def resolve(names, recipes_dir: Path, recipe: str) -> list[str]:
    """``names`` as exact recipe names for ``recipe``, or ``PairingError``.

    Matching ignores case only; a near miss is suggested, never guessed.
    """
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise PairingError(f"{KEY} must be a list of recipe names")
    library = _library(recipes_dir)
    out, unknown = [], []
    for name in read({KEY: names}):
        key = _fold(name)
        if key == _fold(recipe):
            raise PairingError("A recipe can't be paired with itself.")
        if key in library:
            out.append(library[key])
            continue
        close = ([k for k in library if key in k]
                 or difflib.get_close_matches(key, library, n=3))[:3]
        hint = f" (did you mean: {'; '.join(library[k] for k in close)}?)" if close else ""
        unknown.append(f"No recipe is named {name!r}{hint}.")
    if unknown:
        raise PairingError(" ".join(unknown))
    return out


def set_pairings(path: Path, names) -> list[str]:
    """Replace the pairings in the recipe note at ``path``; ``[]`` clears them.

    Returns the exact names stored. Raises ``PairingError`` without writing.
    """
    path = Path(path)
    resolved = resolve(names, path.parent, path.stem)
    # `remove` as well as `updates`: an update alone replaces only the `key:`
    # line, and would strand the items of a block list typed in Obsidian.
    new = frontmatter.apply(path.read_text(encoding="utf-8"),
                            {KEY: frontmatter.scalar(resolved)} if resolved else {},
                            (KEY,), remove=(KEY,))
    if new is None:
        raise PairingError(f"{path.stem} has no frontmatter to store pairings in.")
    backup.write_note(path, new)
    return resolved


def stored(path: Path) -> list[str]:
    """The pairings already in the note at ``path`` ([] when there is no note)."""
    path = Path(path)
    if not path.exists():
        return []
    return read(parse_recipe_file(path.read_text(encoding="utf-8"))["frontmatter"])
