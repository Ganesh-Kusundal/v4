"""``/v1/news`` — market news per canonical instrument, one entry per article."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/v1/news")
async def news(
    request: Request,
    instruments: str = "",
    broker: str | None = None,
    page_size: int | None = None,
) -> dict[str, Any]:
    ids = [part.strip() for part in instruments.split(",") if part.strip()]
    return await request.app.state.run(
        request.app.state.news.news, ids, broker, page_size
    )
