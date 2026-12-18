"""Day-state and run job-status queries (W3D T6, R10).

Read-only queries over state owned elsewhere:

- ``GET /day-state`` reads the ``TradingDayMachine`` (W3C) bound by the
  composition root — ``app.state.day_machine`` / ``session.day_machine`` —
  falling back to the probe bound on the engine via ``bind_day_gate``.
  Unbound ⇒ 503 (never a guessed state).
- ``GET /runs/{run_id}/status`` is the job-status query for replay runs.
  The stream layer records running/stopped transitions (its ``replay-stop``
  WS message remains the stop command per INT ruling — no REST stop route);
  a registered run seq-space on the stream registry also counts as running.

Registration: included by ``create_orders_router`` until INT registers this
router directly in ``fastapi_app`` (listed in the W3D-T567 handoff).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from tradex_interfaces.contracts import DayStateResponse, RunStatusResponse

router = APIRouter()

_RUN_STATUS_ATTR = "replay_run_status"


def _state_value(state: Any) -> str:
    return str(getattr(state, "value", state))


def _resolve_day_machine(app: Any) -> Any | None:
    state = getattr(app, "state", None)
    session = getattr(state, "session", None) if state is not None else None
    for machine in (
        getattr(state, "day_machine", None),
        getattr(session, "day_machine", None),
        getattr(session, "trading_day_machine", None),
    ):
        if machine is not None:
            return machine
    return None


def _day_state_payload(app: Any) -> dict[str, Any] | None:
    machine = _resolve_day_machine(app)
    if machine is not None:
        day = getattr(machine, "day", None)
        session_date = getattr(day, "session_date", None)
        tasks = getattr(machine, "running_tasks", None)
        return {
            "state": _state_value(machine.state),
            "session_date": str(session_date) if session_date is not None else None,
            "running_tasks": list(tasks()) if callable(tasks) else [],
        }
    session = getattr(getattr(app, "state", None), "session", None)
    engine = getattr(session, "engine", None)
    probe = getattr(engine, "_day_state_probe", None)  # noqa: SLF001 — bound by bind_day_gate
    if callable(probe):
        return {
            "state": _state_value(probe()),
            "session_date": None,
            "running_tasks": [],
        }
    return None


def record_run_status(app: Any, run_id: str | None, status: str) -> None:
    """Record a replay-run transition for the job-status query (best-effort)."""
    if not run_id:
        return
    state = getattr(app, "state", None)
    if state is None:
        return
    registry = getattr(state, _RUN_STATUS_ATTR, None)
    if registry is None:
        registry = {}
        try:
            setattr(state, _RUN_STATUS_ATTR, registry)
        except Exception:  # noqa: BLE001 — proxy apps in tests may refuse
            return
    registry[str(run_id)] = status


def resolve_run_status(app: Any, run_id: str) -> str | None:
    state = getattr(app, "state", None)
    registry = getattr(state, _RUN_STATUS_ATTR, None) if state is not None else None
    if isinstance(registry, dict) and run_id in registry:
        return str(registry[run_id])
    # A registered run seq-space means the run has emitted and not been
    # recorded stopped.
    try:
        from tradex_interfaces.routes.stream_connection import resolve_stream_registry

        if resolve_stream_registry(app).lookup_run(run_id) is not None:
            return "running"
    except Exception:  # noqa: BLE001 — registry is optional infrastructure
        pass
    return None


@router.get("/api/system/day-state", response_model=DayStateResponse)
async def day_state(request: Request) -> DayStateResponse:
    payload = _day_state_payload(request.app)
    if payload is None:
        raise HTTPException(status_code=503, detail="day_machine_unbound")
    return DayStateResponse.model_validate(payload)


@router.get("/api/research/runs/{run_id}/status", response_model=RunStatusResponse)
async def run_status(run_id: str, request: Request) -> RunStatusResponse:
    status = resolve_run_status(request.app, run_id)
    if status is None:
        raise HTTPException(status_code=404, detail="run_not_found")
    return RunStatusResponse.model_validate({"run_id": run_id, "status": status})


__all__ = ["record_run_status", "resolve_run_status", "router"]
