"""Paper prices come from a real reference; errors and origins stay in shape."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from tradex_brokers.paper.adapter import PaperBroker
from tradex_domain import Equity
from tradex_domain.enums import OrderSide, OrderType
from tradex_domain.errors import InstrumentNotFoundError
from tradex_domain.execution import OrderRequest
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.auth.origin import allowed_ui_origins
from tradex_interfaces.fastapi_app import create_app, mount_ui_static
from tradex_interfaces.routes.orders import _paper_priced

_STAMP = datetime(2026, 12, 14, 15, 29, tzinfo=UTC)


def _session() -> SimpleNamespace:
    broker = PaperBroker()
    broker.reference_price = lambda inst: (
        (Decimal("1281.9"), _STAMP) if inst.symbol == "RELIANCE" else None
    )
    return SimpleNamespace(broker=broker)


def _order(symbol: str, kind: OrderType, side: OrderSide, price: str | None) -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", symbol),
        side=side,
        quantity=Quantity(value=Decimal("1")),
        order_type=kind,
        price=Price(value=Decimal(price)) if price else None,
    )


def test_paper_quote_is_the_reference_and_unknown_symbols_have_none() -> None:
    broker = _session().broker
    assert broker.ltp(Equity.of("NSE", "RELIANCE")).value == Decimal("1281.9")
    with pytest.raises(InstrumentNotFoundError):
        broker.get_quote(Equity.of("NSE", "NOPE123"))
    # No reference wired (tests, replays): the seeded-tape default is unchanged.
    assert PaperBroker().ltp(Equity.of("NSE", "NOPE123")).value == Decimal("100")


def test_paper_orders_fill_at_the_reference_or_are_refused() -> None:
    session = _session()
    market = _paper_priced(session, _order("RELIANCE", OrderType.MARKET, OrderSide.BUY, None))
    assert market.price.value == Decimal("1281.9")
    # A marketable limit fills at the market, not at its own (worse) limit.
    crossing = _paper_priced(session, _order("RELIANCE", OrderType.LIMIT, OrderSide.BUY, "1300"))
    assert crossing.price.value == Decimal("1281.9")
    with pytest.raises(ValueError, match="below the last price"):
        _paper_priced(session, _order("RELIANCE", OrderType.LIMIT, OrderSide.BUY, "50"))
    with pytest.raises(ValueError, match="above the last price"):
        _paper_priced(session, _order("RELIANCE", OrderType.LIMIT, OrderSide.SELL, "5000"))
    with pytest.raises(ValueError, match="no stored price"):
        _paper_priced(session, _order("NOPE123", OrderType.MARKET, OrderSide.BUY, None))


def test_both_loopback_names_of_the_ui_are_allowed() -> None:
    state = SimpleNamespace(ui_origin="http://127.0.0.1:3090")
    assert allowed_ui_origins(state) == ["http://127.0.0.1:3090", "http://localhost:3090"]
    remote = SimpleNamespace(ui_origin="https://desk.example.com")
    assert allowed_ui_origins(remote) == ["https://desk.example.com"]


def test_a_crash_and_a_bad_window_answer_in_the_error_envelope() -> None:
    app = create_app()

    @app.get("/api/boom")
    async def _boom() -> None:
        raise RuntimeError("secret detail")

    # Ahead of the built-UI catch-all, which create_app registers last.
    app.router.routes.insert(0, app.router.routes.pop())

    client = TestClient(app, raise_server_exceptions=False)
    crash = client.get("/api/boom")
    assert crash.status_code == 500
    assert crash.json()["error"]["code"] == "internal"
    assert crash.json()["error"]["correlation_id"]
    assert "secret detail" not in crash.text
    millis = client.get("/api/charts/history/NSE:RELIANCE?from=9999999999999")
    assert millis.status_code == 422, millis.text


def test_validation_errors_do_not_leak_server_source_paths() -> None:
    app = create_app()
    client = TestClient(app)
    response = client.post(
        "/orders",
        json={"symbol": 123, "exchange": "NSE", "side": "NOT_A_SIDE", "quantity": "bad"},
        headers={"X-Idempotency-Key": "validation-leak-check"},
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["correlation_id"]
    assert error["message"]
    assert 'File "' not in error["message"]
    assert ".py" not in error["message"]
    assert "place_order" not in error["message"]


def test_the_built_ui_page_is_for_navigations_only(tmp_path) -> None:
    (tmp_path / "index.html").write_text("<html></html>")
    app = create_app()
    assert mount_ui_static(app, tmp_path)
    client = TestClient(app)
    page = client.get("/portfolio", headers={"Accept": "text/html"})
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-cache"
    direct = client.get("/index.html", headers={"Accept": "text/html"})
    assert direct.status_code == 200
    assert direct.headers["cache-control"] == "no-cache"
    assert client.get("/sessions", headers={"Accept": "application/json"}).status_code == 404
