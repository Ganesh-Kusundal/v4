"""``/api/agent`` — sessions, SSE turns, replay, runs and the schema routes."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_agent import server as agent_server
from tradex_agent.events import parse_sse_block
from tradex_agent.llm import AgentConfigError, ToolCall
from tradex_agent.schemas import ALLOWED_TOOL_NAMES, TOOL_SPECS
from tradex_agent.store import AgentStore
from tradex_interfaces.routes.agent import MAX_MESSAGE_CHARS, router


def _sse(text: str) -> list[dict]:
    blocks = [block.strip() for block in text.split("\n\n") if block.strip()]
    return [parse_sse_block(block) for block in blocks]


@pytest.fixture
def app(tmp_path) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.agent_store = AgentStore(tmp_path / "agent.db")
    return app


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def _new_session(client: TestClient) -> str:
    return client.post("/api/agent/sessions", json={"title": "t"}).json()["session_id"]


def test_the_coverage_route_reads_the_store_not_a_window(client, monkeypatch) -> None:
    import pandas as pd

    class _Store:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def symbols(self) -> list[str]:
            return ["RELIANCE"]

        def read(self, symbols=None, **kwargs) -> pd.DataFrame:
            return pd.DataFrame(
                {"timestamp": pd.to_datetime(["2026-11-05 09:15", "2026-11-06 15:14"])}
            )

    monkeypatch.setattr("tradex_market_data.parquet_storage.ParquetStorage", _Store)

    r = client.get("/api/agent/coverage", params={"symbol": "RELIANCE"})
    assert r.status_code == 200
    body = r.json()
    assert body["last"] == "2026-11-06T15:14:00"
    assert body["sessions"] == 2
    assert body["source"] == "datalake"

    counted = client.get("/api/agent/coverage").json()
    assert counted["symbol"] is None
    assert counted["symbols"] == 1


def test_the_coverage_route_rejects_an_empty_exchange(client) -> None:
    r = client.get("/api/agent/coverage", params={"symbol": "RELIANCE", "exchange": ""})
    assert r.status_code == 422


def test_a_turn_streams_tool_events_then_done(client, app, scripted) -> None:
    app.state.agent_model = scripted([ToolCall("list_strategies", {})], "here they are")
    sid = _new_session(client)
    r = client.post(
        f"/api/agent/sessions/{sid}/messages",
        json={"text": "list strategies"},
        headers={"accept": "text/event-stream"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    kinds = [b["event"] for b in _sse(r.text)]
    assert kinds[-1] == "turn.done" and "tool.finished" in kinds
    assert _sse(r.text)[-1]["data"]["text"] == "here they are"


def test_tool_calls_come_back_with_their_results(client, app, scripted) -> None:
    app.state.agent_model = scripted([ToolCall("list_strategies", {})], "here they are")
    sid = _new_session(client)
    streamed = _sse(client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "go"}).text)
    started = next(b for b in streamed if b["event"] == "tool.started")

    calls = client.get(f"/api/agent/sessions/{sid}/tool-calls").json()
    assert len(calls) == 1
    call = calls[0]
    assert call["call_id"] == started["data"]["call_id"]
    assert (call["tool_name"], call["args"], call["status"]) == ("list_strategies", {}, "ok")
    assert call["result"] and call["started_at"]
    assert client.get("/api/agent/sessions/nope/tool-calls").status_code == 404


def test_the_streamed_ids_are_the_stored_ones(client, app, scripted) -> None:
    app.state.agent_model = scripted(text="hello")
    sid = _new_session(client)
    streamed = _sse(client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "hi"}).text)
    replayed = _sse(client.get(f"/api/agent/sessions/{sid}/events").text)
    assert [b["id"] for b in replayed] == [b["id"] for b in streamed]


def test_replay_after_an_event_id_does_not_duplicate(client, app, scripted) -> None:
    app.state.agent_model = scripted(text="hello")
    sid = _new_session(client)
    first = _sse(client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "list"}).text)
    last_id = first[-1]["id"]
    replayed = _sse(client.get(f"/api/agent/sessions/{sid}/events?after={last_id}").text)
    assert replayed == []


def test_last_event_id_header_replays_the_same_way(client, app, scripted) -> None:
    app.state.agent_model = scripted(text="hello")
    sid = _new_session(client)
    first = _sse(client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "one"}).text)
    second = _sse(
        client.get(
            f"/api/agent/sessions/{sid}/events",
            headers={"last-event-id": str(first[0]["id"])},
        ).text
    )
    assert [b["id"] for b in second] == [b["id"] for b in first[1:]]


def test_an_oversized_message_is_refused_before_any_model_call(client, app, scripted) -> None:
    model = scripted(text="never")
    app.state.agent_model = model
    sid = _new_session(client)
    r = client.post(
        f"/api/agent/sessions/{sid}/messages", json={"text": "x" * (MAX_MESSAGE_CHARS + 1)}
    )
    assert r.status_code == 413
    assert model.calls == 0


def test_an_empty_message_is_a_client_error(client, app, scripted) -> None:
    app.state.agent_model = scripted(text="never")
    sid = _new_session(client)
    assert (
        client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "   "}).status_code == 400
    )


def test_a_malformed_body_is_a_client_error(client) -> None:
    sid = _new_session(client)
    r = client.post(
        f"/api/agent/sessions/{sid}/messages",
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422


def test_an_unknown_session_is_a_404(client) -> None:
    assert client.get("/api/agent/sessions/nope/messages").status_code == 404
    assert client.post("/api/agent/sessions/nope/messages", json={"text": "hi"}).status_code == 404
    assert client.get("/api/agent/sessions/nope/events").status_code == 404


def test_the_transcript_is_listable_after_a_turn(client, app, scripted) -> None:
    app.state.agent_model = scripted(text="an answer")
    sid = _new_session(client)
    client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "a question"})
    messages = client.get(f"/api/agent/sessions/{sid}/messages").json()
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "a question"),
        ("assistant", "an answer"),
    ]
    sessions = client.get("/api/agent/sessions").json()
    assert [s["id"] for s in sessions] == [sid]


def test_tools_are_the_read_only_specs(client) -> None:
    body = client.get("/api/agent/tools").json()
    assert body["tools"] == TOOL_SPECS
    names = {spec["name"] for spec in body["tools"]}
    # The registry equals the W4D T2 inventory: the four wave-1 tools plus the
    # ported Node tools, with no confirm, arm or write tool among them.
    assert names == set(ALLOWED_TOOL_NAMES)
    assert {"search_instruments", "get_quote", "propose_order"} <= names


def test_models_are_static_and_defaulted(client, monkeypatch) -> None:
    monkeypatch.delenv("TRADEX_AGENT_PROVIDER", raising=False)
    monkeypatch.delenv("TRADEX_AGENT_MODEL", raising=False)
    body = client.get("/api/agent/models").json()
    assert body["provider"] == "echo"
    assert body["default"] == body["models"][0]["id"]


def test_a_provider_failure_is_streamed_as_a_turn_error(client, app, broken) -> None:
    app.state.agent_model = broken(AgentConfigError("provider 'openai' is not configured"))
    sid = _new_session(client)
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "hi"})
    assert r.status_code == 200
    assert [b["event"] for b in _sse(r.text)][-1] == "turn.error"
    assert "not configured" in _sse(r.text)[-1]["data"]["message"]


def test_a_run_is_listed_and_fetchable(client, app, scripted, monkeypatch) -> None:
    monkeypatch.setitem(
        agent_server.TOOL_DISPATCH,
        "backtest",
        lambda args: {"metrics": {"sharpe": 0.9}, "source": "backtest"},
    )
    app.state.agent_model = scripted(
        [ToolCall("backtest", {"strategy": "sma_cross", "symbol": "RELIANCE"})], "done"
    )
    sid = _new_session(client)
    client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "backtest it"})

    runs = client.get(f"/api/agent/sessions/{sid}/runs").json()
    assert len(runs) == 1
    assert "result" not in runs[0]

    detail = client.get(f"/api/agent/runs/{runs[0]['run_id']}").json()
    assert detail["result"]["metrics"]["sharpe"] == 0.9
    assert client.get("/api/agent/runs/nope").status_code == 404


def test_the_real_app_mounts_the_agent_router(tmp_path, monkeypatch) -> None:
    from tradex_interfaces.fastapi_app import create_app

    client = TestClient(create_app(session=None))
    assert client.get("/api/agent/tools").status_code == 200


def test_a_silent_turn_sends_keepalives_that_are_not_stored(client, app, monkeypatch) -> None:
    """A slow model round must not look like a dead stream to the chat page."""
    import time

    from tradex_agent.llm import ChatMessage
    from tradex_interfaces.routes import agent as agent_routes

    class _Slow:
        def complete(self, messages, tools):
            time.sleep(0.3)
            return ChatMessage(role="assistant", content="done")

    monkeypatch.setattr(agent_routes, "_KEEPALIVE_S", 0.05)
    app.state.agent_model = _Slow()
    sid = _new_session(client)
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "hi"})
    kinds = [b["event"] for b in _sse(r.text)]
    assert "llm_waiting" in kinds and kinds[-1] == "turn.done"
    replayed = [b["event"] for b in _sse(client.get(f"/api/agent/sessions/{sid}/events").text)]
    assert "llm_waiting" not in replayed and replayed[-1] == "turn.done"


def test_a_second_turn_is_refused_while_one_is_running(client, app, scripted) -> None:
    import threading

    app.state.agent_model = scripted([], "ok")
    sid = _new_session(client)
    app.state.agent_cancels = {sid: threading.Event()}  # a turn in flight
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "again"})
    assert r.status_code == 409 and "still answering" in r.json()["detail"]
    # ...and once it ends the session takes a message again.
    app.state.agent_cancels.clear()
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "again"})
    assert r.status_code == 200
    assert sid not in app.state.agent_cancels


def test_a_tool_can_call_the_apps_own_routes(client, app, scripted) -> None:
    """`_api` runs the app's route in-process from the turn's worker thread."""

    @app.get("/api/safety")
    def _safety() -> dict:
        return {"orders_allowed": False, "orders_allowed_reason": "kill switch"}

    app.state.agent_model = model = scripted([ToolCall("get_trading_state", {})], "halted")
    sid = _new_session(client)
    r = client.post(f"/api/agent/sessions/{sid}/messages", json={"text": "can I trade?"})
    assert [b["event"] for b in _sse(r.text)][-1] == "turn.done"
    seen = json.loads(model.seen[1][-1].content)
    assert seen["safety"]["orders_allowed_reason"] == "kill switch"
    assert seen["day"]["error"] == "http_404"  # a missing route is a stated failure


_MOVERS = {
    "id": "t1",
    "tool": "top_movers",
    "row_count": 5,
    "columns": ["symbol", "prev_close", "close", "pct_change"],
    "rows": [{"symbol": "CGCL", "prev_close": 215.33, "close": 248.0, "pct_change": 15.17}],
}


def _plan(client, **extra) -> dict:
    body = {"question": "top gainers today?", "answer": "CGCL led.", "tables": [_MOVERS], **extra}
    r = client.post("/api/agent/visualize", json=body)
    assert r.status_code == 200
    return r.json()


def test_the_model_picks_the_layout_but_cannot_name_what_is_not_there(client, app, scripted) -> None:
    app.state.agent_model = scripted(
        text='Sure: {"text": "collapsed", "blocks": ['
        '{"kind": "bars", "table": "t1", "label": "symbol", "value": "pct_change", "title": "Top gainers"},'
        '{"kind": "bars", "table": "t1", "label": "symbol", "value": "invented"},'
        '{"kind": "bars", "table": "t1", "label": "symbol", "value": "symbol"},'
        '{"kind": "pie", "table": "t1"},'
        '{"kind": "table", "table": "ghost"},'
        '{"kind": "table", "table": "t1", "columns": ["close", "nope"]}]}'
    )
    plan = _plan(client)
    assert plan["source"] == "model" and plan["text"] == "collapsed"
    assert plan["blocks"] == [
        {"kind": "bars", "table": "t1", "label": "symbol", "value": "pct_change", "title": "Top gainers"},
        {"kind": "table", "table": "t1", "columns": ["close"]},
    ]
    # The model saw shapes, not the session: one tool-less call.
    assert app.state.agent_model.tools_seen == [[]]


def test_fixed_rules_lay_out_the_answer_when_the_model_does_not(client, app, scripted, broken) -> None:
    expected = [
        {"kind": "bars", "table": "t1", "label": "symbol", "value": "pct_change"},
        {"kind": "table", "table": "t1"},
    ]
    for model in (scripted(text="I would use a bar chart."), broken(RuntimeError("no key"))):
        app.state.agent_model = model
        plan = _plan(client)
        assert (plan["source"], plan["text"], plan["blocks"]) == ("rules", "collapsed", expected)
    assert _plan(client, tables=[]) == {"source": "rules", "text": "shown", "blocks": []}
