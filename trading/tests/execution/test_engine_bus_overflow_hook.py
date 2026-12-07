"""Engine overflow hook (Inc3 ruling): bus overflow halts submissions.

An engine constructed on a bus binds the bus's overflow callback to its
kill switch at construction: on the first overflow of an episode the
engine trips (halt new exposure + cancel working orders through the
existing ``KillSwitch.trip(cancel=self.cancel)`` path — Inc0 semantics,
no duplicate venue cancels) and publishes ``ErrorOccurred``. The trip
runs when the saturated drain settles, never by making ``publish()``
raise into the handler that overflowed.

Semantics chosen: trip WITH venue cancels via the existing trip path,
exactly like the unknown-broker-outcome and durable-append halts. The
callback is edge-triggered per episode by the bus, and the engine also
guards on ``kill_switch.active`` so a late/second episode never
re-cancels. Working orders are therefore cancelled once, through
``engine.cancel``, never by a second cascade from the bus thread.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import tradex_reactive.bus as bus_module
from tradex_domain import (
    CorrelationId,
    Equity,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
    Price,
    Quantity,
)
from tradex_domain.events import ErrorOccurred
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_reactive.bus import ReactiveBus
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
_CAP = 50
_BURST = 500


def _request(cid: str) -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        correlation_id=CorrelationId(value=cid),
        reference_timestamp=_TS,
    )


def _engine(bus: ReactiveBus | ThreadSafeReactiveBus) -> ExecutionEngine:
    return ExecutionEngine(bus=bus, fill_source=SimulatedFillSource())


def _overflow(bus: ReactiveBus | ThreadSafeReactiveBus, seed: str = "seed") -> None:
    def handler(msg: object) -> None:
        if msg == seed:
            for _ in range(_BURST):
                bus.publish("nested")

    bus.stream().subscribe(handler)
    bus.publish(seed)


def test_overflow_trips_kill_switch_and_publishes_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)
    bus = ReactiveBus()
    engine = _engine(bus)
    errors: list[ErrorOccurred] = []
    bus.of_type(ErrorOccurred).subscribe(errors.append)

    _overflow(bus)

    assert engine.kill_switch is True
    assert "bus_overflow" in engine.kill_switch_reason
    assert len(errors) == 1
    assert "bus_overflow" in str(errors[0].error)


def test_submit_after_overflow_rejects_kill_switch_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)
    bus = ReactiveBus()
    engine = _engine(bus)

    _overflow(bus)
    receipt = engine.submit(_request("after-overflow"))

    assert receipt.status is OrderStatus.REJECTED
    assert receipt.message == "kill_switch_active"


def test_overflow_cancels_working_order_through_engine_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inc0 trip semantics: the halt cancels working orders once, through
    engine.cancel (which dispatches the venue path), not a second cascade."""
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)
    bus = ReactiveBus()
    engine = _engine(bus)

    # A working (ACK, no fill) order cannot come from SimulatedFillSource
    # (it fills synchronously), so place one directly in the OMS cache.
    from tradex_domain.order_factory import create_order

    working = create_order(
        _request("working-1"), "working-1", status=OrderStatus.SUBMITTED,
    )
    engine.cache.update_order(working)

    cancelled: list[str] = []
    real_cancel = engine.cancel

    def spy_cancel(order_id, *args, **kwargs):  # noqa: ANN001, ANN202
        cancelled.append(order_id.value)
        return real_cancel(order_id, *args, **kwargs)

    engine.cancel = spy_cancel  # type: ignore[method-assign]

    _overflow(bus)

    assert cancelled == ["working-1"]
    final = engine.cache.get_order("working-1")
    assert final is not None and final.status is OrderStatus.CANCELLED


def test_second_overflow_episode_does_not_re_trip_or_re_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)
    bus = ReactiveBus()
    engine = _engine(bus)
    errors: list[ErrorOccurred] = []
    bus.of_type(ErrorOccurred).subscribe(errors.append)

    _overflow(bus, seed="seed-1")
    _overflow(bus, seed="seed-2")

    assert engine.kill_switch is True
    # The engine guards on kill_switch.active: one halt, one ErrorOccurred.
    assert len(errors) == 1


def test_overflow_hook_binds_through_thread_safe_wrapper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)
    bus = ThreadSafeReactiveBus()
    engine = _engine(bus)
    errors: list[ErrorOccurred] = []
    bus.of_type(ErrorOccurred).subscribe(errors.append)

    _overflow(bus)

    assert engine.kill_switch is True
    assert len(errors) == 1
    receipt = engine.submit(_request("after-overflow-ts"))
    assert receipt.status is OrderStatus.REJECTED
    assert receipt.message == "kill_switch_active"


def test_engine_on_unbound_bus_keeps_legacy_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An engine whose construction did not bind the hook (no setter on the
    bus object) still constructs and submits; overflow stays fail-open."""
    monkeypatch.setattr(bus_module, "_MAX_NESTED_DELIVERIES", _CAP)

    class _BareBus:
        """Minimal bus double with no overflow setter (pre-hook bus)."""

        def __init__(self) -> None:
            self._inner = ReactiveBus()

        def of_type(self, *args, **kwargs):  # noqa: ANN001, ANN202
            return self._inner.of_type(*args, **kwargs)

        def stream(self, *args, **kwargs):  # noqa: ANN001, ANN202
            return self._inner.stream(*args, **kwargs)

        def publish(self, message) -> None:  # noqa: ANN001
            self._inner.publish(message)

        def subscribe(self, *args, **kwargs):  # noqa: ANN001, ANN202
            return self._inner.subscribe(*args, **kwargs)

    bus = _BareBus()
    engine = ExecutionEngine(bus=bus, fill_source=SimulatedFillSource())  # type: ignore[arg-type]

    _overflow(bus._inner)  # type: ignore[arg-type]

    assert engine.kill_switch is False
    receipt = engine.submit(_request("legacy-ok"))
    assert receipt.status is OrderStatus.FILLED
