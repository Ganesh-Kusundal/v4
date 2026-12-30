"""The market data Tradoor Terminal's charts read, in the shapes it reads it.

Times follow Tradoor, which draws every chart on the UTC clock: a bar shorter
than a day keeps its true time, a day or week is midnight UTC of its IST date.
"""

from __future__ import annotations

import asyncio
import csv
import logging
import re
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from math import ceil
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, RootModel
from tradex_domain.market_calendar import IST, MARKET_OPEN, is_trading_day
from tradex_domain.universe import UNIVERSE_CSV_DIR, load_universe
from tradex_market_data.errors import BadRequest, GatewayError, UnsupportedTimeframe

from tradex_interfaces.routes.deps import get_session, history_service, run_sync, service

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["tradoor"], include_in_schema=False)

_UNIVERSE = "nifty500"
#: Bars one session holds.
_PER_DAY = {"1m": 375, "5m": 75, "15m": 25, "30m": 13, "1h": 7, "1d": 1, "1w": 0.2}
_DAILY = {"1d", "1w"}
_MAX_BARS = 2000
_MAX_SYMBOLS = 500
_MAX_DAYS = 3650
#: With this much empty time before its oldest bar, a listing has no more.
_LISTED_GAP = timedelta(days=200)
#: A little past the 15:30 close, so a poll still picks up the last bar.
_POLL_UNTIL = time(15, 35)
#: Year 2100: a moment past it is a mistake, and overflows a date.
_MAX_MS = 4_102_444_800_000

Row = list[float | None]
Moment = Annotated[int | None, Query(ge=0, le=_MAX_MS)]
LatestResponse = RootModel[dict[str, list[Row]]]


class CatalogResponse(BaseModel):
    updatedAt: int
    venues: list[dict[str, Any]]
    columns: list[str]
    markets: dict[str, list[list[Any]]]


def _now() -> datetime:
    return datetime.now(IST)


def _plain(symbol: str) -> str:
    """Tradoor's market names hold letters, digits and ``_`` only."""
    return re.sub(r"[^A-Z0-9]", "_", symbol)


@lru_cache(maxsize=1)
def _listed() -> dict[str, tuple[str, str]]:
    """Tradoor's name for each stock -> (NSE symbol, company name)."""
    path = UNIVERSE_CSV_DIR / f"{_UNIVERSE}_list.csv"
    with path.open(encoding="utf-8-sig", newline="") as file:
        names = {row["Symbol"].strip().upper(): row["Company Name"] for row in csv.DictReader(file)}
    symbols = [item.symbol for item in load_universe(_UNIVERSE)]
    return {_plain(s): (s, names.get(s) or s) for s in symbols}


def _instrument(symbol: str) -> str:
    if not re.fullmatch(r"\w{1,40}", symbol, re.ASCII):
        raise BadRequest(f"not a symbol: {symbol!r}")
    return f"NSE:{_listed().get(symbol, (symbol, ''))[0]}"


def _check(interval: str) -> None:
    if interval not in _PER_DAY:
        raise UnsupportedTimeframe(f"{interval} bars are not served; use {', '.join(_PER_DAY)}")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), IST)


def _date_ms(day: date) -> int:
    return int(datetime.combine(day, time(), UTC).timestamp() * 1000)


def _stamp(t: int, interval: str) -> int:
    if interval not in _DAILY:
        return t
    day = datetime.fromtimestamp(t / 1000, IST).date()
    if interval == "1w":
        day -= timedelta(days=day.weekday())
    return _date_ms(day)


def _day_of(ms: int, interval: str) -> date:
    return datetime.fromtimestamp(ms / 1000, UTC if interval in _DAILY else IST).date()


def _read(
    history: Any, instrument: str, interval: str, start: datetime, end: datetime, live: bool
) -> dict[int, Row]:
    # shortcut: a lake read that fails inside HistoryService reads as "no bars",
    # like an empty one; upgrade when the service tells the two apart.
    wire = history.history_wire(
        instrument, interval, start, end, source="auto" if live else "datalake", fill_gaps=live
    )
    return {
        (at := _stamp(b["t"], interval)): [at, b["o"], b["h"], b["l"], b["c"], b["v"]]
        for b in wire["bars"]
    }


def _bars(
    history: Any,
    instrument: str,
    interval: str,
    limit: int,
    start: int | None = None,
    end: int | None = None,
    poll: bool = False,
) -> list[Row]:
    """Up to ``limit`` bars, oldest first: from ``start`` on when given, else the last."""
    now = _now()
    # To 15 s, so charts asking moments apart share one cached answer.
    now = now.replace(second=now.second - now.second % 15, microsecond=0)
    days = ceil(limit / _PER_DAY[interval] * 7 / 5) + 4
    first = _day_of(start, interval) if start is not None else None
    last = _day_of(end, interval) if end is not None else now.date()
    if first is not None:
        last = min(last, first + timedelta(days=days))
    # Whole days and weeks: a window that ends inside a bar is answered with part of it.
    if interval == "1w":
        last += timedelta(days=6 - last.weekday())
    # Days and weeks come from the lake alone: a broker's weekly answer can lack
    # today, and would replace the fuller bar.
    live = last >= now.date() and interval not in _DAILY
    # A chart polls all day and night: outside a session the broker has nothing newer.
    # shortcut: special sessions outside these hours are polled from the lake only.
    if poll:
        live = live and is_trading_day(now.date()) and MARKET_OPEN <= now.time() <= _POLL_UNTIL
    until = min(_midnight(last + timedelta(days=1)) - timedelta(milliseconds=1), now)
    low, high = start or 0, end if end is not None else _MAX_MS

    rows: dict[int, Row] = {}
    while True:
        since = first if first is not None else last - timedelta(days=days)
        if interval == "1w":
            since -= timedelta(days=since.weekday())
        if _midnight(since) >= until:
            return []
        got = _read(history, instrument, interval, _midnight(since), until, live)
        rows = {**{t: row for t, row in got.items() if low <= t <= high}, **rows}
        live = False
        found = [rows[t] for t in sorted(rows)]
        if first is not None:
            return found[:limit]
        oldest = _day_of(int(found[0][0] or 0), interval) if found else None
        if (
            len(found) >= limit
            or days >= _MAX_DAYS
            or (oldest is not None and since < oldest - _LISTED_GAP)
        ):
            return found[-limit:]
        # A holiday, a halt or a young listing left the page short: look further back.
        days = min(days * 4, _MAX_DAYS)


