"""Settle the ingredient lines the deterministic engine cannot, once, with Claude.

Flow for one recipe:

1. run the engine offline and collect the lines it could not settle
   (:func:`lines_needing_match`);
2. for each, retrieve the best USDA candidates from the local store
   (:func:`build_request`);
3. ask the model to pick a candidate and give a gram weight
   (``prompts/line_matching.py``);
4. check every answer in code (:func:`validate`) and save what passes to
   ``lib/ingredient_match`` — the engine reads it from then on.

The model never produces a calorie or a macro. An answer that fails a check is
dropped and that line stays on the deterministic path, so the worst a bad answer
can do is nothing.

``ask`` is injectable so tests never call a model; the default calls Claude and
is refused outright by ``lib/llm_gate`` when inference is disabled.
"""

from __future__ import annotations

import json
import re
from typing import Callable, Optional

from lib import fdc_local, ingredient_match, inventory_db, llm_gate, units
from lib import nutrition_engine as engine
from prompts import line_matching

#: Candidates offered per line. Enough that the right food is nearly always
#: present after ranking; small enough to keep the request cheap.
CANDIDATES_PER_LINE = 8
#: A serving count outside this range is ignored rather than written.
SERVINGS_RANGE = (1, 48)
#: Seconds one request may take when nobody is waiting on a page.
ASK_TIMEOUT_S = 90.0


def _is_settled(line) -> bool:
    if line.grams_method in ("saved_match", "negligible"):
        return True          # already answered, or "to taste"
    if line.food_source == "none":
        return True          # a human marked it negligible
    if line.grams_method == "unresolved":
        return False
    return not (line.needs_review or line.confidence < engine.REVIEW_CONFIDENCE)


def lines_needing_match(ingredients: list[dict], result) -> list[dict]:
    """The recipe's lines the engine could not settle, as the recipe wrote them.

    Pairs each engine line item with the *raw* ingredient it came from — the
    engine repairs some lines before resolving them, and a saved match is keyed
    by the original text.
    """
    raw = [ing for ing in ingredients if (ing.get("item") or "").strip()]
    out = []
    for ing, line in zip(raw, result.line_items):
        if _is_settled(line):
            continue
        out.append({"amount": ing.get("amount", "1"), "unit": ing.get("unit", "") or "",
                    "item": (ing.get("item") or "").strip(), "lookup": line.item})
    return out


def _candidates(conn, item: str, k: int) -> list[dict]:
    """Top-k local foods for an item, ranked the way ``resolve_local`` ranks."""
    aliased = fdc_local._alias(item)
    qn, cands = fdc_local.search_candidates(conn, aliased)
    if not cands:
        return []
    q_head = fdc_local._available_head(fdc_local.query_head(aliased), cands)
    fresh = bool(re.search(r"\bfresh\b", (aliased or "").lower()))
    gate = fdc_local._state_gate(aliased, qn, cands, q_head[0])
    ranked = sorted(cands, reverse=True,
                    key=lambda c: fdc_local.score_candidate(qn, c, q_head, fresh, gate))
    seen, top = set(), []
    for c in ranked:
        if c["description"] in seen:      # Foundation and SR often share a name
            continue
        macros_g = (c["protein_100g"] or 0) + (c["carb_100g"] or 0) + (c["fat_100g"] or 0)
        if not c["kcal_100g"] and macros_g > 1:
            # The record has macros but no energy value (some Foundation rows):
            # offering it would let "olive oil" be matched to 0 kcal.
            continue
        seen.add(c["description"])
        top.append({"fdc_id": c["fdc_id"], "description": c["description"],
                    "per_100g": {"calories": c["kcal_100g"] or 0,
                                 "protein": c["protein_100g"] or 0,
                                 "carbs": c["carb_100g"] or 0,
                                 "fat": c["fat_100g"] or 0}})
        if len(top) == k:
            break
    return top


def build_request(title: str, servings, ingredients: list[dict], lines: list[dict],
                  conn=None, k: int = CANDIDATES_PER_LINE) -> dict:
    """Everything the prompt needs, plus what :func:`validate` checks against."""
    conn = conn or inventory_db.read_conn()
    numbered = []
    for n, line in enumerate(lines):
        numbered.append({**line, "n": n,
                         "candidates": _candidates(conn, line["lookup"], k)})
    return {"title": title, "servings": servings,
            "context": [_line_text(i) for i in ingredients
                        if (i.get("item") or "").strip()],
            "lines": numbered}


def _line_text(line: dict) -> str:
    return " ".join(str(p) for p in (line.get("amount", ""), line.get("unit", ""),
                                     line.get("item", "")) if str(p).strip())


def render_prompt(request: dict) -> str:
    blocks = []
    for line in request["lines"]:
        cands = "\n".join(
            f"    {i}. {c['description']} ({c['per_100g']['calories']:.0f} kcal/100 g)"
            for i, c in enumerate(line["candidates"])) or "    (no candidates found)"
        blocks.append(f"Line {line['n']}: {_line_text(line)}\n  Candidates:\n{cands}")
    servings = request["servings"]
    return line_matching.LINE_MATCH_PROMPT.format(
        title=request["title"],
        servings=servings if servings else "not stated",
        context="\n".join(f"- {t}" for t in request["context"]),
        bases=line_matching.BASES_HELP,
        servings_ask="" if servings else line_matching.SERVINGS_ASK,
        lines="\n\n".join(blocks) or "(none)")


