"""Connection transport for ``/ws/stream`` (T1 split: connection module).

Owns socket-attach concerns: ``stream``/``from_seq`` query parsing (OPEN-2:
seq namespace + resume point only, never selection), app-scoped registry
resolution, the passive replay-run attach path, and the single writer task
(priority lanes control > ticks > barrier, seq stamped by the serializer
callback when a frame is taken, before sending; a stamped frame may never be
sent). Selection/producers live in ``stream_registry``;
envelope/sequencing in ``stream_serializer``; message handling composition
stays in ``stream.py`` (the router factory INT wires).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import parse_qs

from tradex_interfaces.queueing import WS_CLOSE_CONTROL_OVERFLOW, _enqueue_barrier
from tradex_interfaces.routes.stream_registry import (
    DEFAULT_BUFFER_FRAMES,
    DEFAULT_DETACH_GRACE_SECONDS,
    STREAM_ID_RE,
    StreamRegistry,
)

log = logging.getLogger(__name__)


def parse_stream_params(query: str) -> tuple[str | None, int | None, str | None]:
    """Parse ``?stream=<id>&from_seq=<n>``.

    Returns ``(stream_id, from_seq, error)``. An id failing the charset/length
    rule is treated as absent (server mints one, design §3.3c); a non-integer
    or negative ``from_seq`` is an error (close 1008 pre-accept).
    """
    qs = parse_qs(query)
    raw_id = qs.get("stream", [None])[0]
    stream_id = raw_id if raw_id and STREAM_ID_RE.match(raw_id) else None
    raw_seq = qs.get("from_seq", [None])[0]
    if raw_seq is None:
        return stream_id, None, None
    try:
        from_seq = int(raw_seq)
    except (TypeError, ValueError):
        return stream_id, None, "from_seq must be an integer"
    if from_seq < 0:
        return stream_id, None, "from_seq must be non-negative"
    return stream_id, from_seq, None


def resolve_stream_registry(app: Any) -> StreamRegistry:
    """App-scoped StreamRegistry (stored on the real app state, proxy-safe)."""
    state = getattr(app.state, "_real", app.state)
    existing = getattr(state, "stream_registry", None)
    if existing is not None:
        return existing
    grace = getattr(app.state, "stream_detach_grace_seconds", None)
    buffer_frames = getattr(app.state, "stream_buffer_frames", None)
    registry = StreamRegistry(
        detach_grace_seconds=(
            float(grace) if grace is not None else DEFAULT_DETACH_GRACE_SECONDS
        ),
        buffer_frames=int(buffer_frames) if buffer_frames else DEFAULT_BUFFER_FRAMES,
    )
    try:
        state.stream_registry = registry
    except Exception:  # noqa: BLE001 — exotic app state; fall back to per-app attr
        setattr(app.state, "stream_registry", registry)
    return registry


async def run_writer(
    ws: Any,
    *,
    ticks: asyncio.Queue,
    control: asyncio.Queue,
    barrier: asyncio.Queue,
    control_overflow: list[bool],
    stamp: Any,
    resume_prelude: list[dict[str, Any]] | None = None,
    take_pending_resync: Any = None,
    emit_snapshot: Any = None,
    is_current: Any = None,
) -> None:
    """Drain control first, then ticks; barrier only once ticks are empty.

    ``stamp`` is the serializer callback assigning seq when a frame is taken,
    before sending (single writer = sole sequencer, design §2.2).
    ``resume_prelude`` frames are already stamped (buffered replay, tagged
    ``replayed``, or control frames left by an overflow) and go first. A frame taken
    off a queue is stamped even if it is never sent, so the replay has it or the
    client sees a gap. ``take_pending_resync``
    returns a bare ``resync_required`` payload when a non-supersedable tick
    was dropped; it is sent sequenced before the next batch and
    ``emit_snapshot`` then queues the tap snapshot behind it.
    """
    for frame in resume_prelude or []:
        if is_current is not None and not is_current():
            return
        try:
            await ws.send_json(frame)
        except (OSError, RuntimeError):  # socket closed; receive loop cleans up
            return

    async def _get_tagged(q: asyncio.Queue, priority: int) -> tuple[int, dict[str, Any]]:
        return (priority, await q.get())

    async def _close_on_control_overflow() -> None:
        try:
            await ws.close(
                code=WS_CLOSE_CONTROL_OVERFLOW,
                reason="control queue overflow; reconnect to resync",
            )
        except (OSError, RuntimeError):  # socket already gone; receive loop cleans up
            pass

    while True:
        if is_current is not None and not is_current():
            return
        if take_pending_resync is not None:
            resync = take_pending_resync()
            if resync is not None:
                frame = stamp(resync)
                if emit_snapshot is not None:  # before the send, which can be cancelled
                    emit_snapshot()
                try:
                    await ws.send_json(frame)
                except Exception:
                    return
                continue
        batch: list[tuple[int, dict[str, Any]]] = []
        # Strict priority for anything already queued: control first.
        try:
            while True:
                batch.append((0, control.get_nowait()))
        except asyncio.QueueEmpty:
            pass
        try:
            while True:
                batch.append((1, ticks.get_nowait()))
        except asyncio.QueueEmpty:
            pass
        # Barrier last, and only once the tick queue is empty: a barrier
        # frame asserts something about bars already produced, so sending it
        # while a bar is still queued would put the ack on the wire before
        # the fact it reports.
        if not any(priority == 1 for priority, _ in batch):
            try:
                batch.append((2, barrier.get_nowait()))
            except asyncio.QueueEmpty:
                pass
        if not batch:
            if control_overflow[0]:
                await _close_on_control_overflow()
                return
            t_get = asyncio.create_task(_get_tagged(ticks, 1))
            c_get = asyncio.create_task(_get_tagged(control, 0))
            b_get = asyncio.create_task(_get_tagged(barrier, 2))
            try:
                done, _pending = await asyncio.wait(
                    {t_get, c_get, b_get},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for fut in done:
                    batch.append(fut.result())
            except asyncio.CancelledError:
                # A finished getter has taken its frame, though we never resumed.
                held = [
                    fut.result()
                    for fut in (c_get, t_get, b_get)  # priority order
                    if fut.done() and not fut.cancelled()
                ]
                for priority, payload in held:
                    if priority != 2 or ticks.empty():
                        stamp(payload)
                    elif not _enqueue_barrier(barrier, payload):
                        control_overflow[0] = True
                raise
            finally:
                for fut in (t_get, c_get, b_get):
                    if not fut.done():
                        fut.cancel()
            # A barrier that woke us while ticks also arrived must not
            # overtake them: put any barrier frame back.
            deferred: list[dict[str, Any]] = []
            kept: list[tuple[int, dict[str, Any]]] = []
            for priority, payload in batch:
                if priority == 2:
                    deferred.append(payload)
                else:
                    kept.append((priority, payload))
            if deferred and kept:
                for payload in deferred:
                    if not _enqueue_barrier(barrier, payload):
                        control_overflow[0] = True
                batch = kept
            elif deferred and not kept:
                if not ticks.empty():
                    for payload in deferred:
                        if not _enqueue_barrier(barrier, payload):
                            control_overflow[0] = True
                    batch = []
                    continue
                batch = [(2, p) for p in deferred]
        batch.sort(key=lambda item: item[0])
        try:
            # All stamped before the first send: a cancel mid-batch then loses none.
            for frame in [stamp(payload) for _, payload in batch]:
                await ws.send_json(frame)
        except Exception:  # socket closed; receive loop cleans up
            return
        if control_overflow[0]:
            await _close_on_control_overflow()
            return


async def run_passive_attach(
    ws: Any, store: StreamRegistry, run_id: str, from_seq: int | None
) -> None:
    """Attach to a replay run stream ``run:<run_id>`` (design §4, interim).

    Replays the run's buffered envelopes verbatim from ``from_seq``. The run
    itself is still driven by its originating socket/REST (T6); this attach
    is passive — inbound messages are drained until disconnect. Unknown or
    evicted runs get ``resync_required{unknown_stream}`` under a fresh epoch
    (a run whose dataset is gone cannot be re-snapshotted).
    """
    from fastapi import WebSocketDisconnect

    from tradex_interfaces.routes.stream_serializer import StreamSerializer

    space = f"run:{run_id}"
    serializer = store.lookup_run(run_id)
    try:
        if serializer is None:
            fresh = StreamSerializer()
            await ws.send_json(
                fresh.stamp(
                    {"type": "stream_opened", "stream": space, "epoch": 1, "resumed": False},
                    default_stream=space,
                    default_source="replay",
                )
            )
            await ws.send_json(
                fresh.stamp(
                    {"type": "resync_required", "stream": space, "reason": "unknown_stream"},
                    default_stream=space,
                    default_source="replay",
                )
            )
        else:
            start = from_seq or 0
            buffered = serializer.buffered_since(space, start)
            if buffered is None or start > serializer.head(space):
                reason = "buffer_evicted" if buffered is None else "seq_ahead"
                await ws.send_json(
                    serializer.stamp(
                        {"type": "resync_required", "stream": space, "reason": reason},
                        default_stream=space,
                        default_source="replay",
                    )
                )
            else:
                for frame in buffered:
                    await ws.send_json(frame)
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:  # socket closed mid-replay; nothing to clean up (passive)
        pass


__all__ = [
    "parse_stream_params",
    "resolve_stream_registry",
    "run_passive_attach",
    "run_writer",
]
