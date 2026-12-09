from __future__ import annotations

import dataclasses
import threading
import time
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from gateway_support import (
    FakeBroker,
    equity,
    gateway_config,
    index,
    make_candle,
    make_quote,
)
from tradex_domain.errors import BudgetExhaustedError, CapabilityNotSupportedError
from tradex_domain.execution import Position
from tradex_domain.instruments import Future, Instrument, Option
from tradex_domain.market import HistoricalSeries
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_gateway.app import create_app
from tradex_gateway.brokers import BrokerRuntime


def _receive_op(ws, op: str, limit: int = 10) -> dict:
    for _ in range(limit):
        frame = ws.receive_json()
        if frame.get("op") == op:
            return frame
    raise AssertionError(f"no {op!r} frame within {limit} frames")


def _offline_yahoo(url: str, headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
    """Yahoo is built by default; this app must never reach the network."""
    raise AssertionError(f"offline test asked Yahoo for {url}")


def _app(**overrides):
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def history(instrument, tf, start, end):
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[make_candle(instrument, end, timeframe=tf)],
            start=start,
            end=end,
        )

    upstox.history_impl = history
    dhan.history_impl = history
    app = create_app(
        gateway_config(**overrides),
        {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", upstox),
        },
    )
    app.state.yahoo_transport = _offline_yahoo
    return app, dhan, upstox


def test_health_and_broker_surfaces():
    app, _, _ = _app()
    with TestClient(app) as client:
        health = client.get("/v1/health")
        assert health.status_code == 200
        assert health.json()["ready"] is True
        brokers = client.get("/v1/brokers")
        assert brokers.status_code == 200
        names = [row["name"] for row in brokers.json()["brokers"]]
        assert names == ["dhan", "upstox", "yahoo"]  # Yahoo is a runtime like any other


def test_an_external_source_does_not_answer_for_readiness():
    """Both brokers dead is degraded, however reliable the ``YH:`` source is.

    The Yahoo runtime is available whenever the process is, so counting it in the
    readiness decision reported ``ok`` to a gateway that reaches no broker at all.
    """
    app = create_app(
        gateway_config(),
        {
            "dhan": BrokerRuntime("dhan", None, error="AuthenticationError"),
            "upstox": BrokerRuntime("upstox", None, error="AuthenticationError"),
        },
    )
    app.state.yahoo_transport = _offline_yahoo
    with TestClient(app) as client:
        health = client.get("/v1/health").json()
        assert (health["status"], health["ready"]) == ("degraded", False)
        rows = client.get("/v1/brokers").json()["brokers"]
        assert [row["name"] for row in rows] == ["dhan", "upstox", "yahoo"]
        by_name = {row["name"]: row for row in rows}
        assert by_name["yahoo"]["available"] is True
        assert by_name["dhan"]["available"] is False
        assert by_name["dhan"]["error"] == "AuthenticationError"


def test_brokers_reports_capabilities_in_the_shape_the_adapter_declares():
    """A broker's field map goes out as an object, a source's name list as an array.

    ``_caps`` follows the adapter instead of forcing one shape on both, so each
    branch is pinned here: ``BrokerCapabilities`` (the brokers) and the plain
    tuple of capability names (the ``YH:`` source).
    """
    app = create_app(gateway_config(), {"dhan": BrokerRuntime("dhan", FakeBroker("dhan"))})
    app.state.yahoo_transport = _offline_yahoo
    with TestClient(app) as client:
        rows = {row["name"]: row for row in client.get("/v1/brokers").json()["brokers"]}
    assert rows["dhan"]["capabilities"]["depth_levels"] == 20
    assert rows["dhan"]["capabilities"]["supports_option_chain"] is True
    assert rows["yahoo"]["capabilities"] == ["quotes", "history", "news"]


def test_a_stream_tick_is_what_the_next_rest_quote_answers_from():
    """The app's own quote sink stores the tick where the quote route reads it.

    ``_wire`` hands ``LiveHub`` a function rather than a lambda: ``snapshots.put``
    answers with the stored payload, and a sink is asked to answer nothing. The
    route serving the tick back — with no broker call — proves the wiring.
    """
    app, _, upstox = _app(quote_ttl_seconds=60.0)  # the freshness window must not decide this
    with TestClient(app) as client:
        hub = app.state.hub
        hub._active = "upstox"
        hub._publish_quote(make_quote(equity(), ltp=2500.0), "upstox")
        body = client.get("/v1/quote/NSE:RELIANCE").json()
    assert (body["source"], body["ltp"]) == ("stream", 2500.0)
    assert ("get_quote", "NSE:RELIANCE") not in upstox.calls  # the snapshot answered


