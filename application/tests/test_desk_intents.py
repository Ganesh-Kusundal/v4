import pytest
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import (
    ChasingNotConfirmedError,
    DeskDay,
    DeskState,
    HydratableCandidate,
    WatchlistCapError,
    apply_intents,
)


def state_with(n_watch=0, n_raw=1, day_change_pct=2.0, chasing_confirmed=False) -> DeskState:
    recs = []
    for i in range(n_watch + n_raw):
        sym = f"C{i}"
        recs.append(HydratableCandidate(
            f"c{i}", sym, "Banking",
            status="FINAL_WATCHLIST" if i < n_watch else "RAW",
            candidate=Candidate(symbol=sym, planned_entry=500.0, planned_stop_loss=495.0,
                                planned_quantity=0, is_circuit_prone=None, is_t2t=False,
                                is_low_free_float=False, corporate_action_verified=False,
                                chasing_confirmed=chasing_confirmed),
            market=MarketEvidence(price=500.0, day_change_pct=day_change_pct,
                                  avg_daily_volume=5_200_000, bid_price=500.0,
                                  ask_price=500.05, atr14=9.5)))
    return DeskState(trading_day=DeskDay(date="2026-12-18"), candidates=tuple(recs))


STATE = state_with(n_raw=1)


def test_attest_intents_are_stored():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {
        "circuitProne": False, "catalystType": "Sector News", "catalystDescription": "RBI policy",
        "freshNewsConfirmed": True, "corporateActionVerified": True}}]})
    assert out.candidates[0].attest == Attestations(False, "Sector News", "RBI policy", True, True)


def test_circuit_prone_null_clears_the_answer():
    answered = apply_intents(
        STATE, {"candidates": [{"id": "c0", "attest": {"circuitProne": False}}]}
    )
    cleared = apply_intents(
        answered, {"candidates": [{"id": "c0", "attest": {"circuitProne": None}}]}
    )
    assert cleared.candidates[0].attest.circuit_prone is None


def test_unknown_catalyst_type_is_ignored():
    out = apply_intents(
        STATE, {"candidates": [{"id": "c0", "attest": {"catalystType": "Telegram tip"}}]}
    )
    assert out.candidates[0].attest.catalyst_type is None


def test_catalyst_none_stores_none():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {"catalystType": "None"}}]})
    assert out.candidates[0].attest.catalyst_type is None


def test_measured_fields_cannot_be_set_through_attest():
    out = apply_intents(
        STATE, {"candidates": [{"id": "c0", "attest": {"isT2T": False}, "isT2T": False}]}
    )
    assert out.candidates[0].candidate == STATE.candidates[0].candidate


def test_client_cannot_set_active_trade():
    out = apply_intents(
        STATE,
        {
            "candidates": [
                {"id": "c0", "status": "ACTIVE_TRADE"},
                {"id": "new1", "symbol": "NEW1", "status": "ACTIVE_TRADE"},
            ]
        },
    )
    assert [c.status for c in out.candidates] == ["RAW", "RAW"]


def test_sixth_watchlist_stock_is_refused():
    with pytest.raises(WatchlistCapError, match="capped at 5"):
        apply_intents(state_with(n_watch=5, n_raw=1), {"candidates": [
            *({"id": f"c{i}"} for i in range(5)), {"id": "c5", "status": "FINAL_WATCHLIST"}]})


def test_promoting_an_extended_mover_needs_the_chasing_confirmation():
    hot = state_with(n_raw=1, day_change_pct=12.0, chasing_confirmed=False)
    with pytest.raises(ChasingNotConfirmedError, match="C0 is up 10% or more"):
        apply_intents(hot, {"candidates": [{"id": "c0", "status": "FINAL_WATCHLIST"}]})
    ok = apply_intents(
        hot, {"candidates": [{"id": "c0", "status": "FINAL_WATCHLIST", "chasingConfirmed": True}]}
    )
    assert ok.candidates[0].status == "FINAL_WATCHLIST"
