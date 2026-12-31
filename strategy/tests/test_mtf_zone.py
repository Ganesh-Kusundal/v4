"""The multi-timeframe rules: 1-hour gaps as zones, a 5-minute bounce in one as the entry."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_application.backtest_runs import BacktestTape
from tradex_domain import OHLC, Candle, Equity, Timeframe
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine
from tradex_strategy.extensions.strategies.mtf_zone import (
    MtfZoneStrategy,
    fair_value_gaps,
    resistances,
    zone_entry,
)


def _bar(opened: float, close: float, high: float | None = None, low: float | None = None):
    return {
        "open": opened,
        "close": close,
        "high": max(opened, close) if high is None else high,
        "low": min(opened, close) if low is None else low,
    }


# Hour 2 runs away from hour 1; hour 3 never comes back to hour 1's high.
GAP = [_bar(100.0, 100.0), _bar(100.0, 101.2), _bar(101.2, 101.2, low=101.0)]


def test_a_gap_is_the_space_between_the_first_bars_high_and_the_thirds_low():
    assert fair_value_gaps(GAP) == [(100.0, 101.0)]
    assert fair_value_gaps(GAP[:2]) == []
    overlap = [*GAP[:2], _bar(101.2, 101.2, low=99.9)]
    assert fair_value_gaps(overlap) == []


def test_a_gap_is_gone_once_a_later_hour_trades_through_it():
    assert fair_value_gaps([*GAP, _bar(101.2, 101.1, low=100.4)]) == [(100.0, 101.0)]  # dipped in
    assert fair_value_gaps([*GAP, _bar(101.2, 100.2, low=99.8)]) == []  # traded through


def test_resistance_is_an_hourly_high_with_lower_highs_on_both_sides():
    hours = [_bar(100, 100.5), _bar(100.5, 101, high=102.0), _bar(101, 100.8), _bar(100.8, 101.5)]
    assert resistances(hours) == [102.0]


QUIET = [_bar(101.5, 101.5)] * 4
BOUNCE = _bar(101.5, 101.7, low=100.95)  # dips into the 100-101 zone and closes green
VOLUMES = [1000.0, 1000.0, 1000.0, 1000.0, 3000.0]


def test_a_green_bounce_in_a_zone_on_volume_is_an_entry_with_a_tight_stop():
    stop, target = zone_entry([*QUIET, BOUNCE], VOLUMES, [(100.0, 101.0)], [])
    assert stop == pytest.approx(100.95)
    assert target == pytest.approx(101.7 + 2 * (101.7 - 100.95))


def test_no_entry_outside_a_zone_without_volume_or_on_a_red_bar():
    zones = [(100.0, 101.0)]
    above = _bar(101.5, 101.7, low=101.3)
    assert zone_entry([*QUIET, above], VOLUMES, zones, []) is None  # never reached the zone
    assert zone_entry([*QUIET, BOUNCE], [1000.0] * 5, zones, []) is None  # ordinary volume
    red = _bar(101.5, 101.2, low=100.95)
    assert zone_entry([*QUIET, red], VOLUMES, zones, []) is None
    through = _bar(101.5, 101.7, low=99.5)  # fell out of the zone: the stop would be 2% away
    assert zone_entry([*QUIET, through], VOLUMES, zones, []) is None


def test_a_buy_straight_into_resistance_is_skipped():
    bars = [*QUIET, BOUNCE]
    assert zone_entry(bars, VOLUMES, [(100.0, 101.0)], [102.0]) is None  # 0.3 above, risk 0.75
    assert zone_entry(bars, VOLUMES, [(100.0, 101.0)], [103.0, 101.0]) is not None


# -- the strategy, minute by minute ---------------------------------------------

_INSTRUMENT = Equity.of("NSE", "RELIANCE")
_EARLIER, _DAY = datetime(2026, 9, 23, 9, 15), datetime(2026, 9, 24, 9, 15)


def _minute(stamp: datetime, o: float, h: float, low: float, c: float, volume: int) -> Candle:
    prices = [Price(value=Decimal(str(p))) for p in (o, h, low, c)]
    return Candle(
        instrument=_INSTRUMENT,
        timeframe=Timeframe.M1,
        ohlc=OHLC(*prices),
        volume=Quantity(value=Decimal(volume)),
        timestamp=stamp,
    )


def _fills(bounce_at: str, then: dict | None = None, volume: int = 3000) -> list[tuple]:
    """Fills of a day that bounces in yesterday's 100-101 gap at the bar opening at *bounce_at*.

    Yesterday: an hour at 100, an hour up to 101.2, then 101.2 with one dip to 101.
    Today is flat at 101.5 on 1,000 shares a minute, except the bounce bar, on
    *volume*, and *then*, the bar after it.
    """
    tape = []
    for i in range(375):
        price = 100.0 if i < 60 else 100.0 + 1.2 * (i - 59) / 60 if i < 120 else 101.2
        low = 101.0 if i == 130 else price
        tape.append(_minute(_EARLIER + timedelta(minutes=i), price, price, low, price, 1000))
    start = datetime.combine(_DAY.date(), datetime.strptime(bounce_at, "%H:%M").time())
    script = {start: (BOUNCE, volume)}
    if then:
        script[start + timedelta(minutes=5)] = (then, 1000)
    price = 101.5
    for i in range(75):
        opened = _DAY + timedelta(minutes=5 * i)
        bar, shares = script.get(opened, (_bar(price, price), 1000))
        o, c = bar["open"], bar["close"]
        tape.append(_minute(opened, o, max(o, bar["high"]), bar["low"], o, shares))
        tape += [_minute(opened + timedelta(minutes=m), o, o, o, o, shares) for m in (1, 2, 3)]
        tape.append(_minute(opened + timedelta(minutes=4), o, max(o, c), min(o, c), c, shares))
        price = c
    result = BacktestEngine(initial_capital=1_000_000, max_order_value=Decimal(1_000_000)).run(
        MtfZoneStrategy("mtf", _INSTRUMENT), BacktestTape(tape, warmup_count=375)
    )
    return [
        (f.timestamp.strftime("%H:%M"), f.side.value, float(f.price.value))
        for f in result.fill_records
    ]


def test_buys_the_bounce_and_sells_at_twice_the_risk():
    up = _bar(101.7, 103.4)
    # Stop 100.95, so the target is 101.7 + 2 x 0.75; the bar's first minute reaches it.
    assert _fills("10:30", up) == [("10:35", "BUY", 101.7), ("10:35", "SELL", 103.2)]


def test_a_red_bar_does_not_close_the_trade():
    red = _bar(101.7, 101.4)  # above the stop
    assert _fills("10:30", red) == [("10:35", "BUY", 101.7), ("15:15", "SELL", 101.4)]


def test_no_trade_on_ordinary_volume_or_after_the_entry_window():
    assert _fills("10:30", volume=1000) == []
    assert _fills("14:30") == []  # the bounce bar closes at 14:34
