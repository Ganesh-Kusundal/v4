"""Research run records stay fresh, then summarize (audit S10).

``create_research_router`` kept every completed run's full ``result`` —
including ``equity_curve``/``benchmark_curve`` at one point per candle — in a
process-local dict that nothing bounded: a lab session accumulates runs until
the process dies, each holding tens of thousands of curve points.

The contracts pinned here (the ``runs`` dict is closure-local, so all go
through the HTTP surface with the drivers stubbed to finish instantly):

* a completed run inside the retention window keeps its full result — the
  per-point series the run-detail charts and the Compare overlays read, plus
  every summary field — so recent runs never lose their charts;
* each completion past the window summarizes the oldest retained record in
  place: the per-point series goes, the metrics and driver facts and the one
  number the UI read off the curve (``final_equity``) stay;
* the dict is capped with oldest-first eviction: once the cap is crossed the
  oldest records go, the newest stay readable.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.routes import research as research_module  # noqa: E402
from tradex_interfaces.routes.research import _RUNS_CAP, create_research_router  # noqa: E402

_RUNS = _RUNS_CAP
_POINTS = 20_000


def _stub_backtested_result(points: int = _POINTS) -> dict[str, Any]:
    """The wire shape ``_execute_backtested`` produces (report=True), with the
    equity curve at one point per candle — the part S10 stops storing once a
    run ages out of the retention window."""
    return {
        "metrics": {
            "total_return": 0.12,
            "sharpe": 1.4,
            "max_drawdown": -0.08,
            "num_trades": 3,
            "num_rejected": 0,
            "num_unfilled": 0,
            "total_fees": 12.5,
            "net_profit": 123.0,
        },
        "equity_curve": [
            {"time": 1767225600 + i, "value": 100_000.0 + i} for i in range(points)
        ],
        "benchmark_curve": [
            {"time": 1767225600 + i, "value": 100_000.0} for i in range(points)
        ],
        "trades": [{"time": 1767225600, "side": "BUY", "price": "100", "reason": "sma_cross_up"}],
        "round_trips": [],
        "drawdown_episodes": {"available": True, "items": []},
        "calendar_summary": {"best_year": None, "best_month": None, "worst_month": None},
        "source": "datalake",
        "bars_used": points,
        "fill_model": "simulated",
        "square_off_applied": False,
    }


@pytest.fixture()
def client(monkeypatch) -> TestClient:
    from fastapi import FastAPI

    monkeypatch.setattr(
        research_module, "_execute_backtested", lambda spec: _stub_backtested_result()
    )
    app = FastAPI()
    app.include_router(create_research_router())
    return TestClient(app)


def _poll(client: TestClient, run_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/api/research/runs/{run_id}")
        if resp.status_code == 404:
            # Evicted by the cap while still settling: a terminal answer.
            return {"status": "evicted"}
        body = resp.json()
        if body["status"] != "running":
            return body
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} still running after {timeout}s")


def _submit(client: TestClient) -> str:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": ["NSE:ZZTEST"],
            "strategy": {"id": "sma_cross", "params": {"fast": 2, "slow": 3}},
            "initial_capital": 100_000,
        },
    )
    assert resp.status_code == 202, resp.text
    return resp.json()["run_id"]


def test_retained_run_keeps_its_curves_and_summary(client: TestClient) -> None:
    run_id = _submit(client)
    record = _poll(client, run_id)
    assert record["status"] == "completed", record.get("error")

    result = record["result"]
    assert isinstance(result, dict)
    # Inside the retention window the record is the full driver payload: the
    # per-point series the run-detail charts and Compare overlays read is
    # still stored, one point per candle.
    assert len(result["equity_curve"]) == _POINTS
    assert len(result["benchmark_curve"]) == _POINTS
    # ...along with everything else the payload carried.
    assert result["metrics"]["net_profit"] == 123.0
    assert result["trades"] and result["trades"][0]["side"] == "BUY"
    assert result["source"] == "datalake"
    assert result["bars_used"] == _POINTS
    assert record["finished_at"] is not None
    assert record["report_worthy"] is True


def test_preview_serves_the_retained_curve(client: TestClient) -> None:
    run_id = _submit(client)
    record = _poll(client, run_id)
    assert record["status"] == "completed"

    preview = client.get(f"/api/research/runs/{run_id}/preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["metrics"]["net_profit"] == 123.0
    assert len(body["equity_curve"]) == _POINTS  # the curve is still stored
    assert body["report_worthy"] is True


def test_curves_are_summarized_only_past_the_retention_window(
    client: TestClient, monkeypatch
) -> None:
    # The window is a module constant, so the test drives the overflow with a
    # handful of stub completions instead of the production 50.
    monkeypatch.setattr(research_module, "_COMPLETED_CURVE_RETENTION", 2)
    # One run settles before the next is submitted: completion order — the
    # order the window trims in — is then submission order, deterministically.
    run_ids = []
    for _ in range(5):
        run_id = _submit(client)
        run_ids.append(run_id)
        assert _poll(client, run_id)["status"] == "completed"
    # Re-read the store once every completion has settled: a snapshot taken
    # when an elder settled predates the completions that go on to summarize
    # it.
    records = [client.get(f"/api/research/runs/{rid}").json() for rid in run_ids]

    # The most recent completions keep their per-point series...
    for record in records[-2:]:
        result = record["result"]
        assert len(result["equity_curve"]) == _POINTS
        assert len(result["benchmark_curve"]) == _POINTS
    # ...the older ones were summarized in place: the series goes, the final
    # mark and the rest of the summary stay.
    for record in records[:-2]:
        result = record["result"]
        assert "equity_curve" not in result
        assert "benchmark_curve" not in result
        assert result["final_equity"] == pytest.approx(119_999.0)
        assert result["metrics"]["net_profit"] == 123.0
        assert result["trades"] and result["trades"][0]["side"] == "BUY"

    # The read-back surfaces follow the record: a summarized elder's preview
    # is honest about no longer holding a curve, a retained one still draws.
    elder = client.get(f"/api/research/runs/{records[0]['run_id']}/preview").json()
    assert elder["metrics"]["net_profit"] == 123.0
    assert elder["equity_curve"] == []
    fresh = client.get(f"/api/research/runs/{records[-1]['run_id']}/preview").json()
    assert len(fresh["equity_curve"]) == _POINTS


def test_runs_dict_is_capped(client: TestClient) -> None:
    run_ids = [_submit(client) for _ in range(_RUNS + 10)]
    settled = [_poll(client, rid)["status"] for rid in run_ids]
    # oldest-first eviction: the first-submitted runs are gone, the rest
    # completed — the store never grew past the cap
    assert settled.count("evicted") == 10
    assert settled.count("completed") == _RUNS

    listed = client.get("/api/research/runs?limit=1000").json()
    assert len(listed) <= _RUNS

    assert client.get(f"/api/research/runs/{run_ids[0]}").status_code == 404
    assert client.get(f"/api/research/runs/{run_ids[-1]}").status_code == 200
