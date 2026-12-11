"""Increment 3c: LiveHub scheduling-backlog bound + bus overflow characterization.

LiveHub._send (probe P5): with the client loop stalled, N sends must not
schedule N pending upgcalls ahead of the queue bound. Quote frames for the
same instrument coalesce to the latest value before the queued frame is
even built upstream of the socket queue; control frames are never
coalesced away silently (overflow closes the client instead).

Bus: below the nested cap every nested publish is delivered; at the cap,
excess nested publishes are dropped and counted with a critical log.
Characterized as-is under the coordinator ruling that a fail-closed halt
needs an execution-side hook (blocked by ownership, ledgered in the lane
report), not a publish raise.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from gateway_support import FakeBroker, gateway_config
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.feed.hub import (
    _CONTROL_QUEUE_MAX,
    _TICK_QUEUE_MAX,
    LiveHub,
)
from tradex_market_data.feed.router import MarketDataRouter
from tradex_gateway.routes.stream import _CONTROL_QUEUE_MAX as STREAM_CONTROL_MAX
from tradex_gateway.routes.stream import _TICK_QUEUE_MAX as STREAM_TICK_MAX
from tradex_reactive.bus import ReactiveBus

# ---------------------------------------------------------------------------
# LiveHub._send scheduling backlog (P5)
# ---------------------------------------------------------------------------


def _hub() -> LiveHub:
    runtimes = {"dhan": BrokerRuntime("dhan", FakeBroker("dhan"))}
    return LiveHub(
        gateway_config(),
        MarketDataRouter(gateway_config(), runtimes),
        InstrumentDirectory(runtimes),
        runtimes,
    )


class _CountingLoop(asyncio.AbstractEventLoop):
    """Loop double that records scheduled callbacks without running them."""

    def __init__(self) -> None:
        self.scheduled: list[object] = []

    def call_soon_threadsafe(self, callback, *args):  # noqa: ANN001
        def _run() -> None:
            callback(*args)

        self.scheduled.append(_run)
        return None


def test_stalled_loop_send_backlog_is_bounded_and_quotes_coalesce() -> None:
    hub = _hub()
    fake_loop = _CountingLoop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=_TICK_QUEUE_MAX)
    control: asyncio.Queue = asyncio.Queue(maxsize=_CONTROL_QUEUE_MAX)
    hub.add_client("c1", fake_loop, queue, control)  # type: ignore[arg-type]
    client = hub._clients["c1"]

    sends = 64
    for n in range(sends):
        hub._send(client, {"op": "quote", "instrument": "NSE:RELIANCE", "n": n})

    # One pending quote per instrument, not one closure per send.
    assert len(fake_loop.scheduled) <= 1, (
        f"stalled loop accumulated {len(fake_loop.scheduled)} pending callbacks "
        f"for {sends} sends of one instrument"
    )
    # Draining the single scheduled callback delivers the latest quote only,
    # with the superseded sends counted as dropped.
    for callback in fake_loop.scheduled:
        callback()  # type: ignore[operator]
    drained = []
    while not queue.empty():
        drained.append(queue.get_nowait())
    assert len(drained) == 1
    assert drained[0]["n"] == sends - 1
    assert client.dropped >= sends - 1


def test_control_frames_are_not_coalesced_even_when_scheduled() -> None:
    hub = _hub()
    fake_loop = _CountingLoop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=_TICK_QUEUE_MAX)
    control: asyncio.Queue = asyncio.Queue(maxsize=_CONTROL_QUEUE_MAX)
    hub.add_client("c1", fake_loop, queue, control)  # type: ignore[arg-type]
    client = hub._clients["c1"]

    for n in range(8):
        hub._send(client, {"op": "status", "n": n})

    for callback in fake_loop.scheduled:
        callback()  # type: ignore[operator]
    drained = []
    while not control.empty():
        drained.append(control.get_nowait())
    assert [frame["n"] for frame in drained] == list(range(8))


def test_stalled_loop_coalesces_depth_frames_without_losing_quotes() -> None:
    """Depth coalesces per instrument and never evicts a pending quote.

    A depth frame is a whole snapshot, so last-wins loses nothing — and
    without coalescing a stalled loop grew one pending entry per depth frame,
    the unbounded backlog this method exists to prevent.
    """
    hub = _hub()
    fake_loop = _CountingLoop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=_TICK_QUEUE_MAX)
    control: asyncio.Queue = asyncio.Queue(maxsize=_CONTROL_QUEUE_MAX)
    hub.add_client("c1", fake_loop, queue, control)  # type: ignore[arg-type]
    client = hub._clients["c1"]

    sends = 32
    for n in range(sends):
        hub._send(client, {"op": "quote", "instrument": "NSE:RELIANCE", "n": n})
        hub._send(client, {"op": "depth", "instrument": "NSE:RELIANCE", "n": n})

    # One pending frame per (op, instrument), not one per send.
    assert len(client.pending_quotes) == 2
    assert len(fake_loop.scheduled) <= 1

    for callback in fake_loop.scheduled:
        callback()  # type: ignore[operator]
    drained = []
    while not queue.empty():
        drained.append(queue.get_nowait())
    assert {(frame["op"], frame["n"]) for frame in drained} == {
        ("quote", sends - 1),
        ("depth", sends - 1),
    }


def test_queue_max_constants_are_the_stream_queue_sizes() -> None:
    """live.py's constants must be the single source for stream.py queues."""
    assert _TICK_QUEUE_MAX == STREAM_TICK_MAX == 4096
    assert _CONTROL_QUEUE_MAX == STREAM_CONTROL_MAX == 256


# ---------------------------------------------------------------------------
# Bus overflow characterization (coordinator ruling (a))
# ---------------------------------------------------------------------------


class _Counter:
    def __init__(self) -> None:
        self.total = 0

    def inc(self, amount: float = 1) -> None:
        self.total += amount


class _Metrics:
    def __init__(self) -> None:
        self.counters: dict[str, _Counter] = {}

    def counter(self, name: str, help_text: str = "") -> _Counter:
        return self.counters.setdefault(name, _Counter())


def test_bus_below_cap_nested_publishes_all_delivered(monkeypatch: pytest.MonkeyPatch) -> None:
    import tradex_reactive.bus as bus_module

    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", 100)
    bus = ReactiveBus(metrics=_Metrics())
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if msg == "seed":
            for i in range(10):
                bus.publish(f"nested-{i}")

    bus.stream().subscribe(handler)
    bus.publish("seed")
    assert delivered == ["seed"] + [f"nested-{i}" for i in range(10)]


def test_bus_at_cap_drops_counted_and_logs_critical(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import tradex_reactive.bus as bus_module

    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", 100)
    metrics = _Metrics()
    bus = ReactiveBus(metrics=metrics)
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if len(delivered) == 1:
            for _ in range(5000):
                bus.publish("nested")

    bus.stream().subscribe(handler)
    with caplog.at_level(logging.CRITICAL, logger="tradex_reactive.bus"):
        bus.publish("seed")

    assert metrics.counters["bus.drain.exceeded"].total >= 1
    assert metrics.counters["bus.messages.dropped"].total >= 1
    assert len(delivered) <= 101
    assert "cap" in caplog.text or "drain" in caplog.text.lower()
