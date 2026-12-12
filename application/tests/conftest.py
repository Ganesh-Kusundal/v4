"""Helpers for the desk parity tests, as the ``fx`` fixture (importlib mode: no sibling imports)."""

from __future__ import annotations

import math
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_application.desk import Candidate, MarketEvidence
from tradex_domain.risk_budget import RiskLimits

_NF = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}


def _n(v):
    return _NF.get(v, v) if isinstance(v, str) else v


def build(p: dict) -> tuple[Candidate, MarketEvidence]:
    p = {k: _n(v) for k, v in p.items()}
    cand = Candidate(
        symbol="X",
        planned_entry=0,
        planned_stop_loss=0,
        planned_quantity=p["plannedQty"],
        chasing_confirmed=p["chasingConfirmed"],
        is_circuit_prone=p["isCircuitProne"],
        is_t2t=p["isT2T"],
        is_low_free_float=p["isLowFreeFloat"],
        corporate_action_verified=p["corporateActionVerified"],
        catalyst_type=p["catalystType"],
        is_fresh_news=p["isFreshNews"],
        vwap_status=p["vwapStatus"],
        orb_breakout_with_volume=p["orbBreakoutWithVolume"],
        relative_strength_vs_nifty=p["relativeStrengthVsNifty"],
    )
    mv = MarketEvidence(
        price=p["price"],
        day_change_pct=p["dayChangePct"],
        avg_daily_volume=p["avgDailyVolume"],
        bid_price=p["bid"],
        ask_price=p["ask"],
        atr14=p["atr14"],
        atr_timeframe=p["atrTimeframe"],
        beta=p["beta"],
        book_observed=p["bookObserved"],
        bid_depth_qty=p["bidDepthQty"],
    )
    return cand, mv


def _same(a, b) -> bool:
    a, b = _n(a), _n(b)
    return (math.isnan(a) and math.isnan(b)) if isinstance(a, float) and math.isnan(a) else a == b


def plan_fields(plan) -> dict:
    return {
        "maxRiskAmount": plan.max_risk_amount,
        "riskPerShare": plan.risk_per_share,
        "calculatedQuantity": plan.calculated_quantity,
        "capitalDeployed": plan.capital_deployed,
        "capitalAllocationPct": plan.capital_allocation_pct,
        "marginRequired": plan.margin_required,
        "marginMultiple": plan.margin_multiple,
        "estimatedCharges": plan.estimated_charges,
        "breakevenMovePct": plan.breakeven_move_pct,
        "feesAtStop": plan.fees_at_stop,
        "feesAtTarget": plan.fees_at_target,
        "breakevenPrice": plan.breakeven_price,
        "netRewardRatio": plan.net_reward_ratio,
    }


_BIG = Decimal(10**12)
LIMITS = RiskLimits(
    max_order_value=_BIG,
    max_position_value=_BIG,
    max_orders_per_minute=100,
    max_daily_loss_amt=_BIG,
    max_drawdown_pct=Decimal(100),
)


@pytest.fixture(scope="session")
def fx() -> SimpleNamespace:
    return SimpleNamespace(n=_n, build=build, same=_same, plan_fields=plan_fields, LIMITS=LIMITS)
