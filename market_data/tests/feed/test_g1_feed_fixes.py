"""G1 (0009 section 3.3): live feed correctness fixes."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.connector_workers import ConnectorWorkers
from tradex_market_data.feed.hub import FeedState, LiveHub, _BrokerFeed
from tradex_market_data.feed.rebalance_actor import RebalanceActor
from tradex_market_data.feed.router import MarketDataRouter


def _hub(brokers: dict[str, FakeBroker], **cfg):
    clock = FakeClock(1000.0)
    runtimes = {n: BrokerRuntime(n, b, clock=clock) for n, b in brokers.items()}
    config = gateway_config(brokers=tuple(brokers), **cfg)
    hub = LiveHub(
        config,
        MarketDataRouter(config, runtimes, clock=clock),
        InstrumentDirectory(runtimes),
        runtimes,
        clock=clock,
    )
    loop = asyncio.new_event_loop()
    hub.add_client("c1", loop, asyncio.Queue(), asyncio.Queue())
    return hub, runtimes, clock


def test_subscribe_binds_on_current_feed_when_no_broker_is_choosable() -> None:
    dhan = FakeBroker("dhan")
    hub, runtimes, _ = _hub({"dhan": dhan})
    try:
        assert hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)["broker"] == "dhan"
        runtimes["dhan"].health.record_failure("live", 100.0, "x")  # cooling down
        ack = hub.subscribe("c1", ["NSE:NIFTY"], "quote", 5)
        assert ack["broker"] == "dhan"
        assert dhan.quote_sub_calls == 2  # the new instrument reached upstream
        assert hub._feed_state is not FeedState.NO_FEED
    finally:
        hub.stop()


def test_ready_clears_the_halt_clock() -> None:
    hub, _, _ = _hub({"dhan": FakeBroker("dhan")})
    hub._halted_since = 5.0
    hub._set_feed_state(FeedState.READY, "dhan", "ticks_resumed")
    assert hub._halted_since is None
    hub.stop()


def test_first_rebalance_runs_on_the_supervisor_thread() -> None:
    hub, _, _ = _hub({"dhan": FakeBroker("dhan")})
    seen: list[str] = []
    real = hub._rebalance

    def spy():
        seen.append(threading.current_thread().name)
        return real()

    hub._rebalance = spy  # type: ignore[method-assign]
    try:
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert seen and all(n == "gateway-feed-supervisor" for n in seen)
    finally:
        hub.stop()


def test_rebalance_failure_returns_an_error_ack() -> None:
    hub, _, _ = _hub({"dhan": FakeBroker("dhan")})

    def boom():
        raise RuntimeError("boom")

    hub._rebalance = boom  # type: ignore[method-assign]
    try:
        assert hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)["op"] == "error"
    finally:
        hub.stop()


def test_connector_worker_wait_is_bounded() -> None:
    workers = ConnectorWorkers(timeout=0.2)
    release = threading.Event()
    start = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            workers.call_sync("dhan", "quotes", lambda: release.wait(10))
        assert time.monotonic() - start < 2.0
    finally:
        release.set()
        workers.stop_all()


def test_supervisor_rebalance_wait_is_bounded() -> None:
    release = threading.Event()

    class Hub:
        def _rebalance(self):
            release.wait(10)

        def _monitor_cycle(self):
            pass

    sup = RebalanceActor(Hub(), 60.0, timeout=0.2)
    start = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            sup.request_rebalance()
        assert time.monotonic() - start < 2.0
    finally:
        release.set()
        sup.stop()


def test_hung_broker_subscribe_does_not_block_the_ack() -> None:
    dhan = FakeBroker("dhan")
    release = threading.Event()
    dhan.subscribe_quotes = lambda *_a, **_k: release.wait(10)  # type: ignore[method-assign]
    hub, _, _ = _hub({"dhan": dhan}, request_timeout=0.2)
    start = time.monotonic()
    try:
        ack = hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert time.monotonic() - start < 3.0
        assert ack["op"] in {"ack", "error"}
    finally:
        release.set()
        hub.stop()


def test_depth_failure_does_not_fail_over_quotes() -> None:
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def refuse(*_a, **_k):
        raise RuntimeError("depth socket refused")

    dhan.subscribe_depth = refuse  # type: ignore[method-assign]
    dhan.subscribe_depth_30 = refuse  # type: ignore[method-assign]
    hub, runtimes, _ = _hub({"dhan": dhan, "upstox": upstox})
    try:
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        ack = hub.subscribe("c1", ["NSE:NIFTY"], "depth", 5)
        assert ack["broker"] == "dhan"
        assert hub._active == "dhan"
        assert upstox.quote_sub_calls == 0
        assert runtimes["dhan"].health.state("live").consecutive_failures == 0
    finally:
        hub.stop()


def test_feed_stop_releases_by_named_subscription_only() -> None:
    dhan = FakeBroker("dhan")
    hub, runtimes, _ = _hub({"dhan": dhan})
    feed = _BrokerFeed(runtimes["dhan"], hub)
    from gateway_support import equity, index

    a, b = equity(), index()
    feed.sync_quotes({str(a.instrument_id): a})
    feed.sync_quotes({str(a.instrument_id): a, str(b.instrument_id): b})  # 2nd sub
    feed.stop()
    assert None not in dhan.unsubscribe_instruments_subs  # no anonymous release
    released = [c[1] for c in dhan.calls if c[0] == "unsubscribe"]
    assert released == ["dhan-quotes-1", "dhan-quotes-2"]
    hub.stop()


def test_failed_subscribe_leaves_no_client_state_behind() -> None:
    hub, _, _ = _hub({"dhan": FakeBroker("dhan")})

    def boom():
        raise RuntimeError("boom")

    hub._rebalance = boom  # type: ignore[method-assign]
    try:
        assert hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)["op"] == "error"
        client = hub._clients["c1"]
        assert (
            client.subscriptions == {}
            and client.subscription_map == {}
            and client.instruments == {}
        )
    finally:
        hub.stop()
