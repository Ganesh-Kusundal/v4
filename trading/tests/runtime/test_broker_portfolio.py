"""``PortfolioService.portfolio`` — read-only holdings, F&O positions and account per broker.

Wave 4c slimmed the compat router (the former ``GET /v1/portfolio`` route is
deleted); these tests now call the service the route called, plus the kept
``/v1/health|brokers`` routes where the assertion is about those surfaces.
"""

from __future__ import annotations

import json
import logging

# gateway_support moved to market_data/tests in W3B T1 (INT merge fix).
import sys as _sys
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path as _Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

_sys.path.insert(0, str(_Path(__file__).resolve().parents[3] / "market_data" / "tests"))
from gateway_support import (  # noqa: E402
    FakeBroker,
    FakeClock,
    compat_app,
    gateway_config,
    make_quote,
)
from tradex_domain.errors import (
    AuthenticationError,
    BudgetExhaustedError,
    CapabilityNotSupportedError,
    InstrumentNotFoundError,
    RateLimitError,
)
from tradex_domain.execution import Position
from tradex_domain.instruments import Equity, Future, InstrumentMeta, Option
from tradex_domain.value_objects import InstrumentId, Money, Price, Quantity
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import GatewayError
from tradex_market_data.feed.broker_runtime import CAPABILITIES, BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.quotes import QuoteService
from tradex_runtime.broker_portfolio import (
    _UNBENCHABLE,
    PORTFOLIO_CAPABILITY,
    PORTFOLIO_TTL_SECONDS,
    PortfolioService,
)

RELIANCE = "NSE:RELIANCE"


def _equity(symbol: str) -> Equity:
    return Equity.of("NSE", symbol)


def _position(instrument: Any, quantity: str, avg_price: str, mark_price: str | None = None):
    return Position(
        instrument=instrument,
        quantity=Quantity(Decimal(quantity)),
        avg_price=Price(Decimal(avg_price)),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("0")),
        mark_price=None if mark_price is None else Price(Decimal(mark_price)),
    )


