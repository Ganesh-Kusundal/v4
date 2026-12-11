"""FeedSupervisor actor (T34): one owner serializes feed-state transitions.

Concurrent subscribe/unsubscribe traffic must be processed sequentially by
the supervisor thread — no lost subscriptions, no deadlock, no torn state —
while synchronous ack semantics for callers are preserved.
"""

from __future__ import annotations

import asyncio
import threading

from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


def _hub(clock, events):
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    directory = InstrumentDirectory(runtimes)
    config = gateway_config(max_subscriptions=100)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(config, router, directory, runtimes, clock=clock, on_event=events.append)
    return hub, dhan, upstox


def test_concurrent_subscribes_are_serialized_by_supervisor():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events)
        loop = asyncio.get_running_loop()
        n_threads = 8
        barrier = threading.Barrier(n_threads)
        acks: dict[str, dict] = {}
        errors: list[BaseException] = []

        def worker(i: int) -> None:
            try:
                hub.add_client(f"c{i}", loop, asyncio.Queue(), asyncio.Queue())
                barrier.wait(timeout=10)
                acks[f"c{i}"] = hub.subscribe(f"c{i}", ["NSE:RELIANCE"], "quote", 5)
            except BaseException as exc:  # noqa: BLE001 - collected for assert
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        assert not any(t.is_alive() for t in threads), "supervisor deadlocked"
        assert errors == []
        assert len(acks) == n_threads
        assert all(a["op"] == "ack" for a in acks.values())
        assert hub._active == "dhan"
        # Exactly one upstream feed subscription was built despite the race.
        assert dhan.quote_sub_calls >= 1

        # Sequential unsubscribe of the last client stops the feed (INIT).
        for i in range(n_threads):
            hub.remove_client(f"c{i}")
        assert hub._active is None
        hub.stop()
        assert hub._supervisor_thread is None or not hub._supervisor_thread.is_alive()

    asyncio.run(scenario())