@router.get("/nse/candles")
async def candles(
    request: Request,
    symbol: str,
    interval: str,
    limit: Annotated[int, Query(ge=1, le=_MAX_BARS)] = 500,
    start: Moment = None,
    end: Moment = None,
    session: Any = Depends(get_session),
) -> list[Row]:
    """``[[openTime, open, high, low, close, volume], ...]``; ``start`` and ``end`` inclusive."""
    _check(interval)
    if start is not None and end is not None and end < start:
        raise BadRequest("end is before start")
    history = history_service(request, session)
    return await run_sync(
        request, _bars, history, _instrument(symbol), interval, limit, start, end, history=True
    )


def _session_day(now: datetime) -> date:
    """The last trading day whose session has opened: the one a quote is of."""
    day = now.date()
    if now.time() < MARKET_OPEN:
        day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def _quote_row(quote: dict[str, Any], at: int) -> Row | None:
    last = quote.get("ltp")
    if last is None:
        return None
    ohlc = quote.get("ohlc") or {}
    opened = ohlc.get("open") or last
    return [
        at,
        opened,
        max(ohlc.get("high") or last, opened, last),
        min(ohlc.get("low") or last, opened, last),
        last,
        quote.get("volume") or 0.0,
        quote.get("prev_close"),
    ]


@router.get("/nse/latest")
async def latest(
    request: Request, interval: str, symbols: str, session: Any = Depends(get_session)
) -> LatestResponse:
    """The newest bars of several stocks; one with no data is left out.

    A day is one row from the quote, with the previous close as a seventh value;
    every other interval gives the last two bars.
    """
    _check(interval)
    asked = list(dict.fromkeys(s for s in symbols.split(",") if s))
    if not asked or len(asked) > _MAX_SYMBOLS:
        raise BadRequest(f"name 1 to {_MAX_SYMBOLS} symbols")
    ids = [_instrument(s) for s in asked]
    if interval == "1d":
        quote_service = service(request, "quotes")
        wire = await run_sync(request, quote_service.quotes, ids, max_age_seconds=4)
        at = _date_ms(_session_day(_now()))
        rows = {s: _quote_row(wire["quotes"].get(i) or {}, at) for s, i in zip(asked, ids)}
        return LatestResponse({s: [row] for s, row in rows.items() if row})
    history = history_service(request, session)
    answers = await asyncio.gather(
        *(run_sync(request, _bars, history, i, interval, 2, poll=True, history=True) for i in ids),
        return_exceptions=True,
    )
    failed = [a for a in answers if isinstance(a, BaseException)]
    if len(failed) == len(answers):
        raise failed[0]
    for symbol, answer in zip(asked, answers):
        if isinstance(answer, BaseException):
            log.warning("no latest %s bars for %s: %s", interval, symbol, answer)
    return LatestResponse(
        {s: a for s, a in zip(asked, answers) if not isinstance(a, BaseException) and a}
    )


_COLUMNS = [
    "symbol", "base", "quote", "priceDecimals", "quoteVolume24h", "lastPrice",
    "changePct", "native", "name", "class",
]  # fmt: skip


@router.get("/catalog")
async def catalog(request: Request) -> CatalogResponse:
    """Every stock Tradoor can open, in its catalogue's columns."""
    listed = _listed()
    quotes: dict[str, Any] = {}
    try:
        quote_service = service(request, "quotes")
        ids = [f"NSE:{native}" for native, _ in listed.values()]
        quotes = (await run_sync(request, quote_service.quotes, ids, max_age_seconds=60))["quotes"]
    except (GatewayError, HTTPException) as exc:
        log.warning("catalogue without prices: %s", exc)
    rows = []
    for symbol, (native, name) in listed.items():
        quote = quotes.get(f"NSE:{native}") or {}
        last, volume = quote.get("ltp"), quote.get("volume")
        turnover = last * volume if last is not None and volume is not None else None
        rows.append(
            [symbol, native, "INR", 2, turnover, last, quote.get("change_pct"),
             native if native != symbol else None, name, "stock"]
        )  # fmt: skip
    return CatalogResponse(
        updatedAt=int(_now().timestamp() * 1000),
        venues=[{"id": "nse", "label": "NSE", "count": len(rows), "error": None}],
        columns=_COLUMNS,
        markets={"nse": rows},
    )
