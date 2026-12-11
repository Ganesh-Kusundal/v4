"""W2A T5: the journal's ``RiskDecision`` is the only class of that name in domain."""

from __future__ import annotations

from tradex_domain import events, research


def test_risk_decision_lives_in_events_only() -> None:
    assert events.RiskDecision.__module__ == "tradex_domain.events"
    assert not hasattr(research, "RiskDecision")
    assert research.ResearchRiskDecision is not events.RiskDecision
