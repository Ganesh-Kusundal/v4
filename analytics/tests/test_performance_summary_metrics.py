"""Unit tests for Task 2 performance summary metrics in ``tradex_analytics.reports``."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from tradex_analytics.reports import (
    cagr,
    calmar_ratio,
    drawdown_durations_days,
    max_drawdown_amount,
    recovery_factor,
)
from tradex_domain.enums import OrderSide, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import Signal
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine


def test_calmar_uses_cagr_over_abs_max_drawdown_and_none_when_undefined() -> None:
    assert calmar_ratio(0.2648, -0.0821) == pytest.approx(0.2648 / 0.0821, rel=1e-4)
    assert calmar_ratio(0.2648, 0.0821) == pytest.approx(0.2648 / 0.0821, rel=1e-4)
    assert calmar_ratio(0.0, -0.0821) == pytest.approx(0.0)
    assert calmar_ratio(None, -0.0821) is None
    assert calmar_ratio(0.20, 0.0) is None
    assert calmar_ratio(math.inf, -0.1) is None
    assert calmar_ratio(math.nan, -0.1) is None
    assert calmar_ratio(0.20, math.inf) is None
    assert calmar_ratio(0.20, math.nan) is None


def test_recovery_factor_net_profit_over_rupee_max_drawdown() -> None:
    # Curve peaks at 200, drops to 150 (max_dd_amt=50), ends at 300 (net_profit=200 from 100).
    assert max_drawdown_amount([100, 200, 150, 300]) == pytest.approx(50.0)
    assert recovery_factor(200.0, [100, 200, 150, 300]) == pytest.approx(4.0)
    assert recovery_factor(50.0, [100, 120, 150]) is None  # zero drawdown
    assert max_drawdown_amount([]) == 0.0
    assert max_drawdown_amount([100]) == 0.0
    assert recovery_factor(50.0, []) is None
    assert recovery_factor(
        Decimal("-25"), [Decimal("100"), Decimal("200"), Decimal("150")]
    ) == pytest.approx(-0.5)
    assert recovery_factor(math.inf, [100, 200, 150]) is None


def test_drawdown_durations_days_distinguishes_recovered_vs_open_episodes() -> None:
    # Episode 1: peak day 0 -> trough day 10 -> recovery day 30 (30 days recovered).
    # Episode 2: peak day 40 -> still open at day 100 (60 days unrecovered).
    day_sec = 86400
    points = [
        {"time": 0 * day_sec, "value": 100.0},
        {"time": 10 * day_sec, "value": 80.0},
        {"time": 30 * day_sec, "value": 105.0},
        {"time": 40 * day_sec, "value": 120.0},
        {"time": 70 * day_sec, "value": 90.0},
        {"time": 100 * day_sec, "value": 110.0},
    ]
    res = drawdown_durations_days(points)
    assert res["avg_drawdown_duration_days"] == pytest.approx(30.0)
    assert res["max_drawdown_duration_days"] == pytest.approx(60.0)


def test_drawdown_durations_days_supports_datetime_and_multiple_recovered() -> None:
    base = datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    # Episode 1: day 0 -> day 10 (10 days recovered)
    # Episode 2: day 10 -> day 40 (30 days recovered)
    # Episode 3: day 45 -> day 105 (60 days open)
    points = [
        {"time": base + timedelta(days=0), "value": 100.0},
        {"time": base + timedelta(days=5), "value": 90.0},
        {"time": base + timedelta(days=10), "value": 110.0},
        {"time": base + timedelta(days=20), "value": 95.0},
        {"time": base + timedelta(days=40), "value": 110.0},
        {"time": base + timedelta(days=45), "value": 130.0},
        {"time": base + timedelta(days=105), "value": 100.0},
    ]
    res = drawdown_durations_days(points)
    assert res["avg_drawdown_duration_days"] == pytest.approx(20.0)
    assert res["max_drawdown_duration_days"] == pytest.approx(60.0)


def test_drawdown_durations_days_edge_cases() -> None:
    none_result = {
        "avg_drawdown_duration_days": None,
        "max_drawdown_duration_days": None,
    }
    assert drawdown_durations_days([]) == none_result
    assert drawdown_durations_days([{"time": 0, "value": 100.0}]) == none_result
    assert drawdown_durations_days(
        [{"time": 0, "value": 100.0}, {"time": 86400, "value": 0.0}]
    ) == none_result
    assert drawdown_durations_days(
        [{"time": 0, "value": 100.0}, {"time": 86400, "value": -10.0}]
    ) == none_result
    assert drawdown_durations_days(
        [{"time": 0, "value": 100.0}, {"time": 86400, "value": math.nan}]
    ) == none_result
    assert drawdown_durations_days(
        [{"time": 0, "value": 100.0}, {"time": math.inf, "value": 110.0}]
    ) == none_result
    # Monotonic increase: no episodes
    assert drawdown_durations_days([
        {"time": 0, "value": 100.0},
        {"time": 86400, "value": 110.0},
        {"time": 2 * 86400, "value": 120.0},
    ]) == none_result
    # Open episode only: avg is None, max is duration
    res = drawdown_durations_days([
        {"time": 0, "value": 100.0},
        {"time": 10 * 86400, "value": 80.0},
    ])
    assert res["avg_drawdown_duration_days"] is None
    assert res["max_drawdown_duration_days"] == pytest.approx(10.0)


class _OneBuyHold:
    strategy_id = "buy-and-hold-test"
    version = "1.0.0"

    def __init__(self, inst: Equity) -> None:
        self._inst = inst
        self._sent = False
        self.signals: list[Signal] = []

    def on_start(self, context: object) -> None:
        return None

    def on_stop(self) -> None:
        return None

    def on_quote(self, context: object, quote: object) -> None:
        return None

    def on_depth(self, context: object, depth: object) -> None:
        return None

    def on_fill(self, context: object, fill: object) -> None:
        return None

    def on_event(self, event: object) -> None:
        return None

    def on_bar(self, context: object, bar: Candle) -> None:
        if self._sent:
            return None
        self._sent = True
        self.signals.append(
            Signal(
                instrument=self._inst,
                direction=OrderSide.BUY,
                strength=1.0,
                reason="entry",
                quantity=Quantity(Decimal("10")),
                metadata={},
                timestamp=bar.timestamp,
            )
        )
        return None


def _daily_candles(
    prices: list[float], *, start: datetime | None = None
) -> tuple[Equity, list[Candle]]:
    inst = Equity.of("NSE", "TEST")
    t0 = start or datetime(2026, 1, 1, 9, 15, tzinfo=UTC)
    candles = []
    for i, price in enumerate(prices):
        p = Price(Decimal(str(price)))
        candles.append(
            Candle(
                instrument=inst,
                timeframe=Timeframe.D1,
                ohlc=OHLC(open=p, high=p, low=p, close=p),
                volume=Quantity(Decimal("1000")),
                timestamp=t0 + timedelta(days=i),
            )
        )
    return inst, candles


def test_backtest_result_calmar_is_zero_under_30_days_and_cagr_over_dd_over_30_days() -> None:
    # Under 30 days with a real drawdown -> CAGR is None -> BacktestResult.calmar == 0.0
    inst_short, short_candles = _daily_candles([100, 100, 90, 110, 115])
    short_result = BacktestEngine().run(_OneBuyHold(inst_short), short_candles)
    assert short_result.max_drawdown < 0
    assert short_result.calmar == 0.0

    # 60 calendar days with a drawdown -> BacktestResult.calmar == cagr / abs(max_dd)
    prices = [100.0, 100.0, 90.0] + [100.0 + i * 0.5 for i in range(58)]
    inst_long, long_candles = _daily_candles(prices)
    long_result = BacktestEngine().run(_OneBuyHold(inst_long), long_candles)
    days = (long_candles[-1].timestamp - long_candles[0].timestamp).total_seconds() / 86400.0
    expected_cagr = cagr(long_result.total_return, days)
    assert expected_cagr is not None
    assert long_result.max_drawdown < 0
    assert long_result.calmar == pytest.approx(expected_cagr / abs(long_result.max_drawdown))
