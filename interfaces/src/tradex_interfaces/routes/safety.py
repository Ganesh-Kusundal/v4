"""``/safety`` — kill-switch and live-order arming commands (W1E T10, R5).

Thin HTTP shell over the engine commands W1A T8 owns
(``trip``/``reset``/``arm_live``/``disarm_live``, each of which writes its
journal event; until W1A lands, ``trip`` falls back to the pre-existing
``trip_kill_switch`` and the other commands answer 503 rather than pretending
to have happened). INT registers this router in ``fastapi_app.py``.

Reset and arm stay two separate explicit steps: resetting the kill switch
never arms live orders.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from tradex_domain.constants import NO_SESSION_BOUND

from tradex_interfaces._helpers import engine_order_gate
from tradex_interfaces.auth import require_auth, require_csrf_if_session
from tradex_interfaces.routes.deps import get_session

log = logging.getLogger(__name__)

router = APIRouter(prefix="/safety", tags=["safety"])


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["trip", "reset"]
    reason: str = ""


class LiveOrdersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["arm", "disarm"]


def _engine(session: Any) -> Any | None:
    return getattr(session, "engine", None)


def _kill_switch_active(engine: Any) -> bool | None:
    for attr in ("kill_switch", "kill_switch_active"):
        value = getattr(engine, attr, None)
        if value is not None:
            return bool(value() if callable(value) else value)
    switch = getattr(engine, "_kill_switch", None)
    if switch is not None:
        if callable(getattr(switch, "is_set", None)):
            return bool(switch.is_set())
        active = getattr(switch, "active", None)
        if active is not None:
            return bool(active)
    return None


def _kill_switch_reason(engine: Any) -> str | None:
    reason = getattr(engine, "kill_switch_reason", None)
    if reason is None:
        switch = getattr(engine, "_kill_switch", None)
        reason = getattr(switch, "reason", None) if switch is not None else None
    return str(reason) if reason else None


def _live_orders_armed(engine: Any) -> bool | None:
    # ``_live_armed`` is W1A's current private state (engine.py); read it only
    # as a fallback until/unless a public accessor lands.
    for attr in ("live_orders_armed", "live_armed", "_live_armed"):
        value = getattr(engine, attr, None)
        if value is not None:
            return bool(value() if callable(value) else value)
    return None


def _status_payload(session: Any) -> dict[str, Any]:
    engine = _engine(session)
    if engine is None:
        return {
            "kill_switch_active": None,
            "kill_switch_reason": None,
            "live_orders_armed": None,
            "orders_allowed": None,
            "orders_allowed_reason": None,
        }
    gate = engine_order_gate(session)
    return {
        "kill_switch_active": _kill_switch_active(engine),
        "kill_switch_reason": _kill_switch_reason(engine),
        "live_orders_armed": _live_orders_armed(engine),
        "orders_allowed": gate[0] if gate is not None else None,
        "orders_allowed_reason": gate[1] if gate is not None else None,
    }


def _require_engine(session: Any | None) -> Any:
    if session is None:
        raise HTTPException(status_code=503, detail=NO_SESSION_BOUND)
    engine = _engine(session)
    if engine is None:
        raise HTTPException(status_code=503, detail="engine_unavailable")
    return engine


def _run_command(engine: Any, names: tuple[str, ...], *args: Any) -> Any:
    """Call the first available engine command; 503 when none exists yet.

    Error mapping: the engine's *refusals* are conflicts, not faults —
    ``arm_live`` raises ``RuntimeError`` while the kill switch is tripped
    (reset first, then arm), which is a 409. ``JournalUnavailable`` (the
    command could not be durably recorded) stays a 500: the operator's
    command was accepted in principle and the journal is the broken part.
    """
    for name in names:
        method = getattr(engine, name, None)
        if callable(method):
            try:
                return method(*args)
            except Exception as exc:
                if type(exc).__name__ == "JournalUnavailable":
                    log.exception("safety command %s was not journaled", name)
                    raise HTTPException(
                        status_code=500, detail=f"safety_command_failed: {exc}"
                    ) from exc
                if isinstance(exc, RuntimeError):
                    raise HTTPException(
                        status_code=409, detail=f"safety_command_refused: {exc}"
                    ) from exc
                log.exception("safety command %s failed", name)
                raise HTTPException(
                    status_code=500, detail=f"safety_command_failed: {exc}"
                ) from exc
    raise HTTPException(
        status_code=503,
        detail=f"safety_command_unavailable: {names[0]}",
    )


@router.get("", dependencies=[Depends(require_auth)])
async def safety_status(
    session: Any | None = Depends(get_session),
) -> dict[str, Any]:
    if session is None:
        raise HTTPException(status_code=503, detail=NO_SESSION_BOUND)
    return _status_payload(session)


@router.post(
    "/kill-switch",
    dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
)
async def safety_kill_switch(
    body: KillSwitchRequest,
    session: Any | None = Depends(get_session),
) -> dict[str, Any]:
    engine = _require_engine(session)
    failures: Any = None
    if body.action == "trip":
        failures = _run_command(engine, ("trip", "trip_kill_switch"), body.reason)
    else:
        _run_command(engine, ("reset",))
    payload = _status_payload(session)
    payload["action"] = body.action
    if isinstance(failures, list):
        payload["cancel_failures"] = failures
    return payload


@router.post(
    "/live-orders",
    dependencies=[Depends(require_auth), Depends(require_csrf_if_session)],
)
async def safety_live_orders(
    body: LiveOrdersRequest,
    session: Any | None = Depends(get_session),
) -> dict[str, Any]:
    engine = _require_engine(session)
    if body.action == "arm":
        # Pre-flight: arming under a trip is a conflict (409), answered
        # before the engine is asked — and before any journal write. The
        # engine refuses too (RuntimeError in arm_live); this check just
        # makes the common case deterministic and worded for the operator.
        if _kill_switch_active(engine):
            raise HTTPException(
                status_code=409,
                detail=(
                    "kill_switch_active: reset the kill switch before "
                    "arming live orders"
                ),
            )
        _run_command(engine, ("arm_live",))
    else:
        _run_command(engine, ("disarm_live",))
    payload = _status_payload(session)
    payload["action"] = body.action
    return payload


__all__ = ["router"]
