"""The agent event protocol: one wire format for a turn.

A turn is a stream of events, not a single response. Everything a client needs
to render it — a tool starting, a tool failing, the assistant's text, the run it
produced — is one of these, and every event can be written to the session log
and replayed later with the same id it had live. That is why the classes live
here rather than in the loop: the store, the SSE route and the tests all have to
agree on the shape, and a dict would let them drift.

Wire format (one SSE block per event)::

    id: 12
    event: tool.finished
    data: {"call_id":"…","tool":"backtest","status":"ok","duration_ms":41}

``id`` is assigned by whoever owns the sequence — ``Sequence`` in tests, the
store's ``agent_events`` rowid in production — so a reconnect can say
``Last-Event-ID: 12`` and get exactly what it missed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields, replace
from typing import Any, ClassVar


@dataclass(frozen=True, kw_only=True)
class Event:
    """Base event. ``id`` is 0 until a sequence or the store assigns one."""

    id: int = 0
    kind: ClassVar[str] = "event"

    def payload(self) -> dict[str, Any]:
        """The event's own fields, without the transport id."""
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "id"}

    def envelope(self, session_id: str) -> dict[str, Any]:
        """This event as one typed message on the app's single stream.

        ``type`` is ``agent.<kind>``; ``session_id`` scopes it. The per-session
        SSE routes stay for replay, but live delivery to a UI is meant to be
        this envelope on ``/ws/stream`` rather than a second connection.
        """
        return {
            "type": f"agent.{self.kind}",
            "session_id": session_id,
            "id": self.id,
            "data": self.payload(),
        }

    def to_sse(self) -> str:
        body = json.dumps(self.payload(), separators=(",", ":"), default=str)
        return f"id: {self.id}\nevent: {self.kind}\ndata: {body}\n\n"


@dataclass(frozen=True, kw_only=True)
class SessionCreated(Event):
    session_id: str
    kind: ClassVar[str] = "session.created"


@dataclass(frozen=True, kw_only=True)
class MessageDelta(Event):
    """A block of assistant text that has been produced in full."""

    text: str
    kind: ClassVar[str] = "message.delta"


@dataclass(frozen=True, kw_only=True)
class ToolCallStarted(Event):
    call_id: str
    tool: str
    args: dict[str, Any]
    kind: ClassVar[str] = "tool.started"


@dataclass(frozen=True, kw_only=True)
class ToolCallFinished(Event):
    call_id: str
    tool: str
    status: str
    duration_ms: int = 0
    error: str | None = None
    kind: ClassVar[str] = "tool.finished"


@dataclass(frozen=True, kw_only=True)
class RunSaved(Event):
    run_id: str
    kind: ClassVar[str] = "run.saved"


@dataclass(frozen=True, kw_only=True)
class UiFrame(Event):
    """A generated-pane frame, composed from a tool result.

    The payload is OpenUI Lang whose props are references only (a symbol, an
    interval, a run id); the cockpit resolves them against its own read-only
    routes. The model never authors one, so the pane cannot show a number that
    no tool produced.
    """

    lang: str
    kind: ClassVar[str] = "ui.frame"


@dataclass(frozen=True, kw_only=True)
class Usage(Event):
    input_tokens: int = 0
    output_tokens: int = 0
    kind: ClassVar[str] = "usage"


@dataclass(frozen=True, kw_only=True)
class TurnDone(Event):
    text: str = ""
    kind: ClassVar[str] = "turn.done"


@dataclass(frozen=True, kw_only=True)
class TurnError(Event):
    message: str
    kind: ClassVar[str] = "turn.error"


#: Kind → class, so a stored row can be rebuilt as the event it was.
EVENT_TYPES: dict[str, type[Event]] = {
    cls.kind: cls
    for cls in (
        SessionCreated,
        MessageDelta,
        ToolCallStarted,
        ToolCallFinished,
        RunSaved,
        UiFrame,
        Usage,
        TurnDone,
        TurnError,
    )
}


def event_from_stored(*, id: int, kind: str, data: dict[str, Any]) -> Event | None:
    """Rebuild a stored event, or ``None`` for a kind this build does not know.

    Returning ``None`` instead of raising keeps an old session log readable
    after a deploy that renamed an event: dropping one unknown frame is better
    than a 500 that loses the whole transcript.
    """
    event_type = EVENT_TYPES.get(str(kind))
    if event_type is None:
        return None
    try:
        return event_type(id=int(id), **dict(data))
    except TypeError:
        return None


@dataclass
class Sequence:
    """Monotonic event ids for tests and any producer without a store."""

    next_id: int = 0

    def emit(self, event: Event) -> Event:
        self.next_id += 1
        return replace(event, id=self.next_id)


def parse_sse_block(block: str) -> dict[str, Any]:
    """Parse one SSE block into ``{"id", "event", "data"}``.

    Shared by the tests and by replay so a client's view of the stream is
    parsed by the same code that wrote it.
    """
    out: dict[str, Any] = {"id": None, "event": None, "data": {}}
    data_lines: list[str] = []
    for line in block.splitlines():
        if line.startswith("id:"):
            raw_id = line[3:].strip()
            out["id"] = int(raw_id) if raw_id.isdigit() else None
        elif line.startswith("event:"):
            out["event"] = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        raw = "\n".join(data_lines)
        out["data"] = json.loads(raw) if raw else {}
    return out
