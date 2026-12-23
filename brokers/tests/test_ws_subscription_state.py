"""Wire-set integrity across partial unsubscribe, re-subscribe and reopen.

Three defects motivate these tests, all of which were silent (no exception, no
log, no dropped subscription to observe):

* an instrument dropped with ``unsubscribe_instruments`` and then subscribed
  again by the same handler never came back on Dhan — no frame, no wire entry,
  no ticks — because the subscription's own id set survived the drop;
* on Upstox the same leak left a key on the wire with a zero refcount, so the
  next unrelated ``unsubscribe`` tore down a subscription that was still live;
* a first subscribe sent every instrument twice, because the fresh-open replay
  already included the instruments the caller was about to send as a delta.

``SubscriptionLedger`` owns the state for all of it, so the invariant these
tests assert is the one that keeps the views from drifting: the refcount equals
the number of subscriptions holding the instrument in that mode.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from typing import Any

import pytest
from tradex_domain.errors import BrokerUnavailableError
from tradex_domain.instruments import Equity, Future
from tradex_domain.value_objects import InstrumentId
from tradex_domain.wire import InstrumentRegistry

from tradex_brokers.common.ws_subscriptions import SubscriptionLedger
from tradex_brokers.dhan.adapter import DhanBroker
from tradex_brokers.dhan.ws_streams import (
    DhanDepthStreamBackend,
    DhanMarketDataStreamBackend,
)
from tradex_brokers.upstox.ws_streams import UpstoxMarketDataStreamBackend

RELIANCE = Equity.of("NSE", "RELIANCE")
TCS = Equity.of("NSE", "TCS")
_RELIANCE_KEY = "NSE:2885"
_TCS_KEY = "NSE:2038"
_UPSTOX_RELIANCE_KEY = "NSE_EQ|INE002A01018"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class _LiveSocket:
    """Socket double that stays open so the receive loop never drops it."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self._stop = threading.Event()

    def send(self, data: bytes | str) -> None:
        self.sent.append(data.encode("utf-8") if isinstance(data, str) else data)

    def recv(self) -> bytes:
        self._stop.wait()
        raise ConnectionError("closed")

    def close(self) -> None:
        self._stop.set()


def _sockets() -> tuple[list[_LiveSocket], Any]:
    opened: list[_LiveSocket] = []

    def factory(url: str) -> _LiveSocket:
        ws = _LiveSocket()
        opened.append(ws)
        return ws

    return opened, factory


def _registry(*pairs: tuple[str, str]) -> InstrumentRegistry:
    registry = InstrumentRegistry()
    for symbol, key in pairs:
        iid = InstrumentId.equity("NSE", symbol)
        registry.register(iid, {"key": key, "asset_class": "EQUITY"})
        registry.add_alias(key, iid)
        registry.add_alias(symbol, iid)
    return registry


def _frames(ws: _LiveSocket) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in ws.sent]


def _dhan_ids(ws: _LiveSocket) -> set[str]:
    return {
        str(item["SecurityId"])
        for frame in _frames(ws)
        for item in frame.get("InstrumentList", [])
    }


@pytest.fixture()
def dhan_market() -> tuple[DhanMarketDataStreamBackend, list[_LiveSocket]]:
    opened, factory = _sockets()
    backend = DhanMarketDataStreamBackend(
        token_provider=lambda: "tok",
        client_id="client",
        registry=_registry(("RELIANCE", _RELIANCE_KEY), ("TCS", _TCS_KEY)),
        ws_factory=factory,
        reconnect=False,
    )
    yield backend, opened
    backend.close()


@pytest.fixture()
def dhan_depth() -> tuple[DhanDepthStreamBackend, list[_LiveSocket]]:
    opened, factory = _sockets()
    backend = DhanDepthStreamBackend(
        token_provider=lambda: "tok",
        client_id="client",
        registry=_registry(("RELIANCE", _RELIANCE_KEY), ("TCS", _TCS_KEY)),
        ws_factory=factory,
        reconnect=False,
    )
    yield backend, opened
    backend.close()


@pytest.fixture()
def upstox_market() -> tuple[UpstoxMarketDataStreamBackend, list[_LiveSocket]]:
    opened, factory = _sockets()
    backend = UpstoxMarketDataStreamBackend(
        authorize_url="https://api/authorize",
        ws_fetch=lambda *a, **k: (200, {"data": {"authorized_redirect_uri": "wss://x"}}),
        token_provider=lambda: "tok",
        registry=_registry(("RELIANCE", _UPSTOX_RELIANCE_KEY)),
        ws_factory=factory,
        reconnect=False,
    )
    yield backend, opened
    backend.close()


