"""W3B T9: a calendar-declared special session is a session (no weekday-only rule)."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pandas as pd
import tradex_domain.market_calendar as cal
from datetime import datetime

from tradex_market_data.gap_detector import _session_grid
from tradex_market_data.parquet_storage import ParquetStorage

SATURDAY = date(2026, 11, 14)  # a Saturday


def _rows(stamps: list[str]) -> pd.DataFrame:
    return pd.DataFrame([
        {"symbol": "RELIANCE", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
         "timestamp": ts, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
         "volume": 10} for ts in stamps])


def test_special_session_survives_write_and_read(tmp_path: Path, monkeypatch) -> None:
    stamps = ["2026-11-14 09:15:00", "2026-11-14 09:16:00", "2026-11-15 09:15:00"]
    # control: with no special session the Saturday and the Sunday are phantoms
    plain = ParquetStorage(tmp_path / "plain")
    plain.upsert(_rows(stamps))
    assert plain.read(symbols=["RELIANCE"]).empty

    monkeypatch.setitem(cal.SPECIAL_SESSIONS, SATURDAY, (time(9, 15), time(12, 0)))
    store = ParquetStorage(tmp_path / "special")
    store.upsert(_rows(stamps))
    got = store.read(symbols=["RELIANCE"])
    assert [str(t) for t in got["timestamp"]] == stamps[:2]  # Sunday still dropped


def test_gap_grid_includes_a_special_session(monkeypatch) -> None:
    args = (datetime(2026, 11, 14, 9, 0), datetime(2026, 11, 14, 9, 30), "1min", frozenset())
    assert len(_session_grid(*args)) == 0
    monkeypatch.setitem(cal.SPECIAL_SESSIONS, SATURDAY, (time(9, 15), time(12, 0)))
    assert len(_session_grid(*args)) == 16  # 09:15..09:30 inclusive
