"""Task 13 (B): bounded bodies, subscriptions, queues, and auth state.

Limits asserted here (see task-13-report for measurements):

- request body: 4 MiB hard cap enforced before body parse (413);
- ``SeriesComputeRequest.bars``: at most 20,000 bars (the chart history
  endpoint's own ``limit le=20000`` and the indicator compute read cap);
- workspace blob: at most 1 MiB serialised, refused at the store (413);
- WS ``subscribe_bars``: at most 64 entries; ``subscribe`` instruments at
  most 500 (the gateway ``QuotesRequest`` precedent in the same codebase);
- barrier queue: bounded, never evicts (control-lane policy);
- expired sessions are evicted on lookup/create and never counted active;
- a fully drained rate-limit bucket is deleted.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

fastapi = pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tradex_interfaces.fastapi_app import create_app  # noqa: E402


@pytest.fixture(autouse=True)
def _hermetic_workspace_db(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADEX_WORKSPACE_DB", str(tmp_path / "workspace.sqlite"))


def _bar(i: int) -> dict:
    return {
        "time": 1788267000 + i * 60,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 1000.0,
    }


# ---------------------------------------------------------------------------
# Body size middleware -> 413 before parse
# ---------------------------------------------------------------------------


def test_oversized_body_is_413_before_parse() -> None:
    client = TestClient(create_app(session=None), raise_server_exceptions=False)
    payload = json.dumps({"bars": [_bar(0)], "params": {"pad": "x" * (4 * 1024 * 1024)}})
    resp = client.post(
        "/api/charts/transforms/heikin-ashi",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["error"]["code"] == "payload_too_large"


def test_oversized_chunked_body_is_413() -> None:
    """No Content-Length (chunked): the counting receive still bounds it."""
    client = TestClient(create_app(session=None), raise_server_exceptions=False)

    def chunks():
        yield b'{"bars": [{"time": 1}], "params": {"pad": "'
        yield b"x" * (4 * 1024 * 1024)
        yield b'"}}'

    resp = client.post(
        "/api/charts/transforms/heikin-ashi",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413, resp.text


# ---------------------------------------------------------------------------
# Series bars cap -> validation refused pre-compute
# ---------------------------------------------------------------------------


def test_transform_bars_beyond_cap_refused_pre_compute() -> None:
    client = TestClient(create_app(session=None))
    resp = client.post(
        "/api/charts/transforms/heikin-ashi",
        json={"bars": [_bar(i) for i in range(20_001)]},
    )
    assert resp.status_code == 422, resp.text


def test_profile_bars_beyond_cap_refused_pre_compute() -> None:
    client = TestClient(create_app(session=None))
    resp = client.post(
        "/api/charts/profiles/volume-profile",
        json={"bars": [_bar(i) for i in range(20_001)]},
    )
    assert resp.status_code == 422, resp.text


# ---------------------------------------------------------------------------
# Workspace blob cap at the store -> 413 at the route
# ---------------------------------------------------------------------------


def test_workspace_store_refuses_oversized_blob(tmp_path) -> None:
    from tradex_interfaces.workspace_store import WorkspaceStore

    store = WorkspaceStore(tmp_path / "ws.sqlite")
    try:
        with pytest.raises(ValueError):
            store.put("lay", {"big": "x" * (1024 * 1024 + 1)}, None, False)
    finally:
        store.close()


def test_workspace_route_oversized_blob_is_413() -> None:
    client = TestClient(create_app(session=None), raise_server_exceptions=False)
    resp = client.put(
        "/api/charts/workspace/lay",
        json={"data": {"big": "x" * (1024 * 1024 + 1)}},
    )
    assert resp.status_code == 413, resp.text


# ---------------------------------------------------------------------------
# WS subscription caps
# ---------------------------------------------------------------------------


def _ws_client() -> TestClient:
    from tradex_reactive.bus import ReactiveBus

    session = MagicMock()
    session.state = "READY"
    session.bus = ReactiveBus()
    session.mode = "paper"
    return TestClient(create_app(session=session), raise_server_exceptions=False)


def test_subscribe_bars_beyond_cap_refused() -> None:
    client = _ws_client()
    with client.websocket_connect("/ws/stream") as ws:
        ws.send_json(
            {
                "type": "subscribe_bars",
                "bars": [
                    {"instrument": f"NSE:SYM{i}", "interval": "1m"} for i in range(65)
                ],
            }
        )
        msg = ws.receive_json()
    assert msg["type"] == "error", msg
    assert "active" not in msg


def test_contract_caps_on_subscribe_messages() -> None:
    from pydantic import ValidationError
    from tradex_interfaces.contracts import (
        WSSubscribeBarsRequest,
        WSSubscribeRequest,
    )

    with pytest.raises(ValidationError):
        WSSubscribeBarsRequest.model_validate(
            {
                "type": "subscribe_bars",
                "bars": [{"instrument": "NSE:X", "interval": "1m"}] * 65,
            }
        )
    with pytest.raises(ValidationError):
        WSSubscribeRequest.model_validate(
            {"type": "subscribe", "instruments": ["NSE:X"] * 501}
        )


def test_indicator_subscribe_caps() -> None:
    """Indicator sub/unsub lists capped like subscribe_bars (64): each entry
    is one (instrument, interval, ids) subscription state + compute stream
    on this connection, so the same per-connection bound applies."""
    from pydantic import ValidationError
    from tradex_interfaces.contracts import (
        WSIndicatorSubRequest,
        WSIndicatorUnsubRequest,
    )

    item = {"instrument": "NSE:X", "interval": "1m", "ids": ["sma"]}
    with pytest.raises(ValidationError):
        WSIndicatorSubRequest.model_validate(
            {"type": "indicator-sub", "indicators": [item] * 65}
        )
    with pytest.raises(ValidationError):
        WSIndicatorUnsubRequest.model_validate(
            {"type": "indicator-unsub", "indicators": [item] * 65}
        )


def test_gateway_subscribe_message_cap() -> None:
    # Repointed (W4F T7): the gateway models are deleted; the core WS
    # subscribe contract (contracts.WSSubscribeRequest, cap 500) is the
    # same bound this test measured via tradex_gateway.models.
    from pydantic import ValidationError
    from tradex_interfaces.contracts import WSSubscribeRequest

    with pytest.raises(ValidationError):
        WSSubscribeRequest.model_validate(
            {"type": "subscribe", "instruments": ["NSE:X"] * 501}
        )


# ---------------------------------------------------------------------------
# Barrier queue bound (control-lane policy: never evict)
# ---------------------------------------------------------------------------


def test_barrier_enqueue_never_evicts_and_reports_overflow() -> None:
    from tradex_interfaces.queueing import BARRIER_QUEUE_MAX, _enqueue_barrier

    queue: asyncio.Queue = asyncio.Queue(maxsize=2)
    assert _enqueue_barrier(queue, {"type": "a"}) is True
    assert _enqueue_barrier(queue, {"type": "b"}) is True
    assert _enqueue_barrier(queue, {"type": "c"}) is False
    assert queue.qsize() == 2
    assert queue.get_nowait() == {"type": "a"}, "oldest barrier frame was evicted"
    assert 0 < BARRIER_QUEUE_MAX <= 1024


# ---------------------------------------------------------------------------
# Auth state eviction
# ---------------------------------------------------------------------------


def test_expired_session_not_counted_and_evicted_by_active_count() -> None:
    from tradex_interfaces.auth.session_store import InMemorySessionStore

    store = InMemorySessionStore()
    raw_id, record = store.create("operator")
    record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert store.active_count() == 0
    assert record.session_id_hash not in store._records


def test_expired_session_evicted_on_lookup() -> None:
    from tradex_interfaces.auth.session_store import InMemorySessionStore

    store = InMemorySessionStore()
    raw_id, record = store.create("operator")
    record.idle_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert store.lookup(raw_id) is None
    assert record.session_id_hash not in store._records


def test_expired_sessions_swept_on_create() -> None:
    from tradex_interfaces.auth.session_store import InMemorySessionStore

    store = InMemorySessionStore()
    _, stale = store.create("operator")
    stale.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    store.create("operator")
    assert stale.session_id_hash not in store._records
    assert store.active_count() == 1


def test_drained_rate_bucket_removed() -> None:
    from tradex_interfaces.auth.rate_limit import InMemoryRateLimiter

    limiter = InMemoryRateLimiter(max_requests=5, window_seconds=60)
    assert limiter.check("alice") is None
    # Age alice's only entry out of the window, then any later check sweeps it.
    limiter._buckets["alice"][0] = time.monotonic() - 3600
    assert limiter.check("bob") is None
    assert "alice" not in limiter._buckets
    assert "bob" in limiter._buckets


def test_unexpired_session_survives_sweeps() -> None:
    from tradex_interfaces.auth.session_store import InMemorySessionStore

    store = InMemorySessionStore()
    raw_id, _ = store.create("operator")
    store.create("operator")
    assert store.lookup(raw_id) is not None
    assert store.active_count() == 2
