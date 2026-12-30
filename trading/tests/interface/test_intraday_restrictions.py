"""Intraday restrictions endpoint tests (spec 0006 Task 6)."""

from __future__ import annotations

from decimal import Decimal

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_domain.enums import ExchangeId  # noqa: E402
from tradex_domain.instruments import Equity, InstrumentMeta  # noqa: E402
from tradex_domain.value_objects import InstrumentId  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.routes import restrictions as restrictions_route  # noqa: E402
from tradex_market_data.corporate_actions import CorporateAction, CorporateActionStore  # noqa: E402


def _equity(symbol: str, series: str | None) -> Equity:
    extra = {"series": series} if series else {}
    return Equity(
        instrument_id=InstrumentId.equity("NSE", symbol),
        symbol=symbol,
        exchange=ExchangeId.NSE,
        tick_size=Decimal("0.05"),
        lot_size=Decimal(1),
        meta=InstrumentMeta(extra=extra),
    )


class _FakeBroker:
    def __init__(self, instruments: list[Equity]) -> None:
        self._instruments = instruments

    def search(self, q: str) -> list[Equity]:
        wanted = q.strip().upper()
        return [i for i in self._instruments if i.symbol.upper() == wanted]


class _FakeSession:
    def __init__(self, instruments: list[Equity]) -> None:
        self.broker = _FakeBroker(instruments)


@pytest.fixture(autouse=True)
def _store_isolation():
    original = restrictions_route.corporate_action_store
    yield
    restrictions_route.set_corporate_action_store(original)


def _client(instruments: list[Equity]) -> TestClient:
    return TestClient(create_app(session=_FakeSession(instruments)))


class TestRestrictionsEndpoint:
    def test_returns_series_tick_lot_and_ex_dates(self):
        store = CorporateActionStore()
        store.add_typed(
            CorporateAction(
                instrument="NSE:TCS", action_type="SPLIT", ex_date="2026-12-10", ratio=2.0
            )
        )
        restrictions_route.set_corporate_action_store(store)

        resp = _client([_equity("TCS", "EQ")]).get("/api/market/restrictions/NSE:TCS")

        assert resp.status_code == 200
        body = resp.json()
        assert body["symbol"] == "TCS"
        assert body["exchange"] == "NSE"
        assert body["series"] == "EQ"
        assert body["isT2T"] == "no"
        assert body["tickSize"] == 0.05
        assert body["lotSize"] == 1
        assert "2026-12-10" in body["exDates"]
        assert "core" in body["source"]

    @pytest.mark.parametrize("series", ["T", "BE", "BZ", "ST", "SZ"])
    def test_delivery_only_series_maps_yes(self, series):
        resp = _client([_equity("TINY", series)]).get("/api/market/restrictions/NSE:TINY")

        assert resp.status_code == 200
        assert resp.json()["isT2T"] == "yes"

    def test_series_comes_from_the_broker_registry_when_the_instrument_has_none(self):
        """A real broker keeps master-row metadata in its registry and the
        instruments its search returns carry none. Read only the instrument and
        every stock is series-less: T2T "unknown", Gate 3 failed for all."""
        from tradex_domain.wire import InstrumentRegistry

        inst = _equity("SBIN", None)
        session = _FakeSession([inst])
        session.broker.registry = InstrumentRegistry()
        session.broker.registry.register_authoritative(
            inst.instrument_id, "NSE_EQ|INE062A01020", {"series": "EQ"}
        )

        body = TestClient(create_app(session=session)).get(
            "/api/market/restrictions/NSE:SBIN"
        ).json()

        assert body["series"] == "EQ"
        assert body["isT2T"] == "no"

    def test_the_instrument_on_the_asked_exchange_is_read_not_the_first_match(self):
        """HFCL on 2026-12-30: the BSE row came first and its group "A" was served
        as the NSE series, so T2T read "unknown"."""
        bse = Equity(
            instrument_id=InstrumentId.equity("BSE", "HFCL"),
            symbol="HFCL",
            exchange=ExchangeId.BSE,
            tick_size=Decimal("0.05"),
            lot_size=Decimal(1),
            meta=InstrumentMeta(extra={"series": "A"}),
        )

        body = _client([bse, _equity("HFCL", "EQ")]).get("/api/market/restrictions/NSE:HFCL").json()

        assert body["series"] == "EQ"
        assert body["isT2T"] == "no"

    def test_unknown_symbol_is_404(self):
        resp = _client([_equity("TCS", "EQ")]).get("/api/market/restrictions/NSE:NOSUCH")

        assert resp.status_code == 404

    def test_no_session_is_404_not_500(self):
        resp = TestClient(create_app(session=None)).get("/api/market/restrictions/NSE:TCS")

        assert resp.status_code == 404
