"""Live-feed stability: anti-thrash rotation, delayed halt, structured logs.

Deterministic harness: FakeClock drives the hub, the router and both broker
health books, so monitor cycles are stepped explicitly instead of sleeping.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging

from tradex_domain.market_calendar import IST
from gateway_support import FakeBroker, FakeClock, equity, gateway_config, make_quote
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


_OPEN_WALL = datetime(2026, 12, 10, 11, 0, tzinfo=IST)  # Thu 11:00 IST, NSE open


def _hub(fake_dhan, fake_upstox, clock, events, **config_overrides):
    runtimes = {
        "dhan": BrokerRuntime("dhan", fake_dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", fake_upstox, clock=clock),
    }
    directory = InstrumentDirectory(runtimes)
    config = gateway_config(stale_after_seconds=15.0, **config_overrides)
    router = MarketDataRouter(config, runtimes, clock=clock)
    hub = LiveHub(config, router, directory, runtimes, clock=clock, on_event=events.append, wall_clock=lambda: _OPEN_WALL)
    return hub


async def _client(hub):
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    control: asyncio.Queue = asyncio.Queue()
    hub.add_client("c1", loop, queue, control)
    return queue


def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def test_stale_switch_does_not_rotate_back_while_new_feed_warms_up():
    """One genuine stale drop ⇒ one switch; no bounce-back during warm-up."""

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        ack = hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert ack["op"] == "ack"
        assert hub._active == "dhan"
        # A fresh tick from dhan at t=1000.
        dhan.quote_handlers[-1](make_quote(equity()))
        await asyncio.sleep(0)
        _drain(queue)
        switches_at_start = events.count("live_switches_total")

        # t=1016: dhan silent > stale_after (15s) ⇒ exactly one switch.
        clock.advance(16)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub._active == "upstox", _drain(queue)
        switches_after_drop = events.count("live_switches_total")
        assert switches_after_drop == switches_at_start + 1

        # t=1027: past the old flat 10s switch cooldown, but the new feed has
        # had no first tick yet — the hub must NOT rotate back to dhan.
        clock.advance(11)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub._active == "upstox", _drain(queue)
        assert events.count("live_switches_total") == switches_after_drop

        # A fresh tick from upstox re-arms staleness from that moment.
        upstox.quote_handlers[-1](make_quote(equity()))
        clock.advance(11)
        hub._monitor_cycle()
        assert hub._active == "upstox"
        hub.stop()

    asyncio.run(scenario())


def test_transient_double_failure_degrades_before_it_halts():
    """Both brokers failing subscribe ⇒ degraded first; halted only after
    the sustained-failure threshold, never an immediate 0-instrument halt."""

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        dhan.fail_subscribe = True
        upstox.fail_subscribe = True
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        ack = hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        assert ack["op"] == "ack"
        await asyncio.sleep(0)
        messages = _drain(queue)
        assert not any(m.get("state") == "halted" for m in messages), messages
        assert hub.status()["state"] != "halted"
        assert hub.status()["instruments"] == 1

        # Still failing after the halt threshold ⇒ now halted is honest.
        clock.advance(hub._config.halt_after_seconds + 1)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub.status()["state"] == "halted"
        hub.stop()

    asyncio.run(scenario())


def test_state_transitions_emit_one_structured_log_line_each():
    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        records: list[logging.LogRecord] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        logger = logging.getLogger("tradex_market_data.feed.hub")
        handler = _Capture(level=logging.WARNING)
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        try:
            hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
            dhan.quote_handlers[-1](make_quote(equity()))
            clock.advance(16)
            hub._monitor_cycle()
        finally:
            logger.removeHandler(handler)
        transition_lines = [
            r.getMessage() for r in records if "live_state_change" in r.getMessage()
        ]
        assert transition_lines, "expected at least one structured transition log"
        joined = "\n".join(transition_lines)
        assert "state=switching" in joined or "state=ready" in joined
        assert "broker=upstox" in joined
        assert "reason=" in joined
        assert "stale=" in joined
        assert "ts=" in joined
        hub.stop()

    asyncio.run(scenario())


def test_switch_backoff_follows_the_configured_ladder():
    """The ladder is C12 config, not a hub constant (T32)."""
    hub = LiveHub(
        gateway_config(switch_delays_seconds=(3.0, 7.0)),
        None,  # type: ignore[arg-type] - the ladder reads no router
        None,  # type: ignore[arg-type]
        {},
        clock=lambda: 1000.0,
    )
    assert [hub._switch_delay() for _ in range(4)] == [3.0, 7.0, 7.0, 7.0]


def test_live_cooldown_follows_the_configured_breaker():
    clock = FakeClock(1000.0)
    runtimes = {"dhan": BrokerRuntime("dhan", FakeBroker("dhan"), clock=clock)}
    hub = LiveHub(
        gateway_config(
            switch_delays_seconds=(3.0, 6.0),
            breaker_base_cooldown_seconds=5.0,
            breaker_max_cooldown_seconds=11.0,
        ),
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        runtimes,
        clock=clock,
    )
    for attempt, expected in enumerate((5.0, 10.0, 11.0, 11.0), start=1):
        hub._record_live_failure("dhan", f"boom{attempt}")
        assert runtimes["dhan"].health.retry_after("live") == expected


def test_live_health_resets_on_fresh_ticks_and_records_once_per_episode():
    """Ticks must clear live failure state (record_success was never called
    in the live path, so counters climbed forever), and one all-stale
    episode must record StaleFeed once — not once per backoff cycle."""

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
        hub = _hub(dhan, upstox, clock, events)
        queue = await _client(hub)
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        dhan.quote_handlers[-1](make_quote(equity()))
        await asyncio.sleep(0)

        # Episode 1: all stale -> one switch, dhan failure recorded once.
        clock.advance(16)
        hub._monitor_cycle()
        assert hub._active == "upstox"
        dhan_health = hub._runtimes["dhan"].health.state("live")
        assert dhan_health.consecutive_failures == 1

        # Upstox ticks resume -> its live health resets to clean.
        upstox.quote_handlers[-1](make_quote(equity()))
        clock.advance(1)
        hub._monitor_cycle()
        upstox_health = hub._runtimes["upstox"].health.state("live")
        # (failure recorded below in episode 2, then cleared by ticks)

        # Episode 2: silence again -> switch happens, upstox records once.
        clock.advance(16)
        hub._monitor_cycle()
        await asyncio.sleep(0)
        assert hub._active == "dhan"
        assert hub._runtimes["upstox"].health.state("live").consecutive_failures == 1

        # Staying silent through further backoff cycles must NOT keep
        # recording failures on the active broker every cycle.
        for _ in range(3):
            clock.advance(70)
            hub._monitor_cycle()
            await asyncio.sleep(0)
        active_health = hub._runtimes[hub._active].health.state("live")
        assert active_health.consecutive_failures <= 1, active_health.consecutive_failures

        # Fresh ticks clear the active broker's failure state entirely.
        broker = dhan if hub._active == "dhan" else upstox
        broker.quote_handlers[-1](make_quote(equity()))
        clock.advance(1)
        hub._monitor_cycle()
        cleared = hub._runtimes[hub._active].health.state("live")
        assert cleared.consecutive_failures == 0
        assert cleared.last_error is None
        assert cleared.last_success is not None
        hub.stop()

    asyncio.run(scenario())
