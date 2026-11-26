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
# Backfill CLI: trading/scripts/sync_fundamentals.py
# ---------------------------------------------------------------------------

#: Scripts are not a package; loaded by path (the same bootstrap the repo's other
#: script tests use). The script's own ``sys.path`` inserts point at the three
#: workspace src trees pytest already has, so nothing gets imported twice.
_SCRIPT = Path(__file__).resolve().parents[2] / "trading" / "scripts" / "sync_fundamentals.py"
_spec = importlib.util.spec_from_file_location("sync_fundamentals", _SCRIPT)
assert _spec is not None and _spec.loader is not None, _SCRIPT
sync_fundamentals = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("sync_fundamentals", sync_fundamentals)
_spec.loader.exec_module(sync_fundamentals)


def test_backfill_without_store_dir_writes_where_a_default_store_reads(
    tmp_path, monkeypatch, capsys
):
    """The CLI's destination and ``FundamentalsStore(None)`` must be one directory.

    Regression: the script derived ``root = args.store_dir or str(datalake_root())``
    and passed it to the store, so a no-argument run wrote
    ``<datalake>/fundamentals.parquet`` while the argument-less store the online
    service builds reads ``<datalake>/fundamentals/fundamentals.parquet``. The
    backfill landed where nothing looks.
    """
    lake = tmp_path / "lake"
    monkeypatch.setattr("tradex_market_data.paths.datalake_root", lambda: str(lake))
    iid = InstrumentId.equity("NSE", "RELIANCE")
    provider = P(
        "yahoo",
        [FundamentalsSnapshot(iid, date(2026, 11, 1), "yahoo", float_shares=100)],
    )
    monkeypatch.setattr(sync_fundamentals, "build_providers", lambda **kw: [provider])
    monkeypatch.setattr(sys, "argv", ["sync_fundamentals.py", "--symbols", "NSE:RELIANCE"])

    assert sync_fundamentals.main() == 0

    printed = Path(capsys.readouterr().out.strip().rsplit("-> ", 1)[-1])
    assert printed == lake / "fundamentals"
    assert printed == FundamentalsStore(None).root
    assert (printed / "fundamentals.parquet").exists()
    assert FundamentalsStore(None).read(iid).float_shares == 100


def test_backfill_cli_dry_run_prints_the_exact_plan(monkeypatch, capsys):
    """F7: the dry-run line is the operator-visible contract; pin it verbatim.

    The names list follows the flags, so ``--no-yahoo`` (like ``--no-nse``) has to
    change the plan it prints rather than the run alone.
    """
    monkeypatch.setattr(
        sync_fundamentals,
        "build_providers",
        lambda **kw: [
            P(name, []) for name in ("yahoo", "nse") if kw.get(f"{name}_enabled", True)
        ],
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["sync_fundamentals.py", "--symbols", "NSE:RELIANCE", "--dry-run"],
    )
    assert sync_fundamentals.main() == 0
    assert capsys.readouterr().out.strip() == "would sync 1 instruments via ['yahoo', 'nse']"


def test_backfill_cli_no_yahoo_mirrors_no_nse(tmp_path, monkeypatch, capsys):
    """``--no-yahoo`` passes yahoo_enabled=False through, like --no-nse for NSE."""
    seen: dict[str, bool] = {}

    def fake_build(**kw):
        seen.update(kw)
        return [P("nse", [])] if kw["nse_enabled"] else []

    monkeypatch.setattr(sync_fundamentals, "build_providers", fake_build)
    monkeypatch.setattr(
        sys,
        "argv",
        ["sync_fundamentals.py", "--symbols", "NSE:RELIANCE", "--no-yahoo", "--dry-run"],
    )
    assert sync_fundamentals.main() == 0
    assert seen == {"nse_enabled": True, "yahoo_enabled": False}
    assert capsys.readouterr().out.strip() == "would sync 1 instruments via ['nse']"


def test_backfill_cli_exits_1_when_nothing_was_written(tmp_path, monkeypatch, capsys):
    """F7: a total provider outage wrote 0 rows and still exited 0 — cron saw green.

    The sync path returns the row count it persisted; 0 with a non-empty id list is
    the outage signature, so main() turns it into exit code 1.
    """
    monkeypatch.setattr(sync_fundamentals, "build_providers", lambda **kw: [P("yahoo", [])])
    monkeypatch.setattr(
        sys,
        "argv",
        ["sync_fundamentals.py", "--symbols", "NSE:RELIANCE", "--store-dir", str(tmp_path)],
    )
    assert sync_fundamentals.main() == 1
    assert "synced 0/1" in capsys.readouterr().out
