"""Bounded TTL and single-flight caches shared by gateway services."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

_LOG = logging.getLogger(__name__)

#: How far behind its source a cached value may fall once the source has changed.
STALE_GRACE_S = 60.0


class TTLCache:
    """Size-capped cache whose entries expire after a per-entry TTL."""

    def __init__(self, maxsize: int = 512) -> None:
        self._maxsize = maxsize
        self._entries: dict[Hashable, tuple[float, Any]] = {}
        #: Stale key -> when it stops being served at all.
        self._stale: dict[Hashable, float] = {}
        self._refreshing: set[Hashable] = set()
        self._lock = threading.Lock()

    def get(self, key: Hashable, now: float) -> Any | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if min(expires_at, self._stale.get(key, expires_at)) <= now:
                self._entries.pop(key, None)
                self._stale.pop(key, None)
                return None
            return value

    def put(self, key: Hashable, value: Any, ttl: float, now: float) -> None:
        with self._lock:
            if key not in self._entries and len(self._entries) >= self._maxsize:
                oldest = min(self._entries, key=lambda item: self._entries[item][0])
                self._entries.pop(oldest, None)
                self._stale.pop(oldest, None)
            self._entries[key] = (now + ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._stale.clear()

    def drop(self, key: Hashable) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._stale.pop(key, None)

    def mark_stale(self, now: float, grace: float = STALE_GRACE_S) -> None:
        """Keep every value for up to ``grace`` more seconds, due a refresh.

        For a source that changes every few seconds, where ``clear`` would make
        nearly every reader wait. Repeated marks never extend the deadline.
        """
        with self._lock:
            self._stale = {key: self._stale.get(key, now + grace) for key in self._entries}

    def begin_refresh(self, key: Hashable) -> bool:
        """True for the one caller that must refresh a stale ``key``."""
        with self._lock:
            if key not in self._stale or key in self._refreshing:
                return False
            # Unmarked before the read, so a write landing mid-refresh marks it again.
            del self._stale[key]
            self._refreshing.add(key)
            return True

    def end_refresh(self, key: Hashable) -> None:
        with self._lock:
            self._refreshing.discard(key)


@dataclass
class _FlightEntry:
    users: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class SingleFlight:
    """Per-key mutual exclusion that forgets entries once they go idle."""

    def __init__(self) -> None:
        self._entries: dict[Hashable, _FlightEntry] = {}
        self._guard = threading.Lock()

    @property
    def entries(self) -> dict[Hashable, _FlightEntry]:
        with self._guard:
            return dict(self._entries)

    @contextmanager
    def lock(self, key: Hashable) -> Iterator[None]:
        with self._guard:
            entry = self._entries.setdefault(key, _FlightEntry())
            entry.users += 1
        entry.lock.acquire()
        try:
            yield
        finally:
            entry.lock.release()
            with self._guard:
                entry.users -= 1
                if entry.users == 0:
                    self._entries.pop(key, None)


def start_refresh_if_stale(
    cache: TTLCache,
    flights: SingleFlight,
    key: Hashable,
    fn: Callable[[], Any],
    ttl: float,
    *,
    keep: Callable[[Any], bool] = lambda _value: True,
) -> bool:
    """If ``key`` is stale, kick off one background refresh and return True."""
    if not cache.begin_refresh(key):
        return False
    threading.Thread(
        target=_refresh, args=(cache, flights, key, fn, ttl, keep), daemon=True
    ).start()
    return True


def cached_call(
    cache: TTLCache,
    flights: SingleFlight,
    key: Hashable,
    fn: Callable[[], Any],
    ttl: float,
    *,
    keep: Callable[[Any], bool] = lambda _value: True,
) -> Any:
    """``fn()`` through ``cache``: computed once when absent, never awaited when stale.

    A stale value is returned as it is while one background thread replaces it.
    A refresh that fails, or whose value ``keep`` rejects, drops the entry so the
    next caller computes in the foreground and sees the error itself.
    """
    value = cache.get(key, time.monotonic())
    if value is not None:
        start_refresh_if_stale(cache, flights, key, fn, ttl, keep=keep)
        return value
    with flights.lock(key):
        value = cache.get(key, time.monotonic())
        if value is None:
            value = fn()
            if keep(value):
                cache.put(key, value, ttl, time.monotonic())
    return value


def _refresh(
    cache: TTLCache,
    flights: SingleFlight,
    key: Hashable,
    fn: Callable[[], Any],
    ttl: float,
    keep: Callable[[Any], bool],
) -> None:
    with flights.lock(key):
        try:
            value = fn()
            if keep(value):
                cache.put(key, value, ttl, time.monotonic())
            else:
                cache.drop(key)
        except Exception:  # noqa: BLE001 - the next caller recomputes and reports it
            _LOG.warning("background cache refresh failed for %r", key, exc_info=True)
            cache.drop(key)
        finally:
            cache.end_refresh(key)
