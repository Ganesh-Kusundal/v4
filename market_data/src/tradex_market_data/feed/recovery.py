"""Feed recovery orchestration after a broker socket reconnect.

A reconnect only proves the socket is up. It does not prove the local view of
the tape is continuous: ticks and closed bars can be missing for the whole
disconnect window. This module owns the fail-closed sequence that turns a live
stream back into READY:

1. mark the feed ``RESYNCHRONIZING`` (never READY) and remember the last
   accepted event timestamp;
2. fetch history for every subscribed instrument from the last closed bar
   (or the last accepted event) through now;
3. de-duplicate the recovered closed bars and count any missing bars;
4. hand the reconciled bars to the seeding hook;
5. publish ``FeedRecovered`` and only then transition to READY.

If history cannot be fetched or the replay proves a hole larger than the
configured allowance, recovery fails and the feed goes ``HALTED`` — the
session keeps rejecting live orders instead of trading a blind book.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from tradex_domain.enums import Timeframe
from tradex_domain.events import FeedRecovered
from tradex_domain.market_calendar import (
    IST,
    MARKET_CLOSE,
    MARKET_OPEN,
    NSE_HOLIDAYS_2026,
    NSETradingCalendar,
)
from tradex_domain.timeframe import bucket_seconds, candle_epoch, interval_seconds

from tradex_market_data.feed.readiness import FeedReadiness

log = logging.getLogger(__name__)

#: Default cold-start recovery window when neither a last closed bar nor a last
#: accepted event is known: one day of bars, from the canonical registry.
_LOOKBACK_SECONDS = float(bucket_seconds(Timeframe.D1))

#: Default tolerance, in bars, for a hole between the last accepted bar and the
#: first replayed one. Non-zero so the fail-closed contract holds without
#: configuration, and set above the largest hole a healthy venue produces: Dhan's
#: NSE 1m series stops at 15:14, so the last 15 minutes of every session are
#: structurally unavailable (CLAUDE.md, "Venue ceilings"). Below 15 the feed
#: would HALT on the known tail and never recover.
#:
#: ponytail: one flat allowance for the whole session, so it cannot tell a
#: structural session-edge hole from an interior one. That distinction is the
#: upgrade path -- ``GapDetector.scan()`` already classifies edge-only
#: shortfalls, and the ceiling here is that a 20-bar interior hole and a
#: 20-bar tail hole are treated alike.
_DEFAULT_MAX_MISSING_BARS = 20


@runtime_checkable
class HistoryProvider(Protocol):
    """Source of closed bars used to re-seed a reconnecting feed."""

    def fetch_bars(
        self,
        instrument: Any,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> Any:
        """Return an iterable of bars (``Candle`` or ``BarFrame``) for the window.

        ``start`` is required: the only production caller derives it from
        ``_start_for``, which always returns a real ``datetime``, and every
        concrete provider forwards it to an API that needs a bound.
        """
        ...


@dataclass(frozen=True, slots=True)
class FeedRecoveryOutcome:
    """Result of one recovery attempt."""

    ok: bool
    generation: int = 0
    instruments: tuple[str, ...] = ()
    bars_replayed: int = 0
    missing_bars: int = 0
    recovered_through: datetime | None = None
    error: str | None = None
    duration_seconds: float = 0.0



def _bar_epoch(bar: Any) -> int | None:
    """Extract the chart epoch (UTC seconds of the IST bucket) from a bar.

    A `BarFrame` already carries that epoch in ``time``. A `Candle` carries
    a wall-clock ``timestamp`` — tz-naive IST exactly as the parquet lake
    stores it (the sole production provider's shape), or aware — and the
    one canonical conversion for both is
    :func:`tradex_domain.timeframe.candle_epoch`. Reading a naive stamp as
    UTC instead would shift every recovered bar by +19800s against the
    recovery instant, the anchors and live frames, silently defeating the
    tail gate and inflating head gaps (Task 10 fix round 1).
    """
    time_value = getattr(bar, "time", None)
    if isinstance(time_value, (int, float)):
        return int(time_value)
    ts = getattr(bar, "timestamp", None)
    if isinstance(ts, datetime):
        return candle_epoch(ts)
    return None


def _bar_instrument(bar: Any) -> str:
    instrument = getattr(bar, "instrument", None)
    if instrument is None:
        return ""
    iid = getattr(instrument, "instrument_id", instrument)
    return str(iid)


def _bar_timeframe(bar: Any, default: str) -> str:
    tf = getattr(bar, "timeframe", None)
    if tf is None:
        return default
    return str(getattr(tf, "value", tf))


_CALENDAR = NSETradingCalendar(set(NSE_HOLIDAYS_2026))
_SESSION_OPEN = MARKET_OPEN.hour * 3600 + MARKET_OPEN.minute * 60
_SESSION_CLOSE = MARKET_CLOSE.hour * 3600 + MARKET_CLOSE.minute * 60


def _grid_between(lo: int, hi: int, step: int) -> int:
    """Bucket starts strictly between epochs ``lo`` and ``hi`` inside NSE sessions.

    Overnight, weekend and holiday time holds no bars, so it is never missing.
    Buckets sit on the session-open grid. Daily and wider timeframes have no
    intraday session to clip to, so they keep plain wall-clock arithmetic.
    """
    if step >= 86400:
        return max(0, (hi - lo) // step - 1)
    total = 0
    day = datetime.fromtimestamp(lo, IST).date()
    last = datetime.fromtimestamp(max(lo, hi), IST).date()
    while day <= last:
        if _CALENDAR.is_trading_day(day):
            base = int(datetime(day.year, day.month, day.day, tzinfo=IST).timestamp())
            first = max(base + _SESSION_OPEN, lo + 1)
            final = min(base + _SESSION_CLOSE - 1, hi - 1)
            # ceil to the next grid start at or after ``first``
            k = -(-(first - base - _SESSION_OPEN) // step)
            top = base + _SESSION_OPEN + k * step
            if top <= final:
                total += (final - top) // step + 1
        day += timedelta(days=1)
    return total


class FeedRecoveryCoordinator:
    """Runs the fail-closed reconnect recovery sequence for one feed.

    Parameters
    ----------
    feed:
        ``MarketFeed`` — used for its supervisor, subscribed instruments and
        (optionally) re-subscription.
    history_provider:
        Bars source. When ``None`` every recovery attempt fails closed: a
        reconnect that cannot replay history cannot prove continuity.
    on_history:
        Seeding hook called with the de-duplicated, sorted recovered bars so
        the bar aggregator can be primed instead of starting from a hole.
    bus:
        Optional reactive bus; ``FeedRecovered`` is published on success.
    timeframe:
        Default timeframe when a bar carries none.
    lookback_seconds:
        Window used when neither a last closed bar nor a last accepted event
        is known (cold start after a long outage).
    max_missing_bars:
        How many bars of hole recovery tolerates between the last accepted bar
        and the replayed series before it fails closed. ``0`` means every hole
        halts the feed; the default absorbs only holes smaller than a venue's
        structural one (see :data:`_DEFAULT_MAX_MISSING_BARS`). Must be >= 0.
    """

    def __init__(
        self,
        feed: Any,
        *,
        supervisor: FeedReadiness | None = None,
        history_provider: HistoryProvider | None = None,
        on_history: Callable[[tuple[Any, ...]], None] | None = None,
        bus: Any | None = None,
        timeframe: str = Timeframe.M1.value,
        lookback_seconds: float = _LOOKBACK_SECONDS,
        max_missing_bars: int = _DEFAULT_MAX_MISSING_BARS,
        metrics: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_missing_bars < 0:
            raise ValueError(
                f"max_missing_bars must be >= 0, got {max_missing_bars!r}"
            )
        self._feed = feed
        self._supervisor = supervisor
        self._history_provider = history_provider
        self._on_history = on_history
        self._bus = bus
        self._timeframe = str(timeframe)
        self._lookback_seconds = float(lookback_seconds)
        self._max_missing_bars = int(max_missing_bars)
        self._metrics = metrics
        self._clock = clock or (lambda: datetime.now(UTC))
        self._closed_bars: dict[str, Any] = {}
        self._tape: frozenset[Any] | None = None
        self._lock = threading.RLock()

    # -- state fed by the live path -----------------------------------------

    def set_on_history(
        self, on_history: Callable[[tuple[Any, ...]], None] | None
    ) -> None:
        """Bind the history seeding hook after construction.

        The composition root builds this coordinator inside the live-feed
        bundle, before the session bar aggregator exists, so the hook cannot
        always be a constructor argument. ``boot()`` binds it to the
        aggregator's recovered-bar ingest immediately after wiring bar
        aggregation -- still before the feed's cold start or the stale
        monitor can trigger a recovery -- which is what makes this a wiring
        seam rather than a constructor reshape.
        """
        self._on_history = on_history

    def set_tape(self, instruments: Iterable[Any] | None) -> None:
        """Name the instruments whose bars something trades on.

        Recovery reads history for these only. ``None`` (the default) means
        every subscribed instrument; an empty tape means nothing consumes the
        bars, so a recovery succeeds without reading any history.
        """
        self._tape = (
            None
            if instruments is None
            else frozenset(inst.instrument_id for inst in instruments)
        )

    @property
    def nothing_to_recover(self) -> bool:
        """Whether no subscribed instrument is on the traded tape."""
        return self._tape is not None and not self._on_tape(
            self._subscribed_instruments()
        )

    def on_tape(self, instrument: Any) -> bool:
        """Whether *instrument* is on the traded tape."""
        return bool(self._on_tape((instrument,)))

    def record_closed_bar(self, frame: Any) -> None:
        """Remember the newest closed bar so recovery knows where to resume.

        A forming frame is not a closed bar: the bar aggregator's frame hook
        sees every frame, and recording the forming bucket's start as the
        last closed bar would start the next recovery inside a minute that
        never closed.
        """
        if getattr(frame, "closed", True) is False:
            return
        # `_bar_instrument`, not `str(frame.instrument)`: a Candle's
        # instrument is the domain object, whose str() is a dataclass repr,
        # not the instrument id every lookup here keys on.
        iid = _bar_instrument(frame)
        epoch = _bar_epoch(frame)
        if not iid or epoch is None:
            return
        with self._lock:
            previous = self._closed_bars.get(iid)
            if previous is None or epoch >= (_bar_epoch(previous) or 0):
                self._closed_bars[iid] = frame

    def last_closed_bar(self, instrument_id: Any) -> Any | None:
        """The newest closed bar recorded for *instrument_id*, if any."""
        with self._lock:
            return self._closed_bars.get(str(instrument_id))

    @staticmethod
    def _capture_epoch(
        supervisor: Any, epoch: int | None, generation: int | None
    ) -> tuple[int | None, int]:
        """Capture ``(epoch, generation)`` for one recovery attempt.

        A supplied epoch (minted by the claiming caller) wins. Otherwise,
        if a recovery is already in flight (RESYNCHRONIZING with a live
        epoch) adopt it; else mint a fresh epoch via ``recovery_started``.
        Duck-typed supervisors without the epoch API keep ``epoch=None`` and
        are gated on the captured generation instead.
        """
        if supervisor is None:
            return epoch, int(generation or 0)
        if epoch is None:
            current = getattr(supervisor, "current_epoch", None)
            adopted = current() if callable(current) else None
            if isinstance(adopted, int):
                epoch = adopted
            else:
                started = getattr(supervisor, "recovery_started", None)
                result = started() if callable(started) else None
                if isinstance(result, int):
                    epoch = result
        if generation is None:
            generation = int(getattr(supervisor, "generation", 0) or 0)
        return epoch, int(generation)

    @staticmethod
    def _epoch_current(supervisor: Any, epoch: int | None, generation: int) -> bool:
        if supervisor is None:
            return True
        is_current = getattr(supervisor, "is_current", None)
        if callable(is_current):
            return bool(is_current(epoch))
        return int(getattr(supervisor, "generation", 0) or 0) == generation

    @staticmethod
    def _apply_success(
        supervisor: Any,
        epoch: int | None,
        *,
        last_event_at: datetime | None,
        recovered_through: datetime | None,
    ) -> bool:
        """Apply a success verdict iff the epoch still describes this attempt."""
        if supervisor is None:
            return True
        succeeded = getattr(supervisor, "recovery_succeeded", None)
        if not callable(succeeded):
            return True
        try:
            result = succeeded(
                last_event_at=last_event_at,
                recovered_through=recovered_through,
                epoch=epoch,
            )
        except TypeError:
            # Duck-typed supervisor from before the epoch API: the caller has
            # already re-checked currency, so apply its verdict plainly.
            result = succeeded(
                last_event_at=last_event_at,
                recovered_through=recovered_through,
            )
        return bool(getattr(result, "ok", True))

    @staticmethod
    def _apply_failure(supervisor: Any, epoch: int | None, message: str) -> bool:
        """Apply a failure verdict iff the epoch still describes this attempt."""
        if supervisor is None:
            return True
        failed = getattr(supervisor, "recovery_failed", None)
        if not callable(failed):
            return True
        try:
            result = failed(message, epoch=epoch)
        except TypeError:
            result = failed(message)
        return bool(getattr(result, "ok", True)) is False

    def _stale_outcome(
        self, supervisor: Any, epoch: int | None, generation: int, started: float
    ) -> FeedRecoveryOutcome:
        duration = max(0.0, time.monotonic() - started)
        log.warning(
            "feed recovery superseded by stop/disconnect/reconnect "
            "(epoch=%s generation=%s); discarding late verdict and side effects",
            epoch,
            generation,
        )
        return FeedRecoveryOutcome(
            ok=False,
            generation=int(getattr(supervisor, "generation", generation) or generation)
            if supervisor is not None
            else generation,
            error="recovery superseded: stop, disconnect or reconnect "
            "invalidated this attempt before it completed",
            duration_seconds=duration,
        )

    def recover(
        self, *, epoch: int | None = None, generation: int | None = None
    ) -> FeedRecoveryOutcome:
        """Run the fail-closed recovery sequence; return the outcome.

        3a: the epoch/generation are captured at attempt start (or supplied
        by a claimant that already minted them) and every side effect below
        - failure verdict, history seeding, closed-bar anchors, success
        verdict, FeedRecovered publish - is gated on the epoch still being
        current. A superseded attempt returns ``ok=False`` and touches
        nothing: it must not READY, HALT, seed or publish for a generation
        it no longer describes.
        """
        supervisor: FeedReadiness | None = self._supervisor or getattr(
            self._feed, "supervisor", None
        )
        started = time.monotonic()
        epoch, generation = self._capture_epoch(supervisor, epoch, generation)
        subscribed = self._subscribed_instruments()
        if not subscribed:
            return self._fail(supervisor, "no instruments subscribed", started, epoch, generation)
        instruments = self._on_tape(subscribed)
        names = tuple(str(getattr(i, "instrument_id", i)) for i in instruments)
        if instruments and self._history_provider is None:
            return self._fail(
                supervisor,
                "no history provider: a reconnect alone cannot prove tape continuity",
                started,
                epoch,
                generation,
            )
        last_event_at = getattr(supervisor, "last_event_at", None)
        end = self._clock()
        recovered: list[Any] = []
        errors: list[str] = []
        missing = 0
        worst = 0  # the allowance is per instrument, not shared by the universe
        worst_name = ""
        for inst in instruments:
            start = self._start_for(inst, last_event_at, end)
            try:
                bars = self._history_provider.fetch_bars(inst, self._timeframe, start, end)
            except Exception as exc:  # noqa: BLE001 - collected, then fail closed
                errors.append(f"{inst.instrument_id}: {exc}")
                continue
            deduped = self._dedupe(bars)
            recovered.extend(deduped)
            count = self._missing_between(inst, deduped, last_event_at, end)
            missing += count
            if count > worst:
                worst, worst_name = count, str(inst.instrument_id)
        if errors:
            return self._fail(supervisor, "; ".join(errors), started, epoch, generation)
        if instruments and not recovered and last_event_at is None:
            return self._fail(
                supervisor, "history replay returned no bars", started, epoch, generation
            )
        # Empty replay with a prior event: the tail count below is the gate
        # (an outage whose history came back empty proves every bucket since
        # the anchor is missing), so this falls through to the allowance
        # check exactly as before 3a.
        # F-43: the count is the gate, not a metric. A hole this wide means the
        # local view of the tape is discontinuous, and seeding the aggregator
        # from a discontinuous series would trade bars that never happened.
        if worst > self._max_missing_bars:
            return self._fail(
                supervisor,
                f"history replay proved {worst} missing bars for {worst_name} "
                f"({missing} in total), over the "
                f"allowance of {self._max_missing_bars}",
                started,
                epoch,
                generation,
            )
        recovered.sort(key=lambda bar: _bar_epoch(bar) or 0)
        recovered_through = last_event_at
        for bar in recovered:
            bar_epoch = _bar_epoch(bar)
            if bar_epoch is None:
                continue
            ts = datetime.fromtimestamp(bar_epoch, tz=UTC)
            if recovered_through is None or ts > recovered_through:
                recovered_through = ts
        # 3a gate: seeding, closed-bar anchors, the success verdict and the
        # FeedRecovered publish below are side effects of THIS attempt only.
        # If stop/disconnect/reconnect invalidated the epoch while history
        # was in flight, discard the replay wholesale.
        if not self._epoch_current(supervisor, epoch, generation):
            return self._stale_outcome(supervisor, epoch, generation, started)
        if recovered:
            if self._on_history is not None:
                try:
                    self._on_history(tuple(recovered))
                except Exception as exc:  # noqa: BLE001 - seeding is part of recovery
                    return self._fail(
                        supervisor, f"history seeding failed: {exc}", started, epoch, generation
                    )
            else:
                # No delivery sink is wired in this boot shape (live with
                # strategies unwired: no bar aggregator, no Candle consumer
                # — see startup._wire_bar_aggregation). The continuity gate
                # above still decides READY, but the recovered bars go
                # nowhere: say so at WARNING on every such recovery rather
                # than discarding them silently (Task 10 fix round 1, C1).
                log.warning(
                    "recovered bars discarded: no history hook wired in this "
                    "boot shape (%d bars replayed for %d instrument(s)); "
                    "recovery gates READY on continuity but nothing "
                    "delivers these bars to any aggregator/strategy",
                    len(recovered),
                    len(names),
                )
            # Recovered bars are now closed bars this process has seen: the
            # next recovery resumes after them instead of re-fetching and
            # re-counting the same window. Recorded whether or not a hook
            # delivered them — the anchor is a continuity fact, not a
            # delivery receipt.
            for bar in recovered:
                self.record_closed_bar(bar)
        # Re-check after seeding: the hook may have run long, or a disconnect
        # may have landed during it. The verdict below applies the epoch a
        # second time inside the supervisor, so a race here degrades to a
        # discarded success rather than a spurious READY.
        if not self._epoch_current(supervisor, epoch, generation):
            return self._stale_outcome(supervisor, epoch, generation, started)
        if not self._apply_success(
            supervisor,
            epoch,
            last_event_at=last_event_at,
            recovered_through=recovered_through,
        ):
            return self._stale_outcome(supervisor, epoch, generation, started)
        duration = max(0.0, time.monotonic() - started)
        self._record_success(duration, missing)
        if self._bus is not None:
            self._bus.publish(
                FeedRecovered(
                    generation=generation,
                    recovered_through=recovered_through,
                    instruments=names,
                    bars_replayed=len(recovered),
                    missing_bars=missing,
                )
            )
        log.info(
            "feed recovery complete: generation=%s instruments=%d bars=%d missing=%d",
            generation,
            len(names),
            len(recovered),
            missing,
        )
        return FeedRecoveryOutcome(
            ok=True,
            generation=generation,
            instruments=names,
            bars_replayed=len(recovered),
            missing_bars=missing,
            recovered_through=recovered_through,
            duration_seconds=duration,
        )

    # -- internals ----------------------------------------------------------

    def _subscribed_instruments(self) -> tuple[Any, ...]:
        snapshot = getattr(self._feed, "snapshot_instruments", None)
        if callable(snapshot):
            try:
                return tuple(snapshot())
            except Exception:  # noqa: BLE001 - treat as nothing to recover
                log.warning("feed instrument snapshot failed", exc_info=True)
        return ()

    def _on_tape(self, instruments: tuple[Any, ...]) -> tuple[Any, ...]:
        tape = self._tape
        if tape is None:
            return instruments
        return tuple(i for i in instruments if i.instrument_id in tape)

    def _start_for(
        self, inst: Any, last_event_at: datetime | None, end: datetime
    ) -> datetime:
        bar = self.last_closed_bar(getattr(inst, "instrument_id", inst))
        epoch = _bar_epoch(bar) if bar is not None else None
        if epoch is not None:
            return datetime.fromtimestamp(epoch, tz=UTC)
        if isinstance(last_event_at, datetime):
            return last_event_at
        return end - timedelta(seconds=self._lookback_seconds)

    def _dedupe(self, bars: Any) -> list[Any]:
        seen: set[tuple[str, str, int]] = set()
        out: list[Any] = []
        for bar in bars or ():
            epoch = _bar_epoch(bar)
            if epoch is None:
                continue
            key = (_bar_instrument(bar), _bar_timeframe(bar, self._timeframe), epoch)
            if key in seen:
                continue
            seen.add(key)
            out.append(bar)
        return out

    def _missing_between(
        self,
        inst: Any,
        bars: list[Any],
        last_event_at: datetime | None,
        end: datetime | None = None,
    ) -> int:
        # An unsupported timeframe means no grid to count gaps on — skip the
        # count (the old private helper's ``None`` path) rather than fail a
        # recovery that history itself may have made continuous.
        try:
            step = interval_seconds(self._timeframe)
        except ValueError:
            return 0
        end_epoch: int | None = None
        if isinstance(end, datetime):
            aware = end if end.tzinfo is not None else end.replace(tzinfo=UTC)
            end_epoch = int(aware.timestamp())

        def _tail(last_epoch: int | None) -> int:
            # Buckets after ``last_epoch`` that should have CLOSED by ``end``:
            # a bucket starting at ``end`` itself is still forming, so it is
            # not missing -- only starts at or before ``end - step`` count.
            if end_epoch is None or last_epoch is None:
                return 0
            return _grid_between(last_epoch, end_epoch - step + 1, step)

        anchor_epoch: int | None = None
        bar = self.last_closed_bar(getattr(inst, "instrument_id", inst))
        if bar is not None:
            anchor_epoch = _bar_epoch(bar)
        if anchor_epoch is None and isinstance(last_event_at, datetime):
            aware = (
                last_event_at
                if last_event_at.tzinfo is not None
                else last_event_at.replace(tzinfo=UTC)
            )
            anchor_epoch = int(aware.timestamp()) // step * step
        if not bars:
            # An empty replay proves nothing about the tail: every bucket
            # that should have closed since the anchor is missing. (An
            # outage whose history came back empty is exactly this case.)
            return _tail(anchor_epoch)
        epochs = sorted({e for e in (_bar_epoch(b) for b in bars) if e is not None})
        if not epochs:
            return _tail(anchor_epoch)
        missing = 0
        if anchor_epoch is not None:
            missing += _grid_between(anchor_epoch, epochs[0], step)
        for previous, nxt in zip(epochs, epochs[1:]):
            missing += _grid_between(previous, nxt, step)
        missing += _tail(epochs[-1])
        return missing

    def _fail(
        self,
        supervisor: FeedReadiness | None,
        message: str,
        started: float,
        epoch: int | None = None,
        generation: int = 0,
    ) -> FeedRecoveryOutcome:
        # 3a: a superseded attempt's failure must not HALT the generation
        # that replaced it. _apply_failure returns False when the supervisor
        # rejected the verdict as stale; in that case record nothing (no
        # HALT, no failure metric for a verdict that never landed).
        applied = self._apply_failure(supervisor, epoch, message)
        if not applied:
            return self._stale_outcome(supervisor, epoch, generation, started)
        duration = max(0.0, time.monotonic() - started)
        if self._metrics is not None:
            self._metrics.counter("feed_recovery_failures_total").inc()
            self._metrics.histogram("feed_resync_duration_seconds").observe(duration)
        log.warning("feed recovery failed: %s", message)
        return FeedRecoveryOutcome(
            ok=False,
            generation=int(getattr(supervisor, "generation", 0) or 0),
            error=message,
            duration_seconds=duration,
        )

    def _record_success(self, duration: float, missing: int) -> None:
        if self._metrics is None:
            return
        self._metrics.histogram("feed_resync_duration_seconds").observe(duration)
        if missing:
            self._metrics.counter("feed_gaps_total").inc(missing)


class HistoryServiceHistoryProvider:
    """``HistoryProvider`` backed by ``HistoryService`` (W3B T7/T11).

    With a service bound, bars come from ``HistoryService.history(...,
    source="datalake")`` — the one history door (lake-first, TTL,
    single-flight). Without one (tests seeding a temp lake), it falls
    back to the lake loader over an explicit store.
    """

    def __init__(self, service: Any | None = None, *, store: Any | None = None) -> None:
        self._service = service
        self._store = store
        self._metrics: Any | None = None

    def fetch_bars(
        self,
        instrument: Any,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> tuple[Any, ...]:
        if self._service is not None:
            result = self._service.history(
                str(instrument.instrument_id),
                str(timeframe),
                start,
                end,
                source="datalake",
            )
            candles = getattr(result, "candles", None)
            if candles is None and isinstance(result, dict):
                return ()
            return tuple(candles or ())
        from tradex_market_data.market_provider import ParquetMarketProvider
        from tradex_market_data.parquet_storage import ParquetStorage
        from tradex_market_data.paths import DATALAKE_ROOT
        from tradex_market_data.window_loader import MarketWindowLoader

        store = self._store if self._store is not None else ParquetStorage(
            DATALAKE_ROOT, metrics=self._metrics
        )
        loader = MarketWindowLoader(provider=ParquetMarketProvider(store=store))
        series = loader.history(instrument, Timeframe(str(timeframe)), start, end)
        return tuple(getattr(series, "candles", ()) or ())


class ParquetHistoryProvider(HistoryServiceHistoryProvider):
    """Deprecated alias (W3B T7): use ``HistoryServiceHistoryProvider``.

    Kept importable for foreign tests/importers until INT repoints them;
    production boot binds a ``HistoryService`` explicitly.
    """

    def __init__(self, store: Any | None = None) -> None:
        super().__init__(None, store=store)


__all__ = [
    "FeedRecoveryCoordinator",
    "HistoryProvider",
    "HistoryServiceHistoryProvider",
    "ParquetHistoryProvider",
    "FeedRecoveryOutcome",
]

