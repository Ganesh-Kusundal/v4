from __future__ import annotations

from datetime import date
from decimal import Decimal

from tradex_application.desk.types import Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ArchivedDay,
    DeskDay,
    DeskState,
    HydratableCandidate,
    JournalEntry,
    RoutineProgress,
    hydrate_workspace,
    roll_trading_day,
    sync_heatmap,
)
from tradex_domain.risk_budget import RiskLimits

BIG = Decimal(10**12)
LIMITS = RiskLimits(
    max_order_value=BIG,
    max_position_value=BIG,
    max_orders_per_minute=100,
    max_daily_loss_amt=BIG,
    max_drawdown_pct=Decimal(100),
)
FRI, SAT, MON = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 21)


def friday_state() -> DeskState:
    def rec(cid: str, status: str, **kw) -> HydratableCandidate:
        return HydratableCandidate(id=cid, symbol=cid, sector="IT", status=status, **kw)

    return DeskState(
        trading_day=DeskDay(date="2026-12-18"),
        news_events=("n1",),
        candidates=(
            rec("W1", "FINAL_WATCHLIST"),
            rec("W2", "FINAL_WATCHLIST"),
            rec("HELD", "RAW", order_id="o1"),
            rec("R1", "RAW"),
        ),
        journal_entries=(JournalEntry(id="j1", result="Profit", pnl=5),),
        revenge_cooldown_active=True,
    )


def state_all_rejected(**kw) -> DeskState:
    cand = Candidate(
        symbol="AAA", planned_entry=100, planned_stop_loss=98, planned_target=104,
        planned_quantity=100, total_capital=100_000, max_risk_pct=1, is_circuit_prone=True,
        is_t2t=False, is_low_free_float=False, catalyst_type="None", is_fresh_news=False,
        vwap_status="Below VWAP", orb_breakout_with_volume=False,
        relative_strength_vs_nifty="Weak",
    )
    mkt = MarketEvidence(price=100, day_change_pct=1, avg_daily_volume=10,
        bid_price=99.95, ask_price=100.0, atr14=2)
    rec = HydratableCandidate(
        id="c1", symbol="AAA", sector="IT", candidate=cand, market=mkt, current_price=100
    )
    progress = RoutineProgress(five_point_filter_done=kw.pop("five_point_filter_done", False))
    day = DeskDay(date="2026-12-18", routine_progress=progress, **kw)
    return DeskState(trading_day=day, candidates=(rec,))


def test_first_use_starts_a_day():
    assert roll_trading_day(DeskState(), FRI).trading_day == DeskDay(date="2026-12-18")


def test_same_day_and_weekend_do_not_roll():
    s = friday_state()
    assert roll_trading_day(s, FRI) is s
    assert roll_trading_day(s, SAT) is s


def test_next_trading_day_archives_and_resets():
    out = roll_trading_day(friday_state(), MON)
    assert out.trading_day == DeskDay(date="2026-12-21")
    assert out.archived_days[-1] == ArchivedDay("2026-12-18", ("W1", "W2"))
    assert [c.id for c in out.candidates] == ["HELD"]
    assert out.news_events == ()
    assert out.journal_entries == friday_state().journal_entries
    assert out.revenge_cooldown_active is True


def test_earlier_heatmap_session_does_not_make_the_roll_wipe_the_watchlist():
    synced = sync_heatmap(friday_state(), [], heatmap_as_of="2026-12-17")
    assert synced.trading_day.date == "2026-12-18"
    assert roll_trading_day(synced, FRI) is synced
    assert [c.id for c in roll_trading_day(synced, FRI).candidates][:2] == ["W1", "W2"]


def test_banner_waits_for_step_4():
    ws = hydrate_workspace(state_all_rejected(five_point_filter_done=False), LIMITS)
    assert ws.is_no_trade_day is True and ws.no_trade_banner is False
    ws = hydrate_workspace(state_all_rejected(five_point_filter_done=True), LIMITS)
    assert ws.no_trade_banner is True


def test_manual_override_shows_the_banner_at_once():
    ws = hydrate_workspace(state_all_rejected(manual_no_trade_override=True), LIMITS)
    assert ws.no_trade_banner is True
