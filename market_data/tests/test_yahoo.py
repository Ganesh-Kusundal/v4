"""Yahoo price/history source behind ``YH:`` instrument ids."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from gateway_support import (
    FakeBroker,
    FakeClock,
    LiveTransportBlocked,
    compat_app,
    gateway_config,
    index,
)
from tradex_domain.enums import Timeframe
from tradex_domain.errors import InstrumentNotFoundError
from tradex_domain.rate_limiting import clear_registered_limiters
from tradex_domain.value_objects import InstrumentId
from tradex_market_data import budget
from tradex_market_data import yahoo as yahoo_module
from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.directory import InstrumentDirectory, parse_canonical
from tradex_market_data.errors import (
    BadRequest,
    BudgetExhausted,
    CapabilityUnsupported,
    GatewayError,
    NoHealthyBroker,
    UnsupportedTimeframe,
)
from tradex_market_data.errors import (
    InstrumentNotFound as NotFound,
)
from tradex_market_data.expired import ExpiredService
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.hub import LiveHub
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.feed.snapshots import QuoteSnapshots
from tradex_market_data.history import HistoryService
from tradex_market_data.news import MIXED_SOURCES, NewsService
from tradex_market_data.quotes import ChainService, DepthService, QuoteService
from tradex_market_data.yahoo import YahooBroker, YahooConfig, YahooRuntime

_AAPL = "YH:AAPL"
_GSPC = "YH:^GSPC"
_MARKET_TIME = int(datetime(2026, 11, 20, tzinfo=UTC).timestamp())
_START = datetime(2026, 11, 18, tzinfo=UTC)
_END = datetime(2026, 11, 20, tzinfo=UTC)
_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/AAPL"
_QUOTE_URL = f"{_CHART}?interval=1d&range=5d"
_WINDOW = {"from": "2026-11-18T00:00:00Z", "to": "2026-11-20T00:00:00Z"}

Reply = tuple[Any, Any, dict[str, str]]


def chart_body(*, price: float = 224.8, prev_close: float = 223.1, bars: int = 3) -> dict:
    """A trimmed Yahoo v8 chart reply: ``meta`` plus ``bars`` daily bars, oldest first.

    The close ramp repeats every eight bars so a long series stays positive.
    """
    closes = [round(price - 0.5 * ((bars - 1 - index) % 8), 2) for index in range(bars)]
    opens = [round(value - 0.1, 2) for value in closes]
    highs = [round(value + 0.4, 2) for value in closes]
    lows = [round(value - 0.4, 2) for value in closes]
    timestamps = [_MARKET_TIME - 86400 * (bars - 1 - index) for index in range(bars)]
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": "AAPL",
                        "regularMarketPrice": price,
                        "regularMarketTime": _MARKET_TIME,
                        "previousClose": prev_close,
                        "currency": "USD",
                    },
                    "timestamp": timestamps,
                    "indicators": {
                        "quote": [
                            {
                                "open": opens,
                                "high": highs,
                                "low": lows,
                                "close": closes,
                                "volume": [51234567] * bars,
                            }
                        ]
                    },
                }
            ],
            "error": None,
        }
    }


def ok() -> Reply:
    """The scripted reply for a call that should succeed."""
    return 200, chart_body(), {}


class FakeYahooHTTP:
    """Transport double: scripted (status, body, headers) replies plus a per-call record.

    A scripted ``status`` that is an exception instance is raised, as a real
    transport raises on a timeout or a reset connection.
    """

    def __init__(
        self,
        body: Any | None = None,
        status: int = 200,
        clock: FakeClock | None = None,
        delay: float = 0.0,
        **headers: str,
    ) -> None:
        self.body = chart_body() if body is None else body
        self.status = status
        self.headers = dict(headers)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.block: threading.Event | None = None
        # A provider that spends *delay* seconds of *clock* on every answer.
        self._clock = clock
        self._delay = delay
        self._lock = threading.Lock()
        self._per_host: dict[str, list[Reply]] = {}
        self._seen: dict[str, int] = {}

    def script(self, host: str, *replies: Reply) -> None:
        """Calls to *host* get one reply per call in order; the last one repeats."""
        self._per_host[host] = list(replies)

    def fail_after(self, host: str, reply: Reply, *, good: int = 1) -> None:
        """Script *host*: the valid chart *good* times, then *reply* from then on."""
        self.script(host, *[ok() for _ in range(good)], reply)

    @staticmethod
    def _resolve(reply: Reply) -> Reply:
        status, body, headers = reply
        if isinstance(status, BaseException):
            raise status
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode()
        return status, body, headers

    def __call__(self, url: str, headers: dict[str, str]) -> Reply:
        if self.block is not None:
            assert self.block.wait(timeout=10)
        with self._lock:
            self.calls.append((url, dict(headers)))
            if self._clock is not None and self._delay:
                self._clock.advance(self._delay)  # the seconds this answer took
            host = next((name for name in self._per_host if name in url), None)
            if host is None:
                return self._resolve((self.status, self.body, dict(self.headers)))
            self._seen[host] = seen = self._seen.get(host, 0) + 1
            replies = self._per_host[host]
            return self._resolve(replies[min(seen, len(replies)) - 1])


def _runtime(http: FakeYahooHTTP | None = None, clock: FakeClock | None = None, **overrides: Any):
    clock = clock or FakeClock()
    http = http or FakeYahooHTTP()
    values: dict[str, Any] = {"enabled": True, "base_url": "https://query1.finance.yahoo.com"}
    values.update(overrides)
    broker = YahooBroker(YahooConfig(**values), transport=http, clock=clock)
    return YahooRuntime("yahoo", broker, clock=clock), http, clock


def _wired(http: FakeYahooHTTP | None = None, clock: FakeClock | None = None, **overrides: Any):
    runtime, http, clock = _runtime(http, clock, **overrides)
    runtimes = {"yahoo": runtime}
    directory = InstrumentDirectory(runtimes, clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)
    snapshots = QuoteSnapshots(ttl=1.0, max_stale=30.0, clock=clock)
    return SimpleNamespace(
        runtime=runtime,
        broker=runtime.broker,
        http=http,
        clock=clock,
        runtimes=runtimes,
        directory=directory,
        router=router,
        quotes=QuoteService(directory, router, snapshots=snapshots, clock=clock),
        history=HistoryService(directory, router, clock=clock),
        news=NewsService(directory, router),
    )


def _urls(wired: Any) -> list[str]:
    return [url for url, _ in wired.http.calls]


def _app(
    runtimes: dict[str, BrokerRuntime] | None = None,
    *,
    enabled: bool = True,
    http: FakeYahooHTTP | None = None,
    **overrides: Any,
):
    """An app wired by ``_wire`` with a fake transport so nothing touches the network."""
    transport = http or FakeYahooHTTP()
    app = compat_app(
        runtimes if runtimes is not None else {},
        config=gateway_config(**overrides),
        yahoo_config=YahooConfig(enabled=enabled, base_url="https://query1.finance.yahoo.com"),
        yahoo_transport=transport,
    )
    return app, transport


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch):
    # The adapter's caches are process-wide; each test starts with empty ones.
    monkeypatch.setattr(yahoo_module, "_CACHE", TTLCache(maxsize=4096))
    monkeypatch.setattr(yahoo_module, "_FLIGHT", SingleFlight())
    clear_registered_limiters()
    yield
    clear_registered_limiters()


# ------------------------------------------------------------------ ids


@pytest.mark.parametrize(
    "text",
    [
        "YH:AAPL",
        "YH:^GSPC",
        "YH:BTC-USD",
        "YH:USDINR=X",
        "YH:CL=F",
        "YH:BRK-B",
        "YH:ABCDEFGHIJKLMNOPQRSTUVWX",
    ],
)
def test_parse_accepts_yahoo_ids(text: str):
    parsed = parse_canonical(text)
    assert str(parsed) == text
    assert parsed.exchange == "YH"
    assert parsed.underlying == text[3:]


@pytest.mark.parametrize(
    "text",
    [
        "YH:",
        "YH:AAPL/US",
        "YH:A B",
        "YH:AAPL|INE121A01024",
        "YH:ABCDEFGHIJKLMNOPQRSTUVWXY",  # 25 chars
        "YH:AAPL\x00",
    ],
)
def test_parse_rejects_bad_yahoo_symbols(text: str):
    with pytest.raises(NotFound) as excinfo:
        parse_canonical(text)
    assert excinfo.value.status == 404


def test_yahoo_id_resolves_to_an_instrument_only_through_the_yahoo_runtime():
    assert parse_canonical("YH:AAPL").asset_class.value == "INDEX"
    resolved = _wired().directory.resolve("YH:AAPL")
    assert str(resolved.instrument_id) == "YH:AAPL"
    assert resolved.instrument.symbol == "AAPL"
    assert resolved.instrument.currency == "USD"
    assert resolved.brokers == ("yahoo",)


# ------------------------------------------------------------------ quote


def test_quote_maps_the_yahoo_payload():
    wired = _wired()
    payload = wired.quotes.quote(_AAPL)
    assert payload == {
        "instrument": "YH:AAPL",
        "ltp": 224.8,
        "bid": None,
        "ask": None,
        "volume": 51234567.0,
        "oi": None,
        "prev_close": 223.1,
        "ohlc": {"open": 224.7, "high": 225.2, "low": 224.4, "close": 224.8},
        "ts": _MARKET_TIME * 1000,
        "broker": "yahoo",
        "source": "yahoo",
        "stale": False,
    }
    assert list(payload) == [
        "instrument", "ltp", "bid", "ask", "volume", "oi", "prev_close", "ohlc", "ts",
        "broker", "source", "stale",
    ]
    assert _urls(wired) == [_QUOTE_URL]
    headers = wired.http.calls[0][1]
    assert headers["User-Agent"] == yahoo_module.USER_AGENT
    assert headers["User-Agent"].startswith("Mozilla/5.0")


def test_quote_prev_close_falls_back_to_the_chart_previous_close():
    body = chart_body()
    del body["chart"]["result"][0]["meta"]["previousClose"]
    body["chart"]["result"][0]["meta"]["chartPreviousClose"] = 219.9
    wired = _wired(FakeYahooHTTP(body))
    assert wired.quotes.quote(_AAPL)["prev_close"] == 219.9


def test_quote_is_cached_for_the_ttl():
    wired = _wired()
    first = wired.quotes.quote(_AAPL)
    second = wired.quotes.quote(_AAPL)
    assert len(wired.http.calls) == 1
    assert first["ltp"] == second["ltp"] == 224.8
    wired.clock.advance(61.0)
    wired.quotes.quote(_AAPL)
    assert len(wired.http.calls) == 2


def test_quote_is_cached_across_services():
    http = FakeYahooHTTP()
    one = _wired(http).quotes
    two = _wired(http).quotes
    one.quote(_AAPL)
    two.quote(_AAPL)
    assert len(http.calls) == 1  # process-wide: a second service shares the adapter's cache


def test_quote_is_single_flight_under_concurrency():
    http = FakeYahooHTTP()
    http.block = threading.Event()
    wired = _wired(http)
    results: list[dict] = []
    errors: list[BaseException] = []

    def call() -> None:
        try:
            results.append(wired.quotes.quote(_AAPL))
        except BaseException as exc:  # noqa: BLE001 - reported by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=call) for _ in range(6)]
    for thread in threads:
        thread.start()
    time.sleep(0.1)
    http.block.set()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert len(results) == 6
    assert len(http.calls) == 1


def test_quote_falls_back_to_query2():
    http = FakeYahooHTTP()
    http.script("query1", (503, {}, {}))
    wired = _wired(http)
    assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    assert [url.split("/")[2] for url in _urls(wired)] == [
        "query1.finance.yahoo.com",
        "query2.finance.yahoo.com",
    ]
    assert _urls(wired)[1].startswith("https://query2.finance.yahoo.com/v8/finance/chart/AAPL?")


def test_quotes_batch_maps_each_yahoo_id():
    wired = _wired()
    batch = wired.quotes.quotes([_AAPL, _GSPC])
    assert set(batch["quotes"]) == {_AAPL, _GSPC}
    assert batch["errors"] == {}
    assert sorted(url.split("chart/")[1].split("?")[0] for url in _urls(wired)) == [
        "%5EGSPC",
        "AAPL",
    ]


def test_quotes_batch_keeps_errors_per_instrument():
    wired = _wired()
    batch = wired.quotes.quotes([_AAPL, "YH:NOPE/OK"])
    assert _AAPL in batch["quotes"]
    assert batch["errors"]["YH:NOPE/OK"]["code"] == "instrument_not_found"


def test_a_batch_of_yahoo_ids_is_capped_like_the_broker_fallback():
    """The model accepts 500 ids and each Yahoo id is a serial call: cap the loop."""
    wired = _wired()
    quotes = QuoteService(wired.directory, wired.router, 2)
    batch = quotes.quotes([_AAPL, _GSPC, "YH:MSFT"])
    assert set(batch["quotes"]) == {_AAPL, _GSPC}
    assert batch["errors"]["YH:MSFT"]["code"] == "capability_not_supported"
    assert len(wired.http.calls) == 2  # the refused ids cost nothing upstream


def test_a_slow_yahoo_batch_stops_at_the_window_and_not_the_count():
    """A count cap of 25 ids is ~250 s of worker when each id can take two hosts.

    Revert modes, both observed: drop the ``request_budget`` binding in
    ``_quotes_from_sources`` and the fan-out is unbounded (six quotes, six
    upstream calls, 36 s of clock), so the first assertion fails; drop only the
    per-id ``window.spent()`` refusal and the ids are still stopped by the
    transport deadline, but the *service* no longer owns the refusal, which the
    message assertion pins. Nothing here benches Yahoo, because a spent window is
    the gateway's arithmetic and not the source's outage.
    """
    clock = FakeClock()
    http = FakeYahooHTTP(clock=clock, delay=6.0)
    wired = _wired_all_caps(http, clock)
    quotes = QuoteService(wired.directory, wired.router, 5, clock=clock)
    ids = [f"YH:S{slot}" for slot in range(6)]

    started = clock.now
    batch = quotes.quotes(ids)

    assert set(batch["quotes"]) == {"YH:S0", "YH:S1", "YH:S2"}
    assert len(http.calls) == 3  # the refused ids cost nothing upstream
    assert clock.now - started <= budget.REQUEST_BUDGET_SECONDS + 6.0
    assert batch["errors"]["YH:S3"]["code"] == "budget_exhausted"
    assert batch["errors"]["YH:S4"]["code"] == "budget_exhausted"
    assert "window spent" in batch["errors"]["YH:S3"]["message"]
    # Past the count cap the answer stays the capability refusal, not a timeout.
    assert batch["errors"]["YH:S5"]["code"] == "capability_not_supported"
    assert wired.yahoo.health.snapshot()["quotes"]["available"] is True
    assert [event for event in wired.events if "failure" in event] == []
    assert wired.dhan.calls == [] and wired.upstox.calls == []


def test_quote_for_a_yh_id_rejects_a_broker_param():
    wired = _wired()
    with pytest.raises(BadRequest):
        wired.quotes.quote(_AAPL, "upstox")
    with pytest.raises(BadRequest):
        wired.history.history(_AAPL, "1d", _START, _END, broker="upstox")
    assert wired.http.calls == []


# ------------------------------------------------------------------ history


def test_history_maps_bars_and_coverage():
    wired = _wired()
    result = wired.history.history(_GSPC, "1d", _START, _END)
    assert result["instrument"] == _GSPC
    assert result["timeframe"] == "1d"
    assert result["source"] == "yahoo"
    assert result["broker"] == "yahoo"
    assert result["degraded"] is False
    assert result["bars"] == [
        {
            "t": (_MARKET_TIME - 2 * 86400) * 1000,
            "o": 223.7,
            "h": 224.2,
            "l": 223.4,
            "c": 223.8,
            "v": 51234567.0,
        },
        {
            "t": (_MARKET_TIME - 86400) * 1000,
            "o": 224.2,
            "h": 224.7,
            "l": 223.9,
            "c": 224.3,
            "v": 51234567.0,
        },
        {
            "t": _MARKET_TIME * 1000,
            "o": 224.7,
            "h": 225.2,
            "l": 224.4,
            "c": 224.8,
            "v": 51234567.0,
        },
    ]
    assert result["coverage"] == {
        "from": _START.isoformat(),
        "to": _END.isoformat(),
        "requested": 3,
        "returned": 3,
        "complete": True,
        "truncated": False,
    }
    assert list(result) == [
        "instrument",
        "timeframe",
        "source",
        "broker",
        "bars",
        "coverage",
        "degraded",
        "cached",
    ]
    assert "%5EGSPC" in _urls(wired)[0]
    assert wired.http.calls[0][1]["User-Agent"] == yahoo_module.USER_AGENT


def test_history_to_bound_is_respected():
    wired = _wired()
    wired.history.history(_AAPL, "1d", _START, _END)
    params = dict(part.split("=", 1) for part in _urls(wired)[0].split("?", 1)[1].split("&"))
    assert int(params["period2"]) == int(_END.timestamp())
    assert int(params["period1"]) == int(_START.timestamp())
    assert params["interval"] == "1d"
    assert params["events"] == "history"


def test_history_is_cached_for_ten_minutes():
    wired = _wired()
    wired.history.history(_AAPL, "1d", _START, _END)
    wired.history.history(_AAPL, "1d", _START, _END)
    assert len(wired.http.calls) == 1
    wired.clock.advance(601.0)
    wired.history.history(_AAPL, "1d", _START, _END)
    assert len(wired.http.calls) == 2


@pytest.mark.parametrize("timeframe", ["1m", "5m", "30m", "1h"])
def test_history_rejects_other_timeframes(timeframe: str):
    wired = _wired()
    with pytest.raises(UnsupportedTimeframe) as excinfo:
        wired.history.history(_AAPL, timeframe, _START, _END)
    assert excinfo.value.status == 422
    assert wired.http.calls == []


def test_history_is_capped_at_5000_bars():
    runtime, _, _ = _runtime(FakeYahooHTTP(chart_body(bars=5100)))
    instrument = runtime.instrument(InstrumentId.index("YH", "AAPL"))
    start = _END - timedelta(days=5100)
    series = runtime.broker.history(instrument, Timeframe.D1, start, _END)
    assert len(series.candles) == 5000
    assert series.candles[-1].timestamp.timestamp() == _MARKET_TIME  # the newest are kept


def test_history_accepts_a_ten_year_window_in_one_call():
    wired = _wired()
    start = _END - timedelta(days=3650)
    assert wired.history.history(_AAPL, "1d", start, _END)["source"] == "yahoo"
    assert len(wired.http.calls) == 1


def test_a_25_year_yahoo_window_costs_one_chart_call():
    """The bound is enforced before the fan-out: no ~7-call chunking, no oversized reply."""
    wired = _wired()
    clipped = _END - timedelta(days=3650)
    result = wired.history.history(_AAPL, "1d", _END - timedelta(days=25 * 365), _END)
    assert len(wired.http.calls) == 1
    assert len(result["bars"]) <= yahoo_module.MAX_BARS
    assert datetime.fromisoformat(result["coverage"]["from"]) == clipped
    params = dict(part.split("=", 1) for part in _urls(wired)[0].split("?", 1)[1].split("&"))
    assert int(params["period1"]) == int(clipped.timestamp())  # the bound travels upstream too


@pytest.mark.parametrize(
    "body",
    [
        {"chart": {"result": [{"meta": {"symbol": "AAPL"}}]}},
        {"chart": {"result": [{"timestamp": [], "indicators": {"quote": [{}]}}]}},
        {
            "chart": {
                "result": [{"timestamp": [1, 2], "indicators": {"quote": [{"close": [None, 0]}]}}]
            }
        },
        # A column Yahoo serves as an object instead of a list (an error block in
        # the place of the series) is not a bar column: no bars, no crash.
        {
            "chart": {
                "result": [
                    {
                        "timestamp": [1, 2],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [1.0, 2.0],
                                    "high": [1.0, 2.0],
                                    "low": [1.0, 2.0],
                                    "close": [1.0, 2.0],
                                    "volume": {"error": "not a series"},
                                }
                            ]
                        },
                    }
                ]
            }
        },
    ],
)
def test_history_serves_no_bars_for_an_empty_chart(body: dict):
    wired = _wired(FakeYahooHTTP(body))
    result = wired.history.history(_AAPL, "1d", _START, _END)
    assert result["bars"] == []
    assert result["coverage"]["complete"] is False


def test_history_skips_bars_without_a_finite_close():
    body = chart_body(bars=3)
    quote = body["chart"]["result"][0]["indicators"]["quote"][0]
    quote["close"] = [223.8, None, 224.8]
    quote["volume"] = [1, 2, None]
    quote["high"] = [None, None, None]
    quote["low"] = [None, None, None]
    wired = _wired(FakeYahooHTTP(body))
    result = wired.history.history(_AAPL, "1d", _START, _END)
    assert [bar["c"] for bar in result["bars"]] == [223.8, 224.8]
    assert [bar["v"] for bar in result["bars"]] == [1.0, 0.0]
    # A missing high/low falls back to the close, as the reference fetcher does.
    assert result["bars"][0]["h"] == 223.8 and result["bars"][0]["l"] == 223.8


def test_history_uses_the_unadjusted_close():
    body = chart_body(bars=2)
    body["chart"]["result"][0]["indicators"]["adjclose"] = [{"adjclose": [1.0, 1.0]}]
    wired = _wired(FakeYahooHTTP(body))
    result = wired.history.history(_AAPL, "1d", _START, _END)
    assert [bar["c"] for bar in result["bars"]] == [224.3, 224.8]


# ------------------------------------------------------------------ errors


def test_http_429_is_rate_limited_with_cooldown_and_retry_after():
    http = FakeYahooHTTP(status=429, body={}, **{"Retry-After": "42"})
    wired = _wired(http)
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 503
    assert excinfo.value.retry_after == 42.0
    assert _urls(wired) == [_QUOTE_URL, _QUOTE_URL.replace("query1", "query2")]
    snapshot = wired.runtime.health.snapshot()["quotes"]
    assert snapshot["available"] is False
    assert snapshot["cooldown_seconds"] == 42.0
    assert snapshot["last_error"] == "YahooRateLimited"


def test_a_huge_retry_after_header_is_clamped_before_it_benches_the_source():
    """Yahoo's word is bounded by the router's clamp, on the cooldown and the wire.

    ``Retry-After: 100000`` would otherwise bench the only ``YH:`` source for ~28 h
    and tell every caller to come back in ~28 h.
    """
    wired = _wired(FakeYahooHTTP(status=429, body={}, **{"Retry-After": "100000"}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.retry_after == 300.0
    snapshot = wired.runtime.health.snapshot()["quotes"]
    assert snapshot["available"] is False
    assert snapshot["cooldown_seconds"] == 300.0
    assert snapshot["last_error"] == "YahooRateLimited"


def test_http_429_without_retry_after_defaults_to_sixty_seconds():
    wired = _wired(FakeYahooHTTP(status=429, body={}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.retry_after == 60.0
    assert wired.runtime.health.snapshot()["quotes"]["cooldown_seconds"] == 60.0


def test_cooldown_blocks_further_upstream_calls_until_it_expires():
    http = FakeYahooHTTP()
    http.script("query1", (429, {}, {"Retry-After": "5"}), ok())
    http.script("query2", (429, {}, {"Retry-After": "5"}))
    wired = _wired(http)
    with pytest.raises(NoHealthyBroker):
        wired.quotes.quote(_AAPL)
    wired.clock.advance(1.0)
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.retry_after == 4.0
    assert len(wired.http.calls) == 2  # one attempt per host, none while cooling down
    wired.clock.advance(5.0)
    assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    assert wired.runtime.health.snapshot()["quotes"]["available"] is True


def test_http_5xx_is_unavailable_and_serves_the_stale_last_good_value():
    http = FakeYahooHTTP()
    http.fail_after("query1", (502, {}, {}))
    http.script("query2", (502, {}, {}))
    wired = _wired(http)
    assert wired.quotes.quote(_AAPL)["stale"] is False
    wired.clock.advance(61.0)
    stale = wired.quotes.quote(_AAPL)
    assert stale["stale"] is True
    assert stale["ltp"] == 224.8
    assert stale["age_seconds"] == 61.0
    assert len(wired.http.calls) == 3  # query1 then query2, once
    snapshot = wired.runtime.health.snapshot()["quotes"]
    assert snapshot["available"] is False
    assert snapshot["cooldown_seconds"] == 30.0
    assert snapshot["last_error"] == "YahooUnavailable"
    assert wired.quotes.quote(_AAPL)["stale"] is True  # the bench costs no call
    assert len(wired.http.calls) == 3


def test_a_failure_without_a_last_good_value_is_a_503():
    wired = _wired(FakeYahooHTTP(status=503, body={}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 503
    assert excinfo.value.retry_after == 30.0


def test_a_429_too_serves_the_stale_last_good_value():
    http = FakeYahooHTTP()
    http.fail_after("query1", (429, {}, {"Retry-After": "90"}))
    http.script("query2", (429, {}, {"Retry-After": "90"}))
    wired = _wired(http)
    wired.quotes.quote(_AAPL)
    wired.clock.advance(61.0)
    assert wired.quotes.quote(_AAPL)["stale"] is True
    assert wired.quotes.quote(_AAPL, allow_stale=True)["stale"] is True


def test_stale_is_served_for_a_day_and_no_longer():
    http = FakeYahooHTTP()
    http.fail_after("query1", (502, {}, {}))
    http.script("query2", (502, {}, {}))
    wired = _wired(http)
    wired.quotes.quote(_AAPL)
    wired.clock.advance(23 * 3600.0)
    assert wired.quotes.quote(_AAPL)["stale"] is True
    wired.clock.advance(2 * 3600.0)
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL, allow_stale=True)
    assert excinfo.value.status == 503


def test_network_timeout_is_unavailable():
    http = FakeYahooHTTP()
    http.script("query1", (TimeoutError("slow"), {}, {}))
    http.script("query2", (TimeoutError("slow"), {}, {}))
    wired = _wired(http)
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.retry_after == 30.0
    assert len(wired.http.calls) == 2


def test_a_network_error_on_query1_falls_back_to_query2():
    http = FakeYahooHTTP()
    http.script("query1", (ConnectionError("reset"), {}, {}))
    wired = _wired(http)
    assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    assert len(wired.http.calls) == 2


@pytest.mark.parametrize("status", [200, 404])
def test_unknown_symbol_is_not_found_without_a_second_host(status: int):
    body = {"chart": {"result": None, "error": {"code": "Not Found", "description": "delisted"}}}
    wired = _wired(FakeYahooHTTP(body, status=status))
    with pytest.raises(NotFound) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 404
    assert excinfo.value.message == "unknown instrument"
    assert "delisted" not in excinfo.value.message
    assert len(wired.http.calls) == 1
    assert wired.runtime.health.snapshot()["quotes"]["available"] is True


@pytest.mark.parametrize(
    "body", [{"chart": "nope"}, {"chart": {"result": [{"meta": "x"}]}}, [], {"foo": 1}, b"not-json"]
)
def test_malformed_response_is_unavailable(body: Any):
    wired = _wired(FakeYahooHTTP(body))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 503
    assert excinfo.value.retry_after == 30.0
    assert wired.runtime.health.snapshot()["quotes"]["last_error"] == "YahooMalformed"
    assert len(wired.http.calls) == 2  # a bad reply moves to the second host


def test_the_broker_object_refuses_a_non_yahoo_instrument():
    runtime, http, _ = _runtime()
    nifty = index()
    with pytest.raises(InstrumentNotFoundError):
        runtime.broker.get_quote(nifty)
    with pytest.raises(InstrumentNotFoundError):
        runtime.broker.history(nifty, Timeframe.D1, _START, _END)
    assert http.calls == []


# ------------------------------------------------------------------ rate limit


def test_the_61st_request_in_a_minute_is_refused_locally():
    http = FakeYahooHTTP()
    wired = _wired(http)  # default: 60 requests per minute
    for _ in range(60):
        wired.clock.advance(61.0)  # past the quote cache; the limiter window runs on real time
        assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    assert len(wired.http.calls) == 60
    wired.clock.advance(61.0)
    with pytest.raises(BudgetExhausted) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 429
    assert 0 < excinfo.value.retry_after <= 60
    assert len(wired.http.calls) == 60


def test_a_local_refusal_neither_reaches_yahoo_nor_benches_it():
    http = FakeYahooHTTP()
    wired = _wired(http, requests_per_minute=1)
    assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    wired.clock.advance(61.0)
    with pytest.raises(BudgetExhausted):
        wired.quotes.quote(_AAPL)
    assert len(wired.http.calls) == 1
    snapshot = wired.runtime.health.snapshot()["quotes"]
    assert snapshot["available"] is True
    assert snapshot["consecutive_failures"] == 0


def test_history_shares_the_quote_budget():
    wired = _wired(requests_per_minute=2)
    wired.quotes.quote(_AAPL)
    wired.clock.advance(61.0)
    wired.history.history(_GSPC, "1d", _START, _END)
    wired.clock.advance(61.0)
    with pytest.raises(BudgetExhausted):
        wired.quotes.quote(_AAPL)
    assert len(wired.http.calls) == 2


# ------------------------------------------------------------------ isolation


def test_a_broker_id_never_reaches_yahoo_and_a_yh_id_never_reaches_a_broker():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    yahoo, http, clock = _runtime()
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
        "yahoo": yahoo,
    }
    directory = InstrumentDirectory(runtimes, clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock)
    quotes = QuoteService(directory, router)
    history = HistoryService(directory, router, clock=clock)

    quotes.quote("IDX:NIFTY")
    history.history("IDX:NIFTY", "1d", _START, _END)
    assert http.calls == []  # a broker id never asks Yahoo
    assert [call[0] for call in upstox.calls] == ["get_quote", "history"]
    assert dhan.calls == []  # a healthy first broker means no failover, and no Yahoo either

    quotes.quote(_AAPL)
    quotes.quotes([_GSPC, "IDX:NIFTY"])
    history.history(_GSPC, "1d", _START, _END)
    assert [url.split("chart/")[1].split("?")[0] for url, _ in http.calls] == [
        "AAPL",
        "%5EGSPC",
        "%5EGSPC",
    ]
    for broker in (dhan, upstox):
        for call in broker.calls:
            assert all("YH" not in str(part) for part in call)
            assert all("AAPL" not in str(part) for part in call)
            assert all("GSPC" not in str(part) for part in call)
    assert [call[0] for call in upstox.calls] == ["get_quote", "history", "quote_batch"]
    assert dhan.calls == []  # a broker that was never asked was never offered a Yahoo id either

    resolved = directory.resolve(_AAPL)
    assert resolved.brokers == ("yahoo",)
    assert resolved.source == "yahoo"
    assert resolved.per_broker == {"dhan": None, "upstox": None, "yahoo": resolved.instrument}
    nifty = directory.resolve("IDX:NIFTY")
    assert nifty.brokers == ("dhan", "upstox")
    assert nifty.source is None
    assert nifty.per_broker["yahoo"] is None


def _wired_all_caps(http: FakeYahooHTTP | None = None, clock: FakeClock | None = None):
    """Every service over two brokers plus the exclusive source, with counters."""
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    yahoo, http, clock = _runtime(http, clock)
    events: list[str] = []
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
        "yahoo": yahoo,
    }
    directory = InstrumentDirectory(runtimes, clock=clock)
    router = MarketDataRouter(gateway_config(), runtimes, clock=clock, on_event=events.append)
    quotes = QuoteService(directory, router, clock=clock)
    return SimpleNamespace(
        directory=directory,
        router=router,
        http=http,
        clock=clock,
        events=events,
        yahoo=yahoo,
        dhan=dhan,
        upstox=upstox,
        quotes=quotes,
        history=HistoryService(directory, router, clock=clock),
        depth=DepthService(directory, router),
        chains=ChainService(directory, router, quotes),
        expired=ExpiredService(directory, router),
        news=NewsService(directory, router),
    )


#: A broker instrument with ``broker=yahoo``: the source cannot serve it.
_MIS_PINNED = [
    ("quotes", "quotes", lambda w: w.quotes.quotes(["NSE:RELIANCE", "IDX:NIFTY"], "yahoo")),
    (
        "history",
        "history",
        lambda w: w.history.history("IDX:NIFTY", "1d", _START, _END, broker="yahoo"),
    ),
    ("depth", "depth", lambda w: w.depth.depth("IDX:NIFTY", 5, "yahoo")),
    ("chain", "chain", lambda w: w.chains.option_chain("IDX:NIFTY", "2026-12-25", broker="yahoo")),
    ("futures", "chain", lambda w: w.chains.futures("IDX:NIFTY", "yahoo")),
    (
        "expired-options",
        "expired",
        lambda w: w.expired.option_contracts("IDX:NIFTY", "2026-12-25", "yahoo"),
    ),
    (
        "expired-candles",
        "expired",
        lambda w: w.expired.candles(
            "NSE:TCS", "day", date(2026, 1, 1), date(2026, 2, 1), "yahoo"
        ),
    ),
    ("news", "news", lambda w: w.news.news(["NSE:RELIANCE"], "yahoo", None)),
]


@pytest.mark.parametrize(
    ("subject", "capability", "call"),
    _MIS_PINNED,
    ids=[row[0] for row in _MIS_PINNED],
)
def test_a_broker_id_pinned_to_the_exclusive_source_is_a_400(
    subject: str, capability: str, call
):
    """A caller's mismatched pin is its own verdict, not an outage of a healthy source."""
    wired = _wired_all_caps()
    with pytest.raises(BadRequest) as excinfo:
        call(wired)
    assert excinfo.value.status == 400, subject
    assert excinfo.value.code == "invalid_request"
    assert wired.http.calls == []  # zero upstream calls
    assert wired.dhan.calls == [] and wired.upstox.calls == []
    assert wired.events == []  # no broker_failures_total for a caller's mistake
    assert wired.yahoo.health.available(capability, wired.clock())  # and no bench


