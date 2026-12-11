"""Trading desk: position sizing and candidate gates (port of vibe-trading intradayEdge)."""

from tradex_application.desk.gates import (
    GateResult,
    classify_macro_sentiment,
    compute_no_trade_day_verdict,
    evaluate_gates,
)
from tradex_application.desk.proposals import Desk, DeskCandidate, Proposal
from tradex_application.desk.sizing import PositionPlan, plan_position
from tradex_application.desk.types import Candidate, MarketView

__all__ = [
    "Candidate",
    "Desk",
    "DeskCandidate",
    "GateResult",
    "MarketView",
    "PositionPlan",
    "Proposal",
    "classify_macro_sentiment",
    "compute_no_trade_day_verdict",
    "evaluate_gates",
    "plan_position",
]
