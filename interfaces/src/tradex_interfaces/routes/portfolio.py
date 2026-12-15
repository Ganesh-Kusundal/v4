"""``/positions``, ``/holdings``, ``/portfolio/export.csv`` — portfolio reads."""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from tradex_execution.projection import execution_projection

from tradex_interfaces._helpers import serialize_position
from tradex_interfaces.contracts import HoldingRow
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


@router.get("/positions", response_model=list[PositionResponse])
async def get_positions(
    instrument: str | None = None,
    session: Any | None = Depends(get_session),
) -> list[PositionResponse]:
    if session is None:
        return []
    result = _position_rows(session)
    if instrument is not None:
        result = [p for p in result if instrument.lower() in p.instrument.lower()]
    return result


@router.get(
    "/portfolio/export.csv",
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
    rows = _position_rows(session)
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


@router.get("/holdings", response_model=list[HoldingRow])
async def get_holdings(session: Any = Depends(require_session(400))) -> list[HoldingRow]:
    """Get holdings (long-term positions)."""
    # The same live book as ``/positions``. The broker's own holdings read is
    # deliberately NOT the source here: for paper the session's fill path
    # never writes the broker's position dict (``PaperFillSource`` owns no
    # projection, so the engine books the OMS cache), so a ``/holdings`` that
    # read ``broker.get_holdings()`` would report a flat account for a session
    # holding a filled position — the stub this replaces.
    portfolio = get_session_portfolio(session)
    return [
        HoldingRow(
            instrument_id=str(position.instrument.instrument_id),
            quantity=float(position.quantity.value),
        )
        for position in portfolio.positions
        if float(position.quantity.value) != 0.0
    ]


class PortfolioAccount(BaseModel):
    balance: float
    margin: float
    equity: float
    currency: str


class PortfolioPosition(BaseModel):
    instrument: str
    quantity: float
    avg_price: float
    realized_pnl: float
    unrealized_pnl: float
    mark_price: float | None = None
    ts: int | None = None
    mark_source: str | None = None


class PortfolioResponse(BaseModel):
    account: PortfolioAccount | None = None
    positions: list[PortfolioPosition]


@router.get("/api/portfolio", response_model=PortfolioResponse, tags=["portfolio"])
async def get_portfolio(session: Any | None = Depends(get_session)) -> PortfolioResponse:
    """The session's own book and its account in one read, on the one wire
    convention: numbers, ``ts`` in epoch milliseconds. Replaces ``/positions``,
    ``/holdings`` and ``/account``."""
    if session is None:
        return PortfolioResponse(positions=[])
    acct = await asyncio.to_thread(session.broker.get_account)
    return PortfolioResponse(
        account=PortfolioAccount(
            balance=float(acct.balance.amount),
            margin=float(acct.margin.amount),
            equity=float(acct.equity.amount),
            currency=acct.balance.currency,
        ),
        positions=[
            PortfolioPosition(
                instrument=row.instrument,
                quantity=float(row.quantity),
                avg_price=float(row.avg_price),
                realized_pnl=float(row.realized_pnl),
                unrealized_pnl=float(row.unrealized_pnl),
                mark_price=float(row.mark_price) if row.mark_price is not None else None,
                ts=(
                    int(datetime.fromisoformat(row.marked_at).timestamp() * 1000)
                    if row.marked_at is not None
                    else None
                ),
                mark_source=row.mark_source,
            )
            for row in _position_rows(session)
        ],
    )
