from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from gateway_support import FakeBroker, FakeClock, gateway_config
from tradex_domain.errors import InstrumentNotFoundError
from tradex_domain.rate_limiting import clear_registered_limiters
from tradex_domain.value_objects import InstrumentId
from tradex_market_data import yahoo as yahoo_module
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import (
    BadRequest,
    CapabilityUnsupported,
    InstrumentNotFound,
)
from tradex_market_data.news import MIXED_SOURCES, NewsService
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.yahoo import YahooBroker, YahooConfig, YahooRuntime


@pytest.fixture(autouse=True)
def _clean_yahoo_state(monkeypatch):
    # The Yahoo adapter's caches are process-wide and keyed in fake-clock time.
    monkeypatch.setattr(yahoo_module, "_CACHE", TTLCache(maxsize=64))
    monkeypatch.setattr(yahoo_module, "_FLIGHT", SingleFlight())
    clear_registered_limiters()
    yield
    clear_registered_limiters()


def _service(broker: FakeBroker) -> NewsService:
    runtimes = {broker.name: BrokerRuntime(broker.name, broker)}
    return NewsService(
        InstrumentDirectory(runtimes), MarketDataRouter(gateway_config(), runtimes)
    )


def _wired(*brokers: FakeBroker):
    """A news service over the given brokers plus the real Yahoo runtime."""
    runtime, urls = _yahoo_runtime()
    runtimes: dict[str, BrokerRuntime] = {b.name: BrokerRuntime(b.name, b) for b in brokers}
    runtimes["yahoo"] = runtime
    directory = InstrumentDirectory(runtimes, clock=FakeClock())
    return SimpleNamespace(
        service=NewsService(directory, MarketDataRouter(gateway_config(), runtimes)),
        urls=urls,
        runtimes=runtimes,
    )