def test_history_quote_depth_chain_and_futures():
    app, _, _ = _app()
    with TestClient(app) as client:
        history = client.get(
            "/v1/history/IDX:NIFTY",
            params={
                "timeframe": "1m",
                "from": "2026-11-06T09:15:00Z",
                "to": "2026-11-06T09:16:00Z",
            },
        )
        assert history.status_code == 200, history.text
        assert history.json()["source"] == "broker"
        assert history.json()["broker"] == "upstox"

        quote = client.get("/v1/quote/IDX:NIFTY")
        assert quote.status_code == 200
        assert quote.json()["instrument"] == "IDX:NIFTY"

        quotes = client.post("/v1/quotes", json={"instruments": ["IDX:NIFTY"]})
        assert quotes.status_code == 200
        assert "IDX:NIFTY" in quotes.json()["quotes"]

        depth = client.get("/v1/depth/IDX:NIFTY", params={"levels": 5})
        assert depth.status_code == 200
        assert depth.json()["delivered_levels"] == 5

        chain = client.get("/v1/option-chain/IDX:NIFTY")
        assert chain.status_code == 200, chain.text
        assert chain.json()["strikes"]

        futures = client.get("/v1/futures/IDX:NIFTY")
        assert futures.status_code == 200
        assert futures.json()["futures"] == []


def test_quote_prev_close_is_broker_sourced():
    app, _, upstox = _app()
    upstox.quote_value = dataclasses.replace(
        make_quote(index()), prev_close=Price(Decimal("2490.5"))
    )
    with TestClient(app) as client:
        with_field = client.get("/v1/quote/IDX:NIFTY", params={"broker": "upstox"})
        assert with_field.status_code == 200
        assert with_field.json()["prev_close"] == 2490.5

        without_field = client.get("/v1/quote/IDX:NIFTY", params={"broker": "dhan"})
        assert without_field.status_code == 200
        assert without_field.json()["prev_close"] is None


def test_naive_history_timestamps_are_rejected():
    app, _, _ = _app()
    with TestClient(app) as client:
        response = client.get(
            "/v1/history/IDX:NIFTY",
            params={"from": "2026-11-06T09:15:00", "to": "2026-11-06T09:16:00"},
        )
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == "invalid_request"
        assert "UTC offset" in error["message"]


def test_naive_batch_history_timestamps_are_per_item_errors():
    app, _, _ = _app()
    with TestClient(app) as client:
        response = client.post(
            "/v1/history/batch",
            json={
                "requests": [
                    {
                        "instrument_id": "IDX:NIFTY",
                        "from": "2026-11-06T09:15:00",
                        "to": "2026-11-06T09:16:00",
                    }
                ]
            },
        )
        assert response.status_code == 200
        item = response.json()[0]
        assert item["instrument_id"] == "IDX:NIFTY"
        assert item["error"]["code"] == "invalid_request"
        assert "UTC offset" in item["error"]["message"]


class _RecordingExecutor:
    """Delegates to the real pool while recording every submitted callable."""

    def __init__(self, inner):
        self._inner = inner
        self.submitted: list[object] = []

    def submit(self, fn, *args, **kwargs):
        self.submitted.append(fn)
        return self._inner.submit(fn, *args, **kwargs)

    def shutdown(self, *args, **kwargs):
        return self._inner.shutdown(*args, **kwargs)