#: The same mismatch at the service surface the deleted ``/v1/*`` routes
#: called (wave 4c slimmed the compat router to health/brokers/news; the
#: verdicts below are the services' own ``GatewayError`` status/code, which
#: is what the routes rendered).
_MIS_PINNED_SURFACES = [
    ("quotes", lambda app: app.state.quotes.quotes(["NSE:RELIANCE", "IDX:NIFTY"], "yahoo")),
    ("quote", lambda app: app.state.quotes.quote("IDX:NIFTY", "yahoo")),
    (
        "history",
        lambda app: app.state.history.history("IDX:NIFTY", "1d", _START, _END, broker="yahoo"),
    ),
    ("depth", lambda app: app.state.depth.depth("IDX:NIFTY", 5, "yahoo")),
    (
        "option-chain",
        lambda app: app.state.chains.option_chain("IDX:NIFTY", "2026-12-25", broker="yahoo"),
    ),
    ("futures", lambda app: app.state.chains.futures("IDX:NIFTY", "yahoo")),
    (
        "expired/options",
        lambda app: app.state.expired.option_contracts("IDX:NIFTY", "2026-12-25", "yahoo"),
    ),
    (
        "expired/futures",
        lambda app: app.state.expired.future_contracts("IDX:NIFTY", "2026-12-25", "yahoo"),
    ),
    (
        "expired/candles",
        lambda app: app.state.expired.candles(
            "NSE:TCS", "day", date(2026, 1, 1), date(2026, 2, 1), "yahoo"
        ),
    ),
    ("news", lambda app: app.state.news.news(["NSE:RELIANCE"], "yahoo")),
]


