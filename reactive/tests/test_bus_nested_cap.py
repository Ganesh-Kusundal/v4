"""Task 20 item 5: the nested-delivery cap applies at publish time.

The cap used to be checked only in the drain loop. A subscriber whose
handler *loops* publishing (``for _ in range(N): bus.publish(...)``)
grew ``_pending`` unboundedly inside that single handler invocation —
the drain never got a turn to trip the cap. Reproduced upstream as
30k queued vs a 10k cap. ``publish()`` must drop (with the drain path's
log + metrics semantics) once the pending queue is at the cap, before
appending.
"""

from __future__ import annotations

import tradex_reactive.bus as bus_module
from tradex_reactive.bus import ReactiveBus

CAP = 100
BURST = 5000


class _FakeCounter:
    def __init__(self) -> None:
        self.total = 0
        self.calls = 0

    def inc(self, amount: float = 1) -> None:
        self.calls += 1
        self.total += amount


class _FakeMetrics:
    def __init__(self) -> None:
        self.counters: dict[str, _FakeCounter] = {}

    def counter(self, name: str, help_text: str = "") -> _FakeCounter:
        return self.counters.setdefault(name, _FakeCounter())


def _bus(monkeypatch) -> tuple[ReactiveBus, _FakeMetrics]:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", CAP)
    metrics = _FakeMetrics()
    return ReactiveBus(metrics=metrics), metrics


def test_in_handler_publish_loop_is_capped_at_publish_time(monkeypatch) -> None:
    bus, metrics = _bus(monkeypatch)
    observed: dict[str, int] = {}
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if len(delivered) == 1:
            for _ in range(BURST):
                bus.publish("nested")
            # Observed from INSIDE the handler, before the drain resumes:
            # this is the backlog the pre-fix bus let grow unbounded.
            observed["pending_after_loop"] = len(bus._pending)  # noqa: SLF001
            observed["dropped_at_loop_end"] = metrics.counters.get(
                "bus.messages.dropped", _FakeCounter()
            ).total

    bus.stream().subscribe(handler)
    bus.publish("seed")

    assert observed["pending_after_loop"] <= CAP, (
        f"_pending grew to {observed['pending_after_loop']} inside one handler"
    )
    assert observed["dropped_at_loop_end"] >= BURST - CAP, (
        "over-cap publishes must be dropped (and counted) at publish time, "
        f"got dropped={observed['dropped_at_loop_end']}"
    )
    assert metrics.counters["bus.drain.exceeded"].total >= 1
    # Delivery itself stays bounded and the bus still works afterwards.
    assert len(delivered) <= CAP + 1
    bus.publish("after")
    assert delivered[-1] == "after"


def test_nested_publish_below_cap_delivers_everything(monkeypatch) -> None:
    bus, _metrics = _bus(monkeypatch)
    delivered: list[str] = []

    def handler(msg: str) -> None:
        delivered.append(msg)
        if msg == "seed":
            for i in range(10):
                bus.publish(f"nested-{i}")

    bus.stream().subscribe(handler)
    bus.publish("seed")
    assert delivered == ["seed"] + [f"nested-{i}" for i in range(10)]
