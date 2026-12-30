"""Tests for EmaCrossLongStrategy (long-only EMA cross + ATR protective stop)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_analytics.runtime import AnalyticsRuntime
from tradex_domain import (
    OHLC,
    Candle,
    Equity,
    Money,
    OrderSide,
    Position,
    Price,
    Quantity,
    Timeframe,
)
from tradex_domain.enums import ExchangeId
from tradex_domain.strategy import StrategyContext
from tradex_strategy.core.protocols import Strategy
from tradex_strategy.extensions import all_definitions, all_strategies
from tradex_strategy.extensions.strategies.ema_cross_long import (
    EmaCrossLongStrategy,
    ema_cross_long_definition,
    ema_cross_long_strategy,
)

REL = Equity.of(ExchangeId.NSE, "RELIANCE")
T0 = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)


def _bars(closes: list[float]) -> list[Candle]:
    return [
        Candle(
            instrument=REL,
            timeframe=Timeframe.D1,
            ohlc=OHLC(
                open=Price(value=Decimal(str(round(c - 0.5, 2)))),
                high=Price(value=Decimal(str(round(c + 1.5, 2)))),
                low=Price(value=Decimal(str(round(c - 1.5, 2)))),
                close=Price(value=Decimal(str(round(c, 2)))),
            ),
            volume=Quantity(value=Decimal("10000")),
            timestamp=T0 + timedelta(days=i),
        )
        for i, c in enumerate(closes)
    ]


def test_discovered_and_spec_valid() -> None:
    assert isinstance(ema_cross_long_strategy, Strategy)
    assert ema_cross_long_strategy in all_strategies
    assert ema_cross_long_definition in all_definitions
    spec = ema_cross_long_strategy.spec
    assert spec.id == "ema_cross_long"
    assert spec.required_indicators == ("ema", "atr")
    assert spec.warmup_bars == 51


def test_param_validation() -> None:
    with pytest.raises(ValueError, match="fast < slow"):
        EmaCrossLongStrategy("bad", REL, fast=20, slow=20)
    with pytest.raises(ValueError, match="fast < slow"):
        EmaCrossLongStrategy("bad", REL, fast=0, slow=20)
    with pytest.raises(ValueError, match="atr_period"):
        EmaCrossLongStrategy("bad", REL, atr_period=0)
    with pytest.raises(ValueError, match="stop_atr"):
        EmaCrossLongStrategy("bad", REL, stop_atr=0)


def test_long_only_entry_with_atr_bracket_and_reduce_only_exit() -> None:
    closes = (
        [100.0 - 0.5 * i for i in range(25)]
        + [88.0 + 1.5 * i for i in range(25)]
        + [124.0 - 2.0 * i for i in range(25)]
    )
    candles = _bars(closes)
    strat = EmaCrossLongStrategy("t", REL, fast=5, slow=10, atr_period=5, stop_atr=2.5)
    pos: Position | None = None
    emitted = []
    for bar in candles:
        ctx = StrategyContext(position=pos, timestamp=bar.timestamp)
        sig = strat.on_bar(ctx, bar)
        if sig is not None:
            emitted.append((sig, float(bar.ohlc.close.value)))
            if sig.direction is OrderSide.BUY:
                pos = Position(
                    instrument=REL,
                    quantity=Quantity(value=Decimal("10")),
                    avg_price=bar.ohlc.close,
                    realized_pnl=Money(amount=Decimal("0")),
                    unrealized_pnl=Money(amount=Decimal("0")),
                )
            else:
                pos = None

    assert len(emitted) == 2
    buy_sig, buy_close = emitted[0]
    sell_sig, _ = emitted[1]
    assert buy_sig.direction is OrderSide.BUY
    assert buy_sig.reason == "ema_cross_up"
    assert buy_sig.bracket is not None
    assert buy_sig.bracket.trail is None
    assert float(buy_sig.bracket.stop.value) < buy_close
    assert float(buy_sig.bracket.target.value) == pytest.approx(round(buy_close * 5.0, 2))
    assert sell_sig.direction is OrderSide.SELL
    assert sell_sig.reason == "ema_cross_down"
    assert sell_sig.bracket is None
    assert sell_sig.metadata.get("reduce_only") is True


def test_analytics_view_and_pure_fallback_produce_identical_signals() -> None:
    closes = (
        [100.0 - 0.4 * i for i in range(30)]
        + [88.0 + 1.2 * i for i in range(40)]
        + [135.0 - 1.5 * i for i in range(40)]
        + [76.0 + 1.8 * i for i in range(30)]
    )
    candles = _bars(closes)

    direct = EmaCrossLongStrategy("direct", REL, fast=20, slow=50, atr_period=14, stop_atr=2.5)
    via_view = EmaCrossLongStrategy("view", REL, fast=20, slow=50, atr_period=14, stop_atr=2.5)
    rt = AnalyticsRuntime()

    direct_sigs = []
    view_sigs = []
    for bar in candles:
        s1 = direct.on_bar(StrategyContext(timestamp=bar.timestamp), bar)
        if s1 is not None:
            direct_sigs.append(s1)
        rt.ingest(bar)
        s2 = via_view.on_bar(
            StrategyContext(
                timestamp=bar.timestamp,
                analytics=rt.view(REL.instrument_id, Timeframe.D1),
            ),
            bar,
        )
        if s2 is not None:
            view_sigs.append(s2)

    assert len(direct_sigs) > 0
    assert [
        (
            s.direction,
            s.reason,
            s.timestamp,
            float(s.bracket.stop.value),
            float(s.bracket.target.value),
        )
        for s in direct_sigs
    ] == [
        (
            s.direction,
            s.reason,
            s.timestamp,
            float(s.bracket.stop.value),
            float(s.bracket.target.value),
        )
        for s in view_sigs
    ]