@pytest.mark.parametrize(
    ("surface", "call"),
    _MIS_PINNED_SURFACES,
    ids=[row[0] for row in _MIS_PINNED_SURFACES],
)
def test_the_surface_refuses_a_broker_id_pinned_to_yahoo(surface, call):
    upstox = FakeBroker("upstox")
    http = FakeYahooHTTP()
    app, _ = _app({"upstox": BrokerRuntime("upstox", upstox)}, http=http)
    with pytest.raises(GatewayError) as excinfo:
        call(app)
    assert excinfo.value.status == 400, surface
    assert excinfo.value.code == "invalid_request"
    assert http.calls == []
    assert [
        call_ for call_ in upstox.calls if call_ != ("close",)
    ] == []  # shutdown aside, untouched


#: A broker pin on a ``YH:`` id, per surface. The source is refused for a capability
#: it does not declare before the pin is ever consulted, so depth, chain and the two
#: expired reads answer 422 while the source's own capabilities answer 400. Both
#: verdicts are the gateway's, and neither of them asks Yahoo or the pinned broker.
_UNSUPPORTED = "capability_not_supported"  # spelled once, it is the verdict of five rows

_MIS_PINNED_SOURCE_SURFACES = [
    ("quote", lambda app: app.state.quotes.quote("YH:AAPL", "dhan"), 400, "invalid_request"),
    (
        "history",
        lambda app: app.state.history.history("YH:AAPL", "1d", _START, _END, broker="dhan"),
        400,
        "invalid_request",
    ),
    ("news", lambda app: app.state.news.news(["YH:AAPL"], "dhan"), 400, "invalid_request"),
    ("depth", lambda app: app.state.depth.depth("YH:AAPL", 5, "dhan"), 422, _UNSUPPORTED),
    (
        "option-chain",
        lambda app: app.state.chains.option_chain("YH:AAPL", "2026-12-25", broker="dhan"),
        422,
        _UNSUPPORTED,
    ),
    ("futures", lambda app: app.state.chains.futures("YH:AAPL", "dhan"), 422, _UNSUPPORTED),
    (
        "expired/options",
        lambda app: app.state.expired.option_contracts("YH:AAPL", "2026-12-25", "dhan"),
        422,
        _UNSUPPORTED,
    ),
    (
        "expired/futures",
        lambda app: app.state.expired.future_contracts("YH:AAPL", "2026-12-25", "dhan"),
        422,
        _UNSUPPORTED,
    ),
]


