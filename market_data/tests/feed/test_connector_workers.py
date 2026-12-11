"""Connector workers (T36/G2): broker socket I/O off the supervisor thread.

G2 was: `_switch_lock` held across `old_feed.stop()` + `_sync_feed`
(broker subscribe calls). The fence that matters: while a slow subscribe
is in flight on a worker, the switch lock is free for other threads —
the lock guards pointer swaps only, never network I/O.
"""

from __future__ import annotations

import asyncio
import threading
import time

from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


class SlowSubscribeBroker(FakeBroker):
    def __init__(self, name="dhan", delay=0.6):
        super().__init__(name)
        self._delay = delay
        self.subscribe_started = threading.Event()

    def subscribe_quotes(self, instruments, handler):
        self.subscribe_started.set()
        time.sleep(self._delay)
        return super().subscribe_quotes(instruments, handler)


def test_switch_lock_not_held_during_broker_subscribe_io():
    clock = FakeClock(1000.0)
    events: list[str] = []
    dhan = SlowSubscribeBroker()
    runtimes = {"dhan": BrokerRuntime("dhan", dhan, clock=clock)}
    config = gateway_config(max_subscriptions=100)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(
        config, router, InstrumentDirectory(runtimes), runtimes, clock=clock,
        on_event=events.append,
    )

    async def finish_asserts() -> None:
        loop = asyncio.get_running_loop()
        hub.add_client("c1", loop, asyncio.Queue(), asyncio.Queue())
        result: dict = {}

        def _subscribe() -> None:
            result["ack"] = hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)

        t = threading.Thread(target=_subscribe)
        t.start()
        # Wait until the slow subscribe is definitely in flight on a worker.
        assert dhan.subscribe_started.wait(timeout=5)
        acquired = hub._switch_lock.acquire(timeout=0.2)
        try:
            assert acquired, "_switch_lock held across broker subscribe I/O (G2)"
        finally:
            if acquired:
                hub._switch_lock.release()
        t.join(timeout=10)
        assert not t.is_alive()
        assert result["ack"]["op"] == "ack"
        assert hub._active == "dhan"
        hub.stop()

    asyncio.run(finish_asserts())
