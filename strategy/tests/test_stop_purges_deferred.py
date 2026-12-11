"""A stopped/paused/unregistered strategy's deferred next_open orders never fill (R03)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))  # tests/ is not a package

import pytest
from test_next_open_bookkeeping import _candle, _engine


@pytest.mark.parametrize("action", ["stop", "pause", "unregister"])
def test_gated_strategy_deferred_order_is_not_submitted(action: str) -> None:
    bus, orders, engine = _engine(fill_delay_bars=0, extra_handlers=1)
    bus.publish(_candle("AAA", 100.0, 0))  # signaller defers a BUY
    assert orders.requests == []

    if action == "stop":
        engine.stop_strategy("signaller")
    elif action == "pause":
        engine.pause_strategy("signaller")
    else:
        engine.unregister("signaller")

    bus.publish(_candle("AAA", 101.0, 1))  # the idle strategy still sees bars
    assert orders.requests == [], f"deferred order submitted after {action}"
    assert engine.order_stats("signaller")["orders_expired"] == 1
    engine.dispose_all()
