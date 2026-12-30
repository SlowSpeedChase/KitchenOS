"""Cross-recipe task extraction.

Given a week's meal plan, classify every instruction step as prep / active /
passive, identify do-ahead and parallelizable steps, and cache the result in
a sidecar `<week>.tasks.json` next to the meal plan markdown.

Model: Claude Haiku via the Anthropic SDK (already wired in the project).
Falls back to Ollama mistral:7b when ANTHROPIC_API_KEY is missing, mirroring
lib/meal_suggester.py.

The sidecar is regenerated when its mtime is older than the meal plan, or
its recorded plan_hash no longer matches. `done` flags survive regeneration
because task IDs are deterministic (sha1 of recipe + day + slot + step).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

import requests

from lib import llm_gate, paths
from lib.note_mutation import content_hash, mutate_note, mutation_lock
from lib.safe_paths import parse_iso_week
from lib.apple_integration.models import RevisionConflict
from lib.meal_plan_parser import flatten_to_recipes, parse_meal_plan
from lib.recipe_parser import parse_recipe_body, parse_recipe_file
from lib.shopping_list_generator import find_recipe_file


# Built on FIRST USE, not at import. Importing the Anthropic SDK costs ~250 ms,
# and this module is now imported by the Kitchen Today prep card — which only
# reads a JSON sidecar and never classifies anything. Paying a quarter-second of
# SDK import on the home page's first load, for a client it will never call, is
# the kind of cost that turns into "why is the front page slow".
_anthropic_client = None
_anthropic_resolved = False


def _client():
    """The Anthropic client, or None when unavailable/unconfigured."""
    global _anthropic_client, _anthropic_resolved
    if _anthropic_resolved:
        return _anthropic_client
    _anthropic_resolved = True
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if api_key:
        try:
            import anthropic
            # max_retries=0 is load-bearing, not tidiness. llm_gate hands this
            # call a budget and we pass it as `timeout=`, which the SDK applies
            # *per attempt* — and it retries timeouts twice by default. An 8 s
            # budget therefore bought up to three attempts plus backoff: /prep
            # was measured at 11.2 s and later at 25.7 s behind that "8 s"
            # ceiling, rendering a blank tab the whole time. The gate can only
            # bound one attempt, so the attempts have to be capped here.
            # `create()` does not accept max_retries; only the constructor and
            # with_options() do.
            _anthropic_client = anthropic.Anthropic(api_key=api_key, max_retries=0)
        except ImportError:
            _anthropic_client = None
    return _anthropic_client


CLAUDE_MODEL = "claude-haiku-4-5-20251001"
CLAUDE_MAX_TOKENS = 4000
CLAUDE_TIMEOUT_S = 60
OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "mistral:7b"
OLLAMA_TIMEOUT_S = 120


@dataclass
class ScheduledStep:
    recipe: str
    day: str
    slot: str
    step: int
    text: str
    time_hint: Optional[str] = None


def _stable_task_id(recipe: str, day: str, slot: str, step: int) -> str:
    digest = hashlib.sha1(f"{recipe}|{day}|{slot}|{step}".encode("utf-8")).hexdigest()
    return digest[:12]


def _parse_week_to_year(week: str) -> tuple[int, int]:
    match = re.match(r"^(\d{4})-W(\d{2})$", week)
    if not match:
        raise ValueError(f"Invalid week format: {week}. Expected YYYY-WNN")
    return int(match.group(1)), int(match.group(2))


def _meal_plan_path(week: str) -> Path:
    parse_iso_week(week)
    return paths.meal_plans_dir() / f"{week}.md"


def _sidecar_path(week: str) -> Path:
    parse_iso_week(week)
    return paths.meal_plans_dir() / f"{week}.tasks.json"


def _collect_scheduled_steps(week: str) -> list[ScheduledStep]:
    """Walk the meal plan, expand meals, and collect every instruction step."""
    plan_path = _meal_plan_path(week)
    if not plan_path.exists():
        return []
    year, week_num = _parse_week_to_year(week)
    days = parse_meal_plan(plan_path.read_text(encoding="utf-8"), year, week_num,
                           all_entries=True)

    steps: list[ScheduledStep] = []
    seen: set[tuple[str, str, str]] = set()  # (recipe, day, slot)

    for day in days:
        day_name = day["day"]
        for slot in ("breakfast", "lunch", "snack", "dinner"):
            # A leftover is already cooked: its steps belong to the day it was made.
            recipes = flatten_to_recipes([e for e in day[slot] if not e.leftover])
            for recipe_entry in recipes:
                key = (recipe_entry.name, day_name, slot)
                if key in seen:
                    continue
                seen.add(key)
                instructions = _load_instructions(recipe_entry.name)
                for inst in instructions:
                    steps.append(ScheduledStep(
                        recipe=recipe_entry.name,
                        day=day_name,
                        slot=slot,
                        step=inst.get("step", 0),
                        text=inst.get("text", ""),
                        time_hint=inst.get("time"),
                    ))
    return steps


def _load_instructions(recipe_name: str) -> list[dict]:
    recipe_file = find_recipe_file(recipe_name)
    if not recipe_file:
        return []
    try:
        content = recipe_file.read_text(encoding="utf-8")
        parsed = parse_recipe_file(content)
        body = parse_recipe_body(parsed["body"])
        return body.get("instructions", [])
    except Exception:
        return []


def _build_recipes_block(steps: list[ScheduledStep]) -> str:
    """Group steps by (recipe, day, slot) for the prompt."""
    grouped: dict[tuple[str, str, str], list[ScheduledStep]] = {}
    for step in steps:
        grouped.setdefault((step.recipe, step.day, step.slot), []).append(step)

    blocks = []
    for (recipe, day, slot), group in grouped.items():
        block = [f"### {recipe} — {day} {slot}"]
        for s in sorted(group, key=lambda x: x.step):
            time_part = f" (recipe says: {s.time_hint})" if s.time_hint else ""
            block.append(f"  {s.step}. {s.text}{time_part}")
        blocks.append("\n".join(block))
    return "\n\n".join(blocks)


def _classify_with_claude(prompt: str) -> Optional[list[dict]]:
    client = _client()
    if client is None or not llm_gate.allowed():
        return None
    budget = llm_gate.budget_s(CLAUDE_TIMEOUT_S)
    if budget <= 0:
        return None
    try:
        message = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=CLAUDE_MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
            timeout=budget,
        )
        raw = message.content[0].text
        return _extract_json_array(raw)
    except Exception:
        return None


def _classify_with_ollama(prompt: str) -> Optional[list[dict]]:
    if not llm_gate.allowed():
        return None
    budget = llm_gate.budget_s(OLLAMA_TIMEOUT_S)
    if budget <= 0:
        return None
    try:
        response = requests.post(
            OLLAMA_URL,
            json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "format": "json"},
            timeout=budget,
        )
        if response.status_code != 200:
            return None
        raw = response.json().get("response", "")
        return _extract_json_array(raw)
    except (requests.RequestException, json.JSONDecodeError, ValueError):
        return None


def _extract_json_array(raw: str) -> Optional[list[dict]]:
    if not raw:
        return None
    start = raw.find("[")
    end = raw.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        return None
    return None


def _heuristic_classify(steps: list[ScheduledStep]) -> list[dict]:
    """Last-resort classifier when neither Claude nor Ollama is available.

    Provides a usable but generic classification so the UI still works offline.
    """
    PREP_KEYWORDS = ("chop", "dice", "mince", "slice", "marinate", "season", "rinse", "soak")
    PASSIVE_KEYWORDS = ("simmer", "bake", "rest", "cool", "marinat", "rise", "chill")

    out = []
    for step in steps:
        text_l = step.text.lower()
        if any(kw in text_l for kw in PREP_KEYWORDS):
            ttype, can_ahead = "prep", True
        elif any(kw in text_l for kw in PASSIVE_KEYWORDS):
            ttype, can_ahead = "passive", False
        else:
            ttype, can_ahead = "active", False
        out.append({
            "recipe": step.recipe,
            "day": step.day,
            "slot": step.slot,
            "step": step.step,
            "text": step.text,
            "type": ttype,
            "time_minutes": _parse_time_hint(step.time_hint) or 5,
            "can_do_ahead": can_ahead,
            "depends_on": [],
        })
    return out


def _parse_time_hint(hint: Optional[str]) -> Optional[int]:
    if not hint:
        return None
    match = re.search(r"(\d+)", hint)
    if match:
        return int(match.group(1))
    return None


def _normalize_classified(raw: list[dict], steps: list[ScheduledStep]) -> list[dict]:
    """Reconcile model output back to scheduled steps, attach stable IDs."""
    by_key = {(s.recipe, s.day, s.slot, s.step): s for s in steps}

    out = []
    for entry in raw:
        recipe = str(entry.get("recipe") or "").strip()
        day = str(entry.get("day") or "").strip()
        slot = str(entry.get("slot") or "").strip().lower()
        try:
            step_num = int(entry.get("step"))
        except (TypeError, ValueError):
            continue
        key = (recipe, day, slot, step_num)
        if key not in by_key:
            continue
        scheduled = by_key[key]
        ttype = entry.get("type", "active")
        if ttype not in ("prep", "active", "passive"):
            ttype = "active"
        try:
            time_minutes = int(entry.get("time_minutes", 5))
        except (TypeError, ValueError):
            time_minutes = 5
        depends = entry.get("depends_on") or []
        if not isinstance(depends, list):
            depends = []
        depends_ids = [
            _stable_task_id(recipe, day, slot, int(d))
            for d in depends
            if isinstance(d, int) or (isinstance(d, str) and d.isdigit())
        ]
        out.append({
            "id": _stable_task_id(recipe, day, slot, step_num),
            "recipe": recipe,
            "day": day,
            "slot": slot,
            "step": step_num,
            "text": entry.get("text") or scheduled.text,
            "type": ttype,
            "time_minutes": time_minutes,
            "can_do_ahead": bool(entry.get("can_do_ahead", False)),
            "depends_on": depends_ids,
            "done": False,
        })
    return out


def load_cached_tasks(week: str) -> Optional[dict]:
    sidecar = _sidecar_path(week)
    if not sidecar.exists():
        return None
    try:
        return json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _is_cache_fresh(week: str, cached: dict) -> bool:
    plan = _meal_plan_path(week)
    if not plan.exists():
        return False
    sidecar = _sidecar_path(week)
    if not sidecar.exists():
        return False
    if sidecar.stat().st_mtime < plan.stat().st_mtime:
        return False
    if 'plan_hash' in cached:
        expected = cached['plan_hash']
        if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
            return False
        try:
            return expected == content_hash(plan.read_bytes().decode('utf-8'))
        except (OSError, UnicodeError):
            return False
    return True


def extract_tasks(week: str, force: bool = False, *, cached_only: bool = False) -> dict:
    """Return the tasks payload for `week`, regenerating when stale.

    When the meal plan markdown has been touched since the sidecar was
    written (or when `force=True`), this re-classifies and persists. Done
    flags from the prior run are preserved by stable task ID.

    ``cached_only`` asks for the read-only answer whoever the caller is: the
    cached sidecar (stale or not), else the unpersisted heuristic. It never
    reaches a model and never writes, so a caller that promises not to wait
    does not have to rely on being inside a Flask request. ``force`` wins.
    """
    cached = load_cached_tasks(week)
    if cached is not None and not force and _is_cache_fresh(week, cached):
        return cached

    # A page render must not wait on inference it cannot finish.
    #
    # `llm_gate`'s web budget is 8 s and classifying a real week takes Haiku
    # ~9.5 s, so inside a request the LLM tiers can only ever time out and fall
    # through to the heuristic — which is then (correctly) not persisted,
    # because an answer the clock forced is not the machine's answer. The net
    # effect was that /prep paid the full budget on *every* load and could never
    # warm its own cache: measured at 8.1 s twice in a row, and at 25.7 s before
    # the SDK retry cap. Trying harder here cannot work; the fix is to stop
    # trying and let the off-request precompute produce the real answer.
    #
    # A stale sidecar is genuine AI output for a plan that has usually changed
    # very little, so it beats a heuristic recompute. With no sidecar at all we
    # take the heuristic immediately rather than spending the budget to arrive
    # at the same place. `force` (i.e. ?force=1) is an explicit ask and still
    # overrides this.
    if not force and (cached_only or llm_gate.on_page_render()):
        if cached is not None:
            return cached
        plan = _meal_plan_path(week)
        plan_hash = content_hash(plan.read_bytes().decode('utf-8') if plan.exists() else '')
        cold_steps = _collect_scheduled_steps(week)
        cold_tasks = (
            _normalize_classified(_heuristic_classify(cold_steps), cold_steps)
            if cold_steps else []
        )
        # Deliberately not persisted — same rule as the fallback below.
        return {"week": week, "generated_at": _now_iso(), "tasks": cold_tasks, "plan_hash": plan_hash}

    plan = _meal_plan_path(week)
    expected_plan_hash = content_hash(plan.read_bytes().decode('utf-8') if plan.exists() else '')
    steps = _collect_scheduled_steps(week)
    if not steps:
        payload = {"week": week, "generated_at": _now_iso(), "tasks": [], "plan_hash": expected_plan_hash}
        _save_sidecar(week, payload, expected_plan_hash=expected_plan_hash)
        return payload

    prompt = _build_prompt(steps)

    classified = _classify_with_claude(prompt)
    if classified is None:
        classified = _classify_with_ollama(prompt)
    fell_back = classified is None
    if fell_back:
        classified = _heuristic_classify(steps)

    tasks = _normalize_classified(classified, steps)

    payload = {"week": week, "generated_at": _now_iso(), "tasks": tasks, "plan_hash": expected_plan_hash}
    # A heuristic answer reached during a page render is the *clock's* answer,
    # not the machine's — the budget cut inference short. `_is_cache_fresh` only
    # certifies source freshness, so persisting it would freeze it until the plan
    # is next edited. Off a request there is no budget, so a heuristic there is
    # the real answer this machine can give, and it caches as before.
    if not (fell_back and llm_gate.on_page_render()):
        _save_sidecar(week, payload, expected_plan_hash=expected_plan_hash)
    else:
        with mutation_lock(_sidecar_path(week)):
            _merge_done(payload, load_cached_tasks(week) or {})
    return payload


def mark_task_done(week: str, task_id: str, done: bool = True, *,
                   expected_hash: str | None = None,
                   operation_id: str | None = None) -> dict:
    """Flip one exact task ID under the shared recoverable sidecar lock.

    Existing callers retain their success/error dictionaries. Sync callers can
    supply the exact file hash and retry operation ID; stale bytes conflict.
    Inference, if needed by a legacy caller, always runs outside the lock.
    """
    sidecar = _sidecar_path(week)
    generated = None
    if expected_hash is None and load_cached_tasks(week) is None:
        generated = extract_tasks(week)
    with mutation_lock(sidecar):
        text = sidecar.read_bytes().decode('utf-8') if sidecar.exists() else ''
        if expected_hash is None:
            expected_hash = content_hash(text)
        repair_unreadable = False
        try:
            cached = json.loads(text) if text else (generated or {})
        except json.JSONDecodeError as exc:
            if generated is None:
                raise RevisionConflict('Task sidecar is unreadable') from exc
            # Only the explicit legacy completion path may use the tasks it
            # just generated. The journal keeps the malformed before bytes.
            cached = generated
            repair_unreadable = True
        if not any(t.get('id') == task_id for t in cached.get('tasks', [])):
            return {"success": False, "error": f"task {task_id} not found"}
        mutate_note(sidecar, expected_hash,
                    lambda before: _set_done(json.dumps(cached) if repair_unreadable else
                                             (before or json.dumps(cached)), task_id, bool(done)),
                    operation_id or str(uuid4()))
    return {"success": True, "task_id": task_id, "done": bool(done)}


def _set_done(text: str, task_id: str, done: bool) -> str:
    cached = json.loads(text)
    matches = [task for task in cached.get('tasks', []) if task.get('id') == task_id]
    if len(matches) != 1:
        raise RevisionConflict('Task is missing or duplicated')
    matches[0]['done'] = done
    return json.dumps(cached, indent=2) + '\n'


def _build_prompt(steps: list[ScheduledStep]) -> str:
    from prompts.task_classification import CLASSIFY_PROMPT
    return CLASSIFY_PROMPT.format(recipes_block=_build_recipes_block(steps))


def _merge_done(payload: dict, current: dict) -> None:
    prior_done = {t['id']: t.get('done', False) for t in current.get('tasks', [])}
    for task in payload.get('tasks', []):
        if task['id'] in prior_done:
            task['done'] = prior_done[task['id']]


def _save_sidecar(week: str, payload: dict, *, expected_plan_hash: str | None = None) -> None:
    """Merge current completion flags and journal the sidecar under one lock."""
    sidecar = _sidecar_path(week)
    with mutation_lock(sidecar):
        text = sidecar.read_bytes().decode('utf-8') if sidecar.exists() else ''
        try:
            current = json.loads(text) if text else {}
        except json.JSONDecodeError:
            # Explicit regeneration can repair unusable cache bytes, while
            # the shared journal still retains their exact before image.
            current = {}
        if expected_plan_hash is not None:
            plan = _meal_plan_path(week)
            actual = content_hash(plan.read_bytes().decode('utf-8') if plan.exists() else '')
            if actual != expected_plan_hash:
                raise RevisionConflict('Meal plan changed during task extraction; refresh required')
        _merge_done(payload, current)
        mutate_note(sidecar, content_hash(text),
                    lambda _: json.dumps(payload, indent=2) + '\n', str(uuid4()))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
