"""W3B T6: one FeedState enum."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _sources() -> list[Path]:
    return [p for d in ("gateway", "market_data", "runtime") for p in
            (ROOT / d / "src").rglob("*.py")]


def test_exactly_one_feed_state_enum() -> None:
    defs = [p for p in _sources()
            if re.search(r"^class FeedState\b", p.read_text(), re.M)]
    assert [p.name for p in defs] == ["readiness.py"], defs

