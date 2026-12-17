"""W4A T5: research routes answer 202 + run id, results read back by run.

The plan body is PlanSpec-shaped; the submit receipt states the driver path
(``mode``: screened/backtested) and the plan's fill model. Execution is
asynchronous (worker thread through the W3A drivers), so reads poll the run
record until it settles — the assertions below only require a terminal
status, which holds with or without datalake bars present.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.routes.research import create_research_router  # noqa: E402


@pytest.fixture()
def client() -> TestClient:
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(create_research_router())
    return TestClient(app)


def _poll(client: TestClient, run_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/research/runs/{run_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} still running after {timeout}s")


def test_backtest_route_returns_run_id(client: TestClient) -> None:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": ["NSE:ZZTEST"],
            "strategy": {"id": "sma_cross", "params": {"fast": 2, "slow": 3}},
            "initial_capital": 100000,
        },
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["run_id"]
    assert body["mode"] == "backtested"
    assert body["fill_model"] == "simulated"
    assert body["spec_hash"]

    settled = _poll(client, body["run_id"])
    assert settled["mode"] == "backtested"
    assert settled["fill_model"] == "simulated"
    assert settled["status"] in ("completed", "failed")
    if settled["status"] == "failed":
        # No bars for the invented symbol: an honest failed run, with the
        # reason carried on the record rather than a 500 at submit time.
        assert settled["error"]["message"]

    preview = client.get(f"/api/research/runs/{body['run_id']}/preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["report_worthy"] is (settled["status"] == "completed")


def test_screened_route_returns_run_id_and_mode(client: TestClient) -> None:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": ["NSE:RELIANCE"],
            "scan": {"id": "momentum_scanner"},
            "strategy": {"id": "sma_cross"},
            "as_of": "2026-09-30T15:30:00",
            "window_days": 30,
        },
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["run_id"]
    assert body["mode"] == "screened"
    settled = _poll(client, body["run_id"])
    assert settled["mode"] == "screened"
    assert settled["status"] in ("completed", "failed")


def test_unknown_strategy_rejected_at_submit(client: TestClient) -> None:
    resp = client.post(
        "/api/research/runs",
        json={"universe": ["NSE:TCS"], "strategy": {"id": "nope_strategy"}},
    )
    assert resp.status_code == 422, resp.text


def test_unknown_scanner_rejected_at_submit(client: TestClient) -> None:
    resp = client.post(
        "/api/research/runs",
        json={
            "universe": ["NSE:TCS"],
            "scan": {"id": "nope_scanner"},
            "strategy": {"id": "sma_cross"},
            "as_of": "2026-09-30T15:30:00",
        },
    )
    assert resp.status_code == 422, resp.text


def test_run_not_found(client: TestClient) -> None:
    assert client.get("/api/research/runs/nope").status_code == 404
    assert client.get("/api/research/runs/nope/preview").status_code == 404


def _submit_hash(client: TestClient, body: dict[str, Any]) -> str:
    resp = client.post("/api/research/runs", json=body)
    assert resp.status_code == 202, resp.text
    return resp.json()["spec_hash"]


def test_spec_hash_covers_strategy_params_and_normalises_defaults(client: TestClient) -> None:
    def body(strategy: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "universe": ["NSE:ZZHASH"],
            "strategy": {"id": strategy, "params": params},
            "initial_capital": 100000,
            "from": 1767225600,
            "to": 1769904000,
        }

    omitted = _submit_hash(client, body("sma_cross", {}))
    reordered = _submit_hash(client, body("sma_cross", {"slow": 20, "fast": 5}))
    assert omitted == reordered
    assert _submit_hash(
        client, body("sma_cross", {"fast": 6, "slow": 20})
    ) != omitted
    assert _submit_hash(
        client, body("bracket_breakout", {"lookback": 5})
    ) != _submit_hash(client, body("bracket_breakout", {"lookback": 6}))


def test_spec_hash_includes_square_off_time(client: TestClient) -> None:
    def body(params: dict[str, Any]) -> dict[str, Any]:
        return {
            "universe": ["NSE:ZZHASH"],
            "strategy": {"id": "sma_cross", "params": params},
            "initial_capital": 100000,
            "interval": "5m",
            "from": 1767225600,
            "to": 1769904000,
        }

    early = _submit_hash(client, body({"square_off_time": "14:00"}))
    late = _submit_hash(client, body({"square_off_time": "15:00"}))
    none = _submit_hash(client, body({}))
    assert len({early, late, none}) == 3
