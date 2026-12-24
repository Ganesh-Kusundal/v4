"""Catalog tests — views, session strip, metadata."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd


class TestViews:
    def test_session_strip_excludes_post_market(self, service):
        raw = service.execute("SELECT count(*) AS n FROM ohlcv_raw").rows[0][0]
        stripped = service.execute("SELECT count(*) AS n FROM ohlcv").rows[0][0]
        assert raw == stripped + 1  # exactly the phantom 18:00 bar removed

    def test_phantom_bar_values_absent_from_ohlcv(self, service):
        rows = service.execute(
            "SELECT close FROM ohlcv WHERE close = 999.0"
        ).rows
        assert rows == []
        assert len(service.execute(
            "SELECT close FROM ohlcv_raw WHERE close = 999.0"
        ).rows) == 1

    def test_hive_columns_extracted(self, catalog):
        cols = dict(catalog.schema_of("ohlcv"))
        assert cols["symbol"] != "" and cols["year"] != "" and cols["month"] != ""


class TestMeta:
    def test_list_symbols_sorted(self, catalog):
        assert catalog.list_symbols() == ["RELIANCE", "TCS"]

    def test_date_range(self, catalog):
        lo, hi = catalog.date_range("RELIANCE")
        assert (lo.year, lo.month, lo.day) == (2026, 8, 5)
        # raw view: spans the whole fixture window (incl. phantom bar day)
        assert hi.date() == pd.Timestamp("2026-08-12").date()

    def test_date_range_unknown_symbol(self, catalog):
        assert catalog.date_range("NOPE") is None

    def test_schema_rejects_unknown_view(self, catalog):
        import pytest
        with pytest.raises(ValueError):
            catalog.schema_of("secret")


class TestFingerprint:
    def test_changes_when_a_file_is_rewritten(self, catalog, lake):
        before = catalog.dataset_fingerprint
        assert catalog.dataset_fingerprint == before
        target = next(lake.rglob("data.parquet"))
        stat = target.stat()
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        assert catalog.dataset_fingerprint != before

    def test_does_not_resolve_every_file(self, catalog, lake, monkeypatch):
        """resolve() lstats each parent folder: 1.7s of a 3.7s screener run."""
        files = len(list(lake.rglob("data.parquet")))
        assert files > 1
        calls: list[Path] = []
        real = Path.resolve
        monkeypatch.setattr(
            Path, "resolve", lambda self, *a, **k: (calls.append(self), real(self, *a, **k))[1]
        )
        assert catalog.dataset_fingerprint
        assert len(calls) <= 1
