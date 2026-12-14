"""Generation fencing: superseded sockets must not publish (T35, finding G8).

The only fence in the hub today is `broker_name != self._active` in
`_publish_quote`/`_publish_depth`. That catches a callback from the *other
broker* and misses the case that actually bit during the incident: a callback
from the same broker's **previous stream** — a depth socket that was
unsubscribed and re-opened, or a feed object that a switch replaced. Handlers
outlive their subscription here because the broker keeps a socket-wide handler,
so `unsubscribe(sub)` does not unbind it.

No invented ticks below: every callback is fired by the test through the handler
list the real subscribe call registered.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from gateway_support import (
    FakeBroker,
    FakeClock,
    equity,
    gateway_config,
    make_depth,
    make_quote,
    option,
)
from tradex_domain.market_calendar import IST
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter

STALE_EVENT = "live_stale_callback_total"


_OPEN_WALL = datetime(2026, 12, 10, 11, 0, tzinfo=IST)  # Thu 11:00 IST, NSE open


def _hub(dhan, upstox, clock, events):
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
    }
    config = gateway_config(stale_after_seconds=15.0)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(
        config, router, InstrumentDirectory(runtimes), runtimes, clock=clock,
        on_event=events.append, wall_clock=lambda: _OPEN_WALL,
    )
    return hub


async def _client(hub):
    queue: asyncio.Queue = asyncio.Queue()
    hub.add_client("c1", asyncio.get_running_loop(), queue, asyncio.Queue())
    return queue


def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def _depth_messages(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m.get("op") == "depth"]


def _quote_messages(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m.get("op") == "quote"]


def test_resubscribed_depth_stream_drops_the_superseded_handler():
    """The gap `broker == active` cannot see: same broker, older generation.

    Adding an instrument changes the wanted depth set, so `_stop_depth()` closes
    the socket and a new one opens. The old handler is still bound in the
    adapter, so a late tick from it must not reach the client.
    """

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan = FakeBroker("dhan", universe=[equity(), equity("TATAMOTORS")])
        hub = _hub(dhan, FakeBroker("upstox"), clock, events)
        queue = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "depth", 20)
        assert len(dhan.depth_handlers) == 1
        _drain(queue)

        hub.subscribe("c1", ["NSE:RELIANCE", "NSE:TATAMOTORS"], "depth", 20)
        assert len(dhan.depth_handlers) == 2, "expected a close-then-reopen"
        _drain(queue)

        # A late frame on the superseded depth socket.
        dhan.depth_handlers[0](make_depth(equity(), 20))
        await asyncio.sleep(0)
        assert _depth_messages(_drain(queue)) == [], "stale generation published"
        assert STALE_EVENT in events

        # The live socket still works, so this is fencing and not a mute.
        dhan.depth_handlers[1](make_depth(equity(), 20))
        await asyncio.sleep(0)
        assert len(_depth_messages(_drain(queue))) == 1
        hub.stop()

    asyncio.run(scenario())


def test_a_callback_from_a_feed_replaced_by_a_switch_is_dropped_and_counted():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        stale_handler = dhan.quote_handlers[-1]
        stale_handler(make_quote(equity()))
        await asyncio.sleep(0)
        assert len(_quote_messages(_drain(queue))) == 1

        clock.advance(16)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub._active == "upstox"
        _drain(queue)
        before = events.count(STALE_EVENT)

        # The dead Dhan socket's handler is still bound; its late tick must not
        # be published and must be visible as a drop, not swallowed.
        stale_handler(make_quote(equity(), ltp=999.0))
        await asyncio.sleep(0)
        assert _quote_messages(_drain(queue)) == []
        assert events.count(STALE_EVENT) == before + 1
        hub.stop()

    asyncio.run(scenario())


def test_the_socket_budget_follows_a_switch():
    """Close-before-open: the replaced feed releases before the new one is live."""

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        dhan.quote_handlers[-1](make_quote(equity()))
        assert hub.status()["connections"]["dhan"]["in_use"] == 1
        _drain(queue)

        clock.advance(16)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        connections = hub.status()["connections"]
        assert connections["dhan"]["in_use"] == 0, connections
        assert connections["upstox"]["in_use"] == 1, connections
        hub.stop()

    asyncio.run(scenario())


def test_a_greeks_only_window_delivers_on_the_quote_stream():
    """G14 guard: no adapter binds greeks, so they ride the quote socket.

    Fencing must not turn an unbound subscription kind into a silent feed.
    """

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan = FakeBroker("dhan")
        hub = _hub(dhan, FakeBroker("upstox"), clock, events)
        queue = await _client(hub)
        ack = hub.subscribe("c1", [str(option().instrument_id)], "option_greeks", 5)
        assert ack["op"] == "ack", ack
        assert dhan.quote_handlers, "greeks should have folded into the quote subscription"
        dhan.quote_handlers[-1](make_quote(option()))
        await asyncio.sleep(0)
        assert _quote_messages(_drain(queue)), "greeks window was silenced by fencing"
        assert STALE_EVENT not in events
        assert hub.status()["connections"]["dhan"]["in_use"] == 1
        hub.stop()

    asyncio.run(scenario())
