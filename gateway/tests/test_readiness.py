"""Readiness semantics (T38/G10): /v1/health.ready reflects feed state,
not merely broker boot state; tick-age gauges are exported on monitor cycles.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from gateway_support import FakeBroker, gateway_config
from tradex_gateway.app import create_app
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.live import FeedState


def _app():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    app = create_app(
        gateway_config(),
        {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", upstox),
        },
    )
    return app, dhan


def test_readiness_true_at_idle_boot_and_false_in_sustained_halt():
    app, _dhan = _app()
    with TestClient(app) as client:
        # Idle boot: no subscriptions yet — ready (process can serve REST).
        body = client.get("/v1/health").json()
        assert body["ready"] is True

        hub = app.state.hub
        with client.websocket_connect("/v1/stream") as ws:
            assert ws.receive_json()["op"] == "status"
            ws.send_json({"op": "subscribe", "instruments": ["NSE:RELIANCE"], "mode": "quote"})
            ack = None
            for _ in range(10):
                frame = ws.receive_json()
                if frame.get("op") == "ack":
                    ack = frame
                    break
            assert ack is not None and ack["op"] == "ack", ack
            # Sustained halt with subscribers waiting: not ready.
            hub._feed_state = FeedState.HALTED
            body = client.get("/v1/health").json()
            assert body["ready"] is False, body


def test_tick_age_gauge_exported_after_monitor_cycle():
    app, _dhan = _app()
    with TestClient(app) as client:
        hub = app.state.hub
        hub._monitor_cycle()
        metrics = client.get("/metrics").text
    assert "tradex_gateway_live_tick_age_seconds" in metrics
    assert "tradex_gateway_live_halted_seconds" in metrics
