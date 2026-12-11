"""Desk inputs.

shortcut: ``RiskLimits`` here carries only what sizing reads. W2A's frozen domain
``RiskLimits`` (wave 2a) is not in the tree yet; swap this for it once it lands.
``Candidate``/``MarketView`` are the T4 products; these are the fields T1 consumes.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RiskLimits:
    total_capital: float
    max_risk_pct: float


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    planned_entry: float
    planned_stop_loss: float
    planned_target: float | None = None
    side: str = "LONG"  # LONG | SHORT
    product_mode: str = "MIS"  # MIS | CNC
    tick_size: float = 0.05
    key_levels_note: str = ""
    # Gate evidence. None on a tri-state flag means "unknown" and fails closed.
    planned_quantity: int = 0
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
class MarketView:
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
