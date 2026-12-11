"""Lake-writing scripts: backfill clips the forming bar, reconcile reports a stale tail."""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
from tradex_market_data.parquet_storage import ParquetStorage

_SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


reconcile = _load("reconcile_bars")
backfill = _load("backfill_parquet")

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
    monkeypatch.setattr(reconcile, "fetch_source",
                        lambda *a, **kw: _frame(200.0, "15:14"))
    report = reconcile.reconcile_symbol(
        store, object(), "X",
        start=datetime.fromisoformat(f"{_DAY} 09:15"),
        end=datetime.fromisoformat(f"{_DAY} 15:30"),
        tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=True,
    )
    assert report.days_rewritten == 1
    assert report.partial == [_DAY]


def test_reconcile_full_day_is_not_partial(tmp_path, monkeypatch):
    store = ParquetStorage(tmp_path)
    store.upsert(_frame(100.0, "15:29"))
    monkeypatch.setattr(reconcile, "fetch_source",
                        lambda *a, **kw: _frame(200.0, "15:29"))
    report = reconcile.reconcile_symbol(
        store, object(), "X",
        start=datetime.fromisoformat(f"{_DAY} 09:15"),
        end=datetime.fromisoformat(f"{_DAY} 15:30"),
        tol=0.005, min_coverage=0.95, min_bars=300, window_days=20, apply=True,
    )
    assert report.partial == []


def test_backfill_clip_drops_the_forming_bar():
    frame = _frame(100.0, "15:29")
    now = datetime.fromisoformat(f"{_DAY} 10:00:30")
    clipped = backfill._clip_to_closed(frame, now)
    assert clipped.timestamp.max() == pd.Timestamp(f"{_DAY} 09:59")
