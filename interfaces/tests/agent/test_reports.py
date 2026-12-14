"""Reports quote stored run rows; no model is involved in producing one."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_interfaces.agent.reports import render_report
from tradex_interfaces.agent.store import AgentStore
from tradex_interfaces.routes.agent import router


@pytest.fixture
def app(tmp_path) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.api_key = None
    app.state.session_store = None
    app.state.agent_store = AgentStore(tmp_path / "agent.db")
    return app


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


def _sid(client: TestClient) -> str:
    return client.post("/api/agent/sessions", json={"title": "t"}).json()["session_id"]


def _seed_run(app: FastAPI, session_id: str, metrics: dict) -> str:
    return app.state.agent_store.save_run(
        session_id,
        None,
        {
            "strategy": "sma_cross",
            "symbol": "RELIANCE",
            "interval": "1D",
            "start": "2026-10-01",
            "end": "2026-10-31",
        },
        {
            "metrics": metrics,
            "equity_curve": [100000.0, 101000.0],
            "drawdown_episodes": [],
            "trades": [],
            "as_of": "2026-10-31T15:29:00",
            "source": "backtest",
        },
    )


def test_a_report_quotes_the_stored_metrics_not_a_model_paragraph(
    client, app, monkeypatch
) -> None:
    # The route is the only place a model could be reached from here; a report
    # that touched it would be a second, unverifiable account of the same rows.
    monkeypatch.setattr(
        "tradex_interfaces.routes.agent.get_chat_model",
        lambda *a, **k: pytest.fail("a report must not call a model"),
    )
    run_id = _seed_run(
        app, _sid(client), {"sharpe": 1.23, "num_trades": 4, "num_round_trips": 2}
    )
    body = client.post(
        "/api/agent/reports",
        json={"session_id": _sid(client), "title": "r", "run_ids": [run_id]},
    ).json()
    assert "1.23" in body["markdown"]
    assert "| Round trips | 2 |" in body["markdown"]
    assert "| Fills | 4 |" in body["markdown"]


def test_a_report_is_persisted_and_listable(client, app) -> None:
    sid = _sid(client)
    run_id = _seed_run(app, sid, {"sharpe": 0.5, "num_trades": 4, "num_round_trips": 2})
    created = client.post(
        "/api/agent/reports",
        json={"session_id": sid, "title": "October", "run_ids": [run_id]},
    ).json()

    listed = client.get(f"/api/agent/reports?session_id={sid}").json()
    assert [r["report_id"] for r in listed] == [created["report_id"]]
    assert listed[0]["title"] == "October"
    assert listed[0]["run_ids"] == [run_id]
    assert listed[0]["markdown"] == created["markdown"]
    assert app.state.agent_store.get_report(created["report_id"])["markdown"] == created["markdown"]


def test_an_unknown_run_is_refused_rather_than_dropped(client, app) -> None:
    sid = _sid(client)
    known = _seed_run(app, sid, {"sharpe": 1.0})
    r = client.post(
        "/api/agent/reports",
        json={"session_id": sid, "title": "r", "run_ids": [known, "nope"]},
    )
    assert r.status_code == 404
    assert "nope" in r.json()["detail"]
    assert client.get("/api/agent/reports").json() == []


def test_a_report_with_no_runs_is_a_client_error(client, app) -> None:
    sid = _sid(client)
    assert (
        client.post("/api/agent/reports", json={"session_id": sid, "run_ids": []}).status_code
        == 422
    )
    assert (
        client.post("/api/agent/reports", json={"session_id": "nope", "run_ids": ["x"]}).status_code
        == 404
    )


def test_an_ambiguous_pairing_is_printed_as_unknown_not_guessed(app, client) -> None:
    run_id = _seed_run(app, _sid(client), {"num_trades": 55, "num_round_trips": None})
    run = app.state.agent_store.get_run(run_id)
    markdown = render_report([run], title="t")
    assert "| Round trips | — |" in markdown
    assert "| Fills | 55 |" in markdown
    assert "unknown" in markdown
    assert "not a round-trip count" in markdown


def test_the_render_is_deterministic(app, client) -> None:
    run_id = _seed_run(app, _sid(client), {"sharpe": 0.1, "num_trades": 2, "num_round_trips": 1})
    run = app.state.agent_store.get_run(run_id)
    assert render_report([run], title="t") == render_report([run], title="t")


def test_an_empty_report_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one run"):
        render_report([])