class BookBroker(FakeBroker):
    """A FakeBroker with the three portfolio reads a booted session exposes."""

    def __init__(
        self,
        name: str,
        *,
        holdings: list[Any] | None = None,
        positions: list[Any] | None = None,
        funds: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(name)
        self.holdings = holdings or []
        self.positions = positions or []
        self.funds = funds if funds is not None else {"availabelBalance": 1000.0}
        self.reads = 0

    def get_holdings(self) -> list[Any]:
        self.reads += 1
        return list(self.holdings)

    def get_positions(self) -> list[Any]:
        self.reads += 1
        return list(self.positions)

    def fund_limits(self) -> dict[str, Any]:
        self.reads += 1
        return dict(self.funds)


def _offline_yahoo(url: str, headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
    raise AssertionError(f"offline test asked Yahoo for {url}")


def _prices(broker: FakeBroker, values: dict[str, float]) -> list[str]:
    """Answer gateway quotes for the listed ids, recording what was asked for."""
    asked: list[str] = []

    def quote_batch(instruments):
        asked.extend(str(item.instrument_id) for item in instruments)
        return {
            item.instrument_id: make_quote(item, ltp=values[str(item.instrument_id)])
            for item in instruments
            if str(item.instrument_id) in values
        }

    broker.quote_batch = quote_batch
    return asked


def _app(runtimes: dict[str, BrokerRuntime], **overrides):
    return compat_app(
        runtimes,
        config=gateway_config(**overrides),
        yahoo_transport=_offline_yahoo,
    )


class _PortfolioReply:
    """The deleted ``GET /v1/portfolio`` response, as the service returns it now.

    ``status_code``/``json()``/``text`` mirror what the route rendered:
    200 with the service payload, or the ``GatewayError`` status with its
    ``to_envelope()`` body.
    """

    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self._body


def _portfolio_reply(app: Any, broker: str | None = None) -> _PortfolioReply:
    try:
        return _PortfolioReply(200, app.state.portfolio.portfolio(broker=broker))
    except GatewayError as exc:
        return _PortfolioReply(exc.status, exc.to_envelope())


def _payload(dhan: FakeBroker, upstox: FakeBroker, **params):
    app = _app({"dhan": BrokerRuntime("dhan", dhan), "upstox": BrokerRuntime("upstox", upstox)})
    return _portfolio_reply(app, broker=params.get("broker"))


def _entry(body: dict[str, Any], broker: str) -> dict[str, Any]:
    return next(row for row in body["brokers"] if row["broker"] == broker)


def test_payload_shape_numbers_and_broker_order():
    contract = Option.of("NFO", "NIFTY", date(2026, 12, 24), Decimal("24500"), "CE")
    dhan = BookBroker(
        "dhan",
        holdings=[_position(_equity("RELIANCE"), "10", "2412.5", mark_price="2450.0")],
        positions=[_position(contract, "-75", "120.5", mark_price="110.0")],
        funds={
            "availabelBalance": 123456.75,
            "utilizedMargin": 26000.25,
            "collateralAmount": 14000.0,
            "totalBalance": 200000.0,
        },
    )
    upstox = BookBroker(
        "upstox",
        funds={"equity": {"available_balance": 5000.0, "used_margin": 0.0}},
    )
    response = _payload(dhan, upstox)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["broker"] for row in body["brokers"]] == ["dhan", "upstox"]
    assert body["ts"] > 1_700_000_000_000  # epoch milliseconds
    assert _entry(body, "upstox") == {
        "broker": "upstox",
        "currency": "INR",
        "account": {"balance": 5000.0, "margin": 0.0, "equity": 5000.0},
        "holdings": [],
        "positions": [],
    }
    assert _entry(body, "dhan") == {
        "broker": "dhan",
        "currency": "INR",
        "account": {"balance": 123456.75, "margin": 26000.25, "equity": 137456.75},
        "holdings": [
            {
                "instrument": RELIANCE,
                "symbol": "RELIANCE",
                "name": None,
                "quantity": 10,
                "avg_price": 2412.5,
                "ltp": 2450.0,
                "market_value": 24500.0,
                "unrealized_pnl": 375.0,
                "pnl_pct": 1.55,
                "priced": True,
            }
        ],
        "positions": [
            {
                "instrument": str(contract.instrument_id),
                "symbol": "NIFTY",
                "name": "NIFTY 24500 CE 24DEC2026",
                "quantity": -75,
                "avg_price": 120.5,
                "ltp": 110.0,
                "market_value": -8250.0,
                "unrealized_pnl": 787.5,
                "pnl_pct": 8.71,
                "priced": True,
            }
        ],
    }


def test_equity_balance_is_the_reported_margin_when_the_broker_gives_one():
    upstox = BookBroker(
        "upstox",
        funds={
            "equity": {
                "available_balance": 10000.0,
                "used_margin": 250.0,
                "collateral_addition": 4000.0,
                "available_margin": 14000.0,
            }
        },
    )
    account = _entry(_payload(BookBroker("dhan"), upstox).json(), "upstox")["account"]
    assert account == {"balance": 10000.0, "margin": 250.0, "equity": 14000.0}


def test_rows_the_broker_did_not_mark_take_a_gateway_quote():
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    asked = _prices(dhan, {RELIANCE: 2450.0})  # a broker's own rows ask that broker first
    row = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")["holdings"][0]
    assert asked == [RELIANCE]
    assert (row["ltp"], row["market_value"], row["unrealized_pnl"], row["priced"]) == (
        2450.0,
        24500.0,
        375.0,
        True,
    )


def test_a_broker_marked_row_asks_the_gateway_for_nothing():
    dhan = BookBroker(
        "dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5", mark_price="2450.0")]
    )
    upstox = BookBroker("upstox", holdings=[_position(_equity("TCS"), "1", "3000")])
    dhan_asked = _prices(dhan, {RELIANCE: 1.0})
    upstox_asked = _prices(upstox, {"NSE:TCS": 3100.0})
    body = _payload(dhan, upstox).json()
    assert dhan_asked == []  # only the unmarked row went looking for a price
    assert upstox_asked == ["NSE:TCS"]
    assert _entry(body, "dhan")["holdings"][0]["ltp"] == 2450.0


def test_zero_quantity_rows_are_dropped_and_shorts_are_kept():
    dhan = BookBroker(
        "dhan",
        holdings=[_position(_equity("TCS"), "0", "3000"), _position(_equity("INFY"), "-5", "1500")],
    )
    body = _payload(dhan, BookBroker("upstox")).json()
    assert [row["quantity"] for row in _entry(body, "dhan")["holdings"]] == [-5]


def test_unmappable_row_keeps_its_symbol_and_nulls_the_instrument():
    # A derivative id the registry cannot turn into an instrument: the row is
    # still shown, with the broker's own symbol and no gateway id.
    stripped = InstrumentId(
        exchange="NFO", underlying="NIFTY", expiry=date(2026, 12, 24), right="CE"
    )
    orphan = SimpleNamespace(instrument_id=stripped, symbol="NIFTY", meta=None)
    dhan = BookBroker("dhan", positions=[_position(orphan, "75", "120")])
    entry = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")
    assert entry["positions"][0]["instrument"] is None
    assert entry["positions"][0]["symbol"] == "NIFTY"
    assert entry["positions"][0]["name"] is None  # no canonical parts to read a label from
    assert entry["positions"][0]["priced"] is False


