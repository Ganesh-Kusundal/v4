"""W3B T10: compat-router payload parity vs recorded gateway responses.

Recorded from the gateway app (pre-deletion) with the same FakeBroker setup:
quote/brokers/health/metrics payloads matched key-for-key (timestamps and
request counters excluded). History parity is against the recorded wire
dict shape of ``HistoryService._result`` (the gateway route itself now
returns the service-boundary ``HistoryResult`` and is shell-deleted).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from gateway_support import FakeBroker, gateway_config, make_candle, equity, FakeWindowLoader
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.history import HistoryService
from tradex_interfaces.routes._compat_v1 import create_compat_app

RECORDED_QUOTE = {
    "instrument": "NSE:RELIANCE",
    "ltp": 100.0,
    "bid": 100.0,
    "ask": 100.05,
    "volume": 1000.0,
    "oi": 500.0,
    "prev_close": None,
    "ohlc": None,
    "broker": "dhan",
    "source": "rest",
    "stale": False,
}
RECORDED_HISTORY_KEYS = [
    "instrument", "timeframe", "source", "broker", "bars", "coverage", "degraded", "cached",
]


def _app():
    dhan = FakeBroker("dhan")
    return create_compat_app(gateway_config(), {"dhan": BrokerRuntime("dhan", dhan)})


def test_compat_quote_payload_parity() -> None:
    with TestClient(_app()) as client:
        resp = client.get("/v1/quote/NSE:RELIANCE")
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        ts = payload.pop("ts")
        assert isinstance(ts, int) and ts > 0
        assert payload == RECORDED_QUOTE


def test_compat_health_and_brokers_parity() -> None:
    with TestClient(_app()) as client:
        health = client.get("/v1/health").json()
        assert health["status"] == "ok" and health["ready"] is True
        assert health["brokers"][0]["name"] == "dhan"
        assert "feed" in health
        brokers = client.get("/v1/brokers").json()
        assert brokers["brokers"][0]["name"] == "dhan"
        assert brokers["brokers"][0]["available"] is True
        assert brokers["brokers"][0]["health"]["live"]["available"] is True
        assert brokers["primaries"] == {
            "live": "dhan", "quotes": "upstox", "history": "upstox",
            "depth": "dhan", "chain": "dhan",
        }
        metrics = client.get("/metrics")
        assert metrics.status_code == 200
        assert "tradex_gateway_http_requests_total" in metrics.text


def test_compat_history_wire_shape_parity() -> None:
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    loader = FakeWindowLoader((make_candle(equity(), moment),))
    runtimes = {"dhan": BrokerRuntime("dhan", FakeBroker("dhan"))}
    service = HistoryService(
        InstrumentDirectory(runtimes),
        MarketDataRouter(gateway_config(), runtimes),
        window_loader=loader,
    )
    wire = service.history_wire(
        "NSE:RELIANCE", "1m", moment, moment + timedelta(minutes=1)
    )
    assert list(wire) == RECORDED_HISTORY_KEYS
    assert wire["source"] == "datalake"
    assert wire["bars"][0]["t"] == int(moment.timestamp() * 1000)


def test_compat_stream_websocket_ack_and_ping() -> None:
    with TestClient(_app()) as client:
        with client.websocket_connect("/v1/stream") as ws:
            first = ws.receive_json()
            assert first["op"] == "status"
            ws.send_json({"op": "ping"})
            assert ws.receive_json()["op"] == "pong"
            ws.send_json({"op": "status"})
            assert ws.receive_json()["op"] == "status"
