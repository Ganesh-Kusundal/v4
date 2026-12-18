"""Fail-closed: a durability failure raises instead of faking a receipt."""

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
from tradex_domain.events import (
    BrokerOrderAcknowledged,
    BrokerOrderRequested,
    DomainEvent,
    ErrorOccurred,
    OrderFilled,
    OrderPlaced,
    RiskDecision,
)
from tradex_execution.engine import ExecutionEngine, IdempotencyInflight
from tradex_execution.fill_sources import SimulatedFillSource, make_order
from tradex_execution.idempotency import MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore
from tradex_reactive.bus import ReactiveBus

_TS = datetime(2026, 8, 5, 9, 15, tzinfo=UTC)
CID = CorrelationId(value="fail-closed-1")


def _request() -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("1")),
        price=Price(value=Decimal("100")),
        correlation_id=CID,

        reference_timestamp=_TS,
    )


class _FailOnType(InMemoryEventStore):
    """In-memory log that raises for one event type only."""

    def __init__(self, fail_type: type[DomainEvent]) -> None:
        super().__init__()
        self._fail_type = fail_type

    def append(self, event: DomainEvent) -> int:
        if isinstance(event, self._fail_type):
            raise RuntimeError("disk full")
        return super().append(event)


class _PassRisk:
    """Minimal passing risk gate; KillSwitch.trip flips its live gate."""

    live_orders_enabled = True

    def check(self, request: OrderRequest) -> bool:
        return True


class _AckOnlyFillSource(SimulatedFillSource):
    """Broker-style source: the order is accepted with no synchronous fill.

    This is the shape ``BrokerFillSource`` has — an ACK now, the fill later
    over the stream — and it is the path that completes the idempotent
    request without ever applying a fill.
    """

    def submit(self, request: OrderRequest):
        self.submit_calls += 1
        return make_order(request, status=OrderStatus.ACK), None


class _RaisingRisk:
    """Risk gate that fails on the first check and passes afterwards."""

    live_orders_enabled = True

    def __init__(self) -> None:
        self.calls = 0

    def check(self, request: OrderRequest) -> bool:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("risk input unavailable")
        return True


def test_dispatch_intent_failure_raises_and_releases_the_key() -> None:
    """No durable dispatch intent → no venue call, no fabricated receipt."""
    bus = ReactiveBus()
    errors: list[ErrorOccurred] = []
    bus.of_type(ErrorOccurred).subscribe(errors.append)
    guard = MemoryIdempotencyGuard()
    source = SimulatedFillSource()
    engine = ExecutionEngine(
        bus=bus,
        fill_source=source,
        idempotency_guard=guard,
        event_store=_FailOnType(BrokerOrderRequested),
        require_durable_events=True,
    )

    with pytest.raises(RuntimeError, match="dispatch_intent_not_durable"):
        engine.submit(_request())

    assert engine.kill_switch is True
    assert errors
    assert source.submit_calls == 0
    assert engine.cache.all_orders() == []
    # Released, not completed: the client may retry the same key.
    assert guard.check_and_reserve(CID) is None


def test_risk_approval_failure_raises_instead_of_a_fake_rejection() -> None:
    """Risk passed but its approval was not durable → stop before the venue."""
    guard = MemoryIdempotencyGuard()
    source = SimulatedFillSource()
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=source,
        risk_manager=_PassRisk(),
        idempotency_guard=guard,
        event_store=_FailOnType(RiskDecision),
        require_durable_events=True,
    )

    with pytest.raises(RuntimeError, match="risk_decision_not_durable"):
        engine.submit(_request())

    assert source.submit_calls == 0
    assert engine.cache.all_orders() == []
    assert guard.check_and_reserve(CID) is None


def test_dispatch_failure_without_the_durable_gate_still_raises() -> None:
    """Best-effort logging does not turn a missing dispatch record into an order."""
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=SimulatedFillSource(),
        event_store=_FailOnType(BrokerOrderRequested),
        require_durable_events=False,
    )

    with pytest.raises(RuntimeError, match="dispatch_intent_not_durable"):
        engine.submit(_request())

    assert engine.kill_switch is False


def test_fill_persist_failure_raises_and_leaves_the_book_unchanged() -> None:
    """The fill is authoritative: if it cannot be stored, nothing moves."""
    guard = MemoryIdempotencyGuard()
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=SimulatedFillSource(),
        idempotency_guard=guard,
        event_store=_FailOnType(OrderFilled),
        require_durable_events=True,
    )

    with pytest.raises(RuntimeError, match="not durable"):
        engine.submit(_request())

    assert engine.cache.all_positions() == []
    # The order was acknowledged, then the fill failed, then the kill switch canceled it.
    assert engine.cache.all_orders()[0].status is OrderStatus.CANCELLED
    assert guard.check_and_reserve(CID) is None


