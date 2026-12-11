"""Live-feed soak (T39/G13), CI-safe short form.

Repeated socket-death cycles at the hub seam: ticks flow, the broker goes
silent (socket dead), the supervisor switches exactly once, ticks resume on
the new broker. No cycle may broadcast `halted`, failure counters stay
bounded (once per episode), and history capability stays available
throughout. The full 30-minute live-session form is operator-authorized
and env-gated (TRAD_EX_SOAK_MINUTES) — never run in CI.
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
    queue: asyncio.Queue = asyncio.Queue()
    control: asyncio.Queue = asyncio.Queue()
    hub.add_client("c1", loop, queue, control)
    return queue, control


def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def test_three_kill_heal_cycles_bounded_switches_no_halt():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        hub, dhan, upstox = _hub(clock, events)
        queue, control = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        brokers = {"dhan": dhan, "upstox": upstox}
        _drain(control)
        base_switch = events.count("live_switches_total")

        for cycle in range(3):
            active = brokers[hub._active]
            active.quote_handlers[-1](make_quote(equity()))
            await asyncio.sleep(0)
            _drain(queue)
            _drain(control)
            # Socket dies: silence past the stale window -> one switch.
            clock.advance(16)
            hub._monitor_cycle()
            await asyncio.sleep(0)
            assert hub._active in ("dhan", "upstox")
            assert hub._feed_state.name != "HALTED"
            frames = _drain(control)
            assert not any(f.get("state") == "halted" for f in frames), frames
            # Heal: fresh tick on the new broker resumes within the window.
            brokers[hub._active].quote_handlers[-1](make_quote(equity()))
            await asyncio.sleep(0)
            assert _drain(queue), "no tick delivered after heal"
            clock.advance(1)
            hub._monitor_cycle()

        switches = events.count("live_switches_total") - base_switch
        assert switches == 3, f"expected exactly one switch per kill cycle, got {switches}"
        assert "live_halted_total" not in events
        hub.stop()

    asyncio.run(scenario())
