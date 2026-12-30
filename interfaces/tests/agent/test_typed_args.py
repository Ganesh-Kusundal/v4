"""W4D T1: every agent tool takes a typed argument model; unknown keys never reach a constructor."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from tradex_agent import server
from tradex_agent.schemas import ALLOWED_TOOL_NAMES, TOOL_ARG_MODELS

_BT = {
    "strategy": "trend_follower",
    "symbol": "RELIANCE",
    "start": "2026-01-01",
    "end": "2026-01-10",
}


def test_every_tool_has_a_strict_argument_model() -> None:
    assert set(TOOL_ARG_MODELS) == set(ALLOWED_TOOL_NAMES)
    for model in TOOL_ARG_MODELS.values():
        assert model.model_config["extra"] == "forbid"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("backtest", {**_BT, "bogus": 1}),
        ("market_history", {"symbol": "X", "start": "2026-01-01", "end": "2026-01-02", "bogus": 1}),
        ("data_coverage", {"bogus": 1}),
        ("list_strategies", {"bogus": 1}),
    ],
)
def test_every_tool_rejects_unknown_keys(tool: str, args: dict) -> None:
    with pytest.raises(ValidationError):
        TOOL_ARG_MODELS[tool].model_validate(args)


def test_tool_rejects_unknown_config_key(monkeypatch) -> None:
    """A config key outside BacktestConfig dies before BacktestEngine(**config) is built."""
    import tradex_agent.tools as tools

    def boom(*_a, **_k):
        raise AssertionError("engine built from an unvalidated config")

    monkeypatch.setattr(tools, "build_backtest_engine", boom)
    monkeypatch.setattr(tools, "_load_candles", boom)
    for bad in ({"fee_calculator": None}, {"risk_manager": "x"}, {"nope": 1}):
        body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "backtest", "arguments": {**_BT, "config": bad}},
            }
        )
        assert body["result"]["isError"] is True
        assert "config" in body["result"]["content"][0]["text"]
        assert "engine built" not in body["result"]["content"][0]["text"]


@pytest.mark.parametrize("policy", ["ohlc", "stress"])
def test_backtest_engine_is_realistic_and_strict_by_default(policy: str) -> None:
    from tradex_agent.tools import build_backtest_engine

    kwargs = {} if policy == "ohlc" else {"execution_policy": policy}
    engine = build_backtest_engine(**kwargs)
    assert (engine._execution_policy, engine._strict_brackets) == (policy, True)
