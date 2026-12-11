"""Correlation ID propagation contract - domain types."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderFilled, OrderPlaced
from tradex_domain.execution import Fill, Order, OrderReceipt, OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import CorrelationId, OrderId, Price, Quantity

_TS = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _inst() -> Equity:
    return Equity.of("NSE", "RELIANCE")


def _req(cid: str = "corr-1") -> OrderRequest:
    return OrderRequest(
        instrument=_inst(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(Decimal("1")),
        time_in_force=TimeInForce.DAY,
        correlation_id=CorrelationId(cid),
    )


def _order(cid: str = "corr-1") -> Order:
    return Order(
        order_id=OrderId("o-1"),
        instrument=_inst(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(Decimal("1")),
        price=None,
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.NEW,
        correlation_id=CorrelationId(cid),
    )


def test_fill_carries_correlation_id() -> None:
    fill = Fill(
        order_id=OrderId("o-1"),
        instrument=_inst(),
        side=OrderSide.BUY,
        quantity=Quantity(Decimal("1")),
        price=Price(Decimal("100")),
        timestamp=_TS,
        correlation_id=CorrelationId("corr-fill"),
    )
    assert fill.correlation_id == CorrelationId("corr-fill")


def test_order_receipt_carries_correlation_id() -> None:
    receipt = OrderReceipt(
        order_id=OrderId("o-1"),
        status=OrderStatus.ACK,
        message="submitted",
        correlation_id=CorrelationId("corr-receipt"),
    )
    assert receipt.correlation_id == CorrelationId("corr-receipt")


def test_domain_events_carry_correlation_id() -> None:
    placed = OrderPlaced(
        order=_order("corr-evt"), timestamp=_TS, correlation_id=CorrelationId("corr-evt")
    )
    assert placed.correlation_id == CorrelationId("corr-evt")

    fill = Fill(
        order_id=OrderId("o-1"),
        instrument=_inst(),
        side=OrderSide.BUY,
        quantity=Quantity(Decimal("1")),
        price=Price(Decimal("100")),
        timestamp=_TS,
        correlation_id=CorrelationId("corr-fill-evt"),
    )
    filled = OrderFilled(fill=fill, timestamp=_TS, correlation_id=CorrelationId("corr-fill-evt"))
    assert filled.correlation_id == CorrelationId("corr-fill-evt")
