from __future__ import annotations

import dataclasses
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from gateway_support import (
    FakeBroker,
    FakeClock,
    gateway_config,
    index,
    make_depth,
    make_quote,
)
from tradex_domain.errors import BudgetExhaustedError, CapabilityNotSupportedError, RateLimitError
from tradex_domain.instruments import Future, Option
from tradex_domain.value_objects import Price
from tradex_market_data.aggregator import SessionBarAggregator
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import BudgetExhausted, NoHealthyBroker
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.feed.snapshots import QuoteSnapshots
from tradex_market_data.feed.tape import TapeRecorder
from tradex_market_data.history import to_epoch_ms
from tradex_market_data.quotes import (
    CachedDepth,
    ChainService,
    DepthService,
    QuoteService,
    quote_payload,
)
from tradex_reactive.bus import ReactiveBus


def _setup(*brokers: FakeBroker):
    runtimes = {broker.name: BrokerRuntime(broker.name, broker) for broker in brokers}
    config = gateway_config()
    directory = InstrumentDirectory(runtimes)
    router = MarketDataRouter(config, runtimes)
    return directory, router


def _batch_recording_then_failing(broker: FakeBroker, error: Exception):
    """A ``quote_batch`` stand-in that records the attempt, then raises."""
    record = broker.quote_batch

    def fail(instruments):
        record(instruments)
        raise error

    return fail


def _quote_recording_then_failing(broker: FakeBroker, error: Exception):
    """A ``get_quote`` stand-in that records the attempt, then raises."""
    record = broker.get_quote

    def fail(instrument):
        record(instrument)
        raise error

    return fail


def test_quote_payload_keeps_an_unknown_trade_time_unknown():
    quote = dataclasses.replace(make_quote(index()), timestamp=None)
    assert quote_payload(quote, "dhan")["ts"] is None


def test_bus_readers_survive_a_quote_without_a_time(tmp_path, monkeypatch):
    quote = dataclasses.replace(make_quote(index()), timestamp=None)
    bars = []
    aggregator = SessionBarAggregator(
        ReactiveBus(), [quote.instrument], publish_forming=True, on_bar_frame=bars.append,
    )
    aggregator._on_quote(quote)  # called directly: the bus logs and hides an error
    assert bars == []  # no time, no bar

    monkeypatch.setenv("TRADEX_RECORD_TAPE", "1")
    path = tmp_path / "tape-dhan.jsonl"
    with TapeRecorder(path, broker="dhan") as recorder:
        recorder.record(quote)
    assert json.loads(path.read_text())["ts"].endswith("+05:30")  # receive time


def test_quote_and_batch_shapes():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    quotes = QuoteService(directory, router)
    single = quotes.quote("IDX:NIFTY")
    assert single["instrument"] == "IDX:NIFTY"
    assert single["broker"] == "upstox"
    batch = quotes.quotes(["IDX:NIFTY"])
    assert "IDX:NIFTY" in batch["quotes"]
    assert batch["errors"] == {}


def test_quote_payload_carries_the_broker_prev_close():
    upstox = FakeBroker("upstox")
    upstox.quote_value = dataclasses.replace(
        make_quote(index()), prev_close=Price(Decimal("2490.5"))
    )
    directory, router = _setup(FakeBroker("dhan"), upstox)
    quotes = QuoteService(directory, router)
    assert quotes.quote("IDX:NIFTY")["prev_close"] == 2490.5
    assert quotes.quotes(["IDX:NIFTY"])["quotes"]["IDX:NIFTY"]["prev_close"] == 2490.5


def test_quote_payload_prev_close_is_null_when_the_broker_omits_it():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    payload = QuoteService(directory, router).quote("IDX:NIFTY")
    assert payload["prev_close"] is None


def test_quote_batch_outage_does_not_fan_out():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    dhan.quote_batch = _batch_recording_then_failing(dhan, RateLimitError("429"))
    upstox.quote_batch = _batch_recording_then_failing(upstox, RateLimitError("429"))
    directory, router = _setup(dhan, upstox)
    quotes = QuoteService(directory, router)
    with pytest.raises(NoHealthyBroker):
        quotes.quotes(["IDX:NIFTY"])
    for broker in (dhan, upstox):
        # Both brokers were attempted and neither fell back to singles.
        assert any(call[0] == "quote_batch" for call in broker.calls)
        assert all(call[0] != "get_quote" for call in broker.calls)


