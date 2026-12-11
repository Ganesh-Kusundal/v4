"""W3B T5 / R10: any monotone tick stream aggregates to the per-minute fold of its ticks."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st
from tradex_domain import Timeframe
from tradex_market_data.aggregator import BarAggregator, RevisedBar

OPEN = datetime(2026, 7, 15, 9, 15)
_tick = st.tuples(st.integers(0, 14), st.integers(1, 20_000), st.integers(0, 50))


@settings(max_examples=60, deadline=None)
@given(st.lists(_tick, min_size=1, max_size=60))
def test_streaming_bars_equal_the_per_minute_fold_of_the_ticks(raw) -> None:
    # monotone stamps: cumulative gaps in seconds
    ticks, t = [], 0
    for gap, px, vol in raw:
        t += gap
        ticks.append((OPEN + timedelta(seconds=t), px / 100, vol))
    frames: list = []
    agg = BarAggregator("NSE:X", Timeframe.M1, on_frame=frames.append)
    for ts, px, vol in ticks:
        agg.on_quote(ts, Decimal(str(px)), Decimal(vol))
    agg.flush()
    got = {}
    for f in frames:
        if not isinstance(f, RevisedBar) and f.closed:
            ts = datetime.fromtimestamp(f.time, ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
            got[ts] = (f.open, f.high, f.low, f.close, f.volume)
    want: dict = {}
    for ts, px, vol in ticks:
        key = ts.replace(second=0)
        o, h, lo, _c, v = want.get(key, (px, px, px, px, 0))
        want[key] = (o, max(h, px), min(lo, px), px, v + vol)
    assert set(got) == set(want)
    for k, w in want.items():
        assert all(abs(a - b) < 1e-9 for a, b in zip(got[k], w, strict=True)), (k, got[k], w)
