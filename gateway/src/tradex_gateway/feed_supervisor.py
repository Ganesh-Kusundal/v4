"""FeedSupervisor: single-owner actor for feed-state transitions (C11).

Strangler step from the gateway reliability workstream (T34): all
feed-selection work (rebalance on subscribe/unsubscribe, periodic stale
checks) is serialized through one thread. Connector I/O still happens
inside the hub's rebalance implementation on this thread for now; moving
I/O to connector workers that report back as events is T36. Client-visible
semantics are unchanged: subscribe/unsubscribe remain synchronous for
callers (the actor completes a future), tick publishing stays on broker
recv threads (hot path, freshness only).
"""

from __future__ import annotations

import logging
import queue
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _RebalanceRequest:
    future: Future | None = None


class FeedSupervisor:
    """Serializes rebalance + monitor-cycle execution onto one thread."""

    def __init__(self, hub: Any, interval: float, timeout: float = 60.0) -> None:
        self._timeout = timeout
        self._hub = hub
        self._interval = interval
        self._queue: queue.Queue[_RebalanceRequest | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def thread(self) -> threading.Thread | None:
        return self._thread

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name="gateway-feed-supervisor", daemon=True
            )
            self._thread.start()

    def request_rebalance(self) -> str | None:
        """Run one rebalance on the actor thread; block until it completes."""
        self.start()
        future: Future = Future()
        self._queue.put(_RebalanceRequest(future=future))
        return future.result(timeout=self._timeout)

    def stop(self) -> None:
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is None:
            return
        self._queue.put(None)
        thread.join(timeout=5.0)

    def _run(self) -> None:
        while True:
            try:
                request = self._queue.get(timeout=self._interval)
            except queue.Empty:
                self._guarded(self._hub._monitor_cycle)
                continue
            if request is None:
                return
            self._process(request)

    def _process(self, request: _RebalanceRequest) -> None:
        try:
            result = self._hub._rebalance()
        except BaseException as exc:  # noqa: BLE001 - always complete the future
            log.exception("feed supervisor rebalance failed")
            if request.future is not None:
                request.future.set_exception(exc)
            return
        if request.future is not None:
            request.future.set_result(result)

    @staticmethod
    def _guarded(fn: Any) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 - monitor must survive a bad cycle
            log.exception("live monitor iteration failed")
