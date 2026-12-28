"""Envelope + sequencing + ring buffer + last-frame tap for ``/ws/stream``.

INT ruling (W3D OPEN-2, ``.superpowers/sdd/w3d-open2-design.md`` §2/§3.4):

- One envelope for live and replay (T2), extended by ``quote``/``depth`` types
  (corrections envelope row). Legacy frames keep their bare top-level fields
  verbatim and gain additive envelope fields ``v, stream, seq, ts_event,
  ts_emit, source`` plus ``payload`` = the bare frame dict. The bare fields
  drop only when the ``/ws/stream`` alias dies at 4c.
- ``seq`` is per logical stream (live stream id, or ``run:<run_id>`` for a
  replay run), assigned in wire order when the single writer takes a frame,
  before sending; a frame can be stamped and never sent. Frames dropped or
  purged before that consume no seq, so the wire is contiguous by
  construction. Supersedable drops (quote/depth/forming bar)
  are silent; a dropped non-supersedable frame (closed bar, indicator push,
  replay bar) is signalled by the writer with a sequenced
  ``resync_required`` — see :func:`classify_drop`.
- The serializer owns the per-space ring buffer (resume replay, §3.3) and the
  last-sent-frame tap per selection key (tap-first snapshot, §3.2).
"""

from __future__ import annotations

import copy
from collections import deque
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

ENVELOPE_VERSION = 1

#: Ring buffer bound per stream space (INT to fix final numbers, design §7).
DEFAULT_BUFFER_FRAMES = 8192

Source = Literal["live", "paper", "replay", "backtest"]


class EventType(StrEnum):
    """Every outbound frame type on the stream socket, incl. quote/depth."""

    QUOTE = "quote"
    DEPTH = "depth"
    BAR = "bar"
    INDICATOR = "indicator"
    FILL = "fill"
    POSITION = "position"
    ORDER = "order"
    SUBSCRIBED = "subscribed"
    UNSUBSCRIBED = "unsubscribed"
    SUBSCRIBED_ORDERS = "subscribed_orders"
    UNSUBSCRIBED_ORDERS = "unsubscribed_orders"
    SUBSCRIBED_BARS = "subscribed_bars"
    UNSUBSCRIBED_BARS = "unsubscribed_bars"
    INDICATOR_SUBSCRIBED = "indicator-subscribed"
    INDICATOR_UNSUBSCRIBED = "indicator-unsubscribed"
    ERROR = "error"
    STATS = "stats"
    FEED_STATUS = "feed_status"
    REPLAY_STARTED = "replay-started"
    REPLAY_PAUSED = "replay-paused"
    REPLAY_RESUMED = "replay-resumed"
    REPLAY_SPEED = "replay-speed"
    REPLAY_STEPPED = "replay-stepped"
    REPLAY_DONE = "replay-done"
    REPLAY_STOPPED = "replay-stopped"
    REPLAY_ERROR = "replay-error"
    STREAM_OPENED = "stream_opened"
    RESYNC_REQUIRED = "resync_required"
    SNAPSHOT_COMPLETE = "snapshot_complete"


class Envelope(BaseModel):
    """The one wire schema for live and replay frames (master §5 signature)."""

    v: int = ENVELOPE_VERSION
    stream: str
    seq: int = Field(ge=1)
    type: EventType
    ts_event: datetime | None = None
    ts_emit: datetime
    source: Source
    payload: dict[str, Any]


def validate_envelope(frame: dict[str, Any]) -> Envelope:
    """Parse a wire frame against the one envelope schema. Raises on drift."""
    return Envelope(
        v=int(frame.get("v", ENVELOPE_VERSION)),
        stream=str(frame["stream"]),
        seq=int(frame["seq"]),
        type=EventType(str(frame["type"])),
        ts_event=_coerce_ts(frame.get("ts_event")),
        ts_emit=_coerce_ts(frame.get("ts_emit")) or datetime.now(UTC),
        source=_normalize_source(frame),
        payload=dict(frame.get("payload") or {}),
    )


