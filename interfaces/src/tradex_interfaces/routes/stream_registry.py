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
import itertools
import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from tradex_interfaces.queueing import BARRIER_QUEUE_MAX, CONTROL_QUEUE_MAX
from tradex_interfaces.routes.stream_serializer import (
    DEFAULT_BUFFER_FRAMES,
    StreamSerializer,
)

log = logging.getLogger(__name__)

#: Detach grace before a retained stream's producers are torn down (design §7
#: suggested 120 s; INT fixes the final number). Overridable per app via
#: ``app.state.stream_detach_grace_seconds``.
DEFAULT_DETACH_GRACE_SECONDS = 120.0

#: Valid client-chosen stream ids (design §3.3c); anything else is server-minted.
STREAM_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


_HOLDER_SEQ = itertools.count(1)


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
        # Unique per object, so a late release cannot touch a same-named successor.
        self.holder = f"{stream_id}#{next(_HOLDER_SEQ)}"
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
        self.writer_task: Any = None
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
                log.warning("stream teardown failed client=%s", stream.holder, exc_info=True)
        # The seq space dies with the entry (module docstring) — including the
        # replay run spaces it stamped (S8): purge every ``_runs`` entry that
        # maps to this stream's serializer and every ``run:<id>`` buffer it
        # holds, or they leak for the life of the process and can never be
        # resumed again.
        serializer = stream.serializer
        stale_runs = [rid for rid, ser in self._runs.items() if ser is serializer]
        for rid in stale_runs:
            del self._runs[rid]
        serializer.purge_run_spaces()

    # -- replay run spaces ----------------------------------------------------

    def register_run(self, space: str, serializer: StreamSerializer) -> None:
        run_id = space.split(":", 1)[1] if ":" in space else space
        self._runs[run_id] = serializer

    def lookup_run(self, run_id: str) -> StreamSerializer | None:
        return self._runs.get(run_id)

    def __len__(self) -> int:
        return len(self._streams)


# -- FeedService-owned shared bar aggregators (W3D T7) -----------------------
#
# One BarAggregator per (instrument, timeframe) for the live path and per
# (instrument, timeframe, run_id) for replay runs, instead of one per socket.
# The registry instance is stored on the session's FeedService
# (``market_feed.stream_bar_aggregators``) when a feed exists, else app-scoped.
# Each subscriber registers an ``on_frame`` callback; the shared aggregator's
# frames fan out to every registered callback. Handles delegate the
# aggregator API (seed_*/flush) but ``dispose`` releases only that
# subscriber — the shared aggregator is disposed when its last holder leaves.
# Trade-off vs per-socket aggregators: seeding (subscribe_bars seeds) applies
# to the shared bar state, so a second socket's seed affects the first.
#
# Exactly-once feeding (fix round): every subscriber's stream loop calls
# ``handle.on_quote`` for the same bus quote, so feeding is gated to ONE
# feeder per entry — the first registered holder. Non-feeder ``on_quote``
# calls are no-ops; frames still fan out to all. When the feeder is
# released, ownership transfers to the next holder. ``seed_*`` stays
# ungated (seeding a shared aggregator is the documented semantics above);
# ``flush`` stays ungated (its only caller is the sole-holder replay path).


class _SharedAggregatorEntry:
    def __init__(self, aggregator: Any) -> None:
        self.aggregator = aggregator
        self.callbacks: dict[int, Callable[[Any], None]] = {}
        #: id(callback) of the one holder allowed to feed quotes (exactly-once).
        self.feeder_id: int | None = None


