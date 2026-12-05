"""Durable-before-publish: no bus event may lead its event-log append.

The event log is the single persistence authority, so a lifecycle event an
observer (WS stream, bus subscriber) can see must already be durable. Before
this, ``OrderPlaced``/``OrderRejected`` were published first and appended
second: a crash between the two left a WS-observed order that recovery never
rebuilds (reconciliation then adopts it as drift).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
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
from tradex_domain.events import DomainEvent, OrderPlaced, OrderRejected
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource, make_order
from tradex_execution.idempotency import MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore
from tradex_reactive.bus import ReactiveBus

_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
CID = CorrelationId(value="durable-before-publish-1")


def _request(cid: str = "durable-before-publish-1") -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("1")),
        price=Price(value=Decimal("100")),
        correlation_id=CorrelationId(value=cid),
        reference_timestamp=_TS,
    )


class _RecordingStore(InMemoryEventStore):
    """Event store that records appends into a shared interleaving list."""

    def __init__(
        self,
        shared: list[tuple[str, str]],
        fail_type: type[DomainEvent] | None = None,
    ) -> None:
        super().__init__()
        self._shared = shared
        self._fail_type = fail_type

    def append(self, event: DomainEvent) -> int:
        self._shared.append(("append", type(event).__name__))
        if self._fail_type is not None and isinstance(event, self._fail_type):
            raise RuntimeError("disk full")
        return super().append(event)


class _PassRisk:
    live_orders_enabled = True

    def check(self, request: OrderRequest) -> bool:
        return True


class _FailRisk:
    live_orders_enabled = True

    def check(self, request: OrderRequest) -> bool:
        return False


class _AckOnlyFillSource(SimulatedFillSource):
    """Broker-style source: ACK now, fill later — no synchronous fill."""

    def submit(self, request: OrderRequest):
        self.submit_calls += 1
        return make_order(request, status=OrderStatus.ACK), None


class _RaisingFillSource(SimulatedFillSource):
    """Definitive local refusal: provably never crossed the venue boundary."""

    reaches_venue = False
    submission_boundary_crossed = False

    def submit(self, request: OrderRequest):
        self.submit_calls += 1
        raise ValueError("lot size invalid")


def _engine(bus, store, *, risk_manager=None, fill_source=None) -> ExecutionEngine:
    return ExecutionEngine(
        bus=bus,
        fill_source=fill_source or _AckOnlyFillSource(),
        risk_manager=risk_manager,
        idempotency_guard=MemoryIdempotencyGuard(),
        event_store=store,
        require_durable_events=True,
    )


def test_placement_append_failure_publishes_no_order_placed() -> None:
    """(a) OrderPlaced append fails → submit raises, subscribers saw nothing."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    placed_seen: list[OrderPlaced] = []
    bus.of_type(OrderPlaced).subscribe(placed_seen.append)
    engine = _engine(bus, _RecordingStore(shared, fail_type=OrderPlaced))

    with pytest.raises(RuntimeError, match="order_placed_not_durable"):
        engine.submit(_request())

    assert placed_seen == []
    assert ("append", "OrderPlaced") in shared


def test_risk_rejection_append_failure_publishes_no_order_rejected() -> None:
    """(b) Risk-rejection append fails → no rejection event reaches the bus."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    rejected_seen: list[OrderRejected] = []
    bus.of_type(OrderRejected).subscribe(rejected_seen.append)
    engine = _engine(
        bus, _RecordingStore(shared, fail_type=OrderRejected), risk_manager=_FailRisk()
    )

    with pytest.raises(RuntimeError, match="order_rejected_not_durable"):
        engine.submit(_request())

    assert rejected_seen == []


def test_intake_rejection_append_failure_publishes_no_order_rejected() -> None:
    """(b) Intake-gate rejection (unbound risk) append fails → nothing published."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    rejected_seen: list[OrderRejected] = []
    bus.of_type(OrderRejected).subscribe(rejected_seen.append)
    engine = ExecutionEngine(
        bus=bus,
        fill_source=_AckOnlyFillSource(),
        idempotency_guard=MemoryIdempotencyGuard(),
        event_store=_RecordingStore(shared, fail_type=OrderRejected),
        require_risk=True,
        require_durable_events=True,
    )

    with pytest.raises(RuntimeError, match="order_rejected_not_durable"):
        engine.submit(_request())

    assert rejected_seen == []


def test_fill_source_rejection_append_failure_publishes_no_order_rejected() -> None:
    """(b) Fill-source rejection append fails → nothing published."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    rejected_seen: list[OrderRejected] = []
    bus.of_type(OrderRejected).subscribe(rejected_seen.append)
    engine = _engine(
        bus,
        _RecordingStore(shared, fail_type=OrderRejected),
        fill_source=_RaisingFillSource(),
    )

    with pytest.raises(RuntimeError, match="order_rejected_not_durable"):
        engine.submit(_request())

    assert rejected_seen == []


def test_placement_success_appends_before_publish() -> None:
    """(c) Success ordering: the OrderPlaced append precedes its publish."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    bus.of_type(OrderPlaced).subscribe(
        lambda event: shared.append(("publish", "OrderPlaced"))
    )
    engine = _engine(bus, _RecordingStore(shared))

    receipt = engine.submit(_request())

    assert receipt.status is not OrderStatus.REJECTED
    assert shared.index(("append", "OrderPlaced")) < shared.index(
        ("publish", "OrderPlaced")
    )


def test_risk_rejection_success_appends_before_publish() -> None:
    """(c) Success ordering: verdict + rejection appends precede publish."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    bus.of_type(OrderRejected).subscribe(
        lambda event: shared.append(("publish", "OrderRejected"))
    )
    engine = _engine(bus, _RecordingStore(shared), risk_manager=_FailRisk())

    receipt = engine.submit(_request())

    assert receipt.status is OrderStatus.REJECTED
    publish_at = shared.index(("publish", "OrderRejected"))
    assert shared.index(("append", "RiskDecision")) < publish_at
    assert shared.index(("append", "OrderRejected")) < publish_at


def test_fill_source_rejection_success_appends_before_publish() -> None:
    """(c) Success ordering on the fill-source rejection path."""
    shared: list[tuple[str, str]] = []
    bus = ReactiveBus()
    bus.of_type(OrderRejected).subscribe(
        lambda event: shared.append(("publish", "OrderRejected"))
    )
    engine = _engine(
        bus, _RecordingStore(shared), fill_source=_RaisingFillSource()
    )

    receipt = engine.submit(_request())

    assert receipt.status is OrderStatus.REJECTED
    assert shared.index(("append", "OrderRejected")) < shared.index(
        ("publish", "OrderRejected")
    )
