"""Tests for the FastAPI application."""

from unittest.mock import MagicMock, patch

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import (  # noqa: E402
    AccountResponse,
    ErrorResponse,
    HealthResponse,
    OrderResponse,
    PositionResponse,
    create_app,
    start_fastapi_server,
)
from trading.tests.risk_support import app_config, publish_fresh_quote  # noqa: E402

# ---------------------------------------------------------------------------
# Health endpoints
# ---------------------------------------------------------------------------

def _lake_frame(candles):
    """The rows ``ParquetStorage.read`` would return for *candles*."""
    import pandas as pd
    from tradex_market_data.parquet_storage import _BASE_COLUMNS

    rows = [
        {
            "symbol": c.instrument.symbol,
            "exchange": "NSE",
            "kind": "equity",
            "timeframe": "1m",
            "timestamp": c.timestamp,
            "open": float(c.ohlc.open.value),
            "high": float(c.ohlc.high.value),
            "low": float(c.ohlc.low.value),
            "close": float(c.ohlc.close.value),
            "volume": int(c.volume.value),
        }
        for c in candles
    ]
    return pd.DataFrame(rows, columns=_BASE_COLUMNS)


def test_health():
    app = create_app()
    client = TestClient(app)
    r = client.get("/health/live")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "check": "live"}


def test_health_live():
    app = create_app()
    client = TestClient(app)
    r = client.get("/health/live")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["check"] == "live"


def test_health_ready():
    app = create_app()
    client = TestClient(app)
    r = client.get("/health/ready")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["check"] == "ready"


# ---------------------------------------------------------------------------
# Positions
# ---------------------------------------------------------------------------

def test_positions_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/portfolio")
    assert r.status_code == 200
    assert r.json() == {"account": None, "positions": [], "mode": None}




# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------

def test_list_orders_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/orders")
    assert r.status_code == 200
    assert r.json() == []


def test_list_orders_pagination_params():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/orders?status=open&limit=10&offset=5")
    assert r.status_code == 200
    assert r.json() == []


def test_get_order_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/orders/abc123")
    assert r.status_code == 404


def test_place_order_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "no-session-post"},
    )
    assert r.status_code == 503


def test_modify_order_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.put(
        "/api/orders/abc123",
        json={"quantity": 10},
        headers={"Idempotency-Key": "no-session-modify"},
    )
    assert r.status_code == 400