def test_quote_batch_capability_gap_still_fans_out():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    for broker in (dhan, upstox):
        broker.quote_batch = _batch_recording_then_failing(
            broker, CapabilityNotSupportedError("batch unsupported")
        )
    # The quotes primary cannot answer singles either, so the per-instrument
    # fallback has to keep going and touch both adapters.
    upstox.get_quote = _quote_recording_then_failing(
        upstox, CapabilityNotSupportedError("quotes unsupported")
    )
    directory, router = _setup(dhan, upstox)
    quotes = QuoteService(directory, router)
    result = quotes.quotes(["IDX:NIFTY"])
    assert isinstance(result, dict)
    assert "IDX:NIFTY" in result["quotes"]
    for broker in (dhan, upstox):
        assert any(call[0] == "get_quote" for call in broker.calls)


def test_depth_degrades_when_rest_cannot_deliver():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    depth = DepthService(directory, router)
    shallow = depth.depth("IDX:NIFTY", 5)
    assert shallow["delivered_levels"] == 5
    assert shallow["degraded"] is False
    deep = depth.depth("IDX:NIFTY", 10)
    assert deep["delivered_levels"] == 5
    assert deep["degraded"] is True


def test_depth_uses_live_cache_for_deep_books():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    cached = CachedDepth(
        depth=make_depth(directory.resolve("IDX:NIFTY").instrument, levels=20),
        broker="dhan",
        received_at=datetime.now(UTC),
    )
    depth = DepthService(directory, router, live_depth=lambda _: cached)
    result = depth.depth("IDX:NIFTY", 10)
    assert result["source"] == "ws_cache"
    assert result["delivered_levels"] == 10
    assert result["degraded"] is False


def _five_level_service(directory, router, *, age_seconds: float) -> DepthService:
    cached = CachedDepth(
        depth=make_depth(directory.resolve("IDX:NIFTY").instrument, levels=5),
        broker="dhan",
        received_at=datetime.now(UTC) - timedelta(seconds=age_seconds),
    )
    return DepthService(directory, router, live_depth=lambda _: cached)


def test_five_level_read_is_answered_from_the_streamed_book():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    directory, router = _setup(dhan, upstox)
    result = _five_level_service(directory, router, age_seconds=1).depth("IDX:NIFTY", 5)
    assert result["source"] == "ws_cache"
    assert result["delivered_levels"] == 5
    assert result["degraded"] is False
    assert [call for broker in (dhan, upstox) for call in broker.calls if call[0] == "depth"] == []


def test_five_level_read_asks_the_broker_when_the_streamed_book_is_old():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    result = _five_level_service(directory, router, age_seconds=6).depth("IDX:NIFTY", 5)
    assert result["source"] == "rest"
    assert result["delivered_levels"] == 5


def test_a_pinned_broker_is_not_answered_from_another_brokers_book():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    service = _five_level_service(directory, router, age_seconds=1)
    assert service.depth("IDX:NIFTY", 5, broker="dhan")["source"] == "ws_cache"
    pinned = service.depth("IDX:NIFTY", 5, broker="upstox")
    assert (pinned["source"], pinned["broker"]) == ("rest", "upstox")


def test_depth_freshness_uses_receipt_time_not_exchange_timestamp():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    illiquid = dataclasses.replace(
        make_depth(directory.resolve("IDX:NIFTY").instrument, levels=20),
        timestamp=datetime.now(UTC) - timedelta(hours=1),
    )
    cached = CachedDepth(depth=illiquid, broker="dhan", received_at=datetime.now(UTC))
    service = DepthService(directory, router, live_depth=lambda _: cached)
    result = service.depth("IDX:NIFTY", 10)
    assert result["source"] == "ws_cache"
    assert result["ts"] == to_epoch_ms(illiquid.timestamp)


