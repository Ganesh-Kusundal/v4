"""Reconcile stored bars against a broker: rewrite days that disagree (W1B T3).

Ported from ``trading/scripts/reconcile_bars.py`` (deleted). Every other
datalake tool asks whether bars are *present*; this one asks whether the
ones present are *right* — a bad print or a vendor re-base, which a gap
detector cannot see because the bars exist and are simply wrong.

Repair authority (I3): rewriting a stored day replaces observations, so it
is never the default of a bare ``upsert``. ``reconcile_symbol(apply=True)``
requires ``repair_authority=True`` — an explicit, documented opt-in — and
then writes under ``CONFLICT_REPLACE`` (the one sanctioned use of that
policy), under the lake lock, and confirms the repair by re-reading.
Without it, ``apply=True`` raises ``PermissionError`` having written
nothing. Dry-run (``apply=False``) only compares.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import to_ist_naive

from tradex_market_data.parquet_storage import CONFLICT_REPLACE, market_session_mask
from tradex_market_data.paths import lake_lock, store_lake_root
from tradex_market_data.sync_service import series_to_frame

if TYPE_CHECKING:
    from tradex_market_data.parquet_storage import ParquetStorage

log = logging.getLogger(__name__)

#: Days a broker accepts in one history call (Upstox caps at 30) — well under.
DEFAULT_WINDOW_DAYS = 20

#: A day's high close may differ this much before it counts as a disagreement.
DEFAULT_TOL = 0.005

#: A rewrite needs this share of the bars the lake already holds.
DEFAULT_MIN_COVERAGE = 0.95

#: ...and at least this many bars outright.
DEFAULT_MIN_BARS = 300


@dataclass
class DayComparison:
    """One stored day versus the broker's version of it."""

    day: str
    status: str
    lake_close: float | None = None
    source_close: float | None = None
    lake_bars: int | None = None
    source_bars: int | None = None
    volume_ratio: float | None = None
    rewrite: bool = False
    reason: str = ""

    @property
    def ratio(self) -> float | None:
        if self.lake_close is None or self.source_close is None or self.source_close == 0:
            return None
        return self.lake_close / self.source_close


@dataclass
class SymbolReport:
    """Everything one symbol's reconciliation learned."""

    symbol: str
    days: list[DayComparison] = field(default_factory=list)
    days_rewritten: int = 0
    rows_written: int = 0
    skipped: list[str] = field(default_factory=list)
    residual: int = 0
    #: Rewritten days whose bars after the broker's last served minute still
    #: hold the stored (old) level — the repair is partial, not confirmed.
    partial: list[str] = field(default_factory=list)

    @property
    def compared(self) -> int:
        return len(self.days)

    @property
    def disagreed(self) -> list[DayComparison]:
        return [d for d in self.days if d.status == "disagree"]

    def ratios(self) -> list[float]:
        return [r for r in (d.ratio for d in self.disagreed) if r is not None]

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "compared": self.compared,
            "disagreed": len(self.disagreed), "days_rewritten": self.days_rewritten,
            "rows_written": self.rows_written, "residual": self.residual,
            "partial": self.partial, "skipped": self.skipped,
            "days": [d.__dict__ | {"ratio": d.ratio} for d in self.disagreed],
        }


@dataclass
class ReconcileReport:
    """The whole run: one :class:`SymbolReport` per symbol."""

    reports: list[SymbolReport] = field(default_factory=list)

    @property
    def rows_written(self) -> int:
        return sum(r.rows_written for r in self.reports)

    @property
    def days_rewritten(self) -> int:
        return sum(r.days_rewritten for r in self.reports)

    @property
    def residual(self) -> int:
        return sum(r.residual for r in self.reports)

    def as_dict(self) -> list[dict[str, Any]]:
        return [r.as_dict() for r in self.reports]


def daily_aggregate(frame: pd.DataFrame) -> pd.DataFrame:
    """Per-day metrics: high close, bar count, total volume per symbol-day."""
    columns = ["symbol", "day", "bars", "close", "volume"]
    if frame is None or frame.empty:
        return pd.DataFrame(columns=columns)
    working = frame.copy()
    working["day"] = pd.to_datetime(working["timestamp"]).dt.date
    return (
        working.groupby(["symbol", "day"], as_index=False)
        .agg(bars=("close", "size"), close=("close", "max"), volume=("volume", "sum"))
    )