def _normalize_source(frame: dict[str, Any]) -> Source:
    """Envelope source for validation.

    Wire frames keep the bare legacy ``source`` verbatim at top level (bar
    frames carry ``live``/``sim`` until 4c); the envelope source lives in
    ``payload``-level normalization here: ``sim`` and any run_id frame are
    ``replay``.
    """
    payload = frame.get("payload") or {}
    if payload.get("run_id") or frame.get("source") == "sim":
        return "replay"
    src = frame.get("source")
    return src if src in ("live", "paper", "replay", "backtest") else "live"  # type: ignore[return-value]


def _coerce_ts(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def space_for_payload(payload: dict[str, Any], default_stream: str) -> str:
    """Seq namespace: ``run:<run_id>`` for replay frames, else the live stream."""
    run_id = payload.get("run_id")
    if run_id:
        run_id = str(run_id)
        return run_id if run_id.startswith("run:") else f"run:{run_id}"
    return default_stream


def source_for_payload(payload: dict[str, Any], default: Source) -> Source:
    if payload.get("run_id") or payload.get("source") == "sim":
        return "replay"
    src = payload.get("source")
    if src in ("live", "paper", "replay", "backtest"):
        return src  # type: ignore[return-value]
    return default


def classify_drop(payload: dict[str, Any]) -> bool:
    """True if losing this frame is superseded by a newer same-key frame.

    Supersedable: quote, depth, forming (non-closed) live bar. Everything
    else — closed bar, indicator push, any replay bar — is non-supersedable:
    dropping it must surface as a sequenced ``resync_required`` because the
    client cannot recover the fact from a later frame.
    """
    frame_type = payload.get("type")
    if frame_type in ("quote", "depth"):
        return True
    if frame_type == "bar":
        if payload.get("run_id"):
            return False
        return payload.get("closed") is not True
    return False


def _tap_key(space: str, payload: dict[str, Any]) -> tuple[Any, ...]:
    return (
        space,
        str(payload.get("type", "")),
        str(payload.get("instrument", "")),
        str(payload.get("interval", "")),
        str(payload.get("closed", "")),
        str(payload.get("id", "")),
    )


class StreamSerializer:
    """Single-writer sequencer for one logical stream (all its seq spaces).

    The writer calls :meth:`stamp` when it takes a frame, before sending; a
    stamped frame may never be sent. Stamped frames are
    appended verbatim to the per-space ring buffer (what a resumed client is
    sent again, tagged ``replayed``) and tapped per selection key for snapshots.
    """

    def __init__(self, *, buffer_frames: int = DEFAULT_BUFFER_FRAMES) -> None:
        self._buffer_frames = max(1, buffer_frames)
        self._seq: dict[str, int] = {}
        self._buffers: dict[str, deque[dict[str, Any]]] = {}
        self._tap: dict[tuple[Any, ...], dict[str, Any]] = {}
        #: invoked with the space when a run space is first stamped
        self.on_run_space: Any = None

    # -- sequencing ------------------------------------------------------

    def head(self, space: str) -> int:
        return self._seq.get(space, 0)

    def floor(self, space: str) -> int:
        """Lowest seq still buffered (``head+1`` when the buffer is empty)."""
        buf = self._buffers.get(space)
        if buf:
            return int(buf[0]["seq"])
        return self.head(space) + 1

    def spaces(self) -> list[str]:
        return list(self._seq)

    def purge_run_spaces(self) -> None:
        """Drop every ``run:<id>`` seq space this serializer holds.

        Replay-run state is per-run (S8): once the owning logical stream is
        evicted nothing can resume those spaces again, so the deep-copied
        frames, their seq heads, and their tap payloads are pure leak. Live
        spaces are untouched, and a serializer holding no run spaces is a
        no-op.
        """
        for space in [s for s in list(self._buffers) if s.startswith("run:")]:
            del self._buffers[space]
            self._seq.pop(space, None)
        for key in [
            k for k in list(self._tap) if str(k[0]).startswith("run:")
        ]:
            del self._tap[key]

    def stamp(
        self,
        payload: dict[str, Any],
        *,
        default_stream: str,
        default_source: Source = "live",
        ts_event: Any = None,
    ) -> dict[str, Any]:
        """Assign the next seq for the payload's space and wrap additively."""
        space = space_for_payload(payload, default_stream)
        seq = self._seq.get(space, 0) + 1
        self._seq[space] = seq
        if space.startswith("run:") and self.on_run_space is not None:
            self.on_run_space(space)
        bare = copy.deepcopy(payload)
        ts_emit = datetime.now(UTC)
        frame: dict[str, Any] = {
            **bare,
            "v": ENVELOPE_VERSION,
            "stream": space,
            "seq": seq,
            "ts_event": _ts_iso(ts_event or payload.get("marked_at")),
            "ts_emit": ts_emit.isoformat(),
            # bare legacy "source" (live/sim on bars) stays verbatim at top
            # level until 4c; validate_envelope normalizes it to the
            # envelope source. Frames without a bare source gain it here.
            "source": bare.get("source", source_for_payload(payload, default_source)),
            "payload": bare,
        }
        if frame.get("type") == "snapshot_complete":
            # Anchor seq = this marker's own seq (last snapshot frame's seq).
            frame["snapshot_seq"] = seq
        self._buffers.setdefault(space, deque(maxlen=self._buffer_frames)).append(
            copy.deepcopy(frame)
        )
        self._tap[_tap_key(space, payload)] = bare
        return frame

    # -- resume / snapshot reads -----------------------------------------

    def buffered_since(self, space: str, from_seq: int) -> list[dict[str, Any]] | None:
        """Buffered frames `(from_seq, head]` verbatim, or None if evicted."""
        if from_seq < self.floor(space) - 1 and from_seq < self.head(space):
            # buffer no longer reaches back to from_seq (from_seq == head-1
            # with an empty buffer is the caught-up case: floor == head+1
            # only when nothing is buffered, handled below)
            if not self._buffers.get(space):
                return [] if from_seq >= self.head(space) else None
            return None
        buf = self._buffers.get(space) or deque()
        return [copy.deepcopy(f) for f in buf if int(f["seq"]) > from_seq]

    def tap_frame(
        self, space: str, frame_type: str, *, instrument: str = "", interval: str = ""
    ) -> dict[str, Any] | None:
        """Last sent bare payload for a selection key (bars: closed preferred)."""
        if frame_type == "bar":
            closed = self._tap.get(
                _tap_key(
                    space,
                    {
                        "type": "bar",
                        "instrument": instrument,
                        "interval": interval,
                        "closed": True,
                    },
                )
            )
            if closed is not None:
                return copy.deepcopy(closed)
        got = self._tap.get(
            _tap_key(space, {"type": frame_type, "instrument": instrument, "interval": interval})
        )
        return copy.deepcopy(got) if got is not None else None

    def tap_frames_for(
        self, space: str, wanted: dict[Any, Any], bar_keys: Any
    ) -> list[dict[str, Any]]:
        """Bare tap payloads covering the current selection (snapshot §3.2)."""
        out: list[dict[str, Any]] = []
        for iid in wanted:
            q = self._tap.get(_tap_key(space, {"type": "quote", "instrument": str(iid)}))
            if q is not None:
                out.append(copy.deepcopy(q))
            d = self._tap.get(_tap_key(space, {"type": "depth", "instrument": str(iid)}))
            if d is not None:
                out.append(copy.deepcopy(d))
        for key in bar_keys:
            iid, interval = key
            for closed_flag in (True, False):
                b = self._tap.get(
                    _tap_key(
                        space,
                        {
                            "type": "bar",
                            "instrument": str(iid),
                            "interval": str(interval),
                            "closed": closed_flag,
                        },
                    )
                )
                if b is not None:
                    out.append(copy.deepcopy(b))
        return out


def _ts_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


__all__ = [
    "DEFAULT_BUFFER_FRAMES",
    "ENVELOPE_VERSION",
    "Envelope",
    "EventType",
    "Source",
    "StreamSerializer",
    "classify_drop",
    "source_for_payload",
    "space_for_payload",
    "validate_envelope",
]
