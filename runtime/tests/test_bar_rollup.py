"""BarRollup emits the bars the lake reader builds, on the bucket's last minute."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_analytics.runtime import AnalyticsRuntime
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle
from tradex_domain.strategy import StrategyContext
from tradex_domain.timezones import IST_ZONE
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.window_loader import _qualified_candles
from tradex_replay.backtest import BacktestEngine
from tradex_runtime.bar_rollup import BarRollup
from tradex_strategy.core.square_off import SquareOff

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
    return inner, [roll.on_bar(StrategyContext(), b) for b in bars]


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


def test_on_quote_is_answered_and_not_forwarded():
    class _NoQuote(_Inner):
        def on_quote(self, context, quote):
            raise AssertionError("a rule set sees complete bars only")

    assert BarRollup(_NoQuote(), Timeframe.M5).on_quote(StrategyContext(), "q") is None
    assert BarRollup(_Inner(), Timeframe.M5).on_quote(StrategyContext(), "q") is None


@pytest.mark.parametrize(("tf", "width"), [(Timeframe.M5, 5), (Timeframe.M1, 1)])
def test_a_redelivered_complete_bucket_is_not_emitted_twice(tf, width):
    first = _minutes(9, 15, width)
    inner, _ = _run(first + first + _minutes(9, 15 + width, width), tf)
    assert [c.timestamp for c in inner.bars] == [
        DAY.replace(hour=9, minute=15), DAY.replace(hour=9, minute=15 + width)
    ]


def test_stale_bucket_bar_does_not_evict_the_current_bucket():
    bars = _minutes(9, 15, 8)  # 09:15..09:22
    late = _bar(9, 16, 1)  # a late 09:16 bar after 09:20+ arrived
    inner, _ = _run(bars[:6] + [late] + bars[6:], Timeframe.M5)
    assert [c.timestamp for c in inner.bars] == [DAY.replace(hour=9, minute=15)]
    inner, _ = _run(_minutes(9, 15, 3) + _minutes(9, 20, 2) + [late] + _minutes(9, 22, 3))
    assert [c.timestamp for c in inner.bars] == [DAY.replace(hour=9, minute=20)]


def test_m1_passes_through_as_naive_ist():
    utc_bar = _bar(9, 45, utc=True)
    assert utc_bar.timestamp.tzinfo is not None
    inner, _ = _run([utc_bar], Timeframe.M1)
    (got,) = inner.bars
    assert got.timestamp == DAY.replace(hour=9, minute=45) and got.timestamp.tzinfo is None
    assert got.ohlc == utc_bar.ohlc and got.volume == utc_bar.volume


def test_square_off_behind_m1_rollup_triggers_in_ist_not_utc():
    class _Quiet(_Inner):
        def on_bar(self, context, candle):
            return None

    # SquareOff reads only position.instrument and position.quantity.value
    position = SimpleNamespace(instrument=RELIANCE, quantity=Quantity(value=Decimal("1")))
    roll = BarRollup(SquareOff(_Quiet(), time(15, 0), 60), Timeframe.M1)
    ctx = StrategyContext(position=position)
    # 14:58 IST is 09:28Z, 14:59 IST is 09:29Z: a UTC wall clock would never reach 14:59
    assert roll.on_bar(ctx, _bar(14, 58, utc=True)) is None
    assert roll.on_bar(ctx, _bar(14, 59, utc=True)).reason == "square_off"


class _SmaSpy:
    """Records the SMA(3) the strategy would read, with the bar it was read on."""

    strategy_id = "spy"
    version = "1.0.0"
    instruments = [RELIANCE.instrument_id]

    def __init__(self):
        self.seen = []

    def on_bar(self, context, candle):
        values = context.analytics.indicator("sma", period=3)["value"]
        self.seen.append((candle.timestamp, candle.timeframe, values[-1] if len(values) else None,
                          len(values), context.bar_count, context.timestamp))
        return None


def _tape():
    return [_bar(*divmod(9 * 60 + 15 + i, 60), n=(i * 7) % 13 + i // 3) for i in range(60)]


def test_inner_sees_rolled_indicators_and_counts_like_a_backtest_on_rolled_bars():
    tape = _tape()
    rolled = _qualified_candles(
        RELIANCE, Timeframe.M5,
        [SimpleNamespace(interval_start=b.timestamp, payload=b) for b in tape],
        _at(10, 30, utc=False), closed_only=False,
    )
    reference = _SmaSpy()
    BacktestEngine().run(reference, list(rolled))
    assert len(reference.seen) == 12

    # live shape: the engine hands a 1m-timeframe view and its own 1m bar count
    spy, engine_analytics = _SmaSpy(), AnalyticsRuntime()
    roll = BarRollup(spy, Timeframe.M5)
    for k, bar in enumerate(tape, 1):
        engine_analytics.ingest(bar)
        roll.on_bar(
            StrategyContext(
                analytics=engine_analytics.view(bar.instrument.instrument_id, Timeframe.M1),
                bar_count=k, timestamp=bar.timestamp,
            ),
            bar,
        )
    assert spy.seen == reference.seen
