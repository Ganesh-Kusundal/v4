"""AgentStore: sessions, messages, tool calls, runs and event replay."""

from __future__ import annotations

import time

import pytest
from tradex_interfaces.agent.events import MessageDelta, TurnDone
from tradex_interfaces.agent.store import AgentStore, EntityConflict, default_db_path


def _store(tmp_path) -> AgentStore:
    return AgentStore(tmp_path / "agent.db")


def test_events_replay_strictly_after_the_given_id(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    a = s.append_event(sid, MessageDelta(text="one"))
    b = s.append_event(sid, MessageDelta(text="two"))
    assert a.id > 0 and b.id > a.id
    assert [e.id for e in s.events_after(sid, after_id=a.id)] == [b.id]
    assert [e.id for e in s.events_after(sid, after_id=None)] == [a.id, b.id]
    assert s.events_after(sid, after_id=b.id) == []


def test_the_stored_id_is_the_one_that_goes_on_the_wire(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    stored = s.append_event(sid, MessageDelta(text="hi"))
    replayed = s.events_after(sid)[0]
    assert stored.id == replayed.id
    assert stored.to_sse() == replayed.to_sse()


def test_events_do_not_leak_between_sessions(tmp_path) -> None:
    s = _store(tmp_path)
    a = s.create_session("a")
    b = s.create_session("b")
    s.append_event(a, MessageDelta(text="a"))
    s.append_event(b, MessageDelta(text="b"))
    assert [e.payload()["text"] for e in s.events_after(a)] == ["a"]


def test_a_session_round_trips_with_its_messages(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("Reliance research")
    s.append_message(sid, "user", "hello")
    s.append_message(sid, "assistant", "hi")
    session = s.get_session(sid)
    assert session is not None and session["title"] == "Reliance research"
    assert [m["role"] for m in s.list_messages(sid)] == ["user", "assistant"]
    assert s.list_sessions()[0]["message_count"] == 2


def test_a_limited_message_list_keeps_the_tail_in_order(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    for i in range(5):
        s.append_message(sid, "user", f"m{i}")
    assert [m["content"] for m in s.list_messages(sid, limit=2)] == ["m3", "m4"]


def test_a_tool_call_records_its_duration_and_result(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    cid = s.start_tool_call(sid, "backtest", {"symbol": "RELIANCE"})
    time.sleep(0.005)
    row = s.finish_tool_call(cid, "ok", result={"metrics": {}})
    assert row is not None
    call = s.list_tool_calls(sid)[0]
    assert call["call_id"] == cid
    assert call["tool_name"] == "backtest"
    assert call["args"] == {"symbol": "RELIANCE"}
    assert call["status"] == "ok"
    assert call["result"] == {"metrics": {}}
    assert call["duration_ms"] >= 0 and call["finished_at"] is not None


def test_a_failed_tool_call_keeps_its_error(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    cid = s.start_tool_call(sid, "backtest", {})
    s.finish_tool_call(cid, "error", error="unknown strategy: 'nope'")
    call = s.list_tool_calls(sid)[0]
    assert call["status"] == "error"
    assert "nope" in call["error"]


def test_a_run_is_fetchable_by_id_and_listed_by_session(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    run_id = s.save_run(sid, "call-1", {"symbol": "TCS"}, {"metrics": {"sharpe": 1.2}})
    run = s.get_run(run_id)
    assert run is not None and run["result"]["metrics"]["sharpe"] == 1.2
    assert run["call_id"] == "call-1"
    assert [r["run_id"] for r in s.list_runs(sid)] == [run_id]
    assert s.get_run("nope") is None


def test_unknown_sessions_read_as_empty_not_errors(tmp_path) -> None:
    s = _store(tmp_path)
    assert s.get_session("nope") is None
    assert s.list_messages("nope") == []
    assert s.list_tool_calls("nope") == []
    assert s.list_runs("nope") == []
    assert s.events_after("nope") == []


def test_the_log_survives_reopening(tmp_path) -> None:
    path = tmp_path / "agent.db"
    first = AgentStore(path)
    sid = first.create_session("t")
    first.append_event(sid, TurnDone(text="done"))
    first.close()
    second = AgentStore(path)
    try:
        assert [e.kind for e in second.events_after(sid)] == ["turn.done"]
    finally:
        second.close()


def test_the_default_path_is_the_runtime_root(tmp_path, monkeypatch) -> None:
    runtime_root = tmp_path / "isolated-state"
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(runtime_root))
    monkeypatch.delenv("TRADEX_AGENT_DB", raising=False)
    assert default_db_path() == runtime_root / "agent_sessions.db"
    monkeypatch.setenv("TRADEX_AGENT_DB", str(tmp_path / "custom.db"))
    assert default_db_path() == tmp_path / "custom.db"


def test_a_stored_event_with_an_unreadable_payload_is_skipped(tmp_path) -> None:
    s = _store(tmp_path)
    sid = s.create_session("t")
    s._conn.execute(  # simulate a row written by an older build
        "INSERT INTO agent_events (session_id, kind, data_json, created_at)"
        " VALUES (?, 'tool.started', '{\"nope\": 1}', '2026-01-01T00:00:00+00:00')",
        (sid,),
    )
    s._conn.commit()
    assert s.events_after(sid) == []


def test_entities_are_revision_checked(tmp_path) -> None:
    s = _store(tmp_path)
    rev = s.put_entity("chat_session", "s1", {"title": "a"})
    assert rev == 1
    assert s.put_entity("chat_session", "s1", {"title": "b"}, rev) == 2
    with pytest.raises(EntityConflict) as exc:
        s.put_entity("chat_session", "s1", {"title": "c"}, rev)
    assert exc.value.stored_revision == 2
    stored = s.get_entity("chat_session", "s1")
    assert stored is not None and stored["data"] == {"title": "b"} and stored["revision"] == 2


def test_a_second_create_without_a_revision_conflicts(tmp_path) -> None:
    s = _store(tmp_path)
    s.put_entity("settings", "llm", {"model": "a"})
    with pytest.raises(EntityConflict):
        s.put_entity("settings", "llm", {"model": "b"})


def test_a_nested_goal_snapshot_round_trips_exactly(tmp_path) -> None:
    s = _store(tmp_path)
    goal = {
        "goal": {"goal_id": "g1", "status": "active", "objective": "find alpha"},
        "claims": [{"claim_id": "c1", "text": "momentum works"}],
        "criteria": [{"criterion_id": "crit_1", "text": "sharpe > 1", "status": "pending"}],
        "evidence": [{"evidence_id": "ev_1", "text": "nifty up", "assumptions": {"a": [1, 2]}}],
        "evidence_count": 1,
    }
    s.put_entity("chat_session", "s1", {"session_id": "s1", "goal": goal})
    stored = s.get_entity("chat_session", "s1")
    assert stored is not None
    assert stored["data"]["goal"] == goal


def test_entities_are_listed_and_deleted(tmp_path) -> None:
    s = _store(tmp_path)
    s.put_entity("lab_job", "j1", {"action": "walk_forward"})
    s.put_entity("lab_job", "j2", {"action": "factor_audit"})
    assert [e["entity_id"] for e in s.list_entities("lab_job")] == ["j1", "j2"]
    assert s.delete_entity("lab_job", "j1") is True
    assert s.delete_entity("lab_job", "j1") is False
    assert [e["entity_id"] for e in s.list_entities("lab_job")] == ["j2"]
