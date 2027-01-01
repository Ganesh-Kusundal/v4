"""Tests for write-once live minute Parquet layer (``ohlcv_live``) + EOD compaction."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow.parquet as pq
import pytest
from tradex_domain.selector import SelectorSpec
from tradex_market_data.intraday_selector import (
    load_intraday_candidates,
    select_intraday_watchlists,
)
from tradex_market_data.parquet_storage import ParquetStorage


def _bar(
    symbol: str,
    ts: datetime,
    close: float = 100.0,
    volume: int = 500,
    *,
    kind: str = "equity",
    exchange: str = "NSE",
    timeframe: str = "1m",
    provisional: bool | None = None,
    source: str | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "symbol": symbol,
        "exchange": exchange,
        "kind": kind,
        "timeframe": timeframe,
        "timestamp": ts,
        "open": close - 0.5,
        "high": close + 1.0,
        "low": close - 1.0,
        "close": close,
        "volume": volume,
    }
    if provisional is not None:
        row["provisional"] = provisional
    if source is not None:
        row["source"] = source
    return row


def _trading_days(end_day: date, count: int) -> list[date]:
    days: list[date] = []
    cur = end_day
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    return days


def test_append_minute_writes_one_parquet_file_per_minute_for_all_symbols(
    tmp_path: Path,
) -> None:
    from tradex_market_data.live_delta import LiveDeltaStore

    delta = LiveDeltaStore(tmp_path)
    df = pd.DataFrame(
        [
            _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=2500.0, volume=100),
            _bar("TCS", datetime(2026, 3, 27, 9, 20), close=3800.0, volume=200),
            _bar("INFY", datetime(2026, 3, 27, 9, 20), close=1500.0, volume=300),
            _bar("RELIANCE", datetime(2026, 3, 27, 9, 21), close=2505.0, volume=120),
            _bar("TCS", datetime(2026, 3, 27, 9, 21), close=3805.0, volume=220),
        ]
    )

    written = delta.append_minute(df)
    assert written == 5

    files = delta.delta_files()
    assert files == [
        tmp_path / "ohlcv_live" / "date=2026-03-27" / "minute=0920.parquet",
        tmp_path / "ohlcv_live" / "date=2026-03-27" / "minute=0921.parquet",
    ]
    assert delta.uncompacted_days() == [date(2026, 3, 27)]

    # Verify physical symbol column is present in each minute file.
    t920 = pq.read_table(files[0]).to_pandas()
    assert "symbol" in t920.columns
    assert sorted(t920["symbol"]) == ["INFY", "RELIANCE", "TCS"]

    # Re-appending same minute merges and dedupes atomically with latest row winning.
    update = pd.DataFrame(
        [
            _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=2510.0, volume=150),
            _bar("HDFCBANK", datetime(2026, 3, 27, 9, 20), close=1600.0, volume=400),
        ]
    )
    assert delta.append_minute(update) == 2
    assert delta.delta_files() == files  # still exactly 1 file per minute
    merged = delta.read(
        symbols=["RELIANCE", "HDFCBANK"],
        start=datetime(2026, 3, 27, 9, 20),
        end=datetime(2026, 3, 27, 9, 20),
    )
    assert dict(zip(merged["symbol"], merged["close"], strict=True)) == {
        "HDFCBANK": 1600.0,
        "RELIANCE": 2510.0,
    }


def test_parquet_storage_read_unions_and_dedupes_live_delta_bars(
    tmp_path: Path,
) -> None:
    from tradex_market_data.live_delta import LiveDeltaStore

    store = ParquetStorage(tmp_path)
    store.upsert(
        pd.DataFrame(
            [
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 19), close=100.0, volume=10),
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=101.0, volume=20),
            ]
        )
    )
    cold_path = (
        tmp_path
        / "ohlcv"
        / "symbol=RELIANCE"
        / "year=2026"
        / "month=03"
        / "data.parquet"
    )
    cold_mtime_before = cold_path.stat().st_mtime_ns

    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                # Overlaps cold 09:20 -> live/latest row wins
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=105.0, volume=25),
                # Brand-new minute
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 21), close=106.0, volume=30),
                # Post-market phantom bar in delta -> filtered by strip_post_market=True
                _bar("RELIANCE", datetime(2026, 3, 27, 18, 0), close=999.0, volume=1),
                # Different timeframe -> filtered by timeframe="1m"
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 22),
                    close=107.0,
                    volume=35,
                    timeframe="5m",
                ),
                # Symbol that has NO cold partition yet
                _bar("NEWCO", datetime(2026, 3, 27, 9, 21), close=50.0, volume=40),
            ]
        )
    )
    assert cold_path.stat().st_mtime_ns == cold_mtime_before

    df = store.read(
        symbols=["RELIANCE"],
        start=datetime(2026, 3, 27, 9, 15),
        end=datetime(2026, 3, 27, 23, 59),
        timeframe="1m",
        strip_post_market=True,
    )
    assert list(df["timestamp"]) == [
        pd.Timestamp("2026-03-27 09:19:00"),
        pd.Timestamp("2026-03-27 09:20:00"),
        pd.Timestamp("2026-03-27 09:21:00"),
    ]
    assert list(df["close"]) == [100.0, 105.0, 106.0]

    # strip_post_market=False exposes the 18:00 delta row too.
    raw = store.read(
        symbols=["RELIANCE"],
        start=datetime(2026, 3, 27, 9, 15),
        end=datetime(2026, 3, 27, 23, 59),
        timeframe="1m",
        strip_post_market=False,
    )
    assert pd.Timestamp("2026-03-27 18:00:00") in list(raw["timestamp"])

    # Symbol only present in ohlcv_live is still readable.
    newco = store.read(
        symbols=["NEWCO"],
        start=datetime(2026, 3, 27, 9, 15),
        end=datetime(2026, 3, 27, 15, 30),
    )
    assert len(newco) == 1
    assert float(newco.iloc[0]["close"]) == 50.0


def test_intraday_selector_sees_live_delta_bars_without_touching_monthly_parquet(
    tmp_path: Path,
) -> None:
    from tradex_market_data.live_delta import LiveDeltaStore

    end_day = date(2026, 3, 27)
    days = _trading_days(end_day, 20)
    target_day = days[-1]

    store = ParquetStorage(tmp_path)
    # Seed 19 prior trading days in cold monthly parquet for AAA and BBB.
    prior_rows: list[dict[str, object]] = []
    for idx, d in enumerate(days[:-1]):
        for sym, base in (("AAA", 100.0), ("BBB", 200.0)):
            px = base + idx * 0.5
            prior_rows.extend(
                [
                    _bar(sym, datetime.combine(d, time(9, 15)), close=px, volume=500),
                    _bar(sym, datetime.combine(d, time(9, 45)), close=px + 0.5, volume=500),
                    _bar(sym, datetime.combine(d, time(15, 0)), close=px + 1.0, volume=1000),
                ]
            )
    store.upsert(pd.DataFrame(prior_rows))

    cold_aaa = (
        tmp_path / "ohlcv" / "symbol=AAA" / "year=2026" / "month=03" / "data.parquet"
    )
    cold_mtime_before = cold_aaa.stat().st_mtime_ns

    # Write target_day bars ONLY to ohlcv_live (never touching monthly parquet).
    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                _bar(
                    "AAA",
                    datetime.combine(target_day, time(9, 15)),
                    close=112.0,
                    volume=2500,
                    provisional=True,
                    source="upstox",
                ),
                _bar(
                    "AAA",
                    datetime.combine(target_day, time(9, 45)),
                    close=114.0,
                    volume=2500,
                    provisional=True,
                    source="upstox",
                ),
                _bar(
                    "BBB",
                    datetime.combine(target_day, time(9, 15)),
                    close=212.0,
                    volume=5000,
                    provisional=True,
                    source="upstox",
                ),
                _bar(
                    "BBB",
                    datetime.combine(target_day, time(9, 45)),
                    close=218.0,
                    volume=5000,
                    provisional=True,
                    source="upstox",
                ),
            ]
        )
    )

    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=5,
        direction="long",
        min_price=Decimal("50"),
        vol_lookback_days=14,
        above_sma_days=15,
        rel_vol_min=Decimal("1.5"),
    )
    watchlists = select_intraday_watchlists(tmp_path, spec, target_day, target_day)
    assert target_day in watchlists
    assert watchlists[target_day].picks == ("BBB", "AAA")
    assert cold_aaa.stat().st_mtime_ns == cold_mtime_before

    # Symbols filter must not leak BBB from shared minute parquet file.
    filtered = load_intraday_candidates(
        tmp_path, spec, target_day, target_day, symbols=["AAA"]
    )
    assert [c.symbol for c in filtered[target_day]] == ["AAA"]


def test_duckdb_catalog_unions_ohlcv_live_with_year_and_month_columns(
    tmp_path: Path,
) -> None:
    from duck_analytics.catalog import DuckDBCatalog
    from duck_analytics.config import AnalyticsConfig
    from tradex_market_data.live_delta import LiveDeltaStore

    store = ParquetStorage(tmp_path)
    store.upsert(
        pd.DataFrame(
            [
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 19), close=100.0, volume=10),
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=101.0, volume=20),
            ]
        )
    )

    cfg = AnalyticsConfig(base_path=tmp_path / "ohlcv")
    # Baseline fingerprint with no live deltas.
    with DuckDBCatalog(cfg) as cold_cat:
        fp_cold = cold_cat.dataset_fingerprint
        cold_schema = dict(cold_cat.schema_of("ohlcv_raw"))
        assert cold_schema["year"] == "BIGINT"
        assert cold_schema["month"] == "BIGINT"
        assert cold_schema["symbol"] == "VARCHAR"
        assert cold_schema["ts"] == "TIMESTAMP"

    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                # Overlaps cold 09:20 -> live wins
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=111.0, volume=22),
                # New live bar
                _bar("RELIANCE", datetime(2026, 3, 27, 9, 21), close=112.0, volume=33),
                # New symbol in live only
                _bar("INFY", datetime(2026, 3, 27, 9, 21), close=1500.0, volume=44),
            ]
        )
    )

    with DuckDBCatalog(cfg) as cat:
        assert cat.dataset_fingerprint != fp_cold
        schema = dict(cat.schema_of("ohlcv_raw"))
        assert schema["year"] == "BIGINT"
        assert schema["month"] == "BIGINT"
        assert schema["symbol"] == "VARCHAR"
        assert schema["ts"] == "TIMESTAMP"

        rows = cat.connection.execute(
            "SELECT symbol, year, month, ts, close, volume "
            "FROM ohlcv_raw "
            "ORDER BY symbol, ts"
        ).fetchall()
        assert rows == [
            ("INFY", 2026, 3, datetime(2026, 3, 27, 9, 21), 1500.0, 44),
            ("RELIANCE", 2026, 3, datetime(2026, 3, 27, 9, 19), 100.0, 10),
            ("RELIANCE", 2026, 3, datetime(2026, 3, 27, 9, 20), 111.0, 22),
            ("RELIANCE", 2026, 3, datetime(2026, 3, 27, 9, 21), 112.0, 33),
        ]

    # Scoped catalog must not leak INFY from live delta.
    scoped_cfg = AnalyticsConfig(base_path=tmp_path / "ohlcv", symbols=("RELIANCE",))
    with DuckDBCatalog(scoped_cfg) as scoped:
        assert scoped.list_symbols() == ["RELIANCE"]


def test_compact_day_moves_rows_to_monthly_parquet_and_clears_delta_dir(
    tmp_path: Path,
) -> None:
    from tradex_market_data.live_delta import LiveDeltaStore

    store = ParquetStorage(tmp_path)
    store.upsert(
        pd.DataFrame(
            [
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 19),
                    close=100.0,
                    volume=10,
                    provisional=False,
                    source="upstox",
                ),
            ]
        )
    )

    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                # Provisional live bar for minute already authoritative in cold -> cold stands
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 19),
                    close=999.0,
                    volume=999,
                    provisional=True,
                    source="upstox",
                ),
                # New live minutes (deliberately passed out of timestamp order)
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 21),
                    close=102.0,
                    volume=30,
                    provisional=True,
                    source="upstox",
                ),
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 20),
                    close=101.0,
                    volume=20,
                    provisional=True,
                    source="upstox",
                ),
                # Another day stays untouched
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 30, 9, 15),
                    close=110.0,
                    volume=50,
                    provisional=True,
                    source="upstox",
                ),
            ]
        )
    )

    moved = delta.compact_day(store, date(2026, 3, 27))
    assert moved == 2
    assert not (tmp_path / "ohlcv_live" / "date=2026-03-27").exists()
    assert delta.uncompacted_days() == [date(2026, 3, 30)]

    # Verify rows are physically inside the cold monthly parquet (not via live delta).
    cold_path = (
        tmp_path
        / "ohlcv"
        / "symbol=RELIANCE"
        / "year=2026"
        / "month=03"
        / "data.parquet"
    )
    with duckdb.connect(":memory:") as con:
        rows = con.execute(
            "SELECT timestamp, close, volume FROM read_parquet(?) ORDER BY timestamp",
            [str(cold_path)],
        ).fetchall()
    assert rows == [
        (datetime(2026, 3, 27, 9, 19), 100.0, 10),
        (datetime(2026, 3, 27, 9, 20), 101.0, 20),
        (datetime(2026, 3, 27, 9, 21), 102.0, 30),
    ]
    assert pytest.approx(moved) == 2


def test_live_delta_does_not_import_duckdb() -> None:
    import ast
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "tradex_market_data" / "live_delta.py"
    tree = ast.parse(src.read_text(encoding="utf-8"), filename=str(src))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] != "duckdb"
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module and node.module.split(".")[0] == "duckdb")


def test_compact_day_holds_lake_lock_across_cold_check_and_upsert(
    tmp_path: Path, monkeypatch
) -> None:
    from contextlib import contextmanager
    import tradex_market_data.live_delta as live_delta_mod
    from tradex_market_data.live_delta import LiveDeltaStore

    events: list[str] = []

    @contextmanager
    def recording_lock(root):
        events.append("lock_enter")
        try:
            yield
        finally:
            events.append("lock_exit")

    monkeypatch.setattr(live_delta_mod, "lake_lock", recording_lock)

    store = ParquetStorage(tmp_path)
    real_read_cold = store._read_cold
    real_upsert = store.upsert

    def spy_read_cold(*args, **kwargs):
        events.append("read_cold")
        return real_read_cold(*args, **kwargs)

    def spy_upsert(*args, **kwargs):
        events.append("upsert")
        return real_upsert(*args, **kwargs)

    monkeypatch.setattr(store, "_read_cold", spy_read_cold)
    monkeypatch.setattr(store, "upsert", spy_upsert)

    delta = LiveDeltaStore(tmp_path)
    delta.append_minute(
        pd.DataFrame(
            [
                _bar(
                    "RELIANCE",
                    datetime(2026, 3, 27, 9, 20),
                    close=101.0,
                    volume=20,
                    provisional=True,
                    source="upstox",
                )
            ]
        )
    )

    assert delta.compact_day(store, date(2026, 3, 27)) == 1
    assert events == ["lock_enter", "read_cold", "upsert", "lock_exit"]


def test_write_atomic_cleans_tmp_file_on_failure(
    tmp_path: Path, monkeypatch
) -> None:
    import os
    from tradex_market_data.live_delta import LiveDeltaStore

    def fail_fsync(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail_fsync)

    delta = LiveDeltaStore(tmp_path)
    with pytest.raises(OSError, match="disk full"):
        delta.append_minute(
            pd.DataFrame(
                [_bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=100.0, volume=10)]
            )
        )

    day_dir = tmp_path / "ohlcv_live" / "date=2026-03-27"
    assert list(day_dir.glob(".tmp-*")) == []
    assert list(day_dir.glob("minute=*.parquet")) == []


def test_duckdb_catalog_refreshes_view_when_compaction_drains_ohlcv_live(
    tmp_path: Path,
) -> None:
    from duck_analytics.catalog import DuckDBCatalog
    from duck_analytics.config import AnalyticsConfig
    from tradex_market_data.live_delta import LiveDeltaStore

    store = ParquetStorage(tmp_path)
    store.upsert(
        pd.DataFrame(
            [_bar("RELIANCE", datetime(2026, 3, 27, 9, 19), close=100.0, volume=10)]
        )
    )
    delta = LiveDeltaStore(tmp_path)
    cfg = AnalyticsConfig(base_path=tmp_path / "ohlcv")

    with DuckDBCatalog(cfg) as cat:
        # Initially cold-only: 1 row.
        assert cat.connection.execute("SELECT count(*) FROM ohlcv_raw").fetchone() == (1,)

        # First live minute arrives while catalog is open -> switches to cold+live.
        delta.append_minute(
            pd.DataFrame(
                [_bar("RELIANCE", datetime(2026, 3, 27, 9, 20), close=101.0, volume=20)]
            )
        )
        assert cat.connection.execute("SELECT count(*) FROM ohlcv_raw").fetchone() == (2,)

        # Compaction drains ohlcv_live to empty -> open catalog must switch back to cold-only without error.
        assert delta.compact_day(store, date(2026, 3, 27)) == 1
        assert delta.delta_files() == []
        rows = cat.connection.execute(
            "SELECT ts, close FROM ohlcv_raw ORDER BY ts"
        ).fetchall()
        assert rows == [
            (datetime(2026, 3, 27, 9, 19), 100.0),
            (datetime(2026, 3, 27, 9, 20), 101.0),
        ]
