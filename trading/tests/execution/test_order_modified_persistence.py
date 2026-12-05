"""A modified order must survive a restart.

``OrderModified`` is published on the bus but was never appended to the durable
store, so recovery rebuilt the order from its pre-modification snapshot. The
process came back believing a price or quantity the venue had already changed.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.errors import OrderRejectedError
from tradex_domain.events import OrderModified, OrderPlaced
from tradex_domain.execution import Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import BrokerFillSource, SimulatedFillSource
from tradex_execution.idempotency import MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore, recover_trading_cache
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")
ORDER_ID = OrderId("o-mod")


def _request(quantity: str = "10", price: str = "100") -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(quantity)),
        price=Price(value=Decimal(price)),
        time_in_force=TimeInForce.DAY,
    )


def _order(quantity: str = "10", price: str = "100") -> Order:
    return Order(
        order_id=ORDER_ID,
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(quantity)),
        price=Price(value=Decimal(price)),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
    )


def test_modify_appends_the_modified_order_to_the_event_store() -> None:
    """The durable log must record the post-modification order."""
    bus = ReactiveBus()
    store = InMemoryEventStore()
    engine = ExecutionEngine(bus, SimulatedFillSource(), event_store=store)
    try:
        original = _order()
        store.append(OrderPlaced(order=original))
        engine.cache.update_order(original)

        engine.modify(ORDER_ID, _request(quantity="20", price="95"))

        modified_events = [
            e for e in store.replay("orders") if isinstance(e, OrderModified)
        ]
        assert modified_events, "a modification must be persisted"
        assert modified_events[-1].order.quantity.value == Decimal("20")
        assert modified_events[-1].order.price.value == Decimal("95")
    finally:
        engine.shutdown()


class _RecordingBroker:
    """Venue stand-in recording modify/cancel dispatches (BrokerFillSource)."""

    owns_position_projection = False

    def __init__(self) -> None:
        self.modify_calls: list[tuple[str, OrderRequest]] = []
        self.cancel_calls: list[str] = []

    def submit_order(self, request: OrderRequest) -> object:
        return "venue-1"

    def modify_order(self, order_id: object, request: OrderRequest) -> None:
        self.modify_calls.append((getattr(order_id, "value", str(order_id)), request))

    def cancel_order(self, order_id: object) -> None:
        self.cancel_calls.append(getattr(order_id, "value", str(order_id)))


def _failing_store(fail_type: str) -> tuple[InMemoryEventStore, dict[str, bool]]:
    """A store whose append raises for *fail_type* until healed via the flag."""
    store = InMemoryEventStore()
    state = {"failing": True}
    original = store.append

    def flaky(event):  # type: ignore[no-untyped-def]
        if state["failing"] and type(event).__name__ == fail_type:
            raise RuntimeError("disk full")
        return original(event)

    store.append = flaky  # type: ignore[method-assign]
    return store, state


def test_failing_cancel_intent_append_raises_before_venue_and_releases_cid() -> None:
    """A non-durable CancelRequested must stop the cancel before dispatch.

    Mirrors submit's dispatch-intent gate: no venue call, no OMS flip, and
    the cancel's idempotency reservation is handed back so a retry after
    the store heals can succeed under the same correlation id.
    """
    broker = _RecordingBroker()
    store, state = _failing_store("CancelRequested")
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=BrokerFillSource(broker),
        cache=TradingCache(),
        event_store=store,
        idempotency_guard=MemoryIdempotencyGuard(),
    )
    try:
        original = _order()
        store.append(OrderPlaced(order=original))
        engine.cache.update_order(original)
        cid = CorrelationId("cancel-durable-1")

        with pytest.raises(RuntimeError, match="cancel_intent_not_durable"):
            engine.cancel(ORDER_ID, correlation_id=cid)

        assert broker.cancel_calls == [], "venue cancel fired on a non-durable intent"
        cached = engine.cache.get_order(ORDER_ID)
        assert cached is not None and cached.status is OrderStatus.ACK

        state["failing"] = False
        cancelled = engine.cancel(ORDER_ID, correlation_id=cid)
        assert cancelled.status is OrderStatus.CANCELLED
        assert broker.cancel_calls == [ORDER_ID.value]
    finally:
        engine.shutdown()


def test_failing_modify_append_raises_not_silent_success() -> None:
    """A failed OrderModified append must raise, not return a modified order."""
    broker = _RecordingBroker()
    store, _state = _failing_store("OrderModified")
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=BrokerFillSource(broker),
        cache=TradingCache(),
        event_store=store,
        idempotency_guard=MemoryIdempotencyGuard(),
    )
    try:
        original = _order()
        store.append(OrderPlaced(order=original))
        engine.cache.update_order(original)
        request = _request(quantity="20", price="95")
        request = OrderRequest(
            instrument=request.instrument,
            side=request.side,
            order_type=request.order_type,
            quantity=request.quantity,
            price=request.price,
            time_in_force=request.time_in_force,
            correlation_id=CorrelationId("mod-durable-1"),
        )

        with pytest.raises(RuntimeError, match="order_modified_not_durable"):
            engine.modify(ORDER_ID, request)

        # The venue already changed when the outcome append fails; the
        # honest signal is the raise above, matching submit's placement
        # append handling — not a silent 200.
        assert len(broker.modify_calls) == 1
    finally:
        engine.shutdown()


def test_modify_refused_under_active_kill_switch_before_venue() -> None:
    """No modify while halted, even with no risk manager to deny it."""
    broker = _RecordingBroker()
    engine = ExecutionEngine(
        bus=ReactiveBus(),
        fill_source=BrokerFillSource(broker),
        cache=TradingCache(),
        idempotency_guard=MemoryIdempotencyGuard(),
    )
    try:
        engine.cache.update_order(_order())
        engine.kill_switch = True
        try:
            with pytest.raises(OrderRejectedError, match="kill_switch_active"):
                engine.modify(ORDER_ID, _request(quantity="20", price="95"))
        finally:
            engine.kill_switch = False

        assert broker.modify_calls == []
    finally:
        engine.shutdown()


def test_recovery_rebuilds_the_modified_order_not_the_original() -> None:
    """A restart must not silently revert a modification."""
    bus = ReactiveBus()
    store = InMemoryEventStore()
    engine = ExecutionEngine(bus, SimulatedFillSource(), event_store=store)
    try:
        original = _order()
        store.append(OrderPlaced(order=original))
        engine.cache.update_order(original)
        engine.modify(ORDER_ID, _request(quantity="20", price="95"))
    finally:
        engine.shutdown()

    rebuilt = TradingCache()
    recover_trading_cache(store, rebuilt)
    recovered = rebuilt.get_order(ORDER_ID)

    assert recovered is not None
    assert recovered.quantity.value == Decimal("20"), (
        "recovery reverted a modified order to its pre-modification quantity"
    )
    assert recovered.price.value == Decimal("95"), (
        "recovery reverted a modified order to its pre-modification price"
    )
