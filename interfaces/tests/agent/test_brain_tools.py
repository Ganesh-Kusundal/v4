"""The brain's MCP tools, called through ``handle_request`` like a client would."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import tradex_agent.brain_validate as brain_validate
from tradex_agent import brain_tools, server
from tradex_agent.brain_cli import _parser
from tradex_agent.schemas import (
    ALLOWED_TOOL_NAMES,
    CHAT_TOOL_SPECS,
    MCP_ONLY_TOOL_NAMES,
    TOOL_ARG_MODELS,
    is_order_capable_name,
)
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.brain_ledger import BrainLedger

SIX = (
    "brain_list_runs", "brain_get_run", "rule_set_save",
    "rule_set_list", "rule_set_get", "rule_set_validate",
)
_RULES = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 30}).to_dict()
_SAVE = {"name": "tcs-trend-v1", "rule_set": _RULES, "symbols": ["TCS"], "timeframe": "5m"}
_WINDOW = {"start": "2026-09-21", "end": "2026-09-25"}
_DAYS = [date(2026, 9, 21) + timedelta(days=d) for d in range(5)]


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    return tmp_path


def call(tool: str, /, **arguments) -> tuple[bool, dict | str]:
    """As the local stdio MCP server calls it (the write tools' only door)."""
    result = server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": arguments}},
        allow_mcp_only=True,
    )["result"]
    text = result["content"][0]["text"]
    is_error = bool(result.get("isError"))
    return is_error, text if is_error else json.loads(text)


def _bars() -> list[Candle]:
    inst = Equity.of("NSE", "TCS")
    out = []
    for n, day in enumerate(_DAYS):
        for i in range(75):
            px = Price(value=Decimal(str(round(1000 + 20 * math.sin((n * 75 + i) / 8.0), 2))))
            out.append(Candle(
                instrument=inst, timeframe=Timeframe.M5,
                ohlc=OHLC(open=px, high=px, low=px, close=px), volume=Quantity(value=Decimal(1000)),
                timestamp=datetime.combine(day, datetime.min.time())
                + timedelta(hours=9, minutes=15 + 5 * i),
            ))
    return out


def test_tools_list_advertises_the_six_tools():
    body = server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, allow_mcp_only=True
    )
    assert set(SIX) <= {t["name"] for t in body["result"]["tools"]}
    assert set(SIX) <= set(ALLOWED_TOOL_NAMES) == set(TOOL_ARG_MODELS)


def test_write_tools_are_refused_and_unlisted_unless_the_caller_opts_in(runtime):
    listed = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert not {t["name"] for t in listed["result"]["tools"]} & MCP_ONLY_TOOL_NAMES
    for name, args in (("rule_set_save", _SAVE), ("rule_set_validate", {"name": "x", **_WINDOW})):
        with pytest.raises(PermissionError):
            server._dispatch(name, dict(args))
    assert list(runtime.rglob("*")) == []


def test_the_stdio_server_saves_a_rule_set(runtime):
    import io

    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "rule_set_save", "arguments": _SAVE}})
    out = io.StringIO()
    server.serve(io.StringIO(line + "\n"), out)
    assert "isError" not in json.loads(out.getvalue())["result"]
    assert (runtime / "brain" / "rule_sets" / "tcs-trend-v1.json").is_file()


def test_none_of_the_new_names_is_order_capable():
    assert not [n for n in SIX if is_order_capable_name(n)]


def test_brain_list_runs_on_a_missing_ledger_creates_no_file(runtime):
    assert call("brain_list_runs") == (False, {"runs": []})
    assert call("brain_get_run", run_id="nope")[0] is True
    assert list(runtime.rglob("*")) == []


def _seed_ledger(runtime) -> str:
    (runtime / "brain").mkdir()
    ledger = BrainLedger(runtime / "brain" / "brain.sqlite")
    run_id = ledger.create_run({"symbols": ["TCS"], "risk": Decimal("0.5")},
                               RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 30}))
    cycle = ledger.record_cycle(
        run_id, 0, (date(2026, 9, 21), date(2026, 9, 25)), 1,
        {"net_pnl": Decimal("12.5"), "trades": 3}, {"note": "d"},
        equity_end=1.0, equity_peak=1.0, drawdown=0.0,
    )
    ledger.record_proposal(
        cycle, source="neighbour", prompt="", reply="", diagnosis="d", hypothesis="h",
        diff={"params.fast": 8}, status="invalid", reason="not in the grid",
    )
    ledger.close()
    return run_id


def test_brain_get_run_returns_the_ledgers_rows(runtime):
    run_id = _seed_ledger(runtime)
    assert call("brain_list_runs")[1]["runs"][0]["run_id"] == run_id
    error, run = call("brain_get_run", run_id=run_id)
    assert not error
    assert set(run) == {"run", "versions", "cycles", "proposals", "tried"}
    assert run["run"]["run_id"] == run_id
    assert run["versions"][0]["strategy_id"] == "sma_cross"
    assert run["tried"][0]["status"] == "seed"
    assert run["cycles"][0]["window"] == ["2026-09-21", "2026-09-25"]
    assert run["cycles"][0]["scorecard"]["trades"] == 3
    assert run["proposals"][0]["status"] == "invalid"
    json.dumps(run, allow_nan=False)
    assert call("brain_get_run", run_id="nope")[0] is True


