"""Task 20 item 4: lake writes are atomic and fsynced.

- ``migrate_symbol_lake`` rewrote each parquet *in place*
  (``df.to_parquet`` truncates the destination first), so a crash
  mid-migration left a torn file. It must write tmp+replace.
- ``ParquetStorage._write_atomic`` (and the fundamentals equivalent)
  did tmp+replace with no fsync, so a crash could lose the rename's
  data. File + parent dir must be fsynced.
- Migration/archive ran without the lake ``sync_lock``, so they could
  race a ``tradex sync`` process writing the same lake. Both must take
  the lock and refuse while another holder owns it.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import pytest
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.parquet_storage import ParquetStorage
from tradex_market_data.sync_service import sync_lock
from tradex_market_data.universe_sync import UniverseSyncManager


def _seed_lake(tmp_path) -> tuple:
    datalake = tmp_path / "data"
    ohlcv = datalake / "ohlcv" / "symbol=HEG" / "year=2024" / "month=01"
    ohlcv.mkdir(parents=True)
    df = pd.DataFrame(
        [{"timestamp": datetime(2024, 1, 2, 9, 15), "symbol": "HEG", "open": 100}]
    )
    df.to_parquet(ohlcv / "data.parquet", index=False)
    return datalake, ohlcv


def test_migrate_writes_parquet_via_tmp_not_in_place(tmp_path, monkeypatch) -> None:
    # W1B T8: the migration rewrite now goes through LakeWriter ->
    # ParquetStorage._write_atomic (pq.write_table to a tmp file), not a
    # module-local df.to_parquet. Record write_table destinations instead.
    import pyarrow.parquet as pq

    datalake, _ = _seed_lake(tmp_path)
    destinations: list[str] = []
    real_write_table = pq.write_table

    def recording_write_table(table, path, *args, **kwargs):
        destinations.append(str(path))
        return real_write_table(table, path, *args, **kwargs)

    monkeypatch.setattr(pq, "write_table", recording_write_table)
    manager = UniverseSyncManager(broker=None, store=None, datalake_root=datalake)
    result = manager.migrate_symbol_lake("HEG", "HEGAM", "INE545A01024")

    assert result.success
    assert destinations, "migration must rewrite the parquet"
    assert all(not d.endswith("data.parquet") for d in destinations), (
        f"in-place write truncates the live file: {destinations!r}"
    )
    migrated = (
        datalake / "ohlcv" / "symbol=HEGAM" / "year=2024" / "month=01" / "data.parquet"
    )
    assert pd.read_parquet(migrated)["symbol"].iloc[0] == "HEGAM"


def test_migrate_refused_while_sync_lock_held(tmp_path) -> None:
    datalake, _ = _seed_lake(tmp_path)
    manager = UniverseSyncManager(broker=None, store=None, datalake_root=datalake)
    with sync_lock(datalake):
        result = manager.migrate_symbol_lake("HEG", "HEGAM", "INE545A01024")
    assert not result.success
    assert (datalake / "ohlcv" / "symbol=HEG").exists()
    assert not (datalake / "ohlcv" / "symbol=HEGAM").exists()


def test_archive_refused_while_sync_lock_held(tmp_path) -> None:
    datalake, _ = _seed_lake(tmp_path)
    manager = UniverseSyncManager(broker=None, store=None, datalake_root=datalake)
    with sync_lock(datalake):
        manager._archive_symbol("HEG")
    assert (datalake / "ohlcv" / "symbol=HEG").exists()
    assert not (datalake / "archived" / "symbol=HEG").exists()


@pytest.fixture
def fsync_calls(monkeypatch):
    calls: list[int] = []
    real_fsync = os.fsync

    def counting(fd):
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting)
    return calls


def test_parquet_write_atomic_fsyncs_file_and_dir(tmp_path, fsync_calls) -> None:
    store = ParquetStorage(str(tmp_path / "lake"))
    path = tmp_path / "lake" / "data.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame([{"symbol": "HEG", "open": 100}])
    store._write_atomic(df, path)  # noqa: SLF001 - the unit under test
    assert len(fsync_calls) >= 2, (
        f"expected fsync of file + parent dir, got {len(fsync_calls)}"
    )
    assert pd.read_parquet(path)["symbol"].iloc[0] == "HEG"


def test_fundamentals_write_atomic_fsyncs_file_and_dir(tmp_path, fsync_calls) -> None:
    store = FundamentalsStore(tmp_path / "fund")
    snap = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "RELIANCE"),
        date(2026, 11, 1),
        "nse",
        float_shares=1000,
        shares_outstanding=2000,
        face_value=Decimal("10.00"),
        sector="Energy",
        isin="INE002A01018",
    )
    assert store.upsert([snap]) == 1
    assert len(fsync_calls) >= 2, (
        f"expected fsync of file + parent dir, got {len(fsync_calls)}"
    )
