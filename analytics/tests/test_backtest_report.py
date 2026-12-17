"""The report helpers added next to ``compute_statistics`` / ``total_return``."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_analytics import (
    days_open_at_close,
    exit_reasons_by_time,
    round_trips_from_fills,
    square_off_end_of_day,
    trade_summary,
)
from tradex_analytics.reports import buy_and_hold, cagr
from tradex_analytics.trade_metrics import average_holding_minutes, max_consecutive_losses
from tradex_domain.trades import Trade

_T0 = datetime(2026, 9, 23, 10, 0)


def _trip(pnl: int, minutes: int = 30) -> Trade:
    return Trade(
        symbol="X", side="LONG", quantity=Decimal(1),
        entry_time=_T0, entry_price=Decimal(100),
        exit_time=_T0 + timedelta(minutes=minutes), exit_price=Decimal(100 + pnl),
        gross_pnl=Decimal(pnl), costs=Decimal(0), net_pnl=Decimal(pnl),
        holding_period=timedelta(minutes=minutes),
    )


def test_max_consecutive_losses() -> None:
    assert max_consecutive_losses([_trip(p) for p in (100, -50, 30, -20, -10)]) == 2
    assert max_consecutive_losses([]) == 0
    assert max_consecutive_losses([_trip(5), _trip(0), _trip(5)]) == 0


def test_average_holding_minutes() -> None:
    assert average_holding_minutes([_trip(1, 10), _trip(1, 50)]) == 30
    assert average_holding_minutes([]) == 0.0


def test_buy_and_hold() -> None:
    assert buy_and_hold([100, 110, 99], 1000) == [1000, 1100, 990]
    assert buy_and_hold([], 1000) == []


def test_cagr() -> None:
    assert cagr(0.10, 365) == pytest.approx(0.10)
    assert cagr(0.10, 10) is None


# ---- trade_summary: the null mapping ------------------------------------------------


def test_trade_summary_values() -> None:
    s = trade_summary([_trip(p) for p in (100, -50, 30, -20, -10)])
    assert s["num_round_trips"] == 5
    assert s["win_rate"] == 0.4
    assert s["profit_factor"] == pytest.approx(130 / 80)
    assert s["expectancy"] == pytest.approx(10.0)
    assert s["avg_win"] == 65
    assert s["avg_loss"] == pytest.approx(-80 / 3, abs=0.01)
    assert s["largest_win"] == 100
    assert s["largest_loss"] == -50
    assert s["avg_holding_minutes"] == 30
    assert s["max_consecutive_losses"] == 2


def test_trade_summary_without_trades_is_all_none() -> None:
    s = trade_summary([])
    assert s["num_round_trips"] == 0
    assert all(v is None for k, v in s.items() if k != "num_round_trips")


def test_trade_summary_without_a_loss() -> None:
    s = trade_summary([_trip(10), _trip(5)])
    assert s["win_rate"] == 1.0
    assert s["profit_factor"] is None
    assert s["avg_loss"] is None and s["largest_loss"] is None
    assert s["max_consecutive_losses"] == 0
    assert s["avg_win"] == 7.5 and s["largest_win"] == 10


def test_trade_summary_without_a_win() -> None:
    s = trade_summary([_trip(-10), _trip(-5)])
    assert s["win_rate"] == 0.0
    assert s["profit_factor"] == 0.0
    assert s["avg_win"] is None and s["largest_win"] is None
    assert s["max_consecutive_losses"] == 2


def test_buy_and_hold_without_a_usable_first_close() -> None:
    assert buy_and_hold([0, 5, 6], 1000) == []


# ---- fills: exit reasons and day-end positions --------------------------------------


def _fill(minute: int, side: str, qty: int, *, kind=None, reason="", rejected=False, day=23):
    return {
        "time": datetime(2026, 9, day, 10, 0) + timedelta(minutes=minute),
        "instrument": "NSE:X", "side": side, "qty": float(qty), "price": 100.0,
        "rejected": rejected, "reason": reason, "exit_kind": kind,
    }


def _reason_of_each_trip(fills):
    reasons = exit_reasons_by_time(fills)
    return [reasons.get(t.exit_time, "missing") for t in round_trips_from_fills(fills)]


def test_exit_reason_of_a_stop_a_target_and_a_signal() -> None:
    fills = [
        _fill(0, "BUY", 10, reason="enter"), _fill(5, "SELL", 10, kind="stop"),
        _fill(10, "BUY", 10, reason="enter"), _fill(15, "SELL", 10, kind="target"),
        _fill(20, "BUY", 10, reason="enter"), _fill(25, "SELL", 10, reason="sma_cross_down"),
        _fill(30, "BUY", 10, reason="enter"), _fill(35, "SELL", 10),
    ]
    assert _reason_of_each_trip(fills) == ["stop", "target", "sma_cross_down", None]


def test_exit_reason_of_a_short_trip() -> None:
    fills = [_fill(0, "SELL", 10, reason="enter"), _fill(5, "BUY", 10, reason="square_off")]
    assert _reason_of_each_trip(fills) == ["square_off"]


def test_exit_reason_of_a_partial_exit_is_the_closing_fill() -> None:
    fills = [
        _fill(0, "BUY", 10, reason="enter"),
        _fill(5, "SELL", 4, kind="target"),
        _fill(10, "SELL", 6, reason="square_off"),
    ]
    assert _reason_of_each_trip(fills) == ["square_off"]


def test_exit_reason_of_a_reversal_is_the_fill_that_reversed() -> None:
    fills = [
        _fill(0, "BUY", 10, reason="enter"),
        _fill(5, "SELL", 15, reason="flip"),  # closes 10, opens 5 short
        _fill(10, "BUY", 5, kind="stop"),
    ]
    assert _reason_of_each_trip(fills) == ["flip", "stop"]


def test_a_rejected_fill_is_not_an_exit() -> None:
    fills = [
        _fill(0, "BUY", 10, reason="enter"),
        _fill(2, "SELL", 10, reason="refused", rejected=True),
        _fill(5, "SELL", 10, reason="real_exit"),
    ]
    assert _reason_of_each_trip(fills) == ["real_exit"]


_BARS = [datetime(2026, 9, d, 15, 25) - timedelta(minutes=m) for d in (23, 24) for m in (10, 5, 0)]


def test_days_open_at_close_counts_an_overnight_position() -> None:
    # Day 23 flat at the close; bought 15:20 on day 24 and never sold.
    fills = [_fill(0, "BUY", 10), _fill(60, "SELL", 10), _fill(5 * 60 + 20, "BUY", 10, day=24)]
    assert days_open_at_close(fills, _BARS) == 1


def test_days_open_at_close_counts_each_day_the_position_rides() -> None:
    fills = [_fill(0, "BUY", 10)]  # long from day 23, never closed
    assert days_open_at_close(fills, _BARS) == 2


def test_days_open_at_close_is_zero_when_flat_and_ignores_rejects() -> None:
    fills = [
        _fill(0, "BUY", 10), _fill(60, "SELL", 10),
        _fill(70, "BUY", 10, rejected=True),
    ]
    assert days_open_at_close(fills, _BARS) == 0


def test_days_open_at_close_includes_a_fill_on_the_last_bar() -> None:
    fills = [{**_fill(0, "BUY", 10), "time": datetime(2026, 9, 23, 15, 25)}]
    assert days_open_at_close(fills, _BARS) == 2


def test_days_open_at_close_reads_aware_fill_times_as_ist() -> None:
    from datetime import UTC

    fills = [{**_fill(0, "BUY", 10), "time": datetime(2026, 9, 23, 9, 30, tzinfo=UTC)}]  # 15:00 IST
    assert days_open_at_close(fills, _BARS) == 2

def test_square_off_end_of_day_reports_missing_trigger_bar() -> None:
    from datetime import time

    bars = [datetime(2026, 9, 23, 14, 0)]
    fills = [{**_fill(0, "BUY", 10), "time": datetime(2026, 9, 23, 13, 55)}]
    status = square_off_end_of_day(fills, bars, time(14, 55))
    assert status == {
        "open_at_day_end": 1,
        "square_off_unfilled": 0,
        "square_off_missing_bar": 1,
        "square_off_reason": "missing_trigger_bar",
    }


def test_square_off_end_of_day_reports_unfilled_trigger_bar() -> None:
    from datetime import time

    bars = [datetime(2026, 9, 23, 14, 55), datetime(2026, 9, 23, 15, 0)]
    fills = [{**_fill(0, "BUY", 10), "time": datetime(2026, 9, 23, 13, 55)}]
    status = square_off_end_of_day(fills, bars, time(14, 55))
    assert status["open_at_day_end"] == 1
    assert status["square_off_unfilled"] == 1
    assert status["square_off_missing_bar"] == 0
    assert status["square_off_reason"] == "square_off_unfilled"


def test_square_off_end_of_day_is_clean_when_fill_closes_on_the_last_bar() -> None:
    from datetime import time

    bars = [datetime(2026, 9, 23, 14, 55), datetime(2026, 9, 23, 15, 0)]
    fills = [
        {**_fill(0, "BUY", 10), "time": datetime(2026, 9, 23, 13, 55)},
        {**_fill(0, "SELL", 10), "time": datetime(2026, 9, 23, 15, 0)},
    ]
    status = square_off_end_of_day(fills, bars, time(14, 55))
    assert status == {
        "open_at_day_end": 0,
        "square_off_unfilled": 0,
        "square_off_missing_bar": 0,
        "square_off_reason": None,
    }
