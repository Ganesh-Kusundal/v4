"""The bounded tool-calling loop: ordering, failures, the ceiling, the record."""

from __future__ import annotations

import json

from tradex_interfaces.agent import server as agent_server
from tradex_interfaces.agent.llm import AgentConfigError, TokenUsage, ToolCall
from tradex_interfaces.agent.loop import MAX_STEPS, MAX_TOOL_RESULT_CHARS, run_turn
from tradex_interfaces.agent.store import AgentStore


def _store(tmp_path) -> AgentStore:
    return AgentStore(tmp_path / "agent.db")


def test_tool_calls_are_persisted_and_emitted_in_order(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="list them",
        model=scripted([ToolCall("list_strategies", {})], "here they are"),
        emit=events.append,
    )
    kinds = [e.kind for e in events]
    assert kinds == ["tool.started", "tool.finished", "message.delta", "turn.done"]
    assert store.list_tool_calls(sid)[0]["tool_name"] == "list_strategies"
    assert events[-1].text == "here they are"
    assert [m["role"] for m in store.list_messages(sid)] == ["user", "assistant"]
    assert store.list_messages(sid)[-1]["content"] == "here they are"


def test_a_failing_tool_is_reported_and_the_turn_continues(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="run it",
        model=scripted(
            [
                ToolCall(
                    "backtest",
                    {
                        "strategy": "nope",
                        "symbol": "X",
                        "start": "2026-10-09",
                        "end": "2026-10-09",
                    },
                )
            ],
            "that strategy does not exist",
        ),
        emit=events.append,
    )
    finished = next(e for e in events if e.kind == "tool.finished")
    assert finished.status == "error" and "nope" in finished.error
    assert events[-1].kind == "turn.done"
    assert store.list_tool_calls(sid)[0]["status"] == "error"


def test_an_unknown_tool_is_a_tool_error_not_a_crash(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="do something odd",
        model=scripted([ToolCall("place_order", {"symbol": "TCS"})], "no"),
        emit=events.append,
    )
    finished = next(e for e in events if e.kind == "tool.finished")
    assert finished.status == "error"
    # The read-only gate names the tool, so the caller can see what was refused.
    assert "place_order" in finished.error
    assert events[-1].kind == "turn.done"


def test_the_step_limit_is_enforced(tmp_path, always_tool) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="loop forever",
        model=always_tool(ToolCall("list_strategies", {})),
        emit=events.append,
    )
    assert events[-1].kind == "turn.error"
    assert sum(e.kind == "tool.started" for e in events) == MAX_STEPS
    assert store.list_messages(sid)[-1]["role"] == "assistant"
    assert len(store.list_tool_calls(sid)) == MAX_STEPS


