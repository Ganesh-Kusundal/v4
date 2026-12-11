"""W3B T6: one FeedState enum; the hub's state field has exactly one writer."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _sources() -> list[Path]:
    return [p for d in ("gateway", "market_data", "runtime") for p in
            (ROOT / d / "src").rglob("*.py")]


def test_exactly_one_feed_state_enum() -> None:
    defs = [p for p in _sources()
            if re.search(r"^class FeedState\b", p.read_text(), re.M)]
    assert [p.name for p in defs] == ["readiness.py"], defs


def test_feed_state_field_is_only_assigned_in_init_and_the_setter() -> None:
    src = (ROOT / "market_data/src/tradex_market_data/feed/hub.py").read_text()
    bad = []
    for fn in [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)]:
        if fn.name in ("__init__", "_set_feed_state"):
            continue
        for node in ast.walk(fn):
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, ast.AugAssign | ast.AnnAssign) else [])
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr == "_feed_state":
                    bad.append(f"{fn.name}:{node.lineno}")
    assert not bad, bad
