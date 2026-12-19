"""Tests for calendar PnL breakdown and complete ``build_backtest_report()`` payload."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_analytics import build_backtest_report, trade_summary
from tradex_analytics.reports import (
    _to_ist_datetime,
    cagr,
    calendar_pnl_breakdown,
    calmar_ratio,
    drawdown_durations_days,
    max_drawdown_amount,
    recovery_factor,
)
from tradex_domain.timezones import IST_ZONE
from tradex_domain.trades import Trade


def _ist_epoch(year: int, month: int, day: int, hour: int = 15, minute: int = 30) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=IST_ZONE).timestamp())


def _trip(pnl: int, minutes: int = 30) -> Trade:
    t0 = datetime(2026, 1, 1, 10, 0)
    return Trade(
        symbol="X",
        side="LONG",
        quantity=Decimal(1),
        entry_time=t0,
        entry_price=Decimal(100),
        exit_time=t0 + timedelta(minutes=minutes),
        exit_price=Decimal(100 + pnl),
        gross_pnl=Decimal(pnl),
        costs=Decimal(0),
        net_pnl=Decimal(pnl),
        holding_period=timedelta(minutes=minutes),
    )


def test_calendar_pnl_breakdown_identifies_best_year_best_month_worst_month() -> None:
    points = [
        {"time": _ist_epoch(2024, 1, 15), "value": 101_000.0},
        {"time": _ist_epoch(2024, 1, 31), "value": 102_000.0},  # 2024-01: +2000
        {"time": _ist_epoch(2024, 2, 29), "value": 102_500.0},  # 2024-02: +500 (2024: +2500)
        {"time": _ist_epoch(2025, 1, 31), "value": 102_200.0},  # 2025-01: -300 (2025: -300)
    ]

    result = calendar_pnl_breakdown(points, initial_capital=100_000.0)

    assert result == {
        "best_year": {"period": "2024", "pnl": pytest.approx(2500.0)},
        "best_month": {"period": "2024-01", "pnl": pytest.approx(2000.0)},
        "worst_month": {"period": "2025-01", "pnl": pytest.approx(-300.0)},
    }


def test_calendar_pnl_breakdown_uses_ist_calendar_boundaries() -> None:
    # 2024-12-31 18:29:59 UTC == 2024-12-31 23:59:59 IST -> bucket 2024-12
    # 2024-12-31 18:30:00 UTC == 2025-01-01 00:00:00 IST -> bucket 2025-01
    t_dec_ist = int(datetime(2024, 12, 31, 18, 29, 59, tzinfo=UTC).timestamp())
    t_jan_ist = int(datetime(2024, 12, 31, 18, 30, 0, tzinfo=UTC).timestamp())
    points = [
        {"time": t_dec_ist, "value": 100_400.0},  # 2024 / 2024-12: +400
        {"time": t_jan_ist, "value": 101_000.0},  # 2025 / 2025-01: +600
    ]

    result = calendar_pnl_breakdown(points, initial_capital=100_000.0)

    assert result == {
        "best_year": {"period": "2025", "pnl": pytest.approx(600.0)},
        "best_month": {"period": "2025-01", "pnl": pytest.approx(600.0)},
        "worst_month": {"period": "2024-12", "pnl": pytest.approx(400.0)},
    }


def test_calendar_pnl_breakdown_handles_single_day_run() -> None:
    points = [
        {"time": _ist_epoch(2026, 6, 15, 9, 15), "value": 100_200.0},
        {"time": _ist_epoch(2026, 6, 15, 15, 30), "value": 100_500.0},
    ]

    result = calendar_pnl_breakdown(points, initial_capital=100_000.0)

    assert result == {
        "best_year": {"period": "2026", "pnl": pytest.approx(500.0)},
        "best_month": {"period": "2026-06", "pnl": pytest.approx(500.0)},
        "worst_month": {"period": "2026-06", "pnl": pytest.approx(500.0)},
    }


def test_calendar_pnl_breakdown_empty_and_invalid_inputs() -> None:
    empty = {"best_year": None, "best_month": None, "worst_month": None}
    assert calendar_pnl_breakdown([], initial_capital=100_000.0) == empty
    assert (
        calendar_pnl_breakdown(
            [{"time": _ist_epoch(2026, 1, 1), "value": math.nan}],
            initial_capital=100_000.0,
        )
        == empty
    )
    assert (
        calendar_pnl_breakdown(
            [{"time": math.inf, "value": 100_100.0}],
            initial_capital=100_000.0,
        )
        == empty
    )
    assert (
        calendar_pnl_breakdown(
            [{"time": _ist_epoch(2026, 1, 1), "value": 100_100.0}],
            initial_capital=math.nan,
        )
        == empty
    )


def test_calendar_pnl_breakdown_quantizes_fractional_rupees_and_guards_epoch_overflow() -> None:
    points = [{"time": _ist_epoch(2026, 3, 10), "value": 100_100.30}]
    result = calendar_pnl_breakdown(points, initial_capital=100_000.10)
    assert result == {
        "best_year": {"period": "2026", "pnl": 100.2},
        "best_month": {"period": "2026-03", "pnl": 100.2},
        "worst_month": {"period": "2026-03", "pnl": 100.2},
    }
    assert _to_ist_datetime(1e20) is None
    assert calendar_pnl_breakdown(
        [{"time": 1e20, "value": 100_100.0}],
        initial_capital=100_000.0,
    ) == {"best_year": None, "best_month": None, "worst_month": None}


def test_calendar_pnl_breakdown_supports_datetime_and_unsorted_points() -> None:
    points = [
        {"time": datetime(2025, 1, 10, 10, 0, tzinfo=UTC), "value": 101_500.0},
        {"time": datetime(2024, 11, 20, 15, 30), "value": 102_000.0},  # naive IST
    ]

    result = calendar_pnl_breakdown(points, initial_capital=100_000.0)

    assert result == {
        "best_year": {"period": "2024", "pnl": pytest.approx(2000.0)},
        "best_month": {"period": "2024-11", "pnl": pytest.approx(2000.0)},
        "worst_month": {"period": "2025-01", "pnl": pytest.approx(-500.0)},
    }


def test_trade_summary_includes_avg_win_loss_ratio() -> None:
    assert trade_summary([])["avg_win_loss_ratio"] is None
    assert trade_summary([_trip(100), _trip(50)])["avg_win_loss_ratio"] is None
    assert trade_summary([_trip(-100), _trip(-50)])["avg_win_loss_ratio"] is None

    summary = trade_summary([_trip(100), _trip(200), _trip(-50), _trip(-50)])
    # avg_win = 150, avg_loss = -50 -> ratio = 3.0
    assert summary["avg_win_loss_ratio"] == pytest.approx(3.0)


def test_build_backtest_report_emits_all_12_summary_metrics_and_metadata() -> None:
    start = datetime(2025, 12, 20, 15, 30, tzinfo=IST_ZONE)
    # 60 calendar days inclusive: 2025-12-20 .. 2026-02-17 (59 day span for CAGR)
    bar_times = [start + timedelta(days=i) for i in range(60)]
    capital = 100_000.0

    def to_epoch(ts: datetime) -> int:
        return int(ts.timestamp())

    # Construct equity curve with a clear recovered drawdown and trailing gain.
    values = [100_000.0 + i * 100.0 for i in range(60)]
    values[10] = 102_000.0  # peak
    values[15] = 98_000.0  # trough (-4000 from peak)
    values[25] = 102_500.0  # recovered after 15 days
    values[-1] = 110_000.0  # net_profit = +10_000
    equity_points = [
        {"time": to_epoch(t), "value": v} for t, v in zip(bar_times, values, strict=True)
    ]
    closes = [100.0 + i for i in range(60)]

    # Trade 1 (gross +2000, fees 50+50=100 -> net +1900)
    # Trade 2 (gross -1000, fees 40+40=80 -> net -1080)
    # Trade 3 (gross +50, fees 30+30=60 -> net -10; flips from gross win to net loss!)
    fills = [
        {
            "order_id": "o1",
            "instrument": "NSE:TEST",
            "time": bar_times[1],
            "side": "BUY",
            "qty": 10.0,
            "price": 100.0,
            "rejected": False,
            "reason": "enter",
        },
        {
            "order_id": "o2",
            "instrument": "NSE:TEST",
            "time": bar_times[5],
            "side": "SELL",
            "qty": 10.0,
            "price": 300.0,
            "rejected": False,
            "reason": "exit",
        },
        {
            "order_id": "o3",
            "instrument": "NSE:TEST",
            "time": bar_times[10],
            "side": "BUY",
            "qty": 10.0,
            "price": 200.0,
            "rejected": False,
            "reason": "enter",
        },
        {
            "order_id": "o4",
            "instrument": "NSE:TEST",
            "time": bar_times[15],
            "side": "SELL",
            "qty": 10.0,
            "price": 100.0,
            "rejected": False,
            "reason": "exit",
        },
        {
            "order_id": "o5",
            "instrument": "NSE:TEST",
            "time": bar_times[30],
            "side": "BUY",
            "qty": 10.0,
            "price": 100.0,
            "rejected": False,
            "reason": "enter",
        },
        {
            "order_id": "o6",
            "instrument": "NSE:TEST",
            "time": bar_times[35],
            "side": "SELL",
            "qty": 10.0,
            "price": 105.0,
            "rejected": False,
            "reason": "exit",
        },
    ]
    cost_by_order = {
        "o1": 50.0,
        "o2": 50.0,
        "o3": 40.0,
        "o4": 40.0,
        "o5": 30.0,
        "o6": 30.0,
    }
    result = SimpleNamespace(
        fills=fills,
        cost_by_order=cost_by_order,
        total_return=0.10,
        max_drawdown=-4000.0 / 102_000.0,
        sharpe=1.4,
        volatility=0.18,
        sortino=1.9,
        calmar=999.0,  # must be overridden by exact calmar_ratio(cagr_val, max_dd)
        exposure=0.5,
    )

    report = build_backtest_report(
        result,
        equity_points=equity_points,
        bar_times=bar_times,
        closes=closes,
        capital=capital,
        to_epoch=to_epoch,
    )

    metrics = report["metrics"]
    expected_keys = {
        "cagr",
        "max_drawdown",
        "calmar",
        "sharpe",
        "sortino",
        "profit_factor",
        "expectancy",
        "recovery_factor",
        "max_drawdown_amount",
        "win_rate",
        "avg_win_loss_ratio",
        "max_consecutive_losses",
        "avg_drawdown_duration_days",
        "max_drawdown_duration_days",
        "net_profit",
        "total_days",
        "initial_capital",
        "period_start",
        "period_end",
        "num_round_trips",
    }
    assert expected_keys <= metrics.keys()

    # Metadata
    assert metrics["period_start"] == bar_times[0].date().isoformat()
    assert metrics["period_end"] == bar_times[-1].date().isoformat()
    assert metrics["total_days"] == 60
    assert metrics["initial_capital"] == pytest.approx(100_000.0)
    assert metrics["net_profit"] == pytest.approx(10_000.0)
    assert metrics["num_round_trips"] == 3
    assert metrics["sharpe"] == pytest.approx(1.4)
    assert metrics["max_drawdown"] == pytest.approx(-4000.0 / 102_000.0)

    # Exact net-of-fees round-trip rows
    rows = report["round_trips"]
    assert [(r["gross_pnl"], r["costs"], r["net_pnl"]) for r in rows] == [
        (pytest.approx(2000.0), pytest.approx(100.0), pytest.approx(1900.0)),
        (pytest.approx(-1000.0), pytest.approx(80.0), pytest.approx(-1080.0)),
        (pytest.approx(50.0), pytest.approx(60.0), pytest.approx(-10.0)),
    ]
    assert rows[0]["return_pct"] == pytest.approx(1900.0 / 1000.0 * 100)
    assert rows[2]["return_pct"] == pytest.approx(-10.0 / 1000.0 * 100)

    # Net-of-fees summary stats: 1 winner (+1900), 2 losers (-1080, -10 -> avg -545)
    assert metrics["win_rate"] == pytest.approx(1 / 3)
    assert metrics["profit_factor"] == pytest.approx(1900.0 / 1090.0)
    assert metrics["expectancy"] == pytest.approx(810.0 / 3)
    assert metrics["avg_win_loss_ratio"] == pytest.approx(1900.0 / 545.0)
    assert metrics["max_consecutive_losses"] == 2

    # Exact risk & duration metrics
    expected_cagr = cagr(0.10, (bar_times[-1] - bar_times[0]).total_seconds() / 86400)
    expected_dd_amt = max_drawdown_amount(values)
    expected_rf = recovery_factor(10_000.0, values)
    expected_dur = drawdown_durations_days(equity_points)
    assert metrics["cagr"] == pytest.approx(expected_cagr)
    assert metrics["calmar"] == pytest.approx(calmar_ratio(expected_cagr, result.max_drawdown))
    assert metrics["max_drawdown_amount"] == pytest.approx(expected_dd_amt)
    assert metrics["recovery_factor"] == pytest.approx(expected_rf)
    assert metrics["avg_drawdown_duration_days"] == pytest.approx(
        expected_dur["avg_drawdown_duration_days"]
    )
    assert metrics["max_drawdown_duration_days"] == pytest.approx(
        expected_dur["max_drawdown_duration_days"]
    )

    # drawdown_episodes carries duration-in-days fields too
    episodes = report["drawdown_episodes"]
    assert episodes["avg_duration_days"] == pytest.approx(
        expected_dur["avg_drawdown_duration_days"]
    )
    assert episodes["max_duration_days"] == pytest.approx(
        expected_dur["max_drawdown_duration_days"]
    )

    # Calendar breakdown attached at report root
    expected_cal = calendar_pnl_breakdown(equity_points, initial_capital=capital)
    assert report["calendar_summary"] == expected_cal
    assert set(report["calendar_summary"]) == {"best_year", "best_month", "worst_month"}


def test_build_backtest_report_calmar_is_none_for_intraday_short_or_zero_drawdown() -> None:
    def to_epoch(ts: datetime) -> int:
        return int(ts.timestamp())

    # Intraday 60-day span -> cagr None -> calmar None
    times_60 = [datetime(2026, 1, 1, 10, 0, tzinfo=IST_ZONE) + timedelta(days=i) for i in range(60)]
    pts_60 = [
        {"time": to_epoch(t), "value": 100.0 + (i if i != 10 else -5.0)}
        for i, t in enumerate(times_60)
    ]
    res_dd = SimpleNamespace(
        fills=[],
        cost_by_order={},
        total_return=0.2,
        max_drawdown=-0.05,
        sharpe=1.0,
        volatility=0.1,
        sortino=1.2,
        calmar=5.0,
        exposure=0.0,
    )
    intraday_rep = build_backtest_report(
        res_dd,
        equity_points=pts_60,
        bar_times=times_60,
        closes=[100.0] * 60,
        capital=100.0,
        to_epoch=to_epoch,
        intraday=True,
    )
    assert intraday_rep["metrics"]["cagr"] is None
    assert intraday_rep["metrics"]["calmar"] is None

    # < 30 days -> cagr None -> calmar None
    short_rep = build_backtest_report(
        res_dd,
        equity_points=pts_60[:10],
        bar_times=times_60[:10],
        closes=[100.0] * 10,
        capital=100.0,
        to_epoch=to_epoch,
    )
    assert short_rep["metrics"]["cagr"] is None
    assert short_rep["metrics"]["calmar"] is None

    # Zero drawdown over 60 days -> calmar None
    res_flat_dd = SimpleNamespace(**{**res_dd.__dict__, "max_drawdown": 0.0})
    zero_dd_rep = build_backtest_report(
        res_flat_dd,
        equity_points=pts_60,
        bar_times=times_60,
        closes=[100.0] * 60,
        capital=100.0,
        to_epoch=to_epoch,
    )
    assert zero_dd_rep["metrics"]["cagr"] is not None
    assert zero_dd_rep["metrics"]["calmar"] is None


def test_build_backtest_report_empty_series_returns_null_metadata_and_calendar() -> None:
    res = SimpleNamespace(
        fills=[],
        total_return=0.0,
        max_drawdown=0.0,
        sharpe=0.0,
        volatility=0.0,
        sortino=0.0,
        calmar=0.0,
        exposure=0.0,
    )
    report = build_backtest_report(
        res,
        equity_points=[],
        bar_times=[],
        closes=[],
        capital=50_000.0,
        to_epoch=lambda ts: int(ts.timestamp()),
    )
    m = report["metrics"]
    assert m["period_start"] is None
    assert m["period_end"] is None
    assert m["total_days"] == 0
    assert m["initial_capital"] == pytest.approx(50_000.0)
    assert m["calmar"] is None
    assert m["recovery_factor"] is None
    assert m["max_drawdown_amount"] is None
    assert m["avg_drawdown_duration_days"] is None
    assert m["max_drawdown_duration_days"] is None
    assert report["drawdown_episodes"]["avg_duration_days"] is None
    assert report["drawdown_episodes"]["max_duration_days"] is None
    assert report["calendar_summary"] == {
        "best_year": None,
        "best_month": None,
        "worst_month": None,
    }


def test_build_backtest_report_includes_bar_zero_drawdown_from_capital() -> None:
    times = [
        datetime(2026, 1, 1, 15, 30, tzinfo=IST_ZONE),
        datetime(2026, 1, 2, 15, 30, tzinfo=IST_ZONE),
    ]
    points = [
        {"time": int(times[0].timestamp()), "value": 95_000.0},
        {"time": int(times[1].timestamp()), "value": 105_000.0},
    ]
    res = SimpleNamespace(
        fills=[],
        total_return=0.05,
        volatility=0.0,
        sortino=0.0,
        sharpe=0.0,
        exposure=0.0,
    )
    report = build_backtest_report(
        res,
        equity_points=points,
        bar_times=times,
        closes=[100.0, 105.0],
        capital=100_000.0,
        to_epoch=lambda ts: int(ts.timestamp()),
    )
    m = report["metrics"]
    assert m["net_profit"] == pytest.approx(5_000.0)
    assert m["max_drawdown"] == pytest.approx(-0.05)
    assert m["max_drawdown_amount"] == pytest.approx(5_000.0)
    assert m["recovery_factor"] == pytest.approx(1.0)
