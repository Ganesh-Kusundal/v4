"""The order flow routes: live over a fake feed, and the demo market."""

from __future__ import annotations

import threading
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradex_brokers import PaperBroker
from tradex_domain.instruments import Equity
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_interfaces.fastapi_app import _lifespan
from tradex_interfaces.routes.orderflow import router
from tradex_market_data.feed.service import FeedRegistry, MarketFeed
from tradex_reactive.thread_safe_bus import ThreadSafeReactiveBus
from tradex_runtime.orderflow import OrderFlowService

API = "/api/orderflow"
RELIANCE = f"{API}/NSE:RELIANCE"


class Broker:
    """The feed's broker: quotes and depth go where they were subscribed."""

    def __init__(self) -> None:
        self.wire: set[str] = set()
        self.fail = False

    def subscribe_quotes(self, instruments, callback):
        if self.fail:
            raise ConnectionError("socket down")
        self.send_quote = callback
        self.wire |= {i.symbol for i in instruments}
        return self

    def subscribe_depth(self, instruments, callback):
        self.send_depth = callback
        return self

    def unsubscribe_instruments(self, instruments) -> None:
        self.wire -= {i.symbol for i in instruments}

    def set_reconnect_hook(self, hook) -> None:
        pass

    def unsubscribe(self, subscription=None) -> None:
        pass


def levels(*rows):
    return tuple((Price(Decimal(p)), Quantity(Decimal(q))) for p, q in rows)


def quote(price, volume, symbol="RELIANCE", **kw):
    return Quote(
        Equity.of("NSE", symbol), Price(Decimal(price)), volume=Quantity(Decimal(volume)), **kw
    )


def depth(size=10, symbol="RELIANCE"):
    return Depth(
        Equity.of("NSE", symbol), levels(("100", size), ("99.9", 5)), levels(("100.1", 7))
    )


@pytest.fixture
def clock():
    return SimpleNamespace(now=1_800_000_000.0)


@pytest.fixture
def client(monkeypatch, clock):
    monkeypatch.setattr(
        "tradex_runtime.orderflow.OrderFlowService",
        partial(OrderFlowService, now=lambda: clock.now, demo_thread=False),
    )
    app = FastAPI(lifespan=_lifespan)
    app.include_router(router)
    broker, bus = Broker(), ThreadSafeReactiveBus()
    app.state.session = SimpleNamespace(bus=bus, broker=broker)
    app.state.feed_registry = FeedRegistry(MarketFeed(broker, bus))
    with TestClient(app) as client:
        yield client


def watch(client, instrument="NSE:RELIANCE", demo=False):
    return client.post(f"{API}/watch", json={"instrument": instrument, "demo": demo})


def test_a_live_watch_follows_the_feed_and_leaves_it(client, clock):
    broker = client.app.state.session.broker
    assert watch(client, "nse:reliance").json() == {
        "watching": [{"instrument": "NSE:RELIANCE", "demo": False}]
    }
    assert broker.wire == {"RELIANCE"}
    empty = client.get(RELIANCE).json()
    assert (empty["status"], empty["columns"], empty["last_quote_age_s"]) == ("waiting", [], None)

    broker.send_depth(depth())
    broker.send_quote(quote("100", 1000, depth=depth(99)))  # its few levels lose to the stream
    clock.now += 1.5
    broker.send_quote(quote("100.1", 1040))
    broker.send_quote(quote("55", 1, symbol="TCS"))
    body = client.get(RELIANCE).json()
    assert body["status"] == "live" and body["tick_size"] == 0.05 and body["depth_levels"] == 2
    assert body["ladder"] == {"bids": [[100, 10], [99.9, 5]], "asks": [[100.1, 7]]}
    assert [(c["t"], c["vol"]) for c in body["columns"]] == [
        (1_800_000_000, 0), (1_800_000_001, 40)
    ]
    assert body["trades"] == [
        {"seq": 1, "t": 1_800_000_001.5, "price": 100.1, "size": 40, "side": "buy"}
    ]

    clock.now += 11
    assert client.get(RELIANCE).json()["status"] == "stale"
    broker.send_quote(quote("100.1", 1040, depth=depth(99)))  # the depth stream went silent
    assert client.get(RELIANCE).json()["ladder"]["bids"][0] == [100, 99]

    answer = client.post(f"{API}/unwatch", json={"instrument": "NSE:RELIANCE"})
    assert answer.json() == {"watching": []} and broker.wire == set()
    assert client.get(RELIANCE).status_code == 404


