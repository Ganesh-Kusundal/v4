"""The SSE event protocol: ids, wire format, and rebuilding a stored event."""

from __future__ import annotations

from tradex_interfaces.agent.events import (
    EVENT_TYPES,
    Event,
    MessageDelta,
    Sequence,
    SessionCreated,
    ToolCallFinished,
    ToolCallStarted,
    TurnDone,
    TurnError,
    Usage,
    event_from_stored,
    parse_sse_block,
)


def test_events_serialise_to_sse_with_monotonic_ids() -> None:
    seq = Sequence()
    a = seq.emit(MessageDelta(text="hi"))
    b = seq.emit(TurnDone(text="hi"))
    assert a.id == 1 and b.id == 2
    assert a.to_sse().startswith("id: 1\nevent: message.delta\ndata: ")
    assert parse_sse_block(b.to_sse())["data"] == {"text": "hi"}


def test_the_transport_id_is_not_part_of_the_payload() -> None:
    event = Sequence().emit(MessageDelta(text="hi"))
    assert event.payload() == {"text": "hi"}


def test_a_block_carries_its_kind_and_id() -> None:
    block = parse_sse_block(Sequence().emit(SessionCreated(session_id="s1")).to_sse())
    assert block == {"id": 1, "event": "session.created", "data": {"session_id": "s1"}}


def test_every_event_kind_round_trips_through_the_registry() -> None:
    events: list[Event] = [
        MessageDelta(text="t"),
        ToolCallStarted(call_id="c1", tool="backtest", args={"symbol": "RELIANCE"}),
        ToolCallFinished(call_id="c1", tool="backtest", status="ok", duration_ms=7),
        TurnError(message="boom"),
        Usage(input_tokens=3, output_tokens=4),
    ]
    for event in events:
        rebuilt = event_from_stored(id=9, kind=event.kind, data=event.payload())
        assert rebuilt is not None
        assert rebuilt.id == 9 and rebuilt.kind == event.kind
        assert rebuilt.payload() == event.payload()


def test_an_unknown_stored_kind_is_skipped_not_fatal() -> None:
    assert event_from_stored(id=1, kind="holiday.special", data={}) is None
    assert "holiday.special" not in EVENT_TYPES


def test_a_payload_that_does_not_fit_the_event_is_skipped_not_fatal() -> None:
    # An older build stored a different shape under the same kind.
    assert event_from_stored(id=1, kind="tool.started", data={"nope": 1}) is None


def test_an_event_defaults_to_id_zero_until_it_is_emitted() -> None:
    assert MessageDelta(text="x").id == 0
