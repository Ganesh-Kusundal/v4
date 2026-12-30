"""Workspace projection (T5): hydrate, guardrails, journal analytics, day
roll, intents-only PUT, heatmap sync, and the candidate-level cancel update.

Ports of ``hydrateIntradayWorkspace`` / ``computeWatchlistGuardrails`` /
``computeJournalAnalytics`` / ``buildBlankFreshDay`` /
``applyIntradayStateIntents`` / ``syncServerHeatmapFromIndianMarket`` /
``cancelOrder`` (intradayEdge.ts). D11: hydration never demotes an
``ACTIVE_TRADE``. The wall clock is never read: the fresh-day date is an
argument (Node used ``getTodayIso()``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from tradex_domain.market_calendar import is_trading_day
from tradex_domain.risk_budget import RiskLimits

from tradex_application.desk._num import to_fixed
from tradex_application.desk.candidate import format_inr
from tradex_application.desk.gates import GateResult, classify_macro_sentiment, evaluate_gates
from tradex_application.desk.sizing import PositionPlan, plan_position
from tradex_application.desk.types import (
    Attestations,
    Candidate,
    CandidateStatus,
    MarketEvidence,
)

# Thresholds (each pinned on both sides by test_desk_workspace.py).
LOW_PRICE_PCT_LABEL = 50.0
EXTENDED_DAY_CHANGE_PCT = 10.0
OVER_ALLOCATED_PCT = 99.5
COMBINED_CAPITAL_MULTIPLE = 1.5


def reconcile_status(status: str, *, auto_rejected: bool, all_passed: bool) -> str:
    """Candidate status after gates are re-evaluated on hydration.

    D11: an ``ACTIVE_TRADE`` is never demoted here. The Node version demoted it to
    RAW (or REJECTED) when gates no longer passed, which silently orphaned a live
    position on reload; gate failures on an active trade belong to a risk action,
    not to a display refresh.
    """
    if status == CandidateStatus.ACTIVE_TRADE:
        return status
    if auto_rejected:
        return CandidateStatus.REJECTED
    if not all_passed and status == CandidateStatus.FINAL_WATCHLIST:
        return CandidateStatus.RAW
    if status == CandidateStatus.REJECTED:
        return CandidateStatus.RAW
    return status


# ---------------------------------------------------------------------------
# State shapes (the Python desk's workspace blob projection)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MacroContext:
    us_markets_change_pct: float = 0.0
    gift_nifty_bias: str = "Flat"
    crude_oil_trend: str = "Flat"
    dollar_index_trend: str = "Flat"
    overall_sentiment: str = "Flat"


@dataclass(frozen=True, slots=True)
class RoutineProgress:
    pre_market_prep_done: bool = False
    news_scan_done: bool = False
    post_open_scan_done: bool = False
    five_point_filter_done: bool = False
    watchlist_finalized: bool = False
    position_sizing_done: bool = False


@dataclass(frozen=True, slots=True)
class DeskDay:
    date: str
    macro_context: MacroContext = MacroContext()
    routine_progress: RoutineProgress = RoutineProgress()
    is_no_trade_day: bool = False
    manual_no_trade_override: bool = False


@dataclass(frozen=True, slots=True)
class SectorPerformance:
    sector: str
    change_pct: float | None = None
    status: str = "Mixed"
    index_symbol: str | None = None
    index_level: float | None = None
    source: str | None = None
    liquid_peers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ArchivedDay:
    date: str
    symbols: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class JournalEntry:
    id: str = ""
    date: str = ""
    symbol: str = ""
    sector: str = ""
    catalyst_type: str = "None"
    market_sentiment: str = "Flat"
    selection_reason: str = ""
    criteria_score: str = ""
    entry: float = 0.0
    stop_loss: float = 0.0
    result: str = "No-Trade"  # Profit | Loss | Breakeven | No-Trade
    pnl: float = 0.0
    process_followed: bool = False
    notes: str = ""

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any]) -> JournalEntry:
        def _s(key: str, default: str = "") -> str:
            v = m.get(key, default)
            return v if isinstance(v, str) else default

        def _f(key: str) -> float:
            v = m.get(key, 0.0)
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

        return cls(
            id=_s("id"),
            date=_s("date"),
            symbol=_s("symbol"),
            sector=_s("sector"),
            catalyst_type=_s("catalystType", "None"),
            market_sentiment=_s("marketSentiment", "Flat"),
            selection_reason=_s("selectionReason"),
            criteria_score=_s("criteriaScore"),
            entry=_f("entry"),
            stop_loss=_f("stopLoss"),
            result=_s("result", "No-Trade"),
            pnl=_f("pnl"),
            process_followed=m.get("processFollowed") is True,
            notes=_s("notes"),
        )


@dataclass(frozen=True, slots=True)
class HydratableCandidate:
    """One workspace candidate: gate/plan evidence as arguments, plus the
    server-owned linkage (order/cancel) a client PUT may never set."""

    id: str
    symbol: str
    sector: str
    status: str = CandidateStatus.RAW
    candidate: Candidate | None = None
    market: MarketEvidence | None = None
    current_price: float = 0.0
    day_change_pct: float = 0.0
    position_plan: PositionPlan | None = None
    order_id: str | None = None
    cancel_idempotency_key: str | None = None
    submission_uncertain: bool | None = None
    attest: Attestations = Attestations()
    source: str = ""  # e.g. "Top Gainers", "Manual"
    evidence: Mapping[str, Any] | None = None  # display only; gates never read it


def effective_candidate(rec: HydratableCandidate) -> Candidate | None:
    """Measured candidate with the user's attestations overlaid; idempotent."""
    c = rec.candidate
    if c is None:
        return None
    a = rec.attest
    return replace(
        c,
        is_circuit_prone=a.circuit_prone,
        is_fresh_news=c.is_fresh_news and a.fresh_news_confirmed,
        corporate_action_verified=c.corporate_action_verified or a.corporate_action_verified,
        catalyst_type=a.catalyst_type or c.catalyst_type,
    )