def test_batch_route_fans_out_on_the_app_batch_executor():
    app, dhan, upstox = _app()
    worker_names: list[str] = []

    def history(instrument, tf, start, end):
        worker_names.append(threading.current_thread().name)
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[make_candle(instrument, end, timeframe=tf)],
            start=start,
            end=end,
        )

    dhan.history_impl = upstox.history_impl = history
    with TestClient(app) as client:
        # History (incl. batch outer calls) runs on the dedicated history
        # pool, decoupled from live/quote work on the request pool.
        recorder = _RecordingExecutor(app.state.history_executor)
        app.state.history_executor = recorder
        response = client.post(
            "/v1/history/batch",
            json={
                "requests": [
                    {
                        "instrument_id": "IDX:NIFTY",
                        "from": "2026-11-06T09:15:00Z",
                        "to": "2026-11-06T09:16:00Z",
                    },
                    {
                        "instrument_id": "IDX:NIFTY",
                        "from": "2026-11-06T09:17:00Z",
                        "to": "2026-11-06T09:18:00Z",
                    },
                ]
            },
        )
        assert response.status_code == 200, response.text
        results = response.json()
        assert len(results) == 2
        assert all(item["bars"] for item in results)
        # The route submits batch() once (one history-pool task per HTTP
        # call) and every item runs on a worker of the dedicated batch pool,
        # whose threads carry the "gateway-batch" prefix. A per-request
        # nested pool would have run them on "ThreadPoolExecutor-…"
        # threads; the outer batch() call occupying one history-pool thread
        # while it waits is safe because children run on the batch pool.
        assert len(recorder.submitted) == 1
        assert len(worker_names) == 2
        assert all(name.startswith("gateway-batch") for name in worker_names)


def test_auth_required_when_configured():
    app, _, _ = _app(api_key="secret", allow_anon=False)
    with TestClient(app) as client:
        denied = client.get("/v1/quote/IDX:NIFTY")
        assert denied.status_code == 401
        allowed = client.get("/v1/quote/IDX:NIFTY", headers={"X-API-Key": "secret"})
        assert allowed.status_code == 200


def test_metrics_requires_api_key_when_configured():
    app, _, _ = _app(api_key="secret", allow_anon=False)
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics", headers={"X-API-Key": "secret"}).status_code == 200


def test_metrics_stays_open_when_anonymous_allowed():
    app, _, _ = _app(api_key=None, allow_anon=True)
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 200


def test_metrics_scrape_does_not_consume_consumer_quota():
    app, _, _ = _app(api_key="secret", allow_anon=False, rest_rate_per_second=0.001, rest_burst=1)
    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/metrics", headers={"X-API-Key": "secret"}).status_code == 200
        assert client.get("/v1/quote/IDX:NIFTY", headers={"X-API-Key": "secret"}).status_code == 200
        limited = client.get("/v1/quote/IDX:NIFTY", headers={"X-API-Key": "secret"})
        assert limited.status_code == 429


def test_500_does_not_leak_exception_text():
    app, _, _ = _app()
    # Starlette re-raises after the 500 handler writes its response; keep the
    # client from re-raising so the handler-produced body can be inspected.
    with TestClient(app, raise_server_exceptions=False) as client:
        app.state.history.history = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("secret-internal-detail")
        )
        response = client.get(
            "/v1/history/IDX:NIFTY",
            params={"from": "2026-11-06T09:15:00Z", "to": "2026-11-06T09:16:00Z"},
        )
        assert response.status_code == 500
        assert "secret-internal-detail" not in response.text
        assert response.json()["error"]["code"] == "internal_error"
        assert response.json()["error"]["message"] == "internal server error"


def test_consumer_rate_limit_returns_429():
    app, _, _ = _app(rest_rate_per_second=0.001, rest_burst=1)
    with TestClient(app) as client:
        assert client.get("/v1/quote/IDX:NIFTY").status_code == 200
        limited = client.get("/v1/quote/IDX:NIFTY")
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "consumer_rate_limited"


def test_websocket_subscribe_and_ping():
    app, dhan, _ = _app()
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream") as ws:
            assert ws.receive_json()["op"] == "status"
            ws.send_json(
                {
                    "op": "subscribe",
                    "instruments": ["NSE:RELIANCE"],
                    "mode": "quote",
                    "levels": 5,
                }
            )
            ack = None
            for _ in range(8):
                frame = ws.receive_json()
                if frame.get("op") == "ack":
                    ack = frame
                    break
            assert ack is not None
            assert ack["broker"] == "dhan"
            assert dhan.quote_sub_calls == 1

            ws.send_json({"op": "ping"})
            pong = None
            for _ in range(8):
                frame = ws.receive_json()
                if frame.get("op") == "pong":
                    pong = frame
                    break
            assert pong is not None


