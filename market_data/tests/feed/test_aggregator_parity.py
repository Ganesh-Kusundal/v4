"""W3B T5: the streaming aggregator and the three batch resamplers agree on one tape.

Oracle: a hand loop over the 09:15-anchored 5-minute grid, written here with no
call into any of the four implementations.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from decimal import Decimal

import duckdb
import pandas as pd
from duck_analytics.resample import resample_sql
from tradex_domain import Candle, Equity, Timeframe
from tradex_domain.market import HistoricalSeries
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.aggregator import BarAggregator, RevisedBar
from tradex_market_data.market_provider import BulkPrefetchMarketProvider

INST = Equity.of("NSE", "RELIANCE")
OPEN = datetime(2026, 7, 15, 9, 15)
N = 60  # 12 five-minute bars


def _tape() -> list[tuple[datetime, float, float, float, float, int]]:
    rng = random.Random(7)
    px, rows = 100.0, []
    for i in range(N):
        o = round(px, 2)
        hi = round(o + rng.uniform(0.1, 1.0), 2)
        lo = round(o - rng.uniform(0.1, 1.0), 2)
        c = round(rng.uniform(lo, hi), 2)
        rows.append((OPEN + timedelta(minutes=i), o, hi, lo, c, rng.randint(10, 500)))
        px = c
    return rows


def _oracle(rows):
    out = {}
    for i in range(0, N, 5):
        chunk = rows[i:i + 5]
        out[chunk[0][0]] = (chunk[0][1], max(r[2] for r in chunk),
                            min(r[3] for r in chunk), chunk[-1][4],
                            sum(r[5] for r in chunk))
    return out


def _streaming(rows):
    frames = []
    agg = BarAggregator(str(INST.instrument_id), Timeframe.M5,
                        on_frame=lambda f: frames.append(f))
    for ts, o, hi, lo, c, v in rows:
        # four prints per minute that reproduce the minute's OHLC; volume on the last
        for k, px in enumerate((o, hi, lo, c)):
            agg.on_quote(ts + timedelta(seconds=15 * k), Decimal(str(px)),
                         Decimal(v) if k == 3 else Decimal(0))
    agg.flush()
    closed = [f for f in frames if not isinstance(f, RevisedBar) and f.closed]
    from zoneinfo import ZoneInfo
    return {datetime.fromtimestamp(f.time, ZoneInfo("Asia/Kolkata")).replace(tzinfo=None):
            (f.open, f.high, f.low, f.close, f.volume) for f in closed}


def _domain(rows):
    candles = [Candle(instrument=INST, timeframe=Timeframe.M1,
                      ohlc=_ohlc(o, hi, lo, c), volume=Quantity(value=Decimal(v)),
                      timestamp=ts) for ts, o, hi, lo, c, v in rows]
    series = HistoricalSeries(instrument=INST, timeframe=Timeframe.M1, candles=candles,
                              start=rows[0][0], end=rows[-1][0])
    return {c.timestamp: (float(c.ohlc.open.value), float(c.ohlc.high.value),
                          float(c.ohlc.low.value), float(c.ohlc.close.value),
                          float(c.volume.value))
            for c in series.resample(Timeframe.M5).candles}


def _ohlc(o, hi, lo, c):
    from tradex_domain.market import OHLC
    return OHLC(open=Price(value=Decimal(str(o))), high=Price(value=Decimal(str(hi))),
                low=Price(value=Decimal(str(lo))), close=Price(value=Decimal(str(c))))


def _frame(rows):
    return pd.DataFrame(
        [(("RELIANCE"), ts, o, hi, lo, c, float(v)) for ts, o, hi, lo, c, v in rows],
        columns=["symbol", "timestamp", "open", "high", "low", "close", "volume"])


def _provider(rows):
    frame = _frame(rows)

    class _Store:
        def read(self, symbols, start, end):
            return frame

    p = BulkPrefetchMarketProvider(["RELIANCE"], rows[0][0], rows[-1][0], store=_Store())
    out = p._resampled_frame(Timeframe.M5)["RELIANCE"]
    return {r.timestamp.to_pydatetime(): (r.open, r.high, r.low, r.close, r.volume)
            for r in out.itertuples()}


def _duck(rows):
    con = duckdb.connect()
    df = _frame(rows)
    con.register("raw", df)
    con.execute("CREATE VIEW ohlcv AS SELECT *, CAST(timestamp AS TIMESTAMP) AS ts FROM raw")
    sql = resample_sql("5m", "2026-07-15 09:00", "2026-07-15 16:00")
    return {r[1]: tuple(float(x) for x in r[2:7]) for r in con.execute(sql).fetchall()}


def _close(a, b):
    return all(abs(float(x) - float(y)) < 1e-9 for x, y in zip(a, b, strict=True))


def test_four_batch_aggregators_agree() -> None:
    rows = _tape()
    expected = _oracle(rows)
    assert len(expected) == 12
    impls = {"streaming": _streaming, "domain": _domain,
             "provider": _provider, "duckdb": _duck}
    for name, fn in impls.items():
        got = fn(rows)
        assert set(got) == set(expected), name
        for k, v in expected.items():
            assert _close(got[k], v), (name, k, got[k], v)
