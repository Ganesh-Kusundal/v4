"""ParquetMarketProvider — market data from the parquet datalake.

Implements the market-provider surface used by ``ScannerEngine`` and
backtest tooling (``history(instrument, timeframe, start, end)``) against
the local ``data/ohlcv`` store instead of broker APIs, so scanning and
backtesting run offline over the full Nifty universe.

Two surfaces live here, and they answer different questions:

* ``history(...)`` is the **display** read. It answers "what does this window
  look like", and it may show a bar that is still forming.
* ``read_observations(...)`` is the **decision** read. It answers "what
  constituents existed at all", and it hands them over *unaggregated*: the
  caller clips them against its decision instant before anything is
  aggregated. A provider that aggregated first would price a 09:50 decision
  with the minutes that came after it.

.. deprecated::
    Use :class:`MarketWindowLoader` from ``tradex_market_data.window_loader``
    instead. This class is kept for backward compatibility and for
    ``BulkPrefetchMarketProvider`` (scanner-specific batch reader).
"""

from __future__ import annotations

import warnings
from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from tradex_config.broker_limits import BROKER_LIMITS
from tradex_domain.enums import Timeframe
from tradex_domain.market import Candle, HistoricalSeries
from tradex_domain.market_calendar import (
    MARKET_CLOSE,
    MARKET_OPEN,
    to_ist_naive,
)
from tradex_domain.research import (
    CONTRACT_SCHEMA_VERSION,
    MarketObservation,
    ObservationCompletion,
)
from tradex_domain.timeframe import bucket_seconds, bucket_start
from tradex_domain.timezones import IST_ZONE

from tradex_market_data.parquet_storage import (
    _BASE_COLUMNS,
    ParquetStorage,
)
from tradex_market_data.paths import datalake_root

# ---------------------------------------------------------------------------
# The causal read (blueprint C01) — session grid and observation envelopes
# ---------------------------------------------------------------------------
#
# The display path (``history``) answers "what does this window look like".
# The decision path answers "what could a decision at *T* have seen", and the
# two are different questions: the display path may show a bar that is still
# forming, the decision path may not show a bar that was not closed and
# complete at *T*.
#
# The rule below is the whole of the difference, and it lives in the domain
# contract (``tradex_domain.research``): an observation is available for a
# decision only when it is closed, its availability instant is at or before
# the decision, and its bucket had already ended. What this module adds is
# the *source* half of that rule — the session grid the buckets sit on and
# the availability instant a stored bar carries.

#: The last 1-minute stamp an NSE session's source series actually serves.
#: Minutes after it are the close, not a hole the source will ever fill, so a
#: session that stops there is complete. Read from the broker-limits registry
#: rather than restated here: three sites already read it from there, and a
#: fourth copy is how they came to disagree.
SESSION_LAST_1M: time = BROKER_LIMITS.dhan_last_1m

#: Wall seconds from IST midnight to the session open.
_SESSION_OPEN_WALL = MARKET_OPEN.hour * 3600 + MARKET_OPEN.minute * 60 + MARKET_OPEN.second
#: Wall seconds from IST midnight to the source's last 1-minute stamp.
_SESSION_LAST_BAR_WALL = (
    SESSION_LAST_1M.hour * 3600 + SESSION_LAST_1M.minute * 60 + SESSION_LAST_1M.second
)
#: Wall seconds from IST midnight to the end of that last bar.
_SESSION_SERVABLE_END_WALL = _SESSION_LAST_BAR_WALL + 60
#: Wall seconds from IST midnight to the market close.
_SESSION_CLOSE_WALL = MARKET_CLOSE.hour * 3600 + MARKET_CLOSE.minute * 60 + MARKET_CLOSE.second
#: Wall seconds in a day. IST has no DST, so a day is exactly this long.
_DAY_WALL = 86400


def day_wall(wall: int) -> int:
    """Wall seconds of the IST midnight that starts the day holding *wall*."""
    return wall - (wall % _DAY_WALL)


def session_slot_bounds(day: int) -> tuple[int, int]:
    """Half-open wall-second range of the 1-minute slots a session serves.

    The open is the session's first stamp; the end is the source's last stamp
    plus the minute it covers. Minutes after 15:14 are the close, not a hole,
    so a session that stops there is complete.

    This is the *served* grid, not the shape of every capture. The recorded
    lake holds sessions that run past 15:14 to 15:29 or 15:30, carrying the
    closing prints, and sessions that stop short of it. A capture with more
    minutes than the grid is not a hole in it; a capture with fewer is a
    session this grid cannot qualify.
    """
    return day + _SESSION_OPEN_WALL, day + _SESSION_SERVABLE_END_WALL


