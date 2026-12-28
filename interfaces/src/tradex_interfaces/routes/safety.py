"""``/safety`` — kill-switch and live-order arming commands (W1E T10, R5).

Thin HTTP shell over the engine commands W1A T8 owns
(``trip``/``reset``/``arm_live``/``disarm_live``, each of which writes its
journal event; a command the engine lacks answers 503 rather than pretending
to have happened). INT registers this router in ``fastapi_app.py``.

Reset and arm stay two separate explicit steps: resetting the kill switch
never arms live orders.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from tradex_domain.constants import NO_SESSION_BOUND

from tradex_interfaces._helpers import engine_order_gate
from tradex_interfaces.contracts import (
    SafetyKillSwitchResponse,
    SafetyLiveOrdersResponse,
    SafetyStatusResponse,
    SafetyWireResponse,
)
from tradex_interfaces.routes.deps import get_session

log = logging.getLogger(__name__)

#: Prefix of ``ExecutionEngine.arm_live``'s refusal while the switch is tripped.
_ARM_WHILE_TRIPPED = "cannot arm live orders while the kill switch is tripped"

router = APIRouter(prefix="/api/safety", tags=["safety"])


class KillSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["trip", "reset"]
    reason: str = ""


class LiveOrdersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["arm", "disarm"]


def _engine(session: Any) -> Any | None:
    return getattr(session, "engine", None)


def _kill_switch_active(engine: Any) -> bool:
    return bool(engine.kill_switch)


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

    Error mapping: the one documented refusal — ``arm_live`` raising
    ``RuntimeError`` while the kill switch is tripped (reset first, then arm)
    — is a 409. Everything else (``JournalUnavailable`` included) is a 500.
    """
    for name in names:
        method = getattr(engine, name, None)
        if callable(method):
            try:
                return method(*args)
            except RuntimeError as exc:
                if str(exc).startswith(_ARM_WHILE_TRIPPED):
                    raise HTTPException(
                        status_code=409, detail=f"safety_command_refused: {exc}"
                    ) from exc
                log.exception("safety command %s failed", name)
                raise HTTPException(
                    status_code=500, detail=f"safety_command_failed: {exc}"
                ) from exc
            except Exception as exc:  # JournalUnavailable (SDKError) lands here
                log.exception("safety command %s failed", name)
                raise HTTPException(
                    status_code=500, detail=f"safety_command_failed: {exc}"
                ) from exc
    raise HTTPException(
        status_code=503,
        detail=f"safety_command_unavailable: {names[0]}",
    )


@router.get(
    "", response_model=SafetyStatusResponse
)
async def safety_status(
    session: Any | None = Depends(get_session),
) -> SafetyStatusResponse:
    if session is None:
        raise HTTPException(status_code=503, detail=NO_SESSION_BOUND)
    return SafetyStatusResponse.model_validate(_status_payload(session))


@router.post(
    "/kill-switch",
    response_model=SafetyKillSwitchResponse,
)
async def safety_kill_switch(
    body: KillSwitchRequest,
    session: Any | None = Depends(get_session),
) -> SafetyKillSwitchResponse:
    engine = _require_engine(session)
    failures: Any = None
    if body.action == "trip":
        # A trip cancels every open order at the venue, one call each: off
        # the event loop, or the UI goes blind exactly when it is needed.
        failures = await asyncio.to_thread(_run_command, engine, ("trip",), body.reason)
    else:
        await asyncio.to_thread(_run_command, engine, ("reset",))
    payload = _status_payload(session)
    payload["action"] = body.action
    if isinstance(failures, list):
        payload["cancel_failures"] = failures
    return SafetyKillSwitchResponse.model_validate(payload)


@router.post(
    "/live-orders",
    response_model=SafetyLiveOrdersResponse,
)
async def safety_live_orders(
    body: LiveOrdersRequest,
    session: Any | None = Depends(get_session),
) -> SafetyLiveOrdersResponse:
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
        await asyncio.to_thread(_run_command, engine, ("arm_live",))
    else:
        await asyncio.to_thread(_run_command, engine, ("disarm_live",))
    payload = _status_payload(session)
    payload["action"] = body.action
    return SafetyLiveOrdersResponse.model_validate(payload)


__all__ = ["router"]


@router.get("/report", response_model=SafetyWireResponse)
async def safety_report(session: Any | None = Depends(get_session)) -> SafetyWireResponse:
    """The whole safety picture in one call (AC-17): feed state, unresolved
    UNKNOWN orders, reconciliation drift by derived severity, and each
    strategy's lifecycle. ``build_safety_report`` derives every number. No
    session is reported as absent, not as an error: an unbooted server is
    itself a safety fact."""
    from tradex_interfaces.safety import build_safety_report

    # The build replays the whole event store (and may read the venue): the
    # same class of blocking call the sibling commands above wrap in
    # to_thread — keep it off the event loop (S7).
    report = await asyncio.to_thread(build_safety_report, session)
    return SafetyWireResponse.model_validate(report.to_wire())
