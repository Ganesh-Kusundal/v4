"""PaperBroker.modify_order must honor the new trigger_price (audit M4)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from tradex_domain import Equity, OrderRequest, OrderSide, OrderType, Price, Quantity

from tradex_brokers.paper.adapter import PaperBroker


def _clock() -> datetime:
    """Pinned in-session instant; PaperBroker's session gate needs 09:15-15:30 IST."""
    return datetime(2026, 7, 15, 10, 30)


def _sl_request(trigger: str) -> OrderRequest:
    return OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.STOP_LIMIT,
        quantity=Quantity(Decimal("10")),
        price=Price(Decimal("99.00")),
        trigger_price=Price(Decimal(trigger)),
    )


def test_modify_replaces_trigger_price() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    order_id = broker.submit_order(_sl_request("100.00"))
    assert broker.get_order(order_id).trigger_price is not None
    assert broker.get_order(order_id).trigger_price.value == Decimal("100.00")

    modified = broker.modify_order(order_id, _sl_request("95.00"))

    assert modified.trigger_price is not None
    assert modified.trigger_price.value == Decimal("95.00")
    assert broker.get_order(order_id).trigger_price.value == Decimal("95.00")


def test_modify_without_trigger_keeps_existing() -> None:
    broker = PaperBroker(auto_fill=False, clock=_clock)
    order_id = broker.submit_order(_sl_request("100.00"))
    keep = OrderRequest(
        instrument=Equity.of("NSE", "RELIANCE"),
        side=OrderSide.BUY,
        order_type=OrderType.STOP_LIMIT,
        quantity=Quantity(Decimal("10")),
        price=Price(Decimal("98.00")),
    )

    modified = broker.modify_order(order_id, keep)

    assert modified.trigger_price is not None
    assert modified.trigger_price.value == Decimal("100.00")
