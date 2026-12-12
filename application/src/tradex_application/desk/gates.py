"""``evaluate_gates`` — port of ``evaluateCandidateFilters`` (intradayEdge.ts:480).

Fail-closed: an unknown circuit/T2T status rejects. Gate inputs arrive as
arguments (``Candidate`` + ``MarketEvidence``); the desk reads no market data itself.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from tradex_application.desk._num import to_fixed
from tradex_application.desk.types import Candidate, MarketEvidence

_MIN_TOP_BOOK_COVERAGE = 3


def _fin(*xs: float) -> bool:
    return all(math.isfinite(x) for x in xs)


def _fixed(x: float) -> float:
    """``Number(x.toFixed(2))`` that passes NaN/inf through, as JS does."""
    return to_fixed(x, 2) if math.isfinite(x) else x


def _js_str(x: float) -> str:
    return (
        f"{x:.2f}"
        if math.isfinite(x)
        else ("NaN" if math.isnan(x) else "Infinity" if x > 0 else "-Infinity")
    )


@dataclass(frozen=True, slots=True)
class GateResult:
    liquidity_passed: bool
    volatility_passed: bool
    restrictions_passed: bool
    catalyst_passed: bool
    technical_passed: bool
    spread: float
    atr_pct_of_price: float
    passed_count: int
    auto_rejected: bool
    auto_reject_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    fee_schedule: str = "unverified"

    @property
    def all_passed(self) -> bool:
        return self.passed_count == 5


def _liquidity(m: MarketEvidence, price: float, planned_qty: int) -> list[str]:
    if not _fin(m.price, m.bid_price, m.ask_price, m.avg_daily_volume):
        # Unlike the TS (NaN compares false, so it passes), unverifiable liquidity rejects.
        return ["Gate 1: Non-finite price/bid/ask/volume (liquidity unverifiable)"]
    reasons: list[str] = []
    spread = to_fixed(max(0.0, m.ask_price - m.bid_price), 2)
    if m.avg_daily_volume < 100_000:
        reasons.append("Gate 1: Low avg daily volume (< 1,00,000 shares)")
    if m.book_observed is not False and spread / max(0.05, price) * 100 > 0.25:
        reasons.append(f"Gate 1: Wide bid-ask spread (₹{spread:.2f}, slippage risk)")
    bq = m.bid_depth_qty
    if bq is not None and bq > 0 and planned_qty > 0 and bq < _MIN_TOP_BOOK_COVERAGE * planned_qty:
        reasons.append(
            f"Gate 1: Thin top of book ({int(bq + 0.5)} shares bid vs "
            f"{planned_qty} planned, slippage risk)"
        )
    return reasons


def evaluate_gates(candidate: Candidate, market: MarketEvidence) -> GateResult:
    c, m = candidate, market
    price = max(0.05, m.price) if math.isfinite(m.price) else math.nan
    spread = (
        _fixed(max(0.0, m.ask_price - m.bid_price)) if _fin(m.bid_price, m.ask_price) else math.nan
    )
    g1 = _liquidity(m, price, c.planned_quantity)

    atr_pct = _fixed(m.atr14 / price * 100)
    min_atr, max_atr = (0.35, 2.5) if m.atr_timeframe == "15m" else (1.0, 5.5)
    vol_ok = min_atr <= atr_pct <= max_atr

    hard = c.is_circuit_prone is True or c.is_t2t is True or c.is_low_free_float is True
    unknown = c.is_circuit_prone is None or c.is_t2t is None
    drop_unverified = (
        not math.isfinite(m.day_change_pct) or m.day_change_pct <= -15
    ) and c.corporate_action_verified is not True
    restr_ok = not hard and not unknown and not drop_unverified

    catalyst_ok = c.catalyst_type != "None" and c.is_fresh_news
    tech_ok = (
        c.vwap_status != "Choppy Around VWAP"
        and c.orb_breakout_with_volume
        and c.relative_strength_vs_nifty != "In-Line / Weak"
    )

    reasons: list[str] = list(g1)
    if not vol_ok:
        reasons.append(
            f"Gate 2: Stagnant / dead stock (ATR {_js_str(atr_pct)}%)"
            if atr_pct < min_atr
            else f"Gate 2: Extreme volatility (ATR {_js_str(atr_pct)}%)"
        )
    if not restr_ok:
        if c.is_circuit_prone is True:
            reasons.append("Gate 3: Circuit-prone stock (exit trap risk)")
        elif c.is_circuit_prone is None:
            reasons.append("Gate 3: Circuit status unverified (core directory did not say)")
        if c.is_t2t is True:
            reasons.append("Gate 3: T2T (Trade-to-Trade) delivery-only segment")
        elif c.is_t2t is None:
            reasons.append("Gate 3: T2T status unverified (core directory did not say)")
        if c.is_low_free_float is True:
            reasons.append("Gate 3: Low public free-float stock")
        if not math.isfinite(m.day_change_pct):
            reasons.append("Gate 3: Day change non-finite (corporate action unverifiable)")
        elif drop_unverified:
            reasons.append("Gate 3: Unverified ~20% drop — check split/bonus corporate action")

    warnings: list[str] = []
    if m.price < 50:
        warnings.append(
            "Low-price illusion (< ₹50): risk depends on volatility, SL & sizing, not price."
        )
    if m.day_change_pct >= 10 and not c.chasing_confirmed:
        warnings.append(
            "Extended move (+10%): confirm liquidity and technical setup before chasing."
        )
    if c.catalyst_type != "None" and not c.is_fresh_news:
        warnings.append("Catalyst freshness check failed: move may already be priced in.")
    if m.beta is None or not math.isfinite(m.beta):
        warnings.append("Beta unverified: insufficient aligned history vs Nifty 50.")
    elif m.beta < 1.0:
        warnings.append("Beta below 1.0: historically moves less than Nifty.")
    if c.is_low_free_float is None:
        warnings.append(
            "Free float unverified: core directory carries no free-float figure for this symbol."
        )

    return GateResult(
        liquidity_passed=not g1,
        volatility_passed=vol_ok,
        restrictions_passed=restr_ok,
        catalyst_passed=catalyst_ok,
        technical_passed=tech_ok,
        spread=spread,
        atr_pct_of_price=atr_pct,
        passed_count=sum([not g1, vol_ok, restr_ok, catalyst_ok, tech_ok]),
        auto_rejected=bool(reasons),
        auto_reject_reasons=tuple(reasons),
        warnings=tuple(warnings),
    )


def classify_macro_sentiment(
    us_markets_change_pct: float,
    gift_nifty_bias: str,
    crude_oil_trend: str,
    dollar_index_trend: str,
) -> str:
    """Port of ``classifyMacroSentiment`` (intradayEdge.ts:308)."""
    us = us_markets_change_pct
    score = (
        2.0
        if us >= 0.75
        else 1.0
        if us >= 0.25
        else -2.0
        if us <= -0.75
        else -1.0
        if us <= -0.25
        else 0.0
    )
    score += {"Positive": 1.0, "Negative": -1.0}.get(gift_nifty_bias, 0.0)
    # Lower crude and a flat/down USD support Indian equities.
    score += {"Down": 0.5, "Up": -0.5}.get(crude_oil_trend, 0.0)
    score += {"Down": 0.5, "Up": -0.5}.get(dollar_index_trend, 0.0)
    if score >= 3:
        return "Bullish"
    if score >= 1:
        return "Mildly Positive"
    if score <= -1.5:
        return "Bearish"
    return "Flat"


def compute_no_trade_day_verdict(
    candidates: Sequence[tuple[Candidate, MarketEvidence]], *, manual_no_trade_override: bool
) -> bool:
    """Port of ``computeNoTradeDayVerdict`` (:1116): no trade day when overridden, or
    when there are candidates and none passes all five gates."""
    if manual_no_trade_override:
        return True
    passing = sum(evaluate_gates(c, m).all_passed for c, m in candidates)
    return passing == 0 and len(candidates) > 0
