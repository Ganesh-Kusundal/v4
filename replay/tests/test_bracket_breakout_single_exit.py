"""bracket_breakout leaves a trade once, not twice.

The strategy declares a stop and target, which the engine carries as
protective orders. It also used to signal its own exit on the bar that touched
a level; by the time that signal filled, the protective order had closed the
position, so the engine booked it as a new entry — a phantom position.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from tradex_domain import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market_builder import make_candle
from tradex_domain.rule_set import RuleSet
from tradex_execution.fees import FeeCalculator
from tradex_execution.risk import RiskManager
from tradex_replay.backtest import BacktestEngine
from tradex_strategy.core.rule_gate import RuleGate
from tradex_strategy.extensions.strategies.bracket_breakout import (
    BracketBreakoutStrategy,
)

INSTRUMENT = Equity.of("NSE", "RELIANCE")
#: (open, high, low, close). Four quiet bars, a breakout close at 106, the
#: entry fill at the next open, then a bar that falls through the stop, then
#: quiet bars well inside the old range so nothing re-enters.
BARS = [
    (100, 101, 99, 100), (100, 101, 99, 100), (100, 101, 99, 100), (100, 101, 99, 100),
    (100, 106, 100, 106),
    (106, 107, 105, 106),
    (106, 106, 95, 96),
    (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100),
]


def _candles() -> list[Any]:
    start = datetime(2026, 1, 5)
    return [
        make_candle(
            INSTRUMENT, Timeframe.D1, open=o, high=h, low=lo, close=c, volume=10_000,
            timestamp=start + timedelta(days=i),
        )
        for i, (o, h, lo, c) in enumerate(BARS)
    ]


def test_a_stopped_out_trade_leaves_no_position_behind() -> None:
    risk = RiskManager(allow_short=True)
    risk.fail_closed_cash = True
    strategy = BracketBreakoutStrategy("bb", INSTRUMENT, lookback=3, atr_period=2)
    result = BacktestEngine(
        fee_calculator=FeeCalculator(), risk_manager=risk, initial_capital=1_000_000,
    ).run(strategy, _candles())

    fills = [f for f in result.fills if not f["rejected"]]
    assert [f["side"] for f in fills] == ["BUY", "SELL"], fills
    assert result.end_positions == []
    assert result.num_rejected == 0


#: Four quiet 5-minute bars, then eight bars that each close at a new high.
STAIRCASE = [(100, 101, 99, 100)] * 4 + [
    (104 + 2 * k, 106 + 2 * k, 104 + 2 * k, 106 + 2 * k) for k in range(8)
]


@pytest.mark.parametrize("gated", [False, True])
def test_a_latency_queued_entry_is_not_entered_again(gated: bool) -> None:
    # latency_bars=1: an entry from bar t fills at bar t+2, so on bar t+1 the
    # engine still shows the symbol flat. That is not "never filled".
    start = datetime(2026, 1, 5, 9, 30)
    candles = [
        make_candle(
            INSTRUMENT, Timeframe.M5, open=o, high=h, low=lo, close=c, volume=10_000,
            timestamp=start + timedelta(minutes=5 * i),
        )
        for i, (o, h, lo, c) in enumerate(STAIRCASE)
    ]
    strategy: Any = BracketBreakoutStrategy("bb", INSTRUMENT, lookback=3, atr_period=2)
    if gated:  # every switch off
        rules = RuleSet("bracket_breakout", {}, entry_window=("09:15", "15:00"))
        strategy = RuleGate(strategy, rules)
    risk = RiskManager(allow_short=True)
    risk.fail_closed_cash = True
    result = BacktestEngine(
        fee_calculator=FeeCalculator(), risk_manager=risk, initial_capital=1_000_000,
        latency_bars=1,
    ).run(strategy, candles)

    buys = [f for f in result.fills if not f["rejected"] and f["side"] == "BUY"]
    assert len(buys) == 1, result.fills
