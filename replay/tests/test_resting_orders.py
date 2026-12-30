"""Volume-capped orders that rest across bars (``partial_fills``)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine

INST = Equity.of("NSE", "TEST")
T0 = datetime(2026, 7, 1, 9, 15)
BUY, SELL = OrderSide.BUY, OrderSide.SELL
LEGS = {"stop_loss_price": 95.0, "target_price": 120.0}


def _bar(i: int, price: float, *, low: float | None = None, vol: int = 100) -> Candle:
    def p(v: float) -> Price:
        return Price(Decimal(str(v)))

    return Candle(
        instrument=INST, timeframe=Timeframe.M1,
        ohlc=OHLC(open=p(price), high=p(price), low=p(low or price), close=p(price)),
        volume=Quantity(Decimal(vol)), timestamp=T0 + timedelta(minutes=i),
    )


class _Scripted:
    """Returns the scripted ``(side, qty, metadata)`` for each bar number."""

    strategy_id = "resting"

    def __init__(self, script: dict) -> None:
        self._script, self._bar, self.signals = script, -1, []

    def on_bar(self, context, candle):
        self._bar += 1
        if self._bar not in self._script:
            return None
        side, qty, meta = self._script[self._bar]
        signal = Signal(
            instrument=INST, direction=side, strength=1.0, reason="scripted",
            quantity=Quantity(Decimal(qty)), metadata=dict(meta), timestamp=candle.timestamp,
        )
        self.signals.append(signal)
        return signal

    def on_quote(self, context, quote): ...
    def on_depth(self, context, depth): ...
    def on_fill(self, context, fill): ...


def _run(script, bars, **kw):
    """Each bar fills at most a tenth of its volume."""
    kw.setdefault("initial_capital", 100_000)
    return BacktestEngine(partial_fills=True, max_fill_fraction=0.1, **kw).run(
        _Scripted(script), bars,
    )


def _signed(result) -> list[float]:
    return [
        f["qty"] if f["side"] == "BUY" else -f["qty"]
        for f in result.fills if not f["rejected"]
    ]


def test_a_remainder_the_cash_cannot_buy_ends_rejected_and_the_run_finishes() -> None:
    result = _run(
        {0: (BUY, 100, {})}, [_bar(0, 100), _bar(1, 100), _bar(2, 300, vol=9000), _bar(3, 300)],
        initial_capital=12_000,
    )
    assert _signed(result) == [10.0]
    assert [f["rejected"] for f in result.fills] == [False, True]
    assert result.num_unfilled == 0
