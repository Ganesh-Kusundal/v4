"""Offline scheduled-ingest layer: SyncFundamentalsService merge/persist behaviour.

Also covers the ``trading/scripts/sync_fundamentals.py`` backfill CLI, whose only
production logic is choosing the store it hands to the service.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.fundamentals.sync import SyncFundamentalsService


class P:
    def __init__(self, name, snaps):
        self.name = name
        self._s = snaps

    def supports(self, c):
        return True

    def fetch(self, ids):
        want = {str(i) for i in ids}
        return [s for s in self._s if str(s.instrument_id) in want]


def test_sync_merges_and_persists(tmp_path):
    iid = InstrumentId.equity("NSE", "RELIANCE")
    y = P(
        "yahoo",
        [FundamentalsSnapshot(iid, date(2026, 11, 1), "yahoo", float_shares=100, sector="Energy")],
    )
    n = P(
        "nse",
        [
            FundamentalsSnapshot(
                iid, date(2026, 11, 1), "nse", shares_outstanding=1000, face_value=Decimal("10")
            )
        ],
    )
    store = FundamentalsStore(tmp_path)
    wrote = SyncFundamentalsService(store, [y, n]).sync([iid])
    assert wrote == 1
    got = store.read(iid)
    assert got.float_shares == 100 and got.shares_outstanding == 1000 and got.sector == "Energy"


def test_sync_empty_ids(tmp_path):
    store = FundamentalsStore(tmp_path)
    assert SyncFundamentalsService(store, []).sync([]) == 0


def test_sync_one_provider_down_still_persists_the_other(tmp_path):
    iid = InstrumentId.equity("NSE", "TCS")

    class Broken:
        name = "broken"

        def supports(self, c):
            return True

        def fetch(self, ids):
            raise RuntimeError("provider offline")

    y = P(
        "yahoo",
        [
            FundamentalsSnapshot(
                iid, date(2026, 11, 1), "yahoo", float_shares=500, sector="Technology"
            )
        ],
    )
    store = FundamentalsStore(tmp_path)
    wrote = SyncFundamentalsService(store, [Broken(), y]).sync([iid])
    assert wrote == 1
    got = store.read(iid)
    assert got.float_shares == 500 and got.sector == "Technology"


def test_sync_partial_provider_run_preserves_the_stored_superset(tmp_path):
    """F2: a backfill where one source is down must not delete the other's fields.

    The store keeps one latest row per instrument, so writing the Yahoo-only merge over
    a complete row drops ``shares_outstanding``/``face_value``/``isin`` — the whole-list
    backfill is the path most likely to hit a provider outage mid-run.
    """
    iid = InstrumentId.equity("NSE", "TCS")
    store = FundamentalsStore(tmp_path)
    store.upsert(
        [
            FundamentalsSnapshot(
                iid,
                date(2026, 1, 1),
                "nse",
                float_shares=500,
                shares_outstanding=1000,
                face_value=Decimal("10"),
                sector="Old",
                industry="Legacy",
                isin="INE000A01010",
            )
        ]
    )

    class Broken:
        name = "nse"

        def supports(self, c):
            return True

        def fetch(self, ids):
            raise RuntimeError("provider offline")

    y = P(
        "yahoo",
        [
            FundamentalsSnapshot(
                iid, date(2026, 11, 1), "yahoo", float_shares=600, sector="Technology"
            )
        ],
    )
    assert SyncFundamentalsService(store, [Broken(), y]).sync([iid]) == 1

    reopened = FundamentalsStore(tmp_path)  # prove what actually landed on disk
    got = reopened.read(iid)
    assert got.float_shares == 600  # the fresh capture wins
    assert got.sector == "Technology"
    assert got.shares_outstanding == 1000  # preserved from the stored row
    assert got.face_value == Decimal("10")
    assert got.industry == "Legacy"
    assert got.isin == "INE000A01010"
    assert got.as_of == date(2026, 11, 1)  # not re-stamped with the stored date
    assert got.source == "yahoo"


def test_sync_no_data_persists_nothing(tmp_path):
    iid = InstrumentId.equity("NSE", "INFY")
    other = InstrumentId.equity("NSE", "HDFCBANK")
    y = P("yahoo", [FundamentalsSnapshot(other, date(2026, 11, 1), "yahoo", float_shares=1)])
    store = FundamentalsStore(tmp_path)
    wrote = SyncFundamentalsService(store, [y, P("nse", [])]).sync([iid])
    assert wrote == 0
    assert store.read(iid) is None


# ---------------------------------------------------------------------------
# W1B T8: LakeWriter.sync_fundamentals replaces trading/scripts/sync_fundamentals.py
# (deleted). The old CLI stdout/exit-code contract dies with the script; the
# op-level contract (rows written, dry-run purity, default-root parity) is
# pinned here instead. CLI re-registration is INT's cli_lake task (OPEN-1).
# ---------------------------------------------------------------------------

from tradex_market_data.lake_writer import LakeWriter  # noqa: E402


def test_backfill_without_store_dir_writes_where_a_default_store_reads(
    tmp_path, monkeypatch
):
    """The op's default destination and ``FundamentalsStore(None)`` agree.

    Regression (carried over from the deleted script): deriving the root as
    ``str(datalake_root())`` wrote ``<datalake>/fundamentals.parquet`` while
    the argument-less store reads ``<datalake>/fundamentals/fundamentals.parquet``.
    """
    lake = tmp_path / "lake"
    monkeypatch.setattr("tradex_market_data.paths.datalake_root", lambda: lake)
    iid = InstrumentId.equity("NSE", "RELIANCE")
    provider = P(
        "yahoo",
        [FundamentalsSnapshot(iid, date(2026, 11, 1), "yahoo", float_shares=100)],
    )
    writer = LakeWriter()
    assert writer.sync_fundamentals([iid], providers=[provider]) == 1
    assert writer.fundamentals_store.root == lake / "fundamentals"
    assert writer.fundamentals_store.root == FundamentalsStore(None).root
    assert (lake / "fundamentals" / "fundamentals.parquet").exists()
    assert FundamentalsStore(None).read(iid).float_shares == 100


def test_backfill_dry_run_writes_nothing(tmp_path):
    """Dry-run is pure: providers are not even fetched, nothing is written."""
    iid = InstrumentId.equity("NSE", "RELIANCE")
    store = FundamentalsStore(tmp_path)
    writer = LakeWriter(root=tmp_path, fundamentals_store=store)
    provider = P(
        "yahoo",
        [FundamentalsSnapshot(iid, date(2026, 11, 1), "yahoo", float_shares=100)],
    )
    assert writer.sync_fundamentals([iid], providers=[provider], dry_run=True) == 0
    assert store.read(iid) is None


def test_backfill_returns_zero_on_total_outage(tmp_path):
    """F7 carried over: 0 rows written is the outage signature the caller
    (future cli_lake) must map to a failing exit — the op reports it as 0."""
    iid = InstrumentId.equity("NSE", "RELIANCE")
    store = FundamentalsStore(tmp_path)
    writer = LakeWriter(root=tmp_path, fundamentals_store=store)
    assert writer.sync_fundamentals([iid], providers=[P("yahoo", [])]) == 0
    assert store.read(iid) is None