def test_depth_cache_older_than_ttl_falls_back_to_rest():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    cached = CachedDepth(
        depth=make_depth(directory.resolve("IDX:NIFTY").instrument, levels=20),
        broker="dhan",
        received_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    service = DepthService(
        directory,
        router,
        live_depth=lambda _: cached,
        live_depth_ttl=5.0,
    )
    result = service.depth("IDX:NIFTY", 10)
    assert result["source"] == "rest"
    assert result["degraded"] is True


def test_depth_cache_with_naive_receipt_time_falls_back_to_rest():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    cached = CachedDepth(
        depth=make_depth(directory.resolve("IDX:NIFTY").instrument, levels=20),
        broker="dhan",
        received_at=datetime(2026, 11, 6, 9, 15),
    )
    service = DepthService(
        directory,
        router,
        live_depth=lambda _: cached,
        live_depth_ttl=5.0,
    )
    result = service.depth("IDX:NIFTY", 10)
    assert result["source"] == "rest"
    assert result["degraded"] is True


def test_depth_cache_with_future_receipt_time_falls_back_to_rest():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    cached = CachedDepth(
        depth=make_depth(directory.resolve("IDX:NIFTY").instrument, levels=20),
        broker="dhan",
        received_at=datetime.now(UTC) + timedelta(minutes=1),
    )
    service = DepthService(
        directory,
        router,
        live_depth=lambda _: cached,
        live_depth_ttl=5.0,
    )
    result = service.depth("IDX:NIFTY", 10)
    assert result["source"] == "rest"
    assert result["degraded"] is True


def test_option_chain_defaults_to_nearest_expiry_and_caches():
    dhan = FakeBroker("dhan")
    expiry = date.today() + timedelta(days=7)
    dhan.universe = [
        Option.of("NFO", "NIFTY", expiry, 25000, "CE"),
        Option.of("NFO", "NIFTY", expiry, 25000, "PE"),
    ]
    directory, router = _setup(dhan, FakeBroker("upstox"))
    chain_service = ChainService(directory, router, QuoteService(directory, router))
    first = chain_service.option_chain("IDX:NIFTY")
    second = chain_service.option_chain("IDX:NIFTY")
    assert first["expiry"] == expiry.isoformat()
    assert first["strikes"][0]["ce"]["instrument_id"].endswith(":CE")
    assert second["cached"] is True
    assert sum(1 for call in dhan.calls if call[0] == "option_chain") == 1


def test_option_chain_exposes_all_directory_expiries_on_single_expiry_broker_response():
    near = date.today()
    next_exp = date.today() + timedelta(days=7)
    far_exp = date.today() + timedelta(days=14)
    dhan = FakeBroker("dhan")
    dhan.universe = [
        Option.of("NFO", "NIFTY", near, 25000, "CE"),
        Option.of("NFO", "NIFTY", near, 25000, "PE"),
        Option.of("NFO", "NIFTY", next_exp, 25000, "CE"),
        Option.of("NFO", "NIFTY", far_exp, 25000, "PE"),
    ]
    directory, router = _setup(dhan, FakeBroker("upstox"))
    chain_service = ChainService(directory, router, QuoteService(directory, router))
    result = chain_service.option_chain("IDX:NIFTY")
    assert result["expiry"] == near.isoformat()
    assert result["expiries"] == [near.isoformat(), next_exp.isoformat(), far_exp.isoformat()]


def test_option_chain_retries_with_none_expiry_when_nearest_expiry_empty():
    from decimal import Decimal

    from tradex_domain.market import Price
    from tradex_domain.options import Expiry, OptionChain, OptionPair

    dhan = FakeBroker("dhan")
    stale_expiry = date.today()
    live_expiry = date.today() + timedelta(days=28)
    dhan.universe = [
        Option.of("MCX", "CRUDEOIL", stale_expiry, 7900, "CE"),
        Option.of("MCX", "CRUDEOIL", stale_expiry, 7900, "PE"),
    ]
    directory, router = _setup(dhan, FakeBroker("upstox"))

    def fake_chain(underlying, exp=None, **_kw):
        dhan.calls.append(("option_chain", str(underlying.instrument_id), exp))
        if exp is not None:
            return OptionChain(underlying=underlying)
        ce = Option.of("MCX", "CRUDEOIL", live_expiry, 7900, "CE")
        pe = Option.of("MCX", "CRUDEOIL", live_expiry, 7900, "PE")
        pair = OptionPair(call=ce, put=pe, strike=Price(value=Decimal("7900")))
        expiries = (Expiry(underlying=underlying, expiry_date=live_expiry, pairs=(pair,)),)
        return OptionChain(underlying=underlying, _expiries=expiries)

    dhan.get_option_chain = fake_chain
    chain_service = ChainService(directory, router, QuoteService(directory, router))
    res = chain_service.option_chain("MCX:CRUDEOIL")
    assert res["expiry"] == live_expiry.isoformat()
    assert stale_expiry.isoformat() not in res["expiries"]
    assert res["expiries"][0] == live_expiry.isoformat()
    assert len(res["strikes"]) == 1


def test_chain_enrichment_prefers_the_chain_broker():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    expiry = date.today() + timedelta(days=7)
    dhan.universe = [
        Option.of("NFO", "NIFTY", expiry, 25000, "CE"),
        Option.of("NFO", "NIFTY", expiry, 25000, "PE"),
    ]
    directory, router = _setup(dhan, upstox)
    chain_service = ChainService(directory, router, QuoteService(directory, router))
    result = chain_service.option_chain("IDX:NIFTY", live=True)
    assert result["live"] is True
    assert any(call[0] == "quote_batch" for call in dhan.calls)
    assert not any(call[0] == "quote_batch" for call in upstox.calls)


def test_futures_are_master_derived():
    dhan = FakeBroker("dhan")
    expiry = date.today() + timedelta(days=30)
    dhan.futures = [Future.of("NFO", "NIFTY", expiry)]
    directory, router = _setup(dhan, FakeBroker("upstox"))
    chain_service = ChainService(directory, router, QuoteService(directory, router))
    result = chain_service.futures("IDX:NIFTY")
    assert result["futures"][0]["expiry"] == expiry.isoformat()


def test_chain_and_futures_expose_tick_size_spread_and_front_first():
    expiry = date.today() + timedelta(days=7)
    near = Future.of("NFO", "NIFTY", date.today() + timedelta(days=17))
    far = Future.of("NFO", "NIFTY", date.today() + timedelta(days=47))
    ce = Option.of("NFO", "NIFTY", expiry, 25000, "CE")
    dhan = FakeBroker("dhan")
    dhan.universe = [ce, Option.of("NFO", "NIFTY", expiry, 25000, "PE")]
    dhan.futures = [far, near]
    dhan.registry.tick_sizes = {str(ce.instrument_id): "0.05", str(near.instrument_id): "0.1"}
    directory, router = _setup(dhan, FakeBroker("upstox"))
    chain_service = ChainService(directory, router, QuoteService(directory, router))

    leg = chain_service.option_chain("IDX:NIFTY", live=True)["strikes"][0]
    assert leg["ce"]["tick_size"] == 0.05
    assert leg["pe"]["tick_size"] is None  # unknown stays unknown, never a guess
    # Live quotes overlay ltp/oi/volume only — no bid/ask, no greeks.
    assert leg["ce"]["ltp"] == 100.0
    assert leg["ce"]["oi"] == 500.0
    assert leg["ce"]["volume"] == 1000.0
    assert "bid" not in leg["ce"] and "ask" not in leg["ce"]

    futures = chain_service.futures("IDX:NIFTY")["futures"]
    assert [item["expiry"] for item in futures] == [near.expiry.isoformat(), far.expiry.isoformat()]
    assert futures[0]["tick_size"] == 0.1
    assert directory.search("NIFTY", asset_class="option")[0]["tick_size"] == 0.05


def test_option_chain_and_futures_include_lot_size():
    expiry = date.today() + timedelta(days=7)
    future = Future.of("NFO", "NIFTY", date.today() + timedelta(days=17))
    ce = Option.of("NFO", "NIFTY", expiry, 25000, "CE")
    pe = Option.of("NFO", "NIFTY", expiry, 25000, "PE")
    dhan = FakeBroker("dhan")
    dhan.futures = [future]
    dhan.registry.lot_sizes = {
        str(ce.instrument_id): 75,
        str(pe.instrument_id): 75,
        str(future.instrument_id): 50,
    }
    directory, router = _setup(dhan, FakeBroker("upstox"))
    chain_service = ChainService(directory, router, QuoteService(directory, router))

    chain = chain_service.option_chain("IDX:NIFTY")
    assert chain["strikes"][0]["ce"]["lot_size"] == 75
    assert chain["strikes"][0]["pe"]["lot_size"] == 75

    futures = chain_service.futures("IDX:NIFTY")
    assert futures["futures"][0]["lot_size"] == 50


def test_quote_within_ttl_is_served_from_the_snapshot():
    upstox = FakeBroker("upstox")
    directory, router = _setup(FakeBroker("dhan"), upstox)
    clock = FakeClock()
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    )
    first = quotes.quote("IDX:NIFTY")
    assert quotes.quote("IDX:NIFTY") is first
    assert [call[0] for call in upstox.calls] == ["get_quote"]
    clock.advance(1.5)
    assert quotes.quote("IDX:NIFTY") is not first
    assert [call[0] for call in upstox.calls] == ["get_quote", "get_quote"]