class SharedBarAggregatorHandle:
    """One subscriber's view of a shared aggregator."""

    def __init__(
        self,
        registry: SharedBarAggregatorRegistry,
        key: tuple[str, str, str | None],
        callback: Callable[[Any], None],
        aggregator: Any,
    ) -> None:
        object.__setattr__(self, "_registry", registry)
        object.__setattr__(self, "_key", key)
        object.__setattr__(self, "_callback", callback)
        object.__setattr__(self, "_aggregator", aggregator)

    @property
    def shared_aggregator(self) -> Any:
        return object.__getattribute__(self, "_aggregator")

    @property
    def is_feeder(self) -> bool:
        """Whether this holder is the entry's exactly-once quote feeder."""
        return object.__getattribute__(self, "_registry").is_feeder(
            object.__getattribute__(self, "_key"),
            object.__getattribute__(self, "_callback"),
        )

    def on_quote(self, *args: Any, **kwargs: Any) -> Any:
        """Feed one quote — honored only for the feeder holder.

        Every subscriber's bus loop calls this for the same quote; gating
        to the feeder keeps aggregation exactly-once (volume counted once)
        while frames still fan out to all holders.
        """
        if not self.is_feeder:
            return None
        return object.__getattribute__(self, "_aggregator").on_quote(*args, **kwargs)

    def dispose(self, *, flush: bool = True) -> None:
        """Release this subscriber; dispose the shared aggregator if last."""
        object.__getattribute__(self, "_registry").release(
            object.__getattribute__(self, "_key"),
            object.__getattribute__(self, "_callback"),
            flush=flush,
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_aggregator"), name)


class SharedBarAggregatorRegistry:
    """Feed-owned ``(instrument, timeframe[, run_id]) -> BarAggregator`` map."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str | None], _SharedAggregatorEntry] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def aggregator_for(
        self,
        instrument_id: str,
        timeframe_value: str,
        *,
        run_id: str | None = None,
    ) -> Any | None:
        with self._lock:
            entry = self._entries.get((str(instrument_id), str(timeframe_value), run_id))
        return entry.aggregator if entry is not None else None

    def get_or_create(
        self,
        *,
        instrument_id: str,
        timeframe_value: str,
        on_frame: Callable[[Any], None],
        run_id: str | None = None,
        provisional: bool = False,
    ) -> SharedBarAggregatorHandle:
        from tradex_domain.enums import Timeframe
        from tradex_market_data.aggregator import BarAggregator

        key = (str(instrument_id), str(timeframe_value), run_id)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = _SharedAggregatorEntry(None)

                # Fan out through the entry so late subscribers join delivery
                # without recreating the aggregator.
                def _dispatch(frame: Any, _entry: _SharedAggregatorEntry = entry) -> None:
                    for cb in list(_entry.callbacks.values()):
                        try:
                            cb(frame)
                        except Exception:  # noqa: BLE001 — one bad subscriber
                            log.exception("shared bar frame subscriber failed")

                entry.aggregator = BarAggregator(
                    str(instrument_id),
                    Timeframe(str(timeframe_value)),
                    on_frame=_dispatch,
                    run_id=run_id,
                    provisional=provisional,
                )
                self._entries[key] = entry
            entry.callbacks[id(on_frame)] = on_frame
            if entry.feeder_id is None or entry.feeder_id not in entry.callbacks:
                entry.feeder_id = id(on_frame)
        return SharedBarAggregatorHandle(self, key, on_frame, entry.aggregator)

    def is_feeder(
        self,
        key: tuple[str, str, str | None],
        callback: Callable[[Any], None],
    ) -> bool:
        with self._lock:
            entry = self._entries.get(key)
            return entry is not None and entry.feeder_id == id(callback)

    def release(
        self,
        key: tuple[str, str, str | None],
        callback: Callable[[Any], None],
        *,
        flush: bool = True,
    ) -> None:
        aggregator: Any | None = None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return
            entry.callbacks.pop(id(callback), None)
            if entry.feeder_id == id(callback):
                # Ownership transfer: next holder becomes the feeder.
                entry.feeder_id = next(iter(entry.callbacks), None)
            if not entry.callbacks:
                del self._entries[key]
                aggregator = entry.aggregator
        if aggregator is not None:
            aggregator.dispose(flush=flush)


def resolve_bar_aggregator_registry(app: Any, session: Any) -> SharedBarAggregatorRegistry:
    """The feed-owned shared aggregator registry for this session/app.

    Stored on the ``FeedService`` instance (``session.market_feed``) when one
    exists — the feed owns the one-per-(instrument, timeframe) aggregators —
    else app-scoped (paper/no-feed test sessions).
    """
    feed = getattr(session, "market_feed", None)
    if feed is not None:
        # isinstance, not None-check: duck-typed fake sessions (MagicMock)
        # auto-create this attribute as a mock, which must not be mistaken
        # for a registry.
        registry = getattr(feed, "stream_bar_aggregators", None)
        if isinstance(registry, SharedBarAggregatorRegistry):
            return registry
        registry = SharedBarAggregatorRegistry()
        try:
            feed.stream_bar_aggregators = registry
            return registry
        except Exception:  # noqa: BLE001 — frozen/fake feed: app scope
            pass
    state = getattr(app, "state", None)
    if state is None:
        return SharedBarAggregatorRegistry()
    registry = getattr(state, "stream_bar_aggregators", None)
    if not isinstance(registry, SharedBarAggregatorRegistry):
        registry = SharedBarAggregatorRegistry()
        try:
            state.stream_bar_aggregators = registry
        except Exception:  # noqa: BLE001 — proxy state may refuse
            pass
    return registry


__all__ = [
    "DEFAULT_DETACH_GRACE_SECONDS",
    "STREAM_ID_RE",
    "LogicalStream",
    "SharedBarAggregatorHandle",
    "SharedBarAggregatorRegistry",
    "StreamRegistry",
    "resolve_bar_aggregator_registry",
]