@pytest.mark.parametrize(
    ("surface", "call", "status", "code"),
    _MIS_PINNED_SOURCE_SURFACES,
    ids=[row[0] for row in _MIS_PINNED_SOURCE_SURFACES],
)
def test_the_surface_refuses_a_broker_pin_on_a_source_id(surface, call, status, code):
    dhan = FakeBroker("dhan")
    http = FakeYahooHTTP()
    app, _ = _app({"dhan": BrokerRuntime("dhan", dhan)}, http=http)
    with pytest.raises(GatewayError) as excinfo:
        call(app)
    assert excinfo.value.status == status, surface
    assert excinfo.value.code == code
    assert http.calls == []  # a broker's pin never asked the source for anything
    assert [call_ for call_ in dhan.calls if call_ != ("close",)] == []


def test_the_surface_refuses_a_mis_pinned_history_batch_per_item():
    """The batch answers with an envelope per request, never one verdict for the group.

    ``HistoryService.batch`` reads a per-item ``broker`` and turns a ``GatewayError``
    into that item's error, but the body model carried no such field, so a pin typed
    into a batch request was dropped before the service saw it and the item was served
    by whichever broker the primary order chose. Both directions are refused here, and
    the unpinned request in the same group is still served.
    """
    dhan = FakeBroker("dhan")
    http = FakeYahooHTTP()
    app, _ = _app({"dhan": BrokerRuntime("dhan", dhan)}, http=http)
    window = {"from_": "2026-11-06T09:15:00Z", "to": "2026-11-06T09:16:00Z"}
    pinned_to_source, unpinned, pinned_to_broker = app.state.history.batch(
        [
            {"instrument_id": "IDX:NIFTY", "timeframe": "1d", "broker": "yahoo", **window},
            {"instrument_id": "IDX:NIFTY", "timeframe": "1d", **window},
            {"instrument_id": "YH:AAPL", "timeframe": "1d", "broker": "dhan", **window},
        ]
    )
    assert pinned_to_source["instrument_id"] == "IDX:NIFTY"
    assert pinned_to_source["error"]["code"] == "invalid_request"
    assert pinned_to_broker["instrument_id"] == "YH:AAPL"
    assert pinned_to_broker["error"]["code"] == "invalid_request"
    assert "error" not in unpinned, unpinned  # the group is not held hostage
    assert http.calls == []