@dataclass(frozen=True, slots=True)
class DeskState:
    active_demo: str = "custom"
    trading_day: DeskDay | None = None
    news_events: tuple[Any, ...] = ()
    sectors: tuple[SectorPerformance, ...] = ()
    candidates: tuple[HydratableCandidate, ...] = ()
    journal_entries: tuple[JournalEntry, ...] = ()
    archived_days: tuple[ArchivedDay, ...] = ()
    revenge_cooldown_active: bool = False
    last_loss_symbol: str | None = None


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GuardrailView:
    status: str
    sector: str
    symbol: str
    current_price: float
    day_change_pct: float
    capital_allocation_pct: float
    capital_deployed: float
    total_capital: float


@dataclass(frozen=True, slots=True)
class GuardrailAlert:
    id: str
    severity: str
    rule: str
    message: str


def _format_inr_server(amount: float) -> str:
    if not math.isfinite(amount):
        return "₹0"
    sign = "-" if amount < 0 else ""
    return f"{sign}₹{format_inr(abs(amount), 0)[1:]}"


def compute_watchlist_guardrails(candidates: Sequence[GuardrailView]) -> tuple[GuardrailAlert, ...]:
    alerts: list[GuardrailAlert] = []
    watchlist = [c for c in candidates if c.status in _WATCHLIST_STATUSES]

    if len(watchlist) >= 2:
        sectors = {c.sector for c in watchlist}
        if len(sectors) == 1:
            alerts.append(
                GuardrailAlert(
                    "sector-concentration",
                    "warning",
                    "Rule #8 · Sector Concentration",
                    f"100% of your watchlist ({len(watchlist)} stocks) belongs to "
                    f"{watchlist[0].sector}. "
                    "One negative sector headline can hit every trade at once — "
                    "add a liquid peer from another strong sector.",
                )
            )

    low_priced = [c for c in watchlist if c.current_price < LOW_PRICE_PCT_LABEL]
    if low_priced:
        names = ", ".join(c.symbol for c in low_priced)
        alerts.append(
            GuardrailAlert(
                "low-price-illusion",
                "warning",
                "Rule #3 · Low-Price Illusion",
                f"{names} trade under ₹50. Low share price does not mean low risk — "
                "risk is governed by volatility, stop-loss, and position size.",
            )
        )

    extended = [c for c in watchlist if c.day_change_pct >= EXTENDED_DAY_CHANGE_PCT]
    if extended:
        names = ", ".join(f"{c.symbol} (+{to_fixed(c.day_change_pct, 1):.1f}%)" for c in extended)
        alerts.append(
            GuardrailAlert(
                "chasing-extended",
                "danger",
                "Rule #4 · Chasing Extended Move",
                f"{names} are already up >10%. Confirm liquidity and avoid "
                "chasing extended breakouts.",
            )
        )

    over = [c for c in watchlist if c.capital_allocation_pct >= OVER_ALLOCATED_PCT]
    if over:
        names = ", ".join(c.symbol for c in over)
        alerts.append(
            GuardrailAlert(
                "single-trade-capital",
                "warning",
                "Capital Allocation Guardrail",
                f"{names} deploy ~100% of total capital on a single trade. "
                "Split capital sensibly across your 3–4 shortlisted setups.",
            )
        )

    total_deployed = sum(c.capital_deployed for c in watchlist)
    reference = watchlist[0].total_capital if watchlist else 100_000.0
    if (
        len(watchlist) > 1
        and reference > 0
        and total_deployed > reference * COMBINED_CAPITAL_MULTIPLE
    ):
        alerts.append(
            GuardrailAlert(
                "combined-capital",
                "warning",
                "Combined Watchlist Capital",
                f"Combined planned deployment ({_format_inr_server(total_deployed)}) "
                "exceeds 1.5× base capital "
                f"({_format_inr_server(reference)}). Trigger only the highest-conviction "
                "setups concurrently.",
            )
        )
    return tuple(alerts)


