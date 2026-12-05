"""Agent argument validation: window semantics and bounds.

The window is what the tool actually reads, so these pin the boundary rather
than the parser: a date-only ``end`` must reach the day's last bar, an inverted
window must be refused before any I/O, and a history limit must be a real bound.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from tradex_interfaces.agent.schemas import (
    validate_backtest_args,
    validate_market_history_args,
    validate_window,
)


def _history(**overrides):
    args = {"symbol": "RELIANCE", "start": "2026-10-01", "end": "2026-10-01"}
    args.update(overrides)
    return validate_market_history_args(args)


def test_a_date_only_end_includes_that_sessions_last_bar():
    assert _history()["end"] == datetime(2026, 10, 1, 23, 59, 59, 999999)


def test_a_date_only_start_is_the_open_of_that_day():
    assert _history()["start"] == datetime(2026, 10, 1)


def test_an_explicit_end_datetime_is_left_alone():
    assert _history(end="2026-10-01T12:00:00")["end"] == datetime(2026, 10, 1, 12, 0)


def test_a_zulu_suffix_is_accepted():
    assert _history(end="2026-10-01T12:00:00Z")["end"] == datetime.fromisoformat(
        "2026-10-01T12:00:00+00:00"
    )


def test_an_inverted_window_is_refused():
    with pytest.raises(ValueError, match="start is after end"):
        _history(start="2026-10-10", end="2026-10-01")


def test_a_mixed_tz_window_is_ordered_by_instant_not_wall_clock():
    # 09:00+05:30 is 03:30Z, which is before 04:00Z: a valid window, even
    # though the stripped wall clocks (09:00 > 04:00) look inverted.
    validate_window(
        datetime.fromisoformat("2026-10-01T09:00:00+05:30"),
        datetime.fromisoformat("2026-10-01T04:00:00+00:00"),
    )


def test_a_mixed_tz_inverted_window_is_refused_by_instant():
    # 04:00Z is 09:30+05:30, which is after 09:00+05:30: inverted, even
    # though the stripped wall clocks (04:00 < 09:00) look ordered.
    with pytest.raises(ValueError, match="start is after end"):
        validate_window(
            datetime.fromisoformat("2026-10-01T04:00:00+00:00"),
            datetime.fromisoformat("2026-10-01T09:00:00+05:30"),
        )


def test_the_backtest_window_is_checked_too():
    with pytest.raises(ValueError, match="start is after end"):
        validate_backtest_args(
            {
                "strategy": "sma_cross",
                "symbol": "RELIANCE",
                "start": "2026-10-10",
                "end": "2026-10-01",
            }
        )


def test_a_limit_must_be_a_positive_int_within_the_cap():
    assert _history(limit=500)["limit"] == 500
    with pytest.raises(ValueError, match="limit"):
        _history(limit=0)
    with pytest.raises(ValueError, match="limit"):
        _history(limit=5001)
    with pytest.raises(ValueError, match="limit"):
        _history(limit=True)


def test_the_default_limit_is_the_advertised_one():
    from tradex_interfaces.agent.schemas import DEFAULT_HISTORY_LIMIT

    assert _history()["limit"] == DEFAULT_HISTORY_LIMIT
