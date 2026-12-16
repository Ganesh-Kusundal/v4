"""``RiskManager(limits=...)``: no approval above any limit; every limit lands."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st
from tradex_config.env import _RISK_ENV, load_risk_limits
from tradex_domain import UNBOUNDED
from tradex_domain.enums import OrderSide, OrderType, TimeInForce
from tradex_domain.execution import OrderRequest
from tradex_domain.instruments import Equity
from tradex_domain.risk_budget import RiskLimits
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.risk import RiskManager

_INST = Equity.of("NSE", "TEST")
_NOW = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)


def _buy(qty: int, price: int) -> OrderRequest:
    return OrderRequest(
        instrument=_INST,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(value=Decimal(qty)),
        price=Price(value=Decimal(price)),
        time_in_force=TimeInForce.DAY,
    )


_money = st.integers(min_value=1, max_value=10**7).map(Decimal)


@given(
    cap=_money,
    rate=st.integers(min_value=1, max_value=10),
    orders=st.lists(
        st.tuples(st.integers(1, 1000), st.integers(1, 1000)), min_size=1, max_size=25
    ),
)
def test_check_never_approves_beyond_a_limit(
    cap: Decimal, rate: int, orders: list[tuple[int, int]]
) -> None:
    rm = RiskManager(
        limits=RiskLimits(
            max_order_value=cap,
            max_position_value=UNBOUNDED,
            max_orders_per_minute=rate,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
        )
    )
    approved = 0
    for qty, price in orders:
        if rm.check(_buy(qty, price), now=_NOW):
            approved += 1
            assert Decimal(qty * price) <= cap
    assert approved <= rate


def test_limits_win_over_legacy_kwargs() -> None:
    limits = RiskLimits(
        max_order_value=Decimal(100),
        max_position_value=UNBOUNDED,
        max_orders_per_minute=5,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
    )
    rm = RiskManager(max_order_value=Decimal(10**9), limits=limits)
    assert rm.check(_buy(2, 100), now=_NOW) is False


def test_unbounded_means_no_cap_not_deny_all() -> None:
    rm = RiskManager(
        limits=RiskLimits(
            max_order_value=UNBOUNDED,
            max_position_value=UNBOUNDED,
            max_orders_per_minute=int(UNBOUNDED) * -1,
            max_daily_loss_amt=UNBOUNDED,
            max_drawdown_pct=UNBOUNDED,
        )
    )
    assert rm.check(_buy(1000, 1000), now=_NOW) is True


def test_allow_short_fails_closed_by_default() -> None:
    assert RiskManager().check(
        OrderRequest(
            instrument=_INST,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Quantity(value=Decimal(1)),
            price=Price(value=Decimal(1)),
            time_in_force=TimeInForce.DAY,
        )
    ) is False


def test_every_configured_limit_reaches_risk_manager() -> None:
    """Each configured env limit lands on the manager's own gate (R8).

    INT extends this at the 2b merge to build via ``boot()`` / ``chart.py``.
    """
    env = {var: str(i + 2) for i, var in enumerate(_RISK_ENV.values())}
    limits = load_risk_limits(env)
    rm = RiskManager(limits=limits)
    seen = {
        "max_order_value": rm._max_order_value,
        "max_position_value": rm._max_position_value,
        "max_orders_per_minute": rm._max_orders_per_minute,
        "max_daily_loss_amt": rm._max_daily_loss_amt,
        "max_drawdown_pct": rm._max_drawdown_pct,
    }
    assert set(seen) == set(_RISK_ENV)
    for name, var in _RISK_ENV.items():
        assert seen[name] == Decimal(env[var]), name
