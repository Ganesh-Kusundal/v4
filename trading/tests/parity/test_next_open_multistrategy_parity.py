"""Multi-handler live parity for ``next_open`` fills (finding 6).

A backtest registers one strategy; live boot registers one instance per
instrument, so one published candle runs the engine's ``on_bar`` bookkeeping
once per registered strategy. That must not change the fill: the tape below
(signal on bar 0, ``fill_delay_bars=1``) submitted through a 3-strategy
engine must produce exactly the order the 1-strategy engine produces —
same instrument, same fill price (bar-2 open), same size and tag.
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


def _candle(open_: float, minutes: int) -> Candle:
    return Candle(
        instrument=Equity.of("NSE", "AAA"),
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


class _Signaller:
    def __init__(self) -> None:
        self.strategy_id = "signaller"
        self.version = "1.0.0"
        self._emitted = False

    def on_bar(self, ctx: Any, candle: Candle) -> Signal | None:
        if self._emitted:
            return None
        self._emitted = True
        return Signal(
            instrument=candle.instrument,
            direction=OrderSide.BUY,
            strength=1.0,
            reason="parity-test",
        )

    def on_quote(self, ctx: Any, quote: Any) -> None:
        return None

    def on_fill(self, ctx: Any, fill: Any) -> None:
        return None


class _Idle:
    def __init__(self, strategy_id: str) -> None:
        self.strategy_id = strategy_id
        self.version = "1.0.0"

    def on_bar(self, ctx: Any, candle: Candle) -> None:
        return None

    def on_quote(self, ctx: Any, quote: Any) -> None:
        return None

    def on_fill(self, ctx: Any, fill: Any) -> None:
        return None


def _run(extra_handlers: int) -> list[tuple[Any, ...]]:
    bus = ReactiveBus()
    submitted: list[Any] = []
    engine = ReactiveStrategyEngine(
        bus,
        lambda req: submitted.append(req),
        fill_reference="next_open",
        fill_delay_bars=1,
    )
    engine.register(_Signaller())
    for i in range(extra_handlers):
        engine.register(_Idle(f"idle-{i}"))
    bus.publish(_candle(100.0, 0))
    bus.publish(_candle(101.0, 1))
    bus.publish(_candle(102.0, 2))
    engine.dispose_all()
    return [
        (
            req.instrument.instrument_id,
            req.price,
            req.quantity,
            req.tag,
            req.side,
        )
        for req in submitted
    ]


def test_multistrategy_engine_fills_identically_to_single_strategy() -> None:
    single = _run(extra_handlers=0)
    multi = _run(extra_handlers=2)

    assert len(single) == 1
    assert multi == single
    # And the fill is bar 2's open — not the signal bar's or bar 1's.
    assert single[0][1] == Price(value=Decimal("102"))
