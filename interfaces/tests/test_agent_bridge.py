"""Tests for the hybrid stdio-to-HTTP MCP bridge in tradex_interfaces.agent_bridge."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any

import httpx
from tradex_agent.schemas import ALLOWED_TOOL_NAMES
from tradex_interfaces.agent_bridge import (
    BACKEND_TOOLS,
    LOCAL_TOOLS,
    resolve_api_url,
    serve_bridged,
)


def test_local_and_backend_tools_partition_allowlist() -> None:
    assert LOCAL_TOOLS | BACKEND_TOOLS == frozenset(ALLOWED_TOOL_NAMES)
    assert LOCAL_TOOLS & BACKEND_TOOLS == frozenset()
    assert len(LOCAL_TOOLS) == 11
    assert len(BACKEND_TOOLS) == 18


def test_bridge_runs_datalake_tool_locally_without_backend(monkeypatch) -> None:
    fake_lake = SimpleNamespace(
        _cached_lake_call=lambda key, fn: fn(),
        _run_query=lambda sql, limit, symbols=(), months=(): {
            "ok": True,
            "columns": ["symbol", "n"],
            "rows": [["RELIANCE", 5]],
            "row_count": 1,
            "truncated": False,
        },
    )
    monkeypatch.setattr("tradex_agent.tools._lake", lambda: fake_lake)

    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_strategies", "arguments": {}},
            }
        )
        + "\n"
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "query_datalake_sql",
                    "arguments": {"sql": "SELECT symbol, count(*) AS n FROM ohlcv GROUP BY 1"},
                },
            }
        )
        + "\n"
    )
    stdout = io.StringIO()

    serve_bridged(stdin, stdout, api_url=None)

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(responses) == 2

    strat_resp, sql_resp = responses
    assert strat_resp["id"] == 1
    assert strat_resp["result"].get("isError") is not True
    assert isinstance(json.loads(strat_resp["result"]["content"][0]["text"]), list)

    assert sql_resp["id"] == 2
    assert sql_resp["result"].get("isError") is not True
    sql_payload = json.loads(sql_resp["result"]["content"][0]["text"])
    assert sql_payload["ok"] is True
    assert sql_payload["rows"] == [["RELIANCE", 5]]


def test_bridge_proxies_broker_tool_to_fastapi_mcp() -> None:
    captured: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured.append((request.method, str(request.url), payload))
        tool_name = payload["params"]["name"]
        if tool_name == "get_quote":
            result_data = {"instrument": "NSE:RELIANCE", "ltp": 1285.5, "broker": "fake-dhan"}
        else:
            result_data = {
                "instrument": "NSE:RELIANCE",
                "levels": 5,
                "bids": [{"price": 1285.0, "qty": 10}],
                "asks": [{"price": 1286.0, "qty": 12}],
                "broker": "fake-dhan",
            }
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": json.dumps(result_data)}]},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "get_quote", "arguments": {"symbol": "RELIANCE"}},
            }
        )
        + "\n"
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "get_market_depth",
                    "arguments": {"symbol": "RELIANCE", "levels": 5},
                },
            }
        )
        + "\n"
    )
    stdout = io.StringIO()

    with client:
        serve_bridged(stdin, stdout, api_url="http://127.0.0.1:8000", client=client)

    assert len(captured) == 2
    assert captured[0][0] == "POST"
    assert captured[0][1] == "http://127.0.0.1:8000/api/mcp"
    assert captured[0][2]["params"]["name"] == "get_quote"
    assert captured[1][0] == "POST"
    assert captured[1][1] == "http://127.0.0.1:8000/api/mcp"
    assert captured[1][2]["params"]["name"] == "get_market_depth"

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [10, 11]
    assert json.loads(responses[0]["result"]["content"][0]["text"])["ltp"] == 1285.5
    assert json.loads(responses[1]["result"]["content"][0]["text"])["levels"] == 5


def test_bridge_returns_actionable_error_when_backend_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {"name": "get_quote", "arguments": {"symbol": "RELIANCE"}},
            }
        )
        + "\n"
    )
    stdout = io.StringIO()

    with client:
        serve_bridged(stdin, stdout, api_url="http://127.0.0.1:8000", client=client)

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(responses) == 1
    result = responses[0]["result"]
    assert result["isError"] is True
    msg = result["content"][0]["text"]
    assert "http://127.0.0.1:8000" in msg
    assert "./scripts/dev_stack.sh start" in msg


def test_bridge_handles_notifications_and_non_object_json_lines() -> None:
    stdin = io.StringIO(
        "[]\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 30, "method": "ping"})
        + "\n"
    )
    stdout = io.StringIO()

    serve_bridged(stdin, stdout, api_url=None)

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(responses) == 2
    assert responses[0]["error"]["code"] == -32600
    assert responses[1] == {"jsonrpc": "2.0", "id": 30, "result": {}}


def test_resolve_api_url_precedence() -> None:
    assert resolve_api_url(["--offline"], env={"TRADEX_API_URL": "http://127.0.0.1:9000"}) is None
    assert resolve_api_url(["--offline", "--api-url", "http://127.0.0.1:9000"], env={}) is None
    assert resolve_api_url(["--api-url", "http://127.0.0.1:9000"], env={}) == "http://127.0.0.1:9000"
    assert resolve_api_url([], env={"TRADEX_API_URL": ""}) is None
    assert resolve_api_url([], env={"TRADEX_API_URL": "http://127.0.0.1:8010"}) == (
        "http://127.0.0.1:8010"
    )
    assert resolve_api_url([], env={}) == "http://127.0.0.1:8000"


def test_bridge_denies_order_capable_tools_locally_without_http() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("order-capable tool must never reach HTTP backend")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 40,
                "method": "tools/call",
                "params": {"name": "place_order", "arguments": {}},
            }
        )
        + "\n"
    )
    stdout = io.StringIO()

    with client:
        serve_bridged(stdin, stdout, api_url="http://127.0.0.1:8000", client=client)

    responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(responses) == 1
    assert responses[0]["result"]["isError"] is True
