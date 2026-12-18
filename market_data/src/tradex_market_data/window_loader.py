"""Canonical market-window loader — one door for history/backtest/replay.

Phase 3 of the simulation-architecture work. Chart history, chart backtest and
WS replay each used to resolve a ``(instrument, timeframe, start, end)`` window
independently: three copies of the datalake→broker fallback, three opinions
about empty-lake recovery, and no shared provenance. A parity claim across
those paths was therefore a hope rather than a check.

:class:`MarketWindowLoader` is the single resolution. Callers that need the
serialized chart shape, or a broker session, still own that concern — this
module returns domain candles and says where they came from.

Two doors, two questions
------------------------

* :meth:`MarketWindowLoader.load` / :meth:`MarketWindowLoader.history` are the
  **display** door: "what does this window look like". They may show a bar
  that is still forming, and they are deliberately *not* causal.
* :meth:`MarketWindowLoader.history_as_of` is the **decision** door: "what
  could a decision at *T* have seen". It clips the constituents against *T*
  before anything is aggregated and emits only buckets that are closed and
  fully qualified, so the answer cannot change when the lake later grows.

Known gap
---------

A D1 bucket is qualified against the *served* session grid — the venue's own
09:15 open and the last one-minute stamp the broker's intraday API serves
(15:14) — and it closes with the session, not at midnight. The qualified
session calendar itself (holidays, half-days, early closes) is card T06's
work and is not settled here: a day on which the venue shortened its session
would still be qualified by this grid. Weekly buckets are refused outright
for the same reason.

The recorded lake does not agree with one fixed session shape, and the
difference matters:

* most captures carry 374, 375 or 376 one-minute stamps a session, running to
  15:29 or 15:30 — past the served ceiling, some with flat zero-volume
  carry-forward bars on them and a closing print at the end;
* the late 2026 captures carry 360 stamps, ending at the served ceiling;
* some captures are genuinely cut short (196 and 289 stamps a session).

So a session is qualified when the minutes the grid *requires* are all
present, and the extra closing prints ride along in the aggregate instead of
disqualifying the day. A capture that stops short of the required minutes
produces no bar at all, which is the rule the December fixtures still pin.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from tradex_domain.enums import Timeframe
from tradex_domain.market import Candle, HistoricalSeries
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.ohlcv import aggregate_candles
from tradex_domain.research import MarketObservation, select_available_observations
from tradex_domain.timeframe import (
    bucket_seconds,
    bucket_wall_seconds,
    candle_epoch,
    from_wall_seconds,
    to_wall_seconds,
)
from tradex_domain.timezones import IST_ZONE

from tradex_market_data.market_provider import (
    ParquetMarketProvider,
    bucket_close,
    bucket_slots,
)
from tradex_market_data.paths import datalake_root

log = logging.getLogger(__name__)

#: Price adjustment of the datalake read: raw, unadjusted. The lake stores
#: what the venue sent; nothing in this path adjusts it. The value is part of
#: the decision cache identity, so a future adjusted read cannot be served
#: from an unadjusted entry.
ADJUSTMENT_POLICY = "unadjusted"

#: Completion policy of the decision path: a bucket is emitted only when every
#: 1-minute constituent it needs is available at the decision instant and the
#: bucket is closed. An incomplete bucket is omitted — never padded, never
#: zero-filled, never carried forward. The version rides in the cache identity
#: so a change of rule cannot be served from an entry built under the old one.
#:
#: ``v2`` is the subset rule: a bucket qualifies when the required minutes are
#: all present, and a capture that carries *more* minutes than the served
#: grid (the closing prints past the ceiling) still qualifies. ``v1`` demanded
#: that the recorded minutes be exactly the served grid, which discarded every
#: complete session that carried a closing print.
COMPLETION_POLICY = "qualified-closed-buckets/v2"

#: Bound on ``MarketWindowLoader._as_of_cache`` (LRU). One operator, one
#: process: a few hundred qualified windows is generous headroom.
_AS_OF_CACHE_MAX = 512


class MarketSource(StrEnum):
    """Where a resolved window's candles came from.

    Stated on every result so a caller that cares (parity gates, audit logs)
    does not have to re-derive it, and so a silent broker fallback cannot be
    mistaken for a datalake hit.
    """

    DATALAKE = "datalake"
    BROKER = "broker"
    NONE = "none"


@dataclass(frozen=True)
class MarketWindow:
    """Result of one window load.

    ``candles`` is empty only when ``source is MarketSource.NONE``. Provenance
    is never inferred by the caller — it travels with the data.
    """

    instrument: Any
    timeframe: Timeframe
    start: datetime
    end: datetime
    candles: tuple[Candle, ...]
    source: MarketSource
    # Set when a broker fallback was attempted and raised: an outage must not
    # be indistinguishable from a genuinely empty lake on the result.
    broker_error: str | None = None

    @property
    def empty(self) -> bool:
        return not self.candles


#: Optional broker-history callable: ``(instrument, tf, start, end) -> Sequence[Candle]``.
BrokerHistoryFn = Callable[[Any, Timeframe, datetime, datetime], Sequence[Candle]]


def _aware_ist(moment: datetime) -> datetime:
    """*moment* as an aware IST instant (a naive value is read as IST).

    The datalake's own stamps are naive IST, so a naive bound is already on
    the wall clock the buckets sit on; an aware bound is converted, never
    stripped, so a UTC request lands on the same wall clock.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=IST_ZONE)
    return moment.astimezone(IST_ZONE)


