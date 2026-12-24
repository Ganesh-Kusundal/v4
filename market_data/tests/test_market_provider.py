"""``history()`` rolls stored minutes up before building candles (B9)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest
from tradex_domain import Equity, Timeframe
from tradex_market_data.market_provider import ParquetMarketProvider
from tradex_market_data.parquet_storage import ParquetStorage

INST = Equity.of("NSE", "RELIANCE")
#: Wed-Fri, a weekend, then Mon-Wed: two weeks, six sessions.
DAYS = [datetime(2026, 12, d) for d in (2, 3, 4, 7, 8, 9)]
START, END = datetime(2026, 12, 1), datetime(2026, 12, 10)


def _minutes() -> pd.DataFrame:
    rows = []
    for d, day in enumerate(DAYS):
        for m in range(375):
            if d == 1 and m < 2:  # this session starts at 09:17
                continue
            if d == 3 and m == 100:  # one minute missing mid-session
                continue
            # Zig-zag so first/high/low/last all land on different minutes.
            price = 1000 + d * 3 + (m * 37 % 101) * 0.05
            rows.append(
                {
                    "symbol": "RELIANCE",
                    "exchange": "NSE",
                    "kind": "equity",
                    "timeframe": "1m",
                    "timestamp": day + timedelta(hours=9, minutes=15 + m),
                    "open": price,
                    "high": price + 0.05 + (m % 7) * 0.05,
                    "low": price - (m % 5) * 0.05,
                    "close": price + 0.05,
                    "volume": 100 + m,
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture
def provider(tmp_path):
    store = ParquetStorage(tmp_path)
    store.upsert(_minutes())
    return ParquetMarketProvider(store=store)


@pytest.mark.parametrize("tf", [Timeframe.M5, Timeframe.H1, Timeframe.D1, Timeframe.W1])
def test_same_candles_as_resampling_minutes(provider, tf):
    fast = provider.history(INST, tf, START, END)
    slow = provider.history(INST, Timeframe.M1, START, END).resample(tf)
    assert fast.candles == slow.candles
    assert (fast.start, fast.end) == (slow.start, slow.end)


def test_builds_one_candle_per_day_not_per_minute(provider, monkeypatch):
    rows = []
    original = provider._to_candles
    monkeypatch.setattr(
        provider, "_to_candles", lambda i, df: rows.append(len(df)) or original(i, df)
    )
    provider.history(INST, Timeframe.D1, START, END)
    assert rows == [6]


def test_no_stored_bars_keeps_the_requested_window(provider):
    series = provider.history(Equity.of("NSE", "NOSUCH"), Timeframe.D1, START, END)
    assert list(series.candles) == []
    assert (series.start, series.end) == (START, END)


def test_a_renamed_symbol_is_one_series_in_time_order(tmp_path):
    day = DAYS[0]
    store = ParquetStorage(tmp_path)
    rows = _minutes().head(375)
    store.upsert(rows)
    # After a rename one partition holds both names; the old one sorts later.
    (path,) = tmp_path.rglob("*.parquet")
    stored = pd.read_parquet(path)
    morning = stored["timestamp"] < day + timedelta(hours=15, minutes=15)
    stored.loc[morning, "symbol"] = "ICICIPRULI"
    stored.to_parquet(path, index=False)
    provider = ParquetMarketProvider(store=store)

    minutes = provider.history(INST, Timeframe.M1, START, END).candles
    assert [c.timestamp for c in minutes] == list(rows["timestamp"])

    (bar,) = provider.history(INST, Timeframe.D1, START, END).candles
    got = (bar.ohlc.open, bar.ohlc.high, bar.ohlc.low, bar.ohlc.close)
    assert [float(p.value) for p in got] == pytest.approx(
        [rows["open"].iloc[0], rows["high"].max(), rows["low"].min(), rows["close"].iloc[-1]]
    )
    assert bar.volume.value == int(rows["volume"].sum())


@pytest.mark.parametrize("tf", [Timeframe.H1, Timeframe.D1])
def test_a_window_that_starts_inside_a_candle_returns_the_whole_candle(provider, tf):
    inside = DAYS[2] + timedelta(hours=11, minutes=40)
    first = provider.history(INST, tf, inside, END).candles[0]
    whole = provider.history(INST, tf, START, END).candles
    assert first == next(c for c in whole if c.timestamp == first.timestamp)


def test_a_minute_window_starts_where_it_was_asked_to(provider):
    inside = DAYS[2] + timedelta(hours=11, minutes=40)
    first = provider.history(INST, Timeframe.M1, inside, END).candles[0]
    assert first.timestamp.strftime("%H:%M") == "11:40"
