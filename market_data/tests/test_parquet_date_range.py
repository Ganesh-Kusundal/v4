"""``date_range`` reads only the extreme partitions, with read() semantics.

The old implementation called ``read()`` over the symbol's entire history, so
the gap detector paid a full-history decode per symbol just for min/max.
The replacement walks partitions inward from both ends and stops at the
first partition carrying a row that survives the same filters ``read()``
applies (timeframe equality + the session mask) — so the returned bounds,
the empty-symbol ``None``, and corrupt-partition quarantine all match.

The complexity half counts ``_read_partition`` calls: over a four-month
store a plain ``date_range`` may touch at most the first and last partitions.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from tradex_market_data.parquet_storage import ParquetStorage


def _rows(symbol: str, stamps: list[str], timeframe: str = "1m") -> list[dict]:
    return [
        {
            "symbol": symbol, "exchange": "NSE", "kind": "equity",
            "timeframe": timeframe, "timestamp": ts,
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 1000,
        }
        for ts in stamps
    ]


def _store(tmp_path: Path, rows_by_month: dict[str, list[dict]]) -> ParquetStorage:
    store = ParquetStorage(tmp_path)
    for rows in rows_by_month.values():
        if rows:
            store.upsert(pd.DataFrame(rows))
    return store


# 2026-01-01 is a Thursday; every stamp below is a weekday session bar.
JAN = ["2026-01-01 09:15:00", "2026-01-01 15:29:00", "2026-01-02 09:15:00"]
FEB = ["2026-02-02 09:15:00", "2026-02-02 15:29:00"]
MAR = ["2026-03-02 09:15:00", "2026-03-03 15:29:00"]
APR = ["2026-04-01 09:15:00", "2026-04-02 15:29:00"]


def test_date_range_spans_extreme_months(tmp_path: Path) -> None:
    store = _store(tmp_path, {
        "jan": _rows("RELIANCE", JAN), "feb": _rows("RELIANCE", FEB),
        "mar": _rows("RELIANCE", MAR), "apr": _rows("RELIANCE", APR),
    })
    assert store.date_range("RELIANCE") == (
        pd.Timestamp("2026-01-01 09:15:00"), pd.Timestamp("2026-04-02 15:29:00")
    )


def test_date_range_unknown_and_empty_symbol_is_none(tmp_path: Path) -> None:
    store = _store(tmp_path, {"jan": _rows("RELIANCE", JAN)})
    assert store.date_range("TCS") is None


def test_date_range_respects_timeframe_filter(tmp_path: Path) -> None:
    store = _store(tmp_path, {
        "jan": _rows("RELIANCE", JAN),
        "feb": _rows("RELIANCE", FEB, timeframe="5m") + _rows("RELIANCE", ["2026-02-03 09:15:00"]),
        "mar": _rows("RELIANCE", MAR, timeframe="5m"),
    })
    assert store.date_range("RELIANCE", timeframe="5m") == (
        pd.Timestamp("2026-02-02 09:15:00"), pd.Timestamp("2026-03-03 15:29:00")
    )
    assert store.date_range("RELIANCE", timeframe="15m") is None


def test_date_range_reads_only_extreme_partitions(tmp_path: Path) -> None:
    store = _store(tmp_path, {
        "jan": _rows("RELIANCE", JAN), "feb": _rows("RELIANCE", FEB),
        "mar": _rows("RELIANCE", MAR), "apr": _rows("RELIANCE", APR),
    })
    read_dirs: list[Path] = []
    original = store._read_partition

    def counting(partition_dir, filter=None):  # type: ignore[no-untyped-def]
        read_dirs.append(partition_dir)
        return original(partition_dir, filter=filter)

    store._read_partition = counting  # type: ignore[method-assign]
    try:
        result = store.date_range("RELIANCE")
    finally:
        store._read_partition = original  # type: ignore[method-assign]

    assert result == (pd.Timestamp(JAN[0]), pd.Timestamp(APR[-1]))
    touched = {p.name for p in read_dirs}
    assert touched <= {"month=01", "month=04"}, touched
    assert len(read_dirs) <= 2


def test_date_range_skips_and_quarantines_a_corrupt_last_partition(tmp_path: Path) -> None:
    store = _store(tmp_path, {
        "jan": _rows("RELIANCE", JAN), "feb": _rows("RELIANCE", FEB),
    })
    feb_file = (
        tmp_path / "ohlcv" / "symbol=RELIANCE" / "year=2026" / "month=02" / "data.parquet"
    )
    feb_file.write_bytes(b"not parquet at all")

    assert store.date_range("RELIANCE") == (
        pd.Timestamp(JAN[0]), pd.Timestamp(JAN[-1])
    )
    assert not feb_file.exists()  # quarantined, exactly as read() would
    assert list((tmp_path / "quarantine").iterdir())
