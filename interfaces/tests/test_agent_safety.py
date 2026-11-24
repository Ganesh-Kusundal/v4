"""Safety: MCP agent surface must stay read-only and allowlisted."""

from __future__ import annotations

import pytest
from tradex_interfaces.agent.schemas import (
    ALLOWED_TOOL_NAMES,
    is_order_capable_name,
    validate_backtest_args,
)
from tradex_interfaces.agent.server import handle_request
from tradex_interfaces.agent.tools import TOOL_SPECS


@pytest.mark.parametrize(
    "name",
    [
        "place_order",
        "place-order",
        "modify_order",
        "cancel_order",
        "kill_switch",
        "live_toggle",
        "enable_live",
        "order_place",
        "PLACE",
        "cancel",
        "modify",
        "kill",
    ],
)
def test_order_capable_names_are_denied(name: str) -> None:
    assert is_order_capable_name(name) is True


@pytest.mark.parametrize(
    "name", ["backtest", "data_coverage", "list_strategies", "market_history"]
)
def test_read_only_names_are_not_order_capable(name: str) -> None:
    assert is_order_capable_name(name) is False


def test_allowlist_contains_only_read_only_tools() -> None:
    assert set(ALLOWED_TOOL_NAMES) == {spec["name"] for spec in TOOL_SPECS}
    for name in ALLOWED_TOOL_NAMES:
        assert is_order_capable_name(name) is False


def test_tools_list_is_sourced_from_allowlist() -> None:
    body = handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in body["result"]["tools"]}
    assert names == set(ALLOWED_TOOL_NAMES)


@pytest.mark.parametrize(
    "name",
    ["place_order", "cancel_order", "modify_order", "kill_switch", "live_toggle"],
)
def test_tools_call_rejects_order_capable_names(name: str) -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        }
    )
    result = body["result"]
    assert result.get("isError") is True
    text = result["content"][0]["text"].lower()
    assert "not allowed" in text or "unknown" in text or "denied" in text


def test_tools_call_rejects_unknown_tool() -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "totally_unknown_tool", "arguments": {}},
        }
    )
    assert body["result"].get("isError") is True


@pytest.mark.parametrize(
    "bad,field",
    [
        ({"symbol": ""}, "symbol"),
        ({"symbol": "   "}, "symbol"),
        ({"symbol": "RELIANCE;DROP"}, "symbol"),
        ({"exchange": "NOPE"}, "exchange"),
        ({"exchange": ""}, "exchange"),
        ({"interval": "2m"}, "interval"),
        ({"interval": ""}, "interval"),
        ({"start": "not-a-date"}, "start"),
        ({"end": "2026-13-01"}, "end"),
        ({"start": ""}, "start"),
        ({"initial_capital": float("nan")}, "initial_capital"),
        ({"initial_capital": float("inf")}, "initial_capital"),
        ({"initial_capital": float("-inf")}, "initial_capital"),
        ({"initial_capital": True}, "initial_capital"),
        ({"initial_capital": False}, "initial_capital"),
        ({"initial_capital": 0}, "initial_capital"),
        ({"initial_capital": -100}, "initial_capital"),
    ],
)
def test_validate_backtest_args_rejects_invalid_inputs(bad: dict, field: str) -> None:
    base = {
        "strategy": "trend_follower",
        "symbol": "RELIANCE",
        "exchange": "NSE",
        "interval": "1D",
        "start": "2026-01-01",
        "end": "2026-01-10",
    }
    base.update(bad)
    with pytest.raises(ValueError) as exc:
        validate_backtest_args(base)
    assert field in str(exc.value).lower() or "invalid" in str(exc.value).lower()


def test_validate_backtest_args_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError, match="unknown|unexpected|not allowed"):
        validate_backtest_args(
            {
                "strategy": "trend_follower",
                "symbol": "RELIANCE",
                "exchange": "NSE",
                "interval": "1D",
                "start": "2026-01-01",
                "end": "2026-01-10",
                "bogus": 1,
            }
        )