# ---------------------------------------------------------------------------
# ledger invariant
# ---------------------------------------------------------------------------


class TestLedgerInvariant:
    def test_refs_equal_holder_count_in_every_mode(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("a", [RELIANCE], mode="quotes")
        ledger.register("b", [RELIANCE], mode="quotes")
        ledger.register("a", [RELIANCE], mode="depth")
        assert ledger.refs()[(RELIANCE.instrument_id, "quotes")] == 2
        assert ledger.refs()[(RELIANCE.instrument_id, "depth")] == 1
        # One wire entry per instrument however many modes hold it.
        assert ledger.wire() == [RELIANCE]
        assert ledger.mode_instruments("depth") == [RELIANCE]

    def test_partial_release_then_register_needs_a_frame_again(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("a", [RELIANCE], mode="quotes")
        ledger.release([RELIANCE])

        # The subscription no longer holds it, so this is a real re-subscribe
        # (the old code kept the stale hold and returned nothing to send).
        assert ledger.register("a", [RELIANCE], mode="quotes") == [RELIANCE]
        assert ledger.wire() == [RELIANCE]
        assert ledger.refs()[(RELIANCE.instrument_id, "quotes")] == 1

    def test_partial_release_releases_exactly_one_holder(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("a", [RELIANCE], mode="quotes")
        ledger.register("b", [RELIANCE], mode="quotes")
        ledger.release([RELIANCE])

        assert ledger.refs()[(RELIANCE.instrument_id, "quotes")] == 1
        holders = [sid for sid in ("a", "b") if ledger.holds(sid, RELIANCE)]
        assert len(holders) == 1, "refcount and holder sets must stay in step"

    def test_releasing_one_mode_keeps_the_other_on_the_wire(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("a", [RELIANCE], mode="full")
        ledger.register("a", [RELIANCE], mode="full_d30")
        released = ledger.release([RELIANCE], modes=("full_d30",))

        assert released == {"full_d30": [RELIANCE.instrument_id]}
        assert ledger.wire() == [RELIANCE]
        assert ledger.mode_keys("full_d30") == []


# ---------------------------------------------------------------------------
# Dhan: no per-instrument unsubscribe frame, so the wire set is the contract
# ---------------------------------------------------------------------------


class TestDhanMarketWireSet:
    def test_first_subscribe_sends_one_frame(
        self, dhan_market: tuple[DhanMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = dhan_market
        backend.subscribe_quotes([RELIANCE, TCS], lambda q: None)

        # The fresh-open replay already carries both instruments; a second
        # delta frame subscribes everything twice.
        assert len(opened[0].sent) == 1
        assert _dhan_ids(opened[0]) == {"2885", "2038"}

    def test_resubscribe_after_partial_unsubscribe_restores_the_wire(
        self, dhan_market: tuple[DhanMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = dhan_market
        handler = lambda q: None  # noqa: E731 - same handler, same subscription id
        backend.subscribe_quotes([RELIANCE], handler)
        backend.unsubscribe_instruments([RELIANCE])
        assert backend._subscribed_instruments == []

        backend.subscribe_quotes([RELIANCE], handler)

        assert backend._subscribed_instruments == [RELIANCE]
        assert RELIANCE.instrument_id in backend._instrument_refs
        replayed = _frames(opened[0])[-1]
        assert {"ExchangeSegment": "NSE_EQ", "SecurityId": "2885"} in replayed[
            "InstrumentList"
        ]

    def test_reconnect_replays_the_restored_set(
        self, dhan_market: tuple[DhanMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = dhan_market
        handler = lambda q: None  # noqa: E731
        backend.subscribe_quotes([RELIANCE], handler)
        backend.unsubscribe_instruments([RELIANCE])
        backend.subscribe_quotes([RELIANCE], handler)

        backend._ws = None
        backend._ensure_ws()

        assert _dhan_ids(opened[1]) == {"2885"}


class TestDhanDepthWireSet:
    def test_resubscribe_after_partial_unsubscribe_restores_the_wire(
        self, dhan_depth: tuple[DhanDepthStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = dhan_depth
        handler = lambda d: None  # noqa: E731
        backend.subscribe_depth([RELIANCE], handler)
        assert _frames(opened[0])[0]["RequestCode"] == 23

        backend.unsubscribe_instruments([RELIANCE])
        assert backend._subscribed_instruments == []

        backend.subscribe_depth([RELIANCE], handler)

        assert backend._subscribed_instruments == [RELIANCE]
        assert _dhan_ids(opened[0]) == {"2885"}
        assert len(_frames(opened[0])) == 2


# ---------------------------------------------------------------------------
# Upstox: the unsub frame makes a lost refcount observable at the venue
# ---------------------------------------------------------------------------


class TestUpstoxWireSet:
    def test_first_subscribe_sends_one_frame(
        self, upstox_market: tuple[UpstoxMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = upstox_market
        backend.subscribe_quotes([RELIANCE], lambda q: None)

        assert len(opened[0].sent) == 1
        assert _frames(opened[0])[0]["data"]["instrumentKeys"] == [
            _UPSTOX_RELIANCE_KEY
        ]

    def test_resubscribe_after_partial_unsubscribe_keeps_a_refcount(
        self, upstox_market: tuple[UpstoxMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = upstox_market
        handler = lambda q: None  # noqa: E731
        backend.subscribe_quotes([RELIANCE], handler)
        backend.unsubscribe_instruments([RELIANCE])

        backend.subscribe_quotes([RELIANCE], handler)

        # A key on the wire with no refcount is what made the next unrelated
        # unsubscribe tear a live subscription down.
        assert backend._instrument_refs[(RELIANCE.instrument_id, "full")] == 1
        assert backend._subscribed_keys == {"full": [_UPSTOX_RELIANCE_KEY]}
        assert [f["method"] for f in _frames(opened[0])] == ["sub", "unsub", "sub"]

    def test_one_client_leaving_never_unsets_anothers_key(
        self, upstox_market: tuple[UpstoxMarketDataStreamBackend, list[_LiveSocket]]
    ) -> None:
        backend, opened = upstox_market
        backend.subscribe_quotes([RELIANCE], lambda q: None)
        other = backend.subscribe_quotes([RELIANCE], lambda q: None)

        backend.unsubscribe(other)

        assert backend._subscribed_keys == {"full": [_UPSTOX_RELIANCE_KEY]}
        assert backend._instrument_refs[(RELIANCE.instrument_id, "full")] == 1
        assert "unsub" not in [f["method"] for f in _frames(opened[0])]


# ---------------------------------------------------------------------------
# adapter: a missing stream backend must not look like a subscription
# ---------------------------------------------------------------------------


def test_unbound_adapter_quote_subscribe_raises() -> None:
    with pytest.raises(BrokerUnavailableError):
        DhanBroker().subscribe_quotes([RELIANCE], lambda q: None)


# ---------------------------------------------------------------------------
# a failed call undoes itself, not the subscription it extends
# ---------------------------------------------------------------------------


def _break(ws: _LiveSocket) -> None:
    """Make the socket fail on send while the receive loop still thinks it is up."""

    def send(_data: bytes | str) -> None:
        raise ConnectionError("dead, not yet noticed")

    ws.send = send  # type: ignore[method-assign]


class TestNamedRelease:
    def test_named_release_takes_the_callers_hold_not_the_oldest(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("old", [RELIANCE], mode="quotes")
        ledger.register("new", [RELIANCE], mode="quotes")
        assert ledger.release([RELIANCE], subscription_id="new") == {}
        assert ledger.holds("old", RELIANCE)
        assert not ledger.holds("new", RELIANCE)

    def test_named_release_of_something_not_held_is_a_no_op(self) -> None:
        ledger = SubscriptionLedger()
        ledger.register("old", [RELIANCE], mode="quotes")
        assert ledger.release([RELIANCE], subscription_id="stranger") == {}
        assert ledger.refs() == {(RELIANCE.instrument_id, "quotes"): 1}


class TestFailedIncrementalSubscribe:
    """Consumers reuse one handler, so the subscription id is shared by every
    incremental add — a rollback keyed on the id used to wipe all of it."""

    def test_dhan_market_keeps_the_existing_subscription(self, dhan_market) -> None:
        backend, opened = dhan_market
        handler = lambda _q: None  # noqa: E731
        sub = backend.subscribe_quotes([RELIANCE], handler)
        _break(opened[0])
        with pytest.raises(ConnectionError):
            backend.subscribe_quotes([TCS], handler)
        assert backend._subscriptions.wire() == [RELIANCE]
        assert sub in backend._quote_handlers

    def test_dhan_depth_keeps_the_existing_subscription(self, dhan_depth) -> None:
        backend, opened = dhan_depth
        handler = lambda _d: None  # noqa: E731
        sub = backend.subscribe_depth([RELIANCE], handler)
        _break(opened[0])
        with pytest.raises(ConnectionError):
            backend.subscribe_depth([TCS], handler)
        assert backend._subscriptions.wire() == [RELIANCE]
        assert sub in backend._depth_handlers

    def test_upstox_keeps_the_existing_subscription(self, upstox_market) -> None:
        backend, opened = upstox_market
        backend._registry.register(TCS.instrument_id, {"key": "NSE_EQ|TCS"})
        handler = lambda _q: None  # noqa: E731
        sub = backend.subscribe_quotes([RELIANCE], handler)
        _break(opened[0])
        with pytest.raises(ConnectionError):
            backend.subscribe_quotes([TCS], handler)
        assert backend._subscriptions.wire() == [RELIANCE]
        assert sub in backend._quote_handlers

    def test_a_failed_first_subscribe_still_leaves_nothing_behind(self) -> None:
        def factory(_url: str) -> Any:
            raise ConnectionError("no route")

        backend = DhanMarketDataStreamBackend(
            token_provider=lambda: "tok",
            client_id="client",
            registry=_registry(("RELIANCE", _RELIANCE_KEY)),
            ws_factory=factory,
            reconnect=False,
        )
        with pytest.raises(ConnectionError):
            backend.subscribe_quotes([RELIANCE], lambda _q: None)
        assert backend._subscriptions.wire() == []
        assert backend._quote_handlers == {}


class TestNamedUnsubscribeInstruments:
    """``unsubscribe_instruments(..., subscription=id)`` drops the caller's hold only."""

    def test_upstox_quote_drop_keeps_the_depth_hold(self, upstox_market) -> None:
        backend, opened = upstox_market
        quotes = backend.subscribe_quotes([RELIANCE], lambda _q: None)
        depth = backend.subscribe_depth_30([RELIANCE], lambda _d: None)
        backend.unsubscribe_instruments([RELIANCE], subscription=quotes)
        assert not backend._subscriptions.holds(quotes, RELIANCE)
        assert backend._subscriptions.holds(depth, RELIANCE)
        unsubs = [f for f in _frames(opened[0]) if f["method"] == "unsub"]
        assert [f["data"]["mode"] for f in unsubs] == ["full"]

    def test_dhan_drop_names_the_caller_not_the_oldest(self, dhan_market) -> None:
        backend, _opened = dhan_market
        old = backend.subscribe_quotes([RELIANCE], lambda _q: None)
        new = backend.subscribe_quotes([RELIANCE], lambda _q: None)
        backend.unsubscribe_instruments([RELIANCE], subscription=new)
        assert backend._subscriptions.holds(old, RELIANCE)
        assert backend._subscriptions.wire() == [RELIANCE]

    def test_dhan_adapter_quote_drop_leaves_the_depth_backend_alone(
        self, dhan_market, dhan_depth
    ) -> None:
        market, _ = dhan_market
        depth, _ = dhan_depth
        broker = DhanBroker.__new__(DhanBroker)
        broker._ws_backend, broker._depth_backend = market, depth
        quotes = market.subscribe_quotes([RELIANCE], lambda _q: None)
        depth.subscribe_depth([RELIANCE], lambda _d: None)
        broker.unsubscribe_instruments([RELIANCE], subscription=quotes)
        assert market._subscriptions.wire() == []
        assert depth._subscriptions.wire() == [RELIANCE]


# ---------------------------------------------------------------------------
# MCX has no 20-level book
# ---------------------------------------------------------------------------


def test_mcx_is_kept_off_the_twenty_level_stream(dhan_depth) -> None:
    """MCX carries five levels only; those arrive with its quote ticks."""
    backend, opened = dhan_depth
    crude = Future.of("MCX", "CRUDEOIL", date(2027, 1, 19))
    backend._registry.register(  # noqa: SLF001
        crude.instrument_id, {"key": "MCX:464926", "asset_class": "FUTURE"}
    )

    backend.subscribe_depth([crude], lambda _depth: None)
    assert opened == [], "an MCX-only request must not open the 20-level socket"

    backend.subscribe_depth([crude, RELIANCE], lambda _depth: None)
    assert _dhan_ids(opened[0]) == {"2885"}
