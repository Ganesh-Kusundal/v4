"""Tearing down one stream must not release another stream's instruments.

``unsubscribe_instruments`` is instrument-wide: it drops a hold in every mode
and cannot name whose. Depth teardown and the failback probe both called it
after ``unsubscribe(sub)`` had already released their own hold, so the second
call landed on the quote feed for the same instrument.
"""

from __future__ import annotations

import asyncio
import threading
import time

from gateway_support import FakeClock, equity, make_quote
from test_breaker_dwell import _client, _hub, _switch_to_upstox


def test_depth_teardown_leaves_the_quote_hold_alone():
    async def scenario() -> None:
        hub, dhan, _upstox = _hub(FakeClock(1000.0), [])
        await _client(hub)
        loop = asyncio.get_running_loop()
        hub.add_client("c2", loop, asyncio.Queue(), asyncio.Queue())
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        hub.subscribe("c2", ["NSE:RELIANCE"], "depth", 5)
        assert dhan.depth_sub_calls == 1

        hub.remove_client("c2")

        assert ("unsubscribe", "dhan-depth-1") in dhan.calls
        assert dhan.unsubscribed == []
        hub.stop()

    asyncio.run(scenario())


def test_probe_cleanup_releases_only_its_own_subscription():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        hub, dhan, _upstox = _hub(clock, [])
        await _client(hub)
        _switch_to_upstox(hub, dhan, clock)
        before = list(dhan.unsubscribed)

        def fire() -> None:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if len(dhan.quote_handlers) >= 2:
                    dhan.quote_handlers[-1](make_quote(equity()))
                    return
                time.sleep(0.01)

        t = threading.Thread(target=fire)
        t.start()
        assert hub._probe_broker("dhan", equity()) is True
        t.join(timeout=5)

        assert dhan.unsubscribed == before
        assert dhan.calls[-1] == ("unsubscribe", "dhan-quotes-2")
        hub.stop()

    asyncio.run(scenario())


def test_quote_removal_names_the_quote_subscription():
    async def scenario() -> None:
        hub, dhan, _upstox = _hub(FakeClock(1000.0), [])
        await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE", "NSE:TCS"], "quote", 5)

        hub.unsubscribe("c1", instrument_ids=["NSE:TCS"])

        assert dhan.unsubscribed == ["NSE:TCS"]
        assert dhan.unsubscribe_instruments_subs == ["dhan-quotes-1"]
        hub.stop()

    asyncio.run(scenario())
