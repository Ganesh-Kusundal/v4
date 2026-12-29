"""The Arrow append path stores exactly what the full merge stores."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import pyarrow.parquet as pq
import pytest
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    ConflictingObservationError,
    ParquetStorage,
)


def _bars(symbols, minutes, *, close=100.0, provisional=True):
    return pd.DataFrame(
        [
            {
                "timestamp": datetime(2026, 12, 16, 10, minute), "symbol": symbol,
                "exchange": "NSE", "timeframe": "1m", "kind": "equity",
                "open": close, "high": close, "low": close, "close": close,
                "volume": 10, "provisional": provisional, "source": "live",
            }
            for symbol in symbols
            for minute in minutes
        ]
    )


def _stored(root, symbol):
    path = root / "ohlcv" / f"symbol={symbol}" / "year=2026" / "month=12" / "data.parquet"
    return pq.ParquetFile(str(path)).read()


def _run(root, *, append: bool, monkeypatch):
    taken = []
    real = ParquetStorage._merge_append

    def spy(self, *args, **kwargs):
        outcome = real(self, *args, **kwargs) if append else None
        taken.append(outcome is not None and outcome.table is not None)
        return outcome

    monkeypatch.setattr(ParquetStorage, "_merge_append", spy)
    store = ParquetStorage(root)
    symbols = [f"S{i:02d}" for i in range(20)]  # enough to use the thread pool
    store.upsert(_bars(symbols, range(0, 5)), conflict=CONFLICT_REJECT)
    # New minutes, with one row repeated inside the batch.
    batch = pd.concat([_bars(symbols, (5, 6)), _bars(symbols[:1], (6,))])
    written = store.upsert(batch, conflict=CONFLICT_REJECT)
    assert all(taken) if append else not any(taken)
    return written, store.last_ingest_report, {s: _stored(root, s) for s in symbols}


def test_append_path_stores_what_the_full_merge_stores(tmp_path, monkeypatch):
    fast = _run(tmp_path / "fast", append=True, monkeypatch=monkeypatch)
    slow = _run(tmp_path / "slow", append=False, monkeypatch=monkeypatch)

    assert fast[0] == slow[0] == 40
    assert fast[1] == slow[1]
    for symbol, table in fast[2].items():
        assert table.schema.equals(slow[2][symbol].schema, check_metadata=False)
        assert table.equals(slow[2][symbol]), symbol


def test_a_stored_minute_still_goes_through_the_full_merge(tmp_path):
    store = ParquetStorage(tmp_path)
    store.upsert(_bars(["AAA"], (0, 1), provisional=False), conflict=CONFLICT_REJECT)

    with pytest.raises(ConflictingObservationError):
        store.upsert(
            _bars(["AAA"], (1, 2), close=200.0, provisional=False),
            conflict=CONFLICT_REJECT,
        )

    assert list(_stored(tmp_path, "AAA")["close"].to_pylist()) == [100.0, 100.0]
