"""A non-strict xfail hides both passes and failures; fail on any such marker.

A test marked ``xfail(strict=False)`` reports green whether the behaviour under
test works or is broken, so it cannot protect a contract. Accepted divergences
must be ``strict=True`` and carry a reason; a test whose failure path is
expected asserts it directly with ``pytest.raises``.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _test_roots() -> list[Path]:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    configured = config.get("tool", {}).get("pytest", {}).get("ini_options", {}).get(
        "testpaths", ["tests"]
    )
    return [ROOT / entry for entry in configured]


def _is_mark_xfail(func: ast.expr) -> bool:
    if not isinstance(func, ast.Attribute) or func.attr != "xfail":
        return False
    target = func.value
    if isinstance(target, ast.Attribute):
        return target.attr == "mark"
    return isinstance(target, ast.Name) and target.id == "mark"


def _is_strict_true(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg == "strict":
            return isinstance(keyword.value, ast.Constant) and keyword.value.value is True
    return False


def _violations() -> list[str]:
    found: list[str] = []
    for root in _test_roots():
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            if any(part.startswith(".") or part == "__pycache__" for part in path.parts):
                continue
            source = path.read_text()
            if "xfail" not in source:
                continue
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not _is_mark_xfail(node.func):
                    continue
                if not _is_strict_true(node):
                    found.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}: xfail must set strict=True"
                    )
    return found


def test_every_xfail_marker_is_strict() -> None:
    violations = _violations()
    assert violations == [], "\n".join(violations)