def test_modify_order_end_to_end_paper_session(tmp_path):
    """PUT /orders/{id} on a live paper session: resolves the instrument,
    routes through the engine spine, and projects the change into the OMS."""
    from decimal import Decimal

    from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
    from tradex_domain.execution import Order
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import OrderId, Price, Quantity
    from tradex_runtime.session_impl import TradingSession

    # Use a temporary runtime directory to avoid idempotency DB persistence
    # across test runs.
    session = TradingSession.paper(config=app_config(runtime_dir=str(tmp_path)))
    try:
        # Register RELIANCE in the paper universe and seed an open order.
        reliance = Equity.of("NSE", "RELIANCE")
        session.broker.set_quote(reliance, ltp=Price(value=Decimal("2500")))
        publish_fresh_quote(session, reliance, "2500")
        oid = OrderId(value="e2e-1")
        session.engine.cache.update_order(
            Order(
                order_id=oid,
                instrument=reliance,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Quantity(value=Decimal("10")),
                price=Price(value=Decimal("2500.00")),
                time_in_force=TimeInForce.DAY,
                status=OrderStatus.ACK,
            )
        )

        client = TestClient(create_app(session=session))
        r = client.put(
            "/api/orders/e2e-1",
            json={
                "symbol": "RELIANCE",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": 7,
                "price": "2450.00",
            },
            headers={"Idempotency-Key": "modify-e2e-1"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["order_id"] == "e2e-1"
        assert body["status"] == "working"  # ACK maps to chart status; no fake 'modified' literal
        cached = session.engine.cache.get_order("e2e-1")
        assert cached.price.value == Decimal("2450.00")
        assert cached.quantity.value == Decimal("7")
    finally:
        session.stop()


def test_cancel_order_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.delete(
        "/api/orders/abc123",
        headers={"Idempotency-Key": "no-session-cancel"},
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Market data
# ---------------------------------------------------------------------------

def test_get_quote_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/market/quotes/NSE:RELIANCE")
    assert r.status_code == 503


def test_search_instruments_no_session():
    app = create_app()
    client = TestClient(app)
    r = client.get("/api/market/instruments?q=RELIANCE")
    assert r.status_code == 200
    assert r.json() == []


# ---------------------------------------------------------------------------
# Pydantic model serialization
# ---------------------------------------------------------------------------

def test_health_response_model():
    resp = HealthResponse(status="ok")
    data = resp.model_dump(exclude_none=True)
    assert data == {"status": "ok"}


def test_position_response_model():
    resp = PositionResponse(
        instrument="NSE:RELIANCE",
        quantity="100",
        avg_price="2500.00",
        realized_pnl="500.00",
        unrealized_pnl="200.00",
        total_pnl="700.00",
        is_long=True,
        is_short=False,
    )
    data = resp.model_dump()
    assert data["instrument"] == "NSE:RELIANCE"
    assert data["is_long"] is True
    assert data["is_short"] is False


def test_order_response_model():
    resp = OrderResponse(order_id="ord-1", status="accepted", message="test")
    data = resp.model_dump()
    assert data["order_id"] == "ord-1"
    assert data["status"] == "accepted"
    assert data["message"] == "test"


def test_error_response_model():
    from tradex_interfaces.models import ErrorDetail

    resp = ErrorResponse(error=ErrorDetail(code="validation_error", message="something went wrong"))
    assert resp.model_dump() == {
        "error": {"code": "validation_error", "message": "something went wrong"},
    }


def test_account_response_model():
    resp = AccountResponse(balance="10000", margin="5000", equity="15000")
    data = resp.model_dump()
    assert data["balance"] == "10000"
    assert data["margin"] == "5000"
    assert data["equity"] == "15000"


# ---------------------------------------------------------------------------
# API key authentication
# ---------------------------------------------------------------------------

def test_auth_no_key_configured():
    """POST needs no credentials."""
    app = create_app()
    client = TestClient(app)
    r = client.post(
        "/api/orders",
        json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
        headers={"Idempotency-Key": "post-missing-session-auth-test"},
    )
    assert r.status_code == 503






def test_keyless_server_still_serves_everything():
    """No login: nothing answers 401/403."""
    app = create_app()
    client = TestClient(app)
    for path in ("/health/live", "/api/orders", "/api/portfolio", "/api/analytics/strategies"):
        r = client.get(path)
        assert r.status_code not in (401, 403), f"{path} broke on a keyless server: {r.status_code}"






# ---------------------------------------------------------------------------
# OpenAPI
# ---------------------------------------------------------------------------

def test_openapi_docs():
    app = create_app()
    client = TestClient(app)
    r = client.get("/docs")
    assert r.status_code == 200


def test_openapi_json():
    app = create_app()
    client = TestClient(app)
    r = client.get("/openapi.json")
    assert r.status_code == 200
    assert "paths" in r.json()


# ---------------------------------------------------------------------------
# Option / future chains
# ---------------------------------------------------------------------------


def _make_chain_session():
    """Mock session whose registry carries MCX:GOLD and whose market serves chains."""
    from datetime import date
    from decimal import Decimal
    from unittest.mock import MagicMock

    from tradex_domain.instruments import Equity, Future, Option
    from tradex_domain.options import Expiry, OptionChain, OptionPair
    from tradex_domain.value_objects import Price
    from tradex_domain.wire import InstrumentRegistry

    reg = InstrumentRegistry()
    gold = Equity.of("MCX", "GOLD")
    reg.register(gold.instrument_id, {"key": "MCX:GOLD"})
    reg.add_alias("GOLD", gold.instrument_id)

    broker = MagicMock()
    broker.registry = reg
    session = MagicMock()
    session._broker = broker

    ce = Option.of("MCX", "GOLD", date(2026, 10, 30), 120000, "CE")
    pe = Option.of("MCX", "GOLD", date(2026, 10, 30), 120000, "PE")
    chain = OptionChain(
        underlying=Equity.of("MCX", "GOLD"),
        _expiries=(
            Expiry(
                underlying=Equity.of("MCX", "GOLD"),
                expiry_date=date(2026, 10, 30),
                pairs=(
                    OptionPair(call=ce, put=pe, strike=Price(value=Decimal("120000"))),
                ),
            ),
        ),
    )
    session.broker.get_option_chain.return_value = chain
    session.broker.future_chain.return_value = [
        Future.of("MCX", "GOLD", date(2026, 9, 4)),
        Future.of("MCX", "GOLD", date(2026, 10, 30)),
    ]
    session.broker.search.return_value = []
    return session


def test_option_chain_endpoint_resolves_and_serializes():
    """/option-chain resolves EXCHANGE:SYMBOL and returns CE/PE pairs."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/MCX:GOLD")
    assert r.status_code == 200
    data = r.json()
    assert data["underlying"] == "MCX:GOLD"
    assert len(data["expiries"]) == 1
    exp = data["expiries"][0]
    assert exp["expiry"] == "2026-10-30"
    assert len(exp["pairs"]) == 1
    # No reference price on this fixture: no ATM strike is invented.
    assert exp["atm_strike"] is None
    assert exp["pairs"][0]["strike"] == "120000"
    assert "call" in exp["pairs"][0]
    assert "put" in exp["pairs"][0]


def test_option_chain_static_reports_nearest_atm_strike():
    """The static chain carries the server-marked strike nearest the reference price."""
    app = create_app(session=_make_nfo_chain_session())
    client = TestClient(app)

    r = client.get("/api/market/option-chain/NIFTY")
    assert r.status_code == 200
    exp = r.json()["expiries"][0]
    assert exp["reference_price"] == "23200"
    assert exp["atm_strike"] == "23000"


def test_option_chain_endpoint_bare_symbol_uses_registry():
    """A bare symbol resolves through the broker registry alias."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/GOLD")
    assert r.status_code == 200
    assert r.json()["underlying"] == "MCX:GOLD"


def test_option_chain_endpoint_unknown_underlying_404():
    """An unresolvable underlying yields 404, not 500."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/UNKNOWNTHING")
    assert r.status_code == 404


def test_option_chain_endpoint_passes_expiry_filter():
    """The optional expiry query param reaches market.option_chain."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/MCX:GOLD?expiry=2026-10-30")
    assert r.status_code == 200
    session.broker.get_option_chain.assert_called()
    _inst, expiry = session.broker.get_option_chain.call_args.args
    assert expiry == "2026-10-30"


def test_future_chain_endpoint():
    """/future-chain returns the master-derived future contracts, expiry-sorted."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/future-chain/MCX:GOLD")
    assert r.status_code == 200
    data = r.json()
    assert data["underlying"] == "MCX:GOLD"
    expiries = [f["expiry"] for f in data["futures"]]
    assert expiries == ["2026-09-04", "2026-10-30"]


def test_future_chain_endpoint_unknown_underlying_404():
    """An unresolvable underlying yields 404 for futures too."""
    session = _make_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/future-chain/UNKNOWNTHING")
    assert r.status_code == 404


def test_option_chain_live_mcx_keeps_ltp_window_no_batch():
    """MCX live enrichment skips batch quotes and returns per-leg LTP only."""
    from decimal import Decimal

    from tradex_domain.value_objects import Price

    session = _make_chain_session()
    session.broker.ltp.return_value = Price(value=Decimal("120100"))
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/MCX:GOLD?live=true")
    assert r.status_code == 200
    data = r.json()
    assert data["live"] is True
    pair = data["expiries"][0]["pairs"][0]
    # MCX: no OI/volume (no REST batch quotes); only the ATM LTP window.
    assert pair["call_live"] == {"ltp": "120100"}
    assert pair["put_live"] == {"ltp": "120100"}
    # quote_batch must NOT have been attempted for MCX.
    session.broker.quote_batch.assert_not_called()


def _make_nfo_chain_session():
    """NFO NIFTY chain whose quote_batch returns greeks-carrying quotes."""
    from datetime import date
    from decimal import Decimal

    from tradex_domain.instruments import Equity, Option
    from tradex_domain.market import Quote
    from tradex_domain.options import Expiry, OptionChain, OptionPair
    from tradex_domain.value_objects import Price
    from tradex_domain.wire import InstrumentRegistry

    reg = InstrumentRegistry()
    nifty = Equity.of("IDX", "NIFTY")
    reg.register(nifty.instrument_id, {"key": "IDX:NIFTY"})
    reg.add_alias("NIFTY", nifty.instrument_id)

    broker = MagicMock()
    broker.registry = reg
    session = MagicMock()
    session._broker = broker

    strikes = [Decimal("23000"), Decimal("23500")]
    pairs = []
    for strike in strikes:
        ce = Option.of("NFO", "NIFTY", date(2026, 10, 29), strike, "CE")
        pe = Option.of("NFO", "NIFTY", date(2026, 10, 29), strike, "PE")
        pairs.append(OptionPair(call=ce, put=pe, strike=Price(value=strike)))
    chain = OptionChain(
        underlying=nifty,
        _expiries=(
            Expiry(
                underlying=nifty,
                expiry_date=date(2026, 10, 29),
                pairs=tuple(pairs),
                reference_price=Price(value=Decimal("23200")),
            ),
        ),
    )
    session.broker.get_option_chain.return_value = chain
    session.broker.search.return_value = []

    def _quote(instrument, ltp, delta):
        return Quote(
            instrument=instrument,
            ltp=Price(value=Decimal(ltp)),
            metadata={"greeks": {"delta": delta, "gamma": 0.01, "theta": -5.0,
                                  "vega": 8.0, "rho": 0.02}},
        )

    session.broker.quote_batch.return_value = {
        pairs[0].call.instrument_id: _quote(pairs[0].call, "45.5", 0.62),
        pairs[0].put.instrument_id: _quote(pairs[0].put, "38.2", -0.38),
    }
    return session


def test_option_chain_live_nfo_attaches_greeks_and_oi():
    """NFO live enrichment attaches greeks/oi/volume from batch quotes."""
    session = _make_nfo_chain_session()
    app = create_app(session=session)
    client = TestClient(app)

    r = client.get("/api/market/option-chain/NIFTY?live=true")
    assert r.status_code == 200
    data = r.json()
    assert data["live"] is True
    pairs = data["expiries"][0]["pairs"]
    assert data["expiries"][0]["atm_strike"] == "23000"
    # ATM-centred window picks the nearest strike; both legs get live data.
    any_call = any(p.get("call_live") for p in pairs)
    assert any_call
    for p in pairs:
        leg = p.get("call_live") or p.get("put_live")
        if leg is not None:
            assert "greeks" in leg
            assert leg["greeks"]["delta"] in (0.62, -0.38)
            break


def _make_unpriced_chain_session(exchange, symbol, strikes, ltp):
    """The contract-list fallback chain: every strike, no reference price."""
    from datetime import date
    from decimal import Decimal

    from tradex_domain.instruments import Equity, Future, Option
    from tradex_domain.market import Quote
    from tradex_domain.options import Expiry, OptionChain, OptionPair
    from tradex_domain.value_objects import Price
    from tradex_domain.wire import InstrumentRegistry

    underlying = Equity.of(exchange, symbol)
    leg_exchange = "NFO" if exchange == "IDX" else exchange
    expiry = date(2026, 12, 29)
    pairs = tuple(
        OptionPair(
            call=Option.of(leg_exchange, symbol, expiry, strike, "CE"),
            put=Option.of(leg_exchange, symbol, expiry, strike, "PE"),
            strike=Price(value=Decimal(strike)),
        )
        for strike in strikes
    )
    reg = InstrumentRegistry()
    reg.register(underlying.instrument_id, {"key": f"{exchange}:{symbol}"})
    session = MagicMock()
    session._broker = session.broker
    session.broker.registry = reg
    session.broker.get_option_chain.return_value = OptionChain(
        underlying=underlying,
        _expiries=(Expiry(underlying=underlying, expiry_date=expiry, pairs=pairs),),
    )
    session.broker.future_chain.return_value = [
        Future.of(exchange, symbol, date(2027, 2, 5)),
        Future.of(exchange, symbol, date(2027, 4, 5)),
    ]
    session.broker.ltp.side_effect = ltp
    session.broker.quote_batch.side_effect = lambda instruments: {
        inst.instrument_id: Quote(instrument=inst, ltp=Price(value=Decimal("10")))
        for inst in instruments
    }
    return session


def _live_expiry(session, underlying):
    """The first expiry of the live chain, and the strikes that got a live price."""
    client = TestClient(create_app(session=session))
    r = client.get(f"/api/market/option-chain/{underlying}?live=true")
    assert r.status_code == 200
    exp = r.json()["expiries"][0]
    return exp, [int(p["strike"]) for p in exp["pairs"] if p["call_live"] and p["put_live"]]


def test_option_chain_live_centres_on_the_underlying_price_when_the_chain_has_none():
    """The fallback chain has no price of its own; the window must not be the lowest strikes."""
    from decimal import Decimal

    from tradex_domain.value_objects import Price

    session = _make_unpriced_chain_session(
        "IDX", "NIFTY", range(20000, 30050, 50), lambda _inst: Price(value=Decimal("25280.4"))
    )

    exp, priced = _live_expiry(session, "IDX:NIFTY")

    assert priced == list(range(25050, 25600, 50))
    assert exp["reference_price"] == "25280.4"
    assert exp["atm_strike"] == "25300"


def test_option_chain_live_centres_mcx_on_the_nearest_future():
    """A commodity has no price of its own; its nearest future does."""
    from decimal import Decimal

    from tradex_domain.value_objects import Price

    def ltp(inst):
        if str(inst.instrument_id) == "MCX:GOLD":
            raise LookupError("no such instrument")
        near = str(inst.instrument_id) == "MCX:GOLD:20270205:FUT"
        return Price(value=Decimal("140200" if near else "500"))

    session = _make_unpriced_chain_session("MCX", "GOLD", range(100000, 200000, 1000), ltp)

    exp, priced = _live_expiry(session, "MCX:GOLD")

    assert priced == list(range(135000, 146000, 1000))
    assert exp["reference_price"] == "140200"
    assert exp["atm_strike"] == "140000"


@pytest.mark.parametrize("answer", ["zero", "error", "no_future"])
def test_option_chain_live_without_any_price_uses_the_middle_strikes(answer):
    """Brokers report a missing price as 0, which would select the lowest strikes."""
    from decimal import Decimal

    from tradex_domain.errors import BrokerUnavailableError
    from tradex_domain.value_objects import Price

    def ltp(_inst):
        if answer == "error":
            raise BrokerUnavailableError("quotes are down")
        return Price(value=Decimal("0"))

    exchange, symbol = ("MCX", "GOLD") if answer == "no_future" else ("IDX", "NIFTY")
    session = _make_unpriced_chain_session(exchange, symbol, range(20000, 30050, 50), ltp)
    session.broker.future_chain.return_value = []

    exp, priced = _live_expiry(session, f"{exchange}:{symbol}")

    assert priced == list(range(24750, 25300, 50))
    # A guess about where to look is not a price: none is reported.
    assert exp["reference_price"] is None
    assert exp["atm_strike"] is None


# ---------------------------------------------------------------------------
# POST /orders — wired to session.trade.submit()
# ---------------------------------------------------------------------------


def _make_mock_session():
    """Build a minimal mock TradingSession for order tests."""
    from tradex_domain.enums import OrderStatus
    from tradex_domain.execution import OrderReceipt
    from tradex_domain.value_objects import OrderId

    session = MagicMock()
    session.state = "READY"
    receipt = OrderReceipt(
        order_id=OrderId("ORD-001"),
        status=OrderStatus.SUBMITTED,
        message="submitted",
    )
    session.engine.submit.return_value = receipt
    return session


def test_post_order_with_session():
    session = _make_mock_session()
    app = create_app(session=session)
    client = TestClient(app)

    body = {
        "exchange": "NSE",
        "symbol": "RELIANCE",
        "side": "BUY",
        "quantity": 10,
        "order_type": "MARKET",
    }
    r = client.post(
        "/api/orders",
        json=body,
        headers={"Idempotency-Key": "post-session-1"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["order_id"] == "ORD-001"
    assert data["status"] == "pending"
    assert data["message"] == "submitted"
    submitted = session.engine.submit.call_args.args[0]
    assert submitted.correlation_id.value == "post-session-1"
    session.engine.submit.assert_called_once()


def test_post_order_with_instrument_id():
    session = _make_mock_session()
    app = create_app(session=session)
    client = TestClient(app)

    body = {
        "instrument_id": "NSE:RELIANCE",
        "side": "SELL",
        "quantity": 5,
    }
    r = client.post(
        "/api/orders",
        json=body,
        headers={"Idempotency-Key": "post-instrument-1"},
    )
    assert r.status_code == 200
    assert r.json()["order_id"] == "ORD-001"


def test_post_order_not_blocked_by_active_replay_run(monkeypatch):
    """W3D T5: no process-wide guard — a WS replay run does not block orders.

    The old test acquired a ReplayGuard and expected POST /orders to be
    refused with 422 until release. Runs are now scoped per connection, so
    the live/paper session takes orders throughout an active run. (A
    replay-*mode* session is still refused by orders.py's mode check —
    test_replay_order_gate.py pins that.)
    """
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    import tradex_market_data.parquet_storage as parquet_storage
    from tradex_domain.enums import Timeframe

    # Fake lake so the WS replay run below can actually start.
    from tradex_domain.instruments import Equity
    from tradex_domain.market import OHLC, Candle
    from tradex_domain.value_objects import Price, Quantity
    from tradex_runtime.session_impl import TradingSession

    _candles = [
        Candle(
            instrument=Equity.of("NSE", "TEST"),
            timeframe=Timeframe.M1,
            ohlc=OHLC(
                open=Price(Decimal("100")),
                high=Price(Decimal("101")),
                low=Price(Decimal("99")),
                close=Price(Decimal("100")),
            ),
            volume=Quantity(Decimal("10")),
            timestamp=datetime(2026, 1, 5, 9, 15) + timedelta(minutes=i),
        )
        for i in range(5)
    ]

    class _Store:
        def __init__(self, _base_path, **_kwargs):
            pass

        def read(self, *_args, **_kwargs):
            return _lake_frame(_candles)

        def date_range(self, _symbol):
            return (_candles[0].timestamp, _candles[-1].timestamp)

    monkeypatch.setattr(parquet_storage, "ParquetStorage", _Store)

    session = TradingSession.paper(config=_CFG)
    # W1A fail-closed cash/risk pricing needs a cache quote (INT wave-1
    # merge fix; mirrors test_portfolio_live_state).
    session.engine.restore_cash(Decimal("10000000"), re_anchor=True)

    from tradex_domain.market import Quote

    session.engine.cache.update_quote(
        Quote(
            instrument=Equity.of("NSE", "RELIANCE"),
            ltp=Price(value=Decimal("100.25")),
            bid=Price(value=Decimal("100.20")),
            ask=Price(value=Decimal("100.30")),
            timestamp=datetime.now(UTC),
        )
    )
    try:
        client = TestClient(create_app(session=session))
        with client.websocket_connect("/api/stream") as ws:
            ws._receive_timeout = 8
            ws.send_json({
                "type": "replay-start",
                "instrument": "NSE:TEST",
                "interval": "1m",
                "ticks_per_bar": 2,
                "paused": True,
            })
            import time

            deadline = time.monotonic() + 5
            started = None
            while time.monotonic() < deadline:
                msg = ws.receive_json()
                if msg["type"] == "replay-started":
                    started = msg
                    break
                if msg["type"] == "replay-error":
                    break
            assert started is not None, "replay run did not start"

            # During the active run the paper session still takes orders.
            # LIMIT priced at the seeded quote: the composed paper fill
            # source (SimulatedFillSource, W3A ruling) fills from the
            # request price, not the cache quote.
            allowed = client.post(
                "/api/orders",
                json={
                    "exchange": "NSE",
                    "symbol": "RELIANCE",
                    "side": "BUY",
                    "quantity": 1,
                    "order_type": "LIMIT",
                    "price": "100.25",
                },
                headers={
                    "Idempotency-Key": "replay-run-order-1",
                },
            )
            assert allowed.status_code == 200, allowed.text

            ws.send_json({"type": "replay-stop"})
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ws.receive_json()["type"] == "replay-stopped":
                    break
    finally:
        session.stop()


def test_post_order_missing_fields():
    session = _make_mock_session()
    app = create_app(session=session)
    client = TestClient(app)

    body = {"exchange": "NSE", "symbol": "REL"}
    r = client.post(
        "/api/orders",
        json=body,
        headers={"Idempotency-Key": "post-missing-fields"},
    )
    assert r.status_code == 422


def test_post_order_missing_instrument():
    session = _make_mock_session()
    app = create_app(session=session)
    client = TestClient(app)

    body = {"side": "BUY", "quantity": 1}
    r = client.post(
        "/api/orders",
        json=body,
        headers={"Idempotency-Key": "post-missing-instrument"},
    )
    assert r.status_code == 422


def test_post_order_same_key_reaches_engine_with_same_correlation_id():
    session = _make_mock_session()
    client = TestClient(create_app(session=session))
    body = {
        "exchange": "NSE",
        "symbol": "RELIANCE",
        "side": "BUY",
        "quantity": 1,
    }
    headers = {"Idempotency-Key": "same-key"}
    first = client.post("/api/orders", json=body, headers=headers)
    second = client.post("/api/orders", json=body, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 200
    assert session.engine.submit.call_count == 2
    first_request = session.engine.submit.call_args_list[0].args[0]
    second_request = session.engine.submit.call_args_list[1].args[0]
    assert first_request.correlation_id == second_request.correlation_id


def test_post_order_http_retry_is_deduplicated_by_engine(tmp_path):
    """The same HTTP idempotency key produces one paper order and one ID."""
    from tradex_domain.instruments import Equity
    from tradex_runtime.session_impl import TradingSession

    # Use a temporary runtime directory to avoid idempotency DB persistence
    # across test runs.
    session = TradingSession.paper(config=app_config(runtime_dir=str(tmp_path)))
    try:
        publish_fresh_quote(session, Equity.of("NSE", "RELIANCE"), "100")
        client = TestClient(create_app(session=session))
        body = {
            "exchange": "NSE",
            "symbol": "RELIANCE",
            "side": "BUY",
            "quantity": 1,
            "order_type": "LIMIT",
            "price": "100",
        }
        headers = {"Idempotency-Key": "http-retry-1"}
        first = client.post("/api/orders", json=body, headers=headers)
        second = client.post("/api/orders", json=body, headers=headers)
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert first.json()["order_id"] == second.json()["order_id"]
        assert len(session.engine.all_orders()) == 1
    finally:
        session.stop()



def test_websocket_no_session():
    app = create_app(session=None)
    client = TestClient(app)
    with pytest.raises(Exception):
        with client.websocket_connect("/api/stream"):
            pass  # should be rejected


def test_websocket_connect_and_disconnect():
    """WebSocket connects when session is present and cleans up on disconnect."""
    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text("ping")
    # Exiting the context triggers disconnect + disposable cleanup


def test_websocket_forwards_depth():
    """Depth events for subscribed instruments are forwarded over /api/stream."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.instruments import Equity
    from tradex_domain.market import Depth
    from tradex_domain.value_objects import Price, Quantity
    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
            "depth": "30",
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        depth = Depth(
            instrument=Equity.of("NSE", "RELIANCE"),
            bids=((Price(value=Decimal("1319.0")), Quantity(value=Decimal("10"))),),
            asks=((Price(value=Decimal("1319.5")), Quantity(value=Decimal("5"))),),
        )
        bus.publish(depth)
        msg = ws.receive_json()
        assert msg["type"] == "depth"
        assert msg["instrument"] == "NSE:RELIANCE"
        # Engine MarketDepth shape (openalgo-charts src/feed/types.ts:28):
        # object levels, numeric values, ltp required (best-bid fallback).
        assert msg["bids"] == [{"price": 1319.0, "qty": 10.0}]
        assert msg["asks"] == [{"price": 1319.5, "qty": 5.0}]
        assert msg["ltp"] == 1319.0


def test_websocket_depth_gates_non_nse():
    """Depth on a non-NSE exchange acks a loud error and keeps the socket open."""
    import json as _json

    from tradex_reactive.bus import ReactiveBus
    from tradex_runtime.market_feed import MarketFeed

    class _FakeFeedBroker:
        """Minimal broker surface the feed needs (Dhan depth-20 path)."""

        def subscribe_quotes(self, instruments, handler):
            return "q-sub"

        def subscribe_depth(self, instruments, handler):
            return "d-sub"

        def unsubscribe(self, subscription):
            return None

        def set_reconnect_hook(self, cb):
            return None

        @property
        def depth_levels(self):
            return 20

        @property
        def max_stream_instruments(self):
            return 100

    bus = ReactiveBus()
    feed = MarketFeed(broker=_FakeFeedBroker(), bus=bus)
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    session.market_feed = feed

    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["IDX:NIFTY"],
            "depth": "30",
        }))
        ack = ws.receive_json()
        assert ack["type"] == "error"
        # Depth is gated by require_depth_supported, whose message names the
        # venue and the supported set — it is not an NSE-only rule (MCX and
        # BSE now carry depth, covered by the market_feed gate tests).
        assert "not supported" in ack["message"]
        # The socket survives: a valid NSE depth subscribe still works.
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
            "depth": "30",
        }))
        ack2 = ws.receive_json()
        assert ack2["type"] == "subscribed"