def test_the_turn_carries_the_system_prompt_and_the_users_message(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    model = scripted(text="ok")
    run_turn(
        store=store,
        session_id=sid,
        user_text="what is RELIANCE",
        model=model,
        emit=lambda e: None,
    )
    first_call = model.seen[0]
    assert first_call[0].role == "system"
    assert "read-only" in first_call[0].content
    assert first_call[-1].role == "user"
    assert first_call[-1].content == "what is RELIANCE"
    assert model.tools_seen[0] is not None and model.tools_seen[0]


def test_a_tool_result_is_fed_back_with_its_call_id(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    model = scripted([ToolCall("list_strategies", {}, id="call_abc")], "done")
    run_turn(store=store, session_id=sid, user_text="list", model=model, emit=lambda e: None)
    second_call = model.seen[1]
    assistant = second_call[-2]
    tool = second_call[-1]
    assert assistant.tool_calls[0].id == "call_abc"
    assert tool.role == "tool" and tool.tool_call_id == "call_abc"
    assert "[" in tool.content


def test_a_call_without_a_provider_id_gets_one(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    model = scripted([ToolCall("list_strategies", {}, id="")], "done")
    run_turn(store=store, session_id=sid, user_text="list", model=model, emit=lambda e: None)
    assert model.seen[1][-1].tool_call_id == "call_1"


def test_a_backtest_run_is_persisted_and_announced(tmp_path, scripted, monkeypatch) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    monkeypatch.setitem(
        agent_server.TOOL_DISPATCH,
        "backtest",
        lambda args: {"metrics": {"sharpe": 1.1}, "source": "backtest"},
    )
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="backtest it",
        model=scripted(
            [ToolCall("backtest", {"strategy": "sma_cross", "symbol": "RELIANCE"})], "done"
        ),
        emit=events.append,
    )
    saved = next(e for e in events if e.kind == "run.saved")
    run = store.get_run(saved.run_id)
    assert run is not None
    assert run["result"]["metrics"]["sharpe"] == 1.1
    assert run["args"]["symbol"] == "RELIANCE"
    assert [r["run_id"] for r in store.list_runs(sid)] == [saved.run_id]


def test_usage_is_reported_once_when_the_provider_counts_tokens(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="hi",
        model=scripted(text="hello", usage=TokenUsage(input_tokens=12, output_tokens=3)),
        emit=events.append,
    )
    usage = [e for e in events if e.kind == "usage"]
    assert len(usage) == 1
    assert (usage[0].input_tokens, usage[0].output_tokens) == (12, 3)


def test_a_provider_failure_ends_the_turn_with_an_error(tmp_path, broken) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    run_turn(
        store=store,
        session_id=sid,
        user_text="hi",
        model=broken(AgentConfigError("provider 'anthropic' is not configured")),
        emit=events.append,
    )
    assert events[-1].kind == "turn.error"
    assert "not configured" in events[-1].message
    assert store.list_messages(sid)[-1]["role"] == "assistant"
    # The reason is visible in the transcript, not only in a log line.
    assert "not configured" in store.list_messages(sid)[-1]["content"]


def test_a_large_tool_result_is_clipped_for_the_model_but_kept_in_the_run(
    tmp_path, scripted, monkeypatch
) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    big = {"equity_curve": [1.0] * 50_000}
    monkeypatch.setitem(agent_server.TOOL_DISPATCH, "backtest", lambda args: big)
    model = scripted([ToolCall("backtest", {"strategy": "s", "symbol": "TCS"})], "done")
    events: list = []
    run_turn(store=store, session_id=sid, user_text="go", model=model, emit=events.append)
    tool_message = model.seen[1][-1]
    # What the model reads is still valid JSON, and says how much was left out.
    seen = json.loads(tool_message.content)
    assert len(tool_message.content) <= MAX_TOOL_RESULT_CHARS
    assert seen["truncated"]["field"] == "equity_curve"
    assert seen["truncated"]["total"] == 50_000
    assert len(seen["equity_curve"]) == seen["truncated"]["shown"] > 0
    run = store.get_run(next(e for e in events if e.kind == "run.saved").run_id)
    assert run is not None and len(run["result"]["equity_curve"]) == 50_000


def test_a_second_turn_replays_the_first_from_the_store(tmp_path, scripted) -> None:
    store = _store(tmp_path)
    sid = store.create_session("t")
    run_turn(
        store=store,
        session_id=sid,
        user_text="first",
        model=scripted(text="answer one"),
        emit=lambda e: None,
    )
    second = scripted(text="answer two")
    run_turn(store=store, session_id=sid, user_text="second", model=second, emit=lambda e: None)
    roles_and_text = [(m.role, m.content) for m in second.seen[0][1:]]
    assert roles_and_text == [
        ("user", "first"),
        ("assistant", "answer one"),
        ("user", "second"),
    ]


def test_a_tool_that_answers_ok_false_is_reported_as_failed(
    tmp_path, scripted, monkeypatch
) -> None:
    """A timed-out lake query returns {"ok": false}; it used to be logged as a success."""
    store = _store(tmp_path)
    sid = store.create_session("t")
    failed = {"ok": False, "error": "query_failed", "detail": "INTERRUPT Error: Interrupted!"}
    monkeypatch.setitem(agent_server.TOOL_DISPATCH, "query_datalake_sql", lambda args: failed)
    model = scripted([ToolCall("query_datalake_sql", {"sql": "select 1"})], "it timed out")
    events: list = []
    run_turn(store=store, session_id=sid, user_text="go", model=model, emit=events.append)
    finished = next(e for e in events if e.kind == "tool.finished")
    assert finished.status == "error" and "Interrupted" in finished.error
    # The model still sees the tool's own failure body, not a bare error string.
    assert json.loads(model.seen[1][-1].content) == failed


def test_the_system_prompt_says_when_quotes_are_simulated(tmp_path, scripted) -> None:
    from types import SimpleNamespace

    from tradex_interfaces.agent import services

    store = _store(tmp_path)
    sid = store.create_session("t")
    model = scripted([], "ok")
    services.install(services.AgentServices(session=SimpleNamespace(broker_id="PAPER")))
    try:
        run_turn(store=store, session_id=sid, user_text="price?", model=model, emit=lambda e: None)
    finally:
        services.install(None)
    assert "PAPER broker" in model.seen[0][0].content


def test_at_the_step_limit_the_model_answers_from_what_it_has(tmp_path) -> None:
    """Twelve good results must not end in "narrow the question" with no answer."""
    from tradex_interfaces.agent.llm import ChatMessage

    class _Greedy:
        """Asks for a tool every round until it is told the steps are spent."""

        def __init__(self) -> None:
            self.seen: list[ChatMessage] = []

        def complete(self, messages, tools):
            self.seen = list(messages)
            if "every tool step" in messages[-1].content:
                return ChatMessage(role="assistant", content="here is what I found")
            return ChatMessage(
                role="assistant", content="", tool_calls=[ToolCall("list_strategies", {})]
            )

    store = _store(tmp_path)
    sid = store.create_session("t")
    events: list = []
    model = _Greedy()
    run_turn(store=store, session_id=sid, user_text="dig", model=model, emit=events.append)
    assert events[-1].kind == "turn.done" and events[-1].text == "here is what I found"
    assert sum(e.kind == "tool.started" for e in events) == MAX_STEPS
    assert store.list_messages(sid)[-1]["content"] == "here is what I found"
    # The call that was asked for but not run still gets a result message:
    # a provider rejects a tool call left without one.
    assert model.seen[-2].role == "tool" and "not run" in model.seen[-2].content
