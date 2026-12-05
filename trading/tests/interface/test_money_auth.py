"""Money-mutating routes must require a valid credential — Task 1 (remediation).

When an API key is configured on the app:

  - POST /orders with no X-API-Key is refused (401/403), never reaches the
    handler;
  - POST /orders with a wrong X-API-Key is refused;
  - anonymous PUT /api/charts/workspace/{id} is refused;
  - anonymous POST /api/charts/backtest (and /scanner/run) is refused;
  - POST /api/agent/sessions via a session cookie without a CSRF token is
    refused;
  - a valid X-API-Key passes the auth gate (business logic may still answer
    422/500 — what matters is it is NOT an auth refusal).

Construction mirrors ``test_csrf_enforcement.py``: a MagicMock session on
``create_app(session=..., api_key=...)``.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402
from tradex_reactive.bus import ReactiveBus  # noqa: E402

_ORDER_BODY = {
    "instrument_id": "NSE:RELIANCE",
    "side": "BUY",
    "quantity": 1,
    "order_type": "MARKET",
}


@pytest.fixture(autouse=True)
def _hermetic_dbs(monkeypatch, tmp_path):
    """Keep workspace/agent sqlite state inside tmp_path, never the real runtime dir."""
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))
    monkeypatch.setenv("TRADEX_AGENT_DB", str(tmp_path / "agent_sessions.db"))


def _make_app(api_key: str | None = "test-key") -> object:
    bus = ReactiveBus()
    session = MagicMock()
    session.state = "READY"
    session.bus = bus
    session.mode = "paper"
    session.engine = MagicMock()
    session.engine.all_orders.return_value = []
    return create_app(session=session, api_key=api_key)


def _client(api_key: str | None = "test-key") -> TestClient:
    return TestClient(_make_app(api_key))


# ---------------------------------------------------------------------------
# POST /orders — no key / wrong key refused, valid key passes the auth gate
# ---------------------------------------------------------------------------


def test_post_orders_no_api_key_refused_when_key_configured() -> None:
    r = _client().post(
        "/orders", json=_ORDER_BODY, headers={"Idempotency-Key": "k-anon"}
    )
    assert r.status_code in (401, 403)


def test_post_orders_wrong_api_key_refused() -> None:
    r = _client().post(
        "/orders",
        json=_ORDER_BODY,
        headers={"X-API-Key": "wrong-key", "Idempotency-Key": "k-wrong"},
    )
    assert r.status_code in (401, 403)


def test_post_orders_valid_api_key_not_refused() -> None:
    r = _client().post(
        "/orders",
        json=_ORDER_BODY,
        headers={"X-API-Key": "test-key", "Idempotency-Key": "k-valid"},
    )
    # Business logic against a mock engine may answer anything else; an auth
    # refusal is the only unacceptable outcome.
    assert r.status_code not in (401, 403)


# ---------------------------------------------------------------------------
# PUT /api/charts/workspace/{id} — anonymous refused, valid key writes
# ---------------------------------------------------------------------------


def test_put_workspace_no_api_key_refused_when_key_configured() -> None:
    r = _client().put("/api/charts/workspace/lay-anon", json={"data": {"v": 1}})
    assert r.status_code in (401, 403)


def test_put_workspace_wrong_api_key_refused() -> None:
    r = _client().put(
        "/api/charts/workspace/lay-wrong",
        json={"data": {"v": 1}},
        headers={"X-API-Key": "wrong-key"},
    )
    assert r.status_code in (401, 403)


def test_put_workspace_valid_api_key_succeeds() -> None:
    r = _client().put(
        "/api/charts/workspace/lay-valid",
        json={"data": {"v": 1}},
        headers={"X-API-Key": "test-key"},
    )
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# Chart compute writes — anonymous refused before the handler runs
# ---------------------------------------------------------------------------


def test_post_chart_backtest_no_api_key_refused() -> None:
    # Unknown strategy would 422 inside the handler; the auth gate must fire
    # first, so an anonymous caller sees 401/403, never 422.
    r = _client().post(
        "/api/charts/backtest",
        json={"symbol": "RELIANCE", "strategy": "__nope__"},
    )
    assert r.status_code in (401, 403)


def test_post_chart_scanner_run_no_api_key_refused() -> None:
    r = _client().post("/api/charts/scanner/run", json={"id": "__nope__"})
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------------------
# POST /api/agent/sessions — session caller without CSRF refused
# ---------------------------------------------------------------------------


def _session_client() -> tuple[TestClient, str]:
    client = _client()
    r = client.post("/auth/login", json={"password": "test-key"})
    assert r.status_code == 200
    return client, r.json()["csrf_token"]


def test_post_agent_session_without_csrf_refused() -> None:
    client, _csrf = _session_client()
    r = client.post("/api/agent/sessions", json={})
    assert r.status_code == 403


def test_post_agent_session_with_csrf_not_refused() -> None:
    client, csrf = _session_client()
    r = client.post(
        "/api/agent/sessions", json={}, headers={"X-CSRF-Token": csrf}
    )
    assert r.status_code == 201
