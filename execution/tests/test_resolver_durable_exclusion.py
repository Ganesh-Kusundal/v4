"""Inc2c: resolver excludes durable trade identities BEFORE the delta allowance.

Report 2 F4: a fresh ``TradeBookFillIdResolver`` starts with an empty
``_given`` set, so after a restart the first cumulative update can hand
out an already-durable (previous-process) trade when it appears *before*
a new trade in the book, consuming the quantity allowance that belonged
to the new trade. The new trade is then skipped by the allowance break
and the position under-counts by one lot.

The fix seeds the resolver with the engine's durable fill identities
(``DurableFillDedup`` over the event store). Durable exclusion must
happen before allowance accounting in every book ordering:
old-then-new, new-then-old, and equal lots.

These tests use a real ``SQLiteEventStore`` + ``DurableFillDedup`` so the
restart is a real one: process 1 applies T1 through the engine, process 2
constructs a fresh resolver seeded from the same store.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderFilled
from tradex_domain.execution import Fill, Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import BrokerFillSource
from tradex_execution.idempotency import DurableFillDedup
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.live_fill_bridge import LiveFillBridge, TradeBookFillIdResolver

INSTRUMENT = Equity.of("NSE", "RELIANCE")
BROKER_ORDER_ID = "dhan-order-1"
ORDER_PRICE = Decimal("2500")


class _AckBroker:
    owns_position_projection = False

    def __init__(self) -> None:
        self.submitted: list[OrderRequest] = []

    def submit_order(self, request: OrderRequest) -> object:
        self.submitted.append(request)
        return BROKER_ORDER_ID


class _OrderStream:
    def __init__(self) -> None:
        self._handler = None

    def subscribe_orders(self, handler) -> object:
        self._handler = handler
        return _Noop()

    def emit(self, order: Order) -> None:
        if self._handler is not None:
            self._handler(order)


class _Noop:
    def dispose(self) -> None:
        pass


def _trade(trade_id: str, quantity: str, price: str) -> dict:
    return {
        "orderId": BROKER_ORDER_ID,
        "tradeId": trade_id,
        "tradedQuantity": quantity,
        "tradedPrice": price,
    }


def _fill_for(trade_id: str, quantity: str, price: str) -> Fill:
    return Fill(
        order_id=OrderId(value=BROKER_ORDER_ID),
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        quantity=Quantity(value=Decimal(quantity)),
        price=Price(value=Decimal(price)),
        fill_id=trade_id,
    )


def _request(correlation_id: str) -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=ORDER_PRICE),
        time_in_force=TimeInForce.DAY,
        correlation_id=CorrelationId(value=correlation_id),
    )


def _stream_order(correlation_id: str, *, filled: int) -> Order:
    return Order(
        order_id=OrderId(value=BROKER_ORDER_ID),
        instrument=INSTRUMENT,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=ORDER_PRICE),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.PARTIALLY_FILLED,
        correlation_id=CorrelationId(value=correlation_id),
        filled_quantity=Quantity(value=Decimal(filled)),
    )


def _seed_store(tmp_path: Path, durable_trades: list[tuple[str, str, str]]) -> SQLiteEventStore:
    """Process 1: record durable trades T* via the real durable dedup."""
    store = SQLiteEventStore(tmp_path / "events.db")
    dedup = DurableFillDedup(store)
    for trade_id, qty, price in durable_trades:
        assert dedup.check_and_record(_fill_for(trade_id, qty, price)) is False
    return store


def _restarted_bridge(
    store: SQLiteEventStore,
    rows: list[dict],
    *,
    cash: Decimal = Decimal("1000000"),
) -> tuple[ExecutionEngine, ReactiveBus, _OrderStream, list]:
    """Process 2: fresh engine + resolver seeded from durable identities."""
    bus = ReactiveBus()
    engine = ExecutionEngine(
        bus,
        BrokerFillSource(_AckBroker()),
        event_store=store,
        cash=cash,
    )
    resolver = TradeBookFillIdResolver(
        lambda: list(rows),
        durable_seen=lambda order_id, trade_id: DurableFillDedup(store).seen(
            _fill_for(trade_id, "3", str(ORDER_PRICE))
        ),
    )
    stream = _OrderStream()
    LiveFillBridge(bus, engine, stream.subscribe_orders, trade_id_resolver=resolver)
    published: list = []
    bus.of_type(OrderFilled).subscribe(published.append)
    return engine, bus, stream, published


def _position_qty(engine: ExecutionEngine) -> Decimal:
    positions = engine.cache.all_positions()
    return positions[0].quantity.value if positions else Decimal("0")


def test_old_then_new_after_restart_books_only_the_new_trade(tmp_path: Path) -> None:
    """Bridge-level restart: T1 durable, cumulative update covers T1+T2.

    The restarted engine's cache carries the recovered order at filled=3
    (process 1's fill), so the delta is 3 with allowance for exactly one
    lot. Old-then-new ordering must not let T1 consume that allowance.
    """
    store = _seed_store(tmp_path, [("T1", "3", "2500")])
    try:
        engine, bus, stream, published = _restarted_bridge(
            store,
            rows=[_trade("T1", "3", "2500"), _trade("T2", "3", "2510")],
        )
        try:
            engine.submit(_request("cid-2c-a"))
            cached = engine.cache.all_orders()[0]
            # Model process-1 recovery: filled_quantity=3 in the OMS, and the
            # position that fill booked. The bridge delta for cumulative 6
            # is then exactly one lot.
            recovered = cached.transition_to(
                OrderStatus.PARTIALLY_FILLED,
                filled_quantity=Quantity(value=Decimal("3")),
            )
            engine.cache.update_order(recovered)
            stream.emit(_stream_order("cid-2c-a", filled=6))
            assert [f.fill.fill_id for f in published] == ["T2"]
            assert [f.fill.price.value for f in published] == [Decimal("2510")]
        finally:
            engine.shutdown()
            bus.dispose()
    finally:
        store.close()


def test_resolver_excludes_durable_before_allowance_old_then_new(tmp_path: Path) -> None:
    store = _seed_store(tmp_path, [("T1", "3", "2500")])
    try:
        resolver = TradeBookFillIdResolver(
            lambda: [_trade("T1", "3", "2500"), _trade("T2", "3", "2510")],
            durable_seen=lambda oid, tid: DurableFillDedup(store).seen(_fill_for(tid, "3", "2500")),
        )
        # Allowance is one lot (3): T1 durable-excluded, T2 gets the room.
        assert [t.trade_id for t in resolver.next_trades(BROKER_ORDER_ID, limit=Decimal("3"))] == [
            "T2"
        ]
    finally:
        store.close()


def test_resolver_excludes_durable_before_allowance_new_then_old(tmp_path: Path) -> None:
    store = _seed_store(tmp_path, [("T1", "3", "2500")])
    try:
        resolver = TradeBookFillIdResolver(
            lambda: [_trade("T2", "3", "2510"), _trade("T1", "3", "2500")],
            durable_seen=lambda oid, tid: DurableFillDedup(store).seen(_fill_for(tid, "3", "2500")),
        )
        assert [t.trade_id for t in resolver.next_trades(BROKER_ORDER_ID, limit=Decimal("3"))] == [
            "T2"
        ]
    finally:
        store.close()


def test_resolver_equal_lots_after_restart_only_new_lot_handed_out(tmp_path: Path) -> None:
    store = _seed_store(tmp_path, [("T1", "3", "2500")])
    try:
        resolver = TradeBookFillIdResolver(
            lambda: [_trade("T1", "3", "2500"), _trade("T2", "3", "2500")],
            durable_seen=lambda oid, tid: DurableFillDedup(store).seen(_fill_for(tid, "3", "2500")),
        )
        assert [t.trade_id for t in resolver.next_trades(BROKER_ORDER_ID, limit=Decimal("3"))] == [
            "T2"
        ]
        assert resolver.next_trades(BROKER_ORDER_ID, limit=Decimal("3")) == ()
    finally:
        store.close()
