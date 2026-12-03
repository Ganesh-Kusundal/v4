"""``/v1/news`` — market news per canonical instrument, one entry per article."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

router = APIRouter()


@router.get("/v1/news")
async def news(
    request: Request,
    instruments: str = "",
    broker: str | None = None,
    # Articles per instrument. Upstox takes up to 50; the Yahoo source caps the
    # upstream request at 20 rather than refusing a caller that asked for more.
    page_size: int | None = Query(default=None, ge=1, le=50),
) -> dict[str, Any]:
    ids = [part.strip() for part in instruments.split(",") if part.strip()]
    return await request.app.state.run(
        request.app.state.news.news, ids, broker, page_size
    )