def test_websocket_subscribe_acks_and_filters():
    """Subscribe ack carries instruments/depth; unsubscribed instruments are filtered."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price
    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE", "NSE:TCS"],
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        assert ack["instruments"] == ["NSE:RELIANCE", "NSE:TCS"]
        assert ack["depth"] == "off"

        # RELIANCE quote is forwarded; INFY (never subscribed) is filtered.
        bus.publish(Quote(
            instrument=Equity.of("NSE", "RELIANCE"),
            ltp=Price(value=Decimal("1319.2")),
        ))
        bus.publish(Quote(
            instrument=Equity.of("NSE", "INFY"),
            ltp=Price(value=Decimal("1900.0")),
        ))
        msg = ws.receive_json()
        assert msg["type"] == "quote"
        assert msg["instrument"] == "NSE:RELIANCE"
        assert msg["ltp"] == "1319.2"

        ws.send_text(_json.dumps({
            "type": "unsubscribe",
            "instruments": ["NSE:RELIANCE"],
        }))
        ack = ws.receive_json()
        assert ack["type"] == "unsubscribed"
        assert ack["instruments"] == ["NSE:RELIANCE"]

        # After unsubscribe, RELIANCE quotes are no longer forwarded.
        bus.publish(Quote(
            instrument=Equity.of("NSE", "RELIANCE"),
            ltp=Price(value=Decimal("1320.0")),
        ))
        bus.publish(Quote(
            instrument=Equity.of("NSE", "TCS"),
            ltp=Price(value=Decimal("4100.0")),
        ))
        msg = ws.receive_json()
        assert msg["type"] == "quote"
        assert msg["instrument"] == "NSE:TCS"


def test_websocket_subscribe_invalid_instrument_errors():
    """Malformed instrument ids produce an error ack, not a crash."""
    import json as _json

    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NOT-A-VALID-ID"],
        }))
        msg = ws.receive_json()
        assert msg["type"] == "error"

        ws.send_text(_json.dumps({"type": "bogus"}))
        msg = ws.receive_json()
        assert msg["type"] == "error"


# ---------------------------------------------------------------------------
# WebSocket — send-side backpressure (bounded outbound queue, drop-oldest)
# ---------------------------------------------------------------------------


def test_enqueue_drop_oldest_bounds_queue():
    """Overflow drops the oldest queued message; the newest always lands."""
    import asyncio

    from tradex_interfaces.fastapi_app import _enqueue_drop_oldest

    async def _run():
        queue: asyncio.Queue = asyncio.Queue(maxsize=3)
        assert _enqueue_drop_oldest(queue, {"seq": 1}) == 0
        assert _enqueue_drop_oldest(queue, {"seq": 2}) == 0
        assert _enqueue_drop_oldest(queue, {"seq": 3}) == 0
        # Queue full: seq 1 is evicted, seq 4 lands, one drop reported.
        assert _enqueue_drop_oldest(queue, {"seq": 4}) == 1
        items = []
        while not queue.empty():
            items.append(queue.get_nowait())
        assert items == [{"seq": 2}, {"seq": 3}, {"seq": 4}]

    asyncio.run(_run())


def test_enqueue_control_reports_overflow_without_evicting():
    """A full control queue reports overflow and evicts nothing.

    The control queue carries OMS truth (acks, fills). Evicting a queued
    fill to make room for a newer one would leave a client showing an order
    as working after the venue already filled it, so overflow is *reported*
    (``False``) and the caller closes the connection with
    ``WS_CLOSE_CONTROL_OVERFLOW`` to force a fresh resync. Ticks, which are
    freshness-bound and may be dropped, are never touched.
    """
    import asyncio

    from tradex_interfaces.fastapi_app import _enqueue_control

    async def _run():
        control: asyncio.Queue = asyncio.Queue(maxsize=2)
        ticks: asyncio.Queue = asyncio.Queue(maxsize=4)
        for i in range(4):
            ticks.put_nowait({"seq": i, "kind": "tick"})
        # Control has room — accepted, nothing reported.
        assert _enqueue_control(control, {"kind": "ack-1"}) is True
        assert _enqueue_control(control, {"kind": "ack-2"}) is True
        # Control is now full: the overflow is reported and the queued
        # acks are NOT evicted to make space for the fill.
        assert _enqueue_control(control, {"kind": "fill"}) is False
        remaining = []
        while not control.empty():
            remaining.append(control.get_nowait())
        assert remaining == [{"kind": "ack-1"}, {"kind": "ack-2"}]
        ticks_left = []
        while not ticks.empty():
            ticks_left.append(ticks.get_nowait())
        assert ticks_left == [{"seq": 0, "kind": "tick"}, {"seq": 1, "kind": "tick"},
                              {"seq": 2, "kind": "tick"}, {"seq": 3, "kind": "tick"}]

    asyncio.run(_run())


def test_websocket_stats_surfaces_drop_counter():
    """A stats request reports the per-connection drop counter."""
    import json as _json

    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session, outbound_max=2)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({"type": "stats"}))
        msg = ws.receive_json()
        assert msg["type"] == "stats"
        assert msg["dropped"] == 0
        assert "queued_ticks" in msg
        assert "queued_control" in msg
        assert "queued_barrier" in msg
        assert msg["resync_required"] is False
        assert msg["tick_pressure"] == "ok"
        assert msg["control_pressure"] == "ok"


def test_websocket_tiny_outbound_queue_still_forwards_quotes():
    """A 2-slot outbound queue keeps quotes flowing (drop-oldest, no crash)."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.instruments import Equity
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price
    from tradex_reactive.bus import ReactiveBus

    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus

    app = create_app(session=session, outbound_max=2)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        # Flood quotes far past the tiny queue — the writer must keep
        # draining without a crash or stall. Drop-oldest guarantees the
        # NEWEST quote (1309) is always delivered, so wait for it.
        for i in range(10):
            bus.publish(Quote(
                instrument=Equity.of("NSE", "RELIANCE"),
                ltp=Price(value=Decimal(f"{1300 + i}.0")),
            ))
        seen = []
        deadline = 0
        while deadline < 50:
            msg = ws.receive_json()
            seen.append(msg)
            deadline += 1
            if msg.get("type") == "quote" and msg.get("ltp") == "1309.0":
                break
        assert any(m["type"] == "quote" for m in seen)  # quotes flowed
        assert seen[-1]["type"] == "quote" and seen[-1]["ltp"] == "1309.0"


