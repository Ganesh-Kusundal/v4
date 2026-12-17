"""Loopback-only POST /api/mcp endpoint tests."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from tradex_agent import services
from tradex_interfaces.fastapi_app import create_app


def test_mcp_endpoint_initialize_and_tools_list() -> None:
    client = TestClient(create_app())

    init_resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert init_resp.status_code == 200
    init_body = init_resp.json()
    assert init_body["jsonrpc"] == "2.0"
    assert init_body["id"] == 1
    assert init_body["result"]["serverInfo"]["name"] == "tradex-agent"

    list_resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert list_resp.status_code == 200
    list_body = list_resp.json()
    assert list_body["jsonrpc"] == "2.0"
    assert list_body["id"] == 2
    names = {tool["name"] for tool in list_body["result"]["tools"]}
    assert {"get_quote", "get_market_depth", "get_broker_status", "query_datalake_sql"} <= names


def test_mcp_endpoint_dispatches_live_broker_quote_and_depth_from_app_state() -> None:
    app = create_app()
    app.state.quotes = SimpleNamespace(
        quote=lambda iid, broker=None: {
            "instrument": iid,
            "ltp": 1285.5,
            "broker": broker or "fake-dhan",
        }
    )
    app.state.depth = SimpleNamespace(
        depth=lambda iid, levels=5, broker=None: {
            "instrument": iid,
            "levels": levels,
            "bids": [{"price": 1285.0, "qty": 10}],
            "asks": [{"price": 1286.0, "qty": 12}],
            "broker": broker or "fake-dhan",
        }
    )
    client = TestClient(app)

    quote_resp = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "get_quote", "arguments": {"symbol": "RELIANCE", "exchange": "NSE"}},
        },
    )
    assert quote_resp.status_code == 200
    quote_result = quote_resp.json()["result"]
    assert "isError" not in quote_result
    quote_payload = json.loads(quote_result["content"][0]["text"])
    assert quote_payload == {
        "instrument": "NSE:RELIANCE",
        "ltp": 1285.5,
        "broker": "fake-dhan",
    }

    depth_resp = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "get_market_depth",
                "arguments": {"symbol": "RELIANCE", "exchange": "NSE", "levels": 5},
            },
        },
    )
    assert depth_resp.status_code == 200
    depth_result = depth_resp.json()["result"]
    assert "isError" not in depth_result
    depth_payload = json.loads(depth_result["content"][0]["text"])
    assert depth_payload["instrument"] == "NSE:RELIANCE"
    assert depth_payload["levels"] == 5
    assert depth_payload["broker"] == "fake-dhan"
    assert len(depth_payload["bids"]) == 1

    assert services.current().quotes is None
    assert services.current().depth is None


def test_mcp_endpoint_accepts_notification_with_202() -> None:
    client = TestClient(create_app())
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert resp.status_code == 202
    assert resp.content == b""


def test_mcp_endpoint_rejects_non_object_json_with_invalid_request() -> None:
    client = TestClient(create_app())
    resp = client.post("/api/mcp", json=[])
    assert resp.status_code == 400
    body = resp.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] is None
    assert body["error"]["code"] == -32600


def test_mcp_endpoint_rejects_non_loopback_client() -> None:
    from tradex_interfaces.routes.mcp import mcp_rpc

    fake_request = SimpleNamespace(client=SimpleNamespace(host="192.168.1.50"))
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(mcp_rpc(fake_request))  # type: ignore[arg-type]
    assert exc_info.value.status_code == 403


def test_mcp_endpoint_denies_order_capable_tools() -> None:
    client = TestClient(create_app())
    resp = client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "place_order", "arguments": {}},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["result"]["isError"] is True
