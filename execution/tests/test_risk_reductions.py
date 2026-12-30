"""D1: an order proven to only reduce a position is never refused by a size,
cash, exposure or rate gate."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.execution import Order, OrderRequest, Position
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Money, OrderId, Price, Quantity
from tradex_execution.risk import RiskManager

SELL, BUY = OrderSide.SELL, OrderSide.BUY
D = Decimal
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
_INST = Equity.of("NSE", "TEST")


def _cid(value: str):
    from tradex_domain.value_objects import CorrelationId

    return CorrelationId(value=value)


def _request(
    qty: str = "10",
    *,
    side: OrderSide = OrderSide.BUY,
    correlation_id: str | None = None,
) -> OrderRequest:
    return OrderRequest(
        instrument=_INST,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal("100")),
        time_in_force=TimeInForce.DAY,
        correlation_id=_cid(correlation_id) if correlation_id is not None else None,
    )


def _position(qty: str, price: str = "100", instrument=_INST) -> Position:
    return Position(
        instrument=instrument,
        quantity=Quantity(value=Decimal(qty)),
        avg_price=Price(value=Decimal(price)),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("0")),
    )


def held(qty: str):
    return lambda: [_position(qty)]


@pytest.mark.parametrize("cap", [
    {"max_order_value": D("5000")},
    {"max_position_value": D("3000")},
    {"max_gross_exposure": D("3000")},
    {"max_net_exposure": D("3000")},
])
def test_partial_close_passes_caps_it_is_still_above(cap):
    rm = RiskManager(positions_provider=held("100"), **cap)
    assert rm.check(_request("60", side=SELL)) is True


def test_close_passes_a_used_up_rate_limit_and_still_counts():
    rm = RiskManager(positions_provider=held("100"), max_orders_per_minute=1)
    assert rm.check(_request("10", side=SELL), NOW) is True
    assert rm.check(_request("90", side=SELL), NOW) is True
    assert rm.check(_request("1", side=BUY), NOW) is False


def test_short_cover_does_not_need_cash():
    rm = RiskManager(positions_provider=held("-10"), allow_short=True)
    rm.bind_cash_provider(lambda: D("500"))
    assert rm.check(_request("10", side=BUY)) is True


def test_two_closes_cannot_both_be_reductions():
    rm = RiskManager(positions_provider=held("100"), max_order_value=D("5000"))
    assert rm.check(_request("100", side=SELL, correlation_id="a"), reserve=True) is True
    assert rm.check(_request("100", side=SELL, correlation_id="b"), reserve=True) is False


def test_order_larger_than_the_position_faces_every_gate():
    rm = RiskManager(positions_provider=held("100"), allow_short=True, max_order_value=D("5000"))
    assert rm.check(_request("150", side=SELL)) is False


def test_unreadable_positions_prove_nothing():
    def broken():
        raise RuntimeError("down")

    rm = RiskManager(positions_provider=broken, allow_short=True, max_order_value=D("5000"))
    assert rm._is_proven_reduction(_request("60", side=SELL)) is False


def test_live_switch_still_blocks_a_close():
    rm = RiskManager(positions_provider=held("100"), live_orders_enabled=False)
    assert rm.check(_request("100", side=SELL)) is False


def _order(
    qty: str, *, filled: str = "0", status: OrderStatus = OrderStatus.ACK,
    order_type: OrderType = OrderType.LIMIT,
) -> Order:
    return Order(
        order_id=OrderId(value="w1"),
        instrument=_INST,
        side=SELL,
        order_type=order_type,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal("100")) if order_type is OrderType.LIMIT else None,
        time_in_force=TimeInForce.DAY,
        status=status,
        filled_quantity=Quantity(value=Decimal(filled)),
    )


def _down():
    raise RuntimeError("down")


@pytest.mark.parametrize(("orders_provider", "qty", "exclude", "expected"), [
    pytest.param(lambda: [_order("50")], "60", None, False, id="working"),
    pytest.param(lambda: [_order("50")], "50", None, True, id="working-fits"),
    pytest.param(lambda: [_order("100", filled="70")], "70", None, True, id="residual-fits"),
    pytest.param(lambda: [_order("100", filled="70")], "80", None, False, id="residual"),
    pytest.param(
        lambda: [_order("50", order_type=OrderType.MARKET)], "60", None, False,
        id="unpriced-market",
    ),
    pytest.param(_down, "60", None, False, id="provider-raises"),
    pytest.param(lambda: [_order("100")], "60", "w1", True, id="excluded"),
    pytest.param(lambda: [_order("100")], "60", "other", False, id="not-excluded"),
])
def test_proof_counts_working_orders(orders_provider, qty, exclude, expected):
    rm = RiskManager(positions_provider=held("100"))
    rm.set_orders_provider(orders_provider)
    request = _request(qty, side=SELL)
    assert rm._is_proven_reduction(request, exclude_order_id=exclude) is expected


def test_fill_landing_between_the_reads_proves_nothing():
    positions = [_position("100")]

    def orders():
        # The working SELL 100 fills while the proof is reading.
        positions[:] = [_position("0")]
        return [_order("100", filled="100", status=OrderStatus.FILLED)]

    rm = RiskManager(positions_provider=lambda: list(positions))
    rm.set_orders_provider(orders)
    assert rm._is_proven_reduction(_request("100", side=SELL)) is False
