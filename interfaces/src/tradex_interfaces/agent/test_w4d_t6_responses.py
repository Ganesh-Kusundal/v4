"""W4D T6: a typed response model for every agent route, and the one-stream contract."""

from __future__ import annotations

import inspect

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tradex_interfaces.agent.events import ToolCallStarted
from tradex_interfaces.agent.llm import ChatMessage
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.routes.agent import router

#: Routes whose body is not JSON: SSE streams.
_STREAMS = {"post_message", "replay_events"}


def _routes() -> list[APIRoute]:
    return [r for r in router.routes if isinstance(r, APIRoute)]


def test_every_json_route_has_a_response_model() -> None:
    missing = [
        r.name
        for r in _routes()
        if r.name not in _STREAMS and r.status_code != 204 and r.response_model is None
    ]
    assert missing == []


def test_no_route_is_annotated_with_a_bare_dict() -> None:
    bare = [
        r.name for r in _routes() if "dict" in str(inspect.signature(r.endpoint).return_annotation)
    ]
    assert bare == []


def test_an_event_is_an_envelope_on_the_one_stream() -> None:
    event = ToolCallStarted(id=7, call_id="c", tool="backtest", args={"a": 1})
    assert event.envelope("s1") == {
        "type": "agent.tool.started",
        "session_id": "s1",
        "id": 7,
        "data": {"call_id": "c", "tool": "backtest", "args": {"a": 1}},
    }


def test_a_turn_is_also_published_to_the_stream_hook(tmp_path) -> None:
    class Says:
        def complete(self, messages, tools):
            return ChatMessage(role="assistant", content="hi")

    app = FastAPI()
    app.include_router(router)
    app.state.api_key = None
    app.state.session_store = None
    app.state.agent_store = AgentStore(tmp_path / "a.db")
    app.state.agent_model = Says()
    published: list[dict] = []
    app.state.stream_publish = published.append  # W3D supplies the real one
    client = TestClient(app)
    sid = client.post("/api/agent/sessions", json={}).json()["session_id"]
    client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "yo"})
    types = [e["type"] for e in published]
    assert types[0] == "agent.message.delta"
    assert types[-1] == "agent.turn.done"
    assert {e["session_id"] for e in published} == {sid}