# ---------------------------------------------------------------------------
# WebSocket — live feed capabilities, cap enforcement, snapshot
# ---------------------------------------------------------------------------


def _make_feed_session(broker, bus=None, capabilities=None):
    """Build a live-mode TradingSession carrying a real MarketFeed."""
    from tradex_domain import BrokerId
    from tradex_execution.engine import ExecutionEngine
    from tradex_execution.fill_sources import PaperFillSource
    from tradex_execution.trading_cache import TradingCache
    from tradex_reactive.bus import ReactiveBus
    from tradex_runtime.market_feed import MarketFeed
    from tradex_runtime.session_impl import TradingSession

    _bus = bus if bus is not None else ReactiveBus()
    session = TradingSession(
        broker=broker,
        bus=_bus,
        engine=ExecutionEngine(bus=_bus, fill_source=PaperFillSource()),
        cache=TradingCache(),
        broker_id=BrokerId.PAPER,
        mode="live",
    )
    session.start()  # READY — enables MarketService
    session._market_feed = MarketFeed(broker=broker, bus=_bus, capabilities=capabilities)
    return session


def test_websocket_subscribe_acks_feed_capabilities():
    """Subscribe ack advertises the broker's streaming capabilities."""
    import json as _json
    from decimal import Decimal

    from tradex_brokers.common.capabilities import dhan_capabilities
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    class _CapBroker:
        capabilities = dhan_capabilities()

        def get_quote(self, instrument):
            return Quote(instrument=instrument, ltp=Price(value=Decimal("1")))

        def subscribe_quotes(self, instruments, handler):
            return "q"

        def subscribe_depth(self, instruments, handler):
            return "d"

        def unsubscribe(self, sub):
            pass

        def set_reconnect_hook(self, cb):
            pass

    broker = _CapBroker()
    session = _make_feed_session(broker, capabilities=dhan_capabilities())
    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        assert ack["feed"]["depth_levels"] == 20
        assert ack["feed"]["max_stream_instruments"] == 1000
        assert ack["feed"]["dropped"] == 0  # drop counter surfaced in the ack


