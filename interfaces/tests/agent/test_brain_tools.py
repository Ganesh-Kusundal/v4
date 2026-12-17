"""The brain's MCP tools, called through ``handle_request`` like a client would."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import tradex_agent.brain_validate as brain_validate
from tradex_agent import brain_tools, server
from tradex_agent.brain_cli import _parser
from tradex_agent.schemas import ALLOWED_TOOL_NAMES, TOOL_ARG_MODELS, is_order_capable_name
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
    result = server.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": arguments}}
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
    body = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert set(SIX) <= {t["name"] for t in body["result"]["tools"]}
    assert set(SIX) <= set(ALLOWED_TOOL_NAMES) == set(TOOL_ARG_MODELS)


def test_none_of_the_new_names_is_order_capable():
    assert not [n for n in SIX if is_order_capable_name(n)]


def test_brain_list_runs_on_a_missing_ledger_creates_no_file(runtime):
    assert call("brain_list_runs") == (False, {"runs": []})
    assert call("brain_get_run", run_id="nope")[0] is True
    assert list(runtime.rglob("*")) == []


def test_brain_get_run_returns_the_ledgers_rows(runtime):
    (runtime / "brain").mkdir()
    ledger = BrainLedger(runtime / "brain" / "brain.sqlite")
    run_id = ledger.create_run({"symbols": ["TCS"], "risk": Decimal("0.5")},
                               RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 30}))
    ledger.close()
    assert call("brain_list_runs")[1]["runs"][0]["run_id"] == run_id
    error, run = call("brain_get_run", run_id=run_id)
    assert not error
    assert set(run) == {"run", "versions", "cycles", "proposals", "tried"}
    assert run["run"]["run_id"] == run_id
    assert run["versions"][0]["strategy_id"] == "sma_cross"
    assert run["tried"][0]["status"] == "seed"
    assert call("brain_get_run", run_id="nope")[0] is True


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