# ---------------------------------------------------------------------------
# Journal analytics
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JournalBreakdownRow:
    label: str
    trades: int
    wins: int
    win_rate_pct: float
    net_pnl: float


@dataclass(frozen=True, slots=True)
class JournalEquityPoint:
    date: str
    cumulative_pnl: float


@dataclass(frozen=True, slots=True)
class JournalAnalytics:
    total_logged: int
    trade_count: int
    no_trade_days: int
    overall_win_rate_pct: float
    total_net_pnl: float
    avg_win: float
    avg_loss: float
    payoff_ratio: float | None
    expectancy_per_trade: float
    equity_curve: tuple[JournalEquityPoint, ...]
    followed: JournalBreakdownRow
    skipped: JournalBreakdownRow
    by_catalyst: tuple[JournalBreakdownRow, ...]
    by_sentiment: tuple[JournalBreakdownRow, ...]


def _summarize(label: str, items: Sequence[JournalEntry]) -> JournalBreakdownRow:
    trades = [e for e in items if e.result != "No-Trade"]
    wins = sum(1 for e in trades if e.result == "Profit")
    return JournalBreakdownRow(
        label=label,
        trades=len(trades),
        wins=wins,
        win_rate_pct=to_fixed(wins / len(trades) * 100, 1) if trades else 0.0,
        net_pnl=sum(e.pnl for e in trades),
    )


def compute_journal_analytics(entries: Sequence[JournalEntry]) -> JournalAnalytics:
    trades = [e for e in entries if e.result != "No-Trade"]
    wins = sum(1 for e in trades if e.result == "Profit")
    win_pnls = [e.pnl for e in trades if e.result == "Profit"]
    loss_pnls = [e.pnl for e in trades if e.result == "Loss"]
    total = sum(e.pnl for e in trades)
    avg_win = sum(win_pnls) / len(win_pnls) if win_pnls else 0.0
    avg_loss = sum(loss_pnls) / len(loss_pnls) if loss_pnls else 0.0
    payoff = (
        to_fixed(avg_win / abs(avg_loss), 2) if win_pnls and loss_pnls and avg_loss != 0 else None
    )
    # Stable date sort (JS sorts with an index tie-break).
    ordered = [e for _, e in sorted(enumerate(trades), key=lambda p: (p[1].date, p[0]))]
    curve: list[JournalEquityPoint] = []
    running = 0.0
    for e in ordered:
        running += e.pnl
        curve.append(JournalEquityPoint(e.date, running))

    by_catalyst = tuple(
        row
        for cat in ("Quarterly Results", "Sector News", "Global Cues", "None")
        if (row := _summarize(cat, [e for e in entries if e.catalyst_type == cat])).trades > 0
    )
    by_sentiment = tuple(
        row
        for s in ("Bullish", "Mildly Positive", "Flat", "Bearish")
        if (row := _summarize(s, [e for e in entries if e.market_sentiment == s])).trades > 0
    )
    return JournalAnalytics(
        total_logged=len(entries),
        trade_count=len(trades),
        no_trade_days=sum(1 for e in entries if e.result == "No-Trade"),
        overall_win_rate_pct=to_fixed(wins / len(trades) * 100, 1) if trades else 0.0,
        total_net_pnl=total,
        avg_win=to_fixed(avg_win, 2),
        avg_loss=to_fixed(avg_loss, 2),
        payoff_ratio=payoff,
        expectancy_per_trade=to_fixed(total / len(trades), 2) if trades else 0.0,
        equity_curve=tuple(curve),
        followed=_summarize("Process Followed", [e for e in entries if e.process_followed]),
        skipped=_summarize("Process Skipped", [e for e in entries if not e.process_followed]),
        by_catalyst=by_catalyst,
        by_sentiment=by_sentiment,
    )


