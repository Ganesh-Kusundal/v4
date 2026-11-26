"""Offline scheduled-ingest layer: SyncFundamentalsService merge/persist behaviour."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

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


def test_sync_no_data_persists_nothing(tmp_path):
    iid = InstrumentId.equity("NSE", "INFY")
    other = InstrumentId.equity("NSE", "HDFCBANK")
    y = P("yahoo", [FundamentalsSnapshot(other, date(2026, 11, 1), "yahoo", float_shares=1)])
    store = FundamentalsStore(tmp_path)
    wrote = SyncFundamentalsService(store, [y, P("nse", [])]).sync([iid])
    assert wrote == 0
    assert store.read(iid) is None