def test_a_mis_pinned_batch_is_refused_at_the_batch_entry():
    """Both pinning directions, and the batch's own verdict on the first of them.

    ``POST /v1/quotes`` has no instrument of its own to route, so the first
    broker-side id speaks for the group — ``QuoteService.quotes`` calls
    ``directory.route(broker_ids[0], broker)`` before any upstream call. Pin that
    group to the exclusive Yahoo source and the whole request is a 400, as a mixed
    ``/v1/news`` request already is. Remove that line and the same call reaches
    ``router.call`` with ``preferred="yahoo"``, asks a broker-only ``quote_batch`` of
    Yahoo, benches the healthy source for the ``AttributeError`` and answers from
    Dhan — a 200 where the caller deserves to be told its pin is impossible.

    The reverse direction is per item: the ``YH:`` id in a broker-pinned batch gets
    its own 400 verdict and is never fetched, while the broker id is still served.
    """
    wired = _wired_all_caps()
    with pytest.raises(BadRequest) as excinfo:
        wired.quotes.quotes([_AAPL, "NSE:RELIANCE"], "yahoo")
    assert excinfo.value.status == 400
    assert wired.http.calls == []  # refused before a socket was opened
    assert "broker_failures_total" not in wired.events
    assert wired.yahoo.health.snapshot()["quotes"]["available"] is True  # not benched

    batch = wired.quotes.quotes([_AAPL, "NSE:RELIANCE"], "dhan")
    assert set(batch["quotes"]) == {"NSE:RELIANCE"}
    assert batch["errors"][_AAPL]["code"] == "invalid_request"
    assert wired.http.calls == []  # Yahoo was never asked for a broker-pinned request
    assert "broker_failures_total" not in wired.events  # nor benched for one


#: Every spelling of one pin, for the tests that walk a surface with them.
_PIN_SPELLINGS = ("DHAN", " Dhan ", "dhan")
_SOURCE_SPELLINGS = ("YAHOO", " Yahoo ", "yahoo")


def test_a_mixed_case_pin_to_the_source_still_serves_a_yh_id():
    """``?broker=YAHOO`` on a ``YH:`` id names the only thing serving it.

    Compared verbatim, the caller's capitalization is a different broker, and a
    legitimate request is 400 ``invalid_request``.
    """
    dhan = FakeBroker("dhan")
    app, http = _app({"dhan": BrokerRuntime("dhan", dhan)})
    for spelling in _SOURCE_SPELLINGS:
        payload = app.state.quotes.quote("YH:AAPL", spelling)
        assert payload["broker"] == "yahoo", spelling
    assert http.calls  # the source was asked, every time
    assert [call for call in dhan.calls if call != ("close",)] == []  # and no peer


def test_a_mixed_case_pin_to_the_source_is_refused_on_a_broker_id():
    """``?broker=Yahoo`` on an ``NSE:`` id is the mismatch the route already refuses.

    Without the normalized lookup the name misses ``_runtimes``, the guard no-ops,
    and the request is served by a broker the caller did not pin.
    """
    for call in (
        lambda w: w.quotes.quote("IDX:NIFTY", "Yahoo"),
        lambda w: w.quotes.quotes(["NSE:RELIANCE", "IDX:NIFTY"], " YAHOO "),
        lambda w: w.history.history("IDX:NIFTY", "1d", _START, _END, broker="YAHOO"),
        lambda w: w.depth.depth("IDX:NIFTY", 5, "Yahoo"),
        lambda w: w.chains.option_chain("IDX:NIFTY", "2026-12-25", broker="YAHOO"),
        lambda w: w.chains.futures("IDX:NIFTY", "Yahoo"),
        lambda w: w.expired.option_contracts("IDX:NIFTY", "2026-12-25", "YAHOO"),
        lambda w: w.expired.candles("NSE:TCS", "day", date(2026, 1, 1), date(2026, 2, 1), "Yahoo"),
        lambda w: w.news.news(["NSE:RELIANCE"], "YAHOO", None),
    ):
        wired = _wired_all_caps()
        with pytest.raises(BadRequest) as excinfo:
            call(wired)
        assert excinfo.value.status == 400
        assert wired.http.calls == []  # never silently served by a peer
        assert wired.dhan.calls == [] and wired.upstox.calls == []
        assert wired.events == []


def test_a_mixed_case_broker_pin_selects_that_broker():
    """A pin the router cannot find is dropped, and the primary answers instead.

    ``order`` looks ``preferred`` up in the runtimes dict verbatim, so `` DHAN ``
    fell through to the capability's primary: the caller was served by a broker it
    did not ask for and the payload named the wrong one.
    """
    wired = _wired_all_caps()
    assert wired.quotes.quote("IDX:NIFTY")["broker"] == "upstox"  # the quotes primary
    for spelling in _PIN_SPELLINGS:
        assert wired.quotes.quote("IDX:NIFTY", spelling)["broker"] == "dhan", spelling

    wired.dhan.expired_candles = lambda *_a: ["dhan-row"]
    wired.upstox.expired_candles = lambda *_a: ["upstox-row"]
    pinned = wired.expired.candles(
        "NSE:TCS", "day", date(2026, 1, 1), date(2026, 2, 1), " UPSTOX "
    )
    assert pinned["broker"] == "upstox"  # the pin asked, not the primary it would drop to


def test_a_mixed_case_pin_names_the_lot_size_of_that_broker():
    """Contract metadata is looked up by the same normalized name as the read."""
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    dhan.registry.lot_sizes["NSE:RELIANCE"] = 250
    upstox.registry.lot_sizes["NSE:RELIANCE"] = 500
    directory = InstrumentDirectory(
        {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", upstox),
        }
    )
    assert directory.lot_size("NSE:RELIANCE", " UPSTOX ") == 500
    assert directory.lot_size("NSE:RELIANCE", "dhan") == 250
    # ``FakeRegistry`` answers with the tick block once one exists, so the lot
    # assertions go first and the tick pair reads its own field.
    dhan.registry.tick_sizes["NSE:RELIANCE"] = 0.025
    upstox.registry.tick_sizes["NSE:RELIANCE"] = 0.05
    assert directory.tick_size("NSE:RELIANCE", "Upstox") == 0.05


@pytest.mark.parametrize("capability", ["depth", "chain", "expired", "live"])
def test_a_yh_id_is_unsupported_for_every_other_capability(capability: str):
    wired = _wired()
    with pytest.raises(CapabilityUnsupported) as excinfo:
        wired.directory.resolve(_AAPL, capability=capability)
    assert excinfo.value.status == 422
    assert wired.http.calls == []


def test_a_yh_id_over_the_live_hub_is_rejected_without_touching_a_broker():
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")
    yahoo, http, clock = _runtime()
    runtimes = {
        "dhan": BrokerRuntime("dhan", dhan, clock=clock),
        "upstox": BrokerRuntime("upstox", upstox, clock=clock),
        "yahoo": yahoo,
    }
    directory = InstrumentDirectory(runtimes, clock=clock)
    config = gateway_config()
    hub = LiveHub(config, MarketDataRouter(config, runtimes, clock=clock), directory, runtimes)

    async def scenario() -> dict:
        hub.add_client("c1", asyncio.get_running_loop(), asyncio.Queue(), asyncio.Queue())
        return hub.subscribe("c1", [_AAPL], "quote", 5)

    try:
        ack = asyncio.run(scenario())
    finally:
        hub.stop()
    assert ack["instruments"] == []
    assert _AAPL in ack["errors"]
    assert dhan.quote_sub_calls == 0 and upstox.quote_sub_calls == 0
    assert http.calls == []


def test_the_live_capability_tuple_is_what_refuses_yh():
    """The WS refusal above is this tuple's doing, so the tuple is the contract.

    ``LiveHub.subscribe`` resolves with ``capability="live"`` and the stream surface
    carries no ``broker=`` pin, so neither ``route()`` nor ``refuse_exclusive()`` runs:
    the only thing keeping a ``YH:`` id out of the fan-out is that Yahoo does not
    declare "live". Adding the word opens both directions — a broker's instrument to
    Yahoo's transport, and a ``YH:`` id into the feed a broker is asked to stream — so
    it is refused here by name rather than left as one word in a tuple.
    """
    assert "live" not in yahoo_module.CAPABILITIES
    assert YahooBroker.capabilities == yahoo_module.CAPABILITIES


# ------------------------------------------------------------------ disabled


def test_disabled_yahoo_hides_yh_ids_and_the_runtime():
    app, http = _app(enabled=False)
    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:AAPL")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "instrument_not_found"
    with TestClient(app) as client:
        assert client.get("/v1/brokers").json()["brokers"] == []
    assert http.calls == []


def test_disabled_yahoo_leaves_the_brokers_untouched():
    app, _ = _app({"dhan": BrokerRuntime("dhan", FakeBroker("dhan"))}, enabled=False)
    assert app.state.quotes.quote("IDX:NIFTY")["broker"] == "dhan"
    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:AAPL")
    assert excinfo.value.status == 404
    with TestClient(app) as client:
        assert [row["name"] for row in client.get("/v1/brokers").json()["brokers"]] == ["dhan"]


# ------------------------------------------------------------------ app wiring


def test_an_injected_yahoo_runtime_is_the_one_that_answers():
    """``compat_app`` keeps the Yahoo runtime a caller injected, instead of replacing it.

    Nothing is set on ``app.state`` here on purpose. The wiring used to assign its own
    runtime over this key, and one built without an injected transport carries the
    module's real one — an app that looks fake in a test and opens live sockets anyway.
    """
    runtime, http, _clock = _runtime()
    app = compat_app({"yahoo": runtime}, config=gateway_config())
    with TestClient(app) as client:
        brokers = client.get("/v1/brokers").json()["brokers"]
    payload = app.state.quotes.quote("YH:AAPL")
    assert payload["broker"] == "yahoo"
    assert app.state.runtimes["yahoo"] is runtime
    assert [row["name"] for row in brokers] == ["yahoo"]
    assert len(http.calls) == 1  # the injected runtime's transport, once


