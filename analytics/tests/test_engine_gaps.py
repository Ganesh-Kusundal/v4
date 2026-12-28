"""Gap tests for AnalyticsEngine — warmup trimming."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_analytics.engine import AnalyticsEngine
from tradex_analytics.registry import IndicatorRegistry, IndicatorSpec
from tradex_domain import (
    OHLC,
    Candle,
    HistoricalSeries,
    Price,
    Quantity,
    Timeframe,
)
from tradex_domain.instruments import Equity


def _eq() -> Equity:
    return Equity.of("NSE", "TEST")


def _candle(close: float, ts: datetime) -> Candle:
    return Candle(
        instrument=_eq(),
        timeframe=Timeframe.D1,
        ohlc=OHLC(
            open=Price(value=Decimal(str(close - 1))),
            high=Price(value=Decimal(str(close + 1))),
            low=Price(value=Decimal(str(close - 1))),
            close=Price(value=Decimal(str(close))),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts,
    )


def _series(closes: list[float]) -> HistoricalSeries:
    base = datetime(2026, 1, 1, tzinfo=UTC)
    candles = [_candle(c, base + timedelta(days=i)) for i, c in enumerate(closes)]
    return HistoricalSeries(
        instrument=_eq(),
        timeframe=Timeframe.D1,
        candles=candles,
        start=base,
        end=base + timedelta(days=len(closes) - 1),
    )


def test_warmup_bars_exceeding_candle_count_trims() -> None:
    """When warmup_bars > candle count, output is trimmed to candle count."""
    engine = AnalyticsEngine(warmup_bars=50)
    series = _series([100.0, 101.0, 102.0, 103.0, 104.0])
    result = engine.indicator(series, "sma", period=3)
    assert len(result.candles) <= len(series.candles)


def _stub_registry(raw_values: list[float | None]) -> IndicatorRegistry:
    """A registry holding one zero-param indicator that emits *raw_values*."""

    def _compute(candles: list, **_: Any) -> dict[str, list]:
        return {"value": list(raw_values)}

    registry = IndicatorRegistry()
    registry.register(
        "gap_stub",
        IndicatorSpec(
            id="gap_stub",
            name="Gap Stub",
            category="test",
            placement="pane",
            params=(),
            plots=(("value", "line", "Stub"),),
            fn=_compute,
        ),
    )
    return registry


def test_warmup_padding_preserves_interior_nones() -> None:
    """A mid-series None must not shift later values onto the next candle."""
    # Raw indicator values: [None]*5 (warmup) + [1.0, None, 3.0].
    registry = _stub_registry([None, None, None, None, None, 1.0, None, 3.0])
    engine = AnalyticsEngine(warmup_bars=5, registry=registry)
    series = _series([100.0] * 8)
    values = engine.indicator_values(series, "gap_stub")
    assert values[5] == 1.0  # first post-warmup value sits on candle 5
    assert values[6] is None  # interior None stays put (was compacted before)
    assert values[7] == 3.0  # unchanged position — was shifted to 6 before
    assert len(values) == len(series.candles)
