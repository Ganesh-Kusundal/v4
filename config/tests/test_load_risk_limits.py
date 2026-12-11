"""``load_risk_limits`` is the one risk parser and has no defaults (C5)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from tradex_config.env import load_risk_limits
from tradex_config.schema import MissingRiskLimitError
from tradex_domain import REQUIRED_RISK_LIMITS, UNBOUNDED
from tradex_domain.risk_budget import RiskLimits

_ENV = {
    "max_order_value": ("TRADEX_RISK_MAX_ORDER_VALUE", "100000"),
    "max_position_value": ("TRADEX_RISK_MAX_POSITION_VALUE", "500000"),
    "max_orders_per_minute": ("TRADEX_RISK_MAX_ORDERS_PER_MINUTE", "30"),
    "max_daily_loss_amt": ("TRADEX_RISK_MAX_DAILY_LOSS", "5000"),
    "max_drawdown_pct": ("TRADEX_RISK_MAX_DRAWDOWN_PCT", "3"),
}


def _full() -> dict[str, str]:
    return dict(_ENV.values())


def test_complete_env_loads() -> None:
    limits = load_risk_limits(_full())
    assert isinstance(limits, RiskLimits)
    assert limits.max_order_value == Decimal("100000")
    assert limits.max_orders_per_minute == 30
    assert limits.max_gross_exposure is None


@pytest.mark.parametrize("name", REQUIRED_RISK_LIMITS)
def test_each_missing_required_limit_refuses(name: str) -> None:
    env = _full()
    del env[_ENV[name][0]]
    with pytest.raises(MissingRiskLimitError) as exc:
        load_risk_limits(env)
    assert exc.value.missing == (name,)


def test_empty_env_names_every_gap() -> None:
    with pytest.raises(MissingRiskLimitError) as exc:
        load_risk_limits({})
    assert exc.value.missing == REQUIRED_RISK_LIMITS


def test_explicit_unbounded_is_a_choice_not_a_gap() -> None:
    env = {key: str(UNBOUNDED) for key, _ in _ENV.values()}
    assert load_risk_limits(env).max_order_value == UNBOUNDED
