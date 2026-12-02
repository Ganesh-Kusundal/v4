"""``/metrics`` — Prometheus-style text counters."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

router = APIRouter()


@router.get("/metrics")
async def metrics(request: Request) -> PlainTextResponse:
    store = request.app.state.metrics
    for name, runtime in (request.app.state.runtimes or {}).items():
        for bucket, row in (runtime.budget() or {}).items():
            for outcome in ("admitted", "paced", "refused"):
                store.set(f"budget_{name}_{bucket}_{outcome}_total", row[outcome])
    return PlainTextResponse(store.render())