def bucket_slots(bucket_start: int, timeframe: Timeframe) -> tuple[int, ...]:
    """Wall seconds of the 1-minute slots a bucket must hold to be qualified.

    A wider bar is complete only when every one of its minutes is present, so
    a bucket with a hole in it is never emitted. The slot grid is the one in
    :func:`tradex_domain.timeframe.bucket_wall_seconds` — the session-anchored
    bar grid the live aggregator, the resampler and the bulk provider all
    read, so there is no second grid here to drift.

    These are the minutes a bucket *requires*. A capture that carries more
    minutes than this (the closing prints past the served ceiling) still
    qualifies, and the extra minutes ride along in the aggregate.
    """
    seconds = bucket_seconds(timeframe)
    day = day_wall(bucket_start)
    low, high = session_slot_bounds(day)
    if seconds == _DAY_WALL:
        return tuple(range(low, high, 60))
    return tuple(
        slot for slot in range(bucket_start, bucket_start + seconds, 60) if low <= slot < high
    )


def bucket_close(bucket_start: int, timeframe: Timeframe) -> int:
    """Wall second at which a bucket is closed.

    An intraday bar closes when its last minute ends. A daily bar closes when
    the *session* ends, not at midnight: the session calendar owns the day's
    close (blueprint C01 — "a day (D1) bucket's completion follows the
    qualified session calendar, not midnight").
    """
    seconds = bucket_seconds(timeframe)
    if seconds == _DAY_WALL:
        return day_wall(bucket_start) + _SESSION_CLOSE_WALL
    return bucket_start + seconds


def observations_from_frame(
    instrument: Any,
    frame: Any,
    *,
    snapshot_id: str,
    source_id: str = "datalake",
) -> tuple[MarketObservation, ...]:
    """Wrap stored 1-minute bars as C01 :class:`MarketObservation` envelopes.

    The datalake stores *closed* bars and carries no latency metadata of its
    own, so the availability instant is a **declared closure policy**, not an
    invention per observation: a 1-minute bar stamped 09:49 is available at
    09:50, when it closed. A bar that has not closed is not in the lake at
    all, so the lake can only ever offer closed observations.

    The payload is the M1 :class:`Candle` itself, so the aggregation that
    follows reads one OHLCV path (``tradex_domain.ohlcv.aggregate_candles``)
    rather than a second one written here.
    """
    from tradex_domain.market_builder import make_candle

    symbol = getattr(instrument, "symbol", None) or str(instrument.instrument_id)
    instrument_id = str(instrument.instrument_id)
    out: list[MarketObservation] = []
    for row in frame.itertuples(index=False):
        stamp = row.timestamp.to_pydatetime()  # naive IST wall clock
        start = stamp.replace(tzinfo=IST_ZONE)
        end = start + timedelta(seconds=60)
        payload = make_candle(
            instrument,
            Timeframe.M1,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=int(getattr(row, "volume", 0) or 0),
            timestamp=stamp,
        )
        out.append(
            MarketObservation(
                schema_version=CONTRACT_SCHEMA_VERSION,
                event_id=f"{snapshot_id}:{symbol}:{stamp.isoformat()}",
                source_id=source_id,
                instrument_id=instrument_id,
                event_time=start,
                available_at=end,
                completion=ObservationCompletion.CLOSED,
                provenance_ref=f"{snapshot_id}/{symbol}/{stamp.isoformat()}",
                payload=payload,
                interval_start=start,
                interval_end=end,
            )
        )
    return tuple(out)