def _fingerprint(root) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_ledger_reads_do_not_write_the_file(runtime):
    run_id = _seed_ledger(runtime)
    db = sqlite3.connect(runtime / "brain" / "brain.sqlite")
    db.execute("ALTER TABLE brain_run DROP COLUMN error")  # a pre-migration file
    db.commit()
    db.close()
    before = _fingerprint(runtime)
    assert sorted(before) == ["brain/brain.sqlite"]  # no -wal/-shm left behind
    call("brain_list_runs")
    call("brain_get_run", run_id=run_id)  # may be an error on this file; must not migrate it
    assert _fingerprint(runtime) == before


def test_rule_set_reads_do_not_write_the_report_store(runtime, monkeypatch):
    run_id = _seed_ledger(runtime)  # a ledger file with no report table
    call("rule_set_save", **_SAVE)
    before = _fingerprint(runtime)
    status = call("rule_set_list")[1]["rule_sets"][0]["validation"]
    assert status == "not_evaluated"
    assert call("rule_set_get", name="tcs-trend-v1")[1]["validation"] == "not_evaluated"
    assert _fingerprint(runtime) == before
    assert run_id  # the ledger side of the same file is untouched too

    monkeypatch.setattr(brain_tools, "TRAIN_DAYS", 3)
    monkeypatch.setattr(brain_tools, "TEST_DAYS", 2)
    bars = _bars()
    monkeypatch.setattr(brain_validate, "load_bars", lambda *_: bars)
    assert not call("rule_set_validate", name="tcs-trend-v1", **_WINDOW)[0]
    stored = _fingerprint(runtime)
    call("rule_set_list")
    call("rule_set_get", name="tcs-trend-v1")
    assert _fingerprint(runtime) == stored


def test_rule_set_save_writes_one_file_and_returns_identity(runtime):
    error, out = call("rule_set_save", **_SAVE)
    assert not error
    assert out["identity"].startswith("ruleset:tcs-trend-v1@")
    assert [p for p in runtime.rglob("*") if p.is_file()] == [
        runtime / "brain" / "rule_sets" / "tcs-trend-v1.json"
    ]
    assert out["path"].endswith("tcs-trend-v1.json")
    assert call("rule_set_save", **_SAVE)[0] is True  # already exists
    error, got = call("rule_set_get", name="tcs-trend-v1")
    assert not error and got["identity"] == out["identity"]
    assert got["validation"] == "not_evaluated" and got["symbols"] == ["TCS"]


@pytest.mark.parametrize("name", ["../x", "/tmp/x", "x/y"])
def test_rule_set_save_cannot_leave_the_folder(name, runtime):
    error, text = call("rule_set_save", **{**_SAVE, "name": name})
    assert error and "name" in text
    assert [p for p in runtime.rglob("*") if p.is_file()] == []
    assert call("rule_set_get", name=name)[0] is True


def test_rule_set_save_refuses_extra_keys(runtime):
    assert call("rule_set_save", **_SAVE, capital=1_000_000)[0] is True
    assert call("rule_set_save", **{**_SAVE, "rule_set": {**_RULES, "capital": 1}})[0] is True
    assert [p for p in runtime.rglob("*") if p.is_file()] == []


def test_train_and_test_days_are_the_validate_clis_defaults():
    args = _parser().parse_args(["validate", "--strategy", "sma_cross", "--symbols", "X",
                                 "--timeframe", "5m", "--from", "2026-01-01", "--to", "2026-01-02"])
    assert (brain_tools.TRAIN_DAYS, brain_tools.TEST_DAYS) == (args.train_days, args.test_days)


def test_rule_set_validate_stores_a_report_under_the_identity_and_list_shows_it(
    runtime, monkeypatch
):
    monkeypatch.setattr(brain_tools, "TRAIN_DAYS", 3)
    monkeypatch.setattr(brain_tools, "TEST_DAYS", 2)
    bars = _bars()
    monkeypatch.setattr(brain_validate, "load_bars", lambda *_: bars)
    identity = call("rule_set_save", **_SAVE)[1]["identity"]
    row = call("rule_set_list")[1]["rule_sets"][0]
    assert row == {"name": "tcs-trend-v1", "identity": identity, "strategy_id": "sma_cross",
                   "symbols": ["TCS"], "timeframe": "5m", "validation": "not_evaluated"}
    assert not (runtime / "brain" / "brain.sqlite").exists()  # listing created no store

    error, out = call("rule_set_validate", name="tcs-trend-v1", **_WINDOW)
    assert not error and out["identity"] == identity and out["report_id"]
    assert len(out["criteria"]) == 6 and isinstance(out["failures"], list)
    assert out["passed"] is (not out["failures"])
    status = call("rule_set_list")[1]["rule_sets"][0]["validation"]
    assert status == ("passed" if out["passed"] else "not_promoted")
    assert call("rule_set_get", name="tcs-trend-v1")[1]["validation"] == status


