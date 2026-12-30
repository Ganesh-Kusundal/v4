"""Fixtures shared by the strategy tests."""

from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest
from tradex_market_data.parquet_storage import ParquetStorage


@pytest.fixture()
def short_lake(tmp_path, monkeypatch) -> None:
    """Point the datalake at five RELIANCE sessions ending 2026-06-30.

    The real lake keeps growing, so it cannot promise that a window is empty.
    """
    script = Path(__file__).resolve().parents[2] / "trading/scripts/seed_e2e_datalake.py"
    spec = importlib.util.spec_from_file_location("seed_e2e_datalake", script)
    assert spec is not None and spec.loader is not None
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    days = seed._session_days(date(2026, 6, 30), 5)
    store = ParquetStorage(tmp_path)
    store.upsert(seed._bars("RELIANCE", days, seed.DEFAULT_SEED))
    # An empty lake would also raise "no market data", for the wrong reason.
    assert store.date_range("RELIANCE"), "the scratch lake holds no bars"
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(tmp_path))
