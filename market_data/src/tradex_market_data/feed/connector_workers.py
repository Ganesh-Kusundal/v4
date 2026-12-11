"""Connector workers: one thread per (broker, stream kind) owning socket I/O.

All broker subscribe/unsubscribe/stop calls from the hub execute on these
workers (T36, finding G2), so no supervisor/hub lock is ever held across a
network operation and a slow subscribe cannot block unrelated threads —
callers that need the result wait on the returned future, callers that
must not block don't.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")


class ConnectorWorkers:
    """Lazily-created daemon worker per (broker, kind), FIFO command queue."""

    def __init__(self, timeout: float = 30.0) -> None:
        # Deadline for call_sync; the hub passes GATEWAY_REQUEST_TIMEOUT.
        self._timeout = timeout
        self._lock = threading.Lock()
        self._queues: dict[tuple[str, str], queue.Queue] = {}
        self._threads: dict[tuple[str, str], threading.Thread] = {}

    def call(self, broker: str, kind: str, fn: Callable[[], T]) -> Future[T]:
        work_queue = self._queue_for(broker, kind)
        future: Future[T] = Future()
        work_queue.put((fn, future))
        return future

    def call_sync(self, broker: str, kind: str, fn: Callable[[], T]) -> T:
        # A timeout raises TimeoutError, which callers treat as a broker error.
        # shortcut: the hung call keeps its worker thread; later calls on the
        # same (broker, kind) queue behind it and time out in turn.
        return self.call(broker, kind, fn).result(timeout=self._timeout)

    def stop_all(self, timeout: float = 5.0) -> None:
        with self._lock:
            threads = list(self._threads.values())
            queues = list(self._queues.values())
            self._threads.clear()
            self._queues.clear()
        for work_queue in queues:
            work_queue.put(None)
        for thread in threads:
            thread.join(timeout=timeout)

    def _queue_for(self, broker: str, kind: str) -> queue.Queue:
        key = (broker, kind)
        with self._lock:
            existing = self._queues.get(key)
            if existing is not None:
                return existing
            work_queue: queue.Queue = queue.Queue()
            thread = threading.Thread(
                target=self._run,
                args=(work_queue,),
                name=f"gateway-connector-{broker}-{kind}",
                daemon=True,
            )
            self._queues[key] = work_queue
            self._threads[key] = thread
            thread.start()
            return work_queue

    @staticmethod
    def _run(work_queue: queue.Queue) -> None:
        while True:
            item = work_queue.get()
            if item is None:
                return
            fn, future = item
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001 - surface via future
                if not future.done():
                    future.set_exception(exc)
            else:
                if not future.done():
                    future.set_result(result)


__all__ = ["ConnectorWorkers"]
