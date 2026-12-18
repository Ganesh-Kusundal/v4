"""Yahoo Finance price, history and news source behind ``YH:`` instrument ids.

The adapter speaks the broker interface so the router's candidate selection,
cooldowns and error mapping are reused unchanged; what makes it different is
declared on the runtime (``exclusive``), not here.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from tradex_domain.enums import AssetClass, ExchangeId, Timeframe
from tradex_domain.errors import (
    BrokerUnavailableError,
    BudgetExhaustedError,
    InstrumentNotFoundError,
    RateLimitError,
    SDKError,
)
from tradex_domain.instruments import Instrument
from tradex_domain.market import OHLC, Candle, HistoricalSeries, Quote
from tradex_domain.rate_limiting import (
    MultiBucketRateLimiter,
    RateLimitConfig,
    register_limiter,
)
from tradex_domain.value_objects import InstrumentId, Price, Quantity

from tradex_market_data.budget import (
    REQUEST_BUDGET_SECONDS,
    current_budget,
    request_budget,
)
from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.config import _as_bool, _as_positive_int
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.history import MAX_BARS

# Process-wide: one Yahoo per process, whichever service asks.
_CACHE = TTLCache(maxsize=4096)
_FLIGHT = SingleFlight()

PROVIDER = "yahoo"
EXCHANGE = "YH"
CAPABILITIES = ("quotes", "history", "news")
BUDGET_CATEGORY = "chart"
DEFAULT_BASE_URL = "https://query1.finance.yahoo.com"
QUOTE_TTL_SECONDS = 60.0
HISTORY_TTL_SECONDS = 600.0
NEWS_TTL_SECONDS = 120.0
DEFAULT_NEWS_COUNT = 10
MAX_NEWS_COUNT = 20
#: Seconds one upstream attempt may spend on a single socket operation (connect or
#: read). The request budget bounds how many attempts a request opens; this is what one
#: attempt already under way can still cost, so a reply that drips bytes one read at a
#: time is the residual the budget cannot reach.
SOCKET_TIMEOUT_SECONDS = 10.0
UNAVAILABLE_RETRY_AFTER = 30.0
RATE_LIMIT_RETRY_AFTER = 60.0
#: Plausible bounds for a news publish stamp, in epoch milliseconds. Yahoo documents
#: ``providerPublishTime`` as seconds but serves milliseconds too, so the scale is
#: inferred from the size of the value: at or above a year-5138 stamp it can only be
#: milliseconds. Anything outside the window is dropped rather than guessed at.
MILLIS_STAMP_FLOOR = 1e11
PUBLISH_MS_CEILING = 4_102_444_800_000.0  # 2100-01-01
# Yahoo answers 429 to the full Chrome/124 string this used to send (measured
# 2026-12-14: same URL, same second, 200 with the short form).
USER_AGENT = "Mozilla/5.0"

#: transport(url, headers) -> (status, body, reply headers); raises on network failure.
Transport = Callable[[str, Mapping[str, str]], tuple[int, bytes, Mapping[str, str]]]


@dataclass(frozen=True)
class YahooConfig:
    enabled: bool = True
    base_url: str = DEFAULT_BASE_URL
    requests_per_minute: int = 60

    @property
    def fallback_base_url(self) -> str:
        return self.base_url.replace("query1", "query2")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> YahooConfig:
        import os

        source = os.environ if env is None else env
        return cls(
            enabled=_as_bool(source.get("YAHOO_ENABLED"), True),
            base_url=(source.get("YAHOO_BASE_URL") or "").strip() or DEFAULT_BASE_URL,
            requests_per_minute=_as_positive_int(source.get("YAHOO_REQUESTS_PER_MINUTE"), 60),
        )


def _urllib_transport(url: str, headers: Mapping[str, str]) -> tuple[int, bytes, dict[str, str]]:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=SOCKET_TIMEOUT_SECONDS) as reply:
            return reply.status, reply.read(), dict(reply.headers.items())
    except urllib.error.HTTPError as exc:
        body = exc.read()
        exc.close()
        return exc.code, body, dict(exc.headers.items())


def _finite(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if -float("inf") < number < float("inf") else None


def _price(value: object, *, fallback: float | None = None) -> Price:
    number = _finite(value)
    if number is None or number < 0:
        number = fallback if fallback is not None else 0.0
    return Price(value=Decimal(str(number)))


class YahooNotFound(InstrumentNotFoundError):
    """Upstream says there is no such symbol."""


class YahooRateLimited(RateLimitError):
    def __init__(self, retry_after: float) -> None:
        super().__init__("yahoo rate limited")
        self.retry_after = retry_after


class YahooUnavailable(BrokerUnavailableError):
    """Outage or unreadable reply; carries the cooldown the router honours."""

    retry_after = UNAVAILABLE_RETRY_AFTER


class YahooMalformed(YahooUnavailable):
    """The reply arrived but could not be understood: an outage, not a verdict."""


def _retry_after(headers: Mapping[str, str], default: float) -> float:
    raw = next((value for key, value in headers.items() if key.lower() == "retry-after"), None)
    try:
        seconds = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return seconds if seconds > 0 else default


#: Statuses that answer "this symbol has no data here" per endpoint. The chart
#: endpoint is inconsistent (a bad or unknown symbol is 400 as often as 404),
#: while the search endpoint's 400 refuses the *query*: the symbol exists and
#: the provider misbehaved, so a news request must not be told it is a 404.
CHART_NOT_FOUND = (400, 404)
SEARCH_NOT_FOUND = (404,)


def _request(
    transport: Transport, url: str, *, not_found: tuple[int, ...] = CHART_NOT_FOUND
) -> tuple[int, bytes, Mapping[str, str]]:
    """One upstream call; every failure raises, the caller decides on a retry."""
    try:
        status, body, headers = transport(
            url, {"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
    except RateLimitError:
        raise
    except Exception as exc:  # noqa: BLE001 - any transport failure is an outage
        raise YahooUnavailable(f"yahoo unreachable: {type(exc).__name__}") from exc
    if status == 429:
        raise YahooRateLimited(_retry_after(headers, RATE_LIMIT_RETRY_AFTER))
    if status == 404:
        raise YahooNotFound("unknown instrument")
    # A refused identity or a stalled request says nothing about the symbol.
    if status in (401, 403, 408) or status >= 500:
        raise YahooUnavailable("yahoo unavailable")
    if status in not_found:
        raise YahooNotFound("unknown instrument")
    if status != 200:
        # Anything else (a redirect that could not be followed, a 204, a query
        # the endpoint rejected) is the provider misbehaving, not a verdict.
        raise YahooUnavailable("yahoo unavailable")
    return status, body, headers


def _json(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise YahooMalformed from exc
    if not isinstance(payload, dict):
        raise YahooMalformed
    return payload


def _chart_result(payload: dict[str, Any]) -> dict[str, Any]:
    """The single chart result of a chart reply."""
    chart = payload.get("chart")
    if not isinstance(chart, dict):
        raise YahooMalformed
    results = chart.get("result")
    # Yahoo answers an unknown symbol with an empty result list plus an error.
    if not isinstance(results, list) or not results:
        raise YahooNotFound("unknown instrument")
    first = results[0]
    if not isinstance(first, dict):
        raise YahooMalformed
    return first


def _quote_result(payload: dict[str, Any]) -> dict[str, Any]:
    """A chart result checked for the ``meta`` block a quote needs."""
    return _with_meta(_chart_result(payload))


def _http_link(value: object) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    return text if text.startswith(("http://", "https://")) else None


def _epoch_ms(value: object) -> int | None:
    """Yahoo stamps news in epoch seconds; broker news rows use milliseconds.

    Scaled only inside a plausible window: a stamp already in milliseconds would
    otherwise ship a year-56,974 ``published_time`` that sorts first in the feed
    and buries the real headlines, and an absurd one (``1e305``) raises
    ``OverflowError`` -- not an ``SDKError``, so it escapes the retry loop and
    becomes an unmapped 503 with a traceback instead of a dropped field.
    """
    stamp = _finite(value)
    if stamp is None or stamp <= 0:
        return None
    millis = stamp if stamp >= MILLIS_STAMP_FLOOR else stamp * 1000
    return int(millis) if millis <= PUBLISH_MS_CEILING else None


def _news_count(page_size: int | None) -> int:
    """Articles per instrument: the route allows 50, Yahoo is capped at 20."""
    if page_size is None:
        return DEFAULT_NEWS_COUNT
    return max(1, min(int(page_size), MAX_NEWS_COUNT))


def _news_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Search ``news`` rows in the broker news item shape. A story without a
    headline, without a clickable link, or without a usable publish stamp cannot
    be shown in order, so it is dropped."""
    if "news" not in payload:
        raise YahooMalformed  # an error envelope, not a search reply
    rows = payload["news"]
    if rows is None:
        return []  # a symbol Yahoo has no stories for
    if not isinstance(rows, list):
        raise YahooMalformed
    items: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        heading = row.get("title")
        link = _http_link(row.get("link"))
        if not isinstance(heading, str) or not heading.strip() or link is None:
            continue
        published = _epoch_ms(row.get("providerPublishTime"))
        if published is None:
            # The stamp is the feed's sort key, so an unreadable or implausible one
            # is not a displayable row: ``news.py`` can only sort it as epoch 0, and
            # the app's feed turns a null timestamp into "now" and re-sorts
            # newest-first -- which puts the bogus story above real headlines. Same
            # rule as a missing heading or link: drop the row, do not emit it.
            continue
        tickers = row.get("relatedTickers")
        related = [str(ticker) for ticker in tickers if ticker] if isinstance(tickers, list) else []
        items.append(
            {
                "id": row.get("id"),
                "heading": heading,
                "article_link": link,
                "publisher": row.get("publisher"),
                "published_time": published,
                "related_tickers": related,
            }
        )
    return items