def _qualified_candles(
    instrument: Any,
    timeframe: Timeframe,
    observations: Sequence[MarketObservation],
    decision_at: datetime,
    *,
    closed_only: bool = True,
) -> tuple[Candle, ...]:
    """Aggregate the available constituents into qualified buckets only.

    The order is the whole point: the observations arrive already clipped
    against the decision instant, so a bucket that reaches past the decision
    cannot contribute a price to it. Each bucket is then checked against the
    grid — a bucket is emitted only when every 1-minute constituent it
    *needs* is present (a bucket with a hole in it is not a bar, it is a
    remainder) and, under the closed policy, when the bucket itself is
    closed.

    "Needs" means the minutes in the venue's served session grid. A capture
    that carries *more* minutes than the grid does (the recorded lake holds
    sessions that run past the served ceiling, with the closing prints on
    them) is not a hole: the extra minutes ride along in the aggregate, and
    the bar still qualifies. Requiring the two sets to be equal instead would
    throw away a complete session for carrying a closing print, and the
    causal door would then disagree with the display door about the same
    day.
    """
    seconds = bucket_seconds(timeframe)
    buckets: dict[int, list[MarketObservation]] = {}
    for observation in observations:
        if observation.interval_start is None:
            continue
        wall = to_wall_seconds(observation.interval_start)
        buckets.setdefault(bucket_wall_seconds(wall, seconds), []).append(observation)

    decision_wall = to_wall_seconds(decision_at)
    out: list[Candle] = []
    for start_wall in sorted(buckets):
        chunk = buckets[start_wall]
        expected = set(bucket_slots(start_wall, timeframe))
        present = {to_wall_seconds(o.interval_start) for o in chunk if o.interval_start is not None}
        if not expected or not expected.issubset(present):
            # A required constituent of this bucket is not here. Omitted,
            # never padded and never carried forward.
            continue
        if closed_only and bucket_close(start_wall, timeframe) > decision_wall:
            # The bucket had not closed at the decision instant.
            continue
        ordered = sorted(
            chunk,
            key=lambda o: to_wall_seconds(o.interval_start) if o.interval_start else 0,
        )
        payloads = [o.payload for o in ordered if isinstance(o.payload, Candle)]
        if len(payloads) != len(ordered):
            # A constituent the single OHLCV path cannot read is not a bar.
            continue
        aggregate = aggregate_candles(payloads)
        out.append(
            Candle(
                instrument=instrument,
                timeframe=timeframe,
                ohlc=aggregate.ohlc,
                volume=aggregate.volume,
                timestamp=from_wall_seconds(start_wall),
            )
        )
    return tuple(out)


