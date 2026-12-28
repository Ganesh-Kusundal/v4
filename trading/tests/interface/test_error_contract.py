"""G13 — Typed-error contract tests.

Every HTTPException and RequestValidationError must return the envelope
``{"error": {"code": <stable_string>, "message": <human text>}}``.
Success paths must remain unchanged.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces._helpers import is_ready, readiness  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


def _client():
    return TestClient(create_app(session=None))


# ---------------------------------------------------------------------------
# Envelope shape per mapped status code
# ---------------------------------------------------------------------------


class TestErrorEnvelope:
    """Each mapped status returns the correct code in the envelope."""

    def test_404_not_found(self):
        r = _client().get("/api/orders/nonexistent-id")
        assert r.status_code == 404
        body = r.json()
        assert body["error"]["code"] == "not_found"
        assert isinstance(body["error"]["message"], str)

    def test_503_no_session_place(self):
        r = _client().post(
            "/api/orders",
            json={"instrument_id": "NSE:RELIANCE", "side": "BUY", "quantity": 1},
            headers={"Idempotency-Key": "no-session-place"},
        )
        assert r.status_code == 503
        body = r.json()
        assert body["error"]["code"] == "no_session"
        assert isinstance(body["error"]["message"], str)

    def test_400_bad_request_modify(self):
        r = _client().put(
            "/api/orders/abc123",
            json={"quantity": 10},
            headers={"Idempotency-Key": "no-session-modify"},
        )
        assert r.status_code == 400
        body = r.json()
        assert body["error"]["code"] == "validation_error"
        assert isinstance(body["error"]["message"], str)

    def test_422_missing_idempotency_key_place(self):
        """A mutation without Idempotency-Key is rejected before any engine call."""
        r = _client().post("/api/orders", json={"symbol": "RELIANCE"})
        assert r.status_code == 422
        body = r.json()
        assert body["error"]["code"] == "validation_error"

    def test_422_validation(self):
        """POST /orders with missing required fields triggers validation error."""
        r = _client().post("/api/orders", json={})
        # Could be 503 (no session) or 422 depending on route order;
        # an empty analytics body reliably returns 422.
        r = _client().post("/api/analytics/indicators/compute", json={})
        assert r.status_code == 422
        body = r.json()
        assert body["error"]["code"] == "validation_error"
        assert isinstance(body["error"]["message"], str)

    def test_502_upstream_unavailable(self):
        """GET /quotes with no session returns 404, not 502 — but we can test
        that the code mapping exists by checking a known 502 path doesn't leak
        `detail`. Since most 502s require an active session + upstream failure,
        we verify the envelope structure is consistent across all errors."""
        # History needs no trading session since 7fd3c54c, only a history
        # service; with none wired it answers 503 like the other market routes.
        r = _client().get("/api/market/history/NSE:RELIANCE")
        assert r.status_code == 503
        body = r.json()
        assert body["error"]["code"] == "no_session"
        assert "error" in body
        assert "code" in body["error"]
        assert "message" in body["error"]
        # Must NOT have legacy 'detail' key
        assert "detail" not in body

    def test_envelope_has_no_detail_key(self):
        """Legacy FastAPI default is {"detail": ...}; G13 replaces it."""
        r = _client().get("/api/orders/nonexistent-id")
        body = r.json()
        assert "detail" not in body
        assert "error" in body


# ---------------------------------------------------------------------------
# Feed-aware readiness
# ---------------------------------------------------------------------------


def test_ready_reports_feed_state() -> None:
    from unittest.mock import MagicMock

    from tradex_runtime.feed_supervisor import FeedSupervisor
    from tradex_runtime.session_impl import SessionState

    session = MagicMock()
    session.state = SessionState.READY
    session.feed_supervisor = FeedSupervisor()
    session.feed_supervisor.connected()
    session.feed_supervisor.recovery_started()

    response = readiness(session)

    assert response.feed_state == "resynchronizing"
    assert response.feed_ready is False


def test_ready_without_feed_supervisor_keeps_legacy_shape() -> None:
    from unittest.mock import MagicMock

    from tradex_runtime.session_impl import SessionState

    session = MagicMock()
    session.state = SessionState.READY
    session.feed_supervisor = None

    response = readiness(session)

    assert response.feed_state is None
    assert response.feed_ready is None


def test_is_ready_requires_ready_feed_for_live_session() -> None:
    from unittest.mock import MagicMock

    from tradex_runtime.feed_supervisor import FeedSupervisor
    from tradex_runtime.session_impl import SessionState

    session = MagicMock()
    session.state = SessionState.READY
    session.feed_supervisor = FeedSupervisor()
    session.feed_supervisor.connected()
    session.feed_supervisor.recovery_started()

    assert is_ready(session) is False


# ---------------------------------------------------------------------------
# Success paths unchanged
# ---------------------------------------------------------------------------


class TestSuccessPathsUnchanged:
    """GET endpoints and success responses keep their original shapes."""

    def test_health(self):
        r = _client().get("/health/live")
        assert r.status_code == 200
        assert r.json() == {"status": "ok", "check": "live"}

    def test_positions_empty(self):
        r = _client().get("/api/portfolio")
        assert r.status_code == 200
        assert r.json() == {"account": None, "positions": [], "mode": None}

    def test_orders_list_empty(self):
        r = _client().get("/api/orders")
        assert r.status_code == 200
        assert r.json() == []

    def test_search_empty(self):
        r = _client().get("/api/market/instruments?q=RELIANCE")
        assert r.status_code == 200
        assert r.json() == []