def test_a_runtime_built_without_a_fake_transport_refuses_to_leave_the_process():
    """The autouse guard, proven on the runtime the wiring builds by itself.

    This is the shape the reviewer's probes fell into: an app with no
    ``yahoo_transport``, whose runtime therefore carries the module's real transport.
    The refusal has to survive the gateway's own catch-alls, which is why it is a
    ``BaseException`` — an ``Exception`` would be folded into a 503 by ``router.call``
    and the suite would stay green up to the first real rate limit.
    """
    app = compat_app(
        {},
        config=gateway_config(),
        yahoo_config=YahooConfig(enabled=True, base_url="https://transport.invalid"),
    )
    runtime = app.state.runtimes["yahoo"]
    assert runtime is not None and runtime.available
    instrument = runtime.instrument(parse_canonical(_AAPL))
    assert instrument is not None
    with pytest.raises(LiveTransportBlocked):
        runtime.broker.get_quote(instrument)


def test_yahoo_is_listed_with_capabilities_and_budget():
    app, _ = _app()
    with TestClient(app) as client:
        row = next(r for r in client.get("/v1/brokers").json()["brokers"] if r["name"] == "yahoo")
        assert row["available"] is True
        assert row["error"] is None
        assert row["capabilities"] == ["quotes", "history", "news"]
        assert row["budget"]["chart"] == {
            "admitted": 0,
            "paced": 0,
            "refused": 0,
            "windows": [{"limit": 60, "window_seconds": 60.0, "used": 0, "retry_after": 0.0}],
        }
        assert app.state.quotes.quote("YH:AAPL")["broker"] == "yahoo"
        surfaces = client.get("/v1/brokers").json()["brokers"]
        row = next(r for r in surfaces if r["name"] == "yahoo")
        assert row["budget"]["chart"]["admitted"] == 1
        assert row["budget"]["chart"]["windows"][0]["used"] == 1
        health = next(r for r in client.get("/v1/health").json()["brokers"] if r["name"] == "yahoo")
        assert health["health"]["quotes"]["available"] is True
        assert health["budget"]["chart"]["admitted"] == 1


def test_yahoo_quote_and_history_over_services():
    """The former ``/v1/quote|quotes|history|depth`` routes' service payloads.

    Wave 4c slimmed the compat router to health/brokers/news, so these
    assertions now run against the services the routes called, which return
    the same payloads the routes rendered.
    """
    app, _ = _app()
    quote = app.state.quotes.quote("YH:AAPL")
    assert quote == {
        "instrument": "YH:AAPL",
        "ltp": 224.8,
        "bid": None,
        "ask": None,
        "volume": 51234567.0,
        "oi": None,
        "prev_close": 223.1,
        "ohlc": {"open": 224.7, "high": 225.2, "low": 224.4, "close": 224.8},
        "ts": _MARKET_TIME * 1000,
        "broker": "yahoo",
        "source": "yahoo",
        "stale": False,
    }

    batch = app.state.quotes.quotes(["YH:AAPL"])
    assert batch["quotes"]["YH:AAPL"]["ltp"] == 224.8
    assert batch["errors"] == {}

    mixed = app.state.quotes.quotes(["YH:AAPL", "YH:NOPE/OK"])
    assert mixed["errors"]["YH:NOPE/OK"]["code"] == "instrument_not_found"

    bars = app.state.history.history_wire("YH:^GSPC", "1d", _START, _END)
    assert list(bars) == [
        "instrument",
        "timeframe",
        "source",
        "broker",
        "bars",
        "coverage",
        "degraded",
        "cached",
    ]
    assert bars["instrument"] == "YH:^GSPC"
    assert bars["timeframe"] == "1d"
    assert bars["source"] == "yahoo"
    assert bars["broker"] == "yahoo"
    assert bars["bars"][-1] == {
        "t": _MARKET_TIME * 1000,
        "o": 224.7,
        "h": 225.2,
        "l": 224.4,
        "c": 224.8,
        "v": 51234567.0,
    }
    assert bars["coverage"] == {
        "from": "2026-11-18T00:00:00+00:00",
        "to": "2026-11-20T00:00:00+00:00",
        "requested": 3,
        "returned": 3,
        "complete": True,
        "truncated": False,
    }

    with pytest.raises(GatewayError) as excinfo:
        app.state.history.history_wire("YH:AAPL", "5m", _START, _END)
    assert excinfo.value.status == 422
    assert excinfo.value.code == "unsupported_timeframe"

    with pytest.raises(GatewayError) as excinfo:
        app.state.depth.depth("YH:AAPL")
    assert excinfo.value.status == 422
    assert excinfo.value.code == "capability_not_supported"

    # A symbol outside the id alphabet is refused by the parser, before routing.
    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:NOPE_OK!")
    assert excinfo.value.status == 404
    assert excinfo.value.code == "instrument_not_found"

    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:AAPL", "upstox")
    assert excinfo.value.status == 400
    assert excinfo.value.code == "invalid_request"


def test_yahoo_requests_do_not_consume_broker_budget():
    dhan = FakeBroker("dhan")
    app, _ = _app({"dhan": BrokerRuntime("dhan", dhan)})
    assert app.state.quotes.quote("YH:AAPL")["broker"] == "yahoo"
    bars = app.state.history.history_wire("YH:AAPL", "1d", _START, _END)
    assert bars["broker"] == "yahoo"
    assert [call for call in dhan.calls if call[0] != "close"] == []


# ``test_yahoo_runtime_is_closed_on_shutdown`` was deleted at wave 4c: the
# standalone compat app closed its runtimes on lifespan shutdown, but the
# core app's lifespan stops only the hub/executors/session — the Yahoo
# runtime ``wire_compat_state`` builds has no closer. Restoring that close
# (and this test) is an INT follow-up, flagged in the 4c wiring report;
# asserting the old behaviour here would be testing a surface that no
# longer exists.


def test_yahoo_config_from_env():
    cfg = YahooConfig.from_env(
        {
            "YAHOO_ENABLED": "false",
            "YAHOO_BASE_URL": "https://q1.test",
            "YAHOO_REQUESTS_PER_MINUTE": "5",
        }
    )
    assert cfg == YahooConfig(enabled=False, base_url="https://q1.test", requests_per_minute=5)
    assert cfg.fallback_base_url == "https://q1.test"  # no query1 to replace: no fallback
    default = YahooConfig.from_env({})
    assert default == YahooConfig(enabled=True, base_url="https://query1.finance.yahoo.com")
    assert default.fallback_base_url == "https://query2.finance.yahoo.com"
    assert default.requests_per_minute == 60
    assert YahooConfig.from_env({"YAHOO_ENABLED": "1"}).enabled is True
    assert YahooConfig.from_env({"YAHOO_REQUESTS_PER_MINUTE": "garbage"}).requests_per_minute == 60
    assert YahooConfig.from_env({"YAHOO_REQUESTS_PER_MINUTE": "0"}).requests_per_minute == 60


def test_yahoo_runtime_declares_itself_exclusive():
    runtime, _, _ = _runtime()
    assert runtime.exclusive is True
    assert BrokerRuntime("dhan", FakeBroker("dhan")).exclusive is False


def test_every_upstream_request_carries_the_browser_agent():
    http = FakeYahooHTTP()
    http.script("query1", (503, {}, {}), ok())
    wired = _wired(http)
    wired.quotes.quote(_AAPL)
    wired.history.history(_GSPC, "1d", _START, _END)
    assert [url.split("/")[2] for url, _ in wired.http.calls] == [
        "query1.finance.yahoo.com",
        "query2.finance.yahoo.com",  # the fallback host is a real host, not a skipped one
        "query1.finance.yahoo.com",
    ]
    for _, headers in wired.http.calls:
        assert headers["User-Agent"] == yahoo_module.USER_AGENT


# ------------------------------------------------------------------ news


def article(
    link: str = "https://finance.yahoo.com/news/reliance-jumps",
    *,
    ident: str = "a1b2",
    title: str = "Reliance jumps on an earnings beat",
    publisher: str = "Reuters",
    when: int = _MARKET_TIME,
    tickers: list[str] | None = None,
) -> dict:
    """One Yahoo search ``news`` row: epoch seconds, ``link``, ``relatedTickers``."""
    return {
        "id": ident,
        "title": title,
        "publisher": publisher,
        "link": link,
        "providerPublishTime": when,
        "relatedTickers": tickers if tickers is not None else ["RELIANCE.NS"],
    }


def search_body(*rows: Any) -> dict:
    """A trimmed ``/v1/finance/search`` reply: news rows, no quotes asked for."""
    return {"query": "RELIANCE.NS", "news": list(rows), "quotes": [], "newsCount": len(rows)}


def _search_params(wired: Any, needle: str = "query1") -> list[dict[str, str]]:
    """The query string of every search call made, in call order."""
    return [
        dict(pair.split("=", 1) for pair in url.split("?", 1)[1].split("&"))
        for url, _ in wired.http.calls
        if needle in url and "/v1/finance/search" in url
    ]


def test_news_maps_a_search_row_onto_the_broker_item_shape():
    wired = _wired(FakeYahooHTTP(search_body(article())))
    out = wired.news.news([_AAPL])
    assert out == {
        "items": [
            {
                "id": "a1b2",
                "heading": "Reliance jumps on an earnings beat",
                "article_link": "https://finance.yahoo.com/news/reliance-jumps",
                "publisher": "Reuters",
                "published_time": _MARKET_TIME * 1000,  # epoch ms, as Upstox rows are
                "related_tickers": ["RELIANCE.NS"],
                "instruments": ["YH:AAPL"],
            }
        ],
        "broker": "yahoo",
    }
    assert list(out["items"][0]) == [
        "id", "heading", "article_link", "publisher", "published_time", "related_tickers",
        "instruments",
    ]
    assert _urls(wired) == [
        "https://query1.finance.yahoo.com/v1/finance/search?q=AAPL&newsCount=10&quotesCount=0"
    ]
    assert wired.http.calls[0][1]["User-Agent"] == yahoo_module.USER_AGENT


def test_news_asks_once_per_instrument_and_folds_a_shared_article():
    shared = article(link="https://finance.yahoo.com/news/market-rally")
    http = FakeYahooHTTP()
    http.script("q=AAPL", (200, search_body(shared, article(ident="aapl-only")), {}))
    http.script("q=MSFT", (200, search_body(shared), {}))
    out = _wired(http).news.news([_AAPL, "YH:MSFT"])
    assert sorted(url.split("q=")[1].split("&")[0] for url, _ in http.calls) == ["AAPL", "MSFT"]
    assert [item["instruments"] for item in out["items"]] == [
        ["YH:AAPL", "YH:MSFT"],
        ["YH:AAPL"],
    ]
    assert [item["id"] for item in out["items"]] == ["a1b2", "aapl-only"]
    assert out["broker"] == "yahoo"


