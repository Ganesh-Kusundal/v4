"""DecisionPipeline parity: same inputs -> same OrderRequest as the inline path."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain import OHLC, Candle, Equity, OrderSide, Signal, Timeframe
from tradex_domain.value_objects import Price, Quantity
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.brackets import protective_request
from tradex_strategy.core.decision_pipeline import DecisionPipeline
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.sizing import unconfigured_sizer


def _signal() -> Signal:
    return Signal(
        instrument=Equity.of("NSE", "RELIANCE"),
        direction=OrderSide.BUY,
        strength=1.0,
        reason="test",
        timestamp=datetime(2026, 8, 5, 15, 0, tzinfo=UTC),
    )


def test_pipeline_matches_inline_protective_request() -> None:
    sizer = unconfigured_sizer()
    pipeline = DecisionPipeline(sizer)
    signal = _signal()
    entry = Price(value=Decimal("100"))
    got = pipeline.build_request(
        signal, entry, "sma_cross",
        correlation_id=None, tag="sma_cross@1.0.0",
        reference_timestamp=signal.timestamp,
    )
    # The inline path the engine used to run:
    decision = sizer.size(signal, reference_price=entry)
    expected = protective_request(
        signal=signal, entry=entry, quantity=decision.quantity,
        correlation_id=None, tag="sma_cross@1.0.0",
        strategy_id="sma_cross", reference_timestamp=signal.timestamp,
    )
    assert got is not None
    assert got.quantity == expected.quantity
    assert got.stop_loss_price == expected.stop_loss_price
    assert got.target_price == expected.target_price


def test_ignored_strategy_result_is_logged_once(caplog) -> None:
    sent: list = []
    bus = ReactiveBus()
    engine = ReactiveStrategyEngine(bus, submit=sent.append)

    class _ListReturner:
        strategy_id = "lister"

        def on_bar(self, context, bar):
            return [_signal()]

        def on_start(self, context) -> None: ...
        def on_stop(self) -> None: ...
        def on_quote(self, context, quote) -> None: ...
        def on_fill(self, context, fill) -> None: ...

    engine.register(_ListReturner())
    price = Price(value=Decimal("100"))
    with caplog.at_level(logging.WARNING, logger="tradex_strategy.core.engine"):
        for minute in (0, 1):
            bus.publish(Candle(
                instrument=_signal().instrument, timeframe=Timeframe.M1,
                ohlc=OHLC(open=price, high=price, low=price, close=price),
                volume=Quantity(value=Decimal("1")),
                timestamp=datetime(2026, 8, 5, 9, minute, tzinfo=UTC),
            ))

    assert sent == []
    warnings = [r for r in caplog.records if r.name == "tradex_strategy.core.engine"]
    assert len(warnings) == 1 and "lister" in warnings[0].getMessage()
    # Signals recorded on ``.signals`` still place orders, so it must not say none is.
    assert "no order is placed" not in warnings[0].getMessage()
    assert "returned value is ignored" in warnings[0].getMessage()
