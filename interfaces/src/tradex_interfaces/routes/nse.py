"""``GET /api/market/nse/{view}``: NSE's own market figures, from its MCP servers.

A fixed list of views and not a general "call any tool" route, because NSE's tools
include one that clears its cache. For information only: NSE's terms rule out trading
on these answers, so nothing in the strategy or order path reads them.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from tradex_market_data.nse_mcp import SERVERS, NseError, opening_gap

from tradex_interfaces.contracts import NseMarketResponse, NseOpeningGap, NseView

router = APIRouter(prefix="/api/market/nse", tags=["market"])

_QUESTIONS: dict[NseView, tuple[str, str]] = {
    "summary": ("live", "cm_get_market_wrap"),
    "opening": ("live", "cm_get_open_bell"),
    "closing": ("live", "cm_get_closing_bell"),
    "indices": ("live", "cm_get_live_indices"),
    "valuation": ("eod", "get_index_valuation"),
    "corporate-actions": ("eod", "get_corporate_actions"),
    "quote": ("live", "cm_get_stock_quote"),
}

#: Its own threads: NSE can take 25 seconds to give up, and the shared pool serves
#: every other route.
_POOL = ThreadPoolExecutor(3, thread_name_prefix="nse")


@router.get("/{view}", response_model=NseMarketResponse)
async def nse_market(
    view: NseView,
    symbol: Annotated[
        str | None,
        Query(
            pattern=r"^[A-Za-z0-9&-]{1,20}$", description="Stock, for corporate-actions and quote."
        ),
    ] = None,
    index: Annotated[
        str,
        Query(pattern=r"^[A-Za-z0-9 &.:/-]{1,60}$", description="NSE index, for valuation."),
    ] = "Nifty 50",
) -> NseMarketResponse:
    args: dict[str, Any] = {}
    if view == "valuation":
        args = {"indexName": index, "months": 60}
    elif view in ("corporate-actions", "quote"):
        if symbol is None:
            raise HTTPException(status_code=422, detail=f"{view} needs a symbol")
        args = {"symbol": symbol.upper()}
    server, tool = _QUESTIONS[view]
    try:
        answer = await asyncio.get_running_loop().run_in_executor(
            _POOL, SERVERS[server].call, tool, args
        )
        data = json.loads(answer["text"])
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except NseError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(
            status_code=502, detail="NSE's server sent an answer that could not be read."
        ) from error
    if "error" in data:  # how NSE answers a name it does not know
        raise HTTPException(status_code=404 if args else 502, detail=str(data["error"]))
    gap = None
    if view == "quote":
        phase, pct = opening_gap(data)
        gap = NseOpeningGap(phase=phase, pct=pct)
    return NseMarketResponse(
        source="NSE",
        view=view,
        fetched_at=datetime.fromtimestamp(answer["at"], UTC).isoformat(),
        data=data,
        gap=gap,
    )
