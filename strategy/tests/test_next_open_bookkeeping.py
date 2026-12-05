"""``next_open`` deferral counts bars, not handler invocations (finding 6).

The engine subscribes one ``on_bar`` wrapper per registered strategy, so a
single published candle reaches the bookkeeping once *per strategy*. The
deferral counter/flush must still advance once per candle: with three
strategies on one instrument a signal on bar 0 must not be submitted during
bar 0 (it filled at bar 0's own open — look-ahead), and with
``fill_delay_bars=1`` it fills at bar 2's open (next bar + one latency bar),
exactly as the single-strategy/backtest path does. Bars of another
instrument must not advance this instrument's release bar either.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_domain import OHLC, Candle, Equity, Price, Quantity, Timeframe
from tradex_domain.enums import OrderSide
from tradex_domain.strategy import Signal
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine

_T0 = datetime(2026, 8, 29, 10, 0, tzinfo=UTC)


def _candle(symbol: str, open_: float, minutes: int) -> Candle:
    return Candle(
        instrument=Equity.of("NSE", symbol),
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal(str(open_))),
            high=Price(value=Decimal(str(open_ + 1))),
            low=Price(value=Decimal(str(open_ - 1))),
            close=Price(value=Decimal(str(open_ + 1))),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=_T0 + timedelta(minutes=minutes),
    )


class _OnceSignaller:
    """Emits one BUY signal, on the first bar of ``symbol`` it is shown."""

    def __init__(self, strategy_id: str, symbol: str) -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"
        self._symbol = symbol
        self._emitted = False

    def on_bar(self, ctx: Any, candle: Candle) -> Signal | None:
        if self._emitted or candle.instrument.symbol != self._symbol:
            return None
        self._emitted = True
        return Signal(
            instrument=candle.instrument,
            direction=OrderSide.BUY,
            strength=1.0,
            reason="nextopen-test",
        )

    def on_quote(self, ctx: Any, quote: Any) -> None:
        return None

    def on_fill(self, ctx: Any, fill: Any) -> None:
        return None


class _Idle:
    """A registered strategy that never signals (extra handler per candle)."""

    def __init__(self, strategy_id: str) -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"

    def on_bar(self, ctx: Any, candle: Candle) -> None:
        return None

    def on_quote(self, ctx: Any, quote: Any) -> None:
        return None

    def on_fill(self, ctx: Any, fill: Any) -> None:
        return None


class _Recorder:
    def __init__(self) -> None:
        self.requests: list[Any] = []

    def __call__(self, request: Any) -> Any:
        self.requests.append(request)
        return None


def _engine(
    fill_delay_bars: int, extra_handlers: int
) -> tuple[ReactiveBus, _Recorder, ReactiveStrategyEngine]:
    bus = ReactiveBus()
    orders = _Recorder()
    engine = ReactiveStrategyEngine(
        bus, orders, fill_reference="next_open", fill_delay_bars=fill_delay_bars
    )
    engine.register(_OnceSignaller("signaller", "AAA"))
    for i in range(extra_handlers):
        engine.register(_Idle(f"idle-{i}"))
    return bus, orders, engine


def test_three_handlers_do_not_fill_on_the_signal_bar() -> None:
    """delay=0: bar-0 signal fills at bar-1 open, never during bar 0."""
    bus, orders, engine = _engine(fill_delay_bars=0, extra_handlers=2)

    bus.publish(_candle("AAA", 100.0, 0))
    assert orders.requests == [], "submitted during the signal bar (look-ahead)"

    bus.publish(_candle("AAA", 101.0, 1))
    assert len(orders.requests) == 1
    assert orders.requests[0].price == Price(value=Decimal("101"))
    engine.dispose_all()


def test_three_handlers_fill_delay_counts_bars_not_handlers() -> None:
    """delay=1: bar-0 signal fills at bar-2 open, as single-strategy does."""
    bus, orders, engine = _engine(fill_delay_bars=1, extra_handlers=2)

    bus.publish(_candle("AAA", 100.0, 0))
    assert orders.requests == [], "submitted during the signal bar (look-ahead)"

    bus.publish(_candle("AAA", 101.0, 1))
    assert orders.requests == [], "delay=1 must wait one extra bar"

    bus.publish(_candle("AAA", 102.0, 2))
    assert len(orders.requests) == 1
    assert orders.requests[0].price == Price(value=Decimal("102"))
    engine.dispose_all()


def test_other_instrument_bars_do_not_advance_release() -> None:
    """delay=1 on AAA: BBB bars must not release AAA's deferred order."""
    bus, orders, engine = _engine(fill_delay_bars=1, extra_handlers=0)

    bus.publish(_candle("AAA", 100.0, 0))  # signal on AAA bar 0
    for i in range(3):
        bus.publish(_candle("BBB", 50.0, 10 + i))
    bus.publish(_candle("AAA", 101.0, 1))  # AAA bar 1: latency not yet elapsed
    assert orders.requests == [], "BBB bars advanced AAA's release bar"

    bus.publish(_candle("AAA", 102.0, 2))  # AAA bar 2: due
    assert len(orders.requests) == 1
    assert orders.requests[0].price == Price(value=Decimal("102"))
    engine.dispose_all()


def test_single_strategy_next_open_is_unchanged() -> None:
    """One handler, delay=0: pins the behaviour every other run must match."""
    bus, orders, engine = _engine(fill_delay_bars=0, extra_handlers=0)

    bus.publish(_candle("AAA", 100.0, 0))
    assert orders.requests == []
    bus.publish(_candle("AAA", 101.0, 1))
    assert len(orders.requests) == 1
    assert orders.requests[0].price == Price(value=Decimal("101"))
    engine.dispose_all()