def test_an_fando_row_is_tellable_apart_without_parsing_the_id():
    """Every leg of one underlying carries a distinct label, and symbol stays the underlying.

    ``Option.symbol`` IS the underlying and ``meta.description`` is unset, so an F&O
    row went out as ``symbol: "NIFTY", name: null``: a CE and a PE of the same strike
    were indistinguishable on the wire unless the caller parsed ``instrument``, and
    the app renders a label rather than an id.
    """
    ce = Option.of("NFO", "NIFTY", date(2026, 12, 24), Decimal("24500"), "CE")
    pe = Option.of("NFO", "NIFTY", date(2026, 12, 24), Decimal("24500.5"), "PE")
    future = Future.of("NFO", "BANKNIFTY", date(2026, 12, 30))
    dhan = BookBroker(
        "dhan",
        holdings=[_position(_equity("RELIANCE"), "10", "2412.5", mark_price="2450.0")],
        positions=[
            _position(ce, "75", "120", mark_price="110.0"),
            _position(pe, "-75", "90", mark_price="95.0"),
            _position(future, "1", "60000", mark_price="61000.0"),
        ],
    )
    entry = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")
    assert [row["name"] for row in entry["positions"]] == [
        "NIFTY 24500 CE 24DEC2026",
        "NIFTY 24500.5 PE 24DEC2026",
        "BANKNIFTY FUT 30DEC2026",
    ]
    assert [row["symbol"] for row in entry["positions"]] == ["NIFTY", "NIFTY", "BANKNIFTY"]
    assert [row["instrument"] for row in entry["positions"]] == [
        str(ce.instrument_id),
        str(pe.instrument_id),
        str(future.instrument_id),
    ]
    assert entry["holdings"][0]["name"] is None  # a plain equity has nothing to add


def test_a_broker_display_name_wins_over_the_synthesized_label():
    """``name`` is the broker's own display name when it carries one, label second.

    No adapter fills ``meta.description`` today, so every test here has run with the
    label path alone — and the app renders ``row.name?.trim() || symbol``. Flip the
    precedence in ``_row`` and a broker that does report a name answers either nothing
    (a plain equity has no label to fall back on) or ``NIFTY 24500 CE 24DEC2026`` where
    its own session said what the contract is called. The isin rides along to pin the
    sibling property on the same path: a broker's internal identifier — Dhan spells this
    one ``NSE_EQ|INE002A01018`` — never reaches the wire, only the canonical id does.
    """
    equity = replace(
        _equity("RELIANCE"),
        meta=InstrumentMeta(description="Reliance Industries Ltd", isin="INE002A01018"),
    )
    contract = replace(
        Option.of("NFO", "NIFTY", date(2026, 12, 24), Decimal("24500"), "CE"),
        meta=InstrumentMeta(description="NIFTY 24500 CE 24-Dec-2026"),
    )
    dhan = BookBroker(
        "dhan",
        holdings=[_position(equity, "10", "2412.5", mark_price="2450.0")],
        positions=[_position(contract, "75", "120", mark_price="110.0")],
    )
    response = _payload(dhan, BookBroker("upstox"))
    entry = _entry(response.json(), "dhan")
    assert [row["name"] for row in entry["holdings"]] == ["Reliance Industries Ltd"]
    assert [row["name"] for row in entry["positions"]] == ["NIFTY 24500 CE 24-Dec-2026"]
    assert entry["holdings"][0]["instrument"] == RELIANCE
    assert entry["positions"][0]["instrument"] == str(contract.instrument_id)
    assert "INE002A01018" not in response.text  # the row keeps the gateway id, not the broker's


def test_unpriced_row_is_null_and_flagged():
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    _prices(dhan, {})  # the gateway has no quote either
    row = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")["holdings"][0]
    assert row["priced"] is False
    assert [row[key] for key in ("ltp", "market_value", "unrealized_pnl", "pnl_pct")] == [
        None,
        None,
        None,
        None,
    ]


def _rate_limited_batch(instruments: list[Any]) -> dict[str, Any]:
    """A ``quote_batch`` that answers as a rate-limited session does, URL and all."""
    raise RateLimitError("429 https://api.broker.example/quote/ltp?segments=RELIANCE")


