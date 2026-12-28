"""Tick lab: one stored day of same-day picks, traded by the native strategy."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException

from tradex_interfaces.contracts import (
    TickLabDaysResponse,
    TickLabRunRequest,
    TickLabRunResponse,
)
from tradex_interfaces.routes.chart import _ist_to_utc_seconds

router = APIRouter(prefix="/api/ticklab", tags=["ticklab"])


@router.get("/days", response_model=TickLabDaysResponse)
async def ticklab_days() -> Any:
    from tradex_runtime.ticklab_day import list_days

    return {"days": await asyncio.to_thread(list_days)}


@router.post("/run", response_model=TickLabRunResponse)
async def ticklab_run(body: TickLabRunRequest) -> Any:
    from tradex_runtime.ticklab_day import DayRunRefusedError, run_day

    try:
        result = await asyncio.to_thread(run_day, **body.model_dump())
    except DayRunRefusedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    records = list(result["timeline"])
    for pick in result["picks"]:
        records += pick["fills"] + pick["rejected"] + pick["timeline"]
    for record in records:
        record["time"] = _ist_to_utc_seconds(record["time"])
    return result
