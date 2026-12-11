"""W4D T4: one model port, a provider key store, and the /settings/llm routes.

Lives beside the code because ``interfaces/tests/agent`` is not W4D's directory
(INT may move it at the 4a merge). No test here reaches a real provider.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tradex_interfaces.agent.llm import (
    AgentConfigError,
    ChatMessage,
    ToolCall,
    get_chat_model,
)
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.routes.agent import router

KEY = "sk-secret-1234567890"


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


def test_store_keeps_a_key_per_provider_and_can_clear_it(store) -> None:
    assert store.get_provider_key("anthropic") is None
    store.set_provider_key("anthropic", KEY)
    assert store.get_provider_key("anthropic") == KEY
    assert store.get_provider_key("openai") is None
    store.set_provider_key("anthropic", None)
    assert store.get_provider_key("anthropic") is None


def test_get_chat_model_uses_the_supplied_key_over_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    assert get_chat_model("anthropic", api_key=KEY)._api_key == KEY
    assert get_chat_model("anthropic")._api_key == "from-env"


def test_settings_never_return_the_key(client) -> None:
    r = client.put(
        "/api/agent/settings/llm",
        json={"provider": "anthropic", "model": "claude-3-5-sonnet-latest", "api_key": KEY},
    )
    assert r.status_code == 200, r.text
    got = client.get("/api/agent/settings/llm")
    assert got.json()["provider"] == "anthropic"
    assert got.json()["model"] == "claude-3-5-sonnet-latest"
    assert got.json()["keys"]["anthropic"] == {"configured": True, "hint": KEY[-4:]}
    assert KEY not in got.text
    assert KEY not in r.text


def test_settings_reject_unknown_provider_and_model_not_in_catalogue(client) -> None:
    assert client.put("/api/agent/settings/llm", json={"provider": "nope"}).status_code == 422
    # A model the provider does not list is an error, not a silent default.
    bad = client.put("/api/agent/settings/llm", json={"provider": "openai", "model": "claude-x"})
    assert bad.status_code == 422


def test_models_route_under_settings_lists_the_catalogue(client) -> None:
    body = client.get("/api/agent/settings/llm/models", params={"provider": "openai"}).json()
    assert "gpt-4o-mini" in {m["id"] for m in body["models"]}


def test_a_stored_key_reaches_the_model_the_route_builds(client, monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("TRADEX_AGENT_PROVIDER", raising=False)
    client.put("/api/agent/settings/llm", json={"provider": "anthropic", "api_key": KEY})
    from tradex_interfaces.routes.agent import get_agent_model

    request = type("R", (), {"app": client.app})()
    assert get_agent_model(request)._api_key == KEY


def test_settings_test_route_reports_failure_without_raising(client) -> None:
    class Down:
        def complete(self, messages, tools):
            raise AgentConfigError("provider 'anthropic' is not configured")

    client.app.state.agent_model = Down()
    r = client.post("/api/agent/settings/llm/test")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "provider 'anthropic' is not configured"}

    class Up:
        def complete(self, messages, tools):
            return ChatMessage(role="assistant", content="pong")

    client.app.state.agent_model = Up()
    assert client.post("/api/agent/settings/llm/test").json()["ok"] is True


def test_a_rejected_tool_call_is_an_error_not_a_model_swap(store) -> None:
    from tradex_interfaces.agent.loop import run_turn

    class Model:
        n = 0

        def complete(self, messages, tools):
            self.n += 1
            if self.n == 1:
                return ChatMessage(
                    role="assistant", tool_calls=[ToolCall(name="place_order", id="c1")]
                )
            return ChatMessage(role="assistant", content="done")

    model = Model()
    events: list = []
    sid = store.create_session()
    run_turn(store=store, session_id=sid, user_text="x", model=model, emit=events.append)
    finished = [e for e in events if e.kind == "tool.finished"]
    assert finished[0].status == "error"
    assert "not allowed" in finished[0].error
    assert model.n == 2  # the same model answered both rounds
