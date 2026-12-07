"""Bus overflow fail-closed hook (Inc3 ruling): edge-triggered callback.

Pinned semantics:
- Below the nested cap every nested publish is delivered and the overflow
  callback never fires (existing behaviour, ``test_bus_nested_cap``).
- At the cap, excess nested publishes are dropped and counted exactly as
  before, and a registered overflow callback fires exactly ONCE per
  overflow episode (edge-triggered, not per-drop) — on both the
  publish-time drop path and the drain-exceeded path.
- The callback never makes ``publish()`` raise: a raising callback is
  isolated and logged, delivery continues.
- No callback registered (the default) is the legacy counted fail-open.
- The callback fires after the saturated drain settles, so a callback
  that itself publishes (e.g. the engine publishing ``ErrorOccurred``)
  is not dropped into the at-cap queue it was just told about.
"""

from __future__ import annotations

import pytest
import tradex_reactive.bus as bus_module
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

CAP = 50
BURST = 500


class _FakeCounter:
    def __init__(self) -> None:
        self.total = 0

    def inc(self, amount: float = 1) -> None:
        self.total += amount


class _FakeMetrics:
    def __init__(self) -> None:
        self.counters: dict[str, _FakeCounter] = {}

    def counter(self, name: str, help_text: str = "") -> _FakeCounter:
        return self.counters.setdefault(name, _FakeCounter())


def _bus(monkeypatch: pytest.MonkeyPatch) -> tuple[ReactiveBus, _FakeMetrics]:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", CAP)
    metrics = _FakeMetrics()
    return ReactiveBus(metrics=metrics), metrics


def _overflow_once(bus: ReactiveBus) -> list[str]:
    """Drive one overflow episode: a handler that floods nested publishes."""

    def handler(msg: str) -> None:
        if msg == "seed":
            for _ in range(BURST):
                bus.publish("nested")

    bus.stream().subscribe(handler)
    bus.publish("seed")
    return handler  # type: ignore[return-value]


def test_below_cap_nested_delivered_and_callback_not_fired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, _metrics = _bus(monkeypatch)
    calls: list[str] = []
    bus.set_overflow_callback(calls.append)
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if msg == "seed":
            for i in range(10):
                bus.publish(f"nested-{i}")

    bus.stream().subscribe(handler)
    bus.publish("seed")

    assert delivered == ["seed"] + [f"nested-{i}" for i in range(10)]
    assert calls == []


def test_at_cap_overflow_fires_once_per_episode_and_drops_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, metrics = _bus(monkeypatch)
    calls: list[str] = []
    bus.set_overflow_callback(calls.append)

    _overflow_once(bus)
    # One episode despite BURST over-cap publishes; drops still counted per drop.
    assert len(calls) == 1
    assert metrics.counters["bus.messages.dropped"].total >= BURST - CAP
    assert metrics.counters["bus.drain.exceeded"].total >= 1

    # A second, separate episode fires again (edge-triggered per episode).
    bus.publish("seed")
    assert len(calls) == 2
    assert "overflow" in calls[0].lower() or "cap" in calls[0].lower()


def test_constructor_registered_callback_fires(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", CAP)
    calls: list[str] = []
    bus = ReactiveBus(metrics=_FakeMetrics(), on_overflow=calls.append)

    _overflow_once(bus)
    assert len(calls) == 1


def test_no_callback_is_legacy_counted_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, metrics = _bus(monkeypatch)
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if msg == "seed":
            for _ in range(BURST):
                bus.publish("nested")

    bus.stream().subscribe(handler)
    bus.publish("seed")  # must not raise

    assert metrics.counters["bus.messages.dropped"].total >= BURST - CAP
    assert len(delivered) <= CAP + 1
    bus.publish("after")
    assert delivered[-1] == "after"


def test_raising_callback_does_not_break_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, _metrics = _bus(monkeypatch)
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if msg == "seed":
            for _ in range(BURST):
                bus.publish("nested")

    def bad_callback(reason: str) -> None:
        raise RuntimeError(f"callback boom: {reason}")

    bus.set_overflow_callback(bad_callback)
    bus.stream().subscribe(handler)

    bus.publish("seed")  # isolated: must return normally
    bus.publish("after")
    assert delivered[-1] == "after"


def test_callback_may_publish_and_its_message_is_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The callback fires after the saturated drain settles, so publishing
    from inside it (the engine's ErrorOccurred) is delivered, not dropped
    back into the at-cap pending queue."""
    bus, _metrics = _bus(monkeypatch)
    delivered: list[object] = []

    def on_overflow(reason: str) -> None:
        bus.publish(f"error:{reason}")

    bus.set_overflow_callback(on_overflow)
    bus.stream().subscribe(delivered.append)

    def handler(msg: object) -> None:
        if msg == "seed":
            for _ in range(BURST):
                bus.publish("nested")

    bus.stream().subscribe(handler)
    bus.publish("seed")

    assert any(str(m).startswith("error:") for m in delivered)


def test_drain_exceeded_path_fires_callback_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", 20)
    bus = ReactiveBus(metrics=_FakeMetrics())
    calls: list[str] = []
    bus.set_overflow_callback(calls.append)

    def on_next(msg: str) -> None:
        # Republish forever: pending stays ~1 so the publish-time cap never
        # trips; the drain-delivered cap must fire the callback instead.
        bus.publish(msg)

    bus.subscribe(on_next=on_next)
    bus.publish("hello")

    assert len(calls) == 1


def test_thread_safe_wrapper_plumbing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", CAP)
    calls: list[str] = []
    wrapper = ThreadSafeReactiveBus()
    wrapper.set_overflow_callback(calls.append)

    def handler(msg: str) -> None:
        if msg == "seed":
            for _ in range(BURST):
                wrapper.publish("nested")

    wrapper.stream().subscribe(handler)
    wrapper.publish("seed")
    assert len(calls) == 1

    # Constructor plumbing through the wrapper too.
    ctor_calls: list[str] = []
    wrapper2 = ThreadSafeReactiveBus(on_overflow=ctor_calls.append)

    def handler2(msg: str) -> None:
        if msg == "seed2":
            for _ in range(BURST):
                wrapper2.publish("nested")

    wrapper2.stream().subscribe(handler2)
    wrapper2.publish("seed2")
    assert len(ctor_calls) == 1
