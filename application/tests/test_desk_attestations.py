from dataclasses import replace

from tradex_application.desk.gates import evaluate_gates
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import HydratableCandidate, effective_candidate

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


def test_unanswered_circuit_prone_rejects_on_gate_3():
    gate = evaluate_gates(effective_candidate(rec(fresh_news_confirmed=True)), MARKET)
    assert gate.restrictions_passed is False
    assert (
        "Gate 3: Circuit status unverified (core directory did not say)" in gate.auto_reject_reasons
    )


def test_answering_no_and_confirming_freshness_passes_five_of_five():
    gate = evaluate_gates(
        effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True)), MARKET
    )
    assert gate.passed_count == 5 and gate.auto_rejected is False


def test_freshness_needs_measured_news_and_the_confirmation():
    assert effective_candidate(rec(circuit_prone=False)).is_fresh_news is False
    stale = HydratableCandidate(
        "X",
        "X",
        "Banking",
        candidate=replace(MEASURED, is_fresh_news=False),
        market=MARKET,
        attest=Attestations(fresh_news_confirmed=True),
    )
    assert effective_candidate(stale).is_fresh_news is False


def test_corporate_action_is_measured_or_attested():
    assert (
        effective_candidate(rec(corporate_action_verified=True)).corporate_action_verified is True
    )
    assert effective_candidate(rec()).corporate_action_verified is False


def test_attested_catalyst_type_overrides_the_measured_one():
    assert effective_candidate(rec(catalyst_type="Sector News")).catalyst_type == "Sector News"
    assert effective_candidate(rec()).catalyst_type == "Quarterly Results"


def test_overlay_is_idempotent():
    once = effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True))
    twice = effective_candidate(
        replace(rec(circuit_prone=False, fresh_news_confirmed=True), candidate=once)
    )
    assert once == twice
