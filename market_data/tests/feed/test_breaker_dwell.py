"""Breaker dwell + failback (T37/G12): cooldown expiry alone must not
readmit a primary broker — it needs a successful probe and a dwell window
of proven health, so failback cannot flap back onto a still-dead feed.
"""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime

from gateway_support import FakeBroker, FakeClock, equity, gateway_config, make_quote
from tradex_domain.market_calendar import IST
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
    config = gateway_config(stale_after_seconds=15.0, halt_after_seconds=7200.0)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(
        config, router, directory, runtimes, clock=clock, on_event=events.append,
        wall_clock=lambda: datetime(2026, 12, 10, 11, 0, tzinfo=IST),
    )
    return hub, dhan, upstox


async def _client(hub):
    loop = asyncio.get_running_loop()
    hub.add_client("c1", loop, asyncio.Queue(), asyncio.Queue())


def _switch_to_upstox(hub, dhan, clock):
    hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
    dhan.quote_handlers[-1](make_quote(equity()))
    clock.advance(16)
    hub._monitor_cycle()
    assert hub._active == "upstox"


def test_primary_not_readmitted_on_cooldown_expiry_alone():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events)
        await _client(hub)
        _switch_to_upstox(hub, dhan, clock)
        # dhan's first-failure cooldown (15s) has long expired, but it has
        # proven nothing since: selection must stick with the live broker.
        clock.advance(200)
        choice = hub._choose_broker(5)
        assert choice is not None and choice[0] == "upstox", choice
        hub.stop()

    asyncio.run(scenario())


def test_probe_success_and_dwell_readmits_primary():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, upstox = _hub(clock, events)
        await _client(hub)
        _switch_to_upstox(hub, dhan, clock)
        clock.advance(200)  # cooldown expired; probe due

        def fire_probe_tick() -> None:
            # Fire the probe's temp handler once it registers.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if len(dhan.quote_handlers) >= 2:
                    dhan.quote_handlers[-1](make_quote(equity()))
                    return
                time.sleep(0.01)

        t = threading.Thread(target=fire_probe_tick)
        t.start()
        probed = hub._probe_broker("dhan", equity())
        t.join(timeout=5)
        assert probed is True

        # Dwell not yet satisfied: still sticky on upstox.
        assert hub._choose_broker(5)[0] == "upstox"
        # Dwell satisfied: primary becomes eligible again.
        clock.advance(hub._config.failback_dwell_seconds + 1)
        assert hub._choose_broker(5)[0] == "dhan"
        hub.stop()

    asyncio.run(scenario())
