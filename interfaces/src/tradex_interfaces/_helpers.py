"""Helpers shared between ``fastapi_app`` and the route modules.

Lives here (not in ``fastapi_app``) so route modules can import these
without triggering a circular import. ``start_fastapi_server`` still
imports them from ``fastapi_app`` (re-export) for back-compat.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from tradex_domain.constants import (
    LIVE_ORDERS_ENABLED_KEY,
    READY_STATE,
    WS_FEED_STATUS_READY_KEY,
    WS_FEED_STATUS_STATE_KEY,
    WS_MESSAGE_TYPE_KEY,
)

from tradex_interfaces.models import HealthResponse, PositionResponse


def serialize_position(pos: Any) -> PositionResponse:
    """Serialize a Position domain object to a PositionResponse."""
    return PositionResponse(
        instrument=str(pos.instrument.instrument_id),
        quantity=str(pos.quantity.value),
        avg_price=str(pos.avg_price.value),
        realized_pnl=str(pos.realized_pnl.amount),
        unrealized_pnl=str(pos.unrealized_pnl.amount),
        total_pnl=str(pos.total_pnl.amount),
        is_long=pos.is_long,
        is_short=pos.is_short,
        mark_price=(str(pos.mark_price.value) if pos.mark_price is not None else None),
        marked_at=(pos.marked_at.isoformat() if pos.marked_at is not None else None),
        mark_source=pos.mark_source,
        mark_stale=(pos.mark_price is None or pos.marked_at is None),
    )


def engine_order_gate(session: Any | None) -> tuple[bool, str | None] | None:
    """Ask the session's engine whether orders are allowed right now (W1A T4).

    Returns ``(allowed, reason)``; ``None`` only when there is no session at
    all (nothing to gate). A session whose engine has no ``orders_allowed()``
    gate is a denial (``order_gate_unavailable``), as is a gate that raises:
    a missing gate must never read as a pass.
    """
    if session is None:
        return None
    engine = getattr(session, "engine", None)
    if engine is None and callable(getattr(session, "orders_allowed", None)):
        engine = session
    method = getattr(engine, "orders_allowed", None) if engine is not None else None
    if not callable(method):
        return (False, "order_gate_unavailable")
    try:
        result = method()
    except Exception:  # noqa: BLE001 — a gate that cannot answer denies
        return (False, "orders_allowed_unavailable")
    if isinstance(result, bool):
        return (result, None if result else "orders_not_allowed")
    if isinstance(result, dict):
        allowed = result.get("allowed")
        reason = result.get("reason")
    else:
        allowed = getattr(result, "allowed", None)
        reason = getattr(result, "reason", None)
    if allowed is None:
        return (False, "orders_allowed_unavailable")
    return (bool(allowed), None if allowed else (str(reason) if reason else "orders_not_allowed"))


def _feed_supervisor(session: Any) -> Any | None:
    values = getattr(session, "__dict__", {})
    if "_feed_supervisor" in values:
        return values["_feed_supervisor"]
    return values.get("feed_supervisor")


def _data_feed_supervisor(session: Any) -> Any | None:
    """The data broker's feed when paper has one, else the order gate's."""
    if getattr(session, "__dict__", {}).get("_data_broker") is not None:
        supervisor = getattr(getattr(session, "market_feed", None), "supervisor", None)
        if supervisor is not None:
            return supervisor
    return _feed_supervisor(session)


def readiness(session: Any | None) -> HealthResponse:
    """Readiness facts reported by /health/ready.

    ``None`` session (no session bound) counts as ready, mirroring the
    pre-existing no-session behaviour of the route.
    """
    if session is None:
        return HealthResponse(status="ok", check="ready")
    supervisor = _data_feed_supervisor(session)
    feed_state = str(supervisor.state) if supervisor is not None else None
    feed_ready = bool(supervisor.ready) if supervisor is not None else None
    return HealthResponse(
        status="ok",
        check="ready",
        session_state=str(session.state),
        feed_state=feed_state,
        feed_ready=feed_ready,
    )


def is_ready(session: Any | None) -> bool:
    """True when the session (if any) and its data feed are ready — the /health/ready gate."""
    if session is None:
        return True
    if str(getattr(session, "state", None)) != READY_STATE:
        return False
    supervisor = _data_feed_supervisor(session)
    return supervisor is None or bool(supervisor.ready)


def can_bind(session: Any | None) -> bool:
    """True when the server may start: session READY and order gate open.

    Ignores a separate data feed, so a silent one cannot cause a restart loop.
    """
    if session is None:
        return True
    if str(getattr(session, "state", None)) != READY_STATE:
        return False
    gate = _feed_supervisor(session)
    return gate is None or bool(gate.ready)


def feed_status_payload(session: Any | None) -> dict[str, Any]:
    """Build the ``feed_status`` WS message for a session.

    Single source of truth for the frame pushed by ``/ws/stream``: ``ready``
    and the other feed fields describe the data feed (as ``/health/ready``
    does), and ``live_orders_enabled`` is what the UI must use to enable live
    order controls; it follows the order gate. A session with no feed
    supervisor (paper/backtest) reports ``ready=None`` and leaves live controls
    enabled: "no supervisor means no gate". When the engine exposes
    ``orders_allowed()`` (W1A), its answer is ANDed in either way and a denial
    — or a gate that raises — disables the controls (fail closed, T11).
    """
    supervisor = _data_feed_supervisor(session)
    order_supervisor = _feed_supervisor(session)
    orders_ready = order_supervisor is None or bool(getattr(order_supervisor, "ready", False))
    gate = engine_order_gate(session)
    engine_ok = True if gate is None else gate[0]
    depth = getattr(getattr(session, "market_feed", None), "depth_enabled", None)
    depth_active = depth if isinstance(depth, bool) else None
    if supervisor is None:
        return {
            WS_MESSAGE_TYPE_KEY: "feed_status",
            WS_FEED_STATUS_STATE_KEY: None,
            WS_FEED_STATUS_READY_KEY: None,
            "generation": None,
            "last_event_at": None,
            "age_seconds": None,
            LIVE_ORDERS_ENABLED_KEY: engine_ok,
            "depth_active": depth_active,
        }
    last_event_at = getattr(supervisor, "last_event_at", None)
    age: float | None = None
    if isinstance(last_event_at, datetime):
        stamp = last_event_at if last_event_at.tzinfo else last_event_at.replace(tzinfo=UTC)
        age = max(0.0, (datetime.now(UTC) - stamp).total_seconds())
    ready = bool(getattr(supervisor, "ready", False))
    return {
        WS_MESSAGE_TYPE_KEY: "feed_status",
        WS_FEED_STATUS_STATE_KEY: str(getattr(supervisor, "state", "")) or None,
        WS_FEED_STATUS_READY_KEY: ready,
        "generation": int(getattr(supervisor, "generation", 0) or 0),
        "last_event_at": (
            last_event_at.isoformat()
            if isinstance(last_event_at, datetime)
            else None
        ),
        "age_seconds": age,
        LIVE_ORDERS_ENABLED_KEY: orders_ready and engine_ok,
        "depth_active": depth_active,
    }


__all__ = [
    "can_bind",
    "engine_order_gate",
    "feed_status_payload",
    "is_ready",
    "readiness",
    "serialize_position",
]
