"""The momentum rules (bull flag, flat top, relative volume), on hand-made 5-minute bars."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from tradex_application.backtest_runs import BacktestTape
from tradex_domain import OHLC, Candle, Equity, Timeframe
from tradex_domain.value_objects import Price, Quantity
from tradex_replay.backtest import BacktestEngine
from tradex_strategy.extensions.strategies.momentum_flag import (
    MomentumFlagStrategy,
    bull_flag,
    entry_levels,
    flat_top,
    relative_volume,
)


def _bar(opened: float, close: float, high: float | None = None, low: float | None = None):
    return {
        "open": opened,
        "close": close,
        "high": max(opened, close) + 0.1 if high is None else high,
        "low": min(opened, close) - 0.1 if low is None else low,
    }


# A 2% surge in three green bars, two small red bars, then a green bar over their highs.
FLAG = [
    _bar(100.0, 100.8),
    _bar(100.8, 101.5),
    _bar(101.5, 102.0, high=102.2),
    _bar(102.0, 101.7, high=102.1, low=101.6),
    _bar(101.7, 101.5, high=101.8, low=101.4),
    _bar(101.5, 102.0, high=102.1, low=101.45),
]


def test_bull_flag_stops_under_the_pullback():
    assert bull_flag(FLAG) == pytest.approx(101.4)


def test_no_flag_without_a_pullback_or_while_the_pullback_is_still_running():
    assert bull_flag(FLAG[:3]) is None  # the surge itself: nothing has pulled back
    assert bull_flag(FLAG[:5]) is None  # last bar is red: no new high yet


def test_no_flag_when_the_surge_is_too_small_or_the_pullback_too_deep():
    small = [_bar(100.0, 100.2), _bar(100.2, 100.4), *FLAG[3:]]
    assert bull_flag(small) is None
    deep = [*FLAG[:3], _bar(102.0, 100.6), _bar(100.6, 101.2, high=102.15)]
    assert bull_flag(deep) is None  # gave back more than half the surge


def test_flat_top_breaks_out_over_three_equal_highs():
    bars = [
        _bar(100.0, 100.6, high=101.0, low=99.9),
        _bar(100.6, 100.7, high=101.0, low=100.3),
        _bar(100.7, 100.8, high=101.02, low=100.5),
        _bar(100.8, 101.3, high=101.4, low=100.7),
    ]
    assert flat_top(bars) == pytest.approx(99.9)
    assert flat_top([*bars[:3], _bar(100.8, 100.9, high=101.0)]) is None  # did not close above
    earlier_high = _bar(101.0, 100.2, high=101.6, low=100.0)
    assert flat_top([earlier_high, *bars]) is None  # the day's high is above the base


def test_levels_are_two_to_one_and_a_wide_stop_is_refused():
    stop, target = entry_levels(FLAG)
    assert stop == pytest.approx(101.4)
    assert target == pytest.approx(102.0 + 2 * (102.0 - 101.4))
    wide = [*FLAG[:5], _bar(101.5, 104.0, high=104.1, low=101.45)]  # 2.5% from the stop
    assert entry_levels(wide) is None


def test_relative_volume_compares_with_the_same_point_of_earlier_days():
    earlier = [[100.0, 200.0, 300.0], [300.0, 400.0]]  # cumulative, per 5-minute bar
    assert relative_volume([500.0, 900.0], earlier) == pytest.approx(3.0)  # 900 against 300
    # only one earlier day reaches the third bar
    assert relative_volume([10.0, 20.0, 600.0], earlier) == pytest.approx(2.0)
    assert relative_volume([50.0], []) is None  # nothing to compare with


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


def _fills(first: str, then: dict | None = None, volume: int = 3000) -> list[tuple]:
    """Fills of a day whose flag starts at the 5-minute bar opening at *first*.

    The day before is flat at 1,000 shares a minute; today trades *volume* a
    minute. *then* is the bar after the breakout; every other bar is flat.
    """
    tape = [_minute(_EARLIER + timedelta(minutes=i), 100, 100, 100, 100, 1000) for i in range(375)]
    start = datetime.combine(_DAY.date(), datetime.strptime(first, "%H:%M").time())
    script = {start + timedelta(minutes=5 * i): bar for i, bar in enumerate([*FLAG, then]) if bar}
    price = 100.0
    for i in range(75):
        opened = _DAY + timedelta(minutes=5 * i)
        # Uneven highs, or the flat stretch would itself be a flat top.
        bar = script.get(opened) or _bar(price, price, high=price + 0.3 * (i % 2), low=price)
        o, c = bar["open"], bar["close"]
        tape.append(_minute(opened, o, bar["high"], bar["low"], o, volume))
        tape += [_minute(opened + timedelta(minutes=m), o, o, o, o, volume) for m in (1, 2, 3)]
        tape.append(_minute(opened + timedelta(minutes=4), o, max(o, c), min(o, c), c, volume))
        price = c
    result = BacktestEngine(initial_capital=1_000_000, max_order_value=Decimal(1_000_000)).run(
        MomentumFlagStrategy("mf", _INSTRUMENT), BacktestTape(tape, warmup_count=375)
    )
    return [
        (f.timestamp.strftime("%H:%M"), f.side.value, float(f.price.value))
        for f in result.fill_records
    ]


def test_buys_the_breakout_and_sells_at_twice_the_risk():
    up = _bar(102.0, 103.4, high=103.5, low=102.0)
    # Stop 101.4, so the target is 102 + 2 x 0.6; the bar's first minute reaches it.
    assert _fills("09:50", up) == [("10:20", "BUY", 102.0), ("10:20", "SELL", 103.2)]


def test_sells_when_a_bar_closes_red():
    red = _bar(102.0, 101.7, high=102.0, low=101.6)  # above the stop
    assert _fills("09:50", red) == [("10:20", "BUY", 102.0), ("10:25", "SELL", 101.7)]


def test_holds_through_flat_bars_until_the_end_of_the_day():
    assert _fills("09:50") == [("10:20", "BUY", 102.0), ("15:15", "SELL", 102.0)]


def test_no_trade_on_ordinary_volume_or_after_the_entry_window():
    assert _fills("09:50", volume=1000) == []
    assert _fills("11:00") == []  # the breakout bar closes at 11:29
