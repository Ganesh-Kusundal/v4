"""Desk sizing/gates equal the end-of-wave-1 TS parity fixtures (the oracle)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_application.desk import Candidate, MarketView, evaluate_gates, plan_position
from tradex_domain.risk_budget import RiskLimits

BIG = Decimal(10**12)
LIMITS = RiskLimits(
    max_order_value=BIG,
    max_position_value=BIG,
    max_orders_per_minute=100,
    max_daily_loss_amt=BIG,
    max_drawdown_pct=Decimal(100),
)

_FX = Path(__file__).resolve().parents[2] / "tests/golden/fixtures/ts_parity"


def _cases(name: str, fn: str) -> list:
    data = json.loads((_FX / f"{name}.json").read_text())["functions"][fn]
    return [pytest.param(c, id=c["label"]) for c in data]


@pytest.mark.parametrize("case", _cases("sizing", "calculatePositionPlan"))
def test_plan_position_matches_fixture(case: dict) -> None:
    i, o = case["input"], case["output"]
    opt = i["options"]
    plan = plan_position(
        Candidate(
            symbol="X",
            planned_entry=i["plannedEntry"],
            planned_stop_loss=i["plannedStopLoss"],
            planned_target=opt.get("plannedTarget"),
            side=opt["side"],
            product_mode=opt["productMode"],
            tick_size=opt["tickSize"],
            total_capital=i["totalCapital"],
            max_risk_pct=i["maxRiskPct"],
        ),
        LIMITS,
    )
    got = {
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
    for k, v in got.items():
        assert v == pytest.approx(o[k], abs=1e-9), k
    assert plan.fee_schedule == "unverified"


@pytest.mark.parametrize("case", _cases("gates", "evaluateCandidateFilters"))
def test_evaluate_gates_matches_fixture(case: dict) -> None:
    i, o = case["input"], case["output"]
    f = i["filters"]
    liq, vol, res, cat, tech = (
        f[k] for k in ("liquidity", "volatility", "restrictions", "catalyst", "technicalSetup")
    )
    cand = Candidate(
        symbol=i["symbol"],
        planned_entry=0,
        planned_stop_loss=0,
        planned_quantity=(i.get("positionPlan") or {}).get("calculatedQuantity", 0),
        chasing_confirmed=i["chasingConfirmed"],
        is_circuit_prone=res["isCircuitProne"],
        is_t2t=res["isT2T"],
        is_low_free_float=res["isLowFreeFloat"],
        corporate_action_verified=res["corporateActionVerified"],
        catalyst_type=cat["type"],
        is_fresh_news=cat["isFreshNews"],
        vwap_status=tech["vwapStatus"],
        orb_breakout_with_volume=tech["orbBreakoutWithVolume"],
        relative_strength_vs_nifty=tech["relativeStrengthVsNifty"],
    )
    mv = MarketView(
        price=i["currentPrice"],
        day_change_pct=i["dayChangePct"],
        avg_daily_volume=liq["avgDailyVolume"],
        bid_price=liq["bidPrice"],
        ask_price=liq["askPrice"],
        atr14=vol["atr14"],
        atr_timeframe=vol["atrTimeframe"],
        beta=vol["beta"],
        book_observed=liq.get("bookObserved"),
        bid_depth_qty=liq.get("bidDepthQty"),
    )
    r = evaluate_gates(cand, mv)
    s, of = o["summary"], o["filters"]
    assert list(r.auto_reject_reasons) == s["autoRejectReasons"]
    assert list(r.warnings) == s["warnings"]
    assert (r.passed_count, r.auto_rejected, r.all_passed) == (
        s["passedCount"],
        s["autoRejected"],
        s["allPassed"],
    )
    assert (
        r.liquidity_passed,
        r.volatility_passed,
        r.restrictions_passed,
        r.catalyst_passed,
        r.technical_passed,
    ) == (
        of["liquidity"]["passed"],
        of["volatility"]["passed"],
        of["restrictions"]["passed"],
        of["catalyst"]["passed"],
        of["technicalSetup"]["passed"],
    )
    assert r.spread == of["liquidity"]["spread"]
    assert r.atr_pct_of_price == of["volatility"]["atrPctOfPrice"]
    assert r.fee_schedule == "unverified"


def test_plan_position_caps_quantity_at_max_order_value() -> None:
    cand = Candidate(
        symbol="X", planned_entry=500, planned_stop_loss=490, total_capital=100000, max_risk_pct=1
    )
    tight = RiskLimits(
        max_order_value=Decimal(10000),
        max_position_value=BIG,
        max_orders_per_minute=100,
        max_daily_loss_amt=BIG,
        max_drawdown_pct=Decimal(100),
    )
    assert plan_position(cand, LIMITS).calculated_quantity == 91
    assert plan_position(cand, tight).calculated_quantity == 20  # floor(10000 / 500)
