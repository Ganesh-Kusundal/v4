"""BarRollup emits the bars the lake reader builds, on the bucket's last minute."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.timezones import IST_ZONE
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.window_loader import _qualified_candles
from tradex_runtime.bar_rollup import BarRollup

DAY = datetime(2026, 12, 14)
RELIANCE = Equity.of("NSE", "RELIANCE")
TCS = Equity.of("NSE", "TCS")


def _at(hh: int, mm: int, *, utc: bool) -> datetime:
    wall = DAY.replace(hour=hh, minute=mm)
    return wall.replace(tzinfo=IST_ZONE).astimezone(UTC) if utc else wall


def _bar(hh, mm, n=0, *, inst=RELIANCE, utc=False) -> Candle:
    p = lambda v: Price(value=Decimal(str(v)))  # noqa: E731
    return Candle(
        instrument=inst,
        timeframe=Timeframe.M1,
        ohlc=OHLC(open=p(100 + n), high=p(105 + n), low=p(95 - n), close=p(101 + n)),
        volume=Quantity(value=Decimal(10 + n)),
        timestamp=_at(hh, mm, utc=utc),
    )


def _minutes(start_h, start_m, count, **kw):
    t = DAY.replace(hour=start_h, minute=start_m)
    return [_bar((t + timedelta(minutes=i)).hour, (t + timedelta(minutes=i)).minute, i, **kw)
            for i in range(count)]


class _Inner:
    strategy_id = "inner-id"

    def __init__(self):
        self.bars, self.fills = [], []

    def on_bar(self, context, candle):
        self.bars.append(candle)
        return "SIGNAL"

    def on_fill(self, fill):
        self.fills.append(fill)


def _run(bars, tf=Timeframe.M5):
    inner = _Inner()
    roll = BarRollup(inner, tf)
    return inner, [roll.on_bar(None, b) for b in bars]


@pytest.mark.parametrize("utc", [False, True])
@pytest.mark.parametrize("tf,width", [(Timeframe.M5, 5), (Timeframe.M15, 15)])
def test_rolled_bar_equals_the_lake_readers_bar(tf, width, utc):
    bars = _minutes(9, 15, 60, utc=utc)
    reference = _qualified_candles(
        RELIANCE, tf,
        [SimpleNamespace(interval_start=b.timestamp, payload=b) for b in bars],
        _at(10, 30, utc=utc), closed_only=False,
    )
    inner, _ = _run(bars, tf)
    assert len(reference) == 60 // width
    assert inner.bars == list(reference)


def test_bucket_is_emitted_on_its_last_minute():
    _, out = _run(_minutes(9, 15, 5))
    assert out == [None, None, None, None, "SIGNAL"]


def test_bucket_with_a_missing_minute_is_dropped():
    bars = [b for b in _minutes(9, 15, 10) if (b.timestamp.hour, b.timestamp.minute) != (9, 17)]
    inner, _ = _run(bars)
    assert [c.timestamp for c in inner.bars] == [DAY.replace(hour=9, minute=20)]


def test_first_bar_mid_bucket_is_dropped():
    inner, _ = _run(_minutes(9, 17, 8))
    assert [c.timestamp for c in inner.bars] == [DAY.replace(hour=9, minute=20)]


def test_last_bucket_before_square_off():
    inner, _ = _run(_minutes(14, 55, 5))
    assert [c.timestamp for c in inner.bars] == [DAY.replace(hour=14, minute=55)]


def test_two_instruments_do_not_mix():
    a, b = _minutes(9, 15, 5), _minutes(9, 15, 5, inst=TCS)
    b.pop(2)
    inner, _ = _run([x for pair in zip(a, b) for x in pair] + a[len(b):])
    assert [c.instrument for c in inner.bars] == [RELIANCE]


def test_other_hooks_are_forwarded():
    inner = _Inner()
    roll = BarRollup(inner, Timeframe.M5)
    roll.on_fill("f")
    assert inner.fills == ["f"] and roll.strategy_id == "inner-id"
