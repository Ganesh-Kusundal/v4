"""Canonical bar store and indicator cache for shared analytics."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from tradex_domain.enums import Timeframe
from tradex_domain.market import Candle, HistoricalSeries
from tradex_domain.value_objects import InstrumentId


class BarStore:
    """One canonical candle series per (instrument, timeframe).

    Fed by the engine as candles arrive. A version counter per key
    invalidates cached indicator results when the series changes (a new
    bar, or a late-tick revision — the version bumps on every ingest).
    """

    def __init__(self) -> None:
        self._series: dict[tuple[InstrumentId, Timeframe], HistoricalSeries] = {}
        self._versions: dict[tuple[InstrumentId, Timeframe], int] = {}

    def ingest(self, candle: Candle) -> None:
        key = (candle.instrument.instrument_id, candle.timeframe)
        self._versions[key] = self._versions.get(key, 0) + 1
        series = self._series.get(key)
        if series is None:
            self._series[key] = HistoricalSeries(
                instrument=candle.instrument,
                timeframe=candle.timeframe,
                candles=[candle],
                start=candle.timestamp,
                end=candle.timestamp,
            )
        else:
            # Append in place: rebuilding the series (and copying the whole
            # candle list) on every bar made a live session O(n^2). The
            # dataclass is frozen, so ``end`` goes through object.__setattr__;
            # the list field itself is mutable. Retention is deliberately
            # unbounded-but-linear: the batch indicator fallback and the
            # incremental view's processed-offset both need the full history
            # (a cap here would silently truncate indicator results), and no
            # consumer relies on a copy-on-write snapshot of this series —
            # views re-fetch it per call via ``series()`` above.
            series.candles.append(candle)
            object.__setattr__(series, "end", candle.timestamp)

    def series(self, instrument_id: InstrumentId, timeframe: Timeframe) -> HistoricalSeries | None:
        return self._series.get((instrument_id, timeframe))

    def version(self, instrument_id: InstrumentId, timeframe: Timeframe) -> int:
        return self._versions.get((instrument_id, timeframe), 0)




def _freeze(value: object) -> object:
    """Return a hashable canonical form of *value* for cache keys."""
    if isinstance(value, dict):
        return ("__dict__", tuple(sorted((_freeze(k), _freeze(v)) for k, v in value.items())))
    if isinstance(value, (list, tuple)):
        return ("__seq__", tuple(_freeze(v) for v in value))
    if isinstance(value, set):
        frozen = (cast(Any, _freeze(v)) for v in value)
        return ("__set__", tuple(sorted(frozen)))
    if isinstance(value, frozenset):
        frozen = (cast(Any, _freeze(v)) for v in value)
        return ("__frozenset__", tuple(sorted(frozen)))
    try:
        hash(value)
        return value
    except TypeError:
        return repr(value)


class IndicatorCache:
    """Caches the latest indicator result per key, keyed by bar-version.

    ``get_or_compute`` returns the cached result when the version matches,
    else recomputes and overwrites (only the latest version is kept, so
    memory is bounded by the result size, not the version count).
    """

    def __init__(self) -> None:
        self._entries: dict[tuple, tuple[int, dict]] = {}

    def get_or_compute(
        self, key: tuple, version: int, compute_fn: Callable[[], dict],
    ) -> dict:
        key = _freeze(key)  # type: ignore[assignment]
        entry = self._entries.get(key)
        if entry is not None and entry[0] == version:
            return entry[1]
        result = compute_fn()
        self._entries[key] = (version, result)
        return result
