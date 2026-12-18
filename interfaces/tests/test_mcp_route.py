"""Loopback-only POST /api/mcp endpoint tests."""

from __future__ import annotations

import asyncio
import json
import threading
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from tradex_agent import services
from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes import mcp as mcp_route
from tradex_market_data.quotes import DepthService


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


def test_mcp_endpoint_session_wired_paper_broker_wires_depth_quote_and_status(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))
    broker = PaperBroker()
    broker.set_depth(
        Equity.of("NSE", "RELIANCE"),
        [(Price(Decimal("1285.0")), Quantity(Decimal("10")))],
        [(Price(Decimal("1286.0")), Quantity(Decimal("12")))],
    )
    app = create_app(session=SimpleNamespace(broker=broker, broker_id="paper"))

    assert app.state.depth is not None
    assert isinstance(app.state.depth, DepthService)

    with TestClient(app) as client:
        status_resp = client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "get_broker_status", "arguments": {}},
            },
        )
        assert status_resp.status_code == 200
        status_result = status_resp.json()["result"]
        assert "isError" not in status_result
        status_payload = json.loads(status_result["content"][0]["text"])
        assert status_payload["status"] == "ok"
        assert status_payload["ready"] is True
        assert any(row["name"] == "paper" for row in status_payload["brokers"])

        quote_resp = client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {
                    "name": "get_quote",
                    "arguments": {"symbol": "RELIANCE", "exchange": "NSE"},
                },
            },
        )
        assert quote_resp.status_code == 200
        quote_result = quote_resp.json()["result"]
        assert "isError" not in quote_result
        quote_payload = json.loads(quote_result["content"][0]["text"])
        assert quote_payload["instrument"] == "NSE:RELIANCE"
        assert quote_payload["broker"] == "paper"
        assert quote_payload["ltp"] == 1285.0

        depth_resp = client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 32,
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
        assert depth_payload["broker"] == "paper"
        assert depth_payload["source"] == "rest"
        assert depth_payload["bids"] == [[1285.0, 100.0]]
        assert depth_payload["asks"] == [[1286.0, 100.0]]


def test_mcp_endpoint_uninstalls_services_on_worker_thread_even_on_exception(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))
    app = create_app()
    app.state.quotes = SimpleNamespace(quote=lambda *args, **kwargs: {})
    app.state.depth = SimpleNamespace(depth=lambda *args, **kwargs: {})

    real_install = mcp_route.install
    install_events: list[tuple[int, object, object, object]] = []
    worker_tids: list[int] = []

    def spy_install(svc: Any) -> None:
        real_install(svc)
        cur = services.current()
        install_events.append((threading.get_ident(), svc, cur.quotes, cur.depth))

    def exploding_handle_request(payload: dict[str, Any]) -> dict[str, Any]:
        worker_tids.append(threading.get_ident())
        cur = services.current()
        assert cur.quotes is app.state.quotes
        assert cur.depth is app.state.depth
        raise RuntimeError("boom")

    monkeypatch.setattr(mcp_route, "install", spy_install)
    monkeypatch.setattr(mcp_route, "handle_request", exploding_handle_request)

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "get_quote", "arguments": {"symbol": "RELIANCE"}},
            },
        )

    assert resp.status_code == 500
    assert len(worker_tids) == 1
    worker_tid = worker_tids[0]
    assert worker_tid != threading.get_ident()
    assert (worker_tid, None, None, None) in install_events


_SAVE_ARGS = {
    "name": "tcs-trend-v1",
    "rule_set": {"strategy_id": "sma_cross", "params": {"fast": 5, "slow": 30}},
    "symbols": ["TCS"],
    "timeframe": "5m",
}


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("rule_set_save", _SAVE_ARGS),
        ("rule_set_validate", {"name": "tcs-trend-v1", "start": "2026-09-21", "end": "2026-09-25"}),
    ],
)
def test_mcp_endpoint_refuses_the_write_tools_and_writes_nothing(
    tool, arguments, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    client = TestClient(create_app())
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": tool, "arguments": arguments}},
    )
    result = resp.json()["result"]
    assert result["isError"] is True
    assert "not allowed" in result["content"][0]["text"]
    assert not (tmp_path / "brain").exists()  # no rule-set file, no report row
    listed = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tool not in {t["name"] for t in listed.json()["result"]["tools"]}


def test_mcp_endpoint_refuses_a_text_plain_body(monkeypatch, tmp_path) -> None:
    """A cross-site ``fetch`` may send text/plain without a preflight; it must not run."""
    monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
    client = TestClient(create_app())
    resp = client.post(
        "/api/mcp",
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "rule_set_save", "arguments": _SAVE_ARGS}}),
        headers={"Content-Type": "text/plain"},
    )
    assert resp.status_code == 415
    assert not (tmp_path / "brain").exists()  # no rule-set file, no report row