def test_websocket_rejects_invalid_payload_and_stays_connected():
    app, _, _ = _app()
    with TestClient(app) as client:
        with client.websocket_connect("/v1/stream") as ws:
            ws.receive_json()  # initial status
            ws.send_text("not-json")
            error = ws.receive_json()
            assert error["op"] == "error"
            assert error["code"] == "invalid_request"

            ws.send_json(
                {
                    "op": "subscribe",
                    "instruments": ["NSE:RELIANCE"],
                    "mode": "quote",
                    "levels": "bad",
                }
            )
            error = ws.receive_json()
            assert error["op"] == "error"
            assert error["code"] == "invalid_request"

            ws.send_json({"op": "ping"})
            assert _receive_op(ws, "pong")["op"] == "pong"

            ws.send_bytes(b"x")
            error = ws.receive_json()
            assert error["op"] == "error"
            assert error["code"] == "invalid_request"
            ws.send_json({"op": "ping"})
            assert _receive_op(ws, "pong")["op"] == "pong"

            # An integer literal past CPython's 4300-digit limit makes json.loads
            # raise a plain ValueError rather than JSONDecodeError.
            ws.send_text("9" * 4301)
            error = ws.receive_json()
            assert error["op"] == "error"
            assert error["code"] == "invalid_request"
            ws.send_json({"op": "ping"})
            assert _receive_op(ws, "pong")["op"] == "pong"


def test_search_resolve_chain_and_futures_include_lot_size():
    app, dhan, _ = _app()
    expiry = date.today() + timedelta(days=7)
    future = Future.of("NFO", "NIFTY", date.today() + timedelta(days=17))
    ce = Option.of("NFO", "NIFTY", expiry, 25000, "CE")
    pe = Option.of("NFO", "NIFTY", expiry, 25000, "PE")
    dhan.futures = [future]
    dhan.registry.lot_sizes = {
        "NSE:RELIANCE": 250,
        str(ce.instrument_id): 75,
        str(pe.instrument_id): 75,
        str(future.instrument_id): 50,
    }
    with TestClient(app) as client:
        search = client.get("/v1/instruments/search", params={"q": "REL"})
        row = next(item for item in search.json() if item["instrument_id"] == "NSE:RELIANCE")
        assert row["lot_size"] == 250
        assert row["lot_size_by_broker"] == {"dhan": 250}

        resolve = client.get("/v1/instruments/resolve", params={"q": "NSE:RELIANCE"})
        assert resolve.json()["lot_size"] == 250

        chain = client.get("/v1/option-chain/IDX:NIFTY")
        assert chain.json()["strikes"][0]["ce"]["lot_size"] == 75

        futures = client.get("/v1/futures/IDX:NIFTY")
        assert futures.json()["futures"][0]["lot_size"] == 50


INTERNAL_ID_PATTERNS = [r"NSE_EQ\|", r"NSE_OPT\|", r"\bINE\d{5}[A-Z]{2}\d{4}\b", r"provider key"]


def _book_row(instrument: Instrument, quantity: str, avg_price: str) -> Position:
    """One holdings or position row, as an adapter hands it over (unmarked)."""
    return Position(
        instrument=instrument,
        quantity=Quantity(Decimal(quantity)),
        avg_price=Price(Decimal(avg_price)),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("0")),
        mark_price=None,
    )


def test_no_response_contains_internal_ids():
    import re

    app, dhan, upstox = _app()
    # The portfolio line used to run against brokers with no portfolio surface at all:
    # the route answered two CapabilityNotSupportedError entries and zero rows, so the
    # sweep checked an error list instead of the account payload. Give it a book, and
    # put provider noise in the funds payload the route must not echo.
    contract = Option.of("NFO", "NIFTY", date(2026, 12, 24), Decimal("24500"), "CE")
    for broker in (dhan, upstox):
        broker.get_holdings = lambda: [_book_row(equity("RELIANCE"), "10", "2412.5")]
        broker.get_positions = lambda: [_book_row(contract, "-75", "120.5")]
        broker.fund_limits = lambda: {
            "availabelBalance": 123456.75,
            "collateralAmount": 14000.0,
            "securityId": "NSE_EQ|INE002A01018",
        }
    urls = [
        "/v1/quote/NSE:RELIANCE",
        "/v1/depth/NSE:RELIANCE",
        "/v1/history/NSE:RELIANCE?timeframe=1m&from=2026-11-09T09:15:00%2B05:30&to=2026-11-09T09:20:00%2B05:30",
        "/v1/option-chain/NSE:NIFTY",
        "/v1/futures/NSE:NIFTY",
        "/v1/instruments/search?q=REL",
        "/v1/instruments/resolve?q=NSE:RELIANCE",
        "/v1/health",
        "/v1/brokers",
        "/v1/portfolio",
    ]
    with TestClient(app) as client:
        for url in urls:
            response = client.get(url)
            body = response.text
            for pattern in INTERNAL_ID_PATTERNS:
                assert not re.search(pattern, body), f"{pattern} leaked in {url}"
        # And keep the promise honest: the sweep means nothing on a page of errors.
        payload = client.get("/v1/portfolio").json()
        assert [row["broker"] for row in payload["brokers"]] == ["dhan", "upstox"]
        assert all(row.get("holdings") and row.get("positions") for row in payload["brokers"])
        assert all("error" not in row for row in payload["brokers"])


