"""The backtest engine sizes a stopless buy against the cash it has.

Two runs that used to reject their orders: capital below the 100,000 order
ceiling, and a second buy after a losing trade.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from tradex_domain import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market_builder import make_candle
from tradex_domain.strategy import StrategySpec
from tradex_execution.fees import FeeCalculator
from tradex_execution.risk import RiskManager
from tradex_replay.backtest import BacktestEngine
from tradex_strategy.core.signal_builder import build_signal

INSTRUMENT = Equity.of("NSE", "RELIANCE")
#: Closes per bar; a signal on bar i fills at bar i+1's open (= its close here).
CLOSES = [1000, 1000, 900, 900, 900, 950, 950]


class _Scripted:
    """Emits the scripted side on the scripted bar index, nothing else."""

    def __init__(self, script: dict[int, OrderSide], reduce_only: set[int]) -> None:
        self._script = script
        self._reduce_only = reduce_only
        self._bar = -1
        self.signals: list[Any] = []
        self.strategy_id = "scripted"
        self.version = "1.0.0"
        self.instrument = INSTRUMENT
        self.instruments = [INSTRUMENT.instrument_id]
        self.spec = StrategySpec(
            id="scripted", required_indicators=(), warmup_bars=0,
            timeframes=(Timeframe.D1,),
        )

    def on_bar(self, context: Any, candle: Any) -> Any:
        self._bar += 1
        side = self._script.get(self._bar)
        if side is None:
            return None
        signal = build_signal(
            INSTRUMENT, side, "scripted", context.timestamp,
            reduce_only=self._bar in self._reduce_only,
        )
        self.signals.append(signal)
        return signal

    def on_start(self, context: Any) -> None: ...
    def on_stop(self, context: Any) -> None: ...
    def on_quote(self, context: Any, quote: Any) -> None: ...
    def on_depth(self, context: Any, depth: Any) -> None: ...
    def on_fill(self, context: Any, fill: Any) -> None: ...
    def on_event(self, event: object) -> None: ...


def _candles() -> list[Any]:
    start = datetime(2026, 1, 5)
    return [
        make_candle(
            INSTRUMENT, Timeframe.D1, open=c, high=c, low=c, close=c, volume=10_000,
            timestamp=start + timedelta(days=i),
        )
        for i, c in enumerate(CLOSES)
    ]


def _run(
    capital: int, script: dict[int, OrderSide], reduce_only: frozenset[int] = frozenset(),
) -> Any:
    risk = RiskManager(allow_short=True)
    risk.fail_closed_cash = True
    engine = BacktestEngine(
        fee_calculator=FeeCalculator(), risk_manager=risk, initial_capital=capital,
    )
    return engine.run(_Scripted(script, set(reduce_only)), _candles())


@pytest.mark.parametrize("capital", [30_000, 100_000])
def test_a_buy_fills_whatever_the_capital(capital: int) -> None:
    result = _run(capital, {0: OrderSide.BUY})
    assert result.num_rejected == 0
    assert [f["side"] for f in result.fills if not f["rejected"]] == ["BUY"]


def test_a_buy_after_a_losing_trade_still_fills() -> None:
    # Buy at 1000, sell at 900, buy again at 950 with what is left.
    result = _run(100_000, {0: OrderSide.BUY, 1: OrderSide.SELL, 4: OrderSide.BUY})
    assert result.num_rejected == 0
    fills = [f for f in result.fills if not f["rejected"]]
    assert [f["side"] for f in fills] == ["BUY", "SELL", "BUY"]
    # The second buy is sized to the reduced cash, not the 100,000 ceiling.
    assert float(fills[2]["qty"]) * float(fills[2]["price"]) < 91_000


def test_a_second_reduce_only_exit_opens_nothing() -> None:
    """Buy, exit, exit again: the late exit finds nothing held and is dropped."""
    script = {0: OrderSide.BUY, 1: OrderSide.SELL, 3: OrderSide.SELL}
    # Ample capital, so nothing but the guard can stop the late exit: unmarked,
    # it fills and leaves the run short.
    unmarked = _run(1_000_000, script)
    assert [f["side"] for f in unmarked.fills if not f["rejected"]] == ["BUY", "SELL", "SELL"]

    result = _run(1_000_000, script, reduce_only=frozenset({1, 3}))
    assert [f["side"] for f in result.fills if not f["rejected"]] == ["BUY", "SELL"]
    assert result.end_positions == []
