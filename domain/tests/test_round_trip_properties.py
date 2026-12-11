"""W2A T2: position is the fold of fills; round trips conserve quantity and net PnL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from tradex_domain.enums import OrderSide
from tradex_domain.execution import Fill
from tradex_domain.instruments import Equity
from tradex_domain.position_math import apply_fill
from tradex_domain.trades import pair_round_trips
from tradex_domain.value_objects import Money, OrderId, Price, Quantity

T0 = datetime(2026, 12, 1, 9, 15, tzinfo=UTC)
INST = Equity.of("NSE", "RELIANCE")

_leg = st.tuples(
    st.sampled_from([OrderSide.BUY, OrderSide.SELL]),
    st.integers(1, 20),
    st.integers(1, 500),
    st.integers(0, 5),
)


def _fills(legs: list[tuple[OrderSide, int, int, int]], *, flatten: bool) -> list[Fill]:
    net = 0
    out: list[Fill] = []
    for i, (side, qty, price, fee) in enumerate(legs):
        net += qty if side is OrderSide.BUY else -qty
        out.append(_fill(i, side, qty, price, fee))
    if flatten and net:
        side = OrderSide.SELL if net > 0 else OrderSide.BUY
        out.append(_fill(len(legs), side, abs(net), 100, 1))
    return out


def _fill(i: int, side: OrderSide, qty: int, price: int, fee: int) -> Fill:
    return Fill(
        order_id=OrderId(f"o{i}"),
        instrument=INST,
        side=side,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)),
        timestamp=T0 + timedelta(minutes=i),
        fees=Money(amount=Decimal(fee)),
    )


def _signed(f: Fill) -> Decimal:
    return f.quantity.value if f.side is OrderSide.BUY else -f.quantity.value


@given(st.lists(_leg, min_size=1, max_size=30))
def test_position_equals_fold_of_fills(legs: list[tuple[OrderSide, int, int, int]]) -> None:
    fills = _fills(legs, flatten=False)
    position = None
    for fill in fills:
        position = apply_fill(position, fill)
    assert position is not None
    assert position.quantity.value == sum(_signed(f) for f in fills)


@given(st.lists(_leg, min_size=1, max_size=30))
def test_pair_round_trips_conserves_quantity_and_net_pnl(
    legs: list[tuple[OrderSide, int, int, int]],
) -> None:
    fills = _fills(legs, flatten=True)
    trades = pair_round_trips(fills)

    # Ending flat, every unit traded is opened once and closed once.
    assert sum(t.quantity for t in trades) * 2 == sum(f.quantity.value for f in fills)

    cash = sum(
        (-_signed(f)) * f.price.value - f.fees.amount  # type: ignore[union-attr]
        for f in fills
    )
    assert abs(sum(t.net_pnl for t in trades) - cash) < Decimal("1e-9")
    assert all(t.net_pnl == t.gross_pnl - t.costs for t in trades)