def test_news_is_cached_per_symbol_and_page_size_for_120_seconds():
    wired = _wired(FakeYahooHTTP(search_body(article())))
    assert len(wired.news.news([_AAPL])["items"]) == 1
    assert len(wired.news.news([_AAPL])["items"]) == 1
    assert len(wired.http.calls) == 1  # the second request is served from the cache
    assert len(wired.news.news([_GSPC])["items"]) == 1
    assert len(wired.http.calls) == 2  # another symbol is another key
    wired.news.news([_AAPL], page_size=5)
    assert len(wired.http.calls) == 3  # another page size is another key
    wired.news.news([_AAPL], page_size=10)
    assert len(wired.http.calls) == 3  # the default and an explicit 10 are the same request
    wired.clock.advance(119.0)
    wired.news.news([_AAPL])
    assert len(wired.http.calls) == 3  # 119 s old is still cache
    wired.clock.advance(2.0)
    wired.news.news([_AAPL])
    assert len(wired.http.calls) == 4


@pytest.mark.parametrize("page_size", [None, 3, 50])
def test_page_size_is_the_news_count_capped_at_20(page_size: int | None):
    wired = _wired(FakeYahooHTTP(search_body()))
    wired.news.news([_AAPL], page_size=page_size)
    params = _search_params(wired)[0]
    assert params["newsCount"] == str(min(page_size or 10, 20))
    assert params["quotesCount"] == "0"
    assert params["q"] == "AAPL"


@pytest.mark.parametrize(
    "row",
    [
        {"id": "x1", "link": "https://a.test", "providerPublishTime": _MARKET_TIME},
        {"id": "x2", "title": "   ", "link": "https://a.test"},
        {"id": "x3", "title": "No link at all"},
        {"id": "x4", "title": "Not a web link", "link": "ftp://a.test/story"},
        {"id": "x5", "title": "Relative link", "link": "/news/story"},
        "junk",
        None,
    ],
)
def test_a_row_without_a_title_or_an_http_link_is_dropped(row: Any):
    wired = _wired(FakeYahooHTTP(search_body(row, article())))
    items = wired.news.news([_AAPL])["items"]
    assert [item["article_link"] for item in items] == [
        "https://finance.yahoo.com/news/reliance-jumps"
    ]


def test_a_publish_stamp_is_scaled_only_inside_a_plausible_window():
    """Yahoo stamps some search rows in seconds and others in milliseconds.

    Scaling either blindly shipped a year-56,974 ``published_time`` that sorts
    first, so one such row pushed the real headlines down the feed, and a float
    too large to scale raised ``OverflowError`` inside the parse -- not an
    ``SDKError``, so the router benched a healthy source for 5 s with a traceback
    instead of dropping one display field.
    """
    rows = [
        article(ident="seconds", link="https://finance.yahoo.com/a"),  # epoch seconds
        article(ident="millis", link="https://finance.yahoo.com/b", when=1_733_290_000_000),
        article(ident="absurd", link="https://finance.yahoo.com/c", when=1e306),
        article(ident="far", link="https://finance.yahoo.com/d", when=5_000_000_000_000),
    ]
    wired = _wired(FakeYahooHTTP(search_body(*rows)))
    items = wired.news.news([_AAPL])["items"]
    # Only the two stamps inside the window survive: an unreadable or implausible
    # stamp drops the row, it does not ship it undated.
    assert [item["id"] for item in items] == ["seconds", "millis"]
    assert [item["published_time"] for item in items] == [
        _MARKET_TIME * 1000,
        1_733_290_000_000,
    ]
    assert wired.runtime.health.snapshot()["news"]["available"] is True  # nothing benched


@pytest.mark.parametrize(
    "when",
    [0, -1, None, "not a date", 1e306, 5_000_000_000_000],
)
def test_a_row_with_an_unusable_publish_stamp_is_dropped(when: Any):
    """No item leaves the gateway with ``published_time: null``.

    The stamp is the feed's sort key. ``news.py`` can only order a null as epoch 0,
    and the app's ``normalizeIsoTimestamp(null)``, returns *now* and re-sorts
    newest-first, so an undated row Yahoo served would be pinned above every real
    headline the caller asked for. A row the provider cannot date is not keyable, and
    a row without a headline or a link is already dropped for the same reason.
    """
    row = article(ident="undated", link="https://finance.yahoo.com/undated")
    if when is None:
        row.pop("providerPublishTime")
    else:
        row["providerPublishTime"] = when
    wired = _wired(FakeYahooHTTP(search_body(row, article())))
    items = wired.news.news([_AAPL])["items"]
    assert [item["id"] for item in items] == ["a1b2"]
    assert all(item["published_time"] is not None for item in items)
    assert wired.runtime.health.snapshot()["news"]["available"] is True  # nothing benched


@pytest.mark.parametrize("rows", [[], None])
def test_a_symbol_without_stories_answers_no_items_not_an_error(rows: Any):
    wired = _wired(FakeYahooHTTP({"query": "NOPE", "news": rows, "quotes": []}))
    assert wired.news.news(["YH:NOPE"]) == {"items": [], "broker": "yahoo"}
    assert len(wired.http.calls) == 1
    assert wired.runtime.health.snapshot()["news"]["available"] is True


def test_news_falls_back_to_query2_and_serves_the_reply():
    http = FakeYahooHTTP()
    http.script("query1", (ConnectionError("reset"), {}, {}))
    http.script("query2", (200, search_body(article()), {}))
    wired = _wired(http)
    assert wired.news.news([_AAPL])["items"][0]["id"] == "a1b2"
    assert [url.split("/")[2] for url, _ in wired.http.calls] == [
        "query1.finance.yahoo.com",
        "query2.finance.yahoo.com",
    ]