def _yahoo_runtime(rows: list[dict] | None = None):
    """The Yahoo runtime answering one scripted search reply, recording its URLs."""
    urls: list[str] = []

    def transport(url: str, headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
        urls.append(url)
        return 200, json.dumps({"query": "TCS", "quotes": [], "news": rows or []}).encode(), {}

    clock = FakeClock()
    broker = YahooBroker(YahooConfig(), transport=transport, clock=clock)
    return YahooRuntime("yahoo", broker, clock=clock), urls


def _item(link: str, ts: int, symbol: str | None) -> dict:
    row = {"heading": link, "article_link": link, "published_time": ts, "instrument_key": "k"}
    if symbol:
        row["instrument_id"] = InstrumentId.equity("NSE", symbol)
    return row


def _broker(rows: list[dict]) -> FakeBroker:
    broker = FakeBroker("upstox")
    broker.get_news = lambda **kw: rows
    return broker


def test_same_article_returned_once_with_all_instruments():
    rows = [_item("a", 1, "TCS"), _item("a", 1, "HDFCBANK")]
    out = _service(_broker(rows)).news(["NSE:TCS", "NSE:HDFCBANK"])
    assert len(out["items"]) == 1
    assert set(out["items"][0]["instruments"]) == {"NSE:TCS", "NSE:HDFCBANK"}
    assert out["broker"] == "upstox"
    assert "instrument_key" not in out["items"][0]
    assert "instrument_id" not in out["items"][0]


def test_sorted_newest_first():
    rows = [_item("old", 1, "TCS"), _item("new", 2, "TCS")]
    items = _service(_broker(rows)).news(["NSE:TCS"])["items"]
    assert [i["published_time"] for i in items] == [2, 1]


def test_item_without_instrument_id_is_kept():
    items = _service(_broker([_item("a", 1, None)])).news(["NSE:TCS"])["items"]
    assert items[0]["instruments"] == []


@pytest.mark.parametrize("ids", [[], [f"NSE:S{i}" for i in range(31)]])
def test_bad_instrument_count_is_bad_request(ids):
    with pytest.raises(BadRequest):
        _service(_broker([])).news(ids)


def test_unknown_instrument_maps_to_not_found():
    def boom(**kw):
        raise InstrumentNotFoundError("x")

    broker = FakeBroker("upstox")
    broker.get_news = boom
    with pytest.raises(InstrumentNotFound):
        _service(broker).news(["NSE:TCS"])


def test_broker_without_news_is_capability_unsupported():
    with pytest.raises(CapabilityUnsupported):
        _service(FakeBroker("dhan")).news(["NSE:TCS"])


def test_unknown_instrument_is_not_found_even_when_upstox_is_tried_before_dhan():
    def boom(**kw):
        raise InstrumentNotFoundError("x")

    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")  # dhan has no news
    upstox.get_news = boom
    runtimes = {b.name: BrokerRuntime(b.name, b) for b in (dhan, upstox)}
    service = NewsService(
        InstrumentDirectory(runtimes), MarketDataRouter(gateway_config(), runtimes)
    )
    with pytest.raises(InstrumentNotFound):
        service.news(["NSE:NOSUCH"], broker="upstox")  # upstox first, dhan last


def test_item_with_neither_link_nor_heading_is_dropped_not_merged():
    rows = [{"published_time": 1}, {"published_time": 2}, _item("a", 3, "TCS")]
    items = _service(_broker(rows)).news(["NSE:TCS"])["items"]
    assert [i["article_link"] for i in items] == ["a"]


# ------------------------------------------------------------------ Yahoo source


def _recording_broker(asked: list[dict]) -> FakeBroker:
    broker = FakeBroker("upstox")
    broker.get_news = lambda **kwargs: asked.append(kwargs) or []
    return broker


def test_yahoo_ids_ask_yahoo_and_never_the_broker():
    asked: list[dict] = []
    wired = _wired(_recording_broker(asked))
    assert wired.service.news(["YH:TCS"]) == {"items": [], "broker": "yahoo"}
    assert asked == []
    assert wired.urls == [
        "https://query1.finance.yahoo.com/v1/finance/search?q=TCS&newsCount=10&quotesCount=0"
    ]


def test_yahoo_items_are_folded_across_instruments_like_broker_rows():
    row = {
        "id": "n1",
        "title": "Tata hits a record",
        "publisher": "Example News",
        "link": "https://finance.yahoo.com/news/tata-record",
        "providerPublishTime": 1_700_000_000,
        "relatedTickers": ["TATAMOTORS", "TCS"],
    }
    runtime, _ = _yahoo_runtime([row])
    runtimes = {"yahoo": runtime}
    service = NewsService(
        InstrumentDirectory(runtimes), MarketDataRouter(gateway_config(), runtimes)
    )
    items = service.news(["YH:TCS", "YH:TATAMOTORS"])["items"]
    assert len(items) == 1  # the same story for both symbols folds into one entry
    assert items[0]["instruments"] == ["YH:TATAMOTORS", "YH:TCS"]
    assert items[0]["published_time"] == 1_700_000_000_000  # epoch milliseconds
    assert items[0]["related_tickers"] == ["TATAMOTORS", "TCS"]


def test_mixed_yahoo_and_broker_ids_are_a_bad_request_that_calls_nothing():
    asked: list[dict] = []
    wired = _wired(_recording_broker(asked))
    with pytest.raises(BadRequest) as excinfo:
        wired.service.news(["YH:TCS", "NSE:TCS"])
    assert excinfo.value.status == 400
    assert excinfo.value.message == MIXED_SOURCES
    assert asked == []
    assert wired.urls == []


def test_a_pinned_runtime_that_cannot_serve_the_ids_is_refused_before_any_call():
    """``broker=yahoo`` used to bench the Yahoo runtime instead of being refused,
    and a broker named for a ``YH:`` id reached the router as a failover target."""
    asked: list[dict] = []
    wired = _wired(_recording_broker(asked))
    with pytest.raises(BadRequest):
        wired.service.news(["NSE:TCS"], broker="yahoo")
    with pytest.raises(BadRequest):
        wired.service.news(["YH:TCS"], broker="upstox")
    assert asked == []
    assert wired.urls == []
    assert wired.runtimes["upstox"].health.snapshot()["news"]["consecutive_failures"] == 0
    assert wired.runtimes["yahoo"].health.snapshot()["news"]["consecutive_failures"] == 0


def test_a_broker_page_size_is_not_capped_like_yahoo_is():
    asked: list[dict] = []
    wired = _wired(_recording_broker(asked))
    wired.service.news(["NSE:TCS"], page_size=50)
    wired.service.news(["YH:TCS"], page_size=50)
    assert asked[0]["page_size"] == 50
    assert "newsCount=20" in wired.urls[0]