def _meta(result: dict[str, Any]) -> dict[str, Any]:
    meta = result.get("meta")
    if not isinstance(meta, dict):
        raise YahooMalformed
    return meta


def _with_meta(result: dict[str, Any]) -> dict[str, Any]:
    """A chart result checked for the ``meta`` block a quote needs."""
    _meta(result)
    return result


def _bars(result: dict[str, Any]) -> list[tuple[datetime, dict[str, float | None]]]:
    """Daily bars, oldest first; a bar without a positive finite close is dropped."""
    timestamps = result.get("timestamp")
    indicators = result.get("indicators")
    quotes = indicators.get("quote") if isinstance(indicators, dict) else None
    quote = (
        quotes[0] if isinstance(quotes, list) and quotes and isinstance(quotes[0], dict) else None
    )
    if not isinstance(timestamps, list) or quote is None:
        return []
    keys = ("open", "high", "low", "close", "volume")
    columns: dict[str, list[Any]] = {}
    for key in keys:
        column = quote.get(key)
        if not isinstance(column, list):
            return []
        columns[key] = column
    bars: list[tuple[datetime, dict[str, float | None]]] = []
    for index, stamp in enumerate(timestamps):
        epoch = _finite(stamp)
        close = _finite(columns["close"][index]) if index < len(columns["close"]) else None
        if epoch is None or close is None or close <= 0:
            continue
        row = {
            key: _finite(columns[key][index]) if index < len(columns[key]) else None for key in keys
        }
        row["close"] = close
        bars.append((datetime.fromtimestamp(int(epoch), tz=UTC), row))
    return bars


