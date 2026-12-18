"""POST /api/desk/candidates/{import,refresh} on a bare app with fake evidence sources."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
sys.path.insert(0, str(Path(__file__).parent))  # shared fakes live in test_desk_evidence

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from test_desk_evidence import LIMITS, fake_sources  # noqa: E402
from tradex_interfaces.desk_evidence import SOURCE_NAMES  # noqa: E402
from tradex_interfaces.desk_store import StoreBinding  # noqa: E402
from tradex_interfaces.routes import desk as desk_routes  # noqa: E402

FRI = date(2026, 12, 18)
IMPORT = "/api/desk/candidates/import"
REFRESH = "/api/desk/candidates/refresh"


def _client(evidence="default", **overrides) -> TestClient:
    app = FastAPI()
    if evidence == "default":
        evidence = fake_sources(**overrides)
    app.include_router(desk_routes.create_desk_router(
        binding=StoreBinding(LIMITS, store=None), evidence=evidence, today=lambda: FRI))
    return TestClient(app)


def _post(c, symbols, source="Top Gainers", **kw):
    return c.post(IMPORT, json={"symbols": symbols, "source": source, **kw})


def _rows(body):
    return {c["record"]["id"]: c for c in body["candidates"]}


def test_import_measures_and_stores_candidates():
    r = _post(_client(), ["RELIANCE", "tcs.ns", "NSE:INFY"])
    body = r.json()
    assert r.status_code == 200 and body["import_errors"] == {}
    rows = _rows(body)
    assert set(rows) == {"RELIANCE", "TCS", "INFY"}
    rec = rows["RELIANCE"]["record"]
    assert rec["source"] == "Top Gainers"
    assert rec["market"]["avg_daily_volume"] > 0
    assert rec["evidence"]["metrics"]["vwap"] > 0


def test_imported_candidate_is_rejected_until_circuit_prone_is_answered():
    body = _post(_client(), ["RELIANCE"]).json()
    row = body["candidates"][0]
    assert row["record"]["status"] == "REJECTED"
    assert ("Gate 3: Circuit status unverified (core directory did not say)"
            in row["gate_result"]["auto_reject_reasons"])
    assert body["no_trade_banner"] is False


def test_failed_news_is_stored_and_fails_gate_4():
    def boom(_):
        raise RuntimeError("down")

    body = _post(_client(news=boom), ["RELIANCE"]).json()
    assert body["import_errors"] == {"RELIANCE": ["news"]}
    assert body["candidates"][0]["gate_result"]["catalyst_passed"] is False


def _typo_gather(monkeypatch, bad=("NOTREAL",)):
    real = desk_routes.gather_inputs

    def gather(symbol, *a, **kw):
        inputs, failed = real(symbol, *a, **kw)
        # the shared index fetch still succeeds for an unknown symbol
        return inputs, ([n for n in SOURCE_NAMES if n != "nifty_bars"] if symbol in bad else failed)

    monkeypatch.setattr(desk_routes, "gather_inputs", gather)


def test_symbol_no_source_recognises_is_not_stored(monkeypatch):
    _typo_gather(monkeypatch)
    c = _client()
    rev = c.get("/api/desk/state").json()["revision"]
    body = _post(c, ["NOTREAL", "RELIANCE"], source="Manual").json()
    assert "nifty_bars" not in body["import_errors"]["NOTREAL"]
    assert list(_rows(body)) == ["RELIANCE"]
    assert body["revision"] == rev + 1


def test_import_of_only_unrecognised_symbols_stores_nothing_and_keeps_the_revision(monkeypatch):
    _typo_gather(monkeypatch, bad=("NOTREAL", "RELAINCE"))
    c = _client()
    rev = c.get("/api/desk/state").json()["revision"]
    r = _post(c, ["NOTREAL", "RELAINCE"], source="Manual")
    body = r.json()
    assert r.status_code == 200 and body["candidates"] == []
    assert set(body["import_errors"]) == {"NOTREAL", "RELAINCE"}
    assert body["revision"] == rev


def test_second_import_keeps_answers_status_and_plan():
    c = _client()
    first = _post(c, ["RELIANCE"]).json()
    put = c.put("/api/desk/state", json={"revision": first["revision"], "state": {"candidates": [
        {"id": "RELIANCE", "attest": {"circuitProne": False},
         "positionPlan": {"plannedStopLoss": 480.0}}]}})
    assert put.status_code == 200
    again = _post(c, ["RELIANCE", "TCS"], source="Volume Shockers").json()
    rel = _rows(again)["RELIANCE"]
    assert rel["record"]["attest"]["circuit_prone"] is False
    assert rel["record"]["source"] == "Top Gainers"
    assert rel["plan"]["planned_stop_loss"] == 480.0
    assert _rows(again)["TCS"]["record"]["source"] == "Volume Shockers"


def test_a_save_from_before_an_import_is_refused():
    c = _client()
    rev = c.get("/api/desk/state").json()["revision"]
    _post(c, ["RELIANCE"])
    r = c.put("/api/desk/state", json={"revision": rev, "state": {"candidates": []}})
    assert r.status_code == 409
    assert list(_rows(c.get("/api/desk/state").json())) == ["RELIANCE"]


def test_refresh_remeasures_without_moving_the_revision():
    c = _client()
    rev = _post(c, ["RELIANCE"]).json()["revision"]
    r = c.post(REFRESH, json={})
    assert r.status_code == 200 and r.json()["revision"] == rev
    assert list(_rows(r.json())) == ["RELIANCE"]


def test_refresh_keeps_the_planned_entry_of_a_watchlist_stock():
    # Seeded directly: the fake bars cannot clear all five gates, and the lock follows the
    # stored status, not what a PUT would have let through.
    binding = StoreBinding(LIMITS, store=None)
    app = FastAPI()
    app.include_router(desk_routes.create_desk_router(
        binding=binding, evidence=fake_sources(), today=lambda: FRI))
    c = TestClient(app)
    _post(c, ["RELIANCE", "TCS"])
    state, _ = binding.get()
    locked = tuple(
        replace(r, status="FINAL_WATCHLIST", candidate=replace(r.candidate, planned_entry=505.0))
        if r.id == "RELIANCE" else r
        for r in state.candidates
    )
    binding.set(replace(state, candidates=locked), bump=False)
    assert c.post(REFRESH, json={}).status_code == 200
    stored = {r.id: r for r in binding.get()[0].candidates}
    assert stored["RELIANCE"].status == "FINAL_WATCHLIST"
    assert stored["RELIANCE"].candidate.planned_entry == 505.0
    assert stored["TCS"].candidate.planned_entry == 500.0  # a RAW stock follows the price


def _block_gather(monkeypatch, symbol):
    """Hold gather_inputs for `symbol` until released; returns (started, release)."""
    started, release = threading.Event(), threading.Event()
    real = desk_routes.gather_inputs

    def gather(sym, *a, **kw):
        if sym == symbol:
            started.set()
            assert release.wait(10)
        return real(sym, *a, **kw)

    monkeypatch.setattr(desk_routes, "gather_inputs", gather)
    return started, release


def test_overlapping_imports_both_land_and_nothing_duplicates(monkeypatch):
    c = _client()
    started, release = _block_gather(monkeypatch, "RELIANCE")
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(_post, c, ["RELIANCE", "TCS"])
        assert started.wait(10)
        assert _post(c, ["TCS", "INFY"]).status_code == 200  # runs to completion meanwhile
        release.set()
        assert first.result(10).status_code == 200
    ids = [r["record"]["id"] for r in c.get("/api/desk/state").json()["candidates"]]
    assert sorted(ids) == ["INFY", "RELIANCE", "TCS"]


def test_a_plan_edit_saved_while_refreshing_is_not_overwritten(monkeypatch):
    c = _client()
    rev = _post(c, ["RELIANCE"]).json()["revision"]
    started, release = _block_gather(monkeypatch, "RELIANCE")
    with ThreadPoolExecutor(1) as pool:
        refresh = pool.submit(c.post, REFRESH, json={})
        assert started.wait(10)
        put = c.put("/api/desk/state", json={"revision": rev, "state": {"candidates": [
            {"id": "RELIANCE", "positionPlan": {"plannedStopLoss": 480.0}}]}})
        assert put.status_code == 200
        release.set()
        assert refresh.result(10).status_code == 200
    row = _rows(c.get("/api/desk/state").json())["RELIANCE"]
    assert row["plan"]["planned_stop_loss"] == 480.0


def test_more_than_thirty_symbols_is_refused():
    assert _post(_client(), [f"S{i}" for i in range(31)]).status_code == 422


def test_without_evidence_both_routes_answer_503():
    c = _client(evidence=None)
    assert _post(c, ["RELIANCE"]).status_code == 503
    assert c.post(REFRESH, json={}).status_code == 503


def test_assemble_value_error_is_that_symbols_failure(monkeypatch):
    def bad(inputs, limits):
        raise ValueError("sector is required")

    monkeypatch.setattr(desk_routes, "assemble_candidate", bad)
    r = _post(_client(), ["RELIANCE"])
    assert r.status_code == 200
    assert r.json()["candidates"] == [] and r.json()["import_errors"] == {"RELIANCE": ["assemble"]}