def compare_days(lake: pd.DataFrame, source: pd.DataFrame, *, tol: float,
                 min_coverage: float, min_bars: int) -> list[DayComparison]:
    """Classify each day agree / disagree / one-sided, with rewrite verdicts."""
    merged = lake.merge(source, on=["symbol", "day"], how="outer",
                        suffixes=("_lake", "_src"))
    out: list[DayComparison] = []
    for row in merged.itertuples():
        lake_close = None if pd.isna(row.close_lake) else float(row.close_lake)
        source_close = None if pd.isna(row.close_src) else float(row.close_src)
        lake_bars = None if pd.isna(row.bars_lake) else int(row.bars_lake)
        source_bars = None if pd.isna(row.bars_src) else int(row.bars_src)
        volume_ratio = None
        if not pd.isna(row.volume_lake) and not pd.isna(row.volume_src) and row.volume_src:
            volume_ratio = float(row.volume_lake) / float(row.volume_src)
        day = DayComparison(
            day=str(row.day), status="agree",
            lake_close=lake_close, source_close=source_close,
            lake_bars=lake_bars, source_bars=source_bars, volume_ratio=volume_ratio,
        )
        if lake_close is None:
            day.status = "source_only"
        elif source_close is None:
            day.status = "lake_only"
        elif abs(day.ratio - 1.0) > tol:  # type: ignore[operator]
            day.status = "disagree"
        if day.status == "disagree":
            needed = max(min_bars, int((lake_bars or 0) * min_coverage))
            if (source_bars or 0) < needed:
                day.reason = (f"broker returned {source_bars} bars, lake holds "
                              f"{lake_bars}; need {needed}")
            else:
                day.rewrite = True
        out.append(day)
    return out


def fetch_source(broker: Any, symbol: str, start: datetime, end: datetime,
                 *, window_days: int, timeframe: str = "1m") -> pd.DataFrame:
    """Broker bars for ``symbol`` over the range, in cap-sized windows."""
    instrument = Equity.of("NSE", symbol)
    frames: list[pd.DataFrame] = []
    start, end = to_ist_naive(start), to_ist_naive(end)
    cursor = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while cursor <= end:
        stop = min(cursor + timedelta(days=window_days - 1), end)
        series = broker.history(
            instrument, timeframe,
            cursor.replace(hour=9, minute=15, second=0, microsecond=0),
            stop.replace(hour=15, minute=35, second=0, microsecond=0),
        )
        frame = series_to_frame(series, symbol)
        if not frame.empty:
            frames.append(frame)
        cursor = stop + timedelta(days=1)
    if not frames:
        return pd.DataFrame()
    result = pd.concat(frames, ignore_index=True)
    return result[
        result.timestamp.between(start, end) & market_session_mask(result.timestamp)
    ]


def lake_span(store: ParquetStorage, symbol: str) -> tuple[datetime, datetime] | None:
    """First and last stored timestamp for *symbol*."""
    frame = store.read(symbols=[symbol])
    if frame.empty:
        return None
    stamps = pd.to_datetime(frame["timestamp"])
    return stamps.min().to_pydatetime(), stamps.max().to_pydatetime()


