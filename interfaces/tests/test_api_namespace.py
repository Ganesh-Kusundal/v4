"""Phase 3 of the one-API-surface plan: the ``/api/`` namespace."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_interfaces.api_namespace import _KEEP, ALIAS_METRIC, new_path
from tradex_interfaces.fastapi_app import create_app

_ROOT_PROBES = {"/health/live", "/health/ready", "/metrics"}


def _paper_app():  # noqa: ANN202
    broker = PaperBroker()
    stamp = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    broker.reference_price = lambda inst: (
        (Decimal("1281.9"), stamp) if inst.symbol == "RELIANCE" else None
    )
    return create_app(session=SimpleNamespace(broker=broker, broker_id="paper"))


def test_every_live_route_is_under_api_and_every_old_path_is_deprecated() -> None:
    paths = create_app().openapi()["paths"]
    live = {
        path for path, ops in paths.items()
        if not all(op.get("deprecated") for op in ops.values())
    }
    assert {p for p in live if not p.startswith("/api/")} == _ROOT_PROBES
    for path in paths:
        target = new_path(path)
        if target is _KEEP:
            continue
        assert path not in live, f"{path} is in the table but not deprecated"
        if target is not None:
            assert set(paths[target]) == set(paths[path]), f"{target} lacks a method of {path}"
            assert target in live


def test_an_alias_answers_like_its_new_path_and_only_the_alias_is_counted() -> None:
    app = _paper_app()
    client = TestClient(app)
    old, new = client.get("/safety"), client.get("/api/safety")
    assert old.status_code == new.status_code == 200
    assert old.json() == new.json()
    hits = app.state.metrics.counter(ALIAS_METRIC)
    assert hits.value(path="/safety") == 1
    assert hits.value(path="/api/safety") == 0
    assert client.get("/health").status_code == 200  # deprecated with no twin
    assert hits.value(path="/health") == 1


def test_the_new_quote_route_speaks_the_one_wire_convention() -> None:
    client = TestClient(_paper_app())
    body = client.get("/api/market/quotes/NSE:RELIANCE").json()
    assert body["instrument"] == "NSE:RELIANCE"
    assert body["ltp"] == 1281.9  # a number, not a string
    assert body["ts"] == int(datetime(2026, 12, 14, 9, 30, tzinfo=UTC).timestamp() * 1000)
    missing = client.get("/api/market/quotes/NSE:NOPE123")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "instrument_not_found"


def test_portfolio_is_one_read_of_account_and_book_in_numbers() -> None:
    body = TestClient(_paper_app()).get("/api/portfolio").json()
    assert isinstance(body["account"]["balance"], float)
    assert body["account"]["currency"] == "INR"
    assert body["positions"] == []
    assert TestClient(create_app()).get("/api/portfolio").json() == {
        "account": None, "positions": [],
    }


def test_system_status_names_the_brokers_and_who_is_asked_first() -> None:
    body = TestClient(_paper_app()).get("/api/system/status").json()
    assert body["ready"] is True
    assert [row["name"] for row in body["brokers"]][0] == "paper"
    assert set(body["primaries"]) == {"live", "quotes", "history", "depth", "chain"}
    assert set(body) == {"status", "ready", "brokers", "primaries", "capabilities", "feed"}


def test_the_stream_has_its_api_path_and_old_paths_are_counted() -> None:
    import contextlib

    app = _paper_app()
    assert {"/api/stream", "/stream", "/ws/stream"} <= {
        getattr(route, "path", None) for route in app.router.routes
    }
    client = TestClient(app)
    for path in ("/api/stream", "/stream"):
        # This bare session has no bus, so the stream closes at once; the
        # handshake is what is counted.
        with contextlib.suppress(Exception), client.websocket_connect(path) as ws:
            ws.receive_json()
    hits = app.state.metrics.counter(ALIAS_METRIC)
    assert hits.value(path="/stream") == 1
    assert hits.value(path="/api/stream") == 0