def validate(answer, request: dict) -> tuple[list[dict], list[str], Optional[int]]:
    """Check a model answer. Returns (accepted rows, rejections, servings).

    An accepted row is ready for ``ingredient_match.put``. Nothing here trusts
    the model: an index must name an offered candidate, and a gram weight must
    pass the same bands the engine applies to its own estimates.
    """
    accepted: list[dict] = []
    rejected: list[str] = []
    if not isinstance(answer, dict) or not isinstance(answer.get("lines"), list):
        return [], ["answer is not an object with a 'lines' list"], None

    by_n = {line["n"]: line for line in request["lines"]}
    seen: set = set()
    for row in answer["lines"]:
        if not isinstance(row, dict):
            rejected.append("a line answer is not an object")
            continue
        n = row.get("n")
        line = by_n.get(n) if isinstance(n, int) and not isinstance(n, bool) else None
        if line is None or n in seen:
            rejected.append(f"line {n!r}: not a line that was asked about")
            continue
        seen.add(n)
        label = f"line {n} ({line['item']})"
        choice = str(row.get("choice", "")).strip().lower()
        basis = row.get("basis")
        if basis not in ingredient_match.BASES:
            rejected.append(f"{label}: unknown basis {basis!r}")
            continue
        base = {"amount": line["amount"], "unit": line["unit"], "item": line["item"]}

        if choice == "none":
            continue                       # honest "I can't tell" — nothing saved
        if choice == "negligible":
            accepted.append({**base, "fdc_id": None, "grams": 0.0, "basis": basis})
            continue
        if not choice.isdigit() or int(choice) >= len(line["candidates"]):
            rejected.append(f"{label}: choice {choice!r} is not an offered candidate")
            continue
        cand = line["candidates"][int(choice)]

        try:
            grams = float(row.get("grams"))
        except (TypeError, ValueError):
            rejected.append(f"{label}: grams is not a number")
            continue
        if not (0 < grams <= engine.MAX_INGREDIENT_GRAMS):
            rejected.append(f"{label}: {grams:g} g is outside any plausible line weight")
            continue
        qty = units.parse_amount_to_float(line["amount"]) or 1.0
        ok, why = fdc_local.validate_portion_grams(
            line["item"], units.normalize_unit(line["unit"] or ""), grams / qty,
            cand["per_100g"])
        if not ok:
            rejected.append(f"{label}: {why}")
            continue
        accepted.append({**base, "fdc_id": int(cand["fdc_id"]),
                         "grams": round(grams, 1), "basis": basis})

    servings = None
    if not request["servings"]:
        s = answer.get("servings")
        if isinstance(s, int) and not isinstance(s, bool) \
                and SERVINGS_RANGE[0] <= s <= SERVINGS_RANGE[1]:
            servings = s
    return accepted, rejected, servings


#: Why the last :func:`ask_claude` call returned None, for the batch script to
#: print — a silent "no answer" 400 times would hide a bad key or a bad schema.
last_error: str = ""


def ask_claude(prompt: str) -> Optional[dict]:
    """One structured-output request. None on any failure or when LLMs are off."""
    global last_error
    last_error = ""
    if not llm_gate.allowed():
        return None
    timeout = llm_gate.budget_s(ASK_TIMEOUT_S)
    if timeout <= 0:
        return None
    try:
        import anthropic
        client = anthropic.Anthropic(timeout=timeout)
        response = client.messages.create(
            model=line_matching.MODEL,
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": line_matching.ANSWER_SCHEMA},
            },
        )
        if response.stop_reason != "end_turn":
            last_error = f"stopped: {response.stop_reason}"
            return None                    # refusal or truncation: no partial answers
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception as e:
        last_error = f"{type(e).__name__}: {e}"[:300]
        return None


def match_recipe(title: str, ingredients: list[dict], servings, *,
                 ask: Optional[Callable[[str], Optional[dict]]] = None,
                 dry_run: bool = False) -> dict:
    """Settle one recipe's open lines. Returns a small report dict.

    ``{"sent": n, "accepted": n, "rejected": [...], "servings": int | None,
    "prompt": str | None, "asked": bool}``. With ``dry_run`` the request is built
    and returned as ``prompt`` but no model is called and nothing is saved.
    """
    report = {"sent": 0, "accepted": 0, "rejected": [], "servings": None,
              "prompt": None, "asked": False}
    result = engine.calculate_recipe_nutrition(
        ingredients, servings, offline=True, resolution_provider="none")
    lines = lines_needing_match(ingredients, result) if result else []
    servings_known = bool(engine._parse_servings(servings))
    if not lines and (servings_known or result is None):
        return report

    request = build_request(title, servings if servings_known else None,
                            ingredients, lines)
    prompt = render_prompt(request)
    report["sent"] = len(lines)
    report["prompt"] = prompt
    if dry_run:
        return report

    answer = (ask or ask_claude)(prompt)
    report["asked"] = True
    if answer is None:
        report["rejected"].append("no answer from the model"
                                  + (f" ({last_error})" if last_error else ""))
        return report
    accepted, rejected, new_servings = validate(answer, request)
    for row in accepted:
        ingredient_match.put(row["amount"], row["unit"], row["item"],
                             fdc_id=row["fdc_id"], grams=row["grams"],
                             basis=row["basis"], source="claude",
                             model=line_matching.MODEL,
                             prompt_version=line_matching.PROMPT_VERSION)
    report["accepted"] = len(accepted)
    report["rejected"] = rejected
    report["servings"] = new_servings
    return report
