"""A venue fill and a cancel/modify response must converge on one book.

``UNKNOWN`` aside, the dangerous window is a fill that crosses the broker
boundary while a cancel or modify is in flight. Both mutations used the order
snapshot they read *before* the venue call, so a fill applied during that call
was overwritten: the cache reported CANCELLED/ACK with ``filled_quantity=0``
while the position already held the filled quantity. That is a permanent
live-book/replay divergence, and the order most likely still working at the
venue looked settled.

These drive the real engine over a real (thread-safe) bus and a real event log
with deterministic in-order fill delivery, and assert the live cache, the
durable log and a full rebuild from that log agree.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from threading import Event

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import (
    OrderCancelled,
    OrderFilled,
    OrderModified,
    OrderPlaced,
)
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.idempotency import MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore, recover_trading_cache
from tradex_execution.trading_cache import TradingCache
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")
ORDER_ID = OrderId("race-order")


def _placed(quantity="10") -> Order:
    return Order(
        order_id=ORDER_ID,
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(quantity)),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
    )


def _modify_request(new_quantity="20") -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(new_quantity)),
        price=Price(value=Decimal("95")),
        time_in_force=TimeInForce.DAY,
        correlation_id=CorrelationId("modify-race"),
    )


def _fill_event(quantity="4", fill_id="trade-1") -> OrderFilled:
    return OrderFilled(
        fill=Fill(
            order_id=ORDER_ID,
            instrument=INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Quantity(value=Decimal(quantity)),
            price=Price(value=Decimal("100")),
            fill_id=fill_id,
        ),
        fee_amount=Decimal(0),
    )


class _RacingVenue(SimulatedFillSource):
    """A venue whose cancel/modify hands control back before it returns.

    ``on_call`` runs *inside* the venue dispatch, which is exactly where a fill
    can be delivered by another feed thread.
    """

    def __init__(self) -> None:
        super().__init__()
        self.on_call: Callable[[], None] = lambda: None
        self.cancelled: list[str] = []
        self.modified: list[str] = []

    def cancel(self, order_id):
        self.cancelled.append(order_id.value)
        self.on_call()

    def modify(self, order_id, request):
        self.modified.append(order_id.value)
        self.on_call()


@pytest.fixture(params=[None, Decimal("10000")], ids=["no-ledger", "ledger"])
def engine_bus_store(request):
    venue = _RacingVenue()
    bus = ThreadSafeReactiveBus()
    store = InMemoryEventStore()
    engine = ExecutionEngine(
        bus,
        venue,
        event_store=store,
        cash=request.param,
        idempotency_guard=MemoryIdempotencyGuard(),
        require_durable_events=True,
    )
    order = _placed()
    engine.cache.update_order(order)
    store.append(OrderPlaced(order=order))
    try:
        yield engine, bus, store, venue
    finally:
        venue.on_call = lambda: None
        engine.shutdown()
        bus.dispose()


def _shape(order: Order) -> tuple:
    """The fields that must agree between the live book and a rebuild."""
    return (
        order.status,
        order.quantity.value,
        order.filled_quantity.value,
        order.price.value,
    )


def _assert_converged(
    engine, store, *, status, quantity, filled, price, cash=None
) -> None:
    live = engine.cache.get_order(ORDER_ID)
    assert live is not None
    assert _shape(live) == (status, Decimal(quantity), Decimal(filled), Decimal(price))

    position = engine.cache.get_position(INSTRUMENT)
    # The order's filled quantity and the position must never disagree: the old
    # bug left an order at filled=0 with a live position holding the fill.
    assert position is not None
    assert position.quantity.value == Decimal(filled)

    recovered = TradingCache()
    outcome = recover_trading_cache(store, recovered)
    rebuilt = recovered.get_order(ORDER_ID)
    assert _shape(rebuilt) == (status, Decimal(quantity), Decimal(filled), Decimal(price)), (
        "a rebuild from the durable log disagrees with the live book"
    )
    assert recovered.get_position(INSTRUMENT).quantity.value == Decimal(filled)

    if outcome.cash is not None:
        # A ledger was configured, so cash is tracked live and in the rebuild.
        assert engine.cash_snapshot().cash == Decimal(cash)
        assert outcome.cash.cash == Decimal(cash)
        assert outcome.cash.total_fees == Decimal(0)
    else:
        # No ledger (cash= was never supplied): the log carries no opening
        # anchor, so cash is honestly reported unknown, not zero.
        assert outcome.cash is None


def test_fill_during_a_cancel_is_kept(engine_bus_store) -> None:
    """A 4-share partial delivered mid-cancel must survive the cancel."""
    engine, bus, store, venue = engine_bus_store
    venue.on_call = lambda: bus.publish(_fill_event("4"))

    result = engine.cancel(ORDER_ID, CorrelationId("cancel-race"))

    assert result == engine.cache.get_order(ORDER_ID)
    _assert_converged(
        engine, store, status=OrderStatus.CANCELLED, quantity="10",
        filled="4", price="100", cash="9600",
    )


def test_a_completing_fill_beats_the_cancel(engine_bus_store) -> None:
    """A fill that completes the order mid-cancel must not be overwritten."""
    engine, bus, store, venue = engine_bus_store
    published: list[object] = []
    bus.stream().subscribe(published.append)
    venue.on_call = lambda: bus.publish(_fill_event("10"))

    result = engine.cancel(ORDER_ID, CorrelationId("cancel-race"))

    assert result == engine.cache.get_order(ORDER_ID)
    _assert_converged(
        engine, store, status=OrderStatus.FILLED, quantity="10",
        filled="10", price="100", cash="9000",
    )
    assert not any(isinstance(e, OrderCancelled) for e in published), (
        "a false cancellation was published for an order the venue completed"
    )


def test_fill_during_a_modify_is_kept(engine_bus_store) -> None:
    """A partial delivered mid-modify must stay on the modified order."""
    engine, bus, store, venue = engine_bus_store
    venue.on_call = lambda: bus.publish(_fill_event("4"))

    result = engine.modify(ORDER_ID, _modify_request("20"))

    assert result == engine.cache.get_order(ORDER_ID)
    _assert_converged(
        engine, store, status=OrderStatus.PARTIALLY_FILLED, quantity="20",
        filled="4", price="95", cash="9600",
    )


def test_a_completing_fill_beats_the_modify(engine_bus_store) -> None:
    """A fill that completes the order mid-modify must not be reopened or shrunk."""
    engine, bus, store, venue = engine_bus_store
    published: list[object] = []
    bus.stream().subscribe(published.append)
    venue.on_call = lambda: bus.publish(_fill_event("10"))

    result = engine.modify(ORDER_ID, _modify_request("20"))

    assert result == engine.cache.get_order(ORDER_ID)
    _assert_converged(
        engine, store, status=OrderStatus.FILLED, quantity="10",
        filled="10", price="100", cash="9000",
    )
    assert not any(isinstance(e, OrderModified) for e in published)


def test_late_fill_after_a_committed_cancel_updates_quantity_without_reopening(
    engine_bus_store,
) -> None:
    """The venue may still push a fill after cancel returns; it must be booked."""
    engine, bus, store, _ = engine_bus_store
    engine.cancel(ORDER_ID, CorrelationId("cancel-race"))

    bus.publish(_fill_event("4"))
    bus.publish(_fill_event("4"))  # re-delivery must not double-book

    _assert_converged(
        engine, store, status=OrderStatus.CANCELLED, quantity="10",
        filled="4", price="100", cash="9600",
    )


def test_modify_to_exactly_the_filled_quantity_settles(engine_bus_store) -> None:
    """Venue accepted a smaller quantity that the fills already reached: FILLED."""
    engine, bus, store, venue = engine_bus_store
    venue.on_call = lambda: bus.publish(_fill_event("6"))

    result = engine.modify(ORDER_ID, _modify_request("6"))

    assert result.status is OrderStatus.FILLED
    _assert_converged(
        engine, store, status=OrderStatus.FILLED, quantity="6",
        filled="6", price="95", cash="9400",
    )


def test_modify_below_already_filled_quantity_halts(engine_bus_store) -> None:
    """A venue modification under the executed fills cannot be projected."""
    engine, bus, store, venue = engine_bus_store

    def deliver_once():
        venue.on_call = lambda: None
        bus.publish(_fill_event("6"))

    venue.on_call = deliver_once
    with pytest.raises(RuntimeError, match="reconcil"):
        engine.modify(ORDER_ID, _modify_request("5"))

    assert engine.kill_switch, "an impossible modify must halt for reconciliation"
    _assert_converged(
        engine, store, status=OrderStatus.PARTIALLY_FILLED, quantity="10",
        filled="6", price="100", cash="9400",
    )
    assert not any(
        isinstance(e, OrderModified) for e in store.replay("orders")
    ), "the impossible modification must not be persisted"


def test_idempotent_retry_does_not_re_dispatch(engine_bus_store) -> None:
    """The second cancel replays the guard instead of calling the venue again."""
    engine, bus, store, venue = engine_bus_store
    venue.on_call = lambda: bus.publish(_fill_event("4"))
    cid = CorrelationId("cancel-race")

    first = engine.cancel(ORDER_ID, cid)
    venue.on_call = lambda: None
    second = engine.cancel(ORDER_ID, cid)

    assert second == first
    assert venue.cancelled == ["race-order"]


@pytest.mark.parametrize("operation", ["cancel", "modify"])
def test_venue_io_is_not_blocked_by_a_pending_fill_commit(
    engine_bus_store, operation
) -> None:
    """A fill parked mid-write must not stop the mutation from reaching the venue.

    The fill thread sits inside its durable append (which holds the cash-ledger
    transaction). The mutation on the main thread must still dispatch to the
    venue rather than serialising behind that write — otherwise a slow disk
    stalls cancels. The main-thread call has no lock to wait on, so it returns
    once the venue call completes; the fill thread is released afterwards.
    """
    engine, _bus, store, venue = engine_bus_store
    fill_appended = Event()
    release_fill = Event()
    original_append = store.append

    def pausing_append(event):
        seq = original_append(event)
        if isinstance(event, OrderFilled):
            fill_appended.set()
            assert release_fill.wait(3), "fill append never released"
        return seq

    store.append = pausing_append
    venue.on_call = lambda: None

    from threading import Thread

    filling = Thread(
        target=lambda: engine._apply_fill(_fill_event("4")),  # noqa: SLF001
        daemon=True,
    )
    filling.start()
    try:
        assert fill_appended.wait(3), "fill never reached its durable append"
        # The fill is parked inside its durable append holding the per-order
        # lock. Release it before the mutation's commit needs that lock: the
        # pending fill write must neither be starved by the commit nor time
        # out into a fail-closed append failure that re-cancels at the venue.
        release_fill.set()
        if operation == "cancel":
            engine.cancel(ORDER_ID, CorrelationId("cancel-race"))
            assert venue.cancelled == ["race-order"]
        else:
            engine.modify(ORDER_ID, _modify_request("20"))
            assert venue.modified == ["race-order"]
    finally:
        release_fill.set()
        filling.join(3)
        store.append = original_append


class _FailOnceOn:
    """Store wrapper: fail the first append of one event type, pass the rest."""

    def __init__(self, store, event_type):
        self._store = store
        self._event_type = event_type
        self._armed = True
        self.failed = False

    def append(self, event):
        if self._armed and isinstance(event, self._event_type):
            self._armed = False
            self.failed = True
            raise RuntimeError("injected append failure")
        return self._store.append(event)

    def replay(self, stream="orders"):
        return self._store.replay(stream)


def test_cancel_ack_append_failure_does_not_re_cancel_at_venue(engine_bus_store) -> None:
    """A dropped OrderCancelled append must not dispatch a second venue cancel.

    The venue cancel already succeeded when the ack append fails, so the
    fail-closed halt may stop new submissions but must not re-dispatch the
    cancel for the order being committed.
    """
    engine, _bus, store, venue = engine_bus_store
    failing = _FailOnceOn(store, OrderCancelled)
    engine._event_store = failing  # noqa: SLF001
    try:
        with pytest.raises(RuntimeError, match="order_cancelled_not_durable"):
            engine.cancel(ORDER_ID, CorrelationId("cancel-race"))
    finally:
        engine._event_store = store  # noqa: SLF001
    assert failing.failed, "the injected ack failure never fired"
    assert venue.cancelled == ["race-order"], "venue must see exactly one cancel"
    assert engine.kill_switch, "append failure must still halt new submissions"


def test_modify_ack_append_failure_does_not_retry_venue(engine_bus_store) -> None:
    """A dropped OrderModified append raises without a second venue modify."""
    engine, _bus, store, venue = engine_bus_store
    failing = _FailOnceOn(store, OrderModified)
    engine._event_store = failing  # noqa: SLF001
    try:
        with pytest.raises(RuntimeError, match="order_modified_not_durable"):
            engine.modify(ORDER_ID, _modify_request("20"))
    finally:
        engine._event_store = store  # noqa: SLF001
    assert failing.failed, "the injected ack failure never fired"
    assert venue.modified == ["race-order"], "venue must see exactly one modify"
    assert engine.kill_switch, "append failure must still halt new submissions"
