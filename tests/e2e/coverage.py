"""What each browser test claims to cover.

`covers` and `golden_step` do nothing at run time. They are labels, read with
`ast` by tests/test_e2e_coverage_guard.py so the guard never has to import a
browser test (which would need Playwright) to know what it claims. Arguments
must therefore be string literals.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

_NAMES = {"covers": "routes", "golden_step": "steps"}


def covers(*routes: str):
    """Label a test with the Flask rules it exercises through the interface."""
    return lambda obj: obj


def golden_step(*steps: str):
    """Label a test with the docs/GOLDEN-FLOW.md step IDs it proves."""
    return lambda obj: obj


@dataclass
class Claims:
    routes: dict[str, list[str]] = field(default_factory=dict)
    steps: dict[str, list[str]] = field(default_factory=dict)


def _decorator_name(node: ast.expr) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name if name in _NAMES else None


def collect_claims(e2e_dir: Path) -> Claims:
    claims = Claims()
    for path in sorted(Path(e2e_dir).glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            owner = f"{path.name}::{node.name}"
            for deco in node.decorator_list:
                name = _decorator_name(deco)
                if name is None:
                    continue
                target = getattr(claims, _NAMES[name])
                for arg in deco.args:
                    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                        raise ValueError(
                            f"{owner}: {name}(...) takes string literals only")
                    target.setdefault(arg.value, []).append(owner)
    return claims
