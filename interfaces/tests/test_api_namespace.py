"""The ``/api/`` namespace (one-API-surface plan, Phases 3 and 5)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_interfaces.fastapi_app import create_app

_ROOT_PROBES = {"/health/live", "/health/ready", "/metrics"}


def _paper_app():  # noqa: ANN202
    broker = PaperBroker()
    stamp = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    broker.reference_price = lambda inst: (
        (Decimal("1281.9"), stamp) if inst.symbol == "RELIANCE" else None
    )
    return create_app(session=SimpleNamespace(broker=broker, broker_id="paper"))


def test_every_route_is_under_api_except_the_probes() -> None:
    paths = create_app().openapi()["paths"]
    assert {p for p in paths if not p.startswith("/api/")} == _ROOT_PROBES
    assert not [p for p, ops in paths.items() if any(op.get("deprecated") for op in ops.values())]


def test_old_paths_are_gone() -> None:
    client = TestClient(_paper_app())
    assert client.get("/api/safety").status_code == 200
    for gone in (
        "/safety", "/orders", "/day-state", "/v1/news", "/api/charts/indicators",
        "/health", "/positions", "/holdings", "/account", "/quotes/NSE:RELIANCE",
        "/history/NSE:RELIANCE", "/v1/health", "/v1/brokers", "/extensions",
        "/api/charts/history/NSE:RELIANCE", "/api/charts/symbols",
        "/api/charts/account", "/api/charts/book", "/api/charts/safety",
    ):
        assert client.get(gone, headers={"Accept": "application/json"}).status_code == 404, gone
    assert client.post("/api/lake/candles", json={}).status_code in (404, 405)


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
        "account": None, "positions": [], "mode": None,
    }


def test_system_status_names_the_brokers_and_who_is_asked_first() -> None:
    body = TestClient(_paper_app()).get("/api/system/status").json()
    assert body["ready"] is True
    assert [row["name"] for row in body["brokers"]][0] == "paper"
    assert set(body["primaries"]) == {"live", "quotes", "history", "depth", "chain"}
    assert set(body) == {"status", "ready", "brokers", "primaries", "capabilities", "feed"}


def test_the_stream_answers_only_at_its_api_path() -> None:
    ws_paths = {
        route.path for route in _paper_app().router.routes
        if type(route).__name__ == "APIWebSocketRoute"
    }
    assert ws_paths == {"/api/stream"}
