"""Symbol path-traversal guards at the storage layer (remediation task 4).

The domain choke point (``InstrumentId``) is not the whole story: a
DataFrame handed straight to ``ParquetStorage.upsert`` never constructs an
instrument, ``DataCatalog`` builds directories from ``instrument.symbol``
verbatim, and ``UniverseSyncManager.migrate_symbol_lake`` reaches
``shutil.copytree``/``shutil.rmtree`` with caller-supplied names. Each of
those paths must refuse a traversal symbol through the same single
validator (``tradex_domain.value_objects.validate_path_symbol``) before
touching the filesystem.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from tradex_domain import OHLC, Candle, Equity, Price, Quantity, Timeframe
from tradex_market_data.catalog import DataCatalog
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_market_data.universe_sync import UniverseSyncManager


def _bar(symbol: str, timestamp: str = "2026-07-01 09:15:00") -> dict:
    return dict(
        symbol=symbol, exchange="NSE", kind="equity", timeframe="1m",
        timestamp=timestamp, open=100.0, high=101.0, low=99.0,
        close=100.0, volume=1000,
    )


# ---------------------------------------------------------------------------
# ParquetStorage: the dataframe path bypasses instruments entirely
# ---------------------------------------------------------------------------


def test_parquet_upsert_rejects_traversal_symbol(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    df = pd.DataFrame([_bar("../../evil")])

    with pytest.raises(ValueError):
        store.upsert(df)

    # Nothing may be written outside (or inside) the lake.
    assert not (tmp_path / "evil").exists()
    assert store.symbols() == []


def test_parquet_upsert_rejects_backslash_and_dotdot_symbols(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    for bad in ("..\\evil", "..", ""):
        with pytest.raises(ValueError):
            store.upsert(pd.DataFrame([_bar(bad)]))


def test_parquet_read_rejects_traversal_symbol(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    with pytest.raises(ValueError):
        store.read(symbols=["../../evil"])


def test_parquet_upsert_still_accepts_ampersand_and_dash_symbols(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    assert store.upsert(pd.DataFrame([_bar("M&M")])) == 1
    assert store.upsert(pd.DataFrame([_bar("BAJAJ-AUTO")])) == 1
    assert "M&M" in store.symbols()
    assert "BAJAJ-AUTO" in store.symbols()


# ---------------------------------------------------------------------------
# Symlink escape: a valid symbol whose partition dir is a planted symlink
# pointing outside the lake. The validator cannot see this (the name is
# clean) — the resolved-path assertion must catch it on write and read.
# ---------------------------------------------------------------------------


def test_parquet_upsert_rejects_symlinked_partition_escaping_lake(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "ohlcv" / "symbol=EVIL").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        store.upsert(pd.DataFrame([_bar("EVIL")]))

    assert not (outside / "year=2026" / "month=07" / "data.parquet").exists()
    assert list(outside.rglob("data.parquet")) == []


def test_parquet_read_all_rejects_symlinked_partition_escaping_lake(tmp_path: Path) -> None:
    store = ParquetStorage(tmp_path)
    # Outside month dir holding a real parquet the read-all path would serve.
    outside_month = tmp_path / "outside" / "month=01"
    outside_month.mkdir(parents=True)
    pd.DataFrame([_bar("REAL", "2024-01-02 09:15:00")]).to_parquet(
        outside_month / "data.parquet", index=False
    )
    year_dir = tmp_path / "ohlcv" / "symbol=REAL" / "year=2024"
    year_dir.mkdir(parents=True)
    (year_dir / "month=01").symlink_to(outside_month, target_is_directory=True)

    with pytest.raises(ValueError):
        store.read()


# ---------------------------------------------------------------------------
# DataCatalog: instrument.symbol is used raw as a directory component
# ---------------------------------------------------------------------------


def _candle() -> Candle:
    return Candle(
        instrument=Equity.of("NSE", "RELIANCE"),
        timeframe=Timeframe.D1,
        ohlc=OHLC(
            open=Price(Decimal("100")),
            high=Price(Decimal("101")),
            low=Price(Decimal("99")),
            close=Price(Decimal("100")),
        ),
        volume=Quantity(Decimal("1000")),
        timestamp=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
    )


def test_catalog_write_bar_rejects_traversal_symbol(tmp_path: Path) -> None:
    catalog = DataCatalog(tmp_path)
    evil = SimpleNamespace(exchange="NSE", symbol="../../evil")

    with pytest.raises(ValueError):
        catalog.write_bar(evil, Timeframe.D1, _candle())

    assert not (tmp_path / "evil").exists()


def test_catalog_read_bars_rejects_traversal_symbol(tmp_path: Path) -> None:
    catalog = DataCatalog(tmp_path)
    evil = SimpleNamespace(exchange="NSE", symbol="../../evil")

    with pytest.raises(ValueError):
        catalog.read_bars(evil, Timeframe.D1)


# ---------------------------------------------------------------------------
# UniverseSyncManager.migrate_symbol_lake: copytree/rmtree on raw names
# ---------------------------------------------------------------------------


def _lake_with_symbol(datalake: Path, symbol: str) -> Path:
    partition = datalake / "ohlcv" / f"symbol={symbol}" / "year=2024" / "month=01"
    partition.mkdir(parents=True)
    df = pd.DataFrame(
        [{"timestamp": datetime(2024, 1, 2, 9, 15), "symbol": symbol, "open": 100}]
    )
    df.to_parquet(partition / "data.parquet", index=False)
    return datalake / "ohlcv" / f"symbol={symbol}"


def test_migrate_refuses_traversal_old_symbol_before_rmtree(tmp_path: Path) -> None:
    # Sentinel OUTSIDE the lake, holding a real parquet: without the guard,
    # ``symbol=../../../../sentinel`` resolves to it (four levels: the
    # ``symbol=..`` component, then ``..`` x3 up through ``ohlcv/``, ``data/``
    # and the lake root), copytree succeeds, rows > 0, and
    # ``shutil.rmtree(old_dir)`` deletes it.
    sentinel = tmp_path / "sentinel"
    sentinel.mkdir()
    df = pd.DataFrame(
        [{"timestamp": datetime(2024, 1, 2, 9, 15), "symbol": "SENT", "open": 100}]
    )
    df.to_parquet(sentinel / "data.parquet", index=False)

    datalake = tmp_path / "data"
    # The literal ``symbol=..`` intermediate must exist for the OS to resolve
    # the ``..`` components (a prior traversal write creates exactly this);
    # without it the kernel traversal fails with ENOENT and the test would
    # pass vacuously on "old directory not found".
    (datalake / "ohlcv" / "symbol=..").mkdir(parents=True)
    manager = UniverseSyncManager(broker=None, store=None, datalake_root=datalake)

    result = manager.migrate_symbol_lake("../../../../sentinel", "NEWSYM", "INE000")

    assert not result.success
    assert (sentinel / "data.parquet").exists()
    assert not (datalake / "ohlcv" / "symbol=NEWSYM").exists()


def test_migrate_refuses_traversal_new_symbol_before_copytree(tmp_path: Path) -> None:
    datalake = tmp_path / "data"
    old_dir = _lake_with_symbol(datalake, "OLD")
    manager = UniverseSyncManager(broker=None, store=None, datalake_root=datalake)

    result = manager.migrate_symbol_lake("OLD", "../../../../pwned", "INE000")

    assert not result.success
    assert old_dir.exists()
    assert not (tmp_path / "pwned").exists()
