"""FeedSupervisor FSM (T33): explicit states, single transition authority.

The hub's client-visible broadcasts must be *derived* from FSM transitions:
each state change broadcasts exactly once (repeated no-feed retries do not
spam degraded frames), and `status()` reports the FSM state.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from gateway_support import FakeBroker, FakeClock, equity, gateway_config, make_quote
from tradex_domain.market_calendar import IST
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.hub import FeedState, LiveHub
from tradex_market_data.feed.router import MarketDataRouter

_OPEN_WALL = datetime(2026, 12, 10, 11, 0, tzinfo=IST)  # Thu 11:00 IST, NSE open


def _hub(clock, events):
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    directory = InstrumentDirectory(runtimes)
    config = gateway_config(stale_after_seconds=15.0)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(
        config, router, directory, runtimes, clock=clock, on_event=events.append,
        wall_clock=lambda: _OPEN_WALL,
    )
    return hub, dhan, upstox


async def _client(hub):
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    control: asyncio.Queue = asyncio.Queue()
    hub.add_client("c1", loop, queue, control)
    return queue, control


def _drain(queue: asyncio.Queue) -> list[dict]:
    """Status/gap frames ride the control queue; data frames the data queue."""
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def _drain_status(control: asyncio.Queue) -> list[dict]:
    return _drain(control)


def test_fsm_tracks_full_lifecycle_and_broadcasts_once_per_transition():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, _upstox = _hub(clock, events)
        queue, control = await _client(hub)
        assert hub._feed_state is FeedState.INIT

        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        await asyncio.sleep(0)
        assert hub._feed_state is FeedState.READY
        msgs = _drain_status(control)
        states = [m.get("state") for m in msgs if m.get("op") == "status"]
        assert states == ["switching", "ready"], msgs

        dhan.quote_handlers[-1](make_quote(equity()))
        clock.advance(16)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub._feed_state is FeedState.READY  # switched to upstox, baseline reset
        _drain(queue)

        hub.unsubscribe("c1")
        await asyncio.sleep(0)
        assert hub._feed_state is FeedState.INIT
        assert hub.status()["state"] == "halted"
        hub.stop()

    asyncio.run(scenario())


def test_no_feed_retries_do_not_rebroadcast_degraded():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, upstox = _hub(clock, events)
        dhan.fail_subscribe = True
        upstox.fail_subscribe = True
        queue, control = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        await asyncio.sleep(0)
        msgs = _drain_status(control)
        degraded = [m for m in msgs if m.get("state") == "degraded"]
        assert len(degraded) == 1, msgs
        assert hub._feed_state is FeedState.NO_FEED

        # Repeated monitor retries inside the grace window stay silent.
        for _ in range(3):
            clock.advance(20)
            hub._monitor_cycle()
            await asyncio.sleep(0)
        msgs = _drain_status(control)
        assert not any(m.get("state") == "degraded" for m in msgs), msgs
        hub.stop()

    asyncio.run(scenario())