class MarketWindowLoader:
    """Resolve one market window from the datalake, with optional broker fallback.

    Parameters
    ----------
    provider :
        Datalake provider. Defaults to a fresh :class:`ParquetMarketProvider`
        rooted at ``DATALAKE_ROOT``.
    broker_history :
        Optional fallback invoked only when the datalake returns nothing in
        window. Chart history uses this; backtest and replay do not — a
        backtest that silently stretched into live broker data would not be
        reproducible.
    """

    def __init__(
        self,
        provider: ParquetMarketProvider | None = None,
        *,
        broker_history: BrokerHistoryFn | None = None,
        metrics: Any | None = None,
    ) -> None:
        self._provider = provider or ParquetMarketProvider(
            base_path=datalake_root(), metrics=metrics
        )
        self._broker_history = broker_history
        # Qualified decision windows, keyed by their full identity (see
        # ``history_as_of``): the snapshot, the instrument, the timeframe, the
        # cutoff, the adjustment policy and the completion policy. Keyed by
        # less than that, a window computed for one decision could be served
        # to another. Bounded LRU: the decision instant is part of the key, so
        # an unbounded dict grows once per decision forever.
        self._as_of_cache: OrderedDict[tuple, MarketWindow] = OrderedDict()

    @property
    def provider(self) -> ParquetMarketProvider:
        return self._provider

    def load(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        allow_broker: bool = False,
    ) -> MarketWindow:
        """Load candles for ``[start, end]`` at *timeframe*.

        Datalake first. Broker only when ``allow_broker`` is set **and** a
        broker fallback was configured **and** the lake is empty in-window.
        """
        series = self._provider.history(instrument, timeframe, start, end)
        candles = tuple(series.candles)
        if candles:
            return MarketWindow(
                instrument=instrument,
                timeframe=timeframe,
                start=start,
                end=end,
                candles=candles,
                source=MarketSource.DATALAKE,
            )
        broker_error: str | None = None
        if allow_broker and self._broker_history is not None:
            try:
                broker_candles = tuple(self._broker_history(instrument, timeframe, start, end))
            except Exception as exc:
                log.exception(
                    "broker history fallback failed for %s %s",
                    getattr(instrument, "id", instrument),
                    timeframe,
                )
                broker_candles = ()
                broker_error = f"{type(exc).__name__}: {exc}"
            if broker_candles:
                return MarketWindow(
                    instrument=instrument,
                    timeframe=timeframe,
                    start=start,
                    end=end,
                    candles=broker_candles,
                    source=MarketSource.BROKER,
                )
        return MarketWindow(
            instrument=instrument,
            timeframe=timeframe,
            start=start,
            end=end,
            candles=(),
            source=MarketSource.NONE,
            broker_error=broker_error,
        )

    def history_as_of(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        decision_at: datetime,
        snapshot_id: str,
        closed_only: bool = True,
    ) -> MarketWindow:
        """The qualified market window a decision at *decision_at* may see.

        This is the causal door (blueprint C01). The rule it implements, in
        order:

        1. read the 1-minute constituents of the requested window;
        2. clip them against *decision_at* — an observation counts only when
           it is closed, its availability instant is at or before the
           decision, and its bucket had already ended;
        3. aggregate what survived onto the canonical bar grid, and emit a
           bucket only when every 1-minute constituent it needs is present
           and the bucket is closed.

        Clipping happens **before** aggregation, never after: a bucket that
        reaches past the decision must not be able to lend a price to it.
        An incomplete bucket is omitted — not padded, not zero-filled, not
        carried forward.

        A day (D1) bucket follows the session calendar for its completion:
        it closes with its session, not at midnight, and it is qualified only
        when its whole session is present.

        "Qualified" means the minutes the served session grid requires are
        all there. A capture that carries more minutes than the grid does (the
        closing prints past the 15:14 ceiling) still qualifies, and those
        minutes ride along in the aggregate, so the causal daily bar agrees
        with the display door's daily bar for the same day.

        Parameters
        ----------
        instrument :
            Instrument to read. Its ``symbol`` selects the parquet partition.
        timeframe :
            Requested bar timeframe (the datalake stores M1; wider bars are
            aggregated from it).
        start :
            Left bound of the window (naive IST or aware; both are read as
            the same wall clock).
        decision_at :
            The decision instant. Nothing that was not available then may
            appear in the result.
        snapshot_id :
            Identity of the data snapshot the read came from. It is part of
            the cache identity, so a window computed against one snapshot is
            never served for another.
        closed_only :
            ``True`` (the default) emits only closed, fully qualified
            buckets — the trading-decision contract. ``False`` relaxes the
            closure requirement for a warm-up or display caller; the
            qualification requirement (every constituent present) still
            holds.

        Returns
        -------
        MarketWindow
            The qualified window. ``source`` is ``DATALAKE`` when it holds
            candles and ``NONE`` when it does not; there is no broker
            fallback on this path — a decision must not stretch into live
            data that was not in the snapshot.
        """
        if timeframe is Timeframe.W1:
            raise ValueError(
                "weekly buckets are not qualified by this contract: a week's "
                "completion depends on the session calendar, which is not "
                "settled here"
            )
        decision = _aware_ist(decision_at)
        start_ist = to_ist_naive(start)
        key = (
            snapshot_id,
            str(getattr(instrument, "instrument_id", instrument)),
            timeframe,
            to_wall_seconds(start_ist),
            to_wall_seconds(decision),
            closed_only,
            ADJUSTMENT_POLICY,
            COMPLETION_POLICY,
        )
        cached = self._as_of_cache.get(key)
        if cached is not None:
            self._as_of_cache.move_to_end(key)
            return cached

        observations = self._provider.read_observations(
            instrument,
            start_ist,
            decision,
            snapshot_id=snapshot_id,
        )
        available = select_available_observations(observations, decision, closed_only=closed_only)
        candles = _qualified_candles(
            instrument,
            timeframe,
            available,
            decision,
            closed_only=closed_only,
        )
        window = MarketWindow(
            instrument=instrument,
            timeframe=timeframe,
            start=start_ist,
            end=to_ist_naive(decision),
            candles=candles,
            source=MarketSource.DATALAKE if candles else MarketSource.NONE,
        )
        self._as_of_cache[key] = window
        self._as_of_cache.move_to_end(key)
        while len(self._as_of_cache) > _AS_OF_CACHE_MAX:
            self._as_of_cache.popitem(last=False)
        return window

    def history(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        allow_broker: bool = False,
    ) -> HistoricalSeries:
        """Load history and return as HistoricalSeries (backward-compatible).

        This method provides backward compatibility for callers that need
        a HistoricalSeries instead of a MarketWindow. New code should use
        :meth:`load` to get provenance tracking.

        Parameters
        ----------
        instrument : Instrument
            Instrument to load.
        timeframe : Timeframe
            Requested bar timeframe.
        start, end : datetime
            Inclusive timestamp range.
        allow_broker : bool
            Whether to fall back to broker if datalake is empty.

        Returns
        -------
        HistoricalSeries
            Candles for the requested window; empty series when no data.
        """
        window = self.load(instrument, timeframe, start, end, allow_broker=allow_broker)
        return HistoricalSeries(
            instrument=window.instrument,
            timeframe=window.timeframe,
            candles=list(window.candles),
            start=window.start,
            end=window.end,
        )

    def load_replay_m1(
        self,
        instrument: Any,
        *,
        minutes: int = 390,
        start_time: int | None = None,
        now: datetime | None = None,
    ) -> MarketWindow:
        """Load the M1 window a replay run feeds on.

        Matches the historical WS-route semantics: prefer the trailing
        *minutes* ending at *now*; if that is empty, fall back to the lake's
        own high watermark for the symbol so a stale "now" does not report an
        empty lake as missing. Optional *start_time* (UTC seconds of IST wall
        clock) trims the left edge.
        """
        now = now or datetime.now(IST_ZONE).replace(tzinfo=None)
        if start_time is None:
            from_dt = now - timedelta(minutes=minutes)
        else:
            from_dt = datetime.fromtimestamp(start_time, tz=IST_ZONE).replace(
                tzinfo=None
            ) - timedelta(days=3)
        window = self.load(instrument, Timeframe.M1, from_dt, now)
        if window.empty:
            symbol = getattr(instrument, "symbol", None) or str(
                getattr(instrument, "instrument_id", instrument)
            )
            date_range = self._provider.store.date_range(symbol)
            high = (
                date_range[1]
                if isinstance(date_range, (tuple, list)) and len(date_range) > 1
                else None
            )
            if high is None:
                return window
            now = high if getattr(high, "tzinfo", None) is None else to_ist_naive(high)
            if start_time is None:
                from_dt = now - timedelta(minutes=minutes)
            else:
                from_dt = datetime.fromtimestamp(start_time, tz=IST_ZONE).replace(
                    tzinfo=None
                ) - timedelta(days=3)
            window = self.load(instrument, Timeframe.M1, from_dt, now)
        candles = window.candles
        if start_time is not None and candles:
            candles = tuple(c for c in candles if candle_epoch(c.timestamp) >= start_time)
        if not candles:
            return MarketWindow(
                instrument=instrument,
                timeframe=Timeframe.M1,
                start=from_dt,
                end=now,
                candles=(),
                source=MarketSource.NONE,
            )
        candles = tuple(sorted(candles, key=lambda c: candle_epoch(c.timestamp)))
        return MarketWindow(
            instrument=instrument,
            timeframe=Timeframe.M1,
            start=from_dt,
            end=now,
            candles=candles,
            source=window.source,
        )


def series_from_window(window: MarketWindow) -> HistoricalSeries:
    """Wrap a :class:`MarketWindow` as a :class:`HistoricalSeries`."""
    return HistoricalSeries(
        instrument=window.instrument,
        timeframe=window.timeframe,
        candles=list(window.candles),
        start=window.start,
        end=window.end,
    )


__all__ = [
    "ADJUSTMENT_POLICY",
    "BrokerHistoryFn",
    "COMPLETION_POLICY",
    "MarketSource",
    "MarketWindow",
    "MarketWindowLoader",
    "series_from_window",
]

# MarketWindowLoader methods:
# - load(instrument, timeframe, start, end, *, allow_broker=False) -> MarketWindow
# - history(instrument, timeframe, start, end, *, allow_broker=False) -> HistoricalSeries  # noqa: E501
# - history_as_of(instrument, timeframe, start, decision_at, snapshot_id, closed_only=True)  # noqa: E501
#   -> MarketWindow
# - load_replay_m1(instrument, *, minutes=390, start_time=None, now=None) -> MarketWindow
