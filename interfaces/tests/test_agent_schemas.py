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