def test_websocket_subscribe_without_broker_stream_acks_not_live():
    """A broker with no tick stream (paper): the subscribe is accepted, the
    ack says ``live`` false, and the snapshot still carries its last price."""
    import json as _json
    from decimal import Decimal

    from tradex_brokers.common.capabilities import dhan_capabilities
    from tradex_brokers.common.streaming import StreamBackendMissing
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    class _NoStreamBroker:
        capabilities = dhan_capabilities()

        def get_quote(self, instrument):
            return Quote(instrument=instrument, ltp=Price(value=Decimal("7")))

        def subscribe_quotes(self, instruments, handler):
            raise StreamBackendMissing("stream backend not bound")

        def unsubscribe(self, sub):
            pass

        def set_reconnect_hook(self, cb):
            pass

    session = _make_feed_session(_NoStreamBroker(), capabilities=dhan_capabilities())
    client = TestClient(create_app(session=session))

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
            "snapshot": True,
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        assert ack["feed"]["live"] is False
        quote = ws.receive_json()
        assert quote["type"] == "quote"
        assert Decimal(str(quote["ltp"])) == Decimal("7")


def test_websocket_subscribe_over_cap_errors_loudly():
    """Subscribing beyond the broker cap yields an error ack, not a silent drop."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.capabilities import BrokerCapabilities
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    class _CapBroker:
        capabilities = BrokerCapabilities(max_stream_instruments=1)

        def get_quote(self, instrument):
            return Quote(instrument=instrument, ltp=Price(value=Decimal("1")))

        def subscribe_quotes(self, instruments, handler):
            return "q"

        def subscribe_depth(self, instruments, handler):
            return "d"

        def unsubscribe(self, sub):
            pass

        def set_reconnect_hook(self, cb):
            pass

    broker = _CapBroker()
    session = _make_feed_session(
        broker, capabilities=BrokerCapabilities(max_stream_instruments=1)
    )
    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE", "NSE:TCS"],
        }))
        msg = ws.receive_json()
        assert msg["type"] == "error"
        assert "cap exceeded" in msg["message"]
        # Registry refs rolled back — a second subscribe for one instrument works.
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"


def test_websocket_subscribe_snapshot_pushes_current_quote():
    """Opt-in snapshot sends a one-shot REST quote right after the ack."""
    import json as _json
    from decimal import Decimal

    from tradex_brokers.common.capabilities import dhan_capabilities
    from tradex_domain.market import Quote
    from tradex_domain.value_objects import Price

    class _QuoteBroker:
        capabilities = dhan_capabilities()

        def get_quote(self, instrument):
            return Quote(
                instrument=instrument,
                ltp=Price(value=Decimal("1319.20")),
                provider="test",
            )

        def subscribe_quotes(self, instruments, handler):
            return "q"

        def subscribe_depth(self, instruments, handler):
            return "d"

        def unsubscribe(self, sub):
            pass

        def set_reconnect_hook(self, cb):
            pass

    broker = _QuoteBroker()
    session = _make_feed_session(broker, capabilities=dhan_capabilities())
    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({
            "type": "subscribe",
            "instruments": ["NSE:RELIANCE"],
            "snapshot": True,
        }))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed"
        msg = ws.receive_json()
        assert msg["type"] == "quote"
        assert msg["instrument"] == "NSE:RELIANCE"
        assert msg["ltp"] == "1319.20"


# ---------------------------------------------------------------------------
# WebSocket — broker order-stream bridge (subscribe_orders → control queue)
# ---------------------------------------------------------------------------


def _make_order_stream_session(backend=None):
    """Live-mode session wired with a fake broker order-stream backend."""
    from tradex_domain import BrokerId
    from tradex_execution.engine import ExecutionEngine
    from tradex_execution.fill_sources import PaperFillSource
    from tradex_execution.trading_cache import TradingCache
    from tradex_reactive.bus import ReactiveBus
    from tradex_runtime.session_impl import TradingSession

    _bus = ReactiveBus()
    session = TradingSession(
        broker=MagicMock(),
        bus=_bus,
        engine=ExecutionEngine(bus=_bus, fill_source=PaperFillSource()),
        cache=TradingCache(),
        broker_id=BrokerId.PAPER,
        mode="live",
        stream_backend=backend,
    )
    session.start()
    session._market_feed = None
    return session, _bus


def test_websocket_subscribe_orders_forwards_broker_order_events():
    """A broker order event pushed through the backend handler reaches the client
    as a control-priority ``order`` message."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
    from tradex_domain.execution import Order
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import Price, Quantity

    class FakeBackend:
        def __init__(self):
            self.handler = None
            self.unsubscribed = []

        def subscribe_orders(self, handler):
            self.handler = handler
            return "order-1"

        def unsubscribe(self, subscription):
            self.unsubscribed.append(subscription)

    backend = FakeBackend()
    session, _bus = _make_order_stream_session(backend)
    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({"type": "subscribe_orders"}))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed_orders"
        assert backend.handler is not None

        order = Order(
            order_id="ORD-999",
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("10")),
            price=Price(value=Decimal("2500")),
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.ACK,
        )
        backend.handler(order)
        msg = ws.receive_json()
        assert msg["type"] == "order"
        assert msg["order_id"] == "ORD-999"
        assert msg["instrument"] == "NSE:RELIANCE"
        assert msg["status"] == "ACK"
        assert msg["side"] == "BUY"
        assert msg["quantity"] == "10"
        assert msg["price"] == "2500"

        # Unsubscribe cancels the backend handle.
        ws.send_text(_json.dumps({"type": "unsubscribe_orders"}))
        ack = ws.receive_json()
        assert ack["type"] == "unsubscribed_orders"
        assert backend.unsubscribed == ["order-1"]


