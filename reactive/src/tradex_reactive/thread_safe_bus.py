"""Thread-safe wrapper around ReactiveBus."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import rx
from tradex_domain.constants import MAX_LOG_SIZE

from tradex_reactive.bus import ReactiveBus


class ThreadSafeReactiveBus:
    """Thread-safe facade over :class:`ReactiveBus`.

    * ``publish()`` is serialised with a ``Lock`` so that ``on_next()``
      calls to the RxPY Subject are never interleaved.
    * The internal message log uses a bounded ``deque(maxlen=10_000)``
      instead of an unbounded list.
    """

    _DEFAULT_MAX_LOG = MAX_LOG_SIZE

    def __init__(
        self,
        bus: ReactiveBus | None = None,
        max_log: int = _DEFAULT_MAX_LOG,
        on_overflow: Callable[[str], None] | None = None,
    ) -> None:
        # RLock: a subscriber publishing through the wrapper during delivery
        # re-enters the same thread's lock (the core bus enqueues it into the
        # active drain) instead of deadlocking.
        self._lock = threading.RLock()
        self._bus = bus if bus is not None else ReactiveBus()
        self._log: Any = deque(maxlen=max_log)
        # Wire the bus's log via the declared seam.
        self._bus.set_message_log(self._log)
        if on_overflow is not None:
            self._bus.set_overflow_callback(on_overflow)

    # ------------------------------------------------------------------
    # Overflow hook plumbing (Inc3 fail-closed hook)
    # ------------------------------------------------------------------

    def set_overflow_callback(
        self, callback: Callable[[str], None] | None
    ) -> None:
        """Register the core bus's overflow callback (see ReactiveBus)."""
        with self._lock:
            self._bus.set_overflow_callback(callback)

    # ------------------------------------------------------------------
    # Publishing (serialised)
    # ------------------------------------------------------------------

    @contextmanager
    def serialized(self) -> Iterator[None]:
        """Hold the bus RLock across a multi-step dispatch sequence."""
        with self._lock:
            yield

    def defer_after_drain(self, callback: Callable[[], None]) -> bool:
        """Queue *callback* to run after the active drain while the lock is held."""
        with self._lock:
            return self._bus.defer_after_drain(callback)

    def publish(self, message: object) -> None:
        """Publish a message under a lock for thread safety."""
        with self._lock:
            self._bus.publish(message)

    # ------------------------------------------------------------------
    # Delegated read-only methods
    # ------------------------------------------------------------------

    def of_type(
        self,
        msg_type: type,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> rx.Observable:
        return self._bus.of_type(msg_type, on_subscriber_error=on_subscriber_error)

    def stream(
        self,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> rx.Observable:
        return self._bus.stream(on_subscriber_error=on_subscriber_error)

    def subscribe(
        self,
        on_next: Any = None,
        on_error: Any = None,
        on_completed: Any = None,
        max_queue_size: int | None = None,
        on_backpressure: Any = None,
        subscriber_type: str | None = None,
        on_subscriber_error: Callable[[Exception], None] | None = None,
    ) -> Any:
        with self._lock:
            return self._bus.subscribe(
                on_next=on_next,
                on_error=on_error,
                on_completed=on_completed,
                max_queue_size=max_queue_size,
                on_backpressure=on_backpressure,
                subscriber_type=subscriber_type,
                on_subscriber_error=on_subscriber_error,
            )

    def replay(
        self,
        start: Any | None = None,
        end: Any | None = None,
    ) -> rx.Observable:
        return self._bus.replay(start=start, end=end)

    def dispose(self) -> None:
        with self._lock:
            self._bus.dispose()


