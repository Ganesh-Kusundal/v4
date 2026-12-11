"""Subscription registry: server-retained logical streams for ``/ws/stream``.

INT ruling (W3D OPEN-2 §1.2/§3.3): a logical stream is a server-side record —
selection (wanted/depth/bars/indicators + fingerprint), producers (bus
subscriptions, aggregators, indicator registry), sequencer/ring buffer (via
:class:`StreamSerializer`) and queues — keyed by ``stream=<id>``. Sockets are
ephemeral attachments. Attachment is refcounted; on last detach the stream
(and its producers) persist for a detach grace, then teardown runs once and
the seq space dies with the entry. This module is T1's "subscription
registry"; ``stream.py`` is the connection wiring and
``stream_serializer.py`` the serializer.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Callable
from typing import Any

from tradex_interfaces.queueing import BARRIER_QUEUE_MAX, CONTROL_QUEUE_MAX
from tradex_interfaces.routes.stream_serializer import (
    DEFAULT_BUFFER_FRAMES,
    StreamSerializer,
)

#: Detach grace before a retained stream's producers are torn down (design §7
#: suggested 120 s; INT fixes the final number). Overridable per app via
#: ``app.state.stream_detach_grace_seconds``.
DEFAULT_DETACH_GRACE_SECONDS = 120.0

#: Valid client-chosen stream ids (design §3.3c); anything else is server-minted.
STREAM_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _default_scheduler(delay: float, cb: Callable[[], Any]) -> Any:
    return asyncio.get_running_loop().call_later(delay, cb)


class LogicalStream:
    """One server-retained stream: selection + producers + queues + sequencer."""

    def __init__(
        self,
        stream_id: str,
        *,
        outbound_max: int,
        buffer_frames: int = DEFAULT_BUFFER_FRAMES,
        epoch: int = 1,
    ) -> None:
        self.stream_id = stream_id
        self.epoch = epoch
        self.serializer = StreamSerializer(buffer_frames=buffer_frames)
        # outbound lanes (moved from the connection closure: producers enqueue
        # here whether or not a socket is currently attached)
        self.ticks: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=outbound_max)
        self.control: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=CONTROL_QUEUE_MAX)
        self.barrier: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=BARRIER_QUEUE_MAX)
        # shared closure cells, aliased by the connection wiring
        self.dropped_cell: list[int] = [0]
        self.control_overflow_cell: list[bool] = [False]
        self.resync_pending_drops = 0
        # selection
        self.wanted: dict[Any, Any] = {}
        self.depth_mode: dict[str, str] = {}
        self.bar_keys: set[tuple[str, str]] = set()
        self.indicator_keys: set[tuple[Any, ...]] = set()
        self.selection_nonce = 0
        self.last_ltp: dict[Any, float] = {}
        # producers (built once per stream, torn down at eviction)
        self.producers_built = False
        self.bus_disposables: list[Any] = []
        self.bar_disposables: list[Any] = []
        self.bar_aggregators: dict[tuple[str, str], Any] = {}
        self.indicator_registry: Any = None
        self.indicator_stream: Any = None
        self.order_handle: list[Any] = []
        self.replay_controller: Any = None
        self.teardown_callback: Callable[[], Any] | None = None
        # attachment bookkeeping
        self.attach_count = 0
        self.attached_ws: Any = None
        self._fingerprint_history: list[tuple[int, str]] = [(0, self.fingerprint)]

    # -- selection fingerprint -------------------------------------------

    @property
    def fingerprint(self) -> str:
        """Canonical hash of the selection that determines frame meaning."""
        parts = [
            f"iid={iid}|depth={self.depth_mode.get(iid, '')}"
            for iid in sorted(str(k) for k in self.wanted)
        ]
        parts += [f"bar={i}|{iv}" for i, iv in sorted(self.bar_keys)]
        if self.selection_nonce:
            parts.append(f"nonce={self.selection_nonce}")
        parts += [
            "ind=" + "|".join(str(x) for x in spec)
            for spec in sorted(self.indicator_keys, key=repr)
        ]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def note_selection_change(self) -> None:
        """Record the fingerprint effective from the next stamped seq."""
        effective = self.serializer.head(self.stream_id) + 1
        fp = self.fingerprint
        if self._fingerprint_history[-1] != (effective, fp):
            self._fingerprint_history.append((effective, fp))

    def fingerprint_at(self, seq: int) -> str:
        fp = self._fingerprint_history[0][1]
        for effective, value in self._fingerprint_history:
            if effective <= seq:
                fp = value
            else:
                break
        return fp

    # -- resume decision (design §3.3) -------------------------------------

    def resume_decision(self, from_seq: int) -> tuple[str, Any]:
        """``("replay", frames)`` iff buffer + fingerprint allow, else resync."""
        if self.serializer.buffered_since(self.stream_id, from_seq) is None:
            if from_seq <= self.serializer.head(self.stream_id):
                return ("resync", "buffer_evicted")
        if from_seq > self.serializer.head(self.stream_id):
            return ("resync", "seq_ahead")
        if self.fingerprint_at(from_seq) != self.fingerprint:
            return ("resync", "selection_changed")
        frames = self.serializer.buffered_since(self.stream_id, from_seq)
        return ("replay", frames or [])

    def snapshot_tap_payloads(self) -> list[dict[str, Any]]:
        return self.serializer.tap_frames_for(
            self.stream_id, self.wanted, self.bar_keys
        )


class StreamRegistry:
    """App-scoped registry of logical streams + replay-run seq spaces."""

    def __init__(
        self,
        *,
        detach_grace_seconds: float = DEFAULT_DETACH_GRACE_SECONDS,
        buffer_frames: int = DEFAULT_BUFFER_FRAMES,
        scheduler: Callable[[float, Callable[[], Any]], Any] | None = None,
    ) -> None:
        self.detach_grace_seconds = detach_grace_seconds
        self.buffer_frames = buffer_frames
        self._scheduler = scheduler or _default_scheduler
        self._streams: dict[str, LogicalStream] = {}
        self._runs: dict[str, StreamSerializer] = {}
        self._eviction_handles: dict[str, Any] = {}

    # -- stream lifecycle ---------------------------------------------------

    def get(self, stream_id: str) -> LogicalStream | None:
        return self._streams.get(stream_id)

    def get_or_create(
        self, stream_id: str, *, outbound_max: int
    ) -> tuple[LogicalStream, bool]:
        existing = self._streams.get(stream_id)
        if existing is not None:
            return existing, False
        stream = LogicalStream(
            stream_id, outbound_max=outbound_max, buffer_frames=self.buffer_frames
        )
        stream.serializer.on_run_space = (
            lambda space, _ser=stream.serializer: self.register_run(space, _ser)
        )
        self._streams[stream_id] = stream
        return stream, True

    def attach(self, stream: LogicalStream) -> int:
        handle = self._eviction_handles.pop(stream.stream_id, None)
        if handle is not None:
            try:
                handle.cancel()
            except Exception:  # noqa: BLE001 — scheduler handle best-effort
                pass
        stream.attach_count += 1
        return stream.attach_count

    def detach(self, stream: LogicalStream) -> None:
        stream.attach_count = max(0, stream.attach_count - 1)
        if stream.attach_count > 0:
            return
        if self.detach_grace_seconds <= 0:
            self.evict(stream.stream_id)
            return
        self._eviction_handles[stream.stream_id] = self._scheduler(
            self.detach_grace_seconds, lambda: self.evict(stream.stream_id)
        )

    def evict(self, stream_id: str) -> None:
        stream = self._streams.get(stream_id)
        if stream is None or stream.attach_count > 0:
            return
        del self._streams[stream_id]
        self._eviction_handles.pop(stream_id, None)
        if stream.teardown_callback is not None:
            try:
                stream.teardown_callback()
            except Exception:  # noqa: BLE001 — teardown must not leak others
                pass

    # -- replay run spaces ----------------------------------------------------

    def register_run(self, space: str, serializer: StreamSerializer) -> None:
        run_id = space.split(":", 1)[1] if ":" in space else space
        self._runs[run_id] = serializer

    def lookup_run(self, run_id: str) -> StreamSerializer | None:
        return self._runs.get(run_id)

    def __len__(self) -> int:
        return len(self._streams)


__all__ = [
    "DEFAULT_DETACH_GRACE_SECONDS",
    "STREAM_ID_RE",
    "LogicalStream",
    "StreamRegistry",
]
