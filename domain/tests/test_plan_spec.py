"""W2A T6: PlanSpec is frozen and its hash is a stable identity."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import RiskLimits
from tradex_domain.strategy import StrategySpec

LIMITS = RiskLimits(Decimal(1000), Decimal(5000), 10, Decimal(200), Decimal(5))


def _plan(**over: object) -> PlanSpec:
    base: dict[str, object] = {
        "universe": ("NSE:TCS", "NSE:INFY", "NSE:RELIANCE"),
        "screen": None,
        "scan": None,
        "strategy": StrategySpec(id="orb", timeframes=()),
        "risk": LIMITS,
        "sizing": {"risk_fraction": "0.01", "lot_rounding": "floor"},
        "fill_model": "next_open",
    }
    base.update(over)
    return PlanSpec(**base)  # type: ignore[arg-type]


def test_plan_spec_hash_is_stable_and_order_independent() -> None:
    a = _plan()
    b = _plan(
        universe=("NSE:RELIANCE", "NSE:TCS", "NSE:INFY"),
        sizing={"lot_rounding": "floor", "risk_fraction": "0.01"},
    )
    assert a.spec_hash() == b.spec_hash() == _plan().spec_hash()
    assert len(a.spec_hash()) == 64


def test_plan_spec_hash_changes_with_any_field() -> None:
    base = _plan().spec_hash()
    assert _plan(fill_model="signal_close").spec_hash() != base
    assert _plan(universe=("NSE:TCS",)).spec_hash() != base
    assert _plan(risk=replace(LIMITS, max_orders_per_minute=11)).spec_hash() != base


def test_plan_spec_is_frozen() -> None:
    with pytest.raises(AttributeError):
        _plan().fill_model = "x"  # type: ignore[misc]
