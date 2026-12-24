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
    resp = TestClient(app).post("/api/desk/proposals/p1/confirm")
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
    first = client.get("/api/market/quotes/NSE:RELIANCE")
    assert first.status_code == 200
    body = first.json()
    assert body["ltp"] == 1281.9
    assert body["instrument"] == "NSE:RELIANCE"
    assert body["ts"] == int(stamp.timestamp() * 1000)
    assert client.get("/api/market/quotes/NSE:RELIANCE").json()["ltp"] == 1281.9
    assert calls == ["RELIANCE"]  # second read came from the 1 s cache
    assert client.get("/api/market/quotes/NSE:NOPE123").status_code == 404



def test_serve_flags_split_data_from_orders() -> None:
    import pytest
    from tradex_interfaces.cli import _serve_split

    def ns(**kw):
        return SimpleNamespace(**{"broker": "PAPER", "data": None, "orders": None, **kw})

    assert _serve_split(ns()) == ("PAPER", None)
    assert _serve_split(ns(broker="DHAN")) == ("DHAN", None)
    assert _serve_split(ns(data="dhan")) == ("PAPER", "dhan")
    assert _serve_split(ns(data="upstox", orders="paper")) == ("PAPER", "upstox")
    assert _serve_split(ns(data="dhan", orders="live")) == ("DHAN", None)
    assert _serve_split(ns(data="none", orders="paper")) == ("PAPER", None)
    assert _serve_split(ns(data="auto")) == ("PAPER", "auto")
    for bad in (
        ns(orders="live"), ns(orders="live", data="auto"),
        ns(broker="DHAN", data="upstox"), ns(data="dhan", workers=2),
    ):
        with pytest.raises(ValueError):
            _serve_split(bad)


def test_paper_with_a_data_broker_reads_data_from_it_and_books_on_paper() -> None:
    """Quotes, the fill reference and the data routes use the data broker; the
    portfolio stays the paper book."""
    from tradex_interfaces.fastapi_app import price_paper_from_lake
    from tradex_interfaces.routes.deps import data_broker
    from tradex_market_data.graph import build_market_graph

    paper, data = PaperBroker(), PaperBroker()
    stamp = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    data.reference_price = lambda inst: (Decimal("1300.5"), stamp)
    session = SimpleNamespace(
        broker=paper, data_broker=data, broker_id="paper",
        market_graph=build_market_graph({"dhan": data}),
    )
    assert data_broker(session) is data
    assert data_broker(SimpleNamespace(broker=paper)) is paper
    app = create_app(session=session)
    assert app.state.quotes.quote("NSE:RELIANCE")["ltp"] == 1300.5
    assert list(app.state.book_runtimes) == ["paper"]
    price_paper_from_lake(session)
    from tradex_domain import Equity

    inst = Equity.of("NSE", "RELIANCE")
    assert paper.reference_price(inst)[0] == Decimal("1300.5")


def test_paper_reference_prefers_the_feeds_last_tick_over_a_venue_call() -> None:
    from tradex_domain import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price
    from tradex_interfaces.fastapi_app import price_paper_from_lake
    from tradex_reactive.bus import ReactiveBus

    paper, data, bus = PaperBroker(), PaperBroker(), ReactiveBus()
    calls: list[str] = []

    def venue(inst):
        calls.append(str(inst.instrument_id))
        return Decimal("1300.5"), datetime(2026, 12, 14, 9, 30, tzinfo=UTC)

    data.reference_price = venue
    price_paper_from_lake(SimpleNamespace(broker=paper, data_broker=data, bus=bus))
    inst = Equity.of("NSE", "RELIANCE")
    bus.publish(Quote(
        instrument=inst, ltp=Price(value=Decimal("1310")),
        timestamp=datetime(2026, 12, 14, 9, 31, tzinfo=UTC),
    ))
    assert paper.reference_price(inst)[0] == Decimal("1310")
    assert calls == []


def test_paper_marks_a_venue_price_with_the_time_it_was_read() -> None:
    """The risk gate asks how old our read is, not when the stock last traded."""
    from tradex_domain import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price
    from tradex_interfaces.fastapi_app import price_paper_from_lake

    paper, data = PaperBroker(), PaperBroker()
    price_paper_from_lake(SimpleNamespace(broker=paper, data_broker=data))
    for symbol, traded in (("RELIANCE", None), ("ITC", datetime(2026, 12, 14, tzinfo=UTC))):
        inst = Equity.of("NSE", symbol)
        data.get_quote = lambda i, t=traded: Quote(
            instrument=i, ltp=Price(value=Decimal("1310")), timestamp=t,
        )
        before = datetime.now(UTC)
        price, stamp = paper.reference_price(inst)
        assert price == Decimal("1310")
        assert before <= stamp <= datetime.now(UTC)
