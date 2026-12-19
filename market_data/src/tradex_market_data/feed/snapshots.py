"""Latest quote per instrument, shared by every REST reader and the live feed."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any


class QuoteSnapshots:
    """The newest quote payload per instrument plus the moment it arrived.

    ``fresh`` serves reads inside *ttl*, so many callers polling one instrument
    cost the broker one request per TTL rather than one each.  ``stale`` serves
    a read after that, inside *max_stale*, for a caller that asked for it.
    """

    def __init__(
        self,
        *,
        ttl: float,
        max_stale: float,
        maxsize: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl
        self._max_stale = max_stale
        self._maxsize = maxsize
        self._clock = clock
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}
        self._stale_windows: dict[str, float] = {}
        self._lock = threading.Lock()

    def put(
        self, payload: dict[str, Any], *, source: str, max_stale: float | None = None
    ) -> dict[str, Any]:
        """Store *payload* as the newest quote for its instrument.

        *max_stale* overrides the configured stale window for this instrument
        only (an external source keeps its last good value for a day).
        """
        entry = (self._clock(), {**payload, "source": source, "stale": False})
        with self._lock:
            self._entries[payload["instrument"]] = entry
            if max_stale is not None:
                self._stale_windows[payload["instrument"]] = max_stale
            if len(self._entries) > self._maxsize:
                oldest = min(self._entries, key=lambda key: self._entries[key][0])
                self._entries.pop(oldest, None)
        return entry[1]

    def fresh(self, instrument_id: str) -> dict[str, Any] | None:
        if self._ttl <= 0:
            return None
        with self._lock:
            entry = self._entries.get(instrument_id)
        if entry is None or self._age(entry) > self._ttl:
            return None
        return entry[1]

    def fresh_within(self, instrument_id: str, max_age: float) -> dict[str, Any] | None:
        """Return cached snapshot if its age is within *max_age* seconds."""
        if max_age <= 0:
            return None
        with self._lock:
            entry = self._entries.get(instrument_id)
        if entry is None or self._age(entry) > max_age:
            return None
        return entry[1]

    def stale(self, instrument_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._entries.get(instrument_id)
            window = self._stale_windows.get(instrument_id, self._max_stale)
        if entry is None or window <= 0 or self._age(entry) > window:
            return None
        return {**entry[1], "stale": True, "age_seconds": round(self._age(entry), 3)}

    def _age(self, entry: tuple[float, dict[str, Any]]) -> float:
        return max(0.0, self._clock() - entry[0])