def test_market_data_surface_parity():
    """Every market-data broker method has a gateway route."""
    from tradex_brokers.common.base import BaseBroker
    from tradex_brokers.dhan.adapter import DhanBroker
    from tradex_brokers.upstox.adapter import UpstoxBroker

    app, _, _ = _app()
    paths = set()
    for route in app.routes:
        if getattr(route, "path", None):
            paths.add(route.path)
        original = getattr(route, "original_router", None)
        if original is not None:
            paths.update(getattr(r, "path", None) for r in original.routes)
    paths.discard(None)
    # get_option_chain is declared on the concrete adapters (not BaseBroker).
    expected = {
        (BaseBroker, "get_quote"): "/v1/quote/{instrument_id}",
        (BaseBroker, "quote_batch"): "/v1/quotes",
        (BaseBroker, "depth"): "/v1/depth/{instrument_id}",
        (BaseBroker, "history"): "/v1/history/{instrument_id}",
        (BaseBroker, "search"): "/v1/instruments/search",
        (DhanBroker, "get_option_chain"): "/v1/option-chain/{underlying}",
        (UpstoxBroker, "get_option_chain"): "/v1/option-chain/{underlying}",
        (BaseBroker, "future_chain"): "/v1/futures/{underlying}",
        # The account reads are one route: the gateway never places, squares or
        # margin-requests anything, whatever the broker adapter can do.
        (BaseBroker, "get_holdings"): "/v1/portfolio",
        (BaseBroker, "get_positions"): "/v1/portfolio",
        (BaseBroker, "fund_limits"): "/v1/portfolio",
    }
    for (cls, method), route in expected.items():
        assert hasattr(cls, method), f"{cls.__name__}.{method}"
        assert route in paths, route


def test_slow_broker_call_returns_timeout_envelope():
    app, _, upstox = _app(request_timeout=0.2)
    upstox.get_quote = lambda instrument: time.sleep(2)
    with TestClient(app) as client:
        started = time.monotonic()
        response = client.get("/v1/quote/IDX:NIFTY")
        assert time.monotonic() - started < 1.5
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["retryable"] is True
    assert error["message"] == "request timed out"


def test_slow_boot_is_not_bounded_by_request_timeout(monkeypatch):
    import tradex_gateway.app as app_module

    def slow_build(cfg):
        time.sleep(0.5)
        return {"dhan": BrokerRuntime("dhan", FakeBroker("dhan"))}

    monkeypatch.setattr(app_module, "build_runtimes", slow_build)
    monkeypatch.setattr(app_module, "load_local_env", lambda: ())
    app = create_app(gateway_config(request_timeout=0.1, brokers=("dhan",)))
    with TestClient(app) as client:
        assert client.get("/v1/health").status_code == 200


def test_slow_batch_item_gets_timeout_envelope_while_fast_item_returns():
    app, dhan, upstox = _app(request_timeout=1.0)

    def history(instrument, tf, start, end):
        if str(tf.value) != "1m":
            time.sleep(2)
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[make_candle(instrument, end, timeframe=tf)],
            start=start,
            end=end,
        )

    dhan.history_impl = upstox.history_impl = history
    window = {"from": "2026-11-06T09:15:00Z", "to": "2026-11-06T09:16:00Z"}
    with TestClient(app) as client:
        response = client.post(
            "/v1/history/batch",
            json={
                "requests": [
                    {"instrument_id": "IDX:NIFTY", "timeframe": "1m", **window},
                    {"instrument_id": "IDX:NIFTY", "timeframe": "5m", **window},
                ]
            },
        )
    assert response.status_code == 200, response.text
    fast, slow = response.json()
    assert fast["bars"]
    assert slow["error"]["message"] == "request timed out"
    assert slow["error"]["retryable"] is True