# ---------------------------------------------------------------------------
# Day roll + heatmap sync
# ---------------------------------------------------------------------------

_DEFAULT_SECTORS: tuple[SectorPerformance, ...] = (
    SectorPerformance("Banking", 0.0, "Mixed", liquid_peers=("HDFCBANK", "ICICIBANK", "AXISBANK")),
    SectorPerformance("IT", 0.0, "Mixed", liquid_peers=("INFY", "TCS", "HCLTECH")),
    SectorPerformance("Pharma", 0.0, "Mixed", liquid_peers=("SUNPHARMA", "CIPLA", "DRREDDY")),
    SectorPerformance("Auto", 0.0, "Mixed", liquid_peers=("TMPV", "M&M", "MARUTI")),
    SectorPerformance("FMCG", 0.0, "Mixed", liquid_peers=("ITC", "HINDUNILVR", "BRITANNIA")),
    SectorPerformance("Metals", 0.0, "Mixed", liquid_peers=("TATASTEEL", "HINDALCO", "JSWSTEEL")),
    SectorPerformance("Energy", 0.0, "Mixed", liquid_peers=("RELIANCE", "NTPC", "POWERGRID")),
    SectorPerformance("Realty", 0.0, "Mixed", liquid_peers=("DLF", "GODREJPROP", "OBEROIRLTY")),
)


def build_blank_fresh_day(
    today_iso: str,
    prev_journal: Sequence[JournalEntry] = (),
    archived_days: Sequence[ArchivedDay] = (),
) -> DeskState:
    return DeskState(
        active_demo="custom",
        trading_day=DeskDay(date=today_iso),
        sectors=_DEFAULT_SECTORS,
        journal_entries=tuple(prev_journal),
        archived_days=tuple(archived_days),
    )


def roll_trading_day(state: DeskState, today: date) -> DeskState:
    """Start *today* on first use; on the next trading day archive the old
    watchlist and drop its unordered candidates and news. Else ``state`` itself."""
    td = state.trading_day
    if td is None:
        return replace(state, trading_day=DeskDay(date=today.isoformat()))
    if today.isoformat() <= td.date or not is_trading_day(today):
        return state
    symbols = tuple(
        c.symbol for c in state.candidates if c.status in _WATCHLIST_STATUSES
    )
    archived = state.archived_days + ((ArchivedDay(td.date, symbols),) if symbols else ())
    return replace(
        state,
        trading_day=DeskDay(date=today.isoformat()),
        archived_days=archived,
        candidates=tuple(c for c in state.candidates if c.order_id is not None),
        news_events=(),
    )


@dataclass(frozen=True, slots=True)
class HeatmapSector:
    sector: str
    index_symbol: str | None = None
    index_level: float | None = None
    change_pct: float | None = None
    status: str = "Mixed"
    source: str | None = None
    liquid_peers: tuple[str, ...] = ()


def sync_heatmap(
    state: DeskState,
    heatmap_sectors: Sequence[HeatmapSector],
    *,
    heatmap_as_of: str | None,
) -> DeskState:
    """``syncServerHeatmapFromIndianMarket``: sectors replaced wholesale. The
    trading-day date is owned by ``roll_trading_day``: the heatmap's session is
    usually the previous day, and writing it back made the next roll wipe the
    watchlist. ``heatmap_as_of`` is accepted for callers but not stored."""
    sectors = tuple(
        SectorPerformance(
            sector=s.sector,
            change_pct=s.change_pct,
            status=s.status,
            index_symbol=s.index_symbol,
            index_level=s.index_level,
            source=s.source,
            liquid_peers=tuple(s.liquid_peers),
        )
        for s in heatmap_sectors
    )
    return replace(state, sectors=sectors)


