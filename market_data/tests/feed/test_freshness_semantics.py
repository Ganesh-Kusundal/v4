"""Freshness semantics (T37): tick silence alone must not rotate brokers.

Root cause of the overnight churn (181 switches, counters in the 300s):
quiet/off-hours instruments look exactly like a dead feed to a pure
"all stale" rule. Switching is only eligible when (a) at least one wanted
instrument actually ticked recently (the feed was alive, then went silent)
and (b) at least one wanted market is currently open.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from gateway_support import FakeBroker, FakeClock, equity, gateway_config, make_quote
from tradex_domain.market_calendar import IST
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


def _hub(clock, events, wall):
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    directory = InstrumentDirectory(runtimes)
    config = gateway_config(stale_after_seconds=15.0)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(
        config, router, directory, runtimes, clock=clock,
        on_event=events.append, wall_clock=lambda: wall[0],
    )
    return hub, dhan, upstox


async def _client(hub):
    loop = asyncio.get_running_loop()
    hub.add_client("c1", loop, asyncio.Queue(), asyncio.Queue())


# 2026-12-10 is a Thursday. 11:00 IST = NSE open; 02:00 IST = closed.
_OPEN = datetime(2026, 12, 10, 11, 0, tzinfo=IST)
_CLOSED = datetime(2026, 12, 10, 2, 0, tzinfo=IST)


def test_never_ticked_instruments_never_trigger_a_switch():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        wall = [_OPEN]
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events, wall)
        await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert hub._active == "dhan"
        # No tick ever arrives: silence alone must not rotate brokers or
        # record failures against a feed that may simply be illiquid.
        for _ in range(3):
            clock.advance(120)
            hub._monitor_cycle()
        assert hub._active == "dhan"
        assert hub._runtimes["dhan"].health.state("live").consecutive_failures == 0
        hub.stop()

    asyncio.run(scenario())


def test_market_closed_silence_neither_records_nor_switches():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        wall = [_OPEN]
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events, wall)
        await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        dhan.quote_handlers[-1](make_quote(equity()))
        await asyncio.sleep(0)

        # Market closes: silence is expected, not a broker failure.
        wall[0] = _CLOSED
        clock.advance(120)
        hub._monitor_cycle()
        assert hub._active == "dhan"
        assert hub._runtimes["dhan"].health.state("live").consecutive_failures == 0

        # Market reopens and silence persists with a recent real tick:
        # now the feed is eligible to fail over.
        wall[0] = _OPEN
        clock.advance(20)
        hub._monitor_cycle()
        assert hub._active == "upstox"
        hub.stop()

    asyncio.run(scenario())


def test_recent_real_tick_then_silence_is_eligible_to_switch():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        wall = [_OPEN]
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events, wall)
        await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        dhan.quote_handlers[-1](make_quote(equity()))
        clock.advance(16)
        hub._monitor_cycle()
        assert hub._active == "upstox"
        assert hub._runtimes["dhan"].health.state("live").consecutive_failures == 1
        hub.stop()

    asyncio.run(scenario())
