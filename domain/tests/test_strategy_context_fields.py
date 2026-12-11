"""W2A T7: the unread ``positions``/``balance`` fields are gone; ``portfolio`` is canonical."""

from __future__ import annotations

import dataclasses

from tradex_domain.strategy import StrategyContext


def test_strategy_context_has_no_dead_legacy_fields() -> None:
    names = {f.name for f in dataclasses.fields(StrategyContext)}
    assert not names & {"positions", "balance"}
    assert {"position", "portfolio", "market", "analytics"} <= names
