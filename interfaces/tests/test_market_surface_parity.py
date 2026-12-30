"""Parity tests for all :8100 market-data routes exposed on :8000 under /api/market/*."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import OHLC, Candle, Depth, HistoricalSeries, Quote
from tradex_domain.value_objects import InstrumentId, Price, Quantity
from tradex_interfaces.fastapi_app import create_app
from tradex_market_data.config import FundamentalsConfig
from tradex_market_data.errors import BudgetExhausted
from tradex_market_data.fundamentals.service import FundamentalsService
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_reactive.bus import ReactiveBus


class _StubRegistry:
    def __init__(self, known: set[str]) -> None:
        self._known = known

    def resolve(self, name: str) -> InstrumentId | None:
        if name == "RELIANCE":
            return InstrumentId.parse("NSE:RELIANCE")
        try:
            iid = InstrumentId.parse(name)
        except ValueError:
            return None
        return iid if str(iid) in self._known else None

    def meta(self, instrument_id: InstrumentId) -> dict[str, Any]:
        if str(instrument_id) in self._known:
            return {"known": True, "tick_size": 0.05, "lot_size": 1}
        return {}


class _StubBroker:
    def __init__(self, *, known: set[str] | None = None) -> None:
        self.registry = _StubRegistry(known or {"NSE:RELIANCE", "NSE:TCS", "IDX:NIFTY"})
        self.capabilities = None
        self.quote_calls: list[str] = []
        self.fail_quotes = False
        self.last_history_args: list[tuple[Any, ...]] = []

    def get_quote(self, instrument: Any) -> Quote:
        iid = str(instrument.instrument_id)
        self.quote_calls.append(iid)
        if self.fail_quotes:
            raise BudgetExhausted("budget spent")
        return Quote(
            instrument=instrument,
            ltp=Price(Decimal("1285.5")),
            bid=Price(Decimal("1285.0")),
            ask=Price(Decimal("1286.0")),
            volume=Quantity(Decimal("5000")),
            timestamp=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
        )

    def quote_batch(self, instruments: list[Any]) -> dict[str, Quote]:
        return {
            str(inst.instrument_id): self.get_quote(inst)
            for inst in instruments
            if str(inst.instrument_id) in self.registry._known
        }

    def history(
        self,
        instrument: Any,
        timeframe: Timeframe,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> HistoricalSeries:
        self.last_history_args.append((str(instrument.instrument_id), timeframe, start, end))
        bar_ts = (end or datetime(2026, 12, 15, 10, 0, tzinfo=UTC)) - timedelta(minutes=1)
        px = Price(Decimal("1280.0"))
        candle = Candle(
            instrument=instrument,
            timeframe=timeframe,
            ohlc=OHLC(open=px, high=px, low=px, close=px),
            volume=Quantity(Decimal("100")),
            timestamp=bar_ts,
        )
        return HistoricalSeries(
            instrument=instrument,
            timeframe=timeframe,
            candles=[candle],
            start=start or bar_ts,
            end=end or bar_ts + timedelta(minutes=1),
        )

    def depth(self, instrument: Any) -> Depth:
        bids = tuple((Price(Decimal(100 - i)), Quantity(Decimal(10 + i))) for i in range(5))
        asks = tuple((Price(Decimal(101 + i)), Quantity(Decimal(10 + i))) for i in range(5))
        return Depth(
            instrument=instrument,
            bids=bids,
            asks=asks,
            timestamp=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
        )

    def expired_contracts(
        self, instrument: Any, expiry_date: date, kind: str
    ) -> list[dict[str, Any]]:
        return [
            {
                "instrument_key": f"{instrument.symbol}|{expiry_date.isoformat()}|{kind}",
                "expiry": expiry_date.isoformat(),
                "kind": kind,
            }
        ]

    def expired_candles(
        self, key: str, interval: str, start: date, end: date
    ) -> list[list[Any]]:
        return [
            ["2026-11-26T09:15:00+00:00", 100.0, 102.0, 99.5, 101.5, 1500.0, 25000.0]
        ]


def _make_app(*, with_bus: bool = False) -> tuple[Any, _StubBroker, ReactiveBus | None]:
    broker = _StubBroker()
    bus = ReactiveBus() if with_bus else None
    session = SimpleNamespace(
        broker=broker,
        broker_id="dhan",
        bus=bus,
    )
    app = create_app(session=session)
    return app, broker, bus


def test_resolve_instrument_happy_and_unknown() -> None:
    app, _, _ = _make_app()
    with TestClient(app) as client:
        ok = client.get("/api/market/instruments/resolve", params={"q": "NSE:RELIANCE"})
        assert ok.status_code == 200
        body = ok.json()
        assert body["instrument_id"] == "NSE:RELIANCE"
        assert body["symbol"] == "RELIANCE"
        assert body["brokers"] == ["dhan"]
        assert body["tick_size"] == 0.05
        assert body["per_broker"]["dhan"] == "NSE:RELIANCE"

        unlisted = client.get("/api/market/instruments/resolve", params={"q": "NSE:NOPE123"})
        assert unlisted.status_code == 200
        assert unlisted.json()["brokers"] == []

        bare = client.get("/api/market/instruments/resolve", params={"q": "RELIANCE"})
        assert bare.status_code == 400
        assert bare.json()["error"]["code"] == "invalid_request"


def test_batch_quotes_and_allow_stale() -> None:
    app, broker, _ = _make_app()
    with TestClient(app) as client:
        # Warm single-quote snapshot, then force upstream budget exhaustion.
        warm = client.get("/api/market/quotes/NSE:RELIANCE")
        assert warm.status_code == 200
        assert warm.json()["ltp"] == 1285.5

        broker.fail_quotes = True
        # Expire fresh TTL so QuoteService has to consult upstream / stale.
        app.state.quotes._snapshots._ttl = 0.0
        stale = client.get("/api/market/quotes/NSE:RELIANCE", params={"allow_stale": "true"})
        assert stale.status_code == 200
        assert stale.json()["stale"] is True
        assert stale.json()["ltp"] == 1285.5

        broker.fail_quotes = False
        batch = client.post(
            "/api/market/quotes",
            json={"instruments": ["NSE:RELIANCE", "NSE:NOPE123"]},
        )
        assert batch.status_code == 200
        payload = batch.json()
        assert payload["quotes"]["NSE:RELIANCE"]["ltp"] == 1285.5
        assert payload["errors"]["NSE:NOPE123"]["code"] == "instrument_not_found"

        empty = client.post("/api/market/quotes", json={"instruments": []})
        assert empty.status_code == 422

        bad_broker = client.get("/api/market/quotes/NSE:RELIANCE", params={"broker": "nope"})
        assert bad_broker.status_code == 400
        assert bad_broker.json()["error"]["code"] == "invalid_request"


def test_history_single_and_batch_parity() -> None:
    app, _, _ = _make_app()
    end = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
    start = end - timedelta(minutes=15)
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)

    with TestClient(app) as client:
        single = client.get(
            "/api/market/history/NSE:RELIANCE",
            params={
                "timeframe": "1m",
                "from": start_ms,
                "to": end_ms,
                "source": "broker",
                "broker": "dhan",
                "fill_gaps": "false",
            },
        )
        assert single.status_code == 200
        s_body = single.json()
        assert s_body["instrument"] == "NSE:RELIANCE"
        assert len(s_body["bars"]) == 1

        batch = client.post(
            "/api/market/history/batch",
            json={
                "fill_gaps": True,
                "requests": [
                    {
                        "instrument": "NSE:RELIANCE",
                        "timeframe": "1m",
                        "from": start_ms,
                        "to": end_ms,
                        "source": "broker",
                    },
                    {
                        "instrument_id": "NSE:TCS",
                        "timeframe": "1m",
                        "from": start.isoformat(),
                        "to": end.isoformat(),
                        "source": "broker",
                    },
                    {
                        "instrument_id": "NSE:NOPE123",
                        "timeframe": "1m",
                        "from": "not-a-timestamp",
                        "to": end.isoformat(),
                    },
                ],
            },
        )
        assert batch.status_code == 200
        items = batch.json()
        assert len(items) == 3
        assert items[0]["instrument"] == "NSE:RELIANCE"
        assert len(items[0]["bars"]) == 1
        assert items[1]["instrument"] == "NSE:TCS"
        assert len(items[1]["bars"]) == 1
        assert items[2]["instrument_id"] == "NSE:NOPE123"
        assert items[2]["error"]["code"] == "invalid_request"


def test_depth_rest_degraded_live_cache_and_bounds() -> None:
    app, _, bus = _make_app(with_bus=True)
    with TestClient(app) as client:
        rest5 = client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 5})
        assert rest5.status_code == 200
        assert rest5.json()["delivered_levels"] == 5
        assert rest5.json()["source"] == "rest"
        assert rest5.json()["degraded"] is False

        rest20 = client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 20})
        assert rest20.status_code == 200
        assert rest20.json()["delivered_levels"] == 5
        assert rest20.json()["degraded"] is True

        assert bus is not None
        inst = Equity.of("NSE", "RELIANCE")
        bids = tuple((Price(Decimal(200 - i)), Quantity(Decimal(5 + i))) for i in range(20))
        asks = tuple((Price(Decimal(201 + i)), Quantity(Decimal(5 + i))) for i in range(20))
        bus.publish(Depth(instrument=inst, bids=bids, asks=asks, timestamp=datetime.now(UTC)))

        live20 = client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 20})
        assert live20.status_code == 200
        assert live20.json()["delivered_levels"] == 20
        assert live20.json()["source"] == "ws_cache"
        assert live20.json()["degraded"] is False

        assert client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 0}).status_code == 400
        assert (
            client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 31}).status_code == 400
        )


def _book(inst: Equity, levels: int) -> Depth:
    return Depth(
        instrument=inst,
        bids=tuple((Price(Decimal(200 - i)), Quantity(Decimal(5 + i))) for i in range(levels)),
        asks=tuple((Price(Decimal(201 + i)), Quantity(Decimal(5 + i))) for i in range(levels)),
        timestamp=datetime.now(UTC),
    )


def _quote_with_book(inst: Equity, levels: int) -> Quote:
    return Quote(
        instrument=inst, ltp=Price(Decimal(200)), depth=_book(inst, levels), provider="upstox"
    )


def test_a_streamed_quote_answers_the_five_level_depth_read() -> None:
    app, _, bus = _make_app(with_bus=True)
    assert bus is not None
    with TestClient(app) as client:
        bus.publish(_quote_with_book(Equity.of("NSE", "RELIANCE"), 5))
        body = client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 5}).json()
        assert body["source"] == "ws_cache"
        assert body["broker"] == "upstox"
        assert body["delivered_levels"] == 5
        assert body["bids"][0] == [200.0, 5.0]


def test_a_quote_book_does_not_replace_a_fresh_deeper_book() -> None:
    app, _, bus = _make_app(with_bus=True)
    assert bus is not None
    inst = Equity.of("NSE", "RELIANCE")
    with TestClient(app) as client:
        bus.publish(_book(inst, 20))
        bus.publish(_quote_with_book(inst, 5))
        body = client.get("/api/market/depth/NSE:RELIANCE", params={"levels": 20}).json()
        assert body["delivered_levels"] == 20


def test_expired_options_futures_and_candles() -> None:
    app, _, _ = _make_app()
    with TestClient(app) as client:
        opts = client.get(
            "/api/market/expired/options/IDX:NIFTY",
            params={"expiry": "2026-11-26"},
        )
        assert opts.status_code == 200
        assert opts.json()["kind"] == "option"
        assert len(opts.json()["contracts"]) == 1

        futs = client.get(
            "/api/market/expired/futures/IDX:NIFTY",
            params={"expiry": "2026-11-26"},
        )
        assert futs.status_code == 200
        assert futs.json()["kind"] == "future"
        assert len(futs.json()["contracts"]) == 1

        candles = client.get(
            "/api/market/expired/candles",
            params={
                "key": "NSE_FO|12345|26-11-2026",
                "interval": "day",
                "from": "2026-11-01",
                "to": "2026-11-26",
            },
        )
        assert candles.status_code == 200
        c_body = candles.json()
        assert c_body["from"] == "2026-11-01"
        assert c_body["to"] == "2026-11-26"
        assert len(c_body["candles"]) == 1
        assert c_body["candles"][0]["oi"] == 25000.0

        bad_date = client.get(
            "/api/market/expired/candles",
            params={"key": "k", "from": "not-a-date", "to": "2026-11-26"},
        )
        assert bad_date.status_code == 400
        assert bad_date.json()["error"]["code"] == "invalid_request"


def test_fundamentals_single_batch_and_disabled(tmp_path: Any) -> None:
    from tradex_domain.fundamentals import FundamentalsSnapshot

    class _StubProvider:
        name = "stub"

        def fetch(self, instrument_ids: list[InstrumentId]) -> list[FundamentalsSnapshot]:
            out: list[FundamentalsSnapshot] = []
            for instrument_id in instrument_ids:
                if str(instrument_id) != "NSE:RELIANCE":
                    continue
                out.append(
                    FundamentalsSnapshot(
                        instrument_id=instrument_id,
                        as_of=date(2026, 12, 1),
                        source="stub",
                        shares_outstanding=1_000_000,
                        float_shares=500_000,
                        sector="Energy",
                    )
                )
            return out

    app, _, _ = _make_app()
    store = FundamentalsStore(tmp_path)
    app.state.fundamentals = FundamentalsService(
        app.state.directory,
        store,
        [_StubProvider()],
        FundamentalsConfig(enabled=True, store_dir=tmp_path),
        quotes=app.state.quotes,
    )
    with TestClient(app) as client:
        single = client.get("/api/market/fundamentals/NSE:RELIANCE")
        assert single.status_code == 200
        s_body = single.json()
        assert s_body["instrument"] == "NSE:RELIANCE"
        assert s_body["fields"]["sector"] == "Energy"
        assert s_body["fields"]["shares_outstanding"] == 1_000_000
        assert s_body["derived"]["market_cap"]["value"] == "1285500000.00"

        bad_field = client.post(
            "/api/market/fundamentals/batch",
            json={"instruments": ["NSE:RELIANCE"], "fields": "not_a_real_field"},
        )
        assert bad_field.status_code == 422
        assert bad_field.json()["error"]["code"] == "unsupported_field"

        batch = client.post(
            "/api/market/fundamentals/batch",
            json={"instruments": ["NSE:RELIANCE", "NSE:NOPE123"]},
        )
        assert batch.status_code == 200
        items = batch.json()["items"]
        assert items[0]["instrument"] == "NSE:RELIANCE"
        assert items[0]["fields"]["sector"] == "Energy"
        assert items[1]["instrument"] == "NSE:NOPE123"
        assert items[1]["error"]["code"] == "instrument_not_found"

        app.state.fundamentals = None
        disabled = client.get("/api/market/fundamentals/NSE:RELIANCE")
        assert disabled.status_code == 503
        assert disabled.json()["error"]["code"] == "fundamentals_unavailable"


def test_unwired_session_returns_503() -> None:
    app = create_app(None)
    with TestClient(app) as client:
        assert (
            client.get("/api/market/instruments/resolve", params={"q": "RELIANCE"}).status_code
            == 503
        )
        assert (
            client.post("/api/market/quotes", json={"instruments": ["NSE:RELIANCE"]}).status_code
            == 503
        )
        assert client.post(
            "/api/market/history/batch",
            json={"requests": [{"instrument": "NSE:RELIANCE"}]},
        ).status_code == 503
        assert client.get("/api/market/depth/NSE:RELIANCE").status_code == 503
        assert client.get(
            "/api/market/expired/options/IDX:NIFTY", params={"expiry": "2026-11-26"}
        ).status_code == 503
        assert client.get(
            "/api/market/expired/futures/IDX:NIFTY", params={"expiry": "2026-11-26"}
        ).status_code == 503
        assert client.get(
            "/api/market/expired/candles",
            params={"key": "k", "from": "2026-11-01", "to": "2026-11-26"},
        ).status_code == 503
        assert client.get("/api/market/fundamentals/NSE:RELIANCE").status_code == 503
        assert client.post(
            "/api/market/fundamentals/batch",
            json={"instruments": ["NSE:RELIANCE"]},
        ).status_code == 503
