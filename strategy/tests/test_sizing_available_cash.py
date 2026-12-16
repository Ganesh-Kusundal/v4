"""A buy is never sized past the cash that can pay for it.

Without this a stopless strategy ordered a fixed 100,000 whatever the account
held: every buy was rejected on capital below that, and after the first losing
trade on capital equal to it.
"""

from __future__ import annotations

from decimal import Decimal

from tradex_domain import OrderSide, Signal
from tradex_domain.instruments import Equity
from tradex_strategy.core.sizing import CLAMP_AVAILABLE_CASH, PositionSizer

PRICE = Decimal("1000")


def _signal(side: OrderSide = OrderSide.BUY) -> Signal:
    return Signal(
        instrument=Equity.of("NSE", "RELIANCE"),
        direction=side,
        strength=1.0,
        reason="cash",
        quantity=None,
        metadata={},
    )


def _sizer(cash: Decimal | None) -> PositionSizer:
    return PositionSizer(
        max_order_value=Decimal("100000"),
        fallback_notional=Decimal("100000"),
        cash_source=lambda: cash,
    )


def test_buy_is_clamped_to_available_cash_with_room_for_costs() -> None:
    decision = _sizer(Decimal("30000")).size(_signal(), reference_price=PRICE)
    assert decision.quantity is not None
    assert decision.clamped_by == CLAMP_AVAILABLE_CASH
    # 1% of the cash is kept back for fees and slippage: 29 shares, not 30.
    assert decision.quantity.value == Decimal("29")
    assert decision.notional == Decimal("29000")


def test_buy_within_cash_is_untouched() -> None:
    decision = _sizer(Decimal("500000")).size(_signal(), reference_price=PRICE)
    assert decision.quantity is not None and decision.quantity.value == Decimal("100")
    assert decision.clamped_by is None


def test_buy_is_refused_when_cash_cannot_cover_one_share() -> None:
    decision = _sizer(Decimal("900")).size(_signal(), reference_price=PRICE)
    assert decision.quantity is None
    assert "cash" in decision.reason


def test_sell_is_not_clamped_by_cash() -> None:
    """An exit needs no cash; clamping it would strand the position."""
    decision = _sizer(Decimal("900")).size(_signal(OrderSide.SELL), reference_price=PRICE)
    assert decision.quantity is not None and decision.quantity.value == Decimal("100")


def test_unknown_cash_leaves_the_size_to_the_risk_gate() -> None:
    decision = _sizer(None).size(_signal(), reference_price=PRICE)
    assert decision.quantity is not None and decision.quantity.value == Decimal("100")


def test_a_stated_quantity_is_not_cut_to_cash() -> None:
    """The strategy asked for 50; whether cash covers it is the risk gate's call."""
    from dataclasses import replace

    from tradex_domain.value_objects import Quantity

    signal = replace(_signal(), quantity=Quantity(Decimal("50")))
    decision = _sizer(Decimal("900")).size(signal, reference_price=PRICE)
    assert decision.quantity is not None and decision.quantity.value == Decimal("50")