def test_a_quote_batch_that_raises_costs_the_price_and_nothing_else():
    """The enrichment call is a bonus, never a reason to fail the account page.

    The empty batch above covers "no quote to be had"; this covers the call blowing
    up. With a second configured broker the batch used to fail over and this guard was
    never reached — the peer priced the block, which is the behaviour the pin removed
    (see :func:`test_the_pricing_batch_never_leaves_the_owning_broker`). The pin is
    what makes a two-broker config exercise the guard, so the page is built on two
    brokers here and the owner's failure is the only failure. The row goes out unpriced
    and the route stays 200. The two host assertions below are the router's contract,
    not this layer's: ``MarketDataRouter.call`` replaces broker text with its own
    ``NoHealthyBroker`` before ``_apply_prices`` sees it, so they would pass whatever
    the guard did with the message. The guard's own hygiene is pinned by
    :func:`test_a_quote_failure_the_portfolio_layer_is_last_to_clean_leaks_nowhere`.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    dhan.quote_batch = _rate_limited_batch
    upstox = BookBroker("upstox")
    response = _payload(dhan, upstox)
    assert response.status_code == 200, response.text
    row = _entry(response.json(), "dhan")["holdings"][0]
    assert row["priced"] is False
    assert [row[key] for key in ("ltp", "market_value", "unrealized_pnl", "pnl_pct")] == [
        None,
        None,
        None,
        None,
    ]
    assert row["quantity"] == 10  # the row itself survives, only its price is missing
    assert "broker.example" not in response.text
    assert "segments=RELIANCE" not in response.text


def test_the_pricing_batch_never_leaves_the_owning_broker():
    """A peer can price its own book on a poll, but never its neighbour's.

    ``broker=name`` used to be a preference the router widened to the quote primary and
    every configured broker, so a Dhan position carrying Upstox's LTP went out as the
    Dhan page's number with no field on the row saying which session answered it. The
    peer's own batch call below is what a reverted pin would widen to: it is asked for
    TCS, its own row, and never for RELIANCE.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    dhan.quote_batch = _rate_limited_batch
    upstox = BookBroker("upstox", holdings=[_position(_equity("TCS"), "1", "3000")])
    upstox_asked = _prices(upstox, {"NSE:TCS": 3100.0})
    response = _payload(dhan, upstox)
    assert response.status_code == 200, response.text
    assert upstox_asked == ["NSE:TCS"]  # its own row, and not the neighbour's
    body = response.json()
    dhan_row = _entry(body, "dhan")["holdings"][0]
    assert (dhan_row["priced"], dhan_row["ltp"]) == (False, None)
    upstox_row = _entry(body, "upstox")["holdings"][0]
    assert (upstox_row["priced"], upstox_row["ltp"]) == (True, 3100.0)


def test_the_single_quote_fallback_stays_on_the_owner_and_its_key():
    """The ``quote_batch``-less path is pinned and booked exactly like the batch.

    A session with no batch call is priced by up to 25 single quotes, and that leg
    reaches the router through ``quote()``, not through the batch: drop the threading
    there and the per-id call widens to the peer (which prices the row from a book it
    does not hold) and books the owner's failure on ``quotes``, which is the coupling
    the pin exists to remove.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    dhan.quote_batch = lambda instruments: (_ for _ in ()).throw(
        CapabilityNotSupportedError("quote_batch is not supported by this broker")
    )
    dhan.get_quote = lambda instrument: (_ for _ in ()).throw(
        RateLimitError("429 https://api.broker.example/quote/ltp")
    )
    upstox = BookBroker("upstox")
    runtimes = {"dhan": BrokerRuntime("dhan", dhan), "upstox": BrokerRuntime("upstox", upstox)}
    page = _portfolio_reply(_app(runtimes))
    assert page.status_code == 200, page.text
    row = _entry(page.json(), "dhan")["holdings"][0]
    assert (row["priced"], row["ltp"]) == (False, None)
    asked = [call for call in upstox.calls if call[0] in ("get_quote", "quote_batch")]
    assert asked == []  # the fallback never walked over to the peer
    health = runtimes["dhan"].health.snapshot()
    assert health["quotes"]["last_error"] is None and health["quotes"]["available"] is True
    assert health[PORTFOLIO_CAPABILITY]["last_error"] == "RateLimitError"


def test_a_failed_pricing_batch_leaves_the_quote_surface_answerable():
    """Reading one's own positions must not take the quotes down.

    Measured against the running gateway before this change: two configured brokers,
    both ``quote_batch`` calls rate-limited by one ``/v1/portfolio`` poll, and the next
    ``GET /v1/quote/NSE:RELIANCE`` was a 503 ``no_healthy_broker`` with a 30 s
    ``Retry-After`` — because the enrichment batch was booked on the same ``quotes``
    capability every other quote surface reads. Both keys are checked on both runtimes:
    the page still ships unpriced rows, the quote still answers, and the bench the poll
    did leave is the ``portfolio`` one.
    """
    runtimes: dict[str, BrokerRuntime] = {}
    for name in ("dhan", "upstox"):
        book = BookBroker(name, holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
        book.quote_batch = _rate_limited_batch
        runtimes[name] = BrokerRuntime(name, book)
    app = _app(runtimes)
    page = _portfolio_reply(app)
    assert page.status_code == 200, page.text
    assert [row["priced"] for row in page.json()["brokers"][0]["holdings"]] == [False]
    plain = app.state.quotes.quote("NSE:RELIANCE")
    assert plain["instrument"] == "NSE:RELIANCE"  # the quote surface survived the poll
    rows = {name: runtime.health.snapshot() for name, runtime in runtimes.items()}
    for name in ("dhan", "upstox"):
        assert rows[name]["quotes"]["last_error"] is None  # unchanged: never charged
        assert rows[name]["quotes"]["available"] is True
        assert rows[name]["quotes"]["cooldown_seconds"] == 0.0
        assert rows[name][PORTFOLIO_CAPABILITY]["last_error"] == "RateLimitError"
        assert rows[name][PORTFOLIO_CAPABILITY]["available"] is False


def test_a_quote_failure_the_portfolio_layer_is_last_to_clean_leaks_nowhere(caplog, monkeypatch):
    """The guard's own text, not the router's sanitised one.

    The test above raises the broker's ``RateLimitError`` from the adapter, but the
    router replaces broker text with its canonical ``NoHealthyBroker`` before
    ``_apply_prices`` sees it, so asserting the provider host away there proves the
    router worked, not the guard. Patching ``QuoteService.quotes`` itself is the only
    shape where this layer is the last line of defence: the raw broker message lands
    in its ``except``, and ``type(exc).__name__`` is the single thing keeping the token
    off the body and the log.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])

    def leaky_quotes(
        self: QuoteService,
        instrument_ids: list[str],
        broker: str | None = None,
        *,
        pin: bool = False,
        health_key: str | None = None,
    ) -> dict[str, Any]:
        raise RuntimeError(
            "401 token=Faketok-not-a-real-credential-000000 at https://api.broker.example/x"
        )

    monkeypatch.setattr(QuoteService, "quotes", leaky_quotes)
    app = _app({"dhan": BrokerRuntime("dhan", dhan)}, brokers=("dhan",), primary_quotes="dhan")
    with caplog.at_level(logging.WARNING, logger="tradex_runtime.broker_portfolio"):
        response = _portfolio_reply(app)
    assert response.status_code == 200, response.text
    row = _entry(response.json(), "dhan")["holdings"][0]
    assert row["quantity"] == 10 and row["priced"] is False
    assert row["ltp"] is None
    # Asserted before the record text: a revert has to fail on the leak itself.
    assert "api.broker.example" not in response.text
    assert "Faketok-not-a-real-credential-000000" not in response.text
    assert "api.broker.example" not in caplog.text
    assert "Faketok-not-a-real-credential-000000" not in caplog.text
    assert [r.getMessage() for r in caplog.records if "portfolio quotes" in r.getMessage()] == [
        "portfolio quotes failed for dhan: RuntimeError"
    ]


