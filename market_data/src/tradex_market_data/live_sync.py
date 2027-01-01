"""Startup historical catch-up and live 1-minute incremental market sync.

Combines two phases inside one coordinator:
1. Phase 1 (startup catch-up): runs :class:`SyncService` for all existing
   datalake symbols up to the latest closed minute so gaps or missing prior
   sessions are filled immediately when the app boots.
2. Phase 2 (live market hours): polls :meth:`QuoteService.quotes` every 5 s
   to keep the in-memory snapshot cache warm for UI batch readers, aggregates
   ticks into 1-minute OHLCV bars (using per-minute cumulative-volume deltas),
   and flushes completed minutes (> catch-up cutoff) to :class:`ParquetStorage`
   on a single-worker background executor.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any

import pandas as pd
from tradex_domain.instruments import Equity, Instrument
from tradex_domain.market_calendar import (
    IST,
    MARKET_CLOSE,
    MARKET_OPEN,
    NSE_HOLIDAYS,
    is_trading_day,
    to_ist_naive,
)

from tradex_market_data.backfill import clip_to_closed
from tradex_market_data.live_delta import LiveDeltaStore
from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    ConflictingObservationError,
)
from tradex_market_data.paths import datalake_root
from tradex_market_data.sync_service import (
    SyncConfig,
    SyncLocked,
    SyncReport,
    SyncService,
    last_closed,
    series_to_frame,
    sync_lock,
)

log = logging.getLogger(__name__)

_OHLCV_COLUMNS = [
    "symbol",
    "exchange",
    "kind",
    "timeframe",
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "provisional",
    "source",
]

_CLOSE_FLUSH_GRACE = dt_time(15, 30, 10)
_MAX_FLUSH_ATTEMPTS = 5
_MAX_PENDING_BATCHES = 120
# A live bar we had to drop is refetched from history after this long; it also
# bounds how often an illiquid symbol can trigger a repair.
_REPAIR_DELAY = timedelta(minutes=5)
_RETRY_CAP_S = 480.0
# Upstox allows 2,000 calls per 30 minutes: runs over this many stocks keep this
# far apart, so three runs of 500 stay under it.
_LARGE_REPAIR = 100
_REPAIR_SPACING = timedelta(minutes=10)
# One full run after the close collects whatever the day's repairs left out.
_CLOSE_RUN = dt_time(15, 36)


@dataclass
class _ActiveMinuteBar:
    symbol: str
    minute_start: datetime
    open: float
    high: float
    low: float
    close: float
    start_cum_vol: int | None
    end_cum_vol: int | None
    volume_complete: bool = False
    volume_samples_valid: bool = True
    exchange: str = "NSE"
    kind: str = "equity"
    source: str = ""


def _resolve_delta_store(store: Any) -> LiveDeltaStore | None:
    """Build a :class:`LiveDeltaStore` for a real filesystem-backed store only."""
    ohlcv_root = getattr(store, "_ohlcv_root", None)
    if isinstance(ohlcv_root, (str, Path)):
        return LiveDeltaStore(Path(ohlcv_root).parent)
    base_path = getattr(store, "base_path", None)
    if isinstance(base_path, (str, Path)):
        base = Path(base_path)
        return LiveDeltaStore(base.parent if base.name == "ohlcv" else base)
    return None


def _join_symbols(a: set[str] | None, b: set[str] | None) -> set[str] | None:
    """Union of two stock sets, where ``None`` means every stock."""
    return None if a is None or b is None else a | b


def _finite_positive(value: Any) -> float | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num


def _optional_volume(value: Any) -> int | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return int(num)


_QUOTE_FUTURE_SKEW = timedelta(seconds=5)


def _quote_timestamp(payload: dict[str, Any]) -> datetime | None:
    raw = payload.get("ts")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return to_ist_naive(datetime.fromtimestamp(value / 1000.0, IST))


class MinuteBarAggregator:
    """Aggregate 5-second NSE equity & benchmark quote snapshots into 1-minute bars."""

    def __init__(
        self, benchmark_symbols: dict[str, tuple[str, str]] | None = None
    ) -> None:
        self._active: dict[str, _ActiveMinuteBar] = {}
        self._prev_closed_cum_vol: dict[str, int] = {}
        self._last_closed_minute: dict[str, datetime] = {}
        self._last_source: dict[str, str] = {}
        self._rejections: dict[str, int] = {}
        self._benchmark_map: dict[str, tuple[str, str, str]] = {}
        for lake_sym, (exch, name) in (benchmark_symbols or {}).items():
            inst_key = f"{exch.strip().upper()}:{name.strip().upper()}"
            kind = "index" if exch.strip().upper() == "IDX" else "equity"
            self._benchmark_map[inst_key] = (lake_sym.strip().upper(), exch.strip().upper(), kind)

    def reset(self) -> None:
        self._active.clear()
        self._prev_closed_cum_vol.clear()
        self._last_closed_minute.clear()
        self._last_source.clear()
        self._rejections.clear()

    def _reject(self, reason: str) -> None:
        self._rejections[reason] = self._rejections.get(reason, 0) + 1

    def rejection_counts(self) -> dict[str, int]:
        return dict(self._rejections)

    def _finalize(self, bar: _ActiveMinuteBar) -> dict[str, Any]:
        if bar.kind == "index":
            volume: int | None = 0
            complete = True
        else:
            complete = bool(
                bar.volume_complete
                and bar.volume_samples_valid
                and bar.start_cum_vol is not None
                and bar.end_cum_vol is not None
            )
            volume = (
                max(0, bar.end_cum_vol - bar.start_cum_vol)
                if complete
                else None
            )
        if bar.end_cum_vol is not None and (
            bar.kind == "index" or bar.volume_samples_valid
        ):
            self._prev_closed_cum_vol[bar.symbol] = bar.end_cum_vol
        else:
            self._prev_closed_cum_vol.pop(bar.symbol, None)
        self._last_closed_minute[bar.symbol] = bar.minute_start
        self._last_source[bar.symbol] = bar.source
        return {
            "symbol": bar.symbol,
            "exchange": bar.exchange,
            "kind": bar.kind,
            "timeframe": "1m",
            "timestamp": bar.minute_start,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": volume,
            "quality_flags": () if complete else ("volume_incomplete",),
            "provisional": True,
            "source": bar.source,
        }

    def _open_bar(
        self,
        sym: str,
        minute: datetime,
        ltp: float,
        cum_vol: int | None,
        exchange: str,
        kind: str,
        source: str,
    ) -> _ActiveMinuteBar:
        prev_cum = self._prev_closed_cum_vol.get(sym)
        prev_minute = self._last_closed_minute.get(sym)
        consecutive = (
            prev_minute is not None
            and prev_minute + timedelta(minutes=1) == minute
        )
        compatible = self._last_source.get(sym) == source
        if (
            kind != "index"
            and compatible
            and consecutive
            and prev_cum is not None
            and cum_vol is not None
            and cum_vol >= prev_cum
        ):
            start_vol = prev_cum
            complete = True
        else:
            start_vol = cum_vol
            complete = kind == "index"
        samples_valid = kind == "index" or cum_vol is not None
        self._last_source[sym] = source
        return _ActiveMinuteBar(
            symbol=sym,
            minute_start=minute,
            open=ltp,
            high=ltp,
            low=ltp,
            close=ltp,
            start_cum_vol=start_vol,
            end_cum_vol=cum_vol,
            volume_complete=complete,
            volume_samples_valid=samples_valid,
            exchange=exchange,
            kind=kind,
            source=source,
        )

    def ingest(
        self, quotes: dict[str, dict[str, Any]], now_ist: datetime
    ) -> list[dict[str, Any]]:
        """Update active minute bars from *quotes* and return newly closed rows."""
        cur_ist = to_ist_naive(now_ist)
        cur_min = cur_ist.replace(second=0, microsecond=0)
        in_session = MARKET_OPEN <= cur_min.time() < MARKET_CLOSE
        completed: list[dict[str, Any]] = []
        seen_symbols: set[str] = set()

        if in_session:
            for key, payload in quotes.items():
                if not isinstance(payload, dict):
                    continue
                inst = str(payload.get("instrument") or key).strip().upper()
                if inst in self._benchmark_map:
                    sym, exchange, kind = self._benchmark_map[inst]
                elif inst.startswith("NSE:"):
                    sym = inst.split(":", 1)[1].strip()
                    exchange, kind = "NSE", "equity"
                else:
                    continue
                if not sym:
                    continue
                ltp = _finite_positive(payload.get("ltp"))
                if ltp is None:
                    continue
                source_ts = _quote_timestamp(payload)
                if source_ts is None and kind == "index":
                    source_ts = cur_ist  # an index is computed, not traded
                if source_ts is None:
                    self._reject("missing_timestamp")
                    continue
                if source_ts.replace(second=0, microsecond=0) != cur_min:
                    self._reject("stale_or_future_timestamp")
                    continue
                if source_ts > cur_ist + _QUOTE_FUTURE_SKEW:
                    self._reject("future_timestamp")
                    continue
                source = str(payload.get("broker") or "").strip().lower()
                if not source:
                    self._reject("missing_provider")
                    continue
                cum_vol = (
                    0 if kind == "index" else _optional_volume(payload.get("volume"))
                )
                seen_symbols.add(sym)

                bar = self._active.get(sym)
                if bar is not None and bar.source and bar.source != source:
                    if bar.minute_start < cur_min:
                        completed.append(self._finalize(bar))
                        self._active[sym] = self._open_bar(
                            sym, cur_min, ltp, cum_vol, exchange, kind, source,
                        )
                    continue
                if bar is not None and bar.minute_start < cur_min:
                    completed.append(self._finalize(bar))
                    self._active[sym] = self._open_bar(
                        sym, cur_min, ltp, cum_vol, exchange, kind, source,
                    )
                elif bar is None:
                    self._active[sym] = self._open_bar(
                        sym, cur_min, ltp, cum_vol, exchange, kind, source,
                    )
                else:
                    bar.high = max(bar.high, ltp)
                    bar.low = min(bar.low, ltp)
                    bar.close = ltp
                    if kind != "index":
                        if cum_vol is None:
                            bar.volume_complete = False
                            bar.volume_samples_valid = False
                        elif (
                            bar.end_cum_vol is None
                            or cum_vol > bar.end_cum_vol
                        ):
                            bar.end_cum_vol = cum_vol
                        elif cum_vol < bar.end_cum_vol:
                            bar.volume_complete = False
                            bar.volume_samples_valid = False

        # Finalize any symbols missing from the latest poll whose minute rolled over.
        stale_syms = [
            sym
            for sym, bar in self._active.items()
            if sym not in seen_symbols and bar.minute_start < cur_min
        ]
        for sym in stale_syms:
            completed.append(self._finalize(self._active.pop(sym)))

        return completed

    def flush_due(
        self, now_ist: datetime, *, force_all: bool = False
    ) -> list[dict[str, Any]]:
        """Flush closed bars (< current minute), or all open bars when *force_all*."""
        cur_min = to_ist_naive(now_ist).replace(second=0, microsecond=0)
        ready_syms = [
            sym
            for sym, bar in self._active.items()
            if force_all or bar.minute_start < cur_min
        ]
        return [self._finalize(self._active.pop(sym)) for sym in ready_syms]


def rows_to_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert aggregated 1-minute bar dicts into a ParquetStorage DataFrame."""
    if not rows:
        return pd.DataFrame(columns=_OHLCV_COLUMNS)
    df = pd.DataFrame(rows, columns=_OHLCV_COLUMNS)
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    return df