def test_quotes_bad_id_is_per_item_error():
    app, _, _ = _app()
    with TestClient(app) as client:
        response = client.post("/v1/quotes", json={"instruments": ["IDX:NIFTY", "bogus"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert "IDX:NIFTY" in body["quotes"]
    assert body["errors"]["bogus"]["code"] == "invalid_request"


def test_quotes_fallback_is_capped():
    app, dhan, upstox = _app(quote_fallback_cap=25)

    def unsupported(instruments):
        raise CapabilityNotSupportedError("quote_batch")

    dhan.quote_batch = upstox.quote_batch = unsupported
    ids = [f"NSE:SYM{i}" for i in range(60)]
    with TestClient(app) as client:
        response = client.post("/v1/quotes", json={"instruments": ids})
    assert response.status_code == 200, response.text
    body = response.json()
    calls = [c for b in (dhan, upstox) for c in b.calls if c[0] == "get_quote"]
    assert len(calls) == 25
    assert len(body["quotes"]) == 25
    assert [e["message"] for e in body["errors"].values()] == [
        "quote_batch unsupported; fallback capped"
    ] * 35


def test_health_detail_requires_api_key_but_liveness_does_not():
    app, _, _ = _app(api_key="secret", allow_anon=False)
    with TestClient(app) as client:
        anon = client.get("/v1/health")
        assert anon.status_code == 200
        assert anon.json() == {"status": "ok", "ready": True}
        keyed = client.get("/v1/health", headers={"X-API-Key": "secret"}).json()
        assert keyed["ready"] is True
        assert [row["name"] for row in keyed["brokers"]] == ["dhan", "upstox", "yahoo"]
        assert "feed" in keyed


def test_non_ascii_api_key_is_401_not_500():
    app, _, _ = _app(api_key="secret", allow_anon=False)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/v1/metrics", headers={"X-API-Key": "é".encode("latin-1")})
    assert r.status_code == 401


def test_news_route_dedupes_and_fails_over_past_broker_without_news():
    from tradex_domain.value_objects import InstrumentId

    app, _, upstox = _app()  # dhan is primary and has no get_news
    tcs, hdfc = (InstrumentId.equity("NSE", s) for s in ("TCS", "HDFCBANK"))
    upstox.get_news = lambda **kw: [
        {"article_link": "a", "heading": "h", "published_time": 1, "instrument_id": tcs},
        {"article_link": "a", "heading": "h", "published_time": 1, "instrument_id": hdfc},
    ]
    with TestClient(app) as client:
        body = client.get("/v1/news", params={"instruments": "NSE:TCS, NSE:HDFCBANK"}).json()
    assert body["broker"] == "upstox"
    assert len(body["items"]) == 1
    assert set(body["items"][0]["instruments"]) == {"NSE:TCS", "NSE:HDFCBANK"}


def test_news_route_requires_instruments():
    app, _, _ = _app()
    with TestClient(app) as client:
        assert client.get("/v1/news").status_code == 400
        assert client.get("/v1/news", params={"instruments": " , "}).status_code == 400


def test_news_route_unsupported_when_no_broker_has_news():
    app, _, _ = _app()
    with TestClient(app) as client:
        resp = client.get("/v1/news", params={"instruments": "NSE:TCS"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "capability_not_supported"


def test_news_route_rejects_out_of_range_page_size():
    app, _, _ = _app()
    with TestClient(app) as client:
        for size in (0, -1, 1000):
            resp = client.get("/v1/news", params={"instruments": "NSE:TCS", "page_size": size})
            assert resp.status_code == 400
            assert resp.json()["error"]["code"] == "invalid_request"


def test_metrics_and_health_expose_the_outbound_budget():
    from tradex_domain.rate_limiting import (
        MultiBucketRateLimiter,
        RateLimitConfig,
        clear_registered_limiters,
        register_limiter,
    )

    clear_registered_limiters()
    cfg = RateLimitConfig(rate_per_second=1000.0, capacity=1000)
    limiter = register_limiter(
        "upstox", MultiBucketRateLimiter(default=cfg, buckets={"quotes": cfg})
    )
    limiter.acquire("quotes")
    app, _, _ = _app()
    try:
        with TestClient(app) as client:
            text = client.get("/metrics").text
            assert "tradex_gateway_budget_upstox_quotes_admitted_total 1" in text
            brokers = client.get("/v1/health").json()["brokers"]
            upstox_row = next(row for row in brokers if row["name"] == "upstox")
            assert upstox_row["budget"]["quotes"]["admitted"] == 1
    finally:
        clear_registered_limiters()


def test_client_id_header_gives_each_caller_its_own_per_minute_cap():
    app, _, _ = _app(rest_per_minute=3)
    with TestClient(app) as client:
        url = "/v1/quote/IDX:NIFTY"
        for _ in range(3):
            assert client.get(url, headers={"X-Client-Id": "renkosup"}).status_code == 200
        limited = client.get(url, headers={"X-Client-Id": "renkosup"})
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "consumer_rate_limited"
        assert client.get(url, headers={"X-Client-Id": "scalper"}).status_code == 200


def _spend_quote_budget(*brokers, retry_after: float = 7.0) -> None:
    """Point each broker's ``get_quote`` at a stand-in that raises the local refusal."""

    def refuse(instrument):
        raise BudgetExhaustedError("budget", retry_after=retry_after)

    for broker in brokers:
        broker.get_quote = refuse


def test_spent_quote_budget_is_429_budget_exhausted_on_the_route():
    app, dhan, upstox = _app()
    _spend_quote_budget(dhan, upstox)
    with TestClient(app) as client:
        response = client.get("/v1/quote/IDX:NIFTY")
    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert error["code"] == "budget_exhausted"
    assert error["retryable"] is True
    assert response.headers.get("Retry-After") is not None


def test_allow_stale_serves_the_snapshot_on_the_route():
    app, dhan, upstox = _app(quote_ttl_seconds=0.0, stale_if_error_seconds=30.0)
    with TestClient(app) as client:
        first = client.get("/v1/quote/IDX:NIFTY")
        assert first.status_code == 200, first.text
        assert first.json()["source"] == "rest"
        assert first.json()["stale"] is False

        _spend_quote_budget(dhan, upstox)
        assert client.get("/v1/quote/IDX:NIFTY").status_code == 429
        served = client.get("/v1/quote/IDX:NIFTY", params={"allow_stale": "true"})
        assert served.status_code == 200, served.text
        body = served.json()
        assert body["stale"] is True
        assert "age_seconds" in body


def _asks(broker) -> list:
    """What an adapter was actually asked, ignoring the shutdown the app performs."""
    return [call for call in broker.calls if call != ("close",)]


def _unbenched(app) -> None:
    for name, runtime in app.state.runtimes.items():
        for capability, row in runtime.health.snapshot().items():
            assert row["available"] is True, (name, capability)
            assert row["last_error"] is None, (name, capability)
            assert row["consecutive_failures"] == 0, (name, capability)


#: ``broker=`` on every surface that takes one. The typo transposes the letters of a
#: runtime that exists, because that is the case the gateway used to get silently
#: wrong. ``POST /v1/history/batch`` carries its pin per item and is tested apart; the
#: WebSocket stream takes no ``broker=`` at all, so there is nothing to refuse there.
_PINNED_ROUTES: list[tuple[str, str, dict[str, str], dict[str, object] | None]] = [
    ("POST", "/v1/quotes", {}, {"instruments": ["NSE:RELIANCE", "IDX:NIFTY"]}),
    ("GET", "/v1/quote/IDX:NIFTY", {}, None),
    ("GET", "/v1/history/IDX:NIFTY", {"timeframe": "1d"}, None),
    ("GET", "/v1/depth/IDX:NIFTY", {}, None),
    ("GET", "/v1/option-chain/IDX:NIFTY", {"expiry": "2026-12-25"}, None),
    ("GET", "/v1/futures/IDX:NIFTY", {}, None),
    ("GET", "/v1/expired/options/IDX:NIFTY", {"expiry": "2026-12-25"}, None),
    ("GET", "/v1/expired/futures/IDX:NIFTY", {"expiry": "2026-12-25"}, None),
    (
        "GET",
        "/v1/expired/candles",
        {"key": "NSE:TCS", "from": "2026-01-01", "to": "2026-02-01"},
        None,
    ),
    ("GET", "/v1/news", {"instruments": "NSE:RELIANCE"}, None),
    # The one door that already told the truth, kept in the table so they stay agreed.
    ("GET", "/v1/portfolio", {}, None),
]


@pytest.mark.parametrize(
    ("method", "path", "query", "body"),
    _PINNED_ROUTES,
    ids=[f"{row[0]} {row[1]}" for row in _PINNED_ROUTES],
)
def test_every_broker_surface_refuses_a_pin_that_names_no_runtime(method, path, query, body):
    """A pin no configured runtime answers to is a 400, at every door, before any call.

    Measured on the live gateway before this rule: ``?broker=dahn`` on ``/v1/quote``
    answered 200 served by **upstox**, and ``?broker=nosuch`` on ``/v1/depth`` answered
    200 too, because ``router.order`` drops a ``preferred`` it cannot find and the
    capability's primary answers instead. The caller read the other broker's book
    believing it had named its own — while ``/v1/portfolio``, the one surface that
    checked the name, returned 400 for the identical request.
    """
    app, dhan, upstox = _app()
    with TestClient(app) as client:
        reply = client.request(method, path, params={**query, "broker": "dahn"}, json=body)
        assert reply.status_code == 400, reply.text
        error = reply.json()["error"]
        assert error["code"] == "invalid_request"
        assert error["message"] == "unknown broker: 'dahn'"
        assert _asks(dhan) == [] and _asks(upstox) == []  # refused before a runtime was picked
        # A caller's typo is not an outage: no failure counter, and nothing to see in
        # ``/v1/health`` for it either, which is the assertion below.
        assert "broker_failures_total" not in app.state.metrics.render()
        assert "no_healthy_broker_total" not in app.state.metrics.render()
    _unbenched(app)


def test_an_unknown_pin_in_a_history_batch_is_that_items_error():
    """The batch has no instrument of its own to route, so each item answers for itself.

    Same verdict and words as the single reads; the unpinned item beside it is still
    served, and the group still answers 200 with a per-item envelope.
    """
    app, dhan, upstox = _app()
    window = {"from": "2026-11-06T09:15:00Z", "to": "2026-11-06T09:16:00Z"}
    with TestClient(app) as client:
        reply = client.post(
            "/v1/history/batch",
            json={
                "requests": [
                    {"instrument_id": "IDX:NIFTY", "timeframe": "1d", "broker": "dahn", **window},
                    {"instrument_id": "IDX:NIFTY", "timeframe": "1d", **window},
                ]
            },
        )
    assert reply.status_code == 200, reply.text
    refused, served = reply.json()
    assert refused["instrument_id"] == "IDX:NIFTY"
    assert refused["error"]["code"] == "invalid_request"
    assert refused["error"]["message"] == "unknown broker: 'dahn'"
    assert "error" not in served, served
    assert _asks(dhan) == []  # the refused pin reached no adapter
    _unbenched(app)


def test_the_unknown_pin_rule_runs_after_the_pin_is_normalized():
    """Refusing an unknown name must not undo the casing rule, or the source verdict.

    ``?broker=DHAN`` is Dhan rather than an unknown name, ``?broker=`` stays the empty
    pin that reads as unpinned, and a source pin keeps its own message — exclusivity is
    compared first, so ``?broker=Yahoo`` on a broker id is told the id is not served by
    yahoo, not that yahoo is no runtime.
    """
    app, dhan, upstox = _app()
    with TestClient(app) as client:
        for spelling in ("dhan", "DHAN", " Dhan "):
            reply = client.get("/v1/quote/IDX:NIFTY", params={"broker": spelling})
            assert reply.status_code == 200, (spelling, reply.text)
            assert reply.json()["broker"] == "dhan", spelling
        assert _asks(upstox) == []

        empty = client.get("/v1/quote/IDX:NIFTY", params={"broker": ""})
        assert empty.status_code == 200, empty.text
        assert empty.json()["broker"] == "upstox"  # the unpinned answer, not a 400

        mis = client.get("/v1/quote/IDX:NIFTY", params={"broker": "Yahoo"})
        assert mis.status_code == 400, mis.text
        assert mis.json()["error"]["message"] == "IDX:NIFTY is not served by yahoo"
