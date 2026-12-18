"""T5 workspace operations: guardrails/journal parity vs the TS oracle
fixture, hydrate (D11), intents-only PUT, day roll, heatmap sync, cancel."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ArchivedDay,
    DeskDay,
    DeskState,
    GuardrailView,
    HydratableCandidate,
    JournalEntry,
    MacroContext,
    apply_intents,
    build_blank_fresh_day,
    cancel_candidate_order,
    compute_journal_analytics,
    compute_watchlist_guardrails,
    hydrate_workspace,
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
_F = json.loads((Path(__file__).parent / "data" / "desk_candidate_parity.json").read_text())


def _view(raw: dict) -> GuardrailView:
    plan = raw["positionPlan"]
    return GuardrailView(
        status=raw["status"],
        sector=raw["sector"],
        symbol=raw["symbol"],
        current_price=raw["currentPrice"],
        day_change_pct=raw["dayChangePct"],
        capital_allocation_pct=plan["capitalAllocationPct"],
        capital_deployed=plan["capitalDeployed"],
        total_capital=plan["totalCapital"],
    )


@pytest.mark.parametrize("case", _F["guardrails"], ids=lambda c: c["label"])
def test_guardrails_match_ts(case: dict) -> None:
    got = compute_watchlist_guardrails([_view(c) for c in case["candidates"]])
    assert [(g.id, g.severity, g.rule, g.message) for g in got] == [
        (a["id"], a["severity"], a["rule"], a["message"]) for a in case["output"]
    ]


@pytest.mark.parametrize("case", _F["journalAnalytics"], ids=lambda c: c["label"])
def test_journal_analytics_match_ts(case: dict) -> None:
    got = compute_journal_analytics([JournalEntry.from_mapping(e) for e in case["entries"]])
    o = case["output"]
    assert got.total_logged == o["totalLogged"]
    assert got.trade_count == o["tradeCount"]
    assert got.no_trade_days == o["noTradeDays"]
    assert got.overall_win_rate_pct == o["overallWinRatePct"]
    assert got.total_net_pnl == o["totalNetPnl"]
    assert (got.avg_win, got.avg_loss) == (o["avgWin"], o["avgLoss"])
    assert got.payoff_ratio == o["payoffRatio"]
    assert got.expectancy_per_trade == o["expectancyPerTrade"]
    assert [(p.date, p.cumulative_pnl) for p in got.equity_curve] == [
        (p["date"], p["cumulativePnl"]) for p in o["equityCurve"]
    ]
    assert (got.followed.label, got.followed.trades, got.followed.net_pnl) == (
        o["processComparison"]["followed"]["label"],
        o["processComparison"]["followed"]["trades"],
        o["processComparison"]["followed"]["netPnl"],
    )
    assert [r.label for r in got.by_catalyst] == [r["label"] for r in o["byCatalyst"]]
    assert [r.label for r in got.by_sentiment] == [r["label"] for r in o["bySentiment"]]


def test_guardrail_price_and_extended_boundaries() -> None:
    def view(price: float, day: float) -> GuardrailView:
        return GuardrailView("FINAL_WATCHLIST", "Banking", "AAA", price, day, 0, 0, 100_000)

    assert compute_watchlist_guardrails([view(49.99, 0)]) != ()
    assert compute_watchlist_guardrails([view(49.99, 0)])[0].id == "low-price-illusion"
    assert compute_watchlist_guardrails([view(50.0, 0)]) == ()
    assert compute_watchlist_guardrails([view(100, 9.99)]) == ()
    assert compute_watchlist_guardrails([view(100, 10.0)])[0].id == "chasing-extended"


def test_blank_fresh_day() -> None:
    journal = (JournalEntry(id="j1", result="Profit", pnl=5),)
    archived = (ArchivedDay("2026-12-01", ("AAA",)),)
    state = build_blank_fresh_day("2026-12-04", journal, archived)
    assert state.active_demo == "custom"
    assert state.trading_day.date == "2026-12-04"
    assert state.trading_day.macro_context.overall_sentiment == "Flat"
    assert state.trading_day.is_no_trade_day is False
    assert state.candidates == () and state.journal_entries == journal
    assert state.archived_days == archived
    assert [s.sector for s in state.sectors] == [
        "Banking",
        "IT",
        "Pharma",
        "Auto",
        "FMCG",
        "Metals",
        "Energy",
        "Realty",
    ]
    assert state.sectors[0].liquid_peers == ("HDFCBANK", "ICICIBANK", "AXISBANK")


def test_heatmap_sync_replaces_sectors_and_uses_heatmap_date() -> None:
    from tradex_application.desk.workspace import HeatmapSector as HS

    state = build_blank_fresh_day("2026-12-01")
    synced = sync_heatmap(
        state,
        [
            HS(
                "Banking",
                index_symbol="^NSEBANK",
                index_level=55000,
                change_pct=1.25,
                status="Strong",
                source="lake",
                liquid_peers=("HDFCBANK",),
            )
        ],
        heatmap_as_of="2026-12-04",
    )
    assert synced.trading_day.date == "2026-12-04"
    assert synced.sectors[0].change_pct == 1.25 and synced.sectors[0].status == "Strong"
    kept = sync_heatmap(state, [], heatmap_as_of=None)
    assert kept.trading_day.date == "2026-12-01" and kept.sectors == ()


ATTEST = Attestations(circuit_prone=False, fresh_news_confirmed=True)


def _passing_candidate() -> Candidate:
    return Candidate(
        symbol="AAA",
        planned_entry=100,
        planned_stop_loss=98,
        planned_target=104,
        planned_quantity=100,
        total_capital=100_000,
        max_risk_pct=1,
        is_circuit_prone=False,
        is_t2t=False,
        is_low_free_float=False,
        catalyst_type="Sector News",
        is_fresh_news=True,
        vwap_status="Above VWAP (Support Holding)",
        orb_breakout_with_volume=True,
        relative_strength_vs_nifty="Strong Outperformer",
    )


def _market(**kw) -> MarketEvidence:
    d = dict(
        price=100,
        day_change_pct=1,
        avg_daily_volume=1_000_000,
        bid_price=99.95,
        ask_price=100.0,
        atr14=2,
        beta=1.2,
        book_observed=True,
        bid_depth_qty=1000,
    )
    d.update(kw)
    return MarketEvidence(**d)


def _state(status: str, candidate: Candidate, market: MarketEvidence) -> DeskState:
    rec = HydratableCandidate(
        id="c1",
        symbol="AAA",
        sector="Banking",
        status=status,
        candidate=candidate,
        market=market,
        current_price=market.price,
        day_change_pct=market.day_change_pct,
        attest=ATTEST,
    )
    return DeskState(
        trading_day=DeskDay(
            date="2026-12-04",
            macro_context=MacroContext(us_markets_change_pct=1.0, gift_nifty_bias="Positive"),
        ),
        candidates=(rec,),
        journal_entries=(JournalEntry(id="j", date="2026-12-04", result="Profit", pnl=10),),
    )


def test_hydrate_passing_stays_final_and_recomputes() -> None:
    out = hydrate_workspace(_state("FINAL_WATCHLIST", _passing_candidate(), _market()), LIMITS)
    assert out.candidates[0].record.status == "FINAL_WATCHLIST"
    assert out.candidates[0].plan is not None and out.candidates[0].plan.calculated_quantity > 0
    assert out.passing_count == 1 and out.watchlist_count == 1
    assert out.is_no_trade_day is False
    assert out.state.trading_day.macro_context.overall_sentiment == "Bullish"
    assert out.journal_analytics.trade_count == 1


def test_hydrate_failing_final_demotes_but_never_active_trade() -> None:
    # Fails catalyst/technical gates but is NOT auto-rejected (restrictions known).
    failing = Candidate(
        symbol="AAA",
        planned_entry=100,
        planned_stop_loss=98,
        planned_quantity=1,
        is_circuit_prone=False,
        is_t2t=False,
        is_low_free_float=False,
    )
    demoted = hydrate_workspace(_state("FINAL_WATCHLIST", failing, _market()), LIMITS)
    assert demoted.candidates[0].record.status == "RAW"
    assert demoted.is_no_trade_day is True  # candidates exist, none passes
    active = hydrate_workspace(_state("ACTIVE_TRADE", failing, _market()), LIMITS)
    assert active.candidates[0].record.status == "ACTIVE_TRADE"  # D11
    rejected = hydrate_workspace(_state("REJECTED", failing, _market(avg_daily_volume=10)), LIMITS)
    assert rejected.candidates[0].record.status == "REJECTED"  # auto-rejected by Gate 1
    revived = hydrate_workspace(_state("REJECTED", failing, _market()), LIMITS)
    assert revived.candidates[0].record.status == "RAW"  # not auto-rejected any more


def test_intents_known_candidate_ignores_server_owned_fields() -> None:
    state = hydrate_workspace(_state("RAW", _passing_candidate(), _market()), LIMITS).state
    state = DeskState(
        trading_day=state.trading_day,
        candidates=(
            HydratableCandidate(
                id="c1",
                symbol="AAA",
                sector="Banking",
                status="RAW",
                candidate=_passing_candidate(),
                market=_market(),
                current_price=100,
                order_id="O1",
                cancel_idempotency_key="k1",
                attest=ATTEST,
            ),
        ),
    )
    body = {
        "activeDemo": "custom",
        "sectors": [{"sector": "Hacked", "changePct": 99}],
        "tradingDay": {
            "date": "2099-01-01",
            "isNoTradeDay": True,
            "manualNoTradeOverride": True,
            "macroContext": {
                "usMarketsChangePct": 5,
                "giftNiftyBias": "Negative",
                "overallSentiment": "Bearish",
                "crudeOilTrend": "Sideways",
            },
            "routineProgress": {"newsScanDone": True, "date": True},
        },
        "candidates": [
            {
                "id": "c1",
                "status": "FINAL_WATCHLIST",
                "chasingConfirmed": True,
                "currentPrice": 1,
                "orderId": "HACKED",
                "filters": {"restrictions": {"isCircuitProne": True}},
                "positionPlan": {
                    "plannedEntry": 101,
                    "calculatedQuantity": 99999,
                    "totalCapital": 50000,
                },
            }
        ],
    }
    out = apply_intents(state, body)
    rec = out.candidates[0]
    assert rec.status == "FINAL_WATCHLIST" and rec.candidate.chasing_confirmed is True
    assert rec.order_id == "O1" and rec.current_price == 100
    assert rec.candidate.is_circuit_prone is False  # restriction cannot be set by client
    assert rec.candidate.planned_entry == 101 and rec.candidate.total_capital == 50000
    assert out.sectors == state.sectors  # sectors are server-synced
    assert out.trading_day.date == "2026-12-04" and out.trading_day.is_no_trade_day is False
    assert out.trading_day.manual_no_trade_override is True
    assert out.trading_day.macro_context.us_markets_change_pct == 5
    assert out.trading_day.macro_context.crude_oil_trend == "Flat"  # invalid enum ignored
    assert out.trading_day.routine_progress.news_scan_done is True


def test_intents_new_candidate_is_fail_closed() -> None:
    state = build_blank_fresh_day("2026-12-04")
    body = {
        "candidates": [
            {
                "id": "new1",
                "symbol": "ZZZ",
                "sector": "IT",
                "status": "ACTIVE_TRADE",
                "currentPrice": 50,
                "orderId": "OX",
                "filters": {"restrictions": {"isCircuitProne": False, "isT2T": False}},
                "positionPlan": {"plannedEntry": 50, "calculatedQuantity": 777},
            },
            {"symbol": "NOID"},
            "junk",
        ]
    }
    out = apply_intents(state, body)
    assert len(out.candidates) == 1
    rec = out.candidates[0]
    assert rec.order_id is None
    assert rec.candidate.is_circuit_prone is None and rec.candidate.is_t2t is None
    assert rec.candidate.is_low_free_float is None
    assert apply_intents(state, None) is state
    assert apply_intents(state, {}) == state


def _cancel_state() -> DeskState:
    rec = HydratableCandidate(
        id="c1", symbol="AAA", sector="Banking", status="ACTIVE_TRADE", order_id="O1"
    )
    return DeskState(trading_day=DeskDay(date="2026-12-04"), candidates=(rec,))


def test_cancel_mints_key_once_and_uncertain_then_success() -> None:
    calls: list[tuple[str, str]] = []
    outcomes = iter(
        [
            SimpleNamespace(ok=False, outcome="uncertain", status=202, detail="timeout"),
            SimpleNamespace(ok=True, outcome=None, status=200, detail=""),
        ]
    )

    def cancel_fn(order_id: str, key: str):
        calls.append((order_id, key))
        return next(outcomes)

    minted: list[int] = []

    def key_factory() -> str:
        minted.append(1)
        return "KEY1"

    first = cancel_candidate_order(
        _cancel_state(), "c1", cancel_fn=cancel_fn, key_factory=key_factory
    )
    assert first.ok is False and first.status == 202 and first.state == "uncertain"
    assert first.workspace.candidates[0].submission_uncertain is True
    assert first.workspace.candidates[0].cancel_idempotency_key == "KEY1"

    second = cancel_candidate_order(
        first.workspace, "c1", cancel_fn=cancel_fn, key_factory=key_factory
    )
    assert second.ok is True
    rec = second.workspace.candidates[0]
    assert (
        rec.status == "FINAL_WATCHLIST"
        and rec.order_id is None
        and rec.cancel_idempotency_key is None
    )
    assert calls == [("O1", "KEY1"), ("O1", "KEY1")] and len(minted) == 1  # same intent reused


def test_cancel_not_found_and_no_order() -> None:
    noop = lambda o, k: SimpleNamespace(ok=True, outcome=None, status=200, detail="")  # noqa: E731
    missing = cancel_candidate_order(
        _cancel_state(), "nope", cancel_fn=noop, key_factory=lambda: "k"
    )
    assert missing.ok is False and missing.status == 404
    no_order = DeskState(candidates=(HydratableCandidate(id="c1", symbol="AAA", sector="S"),))
    res = cancel_candidate_order(no_order, "c1", cancel_fn=noop, key_factory=lambda: "k")
    assert res.ok is False and res.status == 409
