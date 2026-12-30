"""GET/PUT /api/desk/state over the durable store."""

from __future__ import annotations

from datetime import datetime

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_application.desk.types import Candidate, MarketEvidence  # noqa: E402
from tradex_application.desk.workspace import (  # noqa: E402
    DeskDay,
    DeskState,
    HydratableCandidate,
)
from tradex_domain.market_calendar import IST  # noqa: E402
from tradex_interfaces.desk_store import LAYOUT_ID, DeskStateStore  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_interfaces.workspace_store import WorkspaceStore  # noqa: E402

_RISK = {
    "TRADEX_RISK_MAX_ORDER_VALUE": "500000",
    "TRADEX_RISK_MAX_POSITION_VALUE": "2000000",
    "TRADEX_RISK_MAX_ORDERS_PER_MINUTE": "30",
    "TRADEX_RISK_MAX_DAILY_LOSS": "50000",
    "TRADEX_RISK_MAX_DRAWDOWN_PCT": "10",
}

TODAY = datetime.now(IST).date().isoformat()


def _rec(i, status="RAW", day_change_pct=2.0, **kw):
    sym = f"C{i}"
    return HydratableCandidate(
        f"c{i}", sym, "Banking", status=status,
        candidate=Candidate(symbol=sym, planned_entry=500.0, planned_stop_loss=495.0,
                            planned_quantity=0, is_circuit_prone=None, is_t2t=False,
                            is_low_free_float=False, corporate_action_verified=False),
        market=MarketEvidence(price=500.0, day_change_pct=day_change_pct,
                              avg_daily_volume=5_200_000, bid_price=500.0,
                              ask_price=500.05, atr14=9.5),
        **kw)


@pytest.fixture()
def path(tmp_path, monkeypatch):
    for key, value in _RISK.items():
        monkeypatch.setenv(key, value)
    p = tmp_path / "desk.sqlite"
    monkeypatch.setenv("TRADEX_DESK_DB", str(p))
    return p


@pytest.fixture()
def client(path):
    return TestClient(create_app())


def _seed(path, *recs, rev=1):
    DeskStateStore(path).save(
        DeskState(trading_day=DeskDay(date=TODAY), candidates=tuple(recs)), rev
    )


def test_selection_log_lists_the_days_status_changes(path):
    _seed(path, _rec(1))  # circuit status unknown: the gates reject it on first read
    client = TestClient(create_app())
    client.get("/api/desk/state")
    client.get("/api/desk/state")  # a second read changes nothing

    body = client.get("/api/desk/selection-log").json()

    assert body["day"] == TODAY
    changes = [(e["symbol"], e["was"], e["now"]) for e in body["entries"]]
    assert changes == [("C1", None, "REJECTED")]


def test_get_returns_revision_and_todays_trading_day(client):
    body = client.get("/api/desk/state").json()
    assert body["revision"] >= 1 and body["trading_day"]["date"]


def test_put_saves_macro_journal_and_routine(client, path):
    rev = client.get("/api/desk/state").json()["revision"]
    r = client.put("/api/desk/state", json={"revision": rev, "state": {
        "tradingDay": {"macroContext": {"usMarketsChangePct": 1.2, "giftNiftyBias": "Positive",
                                        "crudeOilTrend": "Down", "dollarIndexTrend": "Flat"},
                       "routineProgress": {"preMarketPrepDone": True}},
        "journalEntries": [{"id": "jrn_001", "date": "2026-12-18", "symbol": "EXAMPLEBANK",
                            "criteriaScore": "5/5", "entry": 500, "stopLoss": 495,
                            "result": "Profit", "pnl": 2000, "processFollowed": True}]}})
    assert r.status_code == 200 and r.json()["revision"] == rev + 1
    assert r.json()["trading_day"]["macro_context"]["overall_sentiment"] == "Bullish"
    again = TestClient(create_app()).get("/api/desk/state").json()
    assert again["journal_entries"][0]["id"] == "jrn_001"
    assert again["trading_day"]["routine_progress"]["pre_market_prep_done"] is True


def test_stale_revision_is_refused_and_nothing_changes(client):
    rev = client.get("/api/desk/state").json()["revision"]
    client.put("/api/desk/state", json={"revision": rev, "state": {"revengeCooldownActive": True}})
    r = client.put(
        "/api/desk/state", json={"revision": rev, "state": {"revengeCooldownActive": False}}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "stale_revision"
    assert client.get("/api/desk/state").json()["revenge_cooldown_active"] is True


def test_heatmap_sync_does_not_move_the_revision(client):
    rev = client.get("/api/desk/state").json()["revision"]
    client.post("/api/desk/workspace/heatmap",
                json={"as_of": "2026-12-18", "sectors": [{"sector": "IT", "status": "Strong"}]})
    assert client.get("/api/desk/state").json()["revision"] == rev


def test_unreadable_store_leaves_the_desk_unbound_and_the_file_alone(path):
    WorkspaceStore(path).put(LAYOUT_ID, {"v": 99, "state": {}}, None, True)
    assert TestClient(create_app()).get("/api/desk/state").status_code == 503
    assert WorkspaceStore(path).get(LAYOUT_ID)["data"] == {"v": 99, "state": {}}


def test_get_never_persists_hydrated_values(path):
    from tradex_application.desk.types import Attestations

    _seed(path, _rec(0, attest=Attestations(circuit_prone=False)))
    body = TestClient(create_app()).get("/api/desk/state").json()
    shown = body["candidates"][0]["record"]["candidate"]["is_circuit_prone"]
    assert shown is False  # the response carries the overlaid value
    stored, rev = DeskStateStore(path).load()
    assert stored.candidates[0].candidate.is_circuit_prone is None and rev == 1


def test_watchlist_cap_is_422_and_saves_nothing(path):
    _seed(path, *[_rec(i, "FINAL_WATCHLIST") for i in range(5)], _rec(5))
    r = TestClient(create_app()).put("/api/desk/state", json={"revision": 1, "state": {
        "candidates": [{"id": f"c{i}", "status": "FINAL_WATCHLIST"} for i in range(6)]}})
    assert r.status_code == 422 and "capped" in r.json()["error"]["message"]
    assert DeskStateStore(path).load()[1] == 1


def test_extended_mover_needs_chasing_confirmation_422(path):
    _seed(path, _rec(0, day_change_pct=12.0))
    r = TestClient(create_app()).put("/api/desk/state", json={"revision": 1, "state": {
        "candidates": [{"id": "c0", "status": "FINAL_WATCHLIST"}]}})
    assert r.status_code == 422 and "confirm" in r.json()["error"]["message"]


def test_active_trade_keeps_its_status_through_a_put(path):
    _seed(path, _rec(0, "ACTIVE_TRADE", order_id="o1"))
    r = TestClient(create_app()).put("/api/desk/state", json={"revision": 1, "state": {
        "candidates": [{"id": "c0", "status": "RAW"}]}})
    assert r.status_code == 200
    assert DeskStateStore(path).load()[0].candidates[0].status == "ACTIVE_TRADE"