# ---------------------------------------------------------------------------
# Hydration (workspace projection)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HydratedCandidate:
    record: HydratableCandidate
    gate_result: GateResult | None
    plan: PositionPlan | None


@dataclass(frozen=True, slots=True)
class HydratedWorkspace:
    state: DeskState
    evaluations: tuple[tuple[str, GateResult], ...]
    passing_count: int
    watchlist_count: int
    is_no_trade_day: bool
    no_trade_banner: bool
    guardrails: tuple[GuardrailAlert, ...]
    journal_analytics: JournalAnalytics
    candidates: tuple[HydratedCandidate, ...]


def hydrate_workspace(state: DeskState, limits: RiskLimits) -> HydratedWorkspace:
    """Re-evaluate gates and re-derive plans server-side; D11 status rule."""
    td = state.trading_day or DeskDay(date="")
    macro = td.macro_context
    sentiment = classify_macro_sentiment(
        macro.us_markets_change_pct,
        macro.gift_nifty_bias,
        macro.crude_oil_trend,
        macro.dollar_index_trend,
    )
    evaluations: list[tuple[str, GateResult]] = []
    hydrated: list[HydratedCandidate] = []
    pairs: list[tuple[Candidate, MarketEvidence]] = []
    for rec in state.candidates:
        gate: GateResult | None = None
        plan: PositionPlan | None = None
        new_rec = rec
        eff = effective_candidate(rec)
        if eff is not None and rec.market is not None:
            gate = evaluate_gates(eff, rec.market)
            evaluations.append((rec.id, gate))
            pairs.append((eff, rec.market))
            status = reconcile_status(
                rec.status, auto_rejected=gate.auto_rejected, all_passed=gate.all_passed
            )
            c = eff
            plan_input = replace(
                c,
                planned_entry=c.planned_entry if c.planned_entry > 0 else rec.current_price,
                planned_stop_loss=c.planned_stop_loss
                if c.planned_stop_loss > 0
                else max(1.0, rec.current_price * 0.99),
            )
            plan = plan_position(plan_input, limits)
            new_rec = replace(rec, candidate=eff, status=status, position_plan=plan)
        hydrated.append(HydratedCandidate(new_rec, gate, plan))

    from tradex_application.desk.gates import compute_no_trade_day_verdict

    is_no_trade = compute_no_trade_day_verdict(
        pairs, manual_no_trade_override=td.manual_no_trade_override
    )
    new_state = replace(
        state,
        trading_day=replace(
            td,
            macro_context=replace(macro, overall_sentiment=sentiment),
            is_no_trade_day=is_no_trade,
        ),
        candidates=tuple(h.record for h in hydrated),
    )
    views = tuple(
        GuardrailView(
            status=h.record.status,
            sector=h.record.sector,
            symbol=h.record.symbol,
            current_price=h.record.current_price,
            day_change_pct=h.record.day_change_pct,
            capital_allocation_pct=h.plan.capital_allocation_pct if h.plan else 0.0,
            capital_deployed=h.plan.capital_deployed if h.plan else 0.0,
            total_capital=h.plan.total_capital if h.plan else 100_000.0,
        )
        for h in hydrated
    )
    return HydratedWorkspace(
        state=new_state,
        evaluations=tuple(evaluations),
        passing_count=sum(1 for _, g in evaluations if g.all_passed),
        watchlist_count=sum(
            1 for h in hydrated if h.record.status in _WATCHLIST_STATUSES
        ),
        is_no_trade_day=is_no_trade,
        no_trade_banner=is_no_trade
        and (td.routine_progress.five_point_filter_done or td.manual_no_trade_override),
        guardrails=compute_watchlist_guardrails(views),
        journal_analytics=compute_journal_analytics(state.journal_entries),
        candidates=tuple(hydrated),
    )


# ---------------------------------------------------------------------------
# Intents-only PUT (W1C T2 behaviour, re-asserted in Python)
# ---------------------------------------------------------------------------

_CLIENT_STATUSES = (
    CandidateStatus.RAW,
    CandidateStatus.REJECTED,
    CandidateStatus.FINAL_WATCHLIST,
)
_WATCHLIST_STATUSES = (CandidateStatus.FINAL_WATCHLIST, CandidateStatus.ACTIVE_TRADE)
MAX_WATCHLIST = 5
CATALYST_TYPES = ("Quarterly Results", "Sector News", "Global Cues", "None")


