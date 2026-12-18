"""create_app binds the desk workspace state, so /desk/state answers."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402

_RISK = {
    "TRADEX_RISK_MAX_ORDER_VALUE": "500000",
    "TRADEX_RISK_MAX_POSITION_VALUE": "2000000",
    "TRADEX_RISK_MAX_ORDERS_PER_MINUTE": "30",
    "TRADEX_RISK_MAX_DAILY_LOSS": "50000",
    "TRADEX_RISK_MAX_DRAWDOWN_PCT": "10",
}


def test_desk_state_answers_and_keeps_a_synced_heatmap(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("TRADEX_DESK_DB", str(tmp_path / "desk.sqlite"))
    for key, value in _RISK.items():
        monkeypatch.setenv(key, value)
    client = TestClient(create_app())
    first = client.get("/api/desk/state")
    assert first.status_code == 200, first.text
    assert first.json()["sectors"] == []

    synced = client.post(
        "/api/desk/workspace/heatmap",
        json={"as_of": "2026-12-14", "sectors": [{"sector": "IT", "status": "Strong"}]},
    )
    assert synced.status_code == 200, synced.text
    assert [s["sector"] for s in client.get("/api/desk/state").json()["sectors"]] == ["IT"]


def test_desk_state_stays_unbound_without_a_risk_policy(monkeypatch) -> None:
    for key in _RISK:
        monkeypatch.delenv(key, raising=False)
    assert TestClient(create_app()).get("/api/desk/state").status_code == 503
