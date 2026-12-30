import json
import math
from dataclasses import replace

import pytest
from tradex_application.desk.state_codec import DeskBlobError, state_from_blob, state_to_blob
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ArchivedDay,
    DeskDay,
    DeskState,
    HydratableCandidate,
    JournalEntry,
    MacroContext,
    RoutineProgress,
    SectorPerformance,
)


def _market(price=100.0):
    return MarketEvidence(
        price, 1.5, 1e6, 99.9, 100.1, 2.0, beta=1.1, book_observed=True, bid_depth_qty=500.0
    )


def rich_state() -> DeskState:
    cand = Candidate(
        "AAA", 100.0, 98.0, 50, total_capital=1e5, planned_target=105.0, is_circuit_prone=False
    )
    return DeskState(
        active_demo="live",
        trading_day=DeskDay(
            "2026-12-18",
            MacroContext(0.4, "Up", "Down", "Flat", "Bullish"),
            RoutineProgress(pre_market_prep_done=True, news_scan_done=True),
            is_no_trade_day=False,
        ),
        news_events=({"headline": "x", "symbols": ["AAA"]},),
        sectors=(
            SectorPerformance("IT", 1.2, "Strong", "NIFTYIT", 3e4, "yahoo", ("AAA", "BBB")),
            SectorPerformance("Bank"),
        ),
        candidates=(
            HydratableCandidate(
                "c1",
                "AAA",
                "IT",
                "FINAL_WATCHLIST",
                cand,
                _market(),
                100.0,
                1.5,
                order_id="o1",
                attest=Attestations(False, "Earnings", "d", True, True),
                source="Top Gainers",
                evidence={"vwap": {"ok": True}},
            ),
            HydratableCandidate("c2", "BBB", "Bank"),
        ),
        journal_entries=(
            JournalEntry(id="j1", date="2026-12-17", symbol="AAA", result="Profit", pnl=12.5),
        ),
        archived_days=(ArchivedDay("2026-12-17", ("AAA", "BBB")),),
        revenge_cooldown_active=True,
        last_loss_symbol="CCC",
    )


def state_with_nan_price() -> DeskState:
    return DeskState(
        candidates=(HydratableCandidate("c1", "AAA", "IT", market=_market(float("nan"))),)
    )


def _rt(s):
    return state_from_blob(json.loads(json.dumps(state_to_blob(s), allow_nan=False)))


def test_round_trip_keeps_everything_but_the_derived_plan():
    s = rich_state()
    assert _rt(s) == replace(
        s, candidates=tuple(replace(c, position_plan=None) for c in s.candidates)
    )


def test_non_finite_market_values_survive():
    assert math.isnan(_rt(state_with_nan_price()).candidates[0].market.price)


@pytest.mark.parametrize(
    "blob",
    [{}, {"v": 2, "state": {}}, {"v": 1, "state": {"candidates": "x"}},
     {"v": 1, "state": {"trading_day": {"date": "garbage"}}}],
)
def test_unreadable_blob_raises(blob):
    with pytest.raises(DeskBlobError):
        state_from_blob(blob)


def test_empty_day_date_is_allowed():
    assert _rt(DeskState(trading_day=DeskDay(""))).trading_day.date == ""


def test_unexpected_keys_are_not_attributes():
    blob = state_to_blob(rich_state())
    blob["state"]["candidates"][0]["evil"] = 1
    assert not hasattr(state_from_blob(blob).candidates[0], "evil")