class WatchlistCapError(ValueError):
    pass


class ChasingNotConfirmedError(ValueError):
    pass
_GIFT_VALUES = ("Positive", "Flat", "Negative")
_TREND_VALUES = ("Up", "Flat", "Down")
_PLAN_INTENTS: tuple[tuple[str, str], ...] = (
    ("totalCapital", "total_capital"),
    ("maxRiskPct", "max_risk_pct"),
    ("plannedEntry", "planned_entry"),
    ("plannedStopLoss", "planned_stop_loss"),
    ("plannedTarget", "planned_target"),
    ("side", "side"),
    ("productMode", "product_mode"),
    ("tickSize", "tick_size"),
    ("keyLevelsNote", "key_levels_note"),
)
_NUMERIC_PLAN_KEYS = {
    "totalCapital",
    "maxRiskPct",
    "plannedEntry",
    "plannedStopLoss",
    "plannedTarget",
    "tickSize",
}
_ROUTINE_KEYS: tuple[tuple[str, str], ...] = (
    ("preMarketPrepDone", "pre_market_prep_done"),
    ("newsScanDone", "news_scan_done"),
    ("postOpenScanDone", "post_open_scan_done"),
    ("fivePointFilterDone", "five_point_filter_done"),
    ("watchlistFinalized", "watchlist_finalized"),
    ("positionSizingDone", "position_sizing_done"),
)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def apply_intents(current: DeskState, body: Mapping[str, Any] | None) -> DeskState:
    """Client PUT may set intents only: computed/measured/server-owned fields
    (gate flags, restrictions, derived plan numbers, sectors, current price,
    order linkage, macro sentiment, derived macro/no-trade verdicts, the
    trading-day date) are ignored. New candidate ids never acquire measured
    fields: restrictions fail closed to unknown."""
    if body is None or not isinstance(body, Mapping):
        return current
    next_state = current

    if body.get("activeDemo") in ("active_banking", "no_trade", "custom"):
        next_state = replace(next_state, active_demo=str(body["activeDemo"]))

    td_in = body.get("tradingDay")
    if isinstance(td_in, Mapping) and next_state.trading_day is not None:
        td = next_state.trading_day
        mc_in = td_in.get("macroContext")
        if isinstance(mc_in, Mapping):
            mc = td.macro_context
            us = mc_in.get("usMarketsChangePct")
            if _is_number(us):
                mc = replace(mc, us_markets_change_pct=float(us))
            if mc_in.get("giftNiftyBias") in _GIFT_VALUES:
                mc = replace(mc, gift_nifty_bias=str(mc_in["giftNiftyBias"]))
            if mc_in.get("crudeOilTrend") in _TREND_VALUES:
                mc = replace(mc, crude_oil_trend=str(mc_in["crudeOilTrend"]))
            if mc_in.get("dollarIndexTrend") in _TREND_VALUES:
                mc = replace(mc, dollar_index_trend=str(mc_in["dollarIndexTrend"]))
            td = replace(td, macro_context=mc)
        rp_in = td_in.get("routineProgress")
        if isinstance(rp_in, Mapping):
            rp = td.routine_progress
            for client_key, attr in _ROUTINE_KEYS:
                if isinstance(rp_in.get(client_key), bool):
                    rp = replace(rp, **{attr: rp_in[client_key]})
            td = replace(td, routine_progress=rp)
        if isinstance(td_in.get("manualNoTradeOverride"), bool):
            td = replace(td, manual_no_trade_override=bool(td_in["manualNoTradeOverride"]))
        next_state = replace(next_state, trading_day=td)

    if isinstance(body.get("newsEvents"), list):
        next_state = replace(next_state, news_events=tuple(body["newsEvents"]))
    if isinstance(body.get("journalEntries"), list):
        entries = tuple(
            JournalEntry.from_mapping(e) if isinstance(e, Mapping) else e
            for e in body["journalEntries"]
            if isinstance(e, (Mapping, JournalEntry))
        )
        next_state = replace(next_state, journal_entries=entries)
    if isinstance(body.get("archivedDays"), list):
        archived = tuple(
            ArchivedDay(str(e.get("date", "")), tuple(str(s) for s in e.get("symbols", ())))
            if isinstance(e, Mapping)
            else e
            for e in body["archivedDays"]
            if isinstance(e, (Mapping, ArchivedDay))
        )
        next_state = replace(next_state, archived_days=archived)
    if isinstance(body.get("revengeCooldownActive"), bool):
        next_state = replace(
            next_state, revenge_cooldown_active=bool(body["revengeCooldownActive"])
        )
    if isinstance(body.get("lastLossSymbol"), str) or (
        body.get("lastLossSymbol") is None and "lastLossSymbol" in body
    ):
        next_state = replace(next_state, last_loss_symbol=body.get("lastLossSymbol"))

    raw_candidates = body.get("candidates")
    if isinstance(raw_candidates, list):
        by_id = {c.id: c for c in current.candidates}
        out: list[HydratableCandidate] = []
        for raw in raw_candidates:
            if not isinstance(raw, Mapping):
                continue
            cid = raw.get("id") if isinstance(raw.get("id"), str) else ""
            server = by_id.get(cid) if cid else None
            if not cid and server is None:
                continue
            rec = server if server is not None else _new_candidate_from_put(raw, cid)
            before = rec.status
            status = raw.get("status")
            # ACTIVE_TRADE is server-owned: a client may neither set nor clear it.
            if (
                isinstance(status, str)
                and status in _CLIENT_STATUSES
                and before != CandidateStatus.ACTIVE_TRADE
            ):
                rec = replace(rec, status=status)
            chasing = raw.get("chasingConfirmed")
            if isinstance(chasing, bool) and rec.candidate is not None:
                rec = replace(rec, candidate=replace(rec.candidate, chasing_confirmed=chasing))
            rec = _apply_plan_intents(rec, raw)
            rec = replace(rec, attest=_apply_attest(rec.attest, raw.get("attest")))
            if (
                rec.status == CandidateStatus.FINAL_WATCHLIST
                and before != CandidateStatus.FINAL_WATCHLIST
                and rec.market is not None
                and rec.market.day_change_pct >= EXTENDED_DAY_CHANGE_PCT
                and not (rec.candidate is not None and rec.candidate.chasing_confirmed)
            ):
                raise ChasingNotConfirmedError(
                    f"{rec.symbol} is up 10% or more: confirm liquidity and setup "
                    "before adding it to the watchlist."
                )
            out.append(rec)
        if sum(c.status in _WATCHLIST_STATUSES for c in out) > MAX_WATCHLIST:
            raise WatchlistCapError(f"Watchlist is capped at {MAX_WATCHLIST} active stocks.")
        next_state = replace(next_state, candidates=tuple(out))
    return next_state


