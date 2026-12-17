"""Which inventory names count toward a par staple: decided once, then remembered.

``par_staples.on_hand`` matches names exactly, so a "frozen potstickers" staple
read 0 with two bags in the freezer, because H-E-B calls them "Chicken pot
stickers". Whether two names are the same product is a judgement, so a local
model makes it, **once per pair**, and the answer is stored in the
``staple_links`` table. Reading stock only ever consults that table: no model
runs on a read path, and the same question always gets the same answer.

Code narrows the question before the model sees it. A pair is offered only when
the names share a word and are not different forms of a food (``is_candidate``).
That is not just for speed: scored on real names, the same model gave 14 wrong
links choosing among every staple and 1 choosing from this shortlist
(``scripts/score_staple_links.py``). The cost is that a pure synonym ("gyoza")
is never offered; ``decide`` links those by hand.

Nothing is stored when the model is unreachable or answers nonsense, so those
pairs stay pending and the hourly receipt job asks again. A person's decision
(``source='user'``) is never overwritten by the model.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Callable, Optional

from lib import inventory_db as db
from lib.ingredient_normalizer import normalize_name
from lib.recipe_matcher import _content_words
from lib.use_it_up import _different_form, _phrase

log = logging.getLogger(__name__)

# Not mistral:7b, the repo's usual local model: it declined "Pork pot stickers"
# with confidence 1.0 and found 8 of 19 true links where this one found 17.
DEFAULT_MODEL = "qwen3.5:9b"
MIN_CONFIDENCE = 0.8
NO_MATCH = -1
# Loading this model from cold takes over a minute, and hanging up aborts the
# load, so a shorter wait fails every time rather than just the first. Nobody is
# waiting on the answer.
TIMEOUT_S = 240
# Consecutive failures before a pass gives up: the model is down, not confused.
MAX_FAILURES = 3

# Words about storage, packaging or color, not the food. Sharing only one of
# these offered "drink enhancer" for ready-to-drink protein shakes, and the model
# took it.
_GENERIC = {"frozen", "ready", "drink", "packet", "pack", "brown"}
_POWDER = re.compile(r"\bpowder\b", re.IGNORECASE)

_pass_lock = threading.Lock()


def _words(name: str) -> set[str]:
    """Identity words plus each adjacent pair joined ("pot sticker" -> "potsticker")."""
    words = [w for w in _content_words(name) if w not in _GENERIC]
    return set(words) | {a + b for a, b in zip(words, words[1:])}


def is_candidate(item: str, staple: str) -> bool:
    """Whether the pair is worth asking about at all."""
    if not _words(item) & _words(staple):
        return False
    if bool(_POWDER.search(item)) != bool(_POWDER.search(staple)):
        return False
    return not _different_form(_phrase(item), _phrase(staple))


def ask_model(item: str, candidates: list[str]) -> Optional[int]:
    """Index of the staple ``item`` is the same product as, or ``NO_MATCH``.

    None means no usable answer, which is different from "none of these": it is
    not remembered, so the question is asked again later.
    """
    from lib import food_resolver
    from prompts.staple_links import STAPLE_LINK_PROMPT

    reply = food_resolver.json_call(
        STAPLE_LINK_PROMPT.format(
            item=item, candidates="\n".join(f"{i}. {c}" for i, c in enumerate(candidates))),
        model=os.environ.get("KITCHENOS_LINK_MODEL") or DEFAULT_MODEL,
        timeout=TIMEOUT_S,
    )
    if not isinstance(reply, dict):
        return None
    choice = reply.get("choice_index")
    if type(choice) is not int or not NO_MATCH <= choice < len(candidates):
        return None
    if food_resolver._clamp_confidence(reply.get("confidence")) < MIN_CONFIDENCE:
        return NO_MATCH
    return choice


def pending() -> list[tuple[str, str, list[dict]]]:
    """``(item name, item key, undecided candidate staples)`` still to ask about."""
    staples = db.fetch_par_staples()
    decided = {(r["staple_key"], r["item_key"]) for r in db.fetch_staple_links()}
    own_names = {normalize_name(s["name"]) for s in staples}
    names: dict[str, str] = {}
    for row in db.fetch_inventory_rows():
        if row["source"] == "staple":
            continue  # the "always on hand" assumption, not something bought
        key = normalize_name(row["name"])
        if key and key not in own_names:  # it already counts, as itself
            names.setdefault(key, row["name"])
    out = []
    for item_key, name in names.items():
        candidates = [
            s for s in staples
            if (s["key"], item_key) not in decided
            and is_candidate(name, s["name"])
        ]
        if candidates:
            out.append((name, item_key, candidates))
    return out


def link_pending(
    ask: Optional[Callable[[str, list[str]], Optional[int]]] = None,
    apply: bool = True,
) -> dict:
    """Decide every pending name. Returns ``{linked: [(item, staple)], asked, failed}``."""
    ask = ask or ask_model
    result: dict = {"linked": [], "asked": 0, "failed": 0}
    failures = 0
    for name, item_key, candidates in pending():
        result["asked"] += 1
        choice = ask(name, [s["name"] for s in candidates])
        if choice is None:
            result["failed"] += 1
            failures += 1
            if failures >= MAX_FAILURES:
                log.warning("Staple links: no usable answer %d times running; will retry",
                            failures)
                break
            continue
        failures = 0
        if choice != NO_MATCH:
            result["linked"].append((name, candidates[choice]["name"]))
        if apply:
            db.record_staple_links(
                [(s["key"], item_key, i == choice) for i, s in enumerate(candidates)], "model")
    return result


def link_pending_async() -> None:
    """Decide pending names off-request, so adding groceries never waits on a model.

    Best-effort. A name added while a pass is running, or lost with the process,
    is still pending and the hourly receipt job picks it up.
    """
    def run():
        if not _pass_lock.acquire(blocking=False):
            return
        try:
            link_pending()
        except Exception:
            log.exception("Staple link pass failed")
        finally:
            _pass_lock.release()

    threading.Thread(target=run, name="staple-links", daemon=True).start()


def decide(staple: str, item: str, counts: bool) -> str:
    """Record a person's decision. Returns the staple's display name."""
    key, item_key = db.par_staple_key(staple), normalize_name(item)
    match = next((s for s in db.fetch_par_staples() if s["key"] == key), None)
    if match is None:
        raise ValueError(f"No staple named '{staple}'")
    if not item_key:
        raise ValueError("Item name is required")
    db.record_staple_links([(key, item_key, counts)], "user")
    return match["name"]
