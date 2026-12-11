"""C11 socket budget (workstream T35, findings G7/G8/G14/G15).

The unit of the budget is an upstream *stream*, not a subscription: the Dhan
adapter reuses one market-data socket for every instrument and lazily opens a
second, dedicated depth-20 socket (`brokers/src/tradex_brokers/dhan/adapter.py:281-303`).
Counting subscriptions would therefore report 27 sockets for 27 instruments and
be wrong on the first tick.

The limit that binds is per *account across processes*, not per gateway process.
Nothing here pretends to observe a co-located runtime's sockets; the registry
states its scope instead of assuming it owns the account.
"""

from __future__ import annotations

import asyncio

from gateway_support import FakeBroker, FakeClock, equity, gateway_config, make_quote
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.connection_manager import ConnectionManager
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter


def _manager(**overrides):
    return ConnectionManager(**overrides)


def test_one_stream_costs_one_socket_and_reacquiring_does_not_add_another():
    """Re-subscribing the same kind is a supersede, not a second socket."""
    manager = _manager()
    first = manager.acquire("dhan", "quotes")
    assert first is not None and first.sockets == 1
    second = manager.acquire("dhan", "quotes")
    assert manager.in_use("dhan") == 1
    assert manager.is_current(first) is False
    assert manager.is_current(second) is True


def test_depth_and_quotes_are_separate_sockets():
    manager = _manager()
    manager.acquire("dhan", "quotes")
    manager.acquire("dhan", "depth")
    assert manager.in_use("dhan") == 2


def test_greeks_bind_no_socket_yet_are_still_fenced():
    """G14: no adapter implements subscribe_option_greeks, so greeks cost zero.

    They still get a generation, because the *hub* believes the subscription is
    live and a superseded greeks callback must still be dropped.
    """
    manager = _manager()
    quotes = manager.acquire("dhan", "quotes")
    greeks = manager.acquire("dhan", "greeks")
    assert greeks is not None and greeks.sockets == 0
    assert manager.in_use("dhan") == 1
    later = manager.acquire("dhan", "greeks")
    assert manager.is_current(greeks) is False and manager.is_current(later) is True
    assert manager.is_current(quotes) is True


def test_reacquire_closes_before_opening_under_a_reconnect_storm():
    """Peak occupancy stays at one per kind across 50 reconnects of one kind."""
    manager = _manager()
    peak = 0
    for _ in range(50):
        manager.acquire("dhan", "quotes")
        peak = max(peak, manager.in_use("dhan"))
    assert peak == 1


def test_open_is_refused_at_the_limit_and_counted():
    manager = ConnectionManager(limits={"small": 1})
    assert manager.acquire("small", "quotes") is not None
    assert manager.acquire("small", "depth") is None
    assert manager.snapshot()["small"]["refused"] == 1
    assert manager.in_use("small") == 1


def test_refusal_clears_once_a_stream_is_released():
    manager = ConnectionManager(limits={"small": 1})
    quotes = manager.acquire("small", "quotes")
    assert manager.acquire("small", "depth") is None
    manager.release(quotes)
    assert manager.in_use("small") == 0
    assert manager.acquire("small", "depth") is not None


def test_a_zero_cost_stream_never_refuses():
    """Greeks cannot starve the feed: they are refused even at a full budget."""
    manager = ConnectionManager(limits={"small": 1})
    manager.acquire("small", "quotes")
    assert manager.acquire("small", "greeks") is not None


def test_an_uncited_limit_is_reported_as_unenforced_not_guessed():
    """Upstox's provider figure is unconfirmed; substituting Dhan's 5 would invent it."""
    manager = _manager()
    for _ in range(20):
        assert manager.acquire("upstox", "depth") is not None
    row = manager.snapshot()["upstox"]
    assert row["enforced"] is False
    assert row["limit"] is None


def test_snapshot_states_its_scope_instead_of_claiming_the_account():
    """G15: an in-process registry cannot see another process on the credentials."""
    row = _manager().snapshot()
    assert row["scope"] == "this process only"
    assert row["shared_account_caveat"] is True


def test_generations_are_never_reused():
    manager = _manager()
    seen = [manager.acquire("dhan", "quotes").generation for _ in range(5)]
    assert len(set(seen)) == 5 and seen == sorted(seen)


def test_release_of_a_superseded_connection_does_not_credit_the_budget():
    """Releasing an old generation must not under-count the live socket."""
    manager = _manager()
    first = manager.acquire("dhan", "quotes")
    manager.acquire("dhan", "quotes")
    manager.release(first)
    assert manager.in_use("dhan") == 1


def _hub(dhan, clock, events, *, connections=None):
    runtimes = {"dhan": BrokerRuntime("dhan", dhan, clock=clock)}
    config = gateway_config()
    router = MarketDataRouter(config, runtimes, clock=clock)
    return LiveHub(
        config,
        router,
        InstrumentDirectory(runtimes),
        runtimes,
        clock=clock,
        on_event=events.append,
        connections=connections,
    )


def test_the_hub_reports_its_socket_budget_in_status():
    """/v1/health dumps hub.status() verbatim, so the count surfaces without a route edit."""

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan = FakeBroker("dhan")
        hub = _hub(dhan, clock, events)
        hub.add_client("c1", asyncio.get_running_loop(), asyncio.Queue(), asyncio.Queue())
        assert hub.status()["connections"]["dhan"]["in_use"] == 0
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        dhan.quote_handlers[-1](make_quote(equity()))
        assert hub.status()["connections"]["dhan"]["in_use"] == 1
        hub.stop()

    asyncio.run(scenario())


def test_a_refused_stream_is_not_opened_at_all():
    """The budget must precede the socket, otherwise Dhan 805 drops the oldest.

    Local refusal is visible and keeps the quote feed; letting the provider
    resolve the overflow silently kills the stream clients are trading on.
    """

    async def scenario() -> None:
        clock = FakeClock(1000.0)
        events: list[str] = []
        dhan = FakeBroker("dhan")
        hub = _hub(dhan, clock, events, connections=ConnectionManager(limits={"dhan": 1}))
        hub.add_client("c1", asyncio.get_running_loop(), asyncio.Queue(), asyncio.Queue())
        hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)
        hub.subscribe("c1", ["NSE:RELIANCE"], "depth", 20)
        assert dhan.depth_sub_calls == 0, "opened a stream the budget refused"
        assert hub.status()["connections"]["dhan"]["refused"] == 1
        assert "live_socket_budget_refused_total" in events

        # The refused feed degrades the depth path, not the live quote stream.
        dhan.quote_handlers[-1](make_quote(equity()))
        assert hub.status()["connections"]["dhan"]["in_use"] == 1
        hub.stop()

    asyncio.run(scenario())