def test_websocket_subscribe_orders_no_backend_falls_back_to_bus():
    """Without a wired backend, subscribe_orders rides the bus OrderPlaced stream."""
    import json as _json
    from decimal import Decimal

    from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
    from tradex_domain.events import OrderPlaced
    from tradex_domain.execution import Order
    from tradex_domain.instruments import Equity
    from tradex_domain.value_objects import Price, Quantity

    session, _bus = _make_order_stream_session(backend=None)
    app = create_app(session=session)
    client = TestClient(app)

    with client.websocket_connect("/api/stream") as ws:
        ws.send_text(_json.dumps({"type": "subscribe_orders"}))
        ack = ws.receive_json()
        assert ack["type"] == "subscribed_orders"

        order = Order(
            order_id="ORD-777",
            instrument=Equity.of("NSE", "RELIANCE"),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal("5")),
            price=Price(value=Decimal("2500")),
            time_in_force=TimeInForce.DAY,
            status=OrderStatus.ACK,
        )
        _bus.publish(OrderPlaced(order=order))
        msg = ws.receive_json()
        assert msg["type"] == "order"
        assert msg["order_id"] == "ORD-777"


# ---------------------------------------------------------------------------
# /health/ready — true readiness
# ---------------------------------------------------------------------------


def test_health_ready_reports_session_state():
    """A READY session is reported as ready with its state."""
    session = MagicMock()
    session.state = "READY"
    app = create_app(session=session)
    client = TestClient(app)
    r = client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["session_state"] == "READY"