def _candles(
    instrument: Instrument, bars: list[tuple[datetime, dict[str, float | None]]]
) -> list[Candle]:
    candles: list[Candle] = []
    for stamp, row in bars:
        close = float(row["close"] or 0.0)
        candles.append(
            Candle(
                instrument=instrument,
                timeframe=Timeframe.D1,
                ohlc=OHLC(
                    open=_price(row["open"], fallback=close),
                    high=_price(row["high"], fallback=close),
                    low=_price(row["low"], fallback=close),
                    close=_price(close),
                ),
                volume=Quantity(value=Decimal(str(int(row["volume"] or 0)))),
                timestamp=stamp,
            )
        )
    return candles


def chart_url(
    base_url: str,
    symbol: str,
    *,
    range_: str | None = None,
    period: tuple[datetime, datetime] | None = None,
) -> str:
    query: dict[str, str] = {"interval": "1d"}
    if range_ is not None:
        query["range"] = range_
    else:
        begin, finish = period if period is not None else (datetime.now(UTC), datetime.now(UTC))
        query["period1"] = str(int(begin.timestamp()))
        query["period2"] = str(int(finish.timestamp()))
        query["events"] = "history"
    symbol_path = urllib.parse.quote(symbol, safe="")
    return f"{base_url.rstrip('/')}/v8/finance/chart/{symbol_path}?{urllib.parse.urlencode(query)}"


def search_url(base_url: str, symbol: str, *, news_count: int) -> str:
    """Yahoo's news search: one symbol per call, no quotes asked for."""
    query = urllib.parse.urlencode({"q": symbol, "newsCount": news_count, "quotesCount": 0})
    return f"{base_url.rstrip('/')}/v1/finance/search?{query}"


