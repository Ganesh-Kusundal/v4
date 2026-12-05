"""``/account`` — broker account snapshot (balance/margin/equity)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends

from tradex_interfaces.models import AccountResponse
from tradex_interfaces.routes.deps import require_session

router = APIRouter()


@router.get("/account", response_model=AccountResponse)
async def get_account(session: Any = Depends(require_session(404))) -> AccountResponse:
    # Sync broker REST off the event loop (see market_data precedent:
    # ParallelHistoryFetcher already calls brokers from worker threads).
    acct = await asyncio.to_thread(session.broker.get_account)
    return AccountResponse(
        balance=str(acct.balance),
        margin=str(acct.margin),
        equity=str(acct.equity),
    )