def test_health_ready_503_when_session_not_ready():
    """A session that is not READY fails readiness with 503."""
    session = MagicMock()
    session.state = "NEW"
    app = create_app(session=session)
    client = TestClient(app)
    r = client.get("/health/ready")
    assert r.status_code == 503


# ---------------------------------------------------------------------------
# start_fastapi_server — pre-bind readiness probe, workers/reload
# ---------------------------------------------------------------------------


class TestStartFastapiServer:
    """start_fastapi_server — pre-bind readiness probe + workers/reload."""

    @pytest.fixture(autouse=True)
    def _uvicorn_and_clean_env(self, monkeypatch):
        pytest.importorskip("uvicorn")
        monkeypatch.delenv("TRADEX_SERVE_BROKER", raising=False)
        monkeypatch.delenv("TRADEX_SERVE_MODE", raising=False)
        monkeypatch.delenv("TRADEX_SERVE_HOST", raising=False)

    @staticmethod
    def _ready_session():
        session = MagicMock()
        session.state = "READY"
        session.mode = "paper"
        session.broker_id = "PAPER"
        return session

    def test_rejects_unready_session_before_binding(self):
        """A NEW session fails loudly before uvicorn binds a socket."""
        session = MagicMock()
        session.state = "NEW"
        session.mode = "paper"
        session.broker_id = "PAPER"
        with patch("uvicorn.run") as uvicorn_run:
            with pytest.raises(ValueError, match="not ready"):
                start_fastapi_server(session, port=8081)
        uvicorn_run.assert_not_called()

    def test_ready_session_binds_object_app(self):
        """A READY session serves the object app directly (single process)."""
        session = self._ready_session()
        with patch("uvicorn.run") as uvicorn_run:
            start_fastapi_server(session, port=8081)
        uvicorn_run.assert_called_once()
        app = uvicorn_run.call_args.args[0]
        assert isinstance(app, FastAPI)

    def test_rejects_zero_workers(self):
        session = self._ready_session()
        with patch("uvicorn.run") as uvicorn_run:
            with pytest.raises(ValueError, match="workers must be >= 1"):
                start_fastapi_server(session, workers=0)
        uvicorn_run.assert_not_called()

    def test_workers_uses_importable_factory(self):
        """workers > 1 delegates to serve_app via an import string (spawn-safe)."""
        import os

        session = self._ready_session()
        with patch("uvicorn.run") as uvicorn_run:
            start_fastapi_server(session, workers=2)
        uvicorn_run.assert_called_once()
        app_spec = uvicorn_run.call_args.args[0]
        assert app_spec == "tradex_interfaces.fastapi_app:serve_app"
        assert uvicorn_run.call_args.kwargs["factory"] is True
        assert uvicorn_run.call_args.kwargs["workers"] == 2
        assert os.environ.get("TRADEX_SERVE_BROKER") == "PAPER"

    def test_reload_uses_importable_factory(self):
        """--reload delegates to serve_app so the reloaded process rebuilds a session."""
        session = self._ready_session()
        with patch("uvicorn.run") as uvicorn_run:
            start_fastapi_server(session, reload=True)
        uvicorn_run.assert_called_once()
        assert uvicorn_run.call_args.args[0] == "tradex_interfaces.fastapi_app:serve_app"
        assert uvicorn_run.call_args.kwargs["factory"] is True
        assert uvicorn_run.call_args.kwargs["reload"] is True

# ---------------------------------------------------------------------------
# End-to-end: real paper TradingSession through the served API
# ---------------------------------------------------------------------------