def test_news_http_429_is_rate_limited_with_the_stated_wait():
    wired = _wired(FakeYahooHTTP(status=429, body={}, **{"Retry-After": "17"}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.news.news([_AAPL])
    assert excinfo.value.status == 503
    assert excinfo.value.retry_after == 17.0
    assert len(wired.http.calls) == 2  # one attempt per host
    snapshot = wired.runtime.health.snapshot()["news"]
    assert snapshot["available"] is False
    assert snapshot["last_error"] == "YahooRateLimited"


def test_news_http_5xx_is_unavailable_with_a_thirty_second_wait():
    wired = _wired(FakeYahooHTTP(status=502, body={}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.news.news([_AAPL])
    assert excinfo.value.status == 503
    assert excinfo.value.retry_after == 30.0
    assert wired.runtime.health.snapshot()["news"]["last_error"] == "YahooUnavailable"


def test_a_rejected_news_query_is_unavailable_and_not_a_missing_symbol():
    """A search 400 refuses the query: it must not read as "no such symbol"."""
    wired = _wired(FakeYahooHTTP(status=400, body={}))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.news.news([_AAPL])
    assert excinfo.value.status == 503
    assert wired.runtime.health.snapshot()["news"]["last_error"] == "YahooUnavailable"
    assert len(wired.http.calls) == 2  # both hosts: the symbol was never in question


def test_a_chart_400_still_reads_as_an_unknown_symbol():
    """The chart endpoint answers a symbol it does not list with 400 as often as 404."""
    wired = _wired(FakeYahooHTTP(status=400, body={}))
    with pytest.raises(NotFound) as excinfo:
        wired.quotes.quote(_AAPL)
    assert excinfo.value.status == 404
    assert len(wired.http.calls) == 1  # a verdict is not retried on the second host

    # The same verdict per instrument on the batch path, which is where reading it as
    # an outage would cost the request: an unavailable source retries both hosts and
    # benches the runtime, so one symbol Yahoo does not list would take the ids beside
    # it down with it instead of answering them.
    batched = _wired(FakeYahooHTTP(status=400, body={}))
    out = batched.quotes.quotes([_AAPL, "YH:MSFT"])
    assert out["quotes"] == {}
    assert set(out["errors"]) == {_AAPL, "YH:MSFT"}
    assert {item["code"] for item in out["errors"].values()} == {"instrument_not_found"}
    assert len(batched.http.calls) == 2  # one call per id, no second host, no retry
    assert batched.runtime.health.snapshot()["quotes"]["available"] is True


def test_a_reply_that_is_not_a_search_reply_is_unavailable():
    body = {"finance": {"errors": [{"code": "Bad Request", "description": "nope"}]}}
    wired = _wired(FakeYahooHTTP(body))
    with pytest.raises(NoHealthyBroker) as excinfo:
        wired.news.news([_AAPL])
    assert excinfo.value.status == 503
    assert "Bad Request" not in excinfo.value.message
    assert wired.runtime.health.snapshot()["news"]["last_error"] == "YahooMalformed"
    assert len(wired.http.calls) == 2  # a bad reply moves to the second host


def test_news_shares_the_rate_window_with_quotes():
    http = FakeYahooHTTP()
    http.script("/v8/finance/chart", ok())
    http.script("/v1/finance/search", (200, search_body(article()), {}))
    wired = _wired(http, requests_per_minute=2)
    assert wired.news.news([_AAPL])["items"][0]["id"] == "a1b2"
    wired.clock.advance(121.0)
    assert wired.quotes.quote(_AAPL)["ltp"] == 224.8
    wired.clock.advance(121.0)
    with pytest.raises(BudgetExhausted) as excinfo:
        wired.news.news(["YH:MSFT"])
    assert excinfo.value.status == 429
    assert len(wired.http.calls) == 2  # a local refusal costs no upstream call


def test_a_slow_news_fan_out_answers_the_symbols_it_fetched_and_benches_nothing():
    """A slow Yahoo cannot hold a request-pool worker past the news budget.

    Thirty sequential searches at a second each outlasted the route's deadline:
    the caller got 503 "request timed out" while the worker kept going, and a
    couple of app polls could occupy the shared pool that /v1/quote, /v1/history
    and /v1/portfolio run on.
    """
    clock = FakeClock()
    http = FakeYahooHTTP(search_body(article()), clock=clock, delay=6.0)
    wired = _wired(http, clock)
    started = clock.now
    out = wired.news.news(["YH:AAPL", "YH:MSFT", "YH:GOOG", "YH:NVDA", "YH:TSLA"])
    assert len(http.calls) == 3  # stopped at the bound instead of fetching all five
    assert clock.now - started <= budget.REQUEST_BUDGET_SECONDS + 6.0
    assert [item["instruments"] for item in out["items"]] == [
        ["YH:AAPL", "YH:GOOG", "YH:MSFT"]
    ]  # the three the window paid for, not a 429 that serves none of the five
    assert wired.runtime.health.available("news", clock.now)  # nothing was benched


def test_a_news_fan_out_that_served_nothing_still_answers_429():
    """Partial answers a fan-out that made progress, not one that made none.

    This is the guard that item 2's fix did not swallow the verdict: the first
    symbol spends the whole window on a timing-out host, so there is no payload to
    answer with and the caller still gets 429 with the budget as its wait. Reverted
    to the pre-budget code this fails twice: query2 is opened as well (a second 16 s
    timeout, so the worker answers at 32 s), and the raised error is the recorded
    outage -- 503 ``NoHealthyBroker`` with Yahoo benched, not ``BudgetExhausted``.
    """
    clock = FakeClock()
    timeout = TimeoutError("read timed out")
    http = FakeYahooHTTP(search_body(article()), clock=clock, delay=16.0)
    http.script("query1", (timeout, {}, {}))
    http.script("query2", (timeout, {}, {}))
    wired = _wired(http, clock)
    with pytest.raises(BudgetExhausted) as excinfo:
        wired.news.news(["YH:AAPL", "YH:MSFT"])
    assert excinfo.value.status == 429  # a spent local window, not an outage
    assert excinfo.value.retry_after == budget.REQUEST_BUDGET_SECONDS
    assert len(http.calls) == 1  # the second host is not opened past the window either
    assert wired.runtime.health.available("news", clock.now)


def test_a_spent_news_budget_never_opens_a_second_host():
    """The budget bounds the transport loop, not only the loop between symbols.

    ``_news`` refused the next *symbol* once the window was spent, but ``_fetch``
    then tried query1 and query2 with no check of its own, each with the 10 s
    socket timeout -- so the last symbol the window permitted could still add two
    timeouts (~35 s of a request-pool worker) after the caller had been answered
    503. Here every host times out: the request must stop after the one attempt
    the budget still allowed. Reverting the check in ``_fetch`` makes this fail
    twice: a fourth call (query2 for the third symbol) and 24 s elapsed instead
    of 18 s.
    """
    clock = FakeClock()
    timeout = TimeoutError("read timed out")
    http = FakeYahooHTTP(search_body(article()), clock=clock, delay=6.0)
    # Two symbols fit the window, then every host spends a socket timeout on nothing.
    http.script(
        "query1",
        (200, search_body(article()), {}),
        (200, search_body(article(ident="b2", link="https://finance.yahoo.com/news/b2")), {}),
        (timeout, {}, {}),
    )
    http.script("query2", (timeout, {}, {}))
    wired = _wired(http, clock)
    started = clock.now
    out = wired.news.news(["YH:AAPL", "YH:MSFT", "YH:GOOG"])
    assert len(http.calls) == 3  # query1 three times; query2 was never worth a timeout
    assert clock.now - started <= budget.REQUEST_BUDGET_SECONDS + 6.0  # one attempt, not two
    assert [item["id"] for item in out["items"]] == ["a1b2", "b2"]  # answered, not 503
    assert wired.runtime.health.available("news", clock.now)  # a slow host is not an outage


def test_a_20_id_news_poll_widens_on_every_poll_instead_of_429_ing_forever():
    """A slow Yahoo must converge: each poll is served, and each is wider.

    With the deadline discarding the rows already fetched, a 20-id request at 6 s
    per search 429-ed on every poll: the head of the list expired out of the 120 s
    cache before the tail was ever reached, so no poll served a feed. Because the
    fetched symbols are cached and cost nothing on the next request, the window now
    buys three new symbols a poll instead of refusing all twenty.
    """
    clock = FakeClock()
    http = FakeYahooHTTP(clock=clock, delay=6.0)
    ids = [f"YH:S{slot}" for slot in range(20)]
    for slot, _instrument_id in enumerate(ids):
        http.script(
            f"q=S{slot}&",
            (
                200,
                search_body(article(ident=f"s{slot}", link=f"https://a.test/{slot}")),
                {},
            ),
        )
    wired = _wired(http, clock)
    widths = []
    for _poll in range(3):
        widths.append(len(wired.news.news(ids)["items"]))
        clock.advance(20.0)  # the app's back-off between news polls, inside the 120 s TTL
    assert widths == [3, 6, 9]  # three symbols per window, carried forward by the cache


def test_a_warm_news_batch_is_served_even_after_the_budget_was_spent():
    """The bound refuses work that costs a call, never a cached answer."""
    clock = FakeClock()
    http = FakeYahooHTTP(search_body(article()), clock=clock, delay=6.0)
    wired = _wired(http, clock)
    warm = ["YH:AAPL", "YH:MSFT", "YH:GOOG"]
    partial = wired.news.news([*warm, "YH:NVDA", "YH:TSLA"])
    assert len(partial["items"][0]["instruments"]) == 3  # the window bought three of five
    fetched = len(http.calls)
    batch = wired.news.news(warm)  # a fresh request, whose ids are already cached
    assert batch["items"][0]["instruments"] == sorted(warm)
    assert len(http.calls) == fetched  # served entirely from cache


def test_news_never_asks_a_broker_and_a_broker_id_never_asks_yahoo():
    asked: list[dict] = []

    def fake_get_news(**kwargs: Any) -> list[dict]:
        asked.append(kwargs)
        return []

    upstox = FakeBroker("upstox")
    upstox.get_news = fake_get_news
    http = FakeYahooHTTP(search_body(article()))
    app, _ = _app({"upstox": BrokerRuntime("upstox", upstox)}, http=http)
    with TestClient(app) as client:
        yahoo = client.get("/v1/news", params={"instruments": "YH:AAPL, YH:MSFT"})
        assert yahoo.status_code == 200, yahoo.text
        assert yahoo.json()["broker"] == "yahoo"
        assert [item["instruments"] for item in yahoo.json()["items"]] == [["YH:AAPL", "YH:MSFT"]]

        broker = client.get("/v1/news", params={"instruments": "NSE:TCS", "page_size": 50})
        assert broker.status_code == 200, broker.text
        assert broker.json() == {"items": [], "broker": "upstox"}

        mixed = client.get("/v1/news", params={"instruments": "YH:AAPL,NSE:TCS"})
        assert mixed.status_code == 400
        # Core app's GatewayError handler envelope (code/message/correlation_id);
        # the deleted standalone compat app also carried broker/retryable/retry_after.
        mixed_error = mixed.json()["error"]
        assert mixed_error["code"] == "invalid_request"
        assert mixed_error["message"] == MIXED_SOURCES
        assert set(mixed_error) == {"code", "message", "correlation_id"}

        # A caller may pin neither a broker that cannot serve a YH: id, nor
        # Yahoo for a broker id (which used to bench Yahoo and answer 503).
        pinned = client.get("/v1/news", params={"instruments": "YH:AAPL", "broker": "upstox"})
        assert pinned.status_code == 400
        wrong_source = client.get("/v1/news", params={"instruments": "NSE:TCS", "broker": "yahoo"})
        assert wrong_source.status_code == 400
        assert wrong_source.json()["error"]["code"] == "invalid_request"

        # The route keeps the broker's range; the Yahoo source caps at 20.
        # ``page_size`` bounds are FastAPI Query validation: the core app's
        # validation handler answers 422 (the deleted standalone compat app
        # mapped them to 400 invalid_request).
        oversized = client.get("/v1/news", params={"instruments": "YH:AAPL", "page_size": 51})
        assert oversized.status_code == 422
        assert oversized.json()["error"]["code"] == "validation_error"
        capped = client.get("/v1/news", params={"instruments": "YH:RELIANCE.NS", "page_size": 50})
        assert capped.status_code == 200, capped.text
    assert len(asked) == 1  # the broker is asked once: the mixed and pinned requests called nothing
    assert [str(item.instrument_id) for item in asked[0]["instruments"]] == ["NSE:TCS"]
    assert asked[0]["page_size"] == 50  # brokers keep the page size they were given
    assert [
        (url.split("q=")[1].split("&")[0], url.split("newsCount=")[1].split("&")[0])
        for url, _ in http.calls
    ] == [("AAPL", "10"), ("MSFT", "10"), ("RELIANCE.NS", "20")]


# ------------------------------------------------------------------ metrics


def test_yahoo_calls_share_the_broker_counters():
    # Compat counters still render with the ``tradex_gateway_`` prefix (the
    # re-homed ``_Metrics`` in interfaces/routes/_compat_v1.py); in the core
    # app they live on ``app.state.compat_metrics`` while core ``/metrics``
    # renders the observability registry, so the assertion reads the compat
    # render directly.
    http = FakeYahooHTTP()
    http.script("query1", ok(), (503, {}, {}))
    http.script("query2", (503, {}, {}))
    app, _ = _app(http=http)
    assert app.state.quotes.quote("YH:AAPL")["broker"] == "yahoo"
    assert "tradex_gateway_broker_success_total 1" in app.state.compat_metrics.render()
    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:MSFT")
    assert excinfo.value.status == 503
    metrics = app.state.compat_metrics.render()
    assert "tradex_gateway_broker_failures_total 1" in metrics
    assert "tradex_gateway_broker_success_total 1" in metrics


def test_yahoo_is_disabled_from_the_environment(monkeypatch):
    monkeypatch.setenv("YAHOO_ENABLED", "false")
    app = compat_app(
        {},
        config=gateway_config(),
        yahoo_config=YahooConfig.from_env(),
        yahoo_transport=(http := FakeYahooHTTP()),
    )
    with pytest.raises(GatewayError) as excinfo:
        app.state.quotes.quote("YH:AAPL")
    assert excinfo.value.status == 404
    with TestClient(app) as client:
        assert client.get("/v1/brokers").json()["brokers"] == []
    assert "yahoo" not in app.state.runtimes
    assert http.calls == []
