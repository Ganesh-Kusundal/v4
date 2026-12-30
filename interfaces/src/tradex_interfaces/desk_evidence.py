"""Evidence gathering for the desk: the market-data services in, ``CandidateInputs`` out.

``gather_inputs`` never raises for a source failure; it reports the failed source
names and leaves that input at the ``CandidateInputs`` default, so the gates fail closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from tradex_application.desk.candidate import (
    CandidateInputs,
    CandidateQuote,
    ExistingCandidate,
    NewsItem,
    RestrictionsInput,
)
from tradex_application.desk.indicators import Bar
from tradex_domain.timezones import IST_ZONE

SOURCE_NAMES = (
    "daily_bars", "nifty_bars", "intraday_bars", "quote", "depth", "news", "restrictions",
)
_NIFTY = "NIFTY"  # the lake partition; "NIFTY 50" resolves to no bars
_CLOSE_MINUTES = 930  # 15:30


@dataclass(frozen=True, slots=True)
class EvidenceSources:
    daily_bars: Callable[[str, int], list[Bar]]
    intraday_bars: Callable[[str, date], list[Bar]]
    quote: Callable[[str], Mapping[str, Any]]
    depth: Callable[[str], Mapping[str, Any]]
    news: Callable[[str], list[Mapping[str, Any]]]
    restrictions: Callable[[str], RestrictionsInput | None]
    sector: Callable[[str], str | None]


def gather_inputs(
    symbol: str,
    sources: EvidenceSources,
    *,
    now_ist: datetime,
    sector: str | None = None,
    existing: ExistingCandidate | None = None,
    catalyst_type: str | None = None,
    orb_minutes: int = 15,
) -> tuple[CandidateInputs, tuple[str, ...]]:
    failed: dict[str, None] = {}

    def call(name: str, fn: Callable[[], Any]) -> Any:
        try:
            value = fn()
        except Exception:  # a vendor failure must not abort the candidate
            value = None
        if not value:
            failed[name] = None
            return None
        return value

    daily = call("daily_bars", lambda: sources.daily_bars(symbol, 400))
    nifty = call("nifty_bars", lambda: sources.daily_bars(_NIFTY, 400))
    intraday = call("intraday_bars", lambda: sources.intraday_bars(symbol, now_ist.date()))
    quote = call("quote", lambda: _quote(sources.quote(symbol)))
    d = call("depth", lambda: _depth(sources.depth(symbol)))
    items = call("news", lambda: [_news_item(i) for i in sources.news(symbol)])
    restrictions = call("restrictions", lambda: sources.restrictions(symbol))

    session: list[Bar] = []
    prior: list[Bar] = []
    now_minutes = None
    if intraday:
        days = sorted({b.time[:10] for b in intraday})
        session = [b for b in intraday if b.time[:10] == days[-1]]
        if len(days) > 1:
            prior = [b for b in intraday if b.time[:10] == days[-2]]
        same_day = now_ist.date().isoformat() == days[-1]
        now_minutes = (
            min(now_ist.hour * 60 + now_ist.minute, _CLOSE_MINUTES) if same_day else _CLOSE_MINUTES
        )

    bid_price, bid_qty, ask_price = d or (None, None, None)

    inputs = CandidateInputs(
        symbol=symbol,
        sector=sector or _safe_sector(sources, symbol) or "Unknown",
        daily_bars=tuple(daily or ()),
        nifty_bars=tuple(nifty or ()),
        session_bars=tuple(session),
        prior_session_bars=tuple(prior),
        session_bar_timeframe="15m",
        quote=quote,
        bid_price=bid_price,
        ask_price=ask_price,
        bid_depth_qty=bid_qty,
        news=tuple(items or ()),
        restrictions=restrictions,
        now_minutes_ist=now_minutes,
        orb_minutes=orb_minutes,
        catalyst_type=catalyst_type,
        existing=existing,
    )
    return inputs, tuple(failed)


def _quote(q: Mapping[str, Any]) -> CandidateQuote:
    return CandidateQuote(
        ltp=q["ltp"], prev_close=q["prev_close"], ts=q["ts"],
        open=(q.get("ohlc") or {}).get("open"),
    )


def _news_item(i: Mapping[str, Any]) -> NewsItem:
    return NewsItem(
        heading=i["heading"],
        published_time=i.get("published_time"),
        summary=i.get("summary") or "",
        article_link=i.get("article_link"),
    )


def _depth(payload: Mapping[str, Any]) -> tuple[float, float, float] | None:
    bids, asks = payload.get("bids"), payload.get("asks")
    if not bids or not asks:
        return None
    return bids[0][0], bids[0][1], asks[0][0]


def _safe_sector(sources: EvidenceSources, symbol: str) -> str | None:
    try:
        return sources.sector(symbol)
    except Exception:
        return None


def build_sources(app_state: Any, session: Any | None) -> EvidenceSources:
    from tradex_domain.universe import universe_industries

    from tradex_interfaces.routes.market_overview import datalake_loader
    from tradex_interfaces.routes.restrictions import restrictions_for

    industries = universe_industries()

    def intraday_bars(symbol: str, as_of: date) -> list[Bar]:
        midnight = datetime(as_of.year, as_of.month, as_of.day, tzinfo=IST_ZONE)
        series = app_state.history.history(
            f"NSE:{symbol}", "15m", midnight - timedelta(days=7), midnight + timedelta(days=1)
        )
        bars = []
        for c in series.candles:
            # naive = UTC, as history.py reads it
            ts = c.timestamp if c.timestamp.tzinfo else c.timestamp.replace(tzinfo=UTC)
            t = ts.astimezone(IST_ZONE).replace(tzinfo=None)
            if 9 * 60 + 15 <= t.hour * 60 + t.minute <= _CLOSE_MINUTES:
                bars.append(Bar(
                    t.isoformat(timespec="seconds"),
                    float(c.ohlc.open.value), float(c.ohlc.high.value), float(c.ohlc.low.value),
                    float(c.ohlc.close.value), float(c.volume.value),
                ))
        return bars

    def restrictions(symbol: str) -> RestrictionsInput | None:
        if session is None:
            return None
        # shortcut: asyncio.run needs a thread with no running loop; callers run this off-loop.
        r = asyncio.run(restrictions_for(session, "NSE", symbol))
        if r is None:
            return None
        return RestrictionsInput(
            series=r.series, is_t2t=r.isT2T, free_float_pct=r.freeFloatPct,
            ex_dates=tuple(r.exDates), source=r.source,
        )

    return EvidenceSources(
        daily_bars=lambda symbol, days: datalake_loader(symbol, days)[0],
        intraday_bars=intraday_bars,
        quote=lambda symbol: app_state.quotes.quote(f"NSE:{symbol}"),
        depth=lambda symbol: app_state.depth.depth(f"NSE:{symbol}"),
        news=lambda symbol: app_state.news.news([f"NSE:{symbol}"])["items"],
        restrictions=restrictions,
        sector=lambda symbol: industries.get(symbol.upper()),
    )