class TestPaperSessionEndToEnd:
    """Boot a real paper TradingSession and serve it — live state via TestClient.

    Unlike the mocked-session tests above, every assertion flows through the
    actual paper execution engine: a submitted order is filled, lands in the
    session's shared OMS cache, and shows up in /orders and /positions. This
    is the smoke that the session wiring (engine cache == session cache) and
    the route read paths agree.
    """

    @pytest.fixture()
    def client(self, tmp_path):
        from tradex_runtime.session_impl import TradingSession

        # Use a temporary runtime directory to avoid idempotency DB persistence
        # across test runs.
        session = TradingSession.paper(config=app_config(runtime_dir=str(tmp_path)))
        # W1A fail-closed pricing needs a cache quote (INT wave-1 merge fix).
        from datetime import UTC, datetime
        from decimal import Decimal

        session.engine.restore_cash(Decimal("10000000"), re_anchor=True)

        from tradex_domain.instruments import Equity
        from tradex_domain.market import Quote
        from tradex_domain.value_objects import Price

        session.engine.cache.update_quote(
            Quote(
                instrument=Equity.of("NSE", "RELIANCE"),
                ltp=Price(value=Decimal("100.25")),
                bid=Price(value=Decimal("100.20")),
                ask=Price(value=Decimal("100.30")),
                timestamp=datetime.now(UTC),
            )
        )
        publish_fresh_quote(session, Equity.of("NSE", "TCS"), "100")
        app = create_app(session=session)
        yield TestClient(app)
        session.stop()

    def test_health_ready_reports_real_readiness(self, client):
        r = client.get("/health/ready")
        assert r.status_code == 200
        assert r.json()["session_state"] == "READY"

    def test_place_order_then_list_and_fetch(self, client):
        # LIMIT at the fixture's seeded quote price, not MARKET: since the
        # W3A paper ruling (4e42bd39) the composed paper fill source is
        # SimulatedFillSource, which fills from the request's own price and
        # ignores the cache quote — a priceless MARKET order is rejected
        # ("without a positive price") even alone, no pollution involved.
        r = client.post(
            "/api/orders",
            json={
                "exchange": "NSE",
                "symbol": "RELIANCE",
                "side": "BUY",
                "quantity": 10,
                "order_type": "LIMIT",
                "price": "100.25",
            },
            headers={"Idempotency-Key": "paper-e2e-place-1"},
        )
        assert r.status_code == 200
        order_id = r.json()["order_id"]
        assert order_id

        # The filled order is visible in the session's order book.
        r = client.get("/api/orders")
        assert r.status_code == 200
        ids = [o["order_id"] for o in r.json()]
        assert order_id in ids

        # And fetchable by id (raw string id from the URL path).
        r = client.get(f"/api/orders/{order_id}")
        assert r.status_code == 200
        assert r.json()["order_id"] == order_id

    def test_filled_limit_order_projects_position(self, client):
        r = client.post(
            "/api/orders",
            json={
                "exchange": "NSE",
                "symbol": "TCS",
                "side": "BUY",
                "quantity": 5,
                "order_type": "LIMIT",
                "price": 100,
            },
            headers={"Idempotency-Key": "paper-e2e-fill-1"},
        )
        assert r.status_code == 200

        r = client.get("/api/portfolio")
        assert r.status_code == 200
        positions = r.json()["positions"]
        matches = [p for p in positions if "TCS" in p["instrument"]]
        assert matches, positions
        pos = matches[0]
        assert pos["quantity"] == 5
        assert pos["avg_price"] == 100

    def test_account_returns_paper_balance(self, client):
        r = client.get("/api/portfolio")
        assert r.status_code == 200
        assert r.json()["account"]["balance"] is not None


    def test_option_chain_is_capability_loud_on_paper(self, client):
        """Paper declares no option-chain support — the API reflects the real
        session capability surface (500 + capability message) rather than
        fabricating chain data."""
        r = client.get("/api/market/option-chain/NSE:RELIANCE")
        assert r.status_code == 500
        assert "supports_option_chain" in r.json()["error"]["message"]


# ---------------------------------------------------------------------------
# start_fastapi_server — live-broker guards and env hygiene
# ---------------------------------------------------------------------------


class TestStartFastapiServerGuards:
    """Live-broker multi-process guard + serve-spec env hygiene."""

    @pytest.fixture(autouse=True)
    def _uvicorn_and_clean_env(self, monkeypatch):
        pytest.importorskip("uvicorn")
        monkeypatch.delenv("TRADEX_SERVE_BROKER", raising=False)
        monkeypatch.delenv("TRADEX_SERVE_MODE", raising=False)
        monkeypatch.delenv("TRADEX_SERVE_HOST", raising=False)

    @staticmethod
    def _ready_session():
        session = MagicMock()
        session.state = "READY"
        session.mode = "paper"
        session.broker_id = "PAPER"
        return session

    def test_rejects_workers_for_live_broker(self):
        """Live brokers must not multi-process: each worker would re-authenticate.

        A key is passed so the test reaches the workers guard — a keyless live
        start is refused earlier by the fail-closed API-key guard instead.
        """
        session = self._ready_session()
        session.mode = "live"
        session.broker_id = "UPSTOX"
        with patch("uvicorn.run") as uvicorn_run:
            with pytest.raises(ValueError, match="live brokers re-authenticate"):
                start_fastapi_server(session, workers=2)
            with pytest.raises(ValueError, match="live brokers re-authenticate"):
                start_fastapi_server(session, reload=True)
        uvicorn_run.assert_not_called()

    def test_object_path_leaves_no_stale_spec(self, monkeypatch):
        """Single-process serve must not leak the serve spec into the env."""
        monkeypatch.setenv("TRADEX_SERVE_BROKER", "STALE")
        session = self._ready_session()
        with patch("uvicorn.run"):
            start_fastapi_server(session, port=8081)
        import os

        assert os.environ.get("TRADEX_SERVE_BROKER") is None
        assert os.environ.get("TRADEX_SERVE_MODE") is None
        assert os.environ.get("TRADEX_SERVE_HOST") is None

    def test_serve_app_factory_builds_ready_paper_session(self, monkeypatch):
        """serve_app() — the code that runs in each spawned worker — builds a
        READY paper session app."""
        from tradex_interfaces.fastapi_app import serve_app

        monkeypatch.setenv("TRADEX_SERVE_BROKER", "PAPER")
        monkeypatch.setenv("TRADEX_SERVE_MODE", "paper")
        monkeypatch.setenv("TRADEX_SERVE_HOST", "127.0.0.1")
        # AC-10: a boot needs a named risk policy, and from_env is the only
        # route that carries one into this factory (used by every spawned
        # worker). Not a risk test: values are huge and the two guards that
        # need a mark service are explicitly opted out.
        monkeypatch.setenv("TRADEX_RISK_MAX_ORDER_VALUE", "1000000")
        monkeypatch.setenv("TRADEX_RISK_MAX_POSITION_VALUE", "1000000")
        monkeypatch.setenv("TRADEX_RISK_MAX_ORDERS_PER_MINUTE", "100")
        monkeypatch.setenv("TRADEX_RISK_MAX_DAILY_LOSS", "1000000")
        monkeypatch.setenv("TRADEX_RISK_MAX_DRAWDOWN_PCT", "0.5")
        app = serve_app()
        assert isinstance(app, FastAPI)
        assert str(app.state.session.state) == "READY"
        # Stop the session this test booted. serve_app now builds a real
        # reconciliation monitor, whose polling thread is named
        # "reconciliation-monitor"; without this the thread outlives the test
        # and test_reconciliation_monitor's own thread-counting assertions see
        # two live threads and fail depending on collection order.
        try:
            app.state.session.stop()
        except Exception:  # pragma: no cover - teardown only
            pass


#: AC-10: the SDK session factories need a named risk policy like any
#: other paper/live boot. Not a risk test: real, huge value caps and an
#: explicit UNBOUNDED on the P&L guards.
_CFG = app_config()


def test_booted_session_shares_one_market_graph_with_the_app(tmp_path) -> None:
    """Boot builds the router/directory/history once; the app reuses them."""
    from tradex_runtime.session_impl import TradingSession

    session = TradingSession.paper(config=app_config(runtime_dir=str(tmp_path)))
    try:
        graph = session.market_graph
        assert graph is not None
        app = create_app(session=session)
        assert app.state.router is graph.router
        assert app.state.directory is graph.directory
        assert app.state.runtimes is graph.runtimes
        assert "paper" in graph.config.brokers
        from tradex_interfaces.routes import market_overview

        yahoo = graph.runtimes.get("yahoo")
        assert market_overview._yahoo is getattr(yahoo, "broker", None)
    finally:
        session.stop()
