"""W4D T2: the tool registry equals the ported inventory, and stays read-only.

The inventory is the Node tool list (`BE/services/toolRegistry.ts`, 19 rows): two
already existed in Python, one is dropped (`read_uploaded_file`), one is dropped
by decision (`sync_datalake_gaps`), and the other fifteen are ported here.
"""

from __future__ import annotations

import pytest
from tradex_interfaces.agent import server, services
from tradex_interfaces.agent.schemas import (
    ALLOWED_TOOL_NAMES,
    TOOL_ARG_MODELS,
    TOOL_SPECS,
    is_order_capable_name,
)

#: The fifteen rows this task ports, by Node tool name.
PORTED = (
    "backtest_intraday_screener",
    "get_fundamentals",
    "get_futures_contracts",
    "get_market_breadth",
    "get_market_news",
    "get_market_overview",
    "get_options_chain",
    "get_portfolio",
    "get_quote",
    "get_system_health",
    "propose_order",
    "query_datalake_sql",
    "run_intraday_screener",
    "screen_universe_momentum",
    "search_instruments",
)


def test_the_registry_is_the_inventory() -> None:
    assert set(PORTED) <= set(ALLOWED_TOOL_NAMES)
    assert set(ALLOWED_TOOL_NAMES) == set(TOOL_ARG_MODELS) == set(server.TOOL_DISPATCH)
    assert {spec["name"] for spec in TOOL_SPECS} == set(ALLOWED_TOOL_NAMES)


def test_no_ported_tool_can_confirm_or_arm_a_trade() -> None:
    assert [name for name in ALLOWED_TOOL_NAMES if is_order_capable_name(name)] == []
    assert not [name for name in ALLOWED_TOOL_NAMES if "confirm" in name or "arm" in name]


def test_a_service_tool_refuses_outside_the_app() -> None:
    """No app, no service graph: the tool says so instead of building a second app."""
    services.install(None)
    body = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_portfolio", "arguments": {}},
        }
    )
    result = body["result"]
    assert result["isError"] is True
    assert "portfolio" in result["content"][0]["text"]


def test_a_service_tool_calls_the_bound_service() -> None:
    class _Quotes:
        def quote(self, instrument_id: str, broker: str | None = None) -> dict:
            return {"instrument_id": instrument_id, "broker": broker or "dhan", "ltp": 101.5}

    services.install(services.AgentServices(quotes=_Quotes()))
    try:
        body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_quote", "arguments": {"symbol": "reliance"}},
            }
        )
    finally:
        services.install(None)
    assert body["result"].get("isError") is None
    assert "NSE:RELIANCE" in body["result"]["content"][0]["text"]


def test_an_index_underlying_falls_back_to_the_index_exchange() -> None:
    """`NIFTY` is `IDX:NIFTY` in the master: `NSE:NIFTY` must not end the call."""
    from tradex_market_data.errors import InstrumentNotFound

    class _Chains:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def option_chain(self, underlying: str, *, expiry=None, live=False) -> dict:
            self.seen.append(underlying)
            if underlying == "NSE:NIFTY":
                raise InstrumentNotFound("unknown instrument")
            return {"underlying": underlying, "strikes": []}

    chains = _Chains()
    services.install(services.AgentServices(chains=chains))
    try:
        body = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_options_chain", "arguments": {"underlying": "NIFTY"}},
            }
        )
    finally:
        services.install(None)
    assert chains.seen == ["NSE:NIFTY", "IDX:NIFTY"]
    assert body["result"].get("isError") is None


@pytest.mark.parametrize("tool", PORTED)
def test_every_ported_tool_rejects_an_unknown_key(tool: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        TOOL_ARG_MODELS[tool].model_validate({"bogus": 1})


def test_top_movers_compares_against_the_previous_session_only(monkeypatch) -> None:
    """Shape and guards of ``get_top_movers``; the SQL itself runs on the real lake service."""
    from tradex_interfaces.agent import tools

    seen: list[str] = []

    class _Lake:
        @staticmethod
        def _run_query(sql: str, limit: int) -> dict:
            seen.append(sql)
            if "max(timestamp) AS DATE" in sql:
                return {"ok": True, "rows": [["2026-12-04"]]}
            return {
                "ok": True,
                "rows": [["CUB", 225.4, 212.45, -5.75, "2026-12-03", 280, "2026-12-04T15:14:00"]],
            }

    monkeypatch.setattr(tools, "_lake", lambda: _Lake)
    out = tools.get_top_movers(date="2026-12-04'; DROP TABLE x", direction="losers", limit=999)
    assert out["day"] == "2026-12-04" and out["direction"] == "losers"
    assert out["symbols_compared"] == 280 and out["prev_day"] == "2026-12-03"
    assert out["rows"] == [
        {"symbol": "CUB", "prev_close": 225.4, "close": 212.45, "pct_change": -5.75}
    ]
    assert "DROP" not in seen[-1] and "ASC" in seen[-1]
    with pytest.raises(ValueError):
        tools.get_top_movers(date="yesterday")
