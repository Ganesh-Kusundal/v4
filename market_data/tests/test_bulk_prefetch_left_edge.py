"""Bulk prefetch must widen a mid-bucket window to the containing bucket (S4).

``ParquetMarketProvider.history`` resamples the M1 read through the domain
grid, so a non-M1 window whose start is mid-bucket (10:02 on a 5m grid) still
yields the 10:00 bucket label. ``BulkPrefetchMarketProvider.history`` sliced
the resampled frame on the raw window, dropping that left-edge bar — the two
providers disagreed on the first bar of the same query.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
from tradex_domain import Equity, Timeframe
from tradex_market_data.market_provider import (
    BulkPrefetchMarketProvider,
    ParquetMarketProvider,
)
from tradex_market_data.parquet_storage import ParquetStorage

INST = Equity.of("NSE", "RELIANCE")
OPEN = datetime(2026, 7, 15, 9, 15)  # naive IST session open
PREFETCH_END = datetime(2026, 7, 15, 11, 30)


def _store(tmp_path) -> ParquetStorage:
    """A real lake with 150 seeded 1m bars: 09:15 .. 11:24 on 2026-07-15."""
    store = ParquetStorage(tmp_path)
    stamps = [OPEN + timedelta(minutes=i) for i in range(150)]
    frame = pd.DataFrame({
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": stamps,
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000,
    })
    store.upsert(frame)
    return store


def _bulk(store: ParquetStorage) -> BulkPrefetchMarketProvider:
    return BulkPrefetchMarketProvider(["RELIANCE"], OPEN, PREFETCH_END, store=store)


def test_bulk_prefetch_matches_provider_left_edge(tmp_path) -> None:
    """history(5m, 10:02, ...) must start at the 10:00 bar on both providers."""
    store = _store(tmp_path)
    start = datetime(2026, 7, 15, 10, 2)
    end = datetime(2026, 7, 15, 11, 0)

    direct = ParquetMarketProvider(store).history(INST, Timeframe.M5, start, end)
    bulk = _bulk(store).history(INST, Timeframe.M5, start, end)

    assert direct.candles, "direct returned no candles"
    assert bulk.candles, "bulk returned no candles"
    assert bulk.candles[0].timestamp == direct.candles[0].timestamp
    assert direct.candles[0].timestamp.minute == 0
    # The whole label grid agrees, not just the left edge.
    assert [c.timestamp for c in bulk.candles] == [c.timestamp for c in direct.candles]


def test_m1_window_keeps_exact_bounds(tmp_path) -> None:
    """M1 has no bucket to widen to: both providers keep the exact bounds."""
    store = _store(tmp_path)
    start = datetime(2026, 7, 15, 10, 2)
    end = datetime(2026, 7, 15, 10, 30)

    direct = ParquetMarketProvider(store).history(INST, Timeframe.M1, start, end)
    bulk = _bulk(store).history(INST, Timeframe.M1, start, end)

    assert bulk.candles[0].timestamp == direct.candles[0].timestamp == start
