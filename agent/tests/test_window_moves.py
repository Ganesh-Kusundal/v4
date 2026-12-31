"""A move between two times is the last bar at or before each: check it by hand."""

import pytest
from tradex_agent.window_moves import build_window_moves


def _bar(stamp: str, close: float, high: float | None = None, low: float | None = None) -> dict:
    return {
        "timestamp": stamp,
        "open": close,
        "high": high or close,
        "low": low or close,
        "close": close,
        "volume": 10.0,
    }


def test_moves_are_ranked_and_use_the_last_bar_at_or_before_each_time() -> None:
    bars = {
        "UP": [
            _bar("2025-03-03T09:45:00", 50),  # an earlier day is ignored
            _bar("2025-03-04T09:45:00", 100),
            _bar("2025-03-04T12:00:00", 108, high=112, low=99),
            _bar("2025-03-04T15:15:00", 110),
            _bar("2025-03-04T15:20:00", 500),  # after the window
        ],
        # No trade at 09:45 or 15:15: the 09:44 and 15:10 bars stand in, and say so.
        "DOWN": [_bar("2025-03-04T09:44:00", 200), _bar("2025-03-04T15:10:00", 190)],
        "LATE": [_bar("2025-03-04T10:00:00", 10)],
    }

    out = build_window_moves(bars, "09:45", "15:15")

    assert (out["ok"], out["date"]) == (True, "2025-03-04")
    assert [r["symbol"] for r in out["rows"]] == ["UP", "DOWN"]
    up, down = out["rows"]
    assert (up["start_px"], up["end_px"], up["pct_change"]) == (100.0, 110.0, 10.0)
    assert (up["high"], up["low"], up["volume"]) == (112.0, 99.0, 20.0)
    assert (down["pct_change"], down["start_bar"], down["end_bar"]) == (-5.0, "09:44", "15:10")
    assert out["missing"] == [{"symbol": "LATE", "reason": "no bar at or before 09:45"}]


def test_a_bad_window_or_a_day_with_no_bars_is_refused() -> None:
    with pytest.raises(ValueError, match="start_time must be before"):
        build_window_moves({}, "15:15", "09:45")
    with pytest.raises(ValueError, match="invalid end_time"):
        build_window_moves({}, "09:45", "3pm")
    out = build_window_moves(
        {"A": [_bar("2025-03-04T09:45:00", 1)]}, "09:45", "15:15", session_date="2025-03-05"
    )
    assert (out["ok"], out["error"], out["last_session"]) == (
        False,
        "no_session_bars",
        "2025-03-04",
    )
