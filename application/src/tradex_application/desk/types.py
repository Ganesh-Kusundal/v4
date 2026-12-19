"""Desk inputs: ``Candidate`` and ``MarketEvidence`` (limits are domain ``RiskLimits``)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from tradex_domain.enums import PositionSide


class CandidateStatus(StrEnum):
    """Desk workspace candidate lifecycle; values are the persisted wire strings."""

    RAW = "RAW"
    ACTIVE_TRADE = "ACTIVE_TRADE"
    FINAL_WATCHLIST = "FINAL_WATCHLIST"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    planned_entry: float
    planned_stop_loss: float
    # Sized quantity the thin-book gate checks. Required: 0 means "no plan" and skips
    # that gate, so the caller must say so rather than inherit it.
    planned_quantity: int
    total_capital: float = 0.0
    max_risk_pct: float = 1.0
    planned_target: float | None = None
    side: str = PositionSide.LONG  # PositionSide.LONG | PositionSide.SHORT
    product_mode: str = "MIS"  # MIS | CNC
    tick_size: float = 0.05
    key_levels_note: str = ""
    # Gate evidence. None on a tri-state flag means "unknown" and fails closed.
    chasing_confirmed: bool = False
    is_circuit_prone: bool | None = None
    is_t2t: bool | None = None
    is_low_free_float: bool | None = None
    corporate_action_verified: bool = False
    catalyst_type: str = "None"
    is_fresh_news: bool = False
    vwap_status: str = ""
    orb_breakout_with_volume: bool = False
    relative_strength_vs_nifty: str = ""


@dataclass(frozen=True, slots=True)
class Attestations:
    """What the user vouches for, layered over measured evidence (never replaces it)."""

    circuit_prone: bool | None = None  # None = unanswered
    catalyst_type: str | None = None  # None = use the measured classification
    catalyst_description: str = ""
    fresh_news_confirmed: bool = False
    corporate_action_verified: bool = False


@dataclass(frozen=True, slots=True)
class MarketEvidence:
    price: float
    day_change_pct: float
    avg_daily_volume: float
    bid_price: float
    ask_price: float
    atr14: float
    atr_timeframe: str = "Daily"  # Daily | 15m
    beta: float | None = None
    book_observed: bool | None = None
    bid_depth_qty: float | None = None
