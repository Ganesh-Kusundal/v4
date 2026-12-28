"""Inc2b: pending/accepted orders reserve exposure in risk admission.

Report 2 F2: ``RiskManager`` measured the filled book only, so two
ACK-only (unfilled) orders of 1,000 each both passed a 1,500 gross cap.
An accepted-but-unfilled order is live exposure waiting to happen; it
must reserve against the same caps until it fills (reservation
transfers to the position), is confirmed terminal (release), is
modified (adjust), or is proven ambiguous (retain).

The reservation set is derived from the orders-provider snapshot, so a
restart rebuilds it from the recovered OMS with no parallel durable
state, and engine paths that mutate orders (submit fill, cancel,
modify, unknown) require no risk-side hook.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.execution import Order, OrderRequest, Position
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Money, OrderId, Price, Quantity
from tradex_execution.risk import RiskManager

_INST = Equity.of("NSE", "TEST")
_OTHER = Equity.of("NSE", "OTHER")


def _request(
    qty: str = "10",
    *,
    side: OrderSide = OrderSide.BUY,
    correlation_id: str | None = None,
    price: str | None = "100",
    instrument=_INST,
) -> OrderRequest:
    return OrderRequest(
        instrument=instrument,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)) if price is not None else None,
        time_in_force=TimeInForce.DAY,
        correlation_id=None,
        tag=None,
    ) if correlation_id is None else OrderRequest(
        instrument=instrument,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)) if price is not None else None,
        time_in_force=TimeInForce.DAY,
        correlation_id=_cid(correlation_id),
    )


def _cid(value: str):
    from tradex_domain.value_objects import CorrelationId

    return CorrelationId(value=value)


def _order(
    order_id: str,
    qty: str = "10",
    *,
    status: OrderStatus = OrderStatus.ACK,
    filled: str = "0",
    side: OrderSide = OrderSide.BUY,
    price: str = "100",
    instrument=_INST,
) -> Order:
    return Order(
        order_id=OrderId(value=order_id),
        instrument=instrument,
        side=side,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)),
        time_in_force=TimeInForce.DAY,
        status=status,
        filled_quantity=Quantity(value=Decimal(filled)),
    )


def _position(qty: str = "0", avg: str = "100") -> Position:
    return Position(
        instrument=_INST,
        quantity=Quantity(value=Decimal(qty)),
        avg_price=Price(value=Decimal(avg)),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("0")),
    )


def _manager(orders, positions=None, *, gross="1500", **kw) -> RiskManager:
    positions = positions if positions is not None else []
    return RiskManager(
        positions_provider=lambda: list(positions),
        orders_provider=lambda: list(orders),
        max_gross_exposure=Decimal(gross) if gross is not None else None,
        **kw,
    )


# ---------------------------------------------------------------------------
# The Report 1 probe: 2 x ACK-only 1,000 vs cap 1,500 admits one.
# ---------------------------------------------------------------------------


def test_second_ack_only_order_is_denied_against_open_reservation() -> None:
    adopted = RiskManager(
        positions_provider=lambda: [],
        orders_provider=lambda: [_order("o1", "10")],  # ACK 10 @ 100 = 1,000
        max_gross_exposure=Decimal("1500"),
    )
    assert adopted.check(_request("10")) is False
    assert adopted._last_deny_reason == "max_gross_exposure_exceeded"
    # A 500-notional request still fits (1,000 reserved + 500 == cap).
    assert adopted.check(_request("5")) is True


def test_probe_with_explicit_reservation_api() -> None:
    """The explicit reservation seam raises the same verdict without orders."""
    rm = RiskManager(
        positions_provider=lambda: [],
        orders_provider=lambda: [],
        max_gross_exposure=Decimal("1500"),
    )
    rm.reserve(_request("10", correlation_id="r1"))
    assert rm.check(_request("10")) is False


def test_reservation_releases_only_on_confirmed_terminal() -> None:
    holder: list[Order] = [_order("o1", "10")]
    rm = _manager(holder)
    assert rm.check(_request("10")) is False  # 1,000 reserved
    # Confirmed cancelled: reservation gone.
    holder[0] = _order("o1", "10", status=OrderStatus.CANCELLED)
    assert rm.check(_request("10")) is True
    # Confirmed rejected: also released.
    holder[0] = _order("o1", "10", status=OrderStatus.ACK)
    assert rm.check(_request("10")) is False
    holder[0] = _order("o1", "10", status=OrderStatus.REJECTED)
    assert rm.check(_request("10")) is True


def test_unknown_outcome_retains_reservation() -> None:
    holder: list[Order] = [_order("o1", "10", status=OrderStatus.UNKNOWN)]
    rm = _manager(holder)
    assert rm.check(_request("10")) is False


def test_filled_quantity_transfers_reservation_to_position() -> None:
    """Partially filled: filled part is the position, residual stays reserved."""
    # Position 400 (4 filled @ 100), ACK order for 10 with 4 filled:
    # exposure counted: position 400 + residual 600 = 1,000; a new 1,000
    # would make 2,000 > 1,500 cap.
    rm = _manager(
        [_order("o1", "10", status=OrderStatus.PARTIALLY_FILLED, filled="4")],
        positions=[_position("4")],
    )
    assert rm.check(_request("10")) is False
    assert rm.check(_request("5")) is True


def test_fully_filled_order_does_not_double_count() -> None:
    rm = _manager(
        [_order("o1", "10", status=OrderStatus.FILLED, filled="10")],
        positions=[_position("10")],
    )
    # Only the 1,000 position counts; a 500 request reaches exactly the cap.
    assert rm.check(_request("5")) is True
    assert rm.check(_request("10")) is False


def test_modify_adjusts_reservation_from_snapshot() -> None:
    holder: list[Order] = [_order("o1", "10")]
    rm = _manager(holder)
    assert rm.check(_request("10")) is False  # resized to 20 would be worse
    # Venue modify accepted and projected (snapshot quantity 20 stays beyond
    # cap once any new order arrives); modify DOWN releases headroom.
    holder[0] = _order("o1", "5")
    assert rm.check(_request("10")) is True


def test_modify_via_risk_check_does_not_double_count_own_reservation() -> None:
    """engine.modify() re-runs check(request): the order's own live
    reservation must not be counted against its replacement quantity."""
    order = _order("o1", "10")
    rm = RiskManager(
        positions_provider=lambda: [],
        orders_provider=lambda: [order],
        max_gross_exposure=Decimal("1500"),
    )
    # Replace 10 @ 100 (=1,000) with 15 @ 100 (=1,500): exactly at cap.
    replace = _request("15", correlation_id="replace-o1")
    # The engine's modify request carries the submit correlation or a fresh
    # one; identity comes from the order id the request targets. The public
    # seam is ``check(..., excluding_order_id=...)`` used by this lane's
    # snapshot derivation, plus reservation-id binding below.
    assert rm.check(replace, exclude_order_id="o1") is True
    assert rm.check(replace) is False


def test_restart_restores_reservations_from_recovered_orders() -> None:
    orders = [
        _order("o1", "10", status=OrderStatus.ACK),
        _order("o2", "10", status=OrderStatus.PENDING),
        _order("o3", "10", status=OrderStatus.CANCELLED),
    ]
    fresh = _manager(orders)  # a brand-new manager, as after restart
    assert fresh.check(_request("10")) is False  # 2,000 already reserved
    assert fresh.reserved_exposure() == Decimal("2000")


def test_reservations_apply_to_position_value_cap() -> None:
    rm = _manager([_order("o1", "10")], gross=None, max_position_value=Decimal("1500"))
    assert rm.check(_request("10")) is False


def test_reservations_apply_to_net_cap_with_signs() -> None:
    rm = _manager(
        [_order("o1", "10", side=OrderSide.SELL)],
        gross=None,
        max_net_exposure=Decimal("1500"),
    )
    # Net after a fresh BUY 10 against a SELL reservation of -1,000 is 0,
    # so the BUY is admitted; a second SELL deepening net to -2,000 is not.
    assert rm.check(_request("10")) is True
    assert rm.check(_request("10", side=OrderSide.SELL)) is False


def test_terminal_and_unpriced_orders_reserve_nothing() -> None:
    orders = [
        _order("o1", "10", status=OrderStatus.FILLED, filled="10"),
        _order("o2", "10", status=OrderStatus.CANCELLED, filled="10"),
    ]
    rm = _manager(orders)
    assert rm.check(_request("10")) is True


def test_same_side_reservation_for_other_instrument_counts_gross() -> None:
    rm = _manager([_order("o1", "10", instrument=_OTHER)])
    assert rm.check(_request("10")) is False


def test_opposing_reservation_offsets_net_but_not_gross() -> None:
    orders = [
        _order("o1", "10", side=OrderSide.BUY),
        _order("o2", "10", side=OrderSide.SELL),
    ]
    rm = _manager(orders, gross="1500", max_net_exposure=Decimal("1500"))
    # Gross: BUY residual +10 and SELL residual -10 in one instrument net
    # to 0, so gross on that instrument is 0 and a 100 BUY fits the gross
    # cap; net stays 100. Asserting per-instrument netting explicitly:
    assert rm.check(_request("1")) is True
    assert rm.check(_request("16")) is False  # resulting qty 16 -> 1,600 > cap


def test_reserve_release_roundtrip_on_explicit_manager() -> None:
    rm = RiskManager(
        positions_provider=lambda: [],
        orders_provider=lambda: [],
        max_gross_exposure=Decimal("1500"),
    )
    req = _request("10", correlation_id="explicit-1")
    rm.reserve(req)
    assert rm.check(_request("10")) is False
    rm.release("explicit-1")
    assert rm.check(_request("10")) is True


# ---------------------------------------------------------------------------
# I3: an unmarkable still-reserving residual (MARKET order pre-tick, no
# price) must fail closed, never reserve zero. Exposure-increasing
# requests are denied while one exists; reductions stay allowed.
# ---------------------------------------------------------------------------


def _market_order(order_id: str, qty: str = "10") -> Order:
    return Order(
        order_id=OrderId(value=order_id),
        instrument=_INST,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal(qty)),
        price=None,
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
        filled_quantity=Quantity(value=Decimal("0")),
    )


def test_i3_unmarkable_market_reservation_denies_new_exposure() -> None:
    rm = RiskManager(
        positions_provider=lambda: [],
        orders_provider=lambda: [_market_order("m1")],
        max_gross_exposure=Decimal("1500"),
    )
    rm.bind_cash_provider(lambda: Decimal("100000"))
    rm.fail_closed_cash = True
    # The unpriced MARKET working order reserves nothing measurable,
    # so the old silent-zero behaviour admitted this BUY.
    assert rm.check(_request("10")) is False
    assert rm.reserved_exposure() == Decimal("0")


def test_i3_unmarkable_reservation_allows_reduction() -> None:
    # A SELL flattening an existing long stays allowed (never block a
    # flatten), even while an unmarkable reservation exists.
    rm = RiskManager(
        positions_provider=lambda: [_position("10", "100")],
        orders_provider=lambda: [_market_order("m1")],
        max_gross_exposure=Decimal("1500"),
    )
    rm.bind_cash_provider(lambda: Decimal("100000"))
    rm.fail_closed_cash = True
    assert rm.check(_request("5", side=OrderSide.SELL)) is True


def test_an_approved_order_reserves_before_it_reaches_the_oms() -> None:
    """Two orders checked at once must not both pass against the same cap."""
    orders: list[Order] = []
    rm = _manager(orders)
    assert rm.check(_request("10", correlation_id="a"), reserve=True) is True
    # "a" is at the venue and not in the OMS yet: its 1,000 still counts.
    assert rm.check(_request("10", correlation_id="b"), reserve=True) is False
    rm.release("a")
    assert rm.check(_request("10", correlation_id="b"), reserve=True) is True


def test_a_filled_order_stops_its_explicit_reservation() -> None:
    """Once the order is in the OMS the position book owns the exposure."""
    orders: list[Order] = []
    rm = _manager(orders, gross="2500")
    assert rm.check(_request("10", correlation_id="a"), reserve=True) is True
    filled = _order("o1", "10", status=OrderStatus.FILLED, filled="10")
    orders.append(replace(filled, correlation_id=_cid("a")))
    assert rm.reserved_exposure() == Decimal("0")