class LiveMarketSyncer:
    """Coordinates startup historical catch-up and live 5s/1m incremental sync."""

    def __init__(
        self,
        *,
        broker: Any,
        broker_name: str,
        quote_service: Any,
        store: Any,
        instruments: Sequence[Instrument],
        benchmark_broker: Any | None = None,
        benchmark_broker_name: str | None = None,
        benchmark_symbols: dict[str, tuple[str, str]] | None = None,
        poll_interval_s: float = 5.0,
        catchup_lookback_days: int = 10,
        catchup_budget_s: float = 300.0,
        catchup_retry_s: float = 30.0,
        on_bars_written: Callable[[], None] | None = None,
        clock: Callable[[], datetime] | None = None,
        enabled: bool = True,
        delta_store: LiveDeltaStore | None = None,
    ) -> None:
        self._broker = broker
        self._broker_name = broker_name
        self._quote_service = quote_service
        self._store = store
        self._delta_store = (
            delta_store if delta_store is not None else _resolve_delta_store(store)
        )
        self._compact_lock = threading.Lock()
        self._instruments = list(instruments)
        self._benchmark_broker = benchmark_broker or broker
        self._benchmark_broker_name = benchmark_broker_name or broker_name
        self._benchmark_symbols = dict(benchmark_symbols or {})
        self._instrument_ids = [str(inst.instrument_id) for inst in self._instruments]
        seen_ids = set(self._instrument_ids)
        for exch, name in self._benchmark_symbols.values():
            bid = f"{exch}:{name}"
            if bid not in seen_ids:
                seen_ids.add(bid)
                self._instrument_ids.append(bid)
        self._benchmark_ids = {
            f"{exch}:{name}" for exch, name in self._benchmark_symbols.values()
        }
        groups: dict[str, list[str]] = {}
        for iid in self._instrument_ids:
            source = (
                self._benchmark_broker_name
                if iid in self._benchmark_ids
                else self._broker_name
            )
            groups.setdefault(source, []).append(iid)
        self._quote_groups = list(groups.items())
        self._poll_interval_s = max(1.0, float(poll_interval_s))
        self._catchup_lookback_days = max(1, int(catchup_lookback_days))
        self._catchup_budget_s = max(10.0, float(catchup_budget_s))
        self._catchup_retry_s = max(1.0, float(catchup_retry_s))
        self._on_bars_written = on_bars_written
        self._clock = clock or (lambda: datetime.now(IST))
        self._enabled = enabled

        self._aggregator = MinuteBarAggregator(self._benchmark_symbols)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._catchup_thread: threading.Thread | None = None
        self._catchup_in_progress = False
        self._flush_executor: ThreadPoolExecutor | None = None
        self._flush_futures: list[Future[Any]] = []
        self._pending_flushes: list[
            tuple[pd.DataFrame, int, datetime | None]
        ] = []
        self._flush_scheduled = False
        self._lock = threading.Lock()

        self._state = "disabled" if not enabled else "idle"
        self._catchup_started_at: str | None = None
        self._catchup_finished_at: str | None = None
        self._catchup_cutoff_ist: datetime | None = None
        self._catchup_report: dict[str, Any] | None = None
        self._catchup_retry_at: datetime | None = None
        self._catchup_failures = 0
        self._silent_sources: list[str] = []
        self._repair_at: datetime | None = None
        self._repair_through: datetime | None = None
        # Latest lost minute per stock waiting for repair; the None key is every
        # stock, no keys is the benchmarks only.
        self._repair_lost: dict[str | None, datetime] = {}
        # Stocks to refetch: None is every stock, empty is the benchmarks only.
        self._retry_symbols: set[str] | None = set()
        self._full_run_at: datetime | None = None
        self._large_run_at: datetime | None = None
        # Put back when the sync lock refuses a large run: it made no call.
        self._prev_large_run_at: datetime | None = None
        self._catchup_error: str | None = None
        self._quote_error: str | None = None
        self._write_error: str | None = None
        self._last_quote_poll_at: str | None = None
        self._last_quote_count: int = 0
        self._last_quote_error_count: int = 0
        self._last_bar_minute: str | None = None
        self._bars_written_total: int = 0
        self._bars_skipped_incomplete: int = 0
        self._bars_pending: int = 0
        self._bars_rejected: int = 0

    def start(self) -> None:
        if not self._enabled or not self._instruments:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._flush_executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="live-bar-flush"
            )
            self._thread = threading.Thread(
                target=self._run_loop, name="live-market-syncer", daemon=True
            )
            self._thread.start()

    @staticmethod
    def _join_within(thread: threading.Thread | None, deadline: float) -> bool:
        """Join *thread* within *deadline*; return True if it is still alive."""
        if thread is None or not thread.is_alive():
            return False
        remaining = max(0.0, deadline - time.monotonic())
        if remaining > 0.0:
            thread.join(timeout=remaining)
        return thread.is_alive()

    def stop(self, timeout_s: float = 10.0) -> None:
        self._stop_event.set()
        deadline = time.monotonic() + max(0.0, timeout_s)
        timed_out = self._join_within(self._thread, deadline)
        timed_out = self._join_within(self._catchup_thread, deadline) or timed_out
        ex = self._flush_executor
        if ex is not None:
            for fut in list(self._flush_futures):
                remaining = max(0.0, deadline - time.monotonic())
                if timed_out or remaining <= 0.0:
                    timed_out = True
                    break
                try:
                    fut.result(timeout=remaining)
                except TimeoutError:
                    timed_out = True
                    break
                except Exception:  # noqa: BLE001 — shutdown must finish
                    pass
            timed_out = timed_out or time.monotonic() >= deadline
            ex.shutdown(wait=not timed_out, cancel_futures=timed_out)
            self._flush_executor = None
        if not timed_out and time.monotonic() < deadline:
            self._kick_flush()
        if (
            not timed_out
            and self._delta_store is not None
            and time.monotonic() < deadline
        ):
            self._compact_days(self._delta_store.uncompacted_days(), deadline=deadline)
        with self._lock:
            if self._enabled:
                self._state = "stopped"

    def _compact_days(
        self, days: Sequence[date], *, deadline: float | None = None
    ) -> int:
        if self._delta_store is None or not days:
            return 0
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return 0
            acquired = self._compact_lock.acquire(timeout=remaining)
        else:
            acquired = self._compact_lock.acquire()
        if not acquired:
            return 0
        total = 0
        try:
            for day in sorted(days):
                if deadline is not None and time.monotonic() >= deadline:
                    break
                try:
                    moved = self._delta_store.compact_day(self._store, day)
                    total += moved
                    if moved > 0:
                        log.info(
                            "live_sync: compacted %d delta bar(s) for %s",
                            moved,
                            day.isoformat(),
                        )
                except Exception as exc:  # noqa: BLE001 — keep sync/shutdown alive
                    log.warning(
                        "live_sync: compaction failed for %s: %s",
                        day.isoformat(),
                        exc,
                    )
        finally:
            self._compact_lock.release()
        if total > 0 and self._on_bars_written is not None:
            self._on_bars_written()
        return total

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "state": self._state,
                "broker": self._broker_name,
                "universe_count": len(self._instruments),
                "poll_interval_s": self._poll_interval_s,
                "catchup_started_at": self._catchup_started_at,
                "catchup_finished_at": self._catchup_finished_at,
                "catchup_cutoff_ist": (
                    self._catchup_cutoff_ist.isoformat()
                    if self._catchup_cutoff_ist is not None
                    else None
                ),
                "catchup_report": dict(self._catchup_report) if self._catchup_report else None,
                "catchup_retry_at": (
                    self._catchup_retry_at.isoformat()
                    if self._catchup_retry_at is not None
                    else None
                ),
                "catchup_in_progress": self._catchup_in_progress,
                "catchup_error": self._catchup_error,
                "last_error": (
                    self._write_error or self._quote_error or self._catchup_error
                ),
                "write_error": self._write_error,
                "quote_error": self._quote_error,
                "last_quote_poll_at": self._last_quote_poll_at,
                "last_quote_count": self._last_quote_count,
                "last_quote_error_count": self._last_quote_error_count,
                "last_bar_minute": self._last_bar_minute,
                "bars_written_total": self._bars_written_total,
                "bars_skipped_incomplete": self._bars_skipped_incomplete,
                "bars_pending": self._bars_pending,
                "bars_rejected": self._bars_rejected,
            }

    @staticmethod
    def _is_live_session(now_ist: datetime) -> bool:
        day = now_ist.date()
        if not is_trading_day(day) or day in NSE_HOLIDAYS:
            return False
        return MARKET_OPEN <= now_ist.time() <= _CLOSE_FLUSH_GRACE

    def _run_benchmark_catchup(self, now_ist: datetime) -> tuple[int, str | None]:
        """Backfill/catch up benchmark index & ETF 1m bars via the benchmark broker."""
        if not self._benchmark_symbols or self._benchmark_broker is None:
            return 0, None
        from tradex_domain import Timeframe

        raw_name = str(
            getattr(self._benchmark_broker, "broker_id", None)
            or getattr(self._benchmark_broker, "name", None)
            or type(self._benchmark_broker).__name__
        ).lower()
        bname = self._benchmark_broker_name or (
            "dhan"
            if "dhan" in raw_name
            else "upstox" if "upstox" in raw_name else self._broker_name
        )
        by_id = {
            str(Equity.of(exch, name).instrument_id): (lake, exch, Equity.of(exch, name))
            for lake, (exch, name) in self._benchmark_symbols.items()
        }
        start_ist = now_ist - timedelta(days=self._catchup_lookback_days)
        try:
            results, _errors = ParallelHistoryFetcher(
                {bname: self._benchmark_broker}, max_workers=4
            ).fetch(
                [inst for _, _, inst in by_id.values()],
                Timeframe.M1,
                start_ist,
                now_ist,
            )
        except Exception as exc:  # noqa: BLE001 — keep equity sync healthy
            log.warning("live_sync: benchmark catch-up fetch failed: %s", exc)
            return 0, f"benchmark_catchup_failed: {exc}"

        frames: list[pd.DataFrame] = []
        for inst_id, (lake, exch, _inst) in by_id.items():
            series = results.get(inst_id)
            frame = series_to_frame(series, lake) if series is not None else pd.DataFrame()
            if frame.empty:
                continue
            if exch == "IDX":
                frame["kind"] = "index"
                frame["volume"] = frame["volume"].fillna(0.0)
            frames.append(frame)
        if not frames:
            return 0, None
        try:
            combined = clip_to_closed(pd.concat(frames, ignore_index=True), now_ist)
            if combined.empty:
                return 0, None
            combined = self._drop_stored(combined, replace_provisional=True)
            if combined.empty:
                return 0, None
            return int(self._store.upsert(combined, conflict=CONFLICT_REJECT)), None
        except ConflictingObservationError as exc:
            log.warning("live_sync: benchmark catch-up conflict: %s", exc)
            return int(exc.report.rows_written), None
        except Exception as exc:  # noqa: BLE001 — non-fatal
            log.warning("live_sync: benchmark catch-up upsert failed: %s", exc)
            return 0, f"benchmark_catchup_failed: {exc}"

    def _drop_stored(
        self, df: pd.DataFrame, *, replace_provisional: bool = False
    ) -> pd.DataFrame:
        """Rows of *df* not yet in the lake. Stored minutes stand.

        Offering one again with different prices makes CONFLICT_REJECT refuse the
        whole batch, new minutes included. With *replace_provisional*, a stored
        live-built bar does not stand: broker history may replace it.
        """
        stored = self._store.read(
            symbols=sorted(set(df["symbol"])),
            start=df["timestamp"].min(),
            end=df["timestamp"].max(),
            timeframe="1m",
        )
        if replace_provisional and "provisional" in stored:
            stored = stored[stored["provisional"].ne(True)]
        if stored.empty:
            return df
        keys = ["symbol", "timestamp"]
        return df[
            ~pd.MultiIndex.from_frame(df[keys]).isin(
                pd.MultiIndex.from_frame(stored[keys])
            )
        ]

    def _write_unstored(self, df: pd.DataFrame) -> int | None:
        """Write what the lake lacks after a refusal. None when that failed too."""
        try:
            rest = self._drop_stored(df)
            if rest.empty or len(rest) == len(df):
                return 0
            return int(self._store.upsert(rest, conflict=CONFLICT_REJECT))
        except Exception as exc:  # noqa: BLE001 — the refusal is already reported
            log.warning("live_sync: could not write bars beside conflict: %s", exc)
            return None

    def _start_catchup(
        self, now_ist: datetime, symbols: set[str] | None = None
    ) -> None:
        with self._lock:
            if self._catchup_in_progress:
                return
            self._catchup_in_progress = True
        thread = threading.Thread(
            target=self._catchup_worker,
            args=(now_ist, symbols),
            name="live-catchup",
            daemon=True,
        )
        self._catchup_thread = thread
        thread.start()

    def _catchup_worker(self, now_ist: datetime, symbols: set[str] | None) -> None:
        try:
            self._run_catchup(now_ist, symbols)
        finally:
            with self._lock:
                self._catchup_in_progress = False

    def _next_retry(self, finished: datetime) -> datetime:
        """Double the pause per failed run, so a rate limit can clear."""
        with self._lock:
            delay = self._catchup_retry_s * 2 ** min(self._catchup_failures, 10)
            self._catchup_failures += 1
        cap = max(_RETRY_CAP_S, self._catchup_retry_s)
        return finished + timedelta(seconds=min(delay, cap))

    def _schedule_repair(
        self, lost: datetime, symbols: set[str] | None = None
    ) -> bool:
        """Refetch *symbols* up to *lost*. True if no repair was already waiting."""
        with self._lock:
            self._repair_through = max(lost, self._repair_through or lost)
            for symbol in (None,) if symbols is None else symbols:
                self._repair_lost[symbol] = max(
                    lost, self._repair_lost.get(symbol, lost)
                )
            if self._repair_at is not None:
                return False
            self._repair_at = lost + _REPAIR_DELAY
            return True

    def _full_run_due(self, now_ist: datetime) -> bool:
        """A new trading day, or today's close, without a full run. Hold the lock."""
        last = self._full_run_at
        day = now_ist.date()
        if last is None or not is_trading_day(day) or day in NSE_HOLIDAYS:
            return False
        if last.date() < day and now_ist.time() >= MARKET_OPEN:
            return True
        return now_ist.time() >= _CLOSE_RUN and last < datetime.combine(day, _CLOSE_RUN)

    def _is_large(self, symbols: set[str] | None) -> bool:
        count = len(self._instruments) if symbols is None else len(symbols)
        return count > _LARGE_REPAIR

    def _maybe_retry_catchup(self, now_ist: datetime) -> None:
        now_ist = to_ist_naive(now_ist)
        end = now_ist
        symbols: set[str] | None = None
        with self._lock:
            if self._catchup_in_progress:
                return
            retry_at = self._catchup_retry_at
            if retry_at is not None and now_ist < retry_at:
                return  # backing off holds every trigger
            full_run = self._full_run_due(now_ist)
            new_day = full_run and self._full_run_at.date() < now_ist.date()
            repair_due = self._repair_at is not None and now_ist >= self._repair_at
            if not full_run:
                if retry_at is None and not repair_due:
                    return
                symbols = set()
                if repair_due and None in self._repair_lost:
                    symbols = None
                elif repair_due:
                    symbols = set(self._repair_lost)
                if retry_at is not None:
                    symbols = _join_symbols(symbols, self._retry_symbols)
            if (
                not new_day
                and self._is_large(symbols)
                and self._large_run_at is not None
                and now_ist < self._large_run_at + _REPAIR_SPACING
            ):
                return
            if full_run:
                self._full_run_at = now_ist
                self._retry_symbols = set()
            elif repair_due:
                # Newer minutes are still queued for writing; refetching them
                # would collide with the live writer.
                through = self._repair_through
                repair_end = min(through, now_ist - _REPAIR_DELAY) + timedelta(minutes=1)
                self._repair_at = (
                    through + _REPAIR_DELAY if through >= repair_end else None
                )
                # This run repairs the older minutes: only newer losses still wait.
                self._repair_lost = {
                    symbol: lost
                    for symbol, lost in self._repair_lost.items()
                    if lost >= repair_end
                }
                if retry_at is None:
                    end = repair_end
            if self._is_large(symbols):
                self._prev_large_run_at = self._large_run_at
                self._large_run_at = now_ist
        self._start_catchup(end, symbols)

    def _run_catchup(
        self, now_ist: datetime, symbols: set[str] | None = None
    ) -> None:
        catchup_end = to_ist_naive(now_ist)
        with self._lock:
            self._state = "catching_up"
            self._catchup_started_at = catchup_end.isoformat()
        holidays = set(NSE_HOLIDAYS)
        start_ist = catchup_end - timedelta(days=self._catchup_lookback_days)
        active_instruments = self._instruments
        try:
            from tradex_market_data.symbol_resolve import resolve_universe_symbols

            resolved = resolve_universe_symbols(self._broker, self._instruments)
            if resolved.ok:
                active_instruments = list(resolved.ok)
        except Exception as exc:  # noqa: BLE001 — fallback to raw instruments
            log.warning("live_sync: symbol resolution skipped (%s)", exc)
        if symbols is not None:
            active_instruments = [
                inst for inst in active_instruments if inst.symbol in symbols
            ]

        svc = SyncService(
            self._broker,
            self._store,
            SyncConfig(
                timeframe="1m",
                batch_size=20,
                max_workers=4,
                tail_days=min(5, self._catchup_lookback_days),
                budget_seconds=self._catchup_budget_s,
            ),
            broker_name=self._broker_name,
        )
        try:
            if self._delta_store is not None:
                prior_days = [
                    d
                    for d in self._delta_store.uncompacted_days()
                    if d < catchup_end.date()
                ]
                if prior_days:
                    self._compact_days(prior_days)
            if active_instruments:
                with sync_lock(datalake_root()):
                    report = svc.converge(
                        active_instruments, start_ist, catchup_end, holidays=holidays
                    )
            else:
                report = SyncReport(requested=0, fetched=0, written=0, converged=True)
            benchmarks_written, benchmark_error = self._run_benchmark_catchup(
                catchup_end
            )
            if (
                self._delta_store is not None
                and symbols is None
                and catchup_end.time() >= _CLOSE_RUN
            ):
                due_days = [
                    d
                    for d in self._delta_store.uncompacted_days()
                    if d <= catchup_end.date()
                ]
                if due_days:
                    self._compact_days(due_days)
            cutoff = last_closed(catchup_end, holidays, svc.last_1m)
            summary = {
                "requested": report.requested,
                "fetched": report.fetched,
                "written": report.written,
                "benchmarks_written": benchmarks_written,
                "skipped_count": len(report.skipped),
                "failed_count": len(report.failed),
                "converged": report.converged and benchmark_error is None,
                "elapsed_s": round(report.elapsed_s, 2),
            }
            errors: list[str] = []
            retry_symbols: set[str] | None = set()
            if not report.converged:
                retry_symbols = set(report.failed) or symbols
                errors.append(
                    f"catchup_incomplete: {len(report.failed)} failed"
                )
            if benchmark_error is not None:
                errors.append(benchmark_error)
            finished = to_ist_naive(self._clock())
            if errors:
                retry_at = self._next_retry(finished)
                with self._lock:
                    self._catchup_finished_at = finished.isoformat()
                    self._catchup_report = summary
                    self._catchup_retry_at = retry_at
                    self._retry_symbols = retry_symbols
                    self._catchup_error = "; ".join(errors)
                log.warning(
                    "live_sync: catch-up did not converge (%s); retry at %s",
                    summary,
                    retry_at.isoformat(),
                )
                return
            with self._lock:
                self._catchup_finished_at = finished.isoformat()
                if symbols is None:
                    self._catchup_cutoff_ist = max(
                        cutoff, self._catchup_cutoff_ist or cutoff
                    )
                cutoff = self._catchup_cutoff_ist
                self._catchup_report = summary
                self._catchup_retry_at = None
                self._catchup_failures = 0
                self._catchup_error = None
            if (report.written > 0 or benchmarks_written > 0) and self._on_bars_written is not None:
                self._on_bars_written()
            log.info(
                "live_sync: catch-up complete (%s, cutoff=%s)", summary, cutoff
            )
        except SyncLocked as exc:
            finished = to_ist_naive(self._clock())
            retry_at = self._next_retry(finished)
            with self._lock:
                self._catchup_finished_at = finished.isoformat()
                self._catchup_retry_at = retry_at
                self._retry_symbols = symbols
                if self._is_large(symbols):
                    self._large_run_at = self._prev_large_run_at
                self._catchup_error = f"sync_locked: {exc}"
            log.warning("live_sync: startup catch-up locked (%s)", exc)
        except Exception as exc:  # noqa: BLE001 — keep polling alive
            finished = to_ist_naive(self._clock())
            retry_at = self._next_retry(finished)
            with self._lock:
                self._catchup_finished_at = finished.isoformat()
                self._catchup_retry_at = retry_at
                self._retry_symbols = symbols
                self._catchup_error = f"catchup_failed: {exc}"
            log.warning("live_sync: startup catch-up failed: %s", exc, exc_info=True)

    def _submit_flush(self, rows: list[dict[str, Any]]) -> None:
        with self._lock:
            cutoff = self._catchup_cutoff_ist
        if cutoff is not None:
            rows = [r for r in rows if r["timestamp"] > cutoff]
        if not rows:
            return
        incomplete = [r for r in rows if r.get("volume") is None]
        if incomplete:
            skipped = max(r["timestamp"] for r in incomplete)
            with self._lock:
                self._bars_skipped_incomplete += len(incomplete)
            self._schedule_repair(skipped, {r["symbol"] for r in incomplete})
        rows = [r for r in rows if r.get("volume") is not None]
        if not rows:
            return
        df = rows_to_frame(rows)
        with self._lock:
            if len(self._pending_flushes) >= _MAX_PENDING_BATCHES:
                self._bars_rejected += len(df)
                self._write_error = (
                    f"flush_queue_full: dropped {len(df)} bars"
                )
                log.warning(
                    "live_sync: flush queue full; dropped %d bars", len(df)
                )
                return
            self._pending_flushes.append((df, 0, None))
            self._bars_pending += len(df)
        self._kick_flush()

    def _kick_flush(self) -> None:
        with self._lock:
            if self._flush_scheduled or not self._pending_flushes:
                return
            _df, _attempts, next_attempt = self._pending_flushes[0]
            if next_attempt is not None:
                now = to_ist_naive(self._clock())
                if now < next_attempt:
                    return
            self._flush_scheduled = True
            ex = self._flush_executor
            if ex is not None:
                self._flush_futures = [f for f in self._flush_futures if not f.done()]
                try:
                    self._flush_futures.append(ex.submit(self._drain_pending))
                except RuntimeError as exc:
                    self._flush_scheduled = False
                    self._write_error = f"bar_flush_failed: {exc}"
                return
        self._drain_pending()

    def _drain_pending(self) -> None:
        try:
            while True:
                with self._lock:
                    if not self._pending_flushes:
                        return
                    df, attempts, next_attempt = self._pending_flushes[0]
                    if next_attempt is not None:
                        now = to_ist_naive(self._clock())
                        if now < next_attempt:
                            return
                    if len(self._pending_flushes) > 1:
                        frames, counts, _ = zip(*self._pending_flushes, strict=True)
                        df = pd.concat(frames, ignore_index=True)
                        attempts = max(counts)
                        self._pending_flushes[:] = [(df, attempts, None)]
                    cutoff = self._catchup_cutoff_ist
                try:
                    rows = df if cutoff is None else df[df["timestamp"] > cutoff]
                    if not rows.empty:
                        rows = self._drop_stored(rows)
                except Exception as exc:  # noqa: BLE001 — retried like a failed write
                    with self._lock:
                        self._write_error = f"bar_flush_failed: {type(exc).__name__}"
                    log.warning(
                        "live_sync: stored-bar check failed: %s", type(exc).__name__
                    )
                    finished = False
                else:
                    finished = self._write_rows(rows)
                lost = None
                with self._lock:
                    if not self._pending_flushes:
                        continue
                    if finished:
                        self._pending_flushes.pop(0)
                        self._bars_pending = max(
                            0, self._bars_pending - len(df)
                        )
                    else:
                        attempts += 1
                        if attempts < _MAX_FLUSH_ATTEMPTS:
                            now = to_ist_naive(self._clock())
                            delay = min(60, 5 * 2 ** (attempts - 1))
                            self._pending_flushes[0] = (
                                df,
                                attempts,
                                now + timedelta(seconds=delay),
                            )
                            return
                        self._pending_flushes.pop(0)
                        self._bars_pending = max(
                            0, self._bars_pending - len(df)
                        )
                        self._bars_rejected += len(df)
                        self._write_error = (
                            f"bar_flush_failed: retries exhausted after "
                            f"{attempts} attempts: {self._write_error}"
                        )
                        lost = df["timestamp"].max()
                if lost is not None:  # outside the lock: _schedule_repair takes it
                    self._schedule_repair(lost.to_pydatetime(), set(df["symbol"]))
        finally:
            with self._lock:
                self._flush_scheduled = False

    def _write_rows(self, df: pd.DataFrame) -> bool:
        if df.empty:
            return True
        if self._delta_store is not None:
            try:
                written = self._delta_store.append_minute(df)
            except Exception as exc:  # noqa: BLE001 — surface on status, keep running
                with self._lock:
                    self._write_error = f"bar_flush_failed: {exc}"
                log.warning("live_sync: delta flush failed: %s", exc, exc_info=True)
                return False
            with self._lock:
                if written > 0:
                    self._bars_written_total += int(written)
                    latest_ts = pd.to_datetime(df["timestamp"]).max()
                    if pd.notna(latest_ts):
                        self._last_bar_minute = latest_ts.isoformat()
                if self._write_error is not None and (
                    self._write_error.startswith("bar_flush_failed:")
                    and "retries exhausted" not in self._write_error
                ):
                    self._write_error = None
            if written > 0 and self._on_bars_written is not None:
                self._on_bars_written()
            return True
        try:
            written = self._store.upsert(df, conflict=CONFLICT_REJECT)
        except ConflictingObservationError as exc:
            report = exc.report
            accepted = int(report.rows_written) or self._write_unstored(df)
            if accepted is None:  # retried: no row is written or refused yet
                with self._lock:
                    self._write_error = "bar_flush_failed: conflict"
                return False
            rejected = int(report.conflicts) + int(report.rejected)
            latest_ts = pd.to_datetime(df["timestamp"]).max()
            with self._lock:
                if accepted > 0:
                    self._bars_written_total += accepted
                    if pd.notna(latest_ts):
                        self._last_bar_minute = latest_ts.isoformat()
                self._bars_rejected += rejected
                self._write_error = f"conflict: {exc}"
            if accepted > 0 and self._on_bars_written is not None:
                self._on_bars_written()
            log.warning("live_sync: conflict while flushing 1m bar: %s", exc)
            return True
        except Exception as exc:  # noqa: BLE001 — surface on status, keep running
            with self._lock:
                self._write_error = f"bar_flush_failed: {exc}"
            log.warning("live_sync: bar flush failed: %s", exc, exc_info=True)
            return False
        with self._lock:
            if written > 0:
                self._bars_written_total += int(written)
                latest_ts = pd.to_datetime(df["timestamp"]).max()
                if pd.notna(latest_ts):
                    self._last_bar_minute = latest_ts.isoformat()
            if self._write_error is not None and (
                self._write_error.startswith("bar_flush_failed:")
                and "retries exhausted" not in self._write_error
            ):
                self._write_error = None
        if written > 0 and self._on_bars_written is not None:
            self._on_bars_written()
        return True

    def _collect_quotes(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        quotes: dict[str, dict[str, Any]] = {}
        errors: dict[str, dict[str, Any]] = {}
        for source, ids in self._quote_groups:
            try:
                # Own bench: a failing UI quote call must not stop the live poll.
                res = self._quote_service.quotes(
                    ids, broker=source, pin=True, health_key="live_sync"
                )
            except Exception as exc:  # noqa: BLE001 — keep other source healthy
                errors[ids[0]] = {"code": "quote_call_failed", "message": str(exc)}
                continue
            group_quotes = res.get("quotes") if isinstance(res, dict) else {}
            if not isinstance(group_quotes, dict):
                group_quotes = {}
            group_errors = res.get("errors") if isinstance(res, dict) else {}
            if isinstance(group_errors, dict):
                errors.update(group_errors)
            for iid, payload in group_quotes.items():
                actual = str(payload.get("broker") or "").strip().lower()
                if not actual:
                    errors[iid] = {
                        "code": "provider_missing",
                        "message": f"quote for {iid} has no broker identity",
                    }
                    continue
                if actual != source:
                    errors[iid] = {
                        "code": "provider_mismatch",
                        "message": f"expected {source}, got {actual}",
                    }
                    continue
                quotes[iid] = payload
        return quotes, errors

    def _poll_once(self) -> None:
        quotes, errors = self._collect_quotes()
        received_at = to_ist_naive(self._clock())
        with self._lock:
            self._last_quote_poll_at = received_at.isoformat()
            self._last_quote_count = len(quotes)
            self._last_quote_error_count = len(errors)
            if errors:
                self._quote_error = f"quote_errors: {len(errors)}"
            else:
                self._quote_error = None
        if not quotes and errors:
            log.warning(
                "live_sync: quote poll returned no quotes with %d error(s)",
                len(errors),
            )
        # A source that returned nothing leaves holes no incomplete bar reports.
        silent = [
            source
            for source, ids in self._quote_groups
            if not any(iid in quotes for iid in ids)
        ]
        if silent:
            silent_ids = {
                iid for source, ids in self._quote_groups if source in silent for iid in ids
            }
            self._schedule_repair(
                received_at.replace(second=0, microsecond=0),
                {
                    inst.symbol
                    for inst in self._instruments
                    if str(inst.instrument_id) in silent_ids
                },
            )
        # Said once per outage, not every poll.
        if silent and silent != self._silent_sources:
            log.warning(
                "live_sync: no quotes from %s, history will be refetched: %s",
                ", ".join(silent),
                "; ".join(sorted({str(e.get("message")) for e in errors.values()})[:3]),
            )
        self._silent_sources = silent
        if received_at.time() < MARKET_CLOSE:
            completed = self._aggregator.ingest(quotes, received_at)
        else:
            completed = self._aggregator.flush_due(received_at, force_all=True)
        if completed:
            self._submit_flush(completed)

    def _run_loop(self) -> None:
        boot_ist = to_ist_naive(self._clock())
        with self._lock:
            self._full_run_at = boot_ist
            if self._is_large(None):
                self._prev_large_run_at = self._large_run_at
                self._large_run_at = boot_ist
        self._start_catchup(boot_ist)
        session_day = boot_ist.date()
        while not self._stop_event.is_set():
            now_ist = to_ist_naive(self._clock())
            self._kick_flush()
            self._maybe_retry_catchup(now_ist)
            if self._is_live_session(now_ist):
                if now_ist.date() != session_day:
                    session_day = now_ist.date()
                    self._aggregator.reset()
                with self._lock:
                    self._state = "live"
                started = datetime.now()
                try:
                    self._poll_once()
                except Exception as exc:  # noqa: BLE001 — transient broker/network failure
                    with self._lock:
                        self._quote_error = f"quote_poll_failed: {exc}"
                    log.warning("live_sync: 5s quote poll failed: %s", exc)
                elapsed = (datetime.now() - started).total_seconds()
                self._stop_event.wait(max(0.2, self._poll_interval_s - elapsed))
            else:
                due = self._aggregator.flush_due(now_ist, force_all=True)
                if due:
                    self._submit_flush(due)
                with self._lock:
                    self._state = "waiting_market"
                self._stop_event.wait(15.0)