def test_rule_set_validate_no_verdict_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(brain_validate, "load_bars", lambda *_: [])
    identity = call("rule_set_save", **_SAVE)[1]["identity"]
    error, out = call("rule_set_validate", name="tcs-trend-v1", **_WINDOW)
    assert not error
    assert out["identity"] == identity and out["passed"] is False
    assert "no lake bars" in out["no_verdict"]
    assert call("rule_set_validate", name="missing-one", **_WINDOW)[0]


def test_a_bad_rule_set_file_is_reported_and_the_rest_listed(runtime):
    call("rule_set_save", **_SAVE)
    (runtime / "brain" / "rule_sets" / "broken.json").write_text("{not json")
    (runtime / "brain" / "rule_sets" / "Bad Name.json").write_text("{}")
    error, out = call("rule_set_list")
    assert not error
    assert [r["name"] for r in out["rule_sets"]] == ["tcs-trend-v1"]
    assert sorted(u["file"] for u in out["unreadable"]) == ["Bad Name.json", "broken.json"]
    assert all(u["error"] for u in out["unreadable"])


@pytest.mark.parametrize(
    ("window", "argument"),
    [
        ({"start": "2026-09-25", "end": "2026-09-21"}, "end"),
        ({"start": "20260921", "end": "2026-09-25"}, "start"),
        ({"start": "2026-09-21", "end": "2026-9-25"}, "end"),
        ({"start": "2026-02-30", "end": "2026-09-25"}, "start"),
    ],
)
def test_rule_set_validate_refuses_a_bad_window_naming_the_argument(window, argument):
    call("rule_set_save", **_SAVE)
    error, text = call("rule_set_validate", name="tcs-trend-v1", **window)
    assert error and text.startswith(f"error: {argument}:")


def test_rule_set_validate_passes_the_frozen_gate_arguments(monkeypatch):
    seen = {}

    def spy(base, symbols, timeframe, start, end, **kw):
        seen.update(kw, base=base, symbols=symbols, timeframe=timeframe, start=start, end=end)
        raise brain_validate.NoVerdict("spy")

    monkeypatch.setattr(brain_tools, "validate_rules", spy)
    identity = call("rule_set_save", **_SAVE)[1]["identity"]
    assert call("rule_set_validate", name="tcs-trend-v1", **_WINDOW)[1]["no_verdict"] == "spy"
    assert seen["frozen"] is True and seen["report_strategy_id"] == identity
    assert (seen["train_days"], seen["test_days"]) == (250, 65)
    assert seen["db"] == brain_tools.brain_store_path()
    assert (seen["symbols"], seen["timeframe"]) == (("TCS",), "5m")
    assert (seen["start"], seen["end"]) == (date(2026, 9, 21), date(2026, 9, 25))


def test_save_refuses_a_long_note_and_a_free_form_source():
    assert call("rule_set_save", **_SAVE, note="x" * 2001)[0] is True
    assert call("rule_set_save", **_SAVE, source={"run": "r"})[0] is True
    assert call("rule_set_save", **_SAVE, source={"run_id": "r1", "version": 2})[0] is False


def test_a_non_finite_number_is_never_a_result():
    with pytest.raises(ValueError):
        brain_tools._plain({"value": float("nan")})


def test_the_chat_loop_neither_advertises_nor_runs_the_mcp_only_tools(
    tmp_path, runtime, scripted
):
    from tradex_agent.llm import ToolCall
    from tradex_agent.loop import run_turn
    from tradex_agent.store import AgentStore

    assert MCP_ONLY_TOOL_NAMES == {"rule_set_save", "rule_set_validate"}
    names = {s["name"] for s in CHAT_TOOL_SPECS}
    assert not names & MCP_ONLY_TOOL_NAMES
    assert {"brain_list_runs", "brain_get_run", "rule_set_list", "rule_set_get"} <= names

    store = AgentStore(tmp_path / "agent.db")
    sid = store.create_session("t")
    model = scripted([ToolCall("rule_set_save", dict(_SAVE)),
                      ToolCall("rule_set_validate", {"name": "tcs-trend-v1", **_WINDOW})], "ok")
    events: list = []
    run_turn(store=store, session_id=sid, user_text="save it", model=model, emit=events.append)
    assert not {s["name"] for s in model.tools_seen[0]} & MCP_ONLY_TOOL_NAMES
    finished = [e for e in events if e.kind == "tool.finished"]
    assert [e.status for e in finished] == ["error", "error"]
    assert all("not allowed" in e.error for e in finished)
    assert not (runtime / "brain").exists()  # nothing saved, no report stored
    # ...while the stdio path still lists and runs both.
    assert call("rule_set_save", **_SAVE)[0] is False