def _apply_attest(a: Attestations, raw: Any) -> Attestations:
    """Only the five attestation keys, each type-checked; anything else is ignored."""
    if not isinstance(raw, Mapping):
        return a
    ch: dict[str, Any] = {}
    if "circuitProne" in raw and (
        raw["circuitProne"] is None or isinstance(raw["circuitProne"], bool)
    ):
        ch["circuit_prone"] = raw["circuitProne"]
    ct = raw.get("catalystType")
    if ct in CATALYST_TYPES:
        ch["catalyst_type"] = None if ct == "None" else ct
    if isinstance(raw.get("catalystDescription"), str):
        ch["catalyst_description"] = raw["catalystDescription"]
    for key, attr in (("freshNewsConfirmed", "fresh_news_confirmed"),
                      ("corporateActionVerified", "corporate_action_verified")):
        if isinstance(raw.get(key), bool):
            ch[attr] = raw[key]
    return replace(a, **ch)


def _apply_plan_intents(rec: HydratableCandidate, raw: Mapping[str, Any]) -> HydratableCandidate:
    raw_plan = raw.get("positionPlan")
    if not isinstance(raw_plan, Mapping) or rec.candidate is None:
        return rec
    changes: dict[str, Any] = {}
    for client_key, attr in _PLAN_INTENTS:
        if client_key not in raw_plan:
            continue
        value = raw_plan[client_key]
        if client_key == "plannedTarget" and value is None:
            changes[attr] = None
        elif client_key in _NUMERIC_PLAN_KEYS and _is_number(value):
            changes[attr] = float(value)
        elif client_key not in _NUMERIC_PLAN_KEYS and isinstance(value, str):
            changes[attr] = value
    if changes:
        rec = replace(rec, candidate=replace(rec.candidate, **changes))
    return rec


