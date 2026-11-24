"""MCP JSON-RPC stdio server: initialize, tools/list, tools/call, notifications."""

from __future__ import annotations

import io
import json

from tradex_interfaces.agent.server import handle_request, serve
from tradex_interfaces.agent.tools import TOOL_SPECS


def test_initialize_reports_server_info() -> None:
    body = handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    result = body["result"]
    assert result["serverInfo"]["name"] == "tradex-agent"
    assert "protocolVersion" in result


def test_tools_list_advertises_specs() -> None:
    body = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in body["result"]["tools"]}
    assert names == {spec["name"] for spec in TOOL_SPECS}


def test_tools_call_list_strategies() -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_strategies", "arguments": {}},
        }
    )
    result = body["result"]
    assert result["content"][0]["type"] == "text"
    assert isinstance(json.loads(result["content"][0]["text"]), list)


def test_tools_call_unknown_returns_iserror() -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "nope", "arguments": {}},
        }
    )
    assert body["result"].get("isError") is True


def test_unknown_method_is_error() -> None:
    body = handle_request({"jsonrpc": "2.0", "id": 5, "method": "bogus"})
    assert "error" in body


def test_serve_writes_response_for_request_not_notification() -> None:
    stdin = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
    )
    stdout = io.StringIO()
    serve(stdin, stdout)
    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 1  # only the request got a response
    response = json.loads(lines[0])
    assert response["id"] == 1
    assert response["jsonrpc"] == "2.0"
    assert "result" in response


def test_tools_call_rejects_invalid_backtest_args() -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "backtest",
                "arguments": {
                    "strategy": "trend_follower",
                    "symbol": "RELIANCE;DROP",
                    "start": "2026-01-01",
                    "end": "2026-01-05",
                },
            },
        }
    )
    result = body["result"]
    assert result.get("isError") is True
    msg = result["content"][0]["text"].lower()
    assert "symbol" in msg or "invalid" in msg


def test_tools_call_market_history_dispatches(monkeypatch) -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity
    from tradex_market_data.window_loader import MarketSource, MarketWindow

    inst = Equity.of("NSE", "RELIANCE")
    p = Price(Decimal("100"))
    candle = Candle(
        instrument=inst,
        timeframe=Timeframe.D1,
        ohlc=OHLC(open=p, high=p, low=p, close=p),
        volume=Quantity(Decimal("10")),
        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
    )
    window = MarketWindow(
        instrument=inst,
        timeframe=Timeframe.D1,
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 1, 2, tzinfo=UTC),
        candles=(candle,),
        source=MarketSource.DATALAKE,
    )

    class _Loader:
        def load(self, instrument, timeframe, start, end, *, allow_broker=False):
            return window

    monkeypatch.setattr("tradex_interfaces.agent.tools.MarketWindowLoader", lambda: _Loader())

    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 30,
            "method": "tools/call",
            "params": {
                "name": "market_history",
                "arguments": {
                    "symbol": "RELIANCE",
                    "exchange": "NSE",
                    "interval": "1D",
                    "start": "2026-01-01",
                    "end": "2026-01-02",
                },
            },
        }
    )
    result = body["result"]
    assert result.get("isError") is not True
    out = json.loads(result["content"][0]["text"])
    assert out["symbol"] == "RELIANCE"
    assert out["source"] == "datalake"
    assert out["count"] == 1
    assert isinstance(out["bars"], list)


def test_tools_call_rejects_order_capable_name() -> None:
    body = handle_request(
        {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {"name": "place_order", "arguments": {}},
        }
    )
    assert body["result"].get("isError") is True
