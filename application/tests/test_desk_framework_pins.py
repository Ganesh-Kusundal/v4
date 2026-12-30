from dataclasses import replace
from decimal import Decimal

import pytest
from tradex_application.desk.gates import evaluate_gates
from tradex_application.desk.sizing import plan_position
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import HydratableCandidate, effective_candidate
from tradex_domain.risk_budget import RiskLimits

WIDE_LIMITS = RiskLimits(
    max_order_value=Decimal(100_000_000), max_position_value=Decimal(100_000_000),
    max_orders_per_minute=100, max_daily_loss_amt=Decimal(100_000_000),
    max_drawdown_pct=Decimal(100),
)
MARKET = MarketEvidence(price=500.0, day_change_pct=2.0, avg_daily_volume=5_200_000,
                        bid_price=500.0, ask_price=500.05, atr14=9.5, beta=1.4)
MEASURED = Candidate(symbol="EXAMPLEBANK", planned_entry=500.0, planned_stop_loss=495.0,
                     planned_quantity=0, is_circuit_prone=None, is_t2t=False,
                     is_low_free_float=False, corporate_action_verified=False,
                     catalyst_type="Quarterly Results", is_fresh_news=True,
                     vwap_status="Above VWAP (Support Holding)",
                     orb_breakout_with_volume=True,
                     relative_strength_vs_nifty="Strong Outperformer")


def rec(**attest):
    return HydratableCandidate("EXAMPLEBANK", "EXAMPLEBANK", "Banking",
                               candidate=MEASURED, market=MARKET,
                               attest=Attestations(**attest))


def test_framework_demo_textile_stock_is_rejected_on_gate_1():
    thin = replace(MARKET, day_change_pct=12.0, avg_daily_volume=25_000)
    gate = evaluate_gates(
        effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True)), thin
    )
    assert gate.liquidity_passed is False and gate.auto_rejected is True
    assert "Gate 1: Low avg daily volume (< 1,00,000 shares)" in gate.auto_reject_reasons


@pytest.mark.parametrize("stop", [495.0, 490.0])
def test_sizer_keeps_risk_plus_charges_inside_the_budget(stop):
    plan = plan_position(
        Candidate(
            symbol="X",
            planned_entry=500.0,
            planned_stop_loss=stop,
            planned_quantity=0,
            total_capital=100_000,
            max_risk_pct=1.0,
        ),
        WIDE_LIMITS,
    )
    assert plan.calculated_quantity * plan.risk_per_share + plan.fees_at_stop <= 1000.0
    assert (
        plan.calculated_quantity < 1000.0 / plan.risk_per_share
    )  # fewer than the fee-free 200 / 100


def test_a_wider_stop_about_halves_the_quantity():
    def q(stop):
        return plan_position(
            Candidate(
                symbol="X",
                planned_entry=500.0,
                planned_stop_loss=stop,
                planned_quantity=0,
                total_capital=100_000,
                max_risk_pct=1.0,
            ),
            WIDE_LIMITS,
        ).calculated_quantity

    assert abs(q(490.0) - q(495.0) / 2) <= 1
