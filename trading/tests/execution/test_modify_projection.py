"""Task 20 item 12: modify() must project product_type (and side) to the OMS.

``ExecutionEngine.modify`` dispatched the request to the venue (whose
modify payloads carry both ``productType``/``product`` and
``transactionType`` — see Dhan/Upstox ``_order_payload``) but its
``dataclasses.replace`` projection omitted ``product_type`` and
``side``, so the OMS cache retained the old values while the venue
held the new ones. The projection runs only after the venue dispatch
returns without raising, so projecting exactly what the venue accepted
can never desync on a venue rejection.
"""

from __future__ import annotations

from decimal import Decimal

from tradex_application.orders import build_modify_request
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, ProductType, TimeInForce
from tradex_domain.events import OrderPlaced
from tradex_domain.execution import Order, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.recovery import InMemoryEventStore
from tradex_reactive.bus import ReactiveBus

INSTRUMENT = Equity.of("NSE", "RELIANCE")
ORDER_ID = OrderId("o-proj")


def _engine_with_order(
    *, product: ProductType = ProductType.INTRADAY, side: OrderSide = OrderSide.BUY
) -> tuple[ExecutionEngine, InMemoryEventStore]:
    bus = ReactiveBus()
    store = InMemoryEventStore()
    engine = ExecutionEngine(bus, SimulatedFillSource(), event_store=store)
    original = Order(
        order_id=ORDER_ID,
        instrument=INSTRUMENT,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        product_type=product,
        status=OrderStatus.ACK,
    )
    store.append(OrderPlaced(order=original))
    engine.cache.update_order(original)
    return engine, store


def _modify_request(
    *,
    product: ProductType = ProductType.INTRADAY,
    side: OrderSide = OrderSide.BUY,
    correlation: str = "m-1",
) -> OrderRequest:
    return OrderRequest(
        instrument=INSTRUMENT,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal("10")),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        product_type=product,
        correlation_id=CorrelationId(correlation),
    )


def test_explicit_product_change_projects_to_oms_cache() -> None:
    engine, _store = _engine_with_order(product=ProductType.INTRADAY)
    try:
        modified = engine.modify(
            ORDER_ID,
            _modify_request(product=ProductType.DELIVERY, correlation="m-prod"),
        )
        assert modified.product_type is ProductType.DELIVERY
        cached = engine.cache.get_order(ORDER_ID.value)
        assert cached is not None
        assert cached.product_type is ProductType.DELIVERY
    finally:
        engine.shutdown()


def test_explicit_side_change_projects_to_oms_cache() -> None:
    engine, _store = _engine_with_order(side=OrderSide.BUY)
    try:
        modified = engine.modify(
            ORDER_ID,
            _modify_request(side=OrderSide.SELL, correlation="m-side"),
        )
        assert modified.side is OrderSide.SELL
        cached = engine.cache.get_order(ORDER_ID.value)
        assert cached is not None
        assert cached.side is OrderSide.SELL
    finally:
        engine.shutdown()


def test_omitted_product_preserved_via_shaping_defaults() -> None:
    """8c shaping defaults omitted fields to the existing order; the
    projection then keeps that (existing) product in the OMS."""
    engine, _store = _engine_with_order(product=ProductType.DELIVERY)
    try:
        existing = engine.cache.get_order(ORDER_ID.value)
        assert existing is not None
        shaped = build_modify_request(
            existing,
            {"quantity": "12"},
            INSTRUMENT,
            CorrelationId("m-omit"),
        )
        assert shaped.product_type is ProductType.DELIVERY
        modified = engine.modify(ORDER_ID, shaped)
        assert modified.product_type is ProductType.DELIVERY
        cached = engine.cache.get_order(ORDER_ID.value)
        assert cached is not None
        assert cached.product_type is ProductType.DELIVERY
        assert cached.quantity.value == Decimal("12")
    finally:
        engine.shutdown()
