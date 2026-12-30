"""A reduce-only signal can close a position; it can never open one."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_domain import OrderSide
from tradex_domain.enums import OrderStatus
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Quantity
from tradex_reactive.bus import ReactiveBus
from tradex_strategy.core.engine import ReactiveStrategyEngine
from tradex_strategy.core.signal_builder import build_signal
from tradex_strategy.core.sizing import HeldClampSizer, PositionSizer

INSTRUMENT = Equity.of("NSE", "RELIANCE")
PRICE = Decimal("1000")


def _size(side: OrderSide, held: int, *, reduce_only: bool = True):
    inner = PositionSizer(
        max_order_value=Decimal("100000"), fallback_notional=Decimal("100000"),
    )
    signal = build_signal(INSTRUMENT, side, "exit", reduce_only=reduce_only)
    return HeldClampSizer(inner, lambda _i: Decimal(held)).size(
        signal, reference_price=PRICE
    )


def test_exit_with_nothing_held_is_refused() -> None:
    decision = _size(OrderSide.SELL, held=0)
    assert decision.quantity is None
    assert "nothing" in decision.reason


def test_cover_with_nothing_held_is_refused() -> None:
    assert _size(OrderSide.BUY, held=0).quantity is None


def test_exit_on_the_wrong_side_is_refused() -> None:
    """A SELL exit while short would add to the short, not reduce it."""
    assert _size(OrderSide.SELL, held=-10).quantity is None


def test_exit_against_a_position_is_clamped_to_it() -> None:
    decision = _size(OrderSide.SELL, held=10)
    assert decision.quantity is not None and decision.quantity.value == Decimal("10")


def test_an_ordinary_signal_with_nothing_held_is_still_an_entry() -> None:
    decision = _size(OrderSide.SELL, held=0, reduce_only=False)
    assert decision.quantity is not None and decision.quantity.value == Decimal("100")


def test_reduce_only_exit_flattens_a_position_larger_than_its_notional_size() -> None:
    """Sized by notional an entry is 100 (the ceiling); the position is 150.

    Risk lets a proven reduction through whatever its value, so the exit
    closes everything held.
    """
    decision = _size(OrderSide.SELL, held=150)
    assert decision.quantity is not None and decision.quantity.value == Decimal("150")


def test_an_ordinary_partial_exit_keeps_its_own_size() -> None:
    decision = _size(OrderSide.SELL, held=150, reduce_only=False)
    assert decision.quantity is not None and decision.quantity.value == Decimal("100")


def test_reduce_only_exit_does_not_call_inner_sizer_or_warn(caplog) -> None:
    """Reduce-only exits have no stop declared; they must not trigger fallback warnings."""
    class _SpySizer:
        max_order_value = Decimal("100000")

        def contract(self, _instrument):
            return None

        def size(self, _signal, *, reference_price):
            raise AssertionError("inner.size must not be called for reduce-only exits")

    signal = build_signal(INSTRUMENT, OrderSide.SELL, "exit", reduce_only=True)
    with caplog.at_level("WARNING"):
        flat = HeldClampSizer(_SpySizer(), lambda _i: Decimal(0)).size(
            signal, reference_price=PRICE
        )
        open_pos = HeldClampSizer(_SpySizer(), lambda _i: Decimal(10)).size(
            signal, reference_price=PRICE
        )
    assert flat.quantity is None
    assert open_pos.quantity is not None and open_pos.quantity.value == Decimal("10")
    assert caplog.records == []


def _engine_exit(side: OrderSide, *, held: int, orders: list, reduce_only: bool = False):
    position = SimpleNamespace(
        instrument=INSTRUMENT, strategy_id="mine", quantity=Quantity(Decimal(held)),
    )
    engine = ReactiveStrategyEngine(
        ReactiveBus(), lambda _r: None,
        sizer=PositionSizer(max_order_value=Decimal("100000"), fallback_notional=Decimal("100000")),
        positions_provider=lambda: [position], orders_provider=lambda: orders,
    )
    signal = build_signal(INSTRUMENT, side, "exit", reduce_only=reduce_only)
    return engine._sizer_for("mine").size(signal, reference_price=PRICE)


def _working(side: OrderSide, qty: int, filled: int = 0, *, owner: str = "mine",
             status: OrderStatus = OrderStatus.ACK):
    return SimpleNamespace(
        instrument=INSTRUMENT, side=side, strategy_id=owner, status=status,
        quantity=Quantity(Decimal(qty)), filled_quantity=Quantity(Decimal(filled)),
    )


@pytest.mark.parametrize("reduce_only", [False, True])
@pytest.mark.parametrize(("side", "held"), [(OrderSide.SELL, 50), (OrderSide.BUY, -50)])
def test_an_exit_is_sized_to_what_working_exits_leave_open(side, held, reduce_only) -> None:
    orders = [_working(side, 30, filled=10)]
    decision = _engine_exit(side, held=held, orders=orders, reduce_only=reduce_only)
    assert decision.quantity.value == 30


@pytest.mark.parametrize("reduce_only", [False, True])
def test_an_exit_is_refused_when_working_exits_cover_the_holding(reduce_only) -> None:
    decision = _engine_exit(
        OrderSide.SELL, held=50, orders=[_working(OrderSide.SELL, 60)], reduce_only=reduce_only,
    )
    assert decision.quantity is None
    assert "already working" in decision.reason


def test_only_this_strategys_open_closing_orders_shrink_an_exit() -> None:
    orders = [
        _working(OrderSide.SELL, 20, owner="other"),
        _working(OrderSide.BUY, 20),
        _working(OrderSide.SELL, 20, status=OrderStatus.CANCELLED),
    ]
    assert _engine_exit(OrderSide.SELL, held=50, orders=orders).quantity.value == 50


def test_working_orders_never_touch_an_entry() -> None:
    orders = [_working(OrderSide.BUY, 20)]
    assert _engine_exit(OrderSide.BUY, held=50, orders=orders).quantity.value == 100