class YahooBroker:
    """Quotes, daily history and news from Yahoo.

    A quote is one chart call (``range=5d``: the last daily bar plus the
    regular-session OHLC), news is one search call per symbol. Every upstream
    call passes the ``chart`` budget first, so a local refusal never reaches
    Yahoo and never benches it. Caches and single-flight are process-wide:
    one Yahoo per process.
    """

    capabilities = CAPABILITIES

    def __init__(
        self,
        config: YahooConfig,
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._transport = transport or _urllib_transport
        self._clock = clock
        self._limiter = MultiBucketRateLimiter(
            default=RateLimitConfig(rate_per_second=5.0, capacity=10),
            buckets={"chart": RateLimitConfig(rate_per_second=5.0, capacity=10)},
            extra_windows={"chart": [(config.requests_per_minute, 60.0)]},
        )
        register_limiter(PROVIDER, self._limiter)
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def instrument(self, instrument_id: InstrumentId) -> Instrument | None:
        if str(instrument_id.exchange) != EXCHANGE:
            return None
        return _instrument(instrument_id)

    def get_quote(self, instrument: Instrument) -> Quote:
        symbol = self._symbol(instrument)
        key = f"{self._config.base_url}|quote|{symbol}"
        cached = _CACHE.get(key, self._clock())
        if cached is not None:
            return cast(Quote, cached)
        with _FLIGHT.lock(key):
            cached = _CACHE.get(key, self._clock())
            if cached is not None:
                return cast(Quote, cached)
            result = self._fetch(
                lambda base: chart_url(base, symbol, range_="5d"), parse=_quote_result
            )
            meta = _meta(result)
            price = _finite(meta.get("regularMarketPrice"))
            if price is None or price <= 0:
                raise YahooMalformed
            bars = _bars(result)
            last = bars[-1][1] if bars else None
            previous = bars[-2][1]["close"] if len(bars) > 1 else None
            prev_close = (
                _finite(meta.get("previousClose"))
                or _finite(meta.get("chartPreviousClose"))
                or _finite(previous)
            )
            market_time = _finite(meta.get("regularMarketTime"))
            quote = Quote(
                instrument=instrument,
                ltp=_price(price),
                prev_close=_price(prev_close) if prev_close is not None else None,
                volume=Quantity(value=Decimal(str(int(last["volume"]))))
                if last and last["volume"]
                else None,
                ohlc=OHLC(
                    open=_price(last["open"], fallback=price),
                    high=_price(last["high"], fallback=price),
                    low=_price(last["low"], fallback=price),
                    close=_price(last["close"], fallback=price),
                )
                if last
                else None,
                timestamp=(
                    datetime.fromtimestamp(int(market_time), tz=UTC)
                    if market_time is not None
                    else datetime.now(UTC)
                ),
                exchange=EXCHANGE,
                provider=PROVIDER,
            )
            _CACHE.put(key, quote, QUOTE_TTL_SECONDS, self._clock())
            return quote

    def history(
        self, instrument: Instrument, timeframe: Timeframe, start: datetime, end: datetime
    ) -> HistoricalSeries:
        if timeframe != Timeframe.D1:
            raise ValueError(f"unsupported timeframe: {timeframe.value}")
        symbol = self._symbol(instrument)
        key = f"{self._config.base_url}|history|{symbol}|{start.isoformat()}|{end.isoformat()}"
        cached = _CACHE.get(key, self._clock())
        if cached is not None:
            return cast(HistoricalSeries, cached)
        with _FLIGHT.lock(key):
            cached = _CACHE.get(key, self._clock())
            if cached is not None:
                return cast(HistoricalSeries, cached)
            result = self._fetch(
                lambda base: chart_url(base, symbol, period=(start, end)), parse=_chart_result
            )
            candles = [
                candle
                for candle in _candles(instrument, _bars(result))
                if start <= candle.timestamp <= end
            ][-MAX_BARS:]
            series = HistoricalSeries(
                instrument=instrument, timeframe=timeframe, candles=candles, start=start, end=end
            )
            _CACHE.put(key, series, HISTORY_TTL_SECONDS, self._clock())
            return series

    def get_news(
        self,
        instruments: Iterable[Instrument] | None = None,
        page_size: int | None = None,
    ) -> list[dict[str, Any]]:
        """News per instrument, in the shape broker news rows already return.

        Yahoo has no multi-symbol news search, so one call is made per symbol
        and every article is tagged with the instrument it was asked for. The
        fan-out runs inside a request budget (see
        :mod:`tradex_market_data.budget`): ``MAX_INSTRUMENTS`` symbols at a second
        each would outlast the caller's deadline and hold a shared request-pool
        worker long after it answered. Symbols the window could not reach are
        answered on the next poll from the cache the earlier ones landed in, so a
        spent window returns a short feed rather than nothing.
        """
        count = _news_count(page_size)
        rows: list[dict[str, Any]] = []
        served = 0
        with request_budget(REQUEST_BUDGET_SECONDS, self._clock):
            for instrument in instruments or ():
                try:
                    found = self._news(self._symbol(instrument), count)
                except BudgetExhaustedError:
                    # Discarding what the window already paid for is what made a
                    # 20-id poll 429 forever on a slow Yahoo: the head of the list
                    # expired before the tail was reached, so no poll ever served a
                    # feed. The fetched symbols are cached, so they answer this
                    # request and cost nothing on the next one.
                    if served == 0:
                        raise  # nothing fetched: the refusal is the whole verdict
                    break
                served += 1
                for row in found:
                    rows.append({**row, "instrument_id": instrument.instrument_id})
        return rows

    def _news(self, symbol: str, count: int) -> list[dict[str, Any]]:
        key = f"{self._config.base_url}|news|{symbol}|{count}"
        cached = _CACHE.get(key, self._clock())
        if cached is not None:
            return cast(list[dict[str, Any]], cached)
        with _FLIGHT.lock(key):
            cached = _CACHE.get(key, self._clock())
            if cached is not None:
                return cast(list[dict[str, Any]], cached)
            rows = self._fetch(
                lambda base: search_url(base, symbol, news_count=count),
                parse=_news_items,
                not_found=SEARCH_NOT_FOUND,
            )
            _CACHE.put(key, rows, NEWS_TTL_SECONDS, self._clock())
            return rows

    def _symbol(self, instrument: Instrument) -> str:
        if str(instrument.instrument_id.exchange) != EXCHANGE:
            raise InstrumentNotFoundError("unknown instrument")
        return str(instrument.instrument_id.underlying)

    def _fetch(
        self,
        build_url: Callable[[str], str],
        *,
        parse: Callable[[dict[str, Any]], Any],
        not_found: tuple[int, ...] = CHART_NOT_FOUND,
    ) -> Any:
        """query1, then query2 on any failure short of a not-found verdict.

        *parse* runs inside the same try, so a reply a host cannot read well
        moves to the second host instead of ending the request.

        The request budget is checked before *each* host, not once per symbol: an
        attempt that already spent its socket timeout is not worth a second one
        after the caller's deadline passed. A budget spent this way is a local
        refusal, so it raises ``BudgetExhaustedError`` rather than the outage
        *outcome* -- an upstream that is merely slow must not be benched for the
        request that outran it.
        """
        outcome: Exception | None = None
        budget = current_budget()
        for base in (self._config.base_url, self._config.fallback_base_url):
            if budget is not None and budget.spent():
                raise BudgetExhaustedError(
                    "yahoo request window spent", retry_after=budget.retry_after
                )
            self._acquire()
            try:
                _, body, _ = _request(self._transport, build_url(base), not_found=not_found)
                return parse(_json(body))
            except InstrumentNotFoundError:
                raise
            except SDKError as exc:
                # An outage or an unreadable reply says nothing about the symbol.
                outcome = exc
        raise outcome if outcome is not None else YahooUnavailable("yahoo unavailable")

    def _acquire(self) -> None:
        verdict = self._limiter.acquire_detail(BUDGET_CATEGORY)
        if not verdict.admitted:
            raise BudgetExhaustedError(
                "yahoo request budget spent", retry_after=verdict.retry_after
            )


def _instrument(instrument_id: InstrumentId) -> Instrument:
    return Instrument(
        instrument_id=instrument_id,
        symbol=instrument_id.underlying,
        exchange=ExchangeId.IDX,
        asset_class=AssetClass.INDEX,
        currency="USD",
    )


class YahooRuntime(BrokerRuntime[YahooBroker]):
    """The Yahoo adapter as a router-orderable runtime; exclusive, see ``BrokerRuntime``."""

    exclusive = True

    def instrument(self, instrument_id: InstrumentId) -> Instrument | None:
        if self.broker is None:
            return None
        return self.broker.instrument(instrument_id)

    def known(self, instrument_id: InstrumentId) -> bool:
        return self.instrument(instrument_id) is not None


def build_yahoo_runtime(
    config: YahooConfig,
    *,
    transport: Transport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> YahooRuntime | None:
    if not config.enabled:
        return None
    return YahooRuntime(
        PROVIDER, YahooBroker(config, transport=transport, clock=clock), clock=clock
    )