def _aggregate_rows(df: pd.DataFrame, timeframe: Timeframe) -> pd.DataFrame:
    """Roll stored 1-minute rows up to *timeframe*, per symbol, before any
    ``Candle`` is built.

    Same grid and OHLCV rules as ``HistoricalSeries.resample``: open=first /
    high=max / low=min / close=last, volume summed, stamped at the bucket start
    in naive IST. The grid is not restated here: each distinct minute stamp
    goes through ``bucket_wall_seconds`` and the answer is broadcast back, so a
    second, vectorized grid can never drift from it.
    """
    # Imported per call so a test that swaps the grid moves this site too.
    from tradex_domain.timeframe import bucket_wall_seconds

    seconds = bucket_seconds(timeframe)
    # datetime64 -> whole seconds of the same IST wall clock the datalake
    # stores, which is what the domain grid counts from.
    wall_s = df["timestamp"].astype("datetime64[s]").astype("int64")
    grid = {int(stamp): bucket_wall_seconds(int(stamp), seconds) for stamp in wall_s.unique()}
    bucket = wall_s.map(grid).rename("bucket")
    grouped = (
        df.groupby([df["symbol"], bucket], sort=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .reset_index()
    )
    grouped["timestamp"] = pd.to_datetime(grouped["bucket"], unit="s")
    return grouped.sort_values(["symbol", "timestamp"]).reset_index(drop=True)


class ParquetMarketProvider:
    """Serves OHLCV history from ``ParquetStorage``.

    The datalake stores 1-minute bars; requesting another timeframe
    aggregates the rows (:func:`_aggregate_rows`) before building candles. Missing symbols return an
    empty series (matching ``ScannerEngine._history``'s degraded contract).

    .. deprecated::
        Use :class:`MarketWindowLoader` instead. This class is kept for
        backward compatibility and internal use.
    """

    def __init__(
        self,
        store: ParquetStorage | None = None,
        base_path: str | Path | None = None,
        metrics: Any | None = None,
    ) -> None:
        # Resolved here, not in the signature: a default argument is evaluated
        # once at def time, and the anchored root must be settled per call so a
        # chdir (or a later env change) can never move the store. Callers that
        # pass a store still ignore base_path.
        # ``metrics`` is forwarded to a store this constructor creates, so a
        # quarantine on the provider's read path reaches the session registry
        # that ``GET /metrics`` serves (AC-15). Ignored when a store is passed
        # — that store already has whatever registry it was built with.
        warnings.warn(
            "ParquetMarketProvider is deprecated. Use MarketWindowLoader instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        self._store = store or ParquetStorage(base_path or datalake_root(), metrics=metrics)

    @property
    def store(self) -> ParquetStorage:
        """The underlying parquet store (for symbol/daterange queries)."""
        return self._store

    def history(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> HistoricalSeries:
        """Return OHLCV history for *instrument* over [start, end].

        Parameters
        ----------
        instrument : Instrument
            Instrument to load (its ``symbol`` selects the parquet partition).
        timeframe : Timeframe
            Requested bar timeframe (datalake stores M1; others are aggregated).
        start, end : datetime
            Inclusive timestamp range (tz-aware or naive — normalized by the store).

        Returns
        -------
        HistoricalSeries
            Candles for the requested window; empty series when no data.
        """
        symbol = getattr(instrument, "symbol", None) or str(instrument.instrument_id)
        # A window that starts inside a candle must still read all its minutes.
        read_from = (
            start
            if timeframe == Timeframe.M1
            else bucket_start(start, bucket_seconds(timeframe))
        )
        df = self._store.read(symbols=[symbol], start=read_from, end=end)
        if df.empty:
            return HistoricalSeries(
                instrument=instrument,
                timeframe=timeframe,
                candles=[],
                start=start,
                end=end,
            )
        # A renamed symbol's partition holds both names, and ``read`` sorts by name.
        df = df.assign(symbol=symbol).sort_values("timestamp", kind="stable")
        if timeframe == Timeframe.M1:
            candles = self._to_candles(instrument, df)
        else:
            rows = _aggregate_rows(df, timeframe)
            candles = [
                replace(c, timeframe=timeframe) for c in self._to_candles(instrument, rows)
            ]
            # An aggregated series claims only the window its bars cover.
            start, end = candles[0].timestamp, candles[-1].timestamp
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=candles,
            start=start,
            end=end,
        )

    def read_observations(
        self,
        instrument: Any,
        start: datetime,
        end: datetime,
        *,
        snapshot_id: str,
    ) -> tuple[MarketObservation, ...]:
        """Read the 1-minute constituents of an aggregation, without aggregating.

        This is the raw half of the decision path: the caller clips these
        observations against its decision instant and only then aggregates
        them, so a bucket that reaches past the decision can never contribute
        a price to it.

        Parameters
        ----------
        start, end :
            Read bounds. The lake is read on its own terms here; whether an
            observation was *available* at the decision is the caller's rule,
            not the store's.
        snapshot_id :
            Identity of the data snapshot the read came from; it rides on
            every observation's provenance.
        """
        symbol = getattr(instrument, "symbol", None) or str(instrument.instrument_id)
        df = self._store.read(symbols=[symbol], start=start, end=end)
        if df.empty:
            return ()
        return observations_from_frame(instrument, df, snapshot_id=snapshot_id)

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _to_candles(instrument: Any, df: Any) -> list[Candle]:
        """Build M1 Candles via single-sourced market_builder helper."""
        from tradex_domain import candles_from_dataframe

        return candles_from_dataframe(instrument, df, timeframe=Timeframe.M1)


class BulkPrefetchMarketProvider:
    """Scanner-oriented provider that reads the whole universe in one pass.

    ``ParquetMarketProvider`` serves each instrument with its own
    ``store.read(symbols=[sym])`` — correct but O(universe): every call
    re-resolves Hive partitions and reopens month parquets, so a 500-symbol
    scan pays ~500 cold reads (~100 s). This wrapper issues ONE
    multi-symbol ``store.read()`` up front (partition-pruned across all
    symbols at once) and answers ``history()`` by slicing the prefetched
    frame. Duck-type compatible with ``ScannerEngine._market``.
    """

    def __init__(
        self,
        symbols: list[str],
        start: datetime,
        end: datetime,
        store: ParquetStorage | None = None,
        base_path: str | Path | None = None,
        metrics: Any | None = None,
    ) -> None:
        self._store = store or ParquetStorage(base_path or datalake_root(), metrics=metrics)
        self._start = start
        self._end = end
        frame = self._store.read(symbols=list(symbols), start=start, end=end)
        # Group once by symbol; per-instrument lookups are then a dict hit
        # plus an in-memory range slice instead of a filesystem walk.
        if frame.empty:
            empty = frame.iloc[0:0]
            self._by_symbol: dict[str, Any] = {s: empty for s in symbols}
            self._resampled: dict[Timeframe, dict[str, Any]] = {}
            return
        self._by_symbol = {
            str(sym): sub.reset_index(drop=True) for sym, sub in frame.groupby("symbol", sort=False)
        }
        missing = set(symbols) - set(self._by_symbol)
        empty = frame.iloc[0:0]
        for sym in missing:
            self._by_symbol[sym] = empty
        # Resampled views (D1 etc.) are built lazily per timeframe: scanners
        # ask every instrument for the same timeframe, so one vectorized
        # aggregation serves all of them instead of N object-level resamples.
        self._resampled = {}

    def history(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> HistoricalSeries:
        """Return candles for *instrument* from the prefetched frame."""
        symbol = getattr(instrument, "symbol", None) or str(instrument.instrument_id)
        if timeframe != Timeframe.M1:
            df = self._resampled_frame(timeframe).get(symbol)
        else:
            df = self._by_symbol.get(symbol)
        if df is None:
            df = pd.DataFrame(columns=_BASE_COLUMNS)
        # Filter on wall time: both the prefetched M1 frames and the resampled
        # views carry naive IST timestamps (store convention, and the grid's
        # own output), matching the window the caller passed in. Guard the .dt
        # access: an empty frame (object dtype) or a non-datetime column
        # raises AttributeError on .dt.
        ts_col = df["timestamp"]
        if not ts_col.empty and pd.api.types.is_datetime64_any_dtype(ts_col):
            if getattr(ts_col.dt, "tz", None) is not None:
                ts_col = ts_col.dt.tz_convert(IST_ZONE).dt.tz_localize(None)
        lo = pd.Timestamp(start)
        if timeframe is not Timeframe.M1:
            # The resampled views are stamped with the bucket START, so a
            # window whose start is mid-bucket must widen to the containing
            # bucket — the same widening ParquetMarketProvider.history gets
            # from resampling — or the left-edge bar is sliced away (S4).
            # bucket_start returns naive IST for naive and aware input alike,
            # so no further tz conversion is needed here.
            lo = pd.Timestamp(bucket_start(start, bucket_seconds(timeframe)))
        hi = pd.Timestamp(end)
        # Convert (never strip) so an aware UTC bound lands on its IST wall
        # clock, matching the store's naive-IST stamps compared below.
        if lo.tzinfo is not None:
            lo = lo.tz_convert(IST_ZONE).tz_localize(None)
        if hi.tzinfo is not None:
            hi = hi.tz_convert(IST_ZONE).tz_localize(None)
        mask = (ts_col >= lo) & (ts_col <= hi)
        window = df.loc[mask]
        if window.empty:
            return HistoricalSeries(
                instrument=instrument,
                timeframe=timeframe,
                candles=[],
                start=start,
                end=end,
            )
        candles = ParquetMarketProvider._to_candles(instrument, window)
        # ``_to_candles`` stamps every row M1 (it is the M1 reader).  For a
        # non-M1 request the prefetched frame is already resampled onto the
        # domain grid, so re-stamp honestly: returning M1-labelled candles
        # under a wider series label is exactly the mismatch
        # ``HistoricalSeries`` now refuses (Increment 4a/F8).
        if timeframe is not Timeframe.M1:
            candles = [
                Candle(
                    instrument=c.instrument,
                    timeframe=timeframe,
                    ohlc=c.ohlc,
                    volume=c.volume,
                    timestamp=c.timestamp,
                )
                for c in candles
            ]
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=candles,
            start=start,
            end=end,
        )

    def history_causal(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime,
        decision_at: datetime,
    ) -> Any:
        """The scan read: what a decision at *decision_at* could have seen.

        ``history`` admits every stamp up to ``end``, including the bar still
        forming at that instant. This goes through the C01 door
        (``MarketWindowLoader.history_as_of``) instead; the result carries
        ``.candles`` like a series does.
        """
        from tradex_market_data.window_loader import MarketWindowLoader

        loader = getattr(self, "_causal_loader", None)
        if loader is None:
            loader = self._causal_loader = MarketWindowLoader(provider=self)
        return loader.history_as_of(
            instrument, timeframe, start, decision_at, "bulk-prefetch"
        )

    def read_observations(
        self,
        instrument: Any,
        start: datetime,
        end: datetime,
        *,
        snapshot_id: str,
    ) -> tuple[MarketObservation, ...]:
        """The prefetched 1-minute constituents, unaggregated.

        The prefetch is this provider's bound: the frame already holds every
        bar it was built with, and the request's *end* is the decision clip,
        which belongs to the loader — it applies the C01 availability rule to
        every constituent before anything is aggregated. Clipping here instead
        would hide the defect this read exists to expose: a bucket that
        reaches past the decision, priced with minutes the decision never had.

        So the suffix stays visible here, and the qualified window is the
        same one the ordinary provider produces from a narrower read.
        """
        symbol = getattr(instrument, "symbol", None) or str(instrument.instrument_id)
        df = self._by_symbol.get(symbol)
        if df is None or df.empty:
            return ()
        # The left bound is a window bound (the caller asked for a window);
        # the right bound is the decision's, and it is not this provider's to
        # apply. The frame's own stamps are naive IST.
        low = pd.Timestamp(to_ist_naive(start))
        window = df.loc[df["timestamp"] >= low]
        if window.empty:
            return ()
        return observations_from_frame(instrument, window, snapshot_id=snapshot_id)

    # ------------------------------------------------------------------ internals

    def _resampled_frame(self, timeframe: Timeframe) -> dict[str, Any]:
        """M1 -> target timeframe for every symbol in one vectorized pass.

        Cached per timeframe because a scan requests the same timeframe for the
        entire universe.
        """
        cached = self._resampled.get(timeframe)
        if cached is not None:
            return cached
        all_rows = pd.concat(self._by_symbol.values(), ignore_index=True)
        if all_rows.empty:
            self._resampled[timeframe] = {}
            return {}
        grouped = _aggregate_rows(all_rows, timeframe)
        by_symbol = {
            str(sym): sub[["timestamp", "open", "high", "low", "close", "volume"]].reset_index(
                drop=True
            )
            for sym, sub in grouped.groupby("symbol", sort=False)
        }
        self._resampled[timeframe] = by_symbol
        return by_symbol


__all__ = [
    "BulkPrefetchMarketProvider",
    "ParquetMarketProvider",
    "SESSION_LAST_1M",
    "bucket_close",
    "bucket_slots",
    "day_wall",
    "observations_from_frame",
    "session_slot_bounds",
]
