"""W4D T5: delete, rename, auto-title and cancel-run for agent sessions."""

from __future__ import annotations

import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tradex_interfaces.agent.llm import ChatMessage
from tradex_interfaces.agent.loop import run_turn
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.routes.agent import router


class Says:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        return ChatMessage(role="assistant", content="ok")


@pytest.fixture
def store(tmp_path) -> AgentStore:
    return AgentStore(tmp_path / "agent.db")


@pytest.fixture
def client(store) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.state.api_key = None
    app.state.session_store = None
    app.state.agent_store = store
    return TestClient(app)


def test_delete_removes_the_session_and_everything_under_it(client, store) -> None:
    sid = client.post("/api/agent/sessions", json={"title": "t"}).json()["session_id"]
    store.append_message(sid, "user", "hi")
    assert client.delete(f"/api/agent/sessions/{sid}").status_code == 204
    assert client.get(f"/api/agent/sessions/{sid}/messages").status_code == 404
    assert store.list_messages(sid) == []
    assert client.delete(f"/api/agent/sessions/{sid}").status_code == 404


def test_rename_sets_the_title_and_validates_it(client) -> None:
    sid = client.post("/api/agent/sessions", json={}).json()["session_id"]
    r = client.patch(f"/api/agent/sessions/{sid}", json={"title": "  My plan "})
    assert r.status_code == 200
    assert r.json()["title"] == "My plan"
    assert client.patch(f"/api/agent/sessions/{sid}", json={"title": "  "}).status_code == 422
    assert client.patch("/api/agent/sessions/nope", json={"title": "x"}).status_code == 404


def test_first_turn_titles_an_untitled_session_and_never_overwrites(store) -> None:
    untitled = store.create_session()
    run_turn(
        store=store,
        session_id=untitled,
        user_text="Backtest RELIANCE with an EMA cross " + "x" * 200,
        model=Says(),
        emit=lambda e: None,
    )
    title = store.get_session(untitled)["title"]
    assert title.startswith("Backtest RELIANCE")
    assert len(title) <= 60

    named = store.create_session("Mine")
    run_turn(store=store, session_id=named, user_text="hello", model=Says(), emit=lambda e: None)
    assert store.get_session(named)["title"] == "Mine"


def test_cancel_stops_a_turn_before_the_model_is_asked(store) -> None:
    sid = store.create_session()
    model = Says()
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="hi",
        model=model,
        emit=events.append,
        cancel=lambda: True,
    )
    assert model.calls == 0
    assert events[-1].kind == "turn.error"
    assert events[-1].message == "cancelled"


def test_cancel_route_sets_the_active_runs_flag(client) -> None:
    sid = client.post("/api/agent/sessions", json={}).json()["session_id"]
    assert client.post(f"/api/agent/sessions/{sid}/cancel").json() == {"cancelled": False}
    flag = threading.Event()
    client.app.state.agent_cancels = {sid: flag}
    assert client.post(f"/api/agent/sessions/{sid}/cancel").json() == {"cancelled": True}
    assert flag.is_set()
    assert client.post("/api/agent/sessions/nope/cancel").status_code == 404