def test_a_zero_average_price_is_not_reported_as_profit():
    """A broker that reports no cost basis goes out as an unknown one.

    The adapters convert a missing average into ``Decimal("0")``, and a zero buy price would
    otherwise put the whole position value on the wire as unrealized profit.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "0")])
    _prices(dhan, {RELIANCE: 2450.0})
    row = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")["holdings"][0]
    assert (row["avg_price"], row["ltp"], row["market_value"]) == (None, 2450.0, 24500.0)
    assert (row["unrealized_pnl"], row["pnl_pct"], row["priced"]) == (None, None, True)


def test_one_failing_broker_still_leaves_the_other():
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])

    def reject() -> dict[str, Any]:
        raise AuthenticationError("token rejected at https://api.broker.example/fundlimit")

    dhan.fund_limits = reject
    response = _payload(dhan, BookBroker("upstox"))
    assert response.status_code == 200, response.text
    assert _entry(response.json(), "dhan") == {"broker": "dhan", "error": "AuthenticationError"}
    assert _entry(response.json(), "upstox")["currency"] == "INR"
    assert "broker.example" not in response.text


def test_every_broker_failing_is_still_200_with_only_errors():
    dhan, upstox = BookBroker("dhan"), BookBroker("upstox")
    dhan.get_positions = lambda: (_ for _ in ()).throw(RateLimitError("slow down"))
    upstox.fund_limits = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    response = _payload(dhan, upstox)
    assert response.status_code == 200
    brokers = response.json()["brokers"]
    assert [(row["broker"], row["error"]) for row in brokers] == [
        ("dhan", "RateLimitError"),
        ("upstox", "RuntimeError"),
    ]
    assert all("holdings" not in row and "account" not in row for row in brokers)


def test_session_without_a_portfolio_surface_reports_the_capability():
    response = _payload(FakeBroker("dhan"), FakeBroker("upstox"))
    assert response.status_code == 200
    assert [row["error"] for row in response.json()["brokers"]] == [
        "CapabilityNotSupportedError",
        "CapabilityNotSupportedError",
    ]


def test_account_numbers_are_null_when_the_broker_does_not_report_them():
    dhan = BookBroker("dhan", funds={"unSpentTradeValue": 12.0})
    account = _entry(_payload(dhan, BookBroker("upstox")).json(), "dhan")["account"]
    assert account == {"balance": None, "margin": None, "equity": None}


def test_the_upstox_v3_funds_block_is_read_by_its_own_field_names():
    # v3 renames the equity block and its fields; both spellings are mapped.
    upstox = BookBroker(
        "upstox",
        funds={
            "available_to_trade": {
                "cash_available_to_trade": 8000.0,
                "margin_used": 1200.0,
                "collateral_available_to_trade": 5000.0,
                "total": 13000.0,
            }
        },
    )
    account = _entry(_payload(BookBroker("dhan"), upstox).json(), "upstox")["account"]
    assert account == {"balance": 8000.0, "margin": 1200.0, "equity": 13000.0}


def test_broker_filter_returns_only_that_broker():
    body = _payload(BookBroker("dhan"), BookBroker("upstox"), broker="upstox").json()
    assert [row["broker"] for row in body["brokers"]] == ["upstox"]


def test_unknown_or_external_broker_name_is_a_bad_request():
    for name in ("zerodha", "yahoo"):
        response = _payload(BookBroker("dhan"), BookBroker("upstox"), broker=name)
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "invalid_request"


def test_an_external_source_is_never_a_portfolio_broker():
    yahoo = BrokerRuntime("yahoo", FakeBroker("yahoo"))
    yahoo.exclusive = True  # as ``YahooRuntime`` declares for the ``YH:`` source
    app = _app(
        {
            "dhan": BrokerRuntime("dhan", BookBroker("dhan")),
            "upstox": BrokerRuntime("upstox", BookBroker("upstox")),
            "yahoo": yahoo,
        }
    )
    assert [row["broker"] for row in _portfolio_reply(app).json()["brokers"]] == [
        "dhan",
        "upstox",
    ]


def test_a_configured_source_says_so_instead_of_unknown_broker():
    """Two different answers for two different facts: no such broker, or a broker
    that holds no book.

    A typo and a name the gateway knows but cannot serve both read as one sentence
    here, while every ``broker=`` surface that resolves through the directory already
    splits them. Status and error code are untouched; only the message is.
    """
    yahoo = BrokerRuntime("yahoo", FakeBroker("yahoo"))
    yahoo.exclusive = True
    app = _app(
        {
            "dhan": BrokerRuntime("dhan", BookBroker("dhan")),
            "upstox": BrokerRuntime("upstox", BookBroker("upstox")),
            "yahoo": yahoo,
        }
    )
    source = _portfolio_reply(app, broker="yahoo")
    typo = _portfolio_reply(app, broker="dahn")
    assert source.status_code == 400
    assert source.json()["error"]["code"] == "invalid_request"
    assert source.json()["error"]["message"] == "yahoo serves YH: instruments only"
    assert typo.json()["error"]["message"] == "unknown broker: 'dahn'"


def test_the_second_request_is_replayed_from_the_cache():
    dhan, upstox = BookBroker("dhan"), BookBroker("upstox")
    app = _app({"dhan": BrokerRuntime("dhan", dhan), "upstox": BrokerRuntime("upstox", upstox)})
    first = _portfolio_reply(app).json()
    reads = dhan.reads + upstox.reads
    assert _portfolio_reply(app).json() == first
    assert dhan.reads + upstox.reads == reads == 6  # funds, holdings, positions, once each


def test_the_cache_key_is_the_normalized_selection_not_the_query_string():
    """A ``DHAN`` poll and a ``dhan`` poll are one read set, not two.

    Keying on the raw query string gave every spelling its own entry in a cache
    sized at eight, so a caller that capitalized the broker evicted the entry the
    other spellings had just filled and re-fanned the broker inside the window.
    """
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    upstox = BookBroker("upstox")
    _prices(dhan, {RELIANCE: 2450.0})
    app = _app({"dhan": BrokerRuntime("dhan", dhan), "upstox": BrokerRuntime("upstox", upstox)})
    first = _portfolio_reply(app, broker="DHAN").json()
    reads = dhan.reads
    assert reads == 3  # funds, holdings, positions, once each
    for spelling in ("dhan", " DHAN ", "Dhan"):
        assert _portfolio_reply(app, broker=spelling).json() == first
    assert dhan.reads == reads  # every spelling hit the one entry
    # An unfiltered poll selects both books, so it is its own selection.
    assert [row["broker"] for row in _portfolio_reply(app).json()["brokers"]] == [
        "dhan",
        "upstox",
    ]
    assert dhan.reads == 6 and upstox.reads == 3


def test_the_cache_expires_after_fifteen_seconds():
    clock = FakeClock()
    dhan = BookBroker("dhan", holdings=[_position(_equity("RELIANCE"), "10", "2412.5")])
    runtimes = {"dhan": BrokerRuntime("dhan", dhan)}
    config = gateway_config(brokers=("dhan",), primary_quotes="dhan")
    service = PortfolioService(
        config,
        runtimes,
        QuoteService(InstrumentDirectory(runtimes), MarketDataRouter(config, runtimes)),
        clock=clock,
    )
    assert service.portfolio()["brokers"][0]["holdings"][0]["ltp"] == 100.0
    assert dhan.reads == 3
    service.portfolio()
    assert dhan.reads == 3  # inside the window: no broker call at all
    clock.advance(15.1)
    service.portfolio()
    assert dhan.reads == 6


def _service(clock: FakeClock, broker: Any) -> tuple[PortfolioService, dict[str, BrokerRuntime]]:
    """One-broker ``PortfolioService`` on a controllable clock, wired as ``_wire`` wires it."""
    runtimes = {broker.name: BrokerRuntime(broker.name, broker, clock=clock)}
    config = gateway_config(brokers=(broker.name,), primary_quotes=broker.name)
    service = PortfolioService(
        config,
        runtimes,
        QuoteService(InstrumentDirectory(runtimes), MarketDataRouter(config, runtimes)),
        clock=clock,
    )
    return service, runtimes


def test_a_dead_broker_is_benched_instead_of_reread_every_window():
    """The portfolio path books its failures on the broker, like every other service.

    Calling the adapter directly was the gateway's one bypass of the router's health
    bookkeeping, so an auth-dead session was retried three times per cache window
    forever while the same error on the quote path buys a 60 s bench.
    """
    clock = FakeClock()
    dhan = BookBroker("dhan")
    attempts: list[int] = []

    def reject() -> dict[str, Any]:
        attempts.append(1)
        raise AuthenticationError("token rejected at https://api.broker.example/fundlimit")

    dhan.fund_limits = reject
    service, runtimes = _service(clock, dhan)
    entry = service.portfolio()["brokers"][0]
    assert entry == {"broker": "dhan", "error": "AuthenticationError"}
    assert len(attempts) == 1  # the first read failed, so nothing else was asked
    health = runtimes["dhan"].health.snapshot()[PORTFOLIO_CAPABILITY]
    assert (health["available"], health["cooldown_seconds"]) == (False, 60.0)
    assert health["last_error"] == "AuthenticationError"

    clock.advance(PORTFOLIO_TTL_SECONDS + 0.1)  # the cache window ends, the bench does not
    assert service.portfolio()["brokers"][0] == entry
    assert len(attempts) == 1  # a benched broker is not asked again
    clock.advance(60.0)
    assert service.portfolio()["brokers"][0] == entry
    assert len(attempts) == 2  # the bench expired, so it gets another chance


def test_an_unmapped_failure_buys_the_routers_default_cooldown():
    """An error the policy table does not know still earns the bench it is given.

    :func:`tradex_market_data.feed.router._cooldown_for` answers ``None`` for it and ``_bench``
    substitutes ``_UNKNOWN_COOLDOWN``. Drop that substitution and ``record_failure``
    does arithmetic on ``None``, so the only coverage the default had was incidental:
    this pins the window it buys, the entry it writes, and that the broker's own text
    stays out of the health surface.
    """
    clock = FakeClock()
    dhan = BookBroker("dhan")
    dhan.fund_limits = lambda: (_ for _ in ()).throw(RuntimeError("boom at host.invalid"))
    service, runtimes = _service(clock, dhan)
    assert service.portfolio()["brokers"][0] == {"broker": "dhan", "error": "RuntimeError"}
    health = runtimes["dhan"].health.snapshot()[PORTFOLIO_CAPABILITY]
    assert (health["available"], health["cooldown_seconds"]) == (False, 5.0)
    assert health["last_error"] == "RuntimeError"  # the class only, never the message
    assert "host.invalid" not in str(health)


def test_a_failed_read_logs_the_class_and_never_the_broker_text(caplog):
    """The response body was clean; the log was not.

    ``log.exception`` formats the active traceback into the record, and a broker
    error's own message — its token and provider URL included — is the first line of
    it. The failure still has to be recorded, so it is logged the way the sibling
    ``_UNBENCHABLE`` branch logs it: the class name, at warning.
    """
    clock = FakeClock()
    dhan = BookBroker("dhan")
    dhan.fund_limits = lambda: (_ for _ in ()).throw(
        AuthenticationError(
            "401 token=Faketok-not-a-real-credential-000000 at https://api.broker.invalid/fundlimit"
        )
    )
    service, runtimes = _service(clock, dhan)
    with caplog.at_level(logging.WARNING, logger="tradex_runtime.broker_portfolio"):
        assert service.portfolio()["brokers"][0] == {
            "broker": "dhan",
            "error": "AuthenticationError",
        }
    records = [r for r in caplog.records if "portfolio read" in r.getMessage()]
    assert records, caplog.text  # the failure is still recorded
    # Asserted before the message text: a revert has to fail on the leak itself.
    assert "Faketok-not-a-real-credential-000000" not in caplog.text
    assert "api.broker.invalid" not in caplog.text
    assert [r.getMessage() for r in records] == [
        "portfolio read failed for dhan: AuthenticationError"
    ]
    assert records[0].levelname == "WARNING"
    assert runtimes["dhan"].health.snapshot()[PORTFOLIO_CAPABILITY]["available"] is False


#: Every member of ``portfolio._UNBENCHABLE``, spelled out so the tuple is pinned in
#: both directions: dropping one from it benches the broker for ``_UNKNOWN_COOLDOWN``
#: and re-reads nothing for that window, and no test but these notices.
_UNBENCHABLE_CASES = [
    pytest.param(BudgetExhaustedError, id="BudgetExhaustedError"),
    pytest.param(CapabilityNotSupportedError, id="CapabilityNotSupportedError"),
    pytest.param(InstrumentNotFoundError, id="InstrumentNotFoundError"),
    pytest.param(ValueError, id="ValueError"),
]


def test_the_unbenchable_tuple_is_the_set_these_tests_walk():
    """Guards the parametrization below against a member added or dropped silently."""
    assert set(_UNBENCHABLE) == {case.values[0] for case in _UNBENCHABLE_CASES}


@pytest.mark.parametrize("unbenchable", _UNBENCHABLE_CASES)
def test_a_session_without_the_reads_is_not_benched_for_a_missing_capability(unbenchable):
    """A session that cannot answer is not an unhealthy one, so it is asked again."""
    clock = FakeClock()
    dhan = BookBroker("dhan")
    asked: list[str] = []

    def missing() -> list[Any]:
        asked.append("get_holdings")
        raise unbenchable("get_holdings is not supported by this broker")

    dhan.get_holdings = missing
    service, runtimes = _service(clock, dhan)
    assert service.portfolio()["brokers"][0] == {
        "broker": "dhan",
        "error": unbenchable.__name__,
    }
    assert runtimes["dhan"].health.available(PORTFOLIO_CAPABILITY) is True
    clock.advance(PORTFOLIO_TTL_SECONDS + 0.1)
    service.portfolio()
    assert len(asked) == 2


def test_the_portfolio_key_is_listed_before_anyone_polls_the_route():
    """``/v1/brokers`` does not gain a health key because a request created it.

    The account route benches under a capability the other surfaces never call, so
    ``portfolio`` was present only on a runtime someone had polled: the shape of a
    typed reply depended on request order rather than on the process's contract.
    """
    app = _app({"dhan": BrokerRuntime("dhan", BookBroker("dhan"))}, brokers=("dhan",))
    with TestClient(app) as client:
        rows = {row["name"]: row for row in client.get("/api/system/status").json()["brokers"]}
        assert set(rows["dhan"]["health"]) == set(CAPABILITIES)
        assert rows["dhan"]["health"]["portfolio"] == {
            "available": True,
            "cooldown_seconds": 0.0,
            "consecutive_failures": 0,
            "last_error": None,
            "last_success": None,
        }


def test_the_portfolio_bench_is_visible_on_the_health_surface():
    dhan = BookBroker("dhan")
    dhan.fund_limits = lambda: (_ for _ in ()).throw(AuthenticationError("dead token"))
    app = _app(
        {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", BookBroker("upstox")),
        }
    )
    assert _portfolio_reply(app).status_code == 200
    with TestClient(app) as client:
        rows = {row["name"]: row for row in client.get("/api/system/status").json()["brokers"]}
    assert rows["dhan"]["health"][PORTFOLIO_CAPABILITY]["last_error"] == "AuthenticationError"
    assert rows["dhan"]["health"][PORTFOLIO_CAPABILITY]["available"] is False
    assert rows["upstox"]["health"][PORTFOLIO_CAPABILITY]["available"] is True


def test_an_unavailable_runtime_is_an_error_entry():
    upstox = BookBroker("upstox")
    app = _app(
        {
            "dhan": BrokerRuntime("dhan", None, error="AuthenticationError"),
            "upstox": BrokerRuntime("upstox", upstox),
        }
    )
    body = _portfolio_reply(app).json()
    assert body["brokers"][0] == {"broker": "dhan", "error": "AuthenticationError"}
    assert body["brokers"][1]["broker"] == "upstox"


# ``test_the_route_is_behind_the_same_api_key_as_the_other_v1_routes`` was
# deleted at wave 4c with the ``GET /v1/portfolio`` route: the API-key check
# lived in the route, and ``PortfolioService`` itself has no auth surface to
# assert against. Core-route auth is covered by the interfaces suites.
