"""A SELL that opens or grows a short must be funded by free cash.

Short proceeds stand against borrowed shares, so they cannot fund the next
short: free cash is cash less the short notional already open.
"""

from __future__ import annotations

from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderType, TimeInForce
from tradex_domain.execution import OrderRequest, Position
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.engine import RiskManager

INSTRUMENT = Equity.of("NSE", "RELIANCE")
OTHER = Equity.of("NSE", "TCS")


def _sell(quantity: str, instrument=INSTRUMENT, price: str = "100") -> OrderRequest:
    return OrderRequest(
        instrument=instrument,
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=Quantity(value=Decimal(quantity)),
        price=Price(value=Decimal(price)),
        time_in_force=TimeInForce.DAY,
    )


def _pos(quantity: str, instrument=INSTRUMENT, avg: str = "100") -> Position:
    return Position(
        instrument=instrument,
        quantity=Quantity(value=Decimal(quantity)),
        avg_price=Price(value=Decimal(avg)),
        realized_pnl=Money(amount=Decimal("0")),
        unrealized_pnl=Money(amount=Decimal("0")),
    )


def _risk(cash: str, positions=()) -> RiskManager:
    rm = RiskManager(allow_short=True)
    rm.fail_closed_cash = True
    rm.bind_cash_provider(lambda: Decimal(cash))
    rm.set_positions_provider(lambda: list(positions))
    return rm


def test_a_short_larger_than_the_cash_is_denied() -> None:
    rm = _risk("1000")
    assert rm.check(_sell("50")) is False  # 5,000 notional on 1,000 cash
    assert rm._last_deny_reason == "insufficient_cash"


def test_a_short_that_fits_in_cash_is_admitted() -> None:
    assert _risk("10000").check(_sell("50")) is True


def test_open_short_notional_is_not_free_cash() -> None:
    # 10,000 cash already includes the proceeds of an existing 8,000 short.
    rm = _risk("10000", [_pos("-80", OTHER)])
    assert rm.check(_sell("50")) is False  # 5,000 needed, 2,000 free
    assert rm._last_deny_reason == "insufficient_cash"


def test_selling_a_long_is_never_cash_gated() -> None:
    rm = _risk("0", [_pos("100")])
    assert rm.check(_sell("100")) is True  # a pure reduction, no cash needed


def test_a_sell_that_flips_a_long_only_funds_the_new_short_part() -> None:
    # long 100, sell 150: 50 are new shorts (5,000), not 15,000.
    rm = _risk("6000", [_pos("100")])
    assert rm.check(_sell("150")) is True
    assert _risk("4000", [_pos("100")]).check(_sell("150")) is False


def test_an_unavailable_balance_denies_a_short_when_fail_closed() -> None:
    rm = RiskManager(allow_short=True)
    rm.fail_closed_cash = True
    rm.set_positions_provider(lambda: [])
    assert rm.check(_sell("1")) is False
    assert rm._last_deny_reason == "cash_unavailable"
