"""``/api/agent/entities`` — revision-checked durable entity CRUD."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.routes.agent import router


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "agent.db"


def _app(db_path) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.api_key = None
    app.state.session_store = None
    app.state.agent_store = AgentStore(db_path)
    return app


@pytest.fixture
def client(db_path) -> TestClient:
    return TestClient(_app(db_path))


def test_a_session_with_goal_round_trips(client) -> None:
    goal = {"goal": {"goal_id": "g1", "status": "active"}, "evidence": [{"text": "x"}]}
    r = client.put(
        "/api/agent/entities/chat_session/s1",
        json={"data": {"session_id": "s1", "title": "t", "goal": goal}, "revision": None},
    )
    assert r.status_code == 200
    assert r.json()["revision"] == 1
    got = client.get("/api/agent/entities/chat_session/s1").json()
    assert got["data"]["goal"] == goal
    assert got["revision"] == 1


def test_a_stale_revision_is_refused_with_the_stored_one(client) -> None:
    client.put("/api/agent/entities/settings/llm", json={"data": {"v": 1}, "revision": None})
    client.put("/api/agent/entities/settings/llm", json={"data": {"v": 2}, "revision": 1})
    r = client.put("/api/agent/entities/settings/llm", json={"data": {"v": 3}, "revision": 1})
    assert r.status_code == 409
    assert r.json()["detail"] == {"message": "stale revision", "stored_revision": 2}
    assert client.get("/api/agent/entities/settings/llm").json()["data"] == {"v": 2}


def test_entity_survives_an_app_restart(db_path) -> None:
    first = TestClient(_app(db_path))
    first.put(
        "/api/agent/entities/chat_session/s9",
        json={"data": {"session_id": "s9", "goal": {"goal": {"goal_id": "g9"}}}, "revision": None},
    )
    first.close()

    second = TestClient(_app(db_path))
    got = second.get("/api/agent/entities/chat_session/s9").json()
    assert got["data"]["goal"] == {"goal": {"goal_id": "g9"}}
    assert got["revision"] == 1


def test_listing_and_deleting_entities(client) -> None:
    client.put("/api/agent/entities/lab_job/j1", json={"data": {"a": 1}, "revision": None})
    client.put("/api/agent/entities/lab_job/j2", json={"data": {"a": 2}, "revision": None})
    listed = client.get("/api/agent/entities/lab_job").json()
    assert [e["entity_id"] for e in listed] == ["j1", "j2"]
    assert client.delete("/api/agent/entities/lab_job/j1").status_code == 204
    assert client.get("/api/agent/entities/lab_job/j1").status_code == 404


def test_a_missing_entity_is_404(client) -> None:
    assert client.get("/api/agent/entities/chat_session/nope").status_code == 404
