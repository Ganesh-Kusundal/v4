"""``/v1/portfolio`` — holdings, F&O positions and account per broker, read-only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/v1/portfolio")
async def portfolio(request: Request, broker: str | None = None) -> dict[str, Any]:
    return await request.app.state.run(request.app.state.portfolio.portfolio, broker)
