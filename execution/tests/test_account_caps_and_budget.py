"""R05: a strategy budget must not replace the account caps; both apply."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from tradex_domain.enums import OrderSide, OrderType, TimeInForce
from tradex_domain.execution import OrderRequest, Position
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import Money, Price, Quantity
from tradex_execution.risk import RiskBudget, RiskManager

INST = Equity.of("NSE", "TEST")
D = Decimal
NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _req(qty: str = "10", price: str = "100") -> OrderRequest:
    return OrderRequest(
        instrument=INST, side=OrderSide.BUY, order_type=OrderType.LIMIT,
        quantity=Quantity(D(qty)), price=Price(D(price)),
        time_in_force=TimeInForce.DAY, strategy_id="s1",
    )


def _budget(**kw) -> dict[str, RiskBudget]:
    return {"s1": RiskBudget(strategy_id="s1", **kw)}


def test_inside_budget_but_over_account_order_cap_is_refused() -> None:
    rm = RiskManager(max_order_value=D("500"), budgets=_budget(max_order_value=D("100000")))
    assert rm.check(_req(qty="10")) is False  # 1000 > account 500
    assert rm._last_deny_reason == "order_value_exceeded"


def test_inside_account_but_over_budget_order_cap_is_refused() -> None:
    rm = RiskManager(max_order_value=D("100000"), budgets=_budget(max_order_value=D("500")))
    assert rm.check(_req(qty="10")) is False
    assert rm._last_deny_reason == "order_value_exceeded"


def test_inside_both_order_caps_is_allowed() -> None:
    rm = RiskManager(max_order_value=D("5000"), budgets=_budget(max_order_value=D("2000")))
    assert rm.check(_req(qty="10")) is True


def test_inside_budget_but_over_account_position_cap_is_refused() -> None:
    rm = RiskManager(max_position_value=D("500"), budgets=_budget(max_position_value=D("100000")))
    assert rm.check(_req(qty="10")) is False
    assert rm._last_deny_reason == "position_value_exceeded"


def test_inside_account_but_over_budget_position_cap_is_refused() -> None:
    rm = RiskManager(max_position_value=D("100000"), budgets=_budget(max_position_value=D("500")))
    assert rm.check(_req(qty="10")) is False
    assert rm._last_deny_reason == "position_value_exceeded"


def test_account_daily_loss_still_applies_under_a_loose_budget() -> None:
    pnl = {"u": D("0")}

    def positions() -> list[Position]:
        return [Position(
            instrument=INST, quantity=Quantity(D("10")), avg_price=Price(D("100")),
            realized_pnl=Money(D("0")), unrealized_pnl=Money(pnl["u"]),
            mark_price=Price(D("100")), marked_at=NOW, mark_source="T",
        )]

    rm = RiskManager(
        max_daily_loss_amt=D("100"), positions_provider=positions,
        budgets=_budget(max_daily_loss_amt=D("100000")),
        price_provider=lambda _i: None,
    )
    assert rm.check(_req(qty="1"), NOW) is True  # baseline taken at 0
    pnl["u"] = D("-500")
    assert rm.check(_req(qty="1"), NOW) is False
    assert rm._last_deny_reason == "daily_loss_exceeded"
