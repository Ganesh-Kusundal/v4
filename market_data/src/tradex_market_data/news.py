"""News by canonical instrument, one entry per article.

Upstox tags a story to every stock it mentions and returns it once per
requested key, so the same article repeats; fold those into one entry that
lists its instruments. Yahoo answers a ``YH:`` id with one search per symbol,
and its rows fold the same way.
"""

from __future__ import annotations

from typing import Any

from tradex_domain.errors import CapabilityNotSupportedError, InstrumentNotFoundError

from tradex_market_data.directory import InstrumentDirectory, ResolvedInstrument
from tradex_market_data.errors import BadRequest, CapabilityUnsupported, InstrumentNotFound
from tradex_market_data.feed.router import MarketDataRouter

MAX_INSTRUMENTS = 30  # Upstox /news per-request key limit
_INTERNAL = ("instrument_key", "instrument_id")
#: Fixed text a request mixing sources and brokers is refused with.
MIXED_SOURCES = "cannot mix YH: instruments with broker instruments"


class NewsService:
    def __init__(self, directory: InstrumentDirectory, router: MarketDataRouter) -> None:
        self._directory = directory
        self._router = router

    def news(
        self,
        instruments: list[str],
        broker: str | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        if not instruments:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(instruments) > MAX_INSTRUMENTS:
            raise BadRequest(f"at most {MAX_INSTRUMENTS} instruments per request")
        matches = [self._directory.resolve(text, capability="news") for text in instruments]
        preferred = self._route(matches, broker)
        resolved = [item.instrument for item in matches]

        unknown = False

        def fn(adapter: Any) -> Any:
            nonlocal unknown
            method = getattr(adapter, "get_news", None)
            if method is None:
                raise CapabilityNotSupportedError("news is not supported by this broker")
            try:
                return method(instruments=resolved, page_size=page_size)
            except InstrumentNotFoundError:
                unknown = True
                raise

        try:
            rows, name = self._router.call("news", fn, preferred=preferred)
        except CapabilityUnsupported:
            # The router keeps only the last broker's error; a newsless broker tried
            # after the one that rejected the symbol must not turn 404 into 422.
            if unknown:
                raise InstrumentNotFound("unknown instrument") from None
            raise
        articles: dict[str, dict[str, Any]] = {}
        owners: dict[str, set[str]] = {}
        for row in rows:
            # Without a link two distinct stories would collapse; fall back to the heading.
            ident = row.get("article_link") or row.get("heading")
            if not ident:
                continue  # nothing to show or dedupe on
            ident = str(ident)
            articles.setdefault(ident, {k: v for k, v in row.items() if k not in _INTERNAL})
            owners.setdefault(ident, set())
            if row.get("instrument_id") is not None:
                owners[ident].add(str(row["instrument_id"]))
        items = [{**art, "instruments": sorted(owners[i])} for i, art in articles.items()]
        items.sort(key=lambda it: it.get("published_time") or 0, reverse=True)
        return {"items": items, "broker": name}

    def _route(self, matches: list[ResolvedInstrument], broker: str | None) -> str | None:
        """The one runtime a news request goes to, refusing a mixed or mis-pinned one."""
        # One call answers the whole request, so all instruments must share a runtime:
        # a ``YH:`` id never reaches a broker adapter, nor a broker id Yahoo.
        sources = [item for item in matches if item.source is not None]
        if sources and len(sources) != len(matches):
            raise BadRequest(MIXED_SOURCES)
        return self._directory.route(matches[0], broker)
