from __future__ import annotations

import pytest
from gateway_support import FakeBroker, gateway_config
from tradex_domain.errors import InstrumentNotFoundError
from tradex_domain.value_objects import InstrumentId
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import BadRequest, CapabilityUnsupported, InstrumentNotFound
from tradex_gateway.news import NewsService
from tradex_gateway.router import MarketDataRouter


def _service(broker: FakeBroker) -> NewsService:
    runtimes = {broker.name: BrokerRuntime(broker.name, broker)}
    return NewsService(
        InstrumentDirectory(runtimes), MarketDataRouter(gateway_config(), runtimes)
    )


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
