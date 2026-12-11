"""LakeWriter ops (was: backfill/reconcile scripts): backfill clips the
forming bar, reconcile reports a stale tail. Rewritten against the ops in
``tradex_market_data.lake_writer`` / ``.reconcile`` / ``.backfill`` (W1B T3);
the scripts they replace are deleted."""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from tradex_market_data import backfill as backfill_mod
from tradex_market_data import reconcile as reconcile_mod
from tradex_market_data.lake_writer import LakeWriter
from tradex_market_data.parquet_storage import ParquetStorage

_DAY = "2026-02-04"  # a Wednesday


def _frame(close: float, last: str, volume: float = 1000.0) -> pd.DataFrame:
    stamps = pd.date_range(f"{_DAY} 09:15", f"{_DAY} {last}", freq="1min")
    return pd.DataFrame({
        "symbol": "X", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": stamps, "open": close, "high": close, "low": close,
        "close": close, "volume": volume,
    })


def test_reconcile_flags_tail_left_at_old_level(tmp_path, monkeypatch):
    # Lake half the true price all day; the broker serves only to 15:14.
    store = ParquetStorage(tmp_path)
    store.upsert(_frame(100.0, "15:29"))
    monkeypatch.setattr(reconcile_mod, "fetch_source",
                        lambda *a, **kw: _frame(200.0, "15:14"))
    report = reconcile_mod.reconcile_symbol(
        store, object(), "X",
        start=datetime.fromisoformat(f"{_DAY} 09:15"),
        end=datetime.fromisoformat(f"{_DAY} 15:30"),
        tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=True,
        repair_authority=True,
    )
    assert report.days_rewritten == 1
    assert report.partial == [_DAY]


def test_reconcile_full_day_is_not_partial(tmp_path, monkeypatch):
    store = ParquetStorage(tmp_path)
    store.upsert(_frame(100.0, "15:29"))
    monkeypatch.setattr(reconcile_mod, "fetch_source",
                        lambda *a, **kw: _frame(200.0, "15:29"))
    report = reconcile_mod.reconcile_symbol(
        store, object(), "X",
        start=datetime.fromisoformat(f"{_DAY} 09:15"),
        end=datetime.fromisoformat(f"{_DAY} 15:30"),
        tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=True,
        repair_authority=True,
    )
    assert report.partial == []


def test_backfill_clip_drops_the_forming_bar():
    frame = _frame(100.0, "15:29")
    now = datetime.fromisoformat(f"{_DAY} 10:00:30")
    clipped = backfill_mod.clip_to_closed(frame, now)
    assert clipped.timestamp.max() == pd.Timestamp(f"{_DAY} 09:59")


def test_lake_writer_reconcile_op_end_to_end(tmp_path, monkeypatch):
    writer = LakeWriter(root=tmp_path)
    writer.store.upsert(_frame(100.0, "15:29"))
    monkeypatch.setattr(reconcile_mod, "fetch_source",
                        lambda *a, **kw: _frame(200.0, "15:29"))
    report = writer.reconcile(["X"], broker=object(), apply=True, repair_authority=True)
    assert report.reports[0].days_rewritten == 1
    assert report.rows_written > 0
