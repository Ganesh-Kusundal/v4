"""Regression tests for the market-data routes that were broken at HEAD."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
from tradex_domain.instruments import Equity, Index
from tradex_domain.market import Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.fastapi_app import create_app
from tradex_interfaces.routes import market_data
from tradex_interfaces.routes.deps import get_session


class _Broker:
    def get_quote(self, instrument):
        return Quote(
            instrument=instrument,
            ltp=Price(Decimal("100.5")),
            bid=Price(Decimal("99.95")),
            ask=Price(Decimal("100.05")),
            volume=Quantity(Decimal("123456")),
        )

    def search(self, query):
        return [Equity.of("NSE", "RELIANCE")]


class _Session:
    broker = _Broker()




def test_search_handler_returns_metadata_dicts():
    from tradex_interfaces.contracts import SearchResultItem

    result = asyncio.run(market_data.search_instruments("REL", _Session()))
    assert result == [
        SearchResultItem(
            instrument_id="NSE:RELIANCE",
            symbol="RELIANCE",
            exchange="NSE",
            asset_class="equity",
        )
    ]


def _search(query, *found):
    session = SimpleNamespace(broker=SimpleNamespace(search=lambda _q: list(found)))
    return asyncio.run(market_data.search_instruments(query, session))


def test_search_lists_the_exact_symbol_first_and_at_most_50():
    longer = [Equity.of("NSE", f"ITC{i:02d}") for i in range(60)]
    found = _search(" itc ", *longer, Equity.of("NSE", "ITC"))
    assert found[0].instrument_id == "NSE:ITC"
    assert len(found) == 50


def test_search_order_is_equity_then_nse_then_closest_name():
    found = _search(
        "itc",
        Index.of("IDX", "ITC"),
        Equity.of("BSE", "ITC"),
        Equity.of("NSE", "XITC"),
        Equity.of("NSE", "ITCHOTELS"),
        Equity.of("NSE", "ITC"),
    )
    assert [r.instrument_id for r in found] == [
        "NSE:ITC", "NSE:ITCHOTELS", "NSE:XITC", "BSE:ITC", "IDX:ITC",
    ]


def test_a_failed_search_is_an_error_not_an_empty_list():
    def search(_q):
        raise RuntimeError("no instrument master")

    app = create_app()
    app.dependency_overrides[get_session] = lambda: SimpleNamespace(
        broker=SimpleNamespace(search=search)
    )
    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/api/market/instruments?q=ITC")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal"
    assert "instrument master" not in response.text


def _seed_calls(aggregator_state, bar_time):
    from tradex_interfaces.routes.stream import _apply_bar_seed

    calls = []
    aggregator = SimpleNamespace(
        **aggregator_state,
        seed_last_closed=lambda bar: calls.append(("closed", bar.time)),
        seed_current_bucket=lambda bar, provisional: calls.append(("current", bar.time)),
    )
    _apply_bar_seed(
        aggregator, SimpleNamespace(time=bar_time - 60), SimpleNamespace(time=bar_time), True
    )
    return calls


def test_bar_seed_skips_a_bar_that_already_closed():
    closed = {"is_forming": False, "last_closed_time": 600}
    assert _seed_calls(closed, 600) == []
    assert _seed_calls(closed, 660) == [("closed", 600), ("current", 660)]


def test_stream_module_imports():
    import tradex_interfaces.routes.stream as stream

    assert callable(stream.ws_stream)


def test_batch_quotes_and_live_sync_status_routes():
    app = create_app()
    fake_quotes = SimpleNamespace(
        quotes=lambda ids, broker=None, max_age_seconds=4.0: {
            "quotes": {
                iid: {"instrument": iid, "ltp": 2500.0, "prev_close": 2480.0, "change_pct": 0.8065}
                for iid in ids
            },
            "errors": {},
        }
    )
    app.state.quotes = fake_quotes
    client = TestClient(app)

    resp = client.post(
        "/api/market/quotes/batch",
        json={"instruments": ["NSE:RELIANCE", "NSE:TCS"], "max_age_seconds": 4.0},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 2
    assert body["quotes"]["NSE:RELIANCE"]["ltp"] == 2500.0

    status_resp = client.get("/api/market/live-sync/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["enabled"] is False


def test_live_sync_status_response_defaults_new_fields():
    from tradex_interfaces.routes.surface import LiveSyncStatusResponse

    model = LiveSyncStatusResponse(enabled=False, state="idle")
    assert model.catchup_retry_at is None
    assert model.catchup_in_progress is False
    assert model.catchup_error is None
    assert model.write_error is None
    assert model.quote_error is None
    assert model.bars_pending == 0
    assert model.bars_skipped_incomplete == 0
    assert model.bars_rejected == 0
    assert model.last_quote_error_count == 0


def test_quote_declares_change_pct():
    from tradex_interfaces.routes.surface import MarketQuote
    from tradex_market_data.quotes import quote_payload

    quote = Quote(
        instrument=Equity.of("NSE", "RELIANCE"),
        ltp=Price(Decimal("990")),
        prev_close=Price(Decimal("1003.3")),
    )
    app = create_app()
    app.state.quotes = SimpleNamespace(quote=lambda *a, **k: quote_payload(quote, "dhan"))
    body = TestClient(app).get("/api/market/quotes/NSE:RELIANCE").json()
    assert "change_pct" in MarketQuote.model_fields
    assert body["change_pct"] == round((990 - 1003.3) / 1003.3 * 100, 4)


def test_universe_lists_nifty50():
    client = TestClient(create_app())
    rows = client.get("/api/market/universe/nifty50").json()
    assert len(rows) == 50
    assert all(row["instrument_id"] == f"NSE:{row['symbol']}" for row in rows)
    assert client.get("/api/market/universe/nosuch").status_code == 404
