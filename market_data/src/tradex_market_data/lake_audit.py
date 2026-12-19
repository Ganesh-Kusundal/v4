"""Read-only datalake audit and Nifty 500 fundamentals sync CLI."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb
from tradex_domain.universe import load_universe

from tradex_market_data.fundamentals.sync import SyncFundamentalsService
from tradex_market_data.paths import datalake_root, lake_lock

CANONICAL_KINDS: frozenset[str] = frozenset({"equity", "index", "future", "option"})
_PARQUET_READ = "read_parquet(?, hive_partitioning=true)"
_TRAILING_INDEX_RE = re.compile(r"-\d+$")


@dataclass(frozen=True)
class LakeAuditReport:
    """Summary of datalake coverage, non-canonical kinds, quarantine, and fundamentals."""

    symbol_count: int
    index_coverage: dict[str, tuple[str, str, int]]
    non_canonical_kind_counts: dict[str, int]
    quarantine_by_reason: dict[str, int]
    fundamentals_row_count: int


def _parse_quarantine_reason(path: Path) -> str:
    """Extract the rejection reason from ``<timestamp>-<reason>[-N].parquet``."""
    stem = path.stem
    if "-" not in stem:
        return stem
    _, rest = stem.split("-", 1)
    return _TRAILING_INDEX_RE.sub("", rest)


def _scan_quarantine(root: Path) -> dict[str, int]:
    """Count quarantine parquet files grouped by rejection reason."""
    q_dir = root / "ingest_quarantine"
    if not q_dir.is_dir():
        return {}
    counts: dict[str, int] = {}
    for path in sorted(q_dir.glob("*.parquet")):
        reason = _parse_quarantine_reason(path)
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def audit_lake(root: Path | None = None) -> LakeAuditReport:
    """Inspect the datalake at *root* in read-only mode and return a coverage report."""
    lake_root = datalake_root() if root is None else Path(root)
    ohlcv_dir = lake_root / "ohlcv"
    has_ohlcv = ohlcv_dir.is_dir() and next(ohlcv_dir.rglob("*.parquet"), None) is not None

    symbol_count = 0
    index_coverage: dict[str, tuple[str, str, int]] = {}
    non_canonical_kind_counts: dict[str, int] = {}
    fundamentals_row_count = 0

    con = duckdb.connect()
    try:
        if has_ohlcv:
            glob = str(ohlcv_dir / "**" / "*.parquet")
            row = con.execute(
                f"SELECT count(DISTINCT symbol) FROM {_PARQUET_READ}",
                [glob],
            ).fetchone()
            symbol_count = int(row[0]) if row is not None else 0

            idx_rows = con.execute(
                f"""
                SELECT symbol,
                       min(CAST(timestamp AS DATE))::VARCHAR,
                       max(CAST(timestamp AS DATE))::VARCHAR,
                       count(*)
                FROM {_PARQUET_READ}
                WHERE kind = 'index'
                GROUP BY symbol
                ORDER BY symbol
                """,
                [glob],
            ).fetchall()
            for sym, min_d, max_d, cnt in idx_rows:
                index_coverage[str(sym)] = (str(min_d), str(max_d), int(cnt))

            kind_rows = con.execute(
                f"""
                SELECT coalesce(kind, '<null>'), count(*)
                FROM {_PARQUET_READ}
                GROUP BY kind
                ORDER BY kind
                """,
                [glob],
            ).fetchall()
            for kind, cnt in kind_rows:
                kind_str = str(kind)
                if kind_str not in CANONICAL_KINDS:
                    non_canonical_kind_counts[kind_str] = int(cnt)

        fundamentals_file = lake_root / "fundamentals" / "fundamentals.parquet"
        if fundamentals_file.is_file():
            f_row = con.execute(
                "SELECT count(*) FROM read_parquet(?)",
                [str(fundamentals_file)],
            ).fetchone()
            fundamentals_row_count = int(f_row[0]) if f_row is not None else 0
    finally:
        con.close()

    quarantine_by_reason = _scan_quarantine(lake_root)
    return LakeAuditReport(
        symbol_count=symbol_count,
        index_coverage=index_coverage,
        non_canonical_kind_counts=non_canonical_kind_counts,
        quarantine_by_reason=quarantine_by_reason,
        fundamentals_row_count=fundamentals_row_count,
    )


def format_report(report: LakeAuditReport) -> str:
    """Format a :class:`LakeAuditReport` for terminal output."""
    lines = [
        "Datalake Audit Report",
        f"  symbols: {report.symbol_count}",
        f"  fundamentals_rows: {report.fundamentals_row_count}",
        "  index_coverage:",
    ]
    if report.index_coverage:
        for sym, (min_d, max_d, cnt) in sorted(report.index_coverage.items()):
            lines.append(f"    {sym}: {min_d} .. {max_d} ({cnt} rows)")
    else:
        lines.append("    (none)")

    lines.append("  non_canonical_kind_counts:")
    if report.non_canonical_kind_counts:
        for kind, cnt in sorted(report.non_canonical_kind_counts.items()):
            lines.append(f"    {kind}: {cnt}")
    else:
        lines.append("    (none)")

    lines.append("  quarantine_by_reason:")
    if report.quarantine_by_reason:
        for reason, cnt in sorted(report.quarantine_by_reason.items()):
            lines.append(f"    {reason}: {cnt}")
    else:
        lines.append("    (none)")

    return "\n".join(lines)


def sync_nifty500_fundamentals(root: Path | None = None) -> int:
    """Sync fundamentals for all Nifty 500 universe symbols into *root*."""
    from tradex_market_data.fundamentals.providers import build_providers
    from tradex_market_data.fundamentals.store import FundamentalsStore

    lake_root = datalake_root() if root is None else Path(root)
    universe = load_universe("nifty500")
    ids = [eq.instrument_id for eq in universe]
    store = FundamentalsStore(lake_root / "fundamentals")
    providers = build_providers()
    with lake_lock(lake_root):
        return SyncFundamentalsService(store, providers).sync(ids)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for read-only datalake audit (and optional fundamentals sync)."""
    parser = argparse.ArgumentParser(
        prog="python -m tradex_market_data.lake_audit",
        description="Read-only datalake audit and optional Nifty 500 fundamentals sync.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Datalake root directory (defaults to datalake_root()).",
    )
    parser.add_argument(
        "--sync-fundamentals",
        action="store_true",
        help="Sync fundamentals for Nifty 500 symbols before printing audit.",
    )
    args = parser.parse_args(argv)
    lake_root = datalake_root() if args.root is None else args.root

    if args.sync_fundamentals:
        synced = sync_nifty500_fundamentals(lake_root)
        print(f"Synced fundamentals rows: {synced}")

    report = audit_lake(lake_root)
    print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