@pytest.mark.parametrize(
    ("fail_type", "message"),
    [
        (OrderPlaced, "order_placed_not_durable"),
        (BrokerOrderAcknowledged, "order_ack_not_durable"),
    ],
)
def test_ack_only_submit_withholds_the_receipt_when_the_log_write_fails(
    fail_type: type[DomainEvent], message: str
) -> None:
    """The venue already holds the order: no ACK receipt for a missing record.

    An ACK-only submission reaches the venue and then completes the
    idempotency key. If the paired durable write fails, returning HTTP 200
    would tell the client an order exists that the log cannot account for and
    mark the correlation id permanently consumed. The write must raise and the
    key must stay taken, because a retry would place a second live order.
    """
    guard = MemoryIdempotencyGuard()
    source = _AckOnlyFillSource()
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=source,
        idempotency_guard=guard,
        event_store=_FailOnType(fail_type),
        require_durable_events=True,
    )

    with pytest.raises(RuntimeError, match=message):
        engine.submit(_request())

    assert engine.kill_switch is True
    assert source.submit_calls == 1
    assert engine.cache.all_orders()[0].status is OrderStatus.CANCELLED
    # Not released: the key is still reserved, so the venue's retry of this
    # request is refused instead of placing a second order.
    with pytest.raises(IdempotencyInflight):
        guard.check_and_reserve(CID)

    # And a second submit never reaches the source again.
    engine.submit(_request())
    assert source.submit_calls == 1


def test_a_raising_risk_check_releases_the_key_for_a_retry() -> None:
    """An unexpected risk failure has not reached the venue → release, retry."""
    guard = MemoryIdempotencyGuard()
    source = SimulatedFillSource()
    risk = _RaisingRisk()
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=source,
        risk_manager=risk,
        idempotency_guard=guard,
    )

    with pytest.raises(RuntimeError, match="risk input unavailable"):
        engine.submit(_request())

    assert risk.calls == 1
    assert source.submit_calls == 0

    receipt = engine.submit(_request())

    assert risk.calls == 2, "the retry must reach the risk gate, not idempotency_in_flight"
    assert receipt.message == "submitted"
    assert source.submit_calls == 1


def test_paper_boot_has_event_store(tmp_path) -> None:
    """W1A T1: a paper boot with no persistence path still gets a durable journal."""
    from tradex_config.schema import AppConfig
    from tradex_domain.enums import BrokerId, Mode
    from tradex_runtime.startup import boot

    from trading.tests.risk_support import permissive_risk

    cfg = AppConfig(
        broker_id=BrokerId.PAPER, mode=Mode.PAPER, runtime_dir=str(tmp_path),
        risk=permissive_risk(),
    )
    session = boot(cfg)
    try:
        store = getattr(session, "event_store", None) or getattr(
            session.engine, "_event_store", None
        )
        assert store is not None, "paper boot built an engine with no event store"
        assert session.engine.orders_allowed().allowed is True
    finally:
        session.stop()


def test_property_cash_conservation_and_idempotent_reapply() -> None:
    """Task 9 property: cash = anchor - buys + sells - fees; re-applying a fill is a no-op."""
    import itertools

    from tradex_domain.events import CashAccountInitialized, OrderFilled
    from tradex_domain.execution import Fill as _Fill
    from tradex_domain.value_objects import OrderId
    from tradex_execution.recovery import fold_cash

    anchor = Decimal("100000")
    inst = _request().instrument
    for buy_qty, sell_qty in itertools.product([0, 5, 10], [0, 3]):
        events: list = [CashAccountInitialized(amount=anchor)]
        expected = anchor
        fills = []
        if buy_qty:
            fills.append(_Fill(
                order_id=OrderId("b1"), instrument=inst, side=OrderSide.BUY,
                quantity=Quantity(Decimal(buy_qty)), price=Price(Decimal("100")),
            ))
            expected -= Decimal(buy_qty) * 100
        if sell_qty:
            fills.append(_Fill(
                order_id=OrderId("s1"), instrument=inst,
                side=OrderSide.SELL, quantity=Quantity(Decimal(sell_qty)),
                price=Price(Decimal("110")),
            ))
            expected += Decimal(sell_qty) * 110
        for f in fills:
            events.append(OrderFilled(fill=f))
            events.append(OrderFilled(fill=f))  # idempotent re-apply
        assert fold_cash(events).cash == expected, (buy_qty, sell_qty)