def reconcile_symbol(store: ParquetStorage, broker: Any, symbol: str, *,
                     start: datetime, end: datetime, tol: float,
                     min_coverage: float, min_bars: int, window_days: int,
                     apply: bool, repair_authority: bool = False) -> SymbolReport:
    """Compare one symbol's stored bars with the broker, rewriting if asked.

    ``apply=True`` additionally requires ``repair_authority=True`` (I3):
    the explicit opt-in to replace stored observations under
    ``CONFLICT_REPLACE``. Without it, a rewrite-eligible day raises
    ``PermissionError`` and nothing is written.
    """
    report = SymbolReport(symbol=symbol)
    lake_frame = store.read(symbols=[symbol], start=start, end=end)
    source_frame = fetch_source(broker, symbol, start, end, window_days=window_days)
    if source_frame.empty:
        report.skipped.append(f"{symbol}: broker returned no bars for "
                              f"{start:%Y-%m-%d}..{end:%Y-%m-%d}")
        return report

    report.days = compare_days(
        daily_aggregate(lake_frame), daily_aggregate(source_frame),
        tol=tol, min_coverage=min_coverage, min_bars=min_bars,
    )
    report.skipped = [f"{d.day}: {d.reason}" for d in report.days if d.reason]

    if not apply:
        return report

    targets = {d.day for d in report.days if d.rewrite}
    if not targets:
        return report
    if not repair_authority:
        raise PermissionError(
            "reconcile apply requires explicit repair_authority=True: "
            "rewriting stored days replaces observations under "
            "CONFLICT_REPLACE and must be opted into deliberately"
        )
    days = pd.to_datetime(source_frame["timestamp"]).dt.date
    payload = source_frame[days.astype(str).isin(targets)]
    root = store_lake_root(store)
    if root is not None:
        with lake_lock(root):
            report.rows_written = store.upsert(payload, conflict=CONFLICT_REPLACE)
    else:
        report.rows_written = store.upsert(payload, conflict=CONFLICT_REPLACE)
    report.days_rewritten = len(targets)
    log.warning(
        "reconcile: rewrote %d day(s) for %s under repair authority "
        "(%d rows, CONFLICT_REPLACE)",
        report.days_rewritten, symbol, report.rows_written,
    )

    # Verify by re-reading: a repair announced but not confirmed is the exact
    # failure mode that let these days sit wrong for months.
    after = store.read(symbols=[symbol], start=start, end=end)
    report.residual = len([d for d in compare_days(
        daily_aggregate(after), daily_aggregate(source_frame),
        tol=tol, min_coverage=min_coverage, min_bars=min_bars,
    ) if d.status == "disagree"])

    after_ts = pd.to_datetime(after["timestamp"])
    after_day = after_ts.dt.date.astype(str)
    src_ts = pd.to_datetime(source_frame["timestamp"])
    for day in sorted(targets):
        src_day = source_frame[days.astype(str) == day]
        last_ts = pd.to_datetime(src_day["timestamp"]).max()
        tail = after[(after_day == day) & (after_ts > last_ts)]
        if tail.empty:
            continue
        src_last = float(src_day.loc[src_ts[src_day.index].idxmax(), "close"])
        if abs(float(tail.sort_values("timestamp")["close"].iloc[-1]) / src_last - 1.0) > tol:
            report.partial.append(day)
    return report


def render_reconcile_report(report: SymbolReport) -> str:
    """Human-readable per-symbol report (string form of the old script output)."""
    lines: list[str] = []
    ratios = report.ratios()
    disagreed = report.disagreed
    factor = ""
    if ratios:
        ordered = sorted(ratios)
        median = ordered[len(ordered) // 2]
        low, high = ordered[0], ordered[-1]
        factor = (f" | uniform factor {median:.4f}"
                  if median and (high - low) / median < 0.02
                  else f" | factors {low:.3f}..{high:.3f}")
    lines.append(f"{report.symbol}: {report.compared} days compared, "
                 f"{len(disagreed)} disagree{factor}")
    by_status = {s: sum(1 for d in report.days if d.status == s)
                 for s in ("agree", "disagree", "lake_only", "source_only")}
    lines.append("   " + "  ".join(f"{k}={v}" for k, v in by_status.items()))
    for day in disagreed[:10]:
        mark = "rewrite" if day.rewrite else "KEEP"
        vol = f"vol x{day.volume_ratio:.2f}" if day.volume_ratio else "vol -"
        lines.append(f"   {day.day}  lake {day.lake_close:>10.2f}  source "
                     f"{day.source_close:>10.2f}  x{day.ratio:.4f}  {vol:>10s}  "
                     f"bars {day.lake_bars}->{day.source_bars}  {mark}")
    if len(disagreed) > 10:
        lines.append(f"   ... {len(disagreed) - 10} more disagreeing days")
    if report.skipped:
        lines.append(f"   not rewritten ({len(report.skipped)}):")
        for reason in report.skipped[:5]:
            lines.append(f"     {reason}")
    if report.days_rewritten:
        lines.append(f"   rewrote {report.days_rewritten} days "
                     f"({report.rows_written} rows) | residual disagreements: "
                     f"{report.residual}")
    if report.partial:
        lines.append(f"   PARTIAL ({len(report.partial)}): bars after the broker's last "
                     f"minute still at the old level: {', '.join(report.partial)}")
    return "\n".join(lines)


__all__ = [
    "DEFAULT_MIN_BARS",
    "DEFAULT_MIN_COVERAGE",
    "DEFAULT_TOL",
    "DEFAULT_WINDOW_DAYS",
    "DayComparison",
    "ReconcileReport",
    "SymbolReport",
    "compare_days",
    "daily_aggregate",
    "fetch_source",
    "lake_span",
    "reconcile_symbol",
    "render_reconcile_report",
]
