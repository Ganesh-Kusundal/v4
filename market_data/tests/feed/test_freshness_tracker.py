"""FreshnessTracker ownership (infrastructure refactor): tick timestamps,
staleness, switch eligibility and market-session gating live in one
component with its own clock/calendar seams — LiveHub delegates to it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from tradex_domain.instruments import Equity, Index, Option
from tradex_domain.market_calendar import IST
from tradex_market_data.feed.freshness import FreshnessTracker


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def equity(symbol: str = "RELIANCE") -> Equity:
    return Equity.of("NSE", symbol)


def index(symbol: str = "NIFTY") -> Index:
    return Index.of("IDX", symbol)


def option(strike: float = 25000, right: str = "CE", expiry: date | None = None) -> Option:
    return Option.of("NFO", "NIFTY", expiry or date.today() + timedelta(days=7), strike, right)

def _tracker(clock, wall):
    return FreshnessTracker(
        clock, stale_after_seconds=30.0, wall_clock=lambda: wall[0]
    )


def test_record_tick_sets_freshness_and_real_tick():
    clock = FakeClock(1000.0)
    wall = [datetime(2026, 12, 10, 11, 0, tzinfo=IST)]
    tracker = _tracker(clock, wall)
    tracker.record_tick("NSE:RELIANCE")
    assert tracker.last_tick["NSE:RELIANCE"] == 1000.0
    assert tracker.last_real_tick["NSE:RELIANCE"] == 1000.0
    assert tracker.switch_eligible({"NSE:RELIANCE"}) is True


def test_baseline_reset_does_not_create_real_ticks():
    clock = FakeClock(1000.0)
    wall = [datetime(2026, 12, 10, 11, 0, tzinfo=IST)]
    tracker = _tracker(clock, wall)
    tracker.reset_baseline({"NSE:RELIANCE"}, now=1000.0)
    clock.advance(31)
    assert tracker.stale_instruments(clock(), {"NSE:RELIANCE"}) == ["NSE:RELIANCE"]
    # Baseline freshness expires, but no real tick ever happened: ineligible.
    assert tracker.switch_eligible({"NSE:RELIANCE"}) is False


def test_stale_computation_and_prune():
    clock = FakeClock(1000.0)
    wall = [datetime(2026, 12, 10, 11, 0, tzinfo=IST)]
    tracker = _tracker(clock, wall)
    tracker.record_tick("NSE:RELIANCE")
    clock.advance(10)
    tracker.record_tick("IDX:NIFTY")
    clock.advance(25)  # RELIANCE age 35 > 30 stale; NIFTY age 25 fresh
    assert tracker.stale_instruments(clock(), {"NSE:RELIANCE", "IDX:NIFTY"}) == [
        "NSE:RELIANCE"
    ]
    tracker.prune({"IDX:NIFTY"})
    assert "NSE:RELIANCE" not in tracker.last_tick
    assert "NSE:RELIANCE" not in tracker.last_real_tick


def test_market_open_gating_nse_and_mcx():
    clock = FakeClock(1000.0)
    wall = [datetime(2026, 12, 10, 2, 0, tzinfo=IST)]  # 02:00 IST: both closed
    tracker = _tracker(clock, wall)
    assert tracker.any_market_open([equity()]) is False
    assert tracker.any_market_open([option()]) is False
    wall[0] = datetime(2026, 12, 10, 11, 0, tzinfo=IST)  # NSE open
    assert tracker.any_market_open([equity()]) is True
    assert tracker.any_market_open([index()]) is True
    wall[0] = datetime(2026, 12, 10, 16, 0, tzinfo=IST)  # NSE closed, MCX open
    assert tracker.any_market_open([equity()]) is False
