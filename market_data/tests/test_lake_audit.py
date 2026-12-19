"""Tests for read-only datalake audit and fundamentals sync CLI."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from tradex_market_data import lake_audit
from tradex_market_data.lake_audit import LakeAuditReport, audit_lake, main


def _write_ohlcv_partition(
    root: Path,
    symbol: str,
    year: int,
    month: int,
    rows: list[dict],
) -> None:
    part_dir = root / "ohlcv" / f"symbol={symbol}" / f"year={year}" / f"month={month:02d}"
    part_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), part_dir / "data.parquet")


def test_audit_lake_reports_non_canonical_kind_quarantine_and_index_coverage(
    tmp_path: Path,
) -> None:
    eq_rows = [
        {
            "symbol": "RELIANCE",
            "exchange": "NSE",
            "kind": "equity",
            "timeframe": "1m",
            "timestamp": datetime(2026, 1, 2, 9, 15 + i, tzinfo=UTC),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
            "volume": 1000,
        }
        for i in range(3)
    ] + [
        {
            "symbol": "RELIANCE",
            "exchange": "NSE",
            "kind": "EQ",
            "timeframe": "1m",
            "timestamp": datetime(2026, 1, 3, 9, 15 + i, tzinfo=UTC),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
            "volume": 1000,
        }
        for i in range(5)
    ]
    _write_ohlcv_partition(tmp_path, "RELIANCE", 2026, 1, eq_rows)

    nifty_rows = [
        {
            "symbol": "NIFTY",
            "exchange": "IDX",
            "kind": "index",
            "timeframe": "1m",
            "timestamp": datetime(2026, 1, 1 + i, 9, 15, tzinfo=UTC),
            "open": 24000.0,
            "high": 24100.0,
            "low": 23900.0,
            "close": 24050.0,
            "volume": 0,
        }
        for i in range(3)
    ]
    _write_ohlcv_partition(tmp_path, "NIFTY", 2026, 1, nifty_rows)

    fund_dir = tmp_path / "fundamentals"
    fund_dir.mkdir(parents=True, exist_ok=True)
    fund_df = pd.DataFrame(
        [
            {"instrument_id": "NSE:RELIANCE", "sector": "Energy"},
            {"instrument_id": "NSE:TCS", "sector": "IT"},
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(fund_df, preserve_index=False),
        fund_dir / "fundamentals.parquet",
    )

    q_dir = tmp_path / "ingest_quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    empty_tbl = pa.Table.from_pandas(pd.DataFrame({"symbol": ["RELIANCE"]}), preserve_index=False)
    pq.write_table(empty_tbl, q_dir / "20261214T021308Z-volume_invalid.parquet")
    pq.write_table(empty_tbl, q_dir / "20261214T021746Z-volume_invalid-1.parquet")

    report = audit_lake(tmp_path)

    assert isinstance(report, LakeAuditReport)
    assert report.symbol_count == 2
    assert report.non_canonical_kind_counts == {"EQ": 5}
    assert report.quarantine_by_reason == {"volume_invalid": 2}
    assert "NIFTY" in report.index_coverage
    assert report.index_coverage["NIFTY"] == ("2026-01-01", "2026-01-03", 3)
    assert report.fundamentals_row_count == 2


def test_audit_lake_empty_directory(tmp_path: Path) -> None:
    report = audit_lake(tmp_path)
    assert report == LakeAuditReport(
        symbol_count=0,
        index_coverage={},
        non_canonical_kind_counts={},
        quarantine_by_reason={},
        fundamentals_row_count=0,
    )


def test_cli_read_only_and_sync_fundamentals(tmp_path: Path, monkeypatch, capsys) -> None:
    called: list[Path | None] = []
    monkeypatch.setattr(
        lake_audit,
        "sync_nifty500_fundamentals",
        lambda root=None: called.append(root) or 42,
    )

    rc = main(["--root", str(tmp_path)])
    assert rc == 0
    assert called == []
    out = capsys.readouterr().out
    assert "Datalake Audit Report" in out
    assert "symbols: 0" in out

    rc_sync = main(["--root", str(tmp_path), "--sync-fundamentals"])
    assert rc_sync == 0
    assert called == [tmp_path]
    out_sync = capsys.readouterr().out
    assert "Synced fundamentals rows: 42" in out_sync