def _new_candidate_from_put(raw: Mapping[str, Any], cid: str) -> HydratableCandidate:
    """New ids from a PUT start fail-closed: no measured evidence, no linkage."""
    symbol = raw.get("symbol") if isinstance(raw.get("symbol"), str) else cid
    sector = raw.get("sector") if isinstance(raw.get("sector"), str) else ""
    price = float(raw["currentPrice"]) if _is_number(raw.get("currentPrice")) else 0.0
    candidate = Candidate(
        symbol=str(symbol),
        planned_entry=price,
        planned_stop_loss=0.0,
        planned_quantity=0,  # no server plan exists for a PUT-born candidate
        is_circuit_prone=None,
        is_t2t=None,
        is_low_free_float=None,
        corporate_action_verified=False,
    )
    rpc = raw.get("positionPlan") if isinstance(raw.get("positionPlan"), Mapping) else {}
    rec = HydratableCandidate(cid, str(symbol), sector, candidate=candidate)
    candidate = _apply_plan_intents(rec, {"positionPlan": rpc}).candidate or candidate
    status = raw.get("status")
    return HydratableCandidate(
        id=cid,
        symbol=str(symbol),
        sector=sector,
        status=(
            status
            if isinstance(status, str) and status in _CLIENT_STATUSES
            else CandidateStatus.RAW
        ),
        candidate=candidate,
        market=MarketEvidence(
            price=price,
            day_change_pct=0.0,
            avg_daily_volume=0.0,
            bid_price=price,
            ask_price=price,
            atr14=0.0,
        ),
        current_price=price,
        day_change_pct=float(raw["dayChangePct"]) if _is_number(raw.get("dayChangePct")) else 0.0,
    )


# ---------------------------------------------------------------------------
# Candidate cancel (workspace update half of Node cancelOrder)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CancelResult:
    ok: bool
    status: int
    detail: str
    state: str = "rejected"  # rejected | uncertain
    workspace: DeskState | None = None


def cancel_candidate_order(
    state: DeskState,
    candidate_id: str,
    *,
    cancel_fn: Callable[[str, str], Any],
    key_factory: Callable[[], str],
) -> CancelResult:
    """One cancel intent per attached order: the key is minted once, stored
    on the candidate, and reused across retries. ``cancel_fn(order_id, key)``
    returns a core-shaped result (``ok``/``status``/``detail``/``outcome``);
    the engine call itself stays behind ``Desk.cancel``/``orders.cancel_order``.
    Legal in every day state: no OPEN-only check (R13 is W3C's machine)."""
    rec = next((c for c in state.candidates if c.id == candidate_id), None)
    if rec is None:
        return CancelResult(False, 404, f"Candidate '{candidate_id}' not found in workspace.")
    if not rec.order_id:
        return CancelResult(False, 409, "No core order is attached to this candidate.")
    key = rec.cancel_idempotency_key or key_factory()
    if key != rec.cancel_idempotency_key:
        rec = replace(rec, cancel_idempotency_key=key)
        state = replace(
            state,
            candidates=tuple(
                replace(c, cancel_idempotency_key=key) if c.id == candidate_id else c
                for c in state.candidates
            ),
        )
    result = cancel_fn(rec.order_id, key)
    if not getattr(result, "ok", False):
        if getattr(result, "outcome", None) == "uncertain":
            uncertain = replace(
                state,
                candidates=tuple(
                    replace(c, submission_uncertain=True)
                    if c.id == candidate_id and c.cancel_idempotency_key == key
                    else c
                    for c in state.candidates
                ),
            )
            return CancelResult(
                False,
                202,
                f"{getattr(result, 'detail', '')} Retry the cancel for the same order "
                "to reconcile against core under the original cancel intent.",
                state="uncertain",
                workspace=uncertain,
            )
        return CancelResult(
            False,
            int(getattr(result, "status", 422)),
            str(getattr(result, "detail", "")),
            workspace=state,
        )
    updated = replace(
        state,
        candidates=tuple(
            replace(
                c,
                status=CandidateStatus.FINAL_WATCHLIST,
                order_id=None,
                cancel_idempotency_key=None,
                submission_uncertain=False,
            )
            if c.id == candidate_id
            else c
            for c in state.candidates
        ),
    )
    return CancelResult(True, 200, "", workspace=updated)
