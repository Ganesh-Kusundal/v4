"""Parallel history fetcher — concurrent single-broker fetch with auto-chunk.

One broker per fetcher. Long intraday ranges are auto-chunked (Dhan 90d /
Upstox 30d) and stitched. No failover, no clipped-tail merge — those
lived here when multi-broker sync was the path; sync is Dhan-only now.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any

from tradex_config.broker_limits import BROKER_LIMITS
from tradex_domain import MultiBucketRateLimiter, RateLimitConfig
from tradex_domain.enums import Timeframe
from tradex_domain.errors import is_local_refusal
from tradex_domain.instruments import Instrument
from tradex_domain.market import HistoricalSeries
from tradex_domain.timeframe import TIMEFRAMES

log = logging.getLogger(__name__)

ACQUIRE_TIMEOUT_S = 30.0
# Longest total wait for one call: one Upstox minute window plus 5 s.
_MAX_BUDGET_WAIT_S = 65.0

# ponytail: cap kept small — log already truncates to 5; 100 is enough for
# postmortem context. Grow only if ops asks for full failure lists.
ERROR_LOG_CAP = 100


def _date_windows(
    start: datetime, end: datetime, *, max_days: int,
) -> list[tuple[datetime, datetime]]:
    """Split [start, end] into consecutive windows of at most max_days."""
    if max_days <= 0:
        return [(start, end)]
    out: list[tuple[datetime, datetime]] = []
    cur = start
    while cur < end:
        nxt = min(end, cur + timedelta(days=max_days))
        out.append((cur, nxt))
        cur = nxt
    if not out:
        return [(start, end)]
    return out


def _chunk_cap_for(timeframe: Timeframe | str, broker_name: str) -> int | None:
    """Return max window days if this brokerage+timeframe must be chunked."""
    tf = Timeframe(timeframe) if isinstance(timeframe, str) else timeframe
    if not TIMEFRAMES[tf.value]["intraday"]:
        return None
    if broker_name == "dhan":
        return BROKER_LIMITS.dhan_max_days
    return BROKER_LIMITS.upstox_max_days


def _cap_for_broker(broker: Any, broker_name: str, timeframe: Timeframe | str) -> int | None:
    """Chunk cap of the broker actually used (W1B T9).

    The adapter's own ``.limits.max_intraday_days`` (W1D per-broker shape)
    wins; the legacy combined fields are read by broker name for adapters
    that still expose the singleton shape; otherwise the name table above.
    """
    base = _chunk_cap_for(timeframe, broker_name)
    if base is None:
        return None
    limits = getattr(broker, "limits", None)
    if limits is None:
        return base
    cap = getattr(limits, "max_intraday_days", None)
    if cap is None:
        legacy = "dhan_max_days" if broker_name == "dhan" else "upstox_max_days"
        cap = getattr(limits, legacy, None)
    # isinstance guard: duck-typed doubles answer with mocks, not ints.
    return int(cap) if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0 else base


def default_workers(broker_name: str) -> int:
    """Provider-aware concurrency, from measurement (2026-12-13, 40 symbols).

    Dhan: a call takes 1.1-2.4s, so 2 workers reached ~1 req/s and never met
    the 4/s limiter; 8 reached it (3.2 req/s) but drew a 429, 12 gained nothing.
    6 sits at the limiter with margin. Upstox answers in ~0.1s and plateaus at
    ~14 req/s from 4 workers up.
    """
    if broker_name == "dhan":
        return 6
    return 4


def fetch_with_backoff(
    fetcher: ParallelHistoryFetcher,
    batch: list[Instrument],
    tf: Timeframe | str,
    c_start: datetime,
    c_end: datetime,
    *,
    batch_size: int = 20,
    max_retries: int = 6,
    ranges: dict[str, list[tuple[datetime, datetime]]] | None = None,
    dead_symbols: set[str] | None = None,
    initial_backoff_s: float = 30.0,
    deadline: float | None = None,
) -> dict[str, HistoricalSeries]:
    """Fetch a batch with exponential backoff on rate-limit bursts."""
    pending = list(batch)
    merged: dict[str, HistoricalSeries] = {}
    backoff = initial_backoff_s
    zero_progress_streak = 0
    if dead_symbols is None:
        dead_symbols = set()
    for attempt in range(1, max_retries + 1):
        if not pending:
            break
        pending = [
            i for i in pending
            if str(i.instrument_id) not in dead_symbols
        ]
        if not pending:
            break
        # Public seam: doubles of fetch() need not know a private attribute.
        set_deadline = getattr(fetcher, "set_deadline", None)
        if callable(set_deadline):
            set_deadline(deadline)
        results, errors = fetcher.fetch(
            pending, tf, c_start, c_end, ranges=ranges,
        )
        merged.update(results)
        succeeded_ids = set(results.keys())
        still_pending = [
            inst for inst in pending
            if str(inst.instrument_id) not in succeeded_ids
        ]
        if not still_pending:
            break
        if len(still_pending) < len(pending):
            zero_progress_streak = 0
            backoff = initial_backoff_s
        else:
            zero_progress_streak += 1
            if zero_progress_streak >= 2:
                log.warning(
                    "fetch_with_backoff: no progress twice — giving up on "
                    "%d symbol(s)",
                    len(still_pending),
                )
                break
        if not _has_transient_errors(errors):
            log.warning(
                "fetch_with_backoff: permanent failures only — "
                "giving up on %d symbol(s)",
                len(still_pending),
            )
            dead_symbols.update(str(i.instrument_id) for i in still_pending)
            break
        if deadline is not None and time.monotonic() >= deadline:
            log.warning(
                "fetch_with_backoff: budget exhausted — giving up on %d symbol(s)",
                len(still_pending),
            )
            break
        sleep_for = backoff
        if deadline is not None:
            sleep_for = min(backoff, max(0.0, deadline - time.monotonic()))
        log.warning(
            "fetch_with_backoff: rate-limited (attempt %d/%d) — sleeping %.1fs",
            attempt, max_retries, sleep_for,
        )
        if sleep_for > 0:
            time.sleep(sleep_for)
        backoff = min(backoff * 2, 480.0)
        pending = still_pending
    return merged


def _is_transient_error(error_msg: str) -> bool:
    permanent_markers = (
        "empty stitched",
        "empty series",
        "empty failover",
        # A broker that cannot serve history at all (PaperBroker) will never
        # start serving it; retrying it with backoff burns the whole budget.
        "no historical data source",
        "not implemented",
    )
    if any(m in error_msg for m in permanent_markers):
        return False
    return True


def _has_transient_errors(errors: list[str]) -> bool:
    return any(_is_transient_error(e) for e in errors)


class ParallelHistoryFetcher:
    """Fetch historical data for many instruments concurrently from one broker.

    Parameters
    ----------
    brokers : dict[str, Any]
        Exactly one named broker adapter, e.g. ``{"dhan": dhan_broker}``.
    max_workers : int
        Concurrent fetch threads.
    rate_limiter : MultiBucketRateLimiter | None
        Optional override; default uses the broker's ``.rate_limiter`` or a
        provider table built from the dict key.
    """

    def __init__(
        self,
        brokers: dict[str, Any],
        max_workers: int = 4,
        rate_limiter: MultiBucketRateLimiter | None = None,
    ) -> None:
        if len(brokers) != 1:
            raise ValueError(
                "ParallelHistoryFetcher requires exactly one broker "
                f"(got {sorted(brokers)!r})"
            )
        self._brokers = brokers
        self._broker_name, self._broker = next(iter(brokers.items()))
        self._max_workers = max_workers
        self._rate_limiter = rate_limiter
        self._explicit_limiter = rate_limiter is not None
        self._limiters: dict[str, Any] = {}
        self._prefetch_gate: dict[str, bool] = {}
        self._deadline: float | None = None

        name, broker = self._broker_name, self._broker
        if rate_limiter is not None:
            self._limiters[name] = rate_limiter
            self._prefetch_gate[name] = True
        else:
            shared = getattr(broker, "rate_limiter", None)
            if shared is not None:
                self._limiters[name] = shared
                self._prefetch_gate[name] = False
            else:
                self._limiters[name] = MultiBucketRateLimiter(default=RateLimitConfig())
                self._prefetch_gate[name] = True

    def _maybe_acquire(self, inst_id: str) -> None:
        if not self._prefetch_gate.get(self._broker_name, True):
            return
        limiter = self._limiters[self._broker_name]
        if not limiter.acquire("historical", timeout=ACQUIRE_TIMEOUT_S):
            # T4: a gate timeout is a failed symbol, not a silent pass —
            # proceeding anyway would hammer a throttling venue and then
            # report the resulting error as a broker failure. Raising here
            # lands the symbol in fetch()'s per-instrument errors (and,
            # via fetch_with_backoff's transient retry, in sync's failed
            # set if it persists).
            raise TimeoutError(
                f"rate_limit_gate_timeout: {inst_id} via {self._broker_name}"
            )

    def set_deadline(self, deadline: float | None) -> None:
        """Set the wall-clock deadline used by this fetch (public seam)."""
        self._deadline = deadline

    def fetch(
        self,
        instruments: list[Instrument],
        timeframe: Timeframe | str,
        start: datetime,
        end: datetime,
        ranges: dict[str, list[tuple[datetime, datetime]]] | None = None,
    ) -> tuple[dict[str, HistoricalSeries], list[str]]:
        """Fetch history for all instruments from the sole broker.

        Returns ``(results, errors)`` keyed by instrument_id.
        """
        if not instruments:
            return {}, []
        if isinstance(timeframe, str):
            timeframe = Timeframe(timeframe)
        self._timeframe = timeframe
        self._req_start, self._req_end = start, end

        days = (end - start).days
        cap = _cap_for_broker(self._broker, self._broker_name, timeframe)
        if cap is not None and days > cap:
            log.info(
                "ParallelHistoryFetcher: auto-chunking %d-day %s into %d-day windows",
                days, timeframe, cap,
            )
        log.info(
            "ParallelHistoryFetcher: %d instruments (%d ranged), %d days, broker=%s",
            len(instruments), len(ranges or {}), days, self._broker_name,
        )

        def _windows_for(inst: Instrument) -> list[tuple[datetime, datetime]] | None:
            max_days = _cap_for_broker(self._broker, self._broker_name, self._timeframe)
            inst_ranges = (ranges or {}).get(str(inst.instrument_id))
            if inst_ranges is not None:
                md = max_days or 0
                return [
                    w for r_start, r_end in inst_ranges
                    for w in _date_windows(r_start, r_end, max_days=md)
                ]
            if max_days and days > max_days:
                return _date_windows(start, end, max_days=max_days)
            return None

        results: dict[str, HistoricalSeries] = {}
        lock = threading.Lock()
        errors: list[str] = []

        def _fetch_one(inst: Instrument) -> None:
            try:
                if self._deadline is not None and time.monotonic() >= self._deadline:
                    return
                windows = _windows_for(inst)
                if windows is not None:
                    series = self._stitch_windows(inst, windows)
                    if series is None or not series.candles:
                        raise RuntimeError(
                            f"{self._broker_name}: empty stitched series "
                            f"for {inst.instrument_id}"
                        )
                else:
                    self._maybe_acquire(str(inst.instrument_id))
                    series = self._history_within_budget(inst, start, end)
                    if series is None or not series.candles:
                        raise RuntimeError(
                            f"{self._broker_name}: empty series for {inst.instrument_id}"
                        )
                with lock:
                    results[str(inst.instrument_id)] = series
            except Exception as exc:
                with lock:
                    if len(errors) < ERROR_LOG_CAP:
                        errors.append(f"{inst.instrument_id}: {exc}")

        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            futures = [pool.submit(_fetch_one, inst) for inst in instruments]
            for f in as_completed(futures):
                f.result()

        if errors:
            log.warning("ParallelHistoryFetcher: %d failures: %s", len(errors), errors[:5])
        log.info(
            "ParallelHistoryFetcher: %d/%d succeeded",
            len(results), len(instruments),
        )
        return results, errors

    def _history_within_budget(
        self, inst: Instrument, ws: datetime, we: datetime,
    ) -> HistoricalSeries:
        """``history()``, waiting out our own rate limit instead of failing."""
        waited = 0.0
        while True:
            try:
                return self._broker.history(inst, self._timeframe, ws, we)
            except Exception as exc:
                wait = getattr(exc, "retry_after", 0.0)
                if not is_local_refusal(exc) or wait <= 0:
                    raise
                waited += wait
                if waited > _MAX_BUDGET_WAIT_S or (
                    self._deadline is not None and time.monotonic() + wait >= self._deadline
                ):
                    raise
                log.info(
                    "history: %s waits %.1fs for the rate budget", inst.instrument_id, wait
                )
                time.sleep(wait)

    def _stitch_windows(
        self,
        inst: Instrument,
        windows: list[tuple[datetime, datetime]],
    ) -> HistoricalSeries | None:
        stitched: list = []
        for ws, we in windows:
            if self._deadline is not None and time.monotonic() >= self._deadline:
                break
            self._maybe_acquire(str(inst.instrument_id))
            part = self._history_within_budget(inst, ws, we)
            if part is not None and part.candles:
                stitched.extend(part.candles)
        if not stitched:
            return None
        seen: set = set()
        deduped: list = []
        for c in sorted(stitched, key=lambda x: x.timestamp):
            if c.timestamp not in seen:
                seen.add(c.timestamp)
                deduped.append(c)
        return HistoricalSeries(
            instrument=inst, timeframe=self._timeframe, candles=deduped,
            start=self._req_start, end=self._req_end,
        )

    @property
    def broker_names(self) -> list[str]:
        return [self._broker_name]


__all__ = [
    "ParallelHistoryFetcher",
    "default_workers",
    "fetch_with_backoff",
]
