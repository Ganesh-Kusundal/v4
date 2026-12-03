"""News by canonical instrument, one entry per article.

Upstox tags a story to every stock it mentions and returns it once per
requested key, so the same article repeats; fold those into one entry that
lists its instruments.
"""

from __future__ import annotations

from typing import Any

from tradex_domain.errors import CapabilityNotSupportedError, InstrumentNotFoundError

from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import BadRequest, CapabilityUnsupported, InstrumentNotFound
from tradex_gateway.router import MarketDataRouter

MAX_INSTRUMENTS = 30  # Upstox /news per-request key limit
_INTERNAL = ("instrument_key", "instrument_id")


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
        resolved = [
            self._directory.resolve(text, capability="news").instrument for text in instruments
        ]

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
            rows, name = self._router.call("news", fn, preferred=broker)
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
