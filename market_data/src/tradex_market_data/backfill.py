"""Backfill OHLCV history into the store (W1B T3).

Ported from ``trading/scripts/backfill_parquet.py`` (deleted): concurrent
fetch through ``ParallelHistoryFetcher`` (one fetcher per broker, fanned out
and merged on first success), forming-bar clipping, and batched upserts
under ``CONFLICT_REJECT`` — backfill fills holes; overwriting a stored day
that disagrees is reconcile's job under explicit repair authority.

Broker construction stays with the caller (``cli_lake`` builds adapters via
the runtime); this module takes ready brokers. The script's adaptive
requeue/backoff loop is deliberately not ported: ``SyncService`` owns the
retry policy now, and a batch that comes back short is reported, not
slept-and-retried here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
from tradex_domain import Timeframe
from tradex_domain.instruments import Instrument
from tradex_domain.market_calendar import IST, NSE_HOLIDAYS_2026

from tradex_market_data.gap_detector import GapDetector
from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    ConflictingObservationError,
    ParquetStorage,
)
from tradex_market_data.sync_service import _last_closed, series_to_frame

log = logging.getLogger(__name__)


@dataclass
class BackfillReport:
    """What one backfill run did."""

    rows_written: int = 0
    batches: int = 0
    symbols_fetched: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    conflicts: int = 0


def date_args(
    months: int, start_str: str | None, end_str: str | None
) -> tuple[datetime, datetime]:
    """Parse the run window: explicit --start/--end, else trailing months."""
    if start_str and end_str:
        start = datetime.strptime(start_str, "%Y-%m-%d")
        end = datetime.strptime(end_str, "%Y-%m-%d")
        if end <= start:
            raise ValueError("--end must be after --start")
        return start, end
    if start_str or end_str:
        raise ValueError("--start and --end must be provided together")
    end = datetime.now()
    start = end - timedelta(days=months * 30)
    return start, end


def clip_to_closed(frame: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Drop bars past the last closed minute (SyncService's rule)."""
    if frame.empty:
        return frame
    cutoff = _last_closed(now, set(NSE_HOLIDAYS_2026))
    return frame[frame["timestamp"] <= cutoff]


def _make_fetchers(
    brokers: dict[str, Any], max_workers: int
) -> list[tuple[str, ParallelHistoryFetcher]]:
    """One fetcher per broker (each pairs one broker with one rate limiter)."""
    return [
        (name, ParallelHistoryFetcher({name: broker}, max_workers=max_workers))
        for name, broker in sorted(brokers.items())
    ]


def _fetch_all(
    fetchers: list[tuple[str, ParallelHistoryFetcher]],
    batch: list[Instrument],
    timeframe: Timeframe,
    start: datetime,
    end: datetime,
) -> tuple[dict, list[str]]:
    """Fan a batch out to every broker; first non-empty result per instrument wins."""
    merged: dict = {}
    errors: list[str] = []
    for name, fetcher in fetchers:
        try:
            results, errs = fetcher.fetch(batch, timeframe, start, end)
        except Exception as exc:  # noqa: BLE001 — recorded, other brokers continue
            log.warning("broker %s: batch fetch raised: %s", name, exc)
            errors.append(f"{name}: batch fetch raised: {exc}")
            continue
        for inst_id, series in results.items():
            merged.setdefault(inst_id, series)
        errors.extend(f"{name}: {e}" for e in errs)
    return merged, errors


def run_backfill(
    store: ParquetStorage,
    brokers: dict[str, Any],
    instruments: list[Instrument],
    *,
    start: datetime,
    end: datetime,
    timeframe: str = "1m",
    batch_size: int = 20,
    max_workers: int = 4,
    skip_existing: bool = False,
    min_gap_stamps: int = 15,
    now: datetime | None = None,
) -> BackfillReport:
    """Fetch ``instruments`` over [start, end] from ``brokers`` and upsert.

    ``skip_existing`` restricts to symbols ``GapDetector`` finds incomplete.
    Conflicting observations are refused (counted in the report), never
    silently replaced.
    """
    report = BackfillReport()
    to_fetch = list(instruments)
    if skip_existing:
        gaps = GapDetector(store).detect(
            instruments, start=start, end=end,
            timeframe=timeframe, bar_freq="1min",
            holidays=NSE_HOLIDAYS_2026,
            min_gap_stamps=min_gap_stamps,
        )
        missing = {inst.symbol for inst, ranges in gaps if ranges}
        to_fetch = [inst for inst in instruments if inst.symbol in missing]
        log.info("Gap detection: %d need data, %d complete",
                 len(missing), len(instruments) - len(missing))
    if not to_fetch:
        return report

    fetcher_tf = Timeframe(timeframe)
    fetchers = _make_fetchers(brokers, max_workers=max_workers)
    batches = [to_fetch[i:i + batch_size] for i in range(0, len(to_fetch), batch_size)]
    report.batches = len(batches)
    clock = now or datetime.now(IST)
    for batch in batches:
        results, _errors = _fetch_all(fetchers, batch, fetcher_tf, start, end)
        by_id = {str(i.instrument_id): i for i in batch}
        for inst_id, inst in by_id.items():
            if inst_id not in results:
                report.failed[inst.symbol] = "no_data"
        frames: list[pd.DataFrame] = []
        for inst_id, series in results.items():
            sym = inst_id.split(":")[-1] if ":" in inst_id else inst_id
            frame = series_to_frame(series, sym)
            if not frame.empty:
                frames.append(frame)
                report.symbols_fetched += 1
        if not frames:
            continue
        combined = clip_to_closed(pd.concat(frames, ignore_index=True), clock)
        if combined.empty:
            continue
        try:
            written = store.upsert(combined, conflict=CONFLICT_REJECT)
        except ConflictingObservationError as exc:
            written = exc.report.rows_written
            report.conflicts += exc.report.conflicts
            for symbol in exc.report.conflict_symbols:
                report.failed[symbol] = "conflicting_observation"
            log.error("backfill: %d conflicting observation(s) refused for %s",
                      exc.report.conflicts,
                      ", ".join(exc.report.conflict_symbols))
        report.rows_written += written
    return report


__all__ = ["BackfillReport", "clip_to_closed", "date_args", "run_backfill"]
