"""Feed health state and recovery coordination (Increment 3a epoch).

A recovery verdict is only applicable to the epoch it started in. Every
``recovery_started()`` mints a fresh epoch; ``connected()`` (reconnect) and
``disconnected()`` (stop/disconnect) invalidate the in-flight epoch, so a
blocked recovery that finishes late can neither restore READY nor HALT a
newer generation. Epoch-less verdicts keep the legacy contract - they
apply while their recovery is still in flight and are rejected once that
epoch was invalidated or superseded; epoch-aware callers pass the token
they captured at ``recovery_started()`` and are strictly checked against
it. ``HALTED`` itself remains terminal for ``disconnected``/``mark_stale``
as before.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class FeedState(StrEnum):
    """The one feed-state vocabulary (market_data owns it; engine duck-types ``.ready``)."""

    NEW = "new"
    INIT = "new"  # alias: the gateway hub called the idle state INIT
    CONNECTING = "connecting"
    RESYNCHRONIZING = "resynchronizing"
    READY = "ready"
    DEGRADED = "degraded"
    HALTED = "halted"


@dataclass(frozen=True, slots=True)
class FeedRecoveryResult:
    ok: bool
    last_event_at: datetime | None = None
    recovered_through: datetime | None = None
    error: str | None = None


class FeedReadiness:
    """Owns the readiness state for one market data connection.

    The supervisor does not reconnect sockets itself. It records the recovery
    decision made by the owner of the broker and history adapters.
    """

    def __init__(self) -> None:
        self._state = FeedState.NEW
        self._generation = 0
        # Monotonic recovery epoch. 0 means "no recovery has ever started";
        # each recovery_started() mints the next epoch and makes it current.
        self._epoch = 0
        self._current_epoch: int | None = None
        self._last_event_at: datetime | None = None
        self._recovered_through: datetime | None = None
        self._quiet: frozenset[Any] = frozenset()
        self._lock = threading.RLock()

    @property
    def state(self) -> FeedState:
        with self._lock:
            return self._state

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._state is FeedState.READY

    def set_quiet(self, instrument_ids: Iterable[Any]) -> None:
        """Replace the set of instruments that have stopped ticking."""
        with self._lock:
            self._quiet = frozenset(instrument_ids)

    def ready_for(self, instrument_id: Any) -> bool:
        """Whether the feed is READY and *instrument_id* is still ticking."""
        with self._lock:
            return self._state is FeedState.READY and instrument_id not in self._quiet

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def last_event_at(self) -> datetime | None:
        with self._lock:
            return self._last_event_at

    @property
    def recovered_through(self) -> datetime | None:
        with self._lock:
            return self._recovered_through

    def is_current(self, epoch: int | None) -> bool:
        """Whether *epoch* is the live recovery epoch (None is never current)."""
        with self._lock:
            return epoch is not None and epoch == self._current_epoch

    def current_epoch(self) -> int | None:
        """The live recovery epoch, or None when no recovery is in flight."""
        with self._lock:
            return self._current_epoch

    def _verdict_applies_locked(self, epoch: int | None) -> bool:
        # An epoch-less verdict is the legacy single-threaded contract: it
        # applies while a recovery is still in flight (or none ever started)
        # and is rejected once its epoch was invalidated (disconnect /
        # reconnect cleared the current epoch) or superseded by a newer one.
        # Epoch-aware callers (the coordinator) always pass their token.
        if epoch is None:
            return self._current_epoch is not None or self._epoch == 0
        return epoch == self._current_epoch

    def connected(self) -> None:
        with self._lock:
            self._generation += 1
            self._current_epoch = None  # invalidate any in-flight recovery
            self._state = FeedState.CONNECTING

    def recovery_started(self) -> int:
        """Begin a recovery attempt; returns its epoch token."""
        with self._lock:
            self._epoch += 1
            self._current_epoch = self._epoch
            self._state = FeedState.RESYNCHRONIZING
            return self._epoch

    def recovery_succeeded(
        self,
        *,
        last_event_at: datetime | None,
        recovered_through: datetime | None,
        epoch: int | None = None,
    ) -> FeedRecoveryResult:
        with self._lock:
            if not self._verdict_applies_locked(epoch):
                return FeedRecoveryResult(
                    ok=False,
                    error="stale recovery epoch: success superseded by "
                    "stop, disconnect or reconnect",
                )
            self._last_event_at = last_event_at
            self._recovered_through = recovered_through
            self._state = FeedState.READY
            return FeedRecoveryResult(
                ok=True,
                last_event_at=last_event_at,
                recovered_through=recovered_through,
            )

    def recovery_failed(
        self, error: str, epoch: int | None = None
    ) -> FeedRecoveryResult:
        message = str(error).strip() or "feed recovery failed"
        with self._lock:
            if not self._verdict_applies_locked(epoch):
                return FeedRecoveryResult(
                    ok=False,
                    error="stale recovery epoch: failure superseded by "
                    "stop, disconnect or reconnect",
                )
            self._state = FeedState.HALTED
            return FeedRecoveryResult(ok=False, error=message)

    def mark_stale(self) -> None:
        """Mark the current feed generation as not safe for new exposure."""
        with self._lock:
            if self._state is not FeedState.HALTED:
                self._state = FeedState.DEGRADED

    def disconnected(self) -> None:
        with self._lock:
            self._current_epoch = None  # invalidate any in-flight recovery
            if self._state is not FeedState.HALTED:
                self._state = FeedState.DEGRADED

    def record_event(self, timestamp: datetime) -> None:
        with self._lock:
            self._last_event_at = timestamp


#: Transition alias for importers outside W3B (removed by INT with the shim).
FeedSupervisor = FeedReadiness

__all__ = ["FeedState", "FeedReadiness", "FeedSupervisor", "FeedRecoveryResult"]
