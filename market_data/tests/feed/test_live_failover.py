from __future__ import annotations

import asyncio

from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


def test_hub_degrades_first_then_halts_without_recursing_when_both_feeds_fail():
    """Both brokers failing subscribe must terminate (attempted-set prevents
    infinite recursion), report degraded during the halt grace window, and
    only report halted once the outage is sustained past halt_after_seconds.
    """

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        dhan.fail_subscribe = True
        upstox.fail_subscribe = True
        runtimes = {
            "dhan": BrokerRuntime("dhan", dhan, clock=clock),
            "upstox": BrokerRuntime("upstox", upstox, clock=clock),
        }
        directory = InstrumentDirectory(runtimes)
        config = gateway_config()
        router = MarketDataRouter(config, runtimes, clock=clock)
        hub = LiveHub(config, router, directory, runtimes, clock=clock)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        control: asyncio.Queue = asyncio.Queue()
        hub.add_client("c1", loop, queue, control)
        ack = hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert ack["op"] == "ack"
        # Transient double-failure: degraded (grace window), not halted.
        assert hub.status()["state"] == "degraded"
        # Sustained failure past the threshold: halted is now honest.
        clock.advance(config.halt_after_seconds + 1)
        hub._monitor_cycle()
        assert hub.status()["state"] == "halted"
        hub.stop()

    asyncio.run(scenario())
