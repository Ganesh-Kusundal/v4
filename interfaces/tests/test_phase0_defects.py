"""Phase 0 of the one-API-surface plan: defects found by the review."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_application.orders import BrokerCapabilityError
from tradex_brokers.paper.adapter import PaperBroker
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes.desk import create_desk_router
from tradex_interfaces.routes.market_data import _load_history_bars


def _bar(n: int) -> SimpleNamespace:
    p = SimpleNamespace(value=Decimal(n))
    return SimpleNamespace(
        timestamp=n, ohlc=SimpleNamespace(open=p, high=p, low=p, close=p), volume=None
    )


def test_history_limit_keeps_the_newest_bars() -> None:
    session = SimpleNamespace(
        broker=SimpleNamespace(history=lambda inst, tf: [_bar(n) for n in range(1, 6)])
    )
    bars = _load_history_bars(session, "NSE:RELIANCE", "1d", 2)
    assert [b.close for b in bars] == [4.0, 5.0]


def test_desk_confirm_on_a_venue_without_brackets_is_a_client_error() -> None:
    def refuse(_pid: str) -> None:
        raise BrokerCapabilityError("broker does not support super orders")

    app = FastAPI()
    app.include_router(create_desk_router(SimpleNamespace(confirm=refuse)))
    resp = TestClient(app).post("/desk/proposals/p1/confirm")
    assert resp.status_code == 422
    assert "super orders" in resp.text


def test_assistant_quote_service_answers_on_a_paper_session() -> None:
    """The session broker is the only runtime; it must be in the router's order
    even though ``paper`` is not one of the configured gateway brokers."""
    broker = PaperBroker()
    stamp = datetime(2026, 12, 14, 15, 29, tzinfo=UTC)
    broker.reference_price = lambda inst: (Decimal("1281.9"), stamp)
    app = create_app(session=SimpleNamespace(broker=broker, broker_id="paper"))
    quote = app.state.quotes.quote("NSE:RELIANCE")
    assert quote["ltp"] == 1281.9
    assert quote["broker"] == "paper"


def test_quotes_route_uses_the_shared_quote_service() -> None:
    """One quote implementation: the route answers from the same cached
    service the assistant uses, and an unknown symbol is still a 404."""
    broker = PaperBroker()
    stamp = datetime(2026, 12, 14, 15, 29, tzinfo=UTC)
    calls: list[str] = []

    def reference(inst):  # noqa: ANN001, ANN202
        calls.append(inst.symbol)
        return (Decimal("1281.9"), stamp) if inst.symbol == "RELIANCE" else None

    broker.reference_price = reference
    app = create_app(session=SimpleNamespace(broker=broker, broker_id="paper"))
    client = TestClient(app)
    first = client.get("/quotes/NSE:RELIANCE")
    assert first.status_code == 200
    body = first.json()
    assert body["last_price"] == 1281.9
    assert body["instrument_id"] == "NSE:RELIANCE"
    assert body["timestamp"].startswith("2026-12-14T15:29")
    assert client.get("/quotes/NSE:RELIANCE").json()["last_price"] == 1281.9
    assert calls == ["RELIANCE"]  # second read came from the 1 s cache
    assert client.get("/quotes/NSE:NOPE123").status_code == 404