def test_quote_snapshot_names_its_source_and_is_not_stale():
    directory, router = _setup(FakeBroker("dhan"), FakeBroker("upstox"))
    payload = QuoteService(directory, router).quote("IDX:NIFTY")
    assert payload["source"] == "rest"
    assert payload["stale"] is False


def test_explicit_broker_bypasses_the_snapshot():
    upstox = FakeBroker("upstox")
    directory, router = _setup(FakeBroker("dhan"), upstox)
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=60.0, max_stale=60.0)
    )
    quotes.quote("IDX:NIFTY")
    quotes.quote("IDX:NIFTY", "upstox")
    assert [call[0] for call in upstox.calls] == ["get_quote", "get_quote"]


def test_stale_quote_is_served_only_on_request_when_budget_is_spent():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    directory, router = _setup(dhan, upstox)
    clock = FakeClock()
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    )
    quotes.quote("IDX:NIFTY")
    clock.advance(5.0)
    # Both brokers must refuse, or the router would fail over to the healthy one.
    for broker in (dhan, upstox):
        broker.get_quote = _quote_recording_then_failing(
            broker, BudgetExhaustedError("budget", retry_after=9.0)
        )
    with pytest.raises(BudgetExhausted):
        quotes.quote("IDX:NIFTY")
    stale = quotes.quote("IDX:NIFTY", allow_stale=True)
    assert stale["stale"] is True
    assert stale["age_seconds"] == 5.0
    clock.advance(26.0)
    with pytest.raises(BudgetExhausted):
        quotes.quote("IDX:NIFTY", allow_stale=True)


def test_quotes_batch_reuses_fresh_snapshots_within_max_age():
    upstox = FakeBroker("upstox")
    directory, router = _setup(FakeBroker("dhan"), upstox)
    clock = FakeClock()
    quotes = QuoteService(
        directory, router, snapshots=QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    )
    first = quotes.quotes(["IDX:NIFTY"], max_age_seconds=4.0)
    assert "IDX:NIFTY" in first["quotes"]
    assert len(upstox.calls) == 1

    clock.advance(2.0)  # older than ttl=1s, still within max_age_seconds=4s
    second = quotes.quotes(["IDX:NIFTY"], max_age_seconds=4.0)
    assert "IDX:NIFTY" in second["quotes"]
    assert len(upstox.calls) == 1  # served from snapshot cache without a broker call

    clock.advance(3.0)  # total 5s > max_age_seconds=4s -> refreshes via broker
    third = quotes.quotes(["IDX:NIFTY"], max_age_seconds=4.0)
    assert "IDX:NIFTY" in third["quotes"]
    assert len(upstox.calls) == 2
