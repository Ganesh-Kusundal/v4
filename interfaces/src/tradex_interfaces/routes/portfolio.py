"""``/positions``, ``/holdings``, ``/portfolio/export.csv`` — portfolio reads."""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from tradex_domain.errors import SDKError
from tradex_execution.projection import execution_projection

from tradex_interfaces._helpers import serialize_position
from tradex_interfaces.models import PositionResponse
from tradex_interfaces.routes.deps import (
    get_session,
    get_session_portfolio,
    require_session,
)

router = APIRouter()


def _position_rows(session: Any) -> list[PositionResponse]:
    """Canonical position rows (shared by /positions and the CSV export)."""
    # The live book: ``get_session_portfolio`` reads the OMS cache the
    # session's own fill path writes to, so a fill that lands while the
    # session is running is what this endpoint returns on the next request.
    portfolio = get_session_portfolio(session)
    positions = portfolio.positions
    # The canonical economic values come from the same projection the parity
    # suite compares across modes, so this endpoint cannot drift from what
    # backtest/replay/live agree on. ``serialize_position`` still supplies the
    # shape and the mark fields, which are quote-derived and not part of the
    # economic projection.
    canonical_rows = cast(
        "list[dict[str, str]]", execution_projection([], positions)["positions"]
    )
    canonical = {row["instrument"]: row for row in canonical_rows}
    result = []
    for p in positions:
        row = serialize_position(p)
        econ = canonical.get(row.instrument)
        if econ is not None:
            row = row.model_copy(
                update={
                    "avg_price": econ["avg_price"],
                    "realized_pnl": econ["realized_pnl"],
                    "unrealized_pnl": econ["unrealized_pnl"],
                },
            )
        result.append(row)
    return result




@router.get(
    "/api/portfolio/export.csv",
    response_class=PlainTextResponse,
    responses={200: {"description": "Portfolio positions as CSV", "content": {"text/csv": {}}}},
)
async def export_portfolio_csv(
    session: Any = Depends(require_session(400)),
) -> PlainTextResponse:
    """CSV export over the canonical position rows (Node /api/portfolio/export.csv).

    Same header/columns as the Node desk export; values come from the core
    projection rows, never a second book. Exempt from the response-model
    guard: a CSV download is not a JSON wire shape.
    """
    rows = await asyncio.to_thread(_position_rows, session)
    broker = str(
        getattr(session, "broker_id", None)
        or getattr(getattr(session, "broker", None), "broker_id", None)
        or "core"
    )

    def _dec(value: str | None) -> Decimal | None:
        if value is None:
            return None
        try:
            return Decimal(value)
        except InvalidOperation:
            return None

    lines = [
        "symbol,broker,kind,instrument,quantity,avg_price,ltp,market_value_inr,unrealized_pnl_inr"
    ]
    for row in rows:
        qty = _dec(row.quantity)
        avg = _dec(row.avg_price)
        ltp = _dec(row.mark_price) or avg
        market_value = qty * ltp if (qty is not None and ltp is not None) else None
        kind = "long" if row.is_long else "short" if row.is_short else ""
        lines.append(
            ",".join(
                [
                    row.instrument.rsplit(":", 1)[-1],
                    broker,
                    kind,
                    row.instrument,
                    row.quantity,
                    row.avg_price,
                    str(ltp) if ltp is not None else "",
                    str(market_value) if market_value is not None else "",
                    row.unrealized_pnl,
                ]
            )
        )
    return PlainTextResponse("\n".join(lines), media_type="text/csv")




class PortfolioAccount(BaseModel):
    """What the broker reported. A figure it did not report is null, never zero."""

    balance: float | None = None
    margin: float | None = None
    equity: float | None = None
    currency: str = "INR"


def _amount(money: Any) -> float | None:
    return float(money.amount) if money is not None else None


class PortfolioPosition(BaseModel):
    instrument: str
    quantity: float
    avg_price: float
    realized_pnl: float
    unrealized_pnl: float
    mark_price: float | None = None
    market_value: float | None = None
    """Quantity x mark, negative for a short; null while the row has no mark."""
    ts: int | None = None
    mark_source: str | None = None


class PortfolioResponse(BaseModel):
    mode: str | None = None
    """The session's mode, so a client never presents a paper book as real money."""
    account: PortfolioAccount | None = None
    positions: list[PortfolioPosition]


@router.get("/api/portfolio", response_model=PortfolioResponse, tags=["portfolio"])
async def get_portfolio(session: Any | None = Depends(get_session)) -> PortfolioResponse:
    """The session's own book and its account in one read, on the one wire
    convention: numbers, ``ts`` in epoch milliseconds. Replaces ``/positions``,
    ``/holdings`` and ``/account``."""
    if session is None:
        return PortfolioResponse(positions=[])
    read_account = getattr(session.broker, "get_account", None)
    try:
        acct = await asyncio.to_thread(read_account) if read_account else None
    except (SDKError, OSError, ValueError, RuntimeError):
        # A funds-call failure must not turn a working book into an error:
        # the money is unknown (null, never a made-up zero), the book is not.
        acct = None
    # Marking a paper book asks the broker for prices: never on the event loop.
    rows = await asyncio.to_thread(_position_rows, session)
    return PortfolioResponse(
        mode=getattr(session, "mode", None),
        account=acct and PortfolioAccount(
            balance=_amount(acct.balance),
            margin=_amount(acct.margin),
            equity=_amount(acct.equity),
            currency=getattr(acct.balance, "currency", "INR"),
        ),
        positions=[
            PortfolioPosition(
                instrument=row.instrument,
                quantity=float(row.quantity),
                avg_price=float(row.avg_price),
                realized_pnl=float(row.realized_pnl),
                unrealized_pnl=float(row.unrealized_pnl),
                mark_price=float(row.mark_price) if row.mark_price is not None else None,
                market_value=(
                    float(Decimal(row.quantity) * Decimal(row.mark_price))
                    if row.mark_price is not None
                    else None
                ),
                ts=(
                    int(datetime.fromisoformat(row.marked_at).timestamp() * 1000)
                    if row.marked_at is not None
                    else None
                ),
                mark_source=row.mark_source,
            )
            for row in rows
        ],
    )