def test_the_instrument_master_sets_the_tick_size(client):
    client.app.state.directory = SimpleNamespace(tick_size=lambda _id: 0.1)
    watch(client)
    assert client.get(RELIANCE).json()["tick_size"] == 0.1


def test_live_is_refused_without_a_feed_but_the_demo_works(client):
    client.app.state.session.broker = PaperBroker()
    without_data = watch(client)
    client.app.state.feed_registry = client.app.state.session = None
    for answer in (without_data, client.post(f"{API}/watch", json={"instrument": "NSE:TCS"})):
        assert answer.status_code == 409 and "no live market feed" in answer.json()["detail"]
    assert watch(client, demo=True).status_code == 200


def test_the_demo_has_history_moves_on_and_answers_cursors(client, clock):
    watch(client, demo=True)
    body = client.get(RELIANCE).json()
    assert body["demo"] is True and body["status"] == "live"
    assert len(body["columns"]) >= 300 and len(body["trades"]) > 100
    assert body["depth_levels"] == 20 and body["walls"]
    assert {t["side"] for t in body["trades"]} == {"buy", "sell"}
    assert all(c["best_bid"] < c["best_ask"] for c in body["columns"])

    book = client.app.state.orderflow._watches["NSE:RELIANCE"]
    for _ in range(20):
        clock.now += 0.25
        book._market.step(clock.now)
    t, seq = body["columns"][-1]["t"], body["trades"][-1]["seq"]
    newer = client.get(RELIANCE, params={"since_t": t, "since_trade": seq}).json()
    assert [c["t"] for c in newer["columns"]] == list(range(t, t + 6))
    assert newer["trades"] and newer["trades"][0]["seq"] == seq + 1


def test_the_other_mode_replaces_a_watch(client):
    broker = client.app.state.session.broker
    watch(client)
    assert watch(client, demo=True).json()["watching"] == [
        {"instrument": "NSE:RELIANCE", "demo": True}
    ]
    assert broker.wire == set()

    broker.fail = True
    with pytest.raises(ConnectionError):
        watch(client)
    assert client.get(RELIANCE).json()["demo"] is True  # a failed switch changes nothing
    broker.fail = False
    assert watch(client).json()["watching"][0]["demo"] is False
    assert broker.wire == {"RELIANCE"}


def test_at_most_three_are_watched(client):
    for symbol in ("AAA", "BBB", "CCC"):
        assert watch(client, f"NSE:{symbol}", demo=True).status_code == 200
    refused = watch(client, "NSE:DDD", demo=True)
    assert refused.status_code == 409 and "at most 3" in refused.json()["detail"]
    assert watch(client, "NSE:AAA").status_code == 200  # a replacement is not a fourth
    client.post(f"{API}/unwatch", json={"instrument": "NSE:BBB"})
    assert watch(client, "NSE:DDD", demo=True).status_code == 200


@pytest.mark.parametrize("bad", ["RELIANCE", "NOPE:RELIANCE", "NSE:", "IDX:NIFTY"])
def test_a_bad_instrument_is_422(client, bad):
    assert watch(client, bad).status_code == 422


def test_shutdown_stops_every_watch(client):
    watch(client)
    service = client.app.state.orderflow
    client.__exit__(None, None, None)
    assert service.watching() == [] and client.app.state.session.broker.wire == set()
    client.__enter__()


def test_the_demo_thread_runs_and_ends(monkeypatch):
    monkeypatch.setattr("tradex_runtime.orderflow._DEMO_STEP_S", 0.01)
    monkeypatch.setattr("tradex_runtime.orderflow._DEMO_HISTORY_S", 0.02)
    service = OrderFlowService(None, None)
    stepped = threading.Event()
    monkeypatch.setattr(
        "tradex_runtime.orderflow.DemoMarket.step", lambda _self, _t: stepped.set()
    )
    service.watch("NSE:RELIANCE", demo=True)
    stepped.clear()
    assert stepped.wait(2)
    thread = service._watches["NSE:RELIANCE"]._thread
    service.stop()
    assert not thread.is_alive()
