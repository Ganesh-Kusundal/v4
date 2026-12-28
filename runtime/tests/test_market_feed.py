"""Tests for the MarketFeed live-tick bridge (runtime.market_feed)."""

from __future__ import annotations

import threading
import time
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import pytest
from tradex_domain.capabilities import BrokerCapabilities
from tradex_domain.errors import CapabilityNotSupportedError
from tradex_domain.instruments import Equity, Index, Instrument
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import Price, Quantity
from tradex_market_data.feed.monitor import FeedStaleMonitor
from tradex_market_data.feed.service import FeedRegistry, MarketFeed
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.metrics import MetricsRegistry


class TestDepthExchangeGate:
    """Depth follows the venue-wide supported set, not NSE-only.

    ``tradex_domain.market.require_depth_supported`` allows NSE, NFO, BSE, BFO
    and MCX. These tests used to assert an NSE-only policy and treated MCX and
    BSE as unsupported; both now carry depth, so they are asserted to work and
    only genuinely unsupported venues (IDX/CDS indices) are gated.
    """

    def test_subscribe_depth_gates_unsupported_exchange(self) -> None:
        feed, _, _ = _make()
        with pytest.raises(CapabilityNotSupportedError, match="not supported"):
            feed.subscribe([Index.of("IDX", "NIFTY")], depth="30")
        assert feed.active is False

    def test_start_depth_gates_unsupported_exchange(self) -> None:
        feed, _, _ = _make()
        with pytest.raises(CapabilityNotSupportedError, match="not supported"):
            feed.start([Index.of("IDX", "NIFTY")], depth="20")
        assert feed.active is False

    def test_quote_only_non_nse_allowed(self) -> None:
        feed, _, _ = _make()
        feed.subscribe([Equity.of("MCX", "CRUDEOIL")])
        assert feed.active is True

    def test_quote_only_bse_allowed(self) -> None:
        feed, _, _ = _make()
        feed.subscribe([Equity.of("BSE", "RELIANCE")])
        assert feed.active is True

    @pytest.mark.parametrize(
        "instrument",
        [
            Equity.of("MCX", "CRUDEOIL"),
            Equity.of("BSE", "RELIANCE"),
        ],
    )
    def test_depth_allowed_on_supported_venues(self, instrument) -> None:
        feed, _, _ = _make()
        feed.subscribe([instrument], depth="30")
        assert feed.active is True


def _reliance() -> Instrument:
    return Equity.of("NSE", "RELIANCE")


def _tcs() -> Instrument:
    return Equity.of("NSE", "TCS")


def _quote(instrument: Instrument, ltp: str = "1319.2") -> Quote:
    return Quote(instrument=instrument, ltp=Price(value=Decimal(ltp)))


def _depth(instrument: Instrument) -> Depth:
    return Depth(
        instrument=instrument,
        bids=((Price(value=Decimal("1319.0")), Quantity(value=Decimal("10"))),),
        asks=((Price(value=Decimal("1319.5")), Quantity(value=Decimal("5"))),),
    )


_UNSET = object()  # sentinel: "build the default table" in _FakeBroker


class _FakeBroker:
    """Records subscribe/unsubscribe calls; handlers can be fired manually.

    The feed selects the depth backend from the broker's capabilities table:
    ``depth_levels >= 30`` selects ``subscribe_depth_30`` (Upstox), otherwise
    ``subscribe_depth`` (Dhan). The fake declares depth 30 only when
    ``has_depth_30`` is True, so tests can exercise both selections. Pass
    ``capabilities=None`` for a broker with no table at all.
    """

    def __init__(
        self,
        *,
        has_depth_30: bool = False,
        capabilities: Any | None = _UNSET,
    ) -> None:
        self.has_depth_30 = has_depth_30
        if capabilities is _UNSET:
            capabilities = BrokerCapabilities(
                depth_levels=30 if has_depth_30 else 20
            )
        if capabilities is not None:
            self.capabilities = capabilities
        self.quote_subs: list[tuple[list[Instrument], Any]] = []
        self.depth_subs: list[tuple[list[Instrument], Any]] = []
        self.depth_30_subs: list[tuple[list[Instrument], Any]] = []
        self.unsubscribed: list[object] = []
        self.unsubscribed_instruments_calls: list[list[Instrument]] = []
        self._quote_handlers: dict[str, Any] = {}
        self._depth_handlers: dict[str, Any] = {}
        self.reconnect_hook: Any = None

    def __getattr__(self, name: str) -> Any:
        if name == "subscribe_depth_30" and self.has_depth_30:
            return self._subscribe_depth_30
        raise AttributeError(name)

    def subscribe_quotes(self, instruments: list[Instrument], handler: Any) -> str:
        self.quote_subs.append((instruments, handler))
        sub = f"q-{id(handler)}"  # real backends key by id(handler) — mirror them
        self._quote_handlers[sub] = handler
        return sub

    def subscribe_depth(self, instruments: list[Instrument], handler: Any) -> str:
        self.depth_subs.append((instruments, handler))
        sub = f"d-{id(handler)}"  # real backends key by id(handler) — mirror them
        self._depth_handlers[sub] = handler
        return sub

    def _subscribe_depth_30(self, instruments: list[Instrument], handler: Any) -> str:
        self.depth_30_subs.append((instruments, handler))
        sub = f"d30-{id(handler)}"  # real backends key by id(handler) — mirror them
        self._depth_handlers[sub] = handler
        return sub

    def unsubscribe(self, subscription: object) -> None:
        self.unsubscribed.append(subscription)
        # Real backends drop the handler on unsubscribe — mirror that so
        # handlers stop firing after stop().
        self._quote_handlers.pop(str(subscription), None)
        self._depth_handlers.pop(str(subscription), None)

    def unsubscribe_instruments(self, instruments: list[Instrument]) -> None:
        self.unsubscribed_instruments_calls.append(instruments)

    def set_reconnect_hook(self, cb: Any) -> None:
        self.reconnect_hook = cb

    def emit_quote(self, quote: Quote) -> None:
        for h in tuple(self._quote_handlers.values()):
            h(quote)

    def emit_depth(self, depth: Depth) -> None:
        for h in tuple(self._depth_handlers.values()):
            h(depth)


def _make(broker: _FakeBroker | None = None) -> tuple[MarketFeed, _FakeBroker, ReactiveBus]:
    fake = broker or _FakeBroker()
    bus = ReactiveBus()
    feed = MarketFeed(broker=fake, bus=bus)
    return feed, fake, bus


class TestMarketFeedStart:
    def test_start_subscribes_quotes_and_depth(self) -> None:
        # Default fake has no subscribe_depth_30 -> Dhan fallback path.
        feed, fake, _ = _make()
        feed.start([_reliance()], depth="30")
        assert feed.active is True
        assert feed.depth_enabled is True
        assert len(fake.quote_subs) == 1
        assert len(fake.depth_subs) == 1
        assert len(fake.depth_30_subs) == 0
        assert fake.quote_subs[0][0] == [_reliance()]
        assert fake.depth_subs[0][0] == [_reliance()]

    def test_start_quotes_only_by_default(self) -> None:
        feed, fake, _ = _make()
        feed.start([_reliance()])
        assert feed.depth_enabled is False
        assert len(fake.quote_subs) == 1
        assert len(fake.depth_subs) == 0

    def test_prefers_depth_30_when_available(self) -> None:
        feed, fake, _ = _make(_FakeBroker(has_depth_30=True))
        feed.start([_reliance()], depth="30")
        assert len(fake.depth_30_subs) == 1
        assert len(fake.depth_subs) == 0

    def test_start_resets_previous_instruments(self) -> None:
        feed, fake, _ = _make()
        feed.start([_reliance()])
        feed.start([_tcs()])
        assert feed.instruments == {_tcs().instrument_id}
        assert len(fake.unsubscribed) == 1  # prior quote handler dropped

    def test_start_empty_instruments_is_noop(self) -> None:
        feed, fake, _ = _make()
        feed.start([])
        assert feed.active is False
        assert len(fake.quote_subs) == 0
        assert len(fake.depth_subs) == 0


class TestMarketFeedSubscribeUnsubscribe:
    def test_subscribe_is_additive_and_idempotent(self) -> None:
        feed, fake, _ = _make()
        feed.subscribe([_reliance()])
        feed.subscribe([_reliance()])
        feed.subscribe([_tcs()])
        assert feed.instruments == {
            _reliance().instrument_id,
            _tcs().instrument_id,
        }
        assert len(fake.quote_subs) == 2  # RELIANCE once, TCS once

    def test_unsubscribe_removes_instrument(self) -> None:
        feed, fake, _ = _make()
        feed.subscribe([_reliance(), _tcs()])
        feed.unsubscribe([_reliance()])
        assert feed.instruments == {_tcs().instrument_id}
        assert feed.active is True

    def test_unsubscribe_last_instrument_stops(self) -> None:
        feed, fake, _ = _make()
        feed.subscribe([_reliance()])
        feed.unsubscribe([_reliance()])
        assert feed.active is False
        assert len(fake.unsubscribed) == 1

    def test_unsubscribe_notifies_backend_wire_set(self) -> None:
        """Partial unsubscribe tells the broker backend to drop the instruments.

        Regression: the backend wire set never shrank, so reconnects
        resurrected ghost subscriptions and the socket kept streaming dropped
        instruments toward the broker's per-connection cap.
        """
        feed, fake, _ = _make()
        feed.subscribe([_reliance(), _tcs()])
        feed.unsubscribe([_reliance()])
        assert fake.unsubscribed_instruments_calls == [[_reliance()]]

    def test_partial_unsubscribe_drops_only_released_instruments(self) -> None:
        """At scale: 50 instruments subscribed, 10 released — the backend is
        told to drop exactly those 10; the other 40 keep streaming.
        """
        feed, fake, _ = _make()
        many = [Equity.of("NSE", f"SC{i:03d}") for i in range(50)]
        feed.subscribe(many)
        released = many[:10]
        feed.unsubscribe(released)
        # No subscription storm: the 50 went out in one subscribe call, and the
        # partial unsubscribe added no further subscribe (only a wire drop).
        assert len(fake.quote_subs) == 1
        assert fake.unsubscribed_instruments_calls == [released]
        assert feed.instruments == {i.instrument_id for i in many[10:]}
        assert feed.active is True

    def test_depth_toggled_later(self) -> None:
        feed, fake, _ = _make()
        feed.subscribe([_reliance()])
        assert feed.depth_enabled is False
        feed.subscribe([_reliance()], depth="30")
        assert feed.depth_enabled is True
        assert len(fake.depth_subs) == 1

    def test_depth_toggled_for_already_wanted_instrument_when_depth_already_on(self) -> None:
        """Requesting depth for an existing instrument works even when depth is active."""
        feed, fake, _ = _make()
        feed.subscribe([_reliance()])  # quote-only
        feed.subscribe([_tcs()], depth="30")  # depth on for tcs only
        assert feed.depth_enabled is True
        assert _reliance().instrument_id not in feed._depth_instruments
        # Explicit depth request for the already-wanted RELIANCE must not be
        # a silent no-op (regression: depth already on for another instrument).
        feed.subscribe([_reliance()], depth="30")
        assert _reliance().instrument_id in feed._depth_instruments
        assert len(fake.depth_subs) == 2

    def test_quote_only_subscribe_while_depth_on_does_not_pull_depth(self) -> None:
        """A new quote-only instrument added while depth is active stays quote-only."""
        feed, fake, _ = _make()
        feed.subscribe([_reliance()], depth="30")
        feed.subscribe([_tcs()])  # quote-only, depth already on
        assert feed.depth_enabled is True
        assert _tcs().instrument_id not in feed._depth_instruments

    def test_stop_depth_tears_down_depth_only(self) -> None:
        feed, fake, _ = _make()
        feed.subscribe([_reliance()], depth="30")
        feed.stop_depth()
        assert feed.depth_enabled is False
        assert feed.active is True  # quotes keep streaming
        assert len(fake.unsubscribed) == 1


class TestMarketFeedPublish:
    def test_quote_published_to_bus(self) -> None:
        feed, fake, bus = _make()
        feed.subscribe([_reliance()])
        received: list[Quote] = []
        bus.of_type(Quote).subscribe(received.append)
        fake.emit_quote(_quote(_reliance()))
        assert len(received) == 1
        assert received[0].ltp.value == Decimal("1319.2")

    def test_quote_for_unsubscribed_instrument_filtered(self) -> None:
        feed, fake, bus = _make()
        feed.subscribe([_reliance()])
        received: list[Quote] = []
        bus.of_type(Quote).subscribe(received.append)
        fake.emit_quote(_quote(_tcs()))
        assert received == []

    def test_depth_published_to_bus(self) -> None:
        feed, fake, bus = _make()
        feed.subscribe([_reliance()], depth="30")
        received: list[Depth] = []
        bus.of_type(Depth).subscribe(received.append)
        fake.emit_depth(_depth(_reliance()))
        assert len(received) == 1
        assert received[0].best_bid is not None
        assert received[0].best_bid.value == Decimal("1319.0")


class TestMarketFeedStop:
    def test_stop_unsubscribes_and_marks_inactive(self) -> None:
        feed, fake, _ = _make()
        feed.start([_reliance()], depth="30")
        feed.stop()
        assert feed.active is False
        assert len(fake.unsubscribed) == 2
        assert feed.subscription_count == 0

    def test_stop_without_start_is_noop(self) -> None:
        feed, fake, _ = _make()
        feed.stop()
        assert len(fake.unsubscribed) == 0

    def test_stop_prevents_further_publishes(self) -> None:
        feed, fake, bus = _make()
        feed.subscribe([_reliance()])
        feed.stop()
        received: list[Quote] = []
        bus.of_type(Quote).subscribe(received.append)
        fake.emit_quote(_quote(_reliance()))
        assert received == []


class TestMultiplexing:
    """Random subscriptions across clients multiplex onto ONE broker socket."""

    def test_multiple_subscribe_calls_share_one_handler(self) -> None:
        """Regressions: fresh bound methods per call must not fan out ticks N times."""
        feed, fake, bus = _make()
        feed.subscribe([_reliance()])
        feed.subscribe([_tcs()])  # second client/instrument via another call
        received: list[Quote] = []
        bus.of_type(Quote).subscribe(received.append)
        fake.emit_quote(_quote(_reliance()))
        fake.emit_quote(_quote(_tcs()))
        assert len(received) == 2  # one publish per tick, not one per handler

    def test_multiple_subscribe_calls_register_single_backend_handler(self) -> None:
        """Backends key handlers by id(handler); stable callbacks keep one entry."""
        from unittest.mock import MagicMock

        backend = MagicMock()
        backend.subscribe_quotes.return_value = "sub"
        broker = MagicMock()
        broker.subscribe_quotes = backend.subscribe_quotes
        feed = MarketFeed(broker=broker, bus=ReactiveBus())
        feed.subscribe([_reliance()])
        feed.subscribe([_tcs()])
        handlers = [call.args[1] for call in backend.subscribe_quotes.call_args_list]
        # The same callable object must be passed on every subscribe call so the
        # backend's id(handler) key collapses to a single registration.
        assert len({id(h) for h in handlers}) == 1

    def test_depth_multiplexing_single_handler(self) -> None:
        """Multiple depth subscribe calls must not fan depth ticks out N times."""
        feed, fake, bus = _make()
        feed.subscribe([_reliance()], depth="30")
        feed.subscribe([_tcs()], depth="30")
        received: list[Depth] = []
        bus.of_type(Depth).subscribe(received.append)
        fake.emit_depth(_depth(_reliance()))
        fake.emit_depth(_depth(_tcs()))
        assert len(received) == 2  # one publish per depth tick, not per handler

    def test_unsubscribe_resubscribe_keeps_single_handler(self) -> None:
        """The stable callback id survives a stop/unsubscribe cycle."""
        feed, fake, bus = _make()
        feed.subscribe([_reliance()])
        feed.unsubscribe([_reliance()])  # empties wanted set -> stop
        feed.subscribe([_tcs()])  # resubscribe
        assert len(fake.quote_subs) == 2
        received: list[Quote] = []
        bus.of_type(Quote).subscribe(received.append)
        fake.emit_quote(_quote(_tcs()))
        fake.emit_quote(_quote(_tcs()))
        assert len(received) == 2  # one publish per tick across the cycle

    def test_two_feeds_share_one_broker_socket(self) -> None:
        """Multiple feeds multiplex onto ONE backend handler per stream type.

        This is the real multiplexing guarantee: random subscriptions across
        clients share a single broker connection, with each feed filtering to
        its own wanted instruments.
        """
        fake = _FakeBroker()
        bus_a = ReactiveBus()
        bus_b = ReactiveBus()
        feed_a = MarketFeed(broker=fake, bus=bus_a)
        feed_b = MarketFeed(broker=fake, bus=bus_b)
        feed_a.subscribe([_reliance()])
        feed_b.subscribe([_tcs()])
        # One handler per feed (each filters to its own wanted set), sharing
        # the single broker socket; re-subscribes within a feed never add
        # entries, so the handler count stays exactly one per feed.
        assert len(fake._quote_handlers) == 2
        received_a: list[Quote] = []
        received_b: list[Quote] = []
        bus_a.of_type(Quote).subscribe(received_a.append)
        bus_b.of_type(Quote).subscribe(received_b.append)
        fake.emit_quote(_quote(_reliance()))
        fake.emit_quote(_quote(_tcs()))
        # Each feed publishes only its own instruments.
        assert len(received_a) == 1 and received_a[0].instrument == _reliance()
        assert len(received_b) == 1 and received_b[0].instrument == _tcs()
        # Growing a feed's wanted set reuses its stable callback — the handler
        # entry count on the shared broker stays unchanged.
        feed_a.subscribe([_tcs()])
        assert len(fake._quote_handlers) == 2
        fake.emit_quote(_quote(_tcs()))
        assert len(received_a) == 2 and len(received_b) == 2


class TestFeedCapabilities:
    """Streaming capability surface: depth level + per-connection cap."""

    def test_derives_capabilities_from_broker(self) -> None:
        from tradex_brokers.common.capabilities import dhan_capabilities

        fake = _FakeBroker()
        fake.capabilities = dhan_capabilities()
        feed, _, _ = _make(fake)
        assert feed.depth_levels == 20
        assert feed.max_stream_instruments == 1000

    def test_no_capabilities_means_no_limits(self) -> None:
        feed, _, _ = _make(_FakeBroker(capabilities=None))  # no capabilities table
        assert feed.depth_levels == 0
        assert feed.max_stream_instruments is None

    def test_subscribe_over_cap_raises_loudly(self) -> None:
        from tradex_domain.capabilities import BrokerCapabilities

        fake = _FakeBroker()
        fake.capabilities = BrokerCapabilities(max_stream_instruments=1)
        feed, _, _ = _make(fake)
        feed.subscribe([_reliance()])
        with pytest.raises(ValueError, match="cap exceeded"):
            feed.subscribe([_tcs()])
        assert feed.instruments == {_reliance().instrument_id}  # unchanged
        assert len(fake.quote_subs) == 1

    def test_feed_registry_rejects_over_cap_and_leaves_refs_untouched(self) -> None:
        from tradex_domain.capabilities import BrokerCapabilities

        fake = _FakeBroker()
        fake.capabilities = BrokerCapabilities(max_stream_instruments=1)
        feed, _, _ = _make(fake)
        reg = FeedRegistry(feed)
        reg.subscribe([_reliance()])
        with pytest.raises(ValueError, match="cap exceeded"):
            reg.subscribe([_tcs()])
        assert _tcs().instrument_id not in reg._counts


class TestFeedRegistry:
    def _make_registry(self) -> tuple[FeedRegistry, MarketFeed, _FakeBroker, ReactiveBus]:
        feed, fake, bus = _make(_FakeBroker(has_depth_30=True))
        return FeedRegistry(feed), feed, fake, bus

    def test_subscribe_refcounts_across_clients(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.subscribe([_reliance()])
        reg.subscribe([_reliance()])  # second client, same instrument
        assert feed.instruments == {_reliance().instrument_id}
        assert len(fake.quote_subs) == 1  # subscribed once

    def test_last_client_unsubscribe_drops_stream(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.subscribe([_reliance()])
        reg.subscribe([_reliance()])
        reg.unsubscribe([_reliance()])  # one client leaves
        assert feed.instruments == {_reliance().instrument_id}
        assert feed.active is True
        reg.unsubscribe([_reliance()])  # last client leaves
        assert feed.active is False
        assert len(fake.unsubscribed) == 1

    def test_depth_enabled_when_any_client_requests(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.subscribe([_reliance()])  # quote-only client
        reg.subscribe([_tcs()], depth="30")  # depth client
        assert feed.depth_enabled is True
        assert len(fake.depth_30_subs) == 1

    def test_depth_gates_unsupported_exchange_without_ref_leak(self) -> None:
        """The gate must fire before any refcount or feed mutation.

        Uses an index venue, which is genuinely outside the supported set
        (NSE/NFO/BSE/BFO/MCX); MCX depth is supported and covered by
        ``TestDepthExchangeGate.test_depth_allowed_on_supported_venues``.
        """
        reg, feed, _, _ = self._make_registry()
        with pytest.raises(CapabilityNotSupportedError, match="not supported"):
            reg.subscribe([Index.of("IDX", "NIFTY")], depth="30")
        # Gate fires before any refcount mutation or feed subscription.
        assert reg.any_depth is False
        assert feed.instruments == frozenset()

    def test_depth_torn_down_when_last_depth_client_leaves(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.subscribe([_tcs()], depth="30")
        assert feed.depth_enabled is True
        reg.unsubscribe([_tcs()])
        assert reg.any_depth is False
        assert feed.depth_enabled is False

    def test_depth_kept_while_any_client_holds_depth(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.subscribe([_reliance()])
        reg.subscribe([_tcs()], depth="30")
        reg.unsubscribe([_tcs()])  # depth client leaves
        assert feed.depth_enabled is False
        reg.subscribe([_tcs()], depth="30")  # depth client returns
        assert feed.depth_enabled is True

    def test_release_is_connection_accounting_only(self) -> None:
        """Release never yanks a feed the app started for itself."""
        reg, feed, fake, _ = self._make_registry()
        # The app started the feed directly (not via the registry).
        feed.subscribe([_reliance()])
        reg.acquire()
        reg.release()  # the lone ws client leaves
        # Feed teardown belongs to the refcounts / session.stop() — the app's
        # instruments keep streaming.
        assert feed.active is True
        assert len(fake.unsubscribed) == 0

    def test_release_below_zero_is_safe(self) -> None:
        reg, feed, fake, _ = self._make_registry()
        reg.release()
        assert reg.connection_count == 0

    def test_failed_feed_subscribe_rolls_back_refcounts(self, monkeypatch) -> None:
        """A socket failure must not leave the instrument refcounted forever.

        The counts are taken before the broker call; without a rollback one
        failed subscribe pins the instrument (and its depth mode) for the life
        of the process, so it is never dropped when clients leave and the depth
        socket is never torn down.
        """
        reg, feed, fake, _ = self._make_registry()

        def boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("socket open failed")

        monkeypatch.setattr(feed, "subscribe", boom)
        with pytest.raises(RuntimeError, match="socket open failed"):
            reg.subscribe([_reliance()], depth="30")

        assert reg._counts == {}
        assert reg._depth_counts == {}
        # The registry is usable again at the correct refcount.
        monkeypatch.undo()
        reg.subscribe([_reliance()])
        assert reg._counts[_reliance().instrument_id] == 1

    def test_quote_client_leaving_keeps_another_clients_depth(self) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], depth="30", client="book")
        reg.subscribe([_reliance()], client="prices")
        reg.unsubscribe([_reliance()], client="prices")
        assert feed.depth_enabled is True
        assert feed.instruments == {_reliance().instrument_id}

    def test_repeated_subscribe_needs_one_release(self) -> None:
        reg, feed, _, _ = self._make_registry()
        for _ in range(3):
            reg.subscribe([_reliance()], depth="30", client="a")
        reg.unsubscribe([_reliance()], client="a")
        assert reg.any_depth is False
        assert feed.depth_enabled is False
        assert feed.instruments == set()

    def test_repeated_subscribe_restarts_a_stopped_feed(self) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], depth="30", client="a")
        feed.stop()
        reg.subscribe([_reliance()], depth="30", client="a")
        assert feed.depth_enabled is True

    def test_client_switches_between_quote_and_depth(self) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], client="a")
        reg.subscribe([_reliance()], depth="30", client="a")
        assert feed.depth_enabled is True
        reg.subscribe([_reliance()], client="a")
        assert feed.depth_enabled is False
        assert feed.instruments == {_reliance().instrument_id}

    def test_releasing_what_the_client_never_held_is_ignored(self) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], depth="30", client="a")
        reg.unsubscribe([_reliance()], client="b")
        assert feed.depth_enabled is True
        assert feed.instruments == {_reliance().instrument_id}

    def test_failed_resubscribe_keeps_earlier_holdings(self, monkeypatch) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], client="a")
        real = feed.subscribe
        monkeypatch.setattr(feed, "subscribe", MagicMock(side_effect=RuntimeError("down")))
        with pytest.raises(RuntimeError):
            reg.subscribe([_reliance(), _tcs()], depth="30", client="a")
        monkeypatch.setattr(feed, "subscribe", real)
        assert reg.any_depth is False
        reg.unsubscribe([_reliance()], client="a")
        assert feed.instruments == set()

    def test_joining_while_the_last_depth_client_leaves(self, monkeypatch) -> None:
        reg, feed, _, _ = self._make_registry()
        reg.subscribe([_reliance()], client="quotes")
        reg.subscribe([_reliance()], depth="30", client="old")
        stopping, proceed = threading.Event(), threading.Event()
        real_stop = feed.stop_depth

        def slow_stop(*args, **kwargs):
            stopping.set()
            assert proceed.wait(5)
            real_stop(*args, **kwargs)

        monkeypatch.setattr(feed, "stop_depth", slow_stop)
        leave = threading.Thread(
            target=reg.unsubscribe, args=([_reliance()],), kwargs={"client": "old"}
        )
        join = threading.Thread(
            target=reg.subscribe,
            args=([_reliance()],),
            kwargs={"depth": "30", "client": "new"},
        )
        leave.start()
        assert stopping.wait(5)
        join.start()
        time.sleep(0.1)
        proceed.set()
        leave.join(5)
        join.join(5)
        assert feed.depth_enabled is True


def test_depth_transitions_are_logged_and_counted(caplog) -> None:
    metrics = MetricsRegistry()
    feed = MarketFeed(broker=_FakeBroker(has_depth_30=True), bus=ReactiveBus(), metrics=metrics)
    reg = FeedRegistry(feed)
    with caplog.at_level("INFO"):
        reg.subscribe([_reliance()], depth="30", client="book")
        reg.subscribe([_reliance()], depth="30", client="book")  # nothing changes
        reg.unsubscribe([_reliance()], client="book")
    assert "depth started instruments=1" in caplog.text
    assert "depth stopped instruments=1 reason=last depth client left: book" in caplog.text
    assert metrics.get("feed_depth_transitions_total", action="started") == 1
    assert metrics.get("feed_depth_transitions_total", action="stopped") == 1


def test_stopping_the_feed_logs_the_depth_stop(caplog) -> None:
    feed, _, _ = _make(_FakeBroker(has_depth_30=True))
    feed.subscribe([_reliance()], depth="30")
    with caplog.at_level("INFO"):
        feed.stop()
    assert "depth stopped instruments=1 reason=feed stopped" in caplog.text


def test_released_and_refused_depth_are_logged(caplog, monkeypatch) -> None:
    feed, _, _ = _make()
    feed.subscribe([_reliance(), _tcs()], depth="20")
    with caplog.at_level("INFO"):
        feed.unsubscribe([_tcs()])
        feed.stop_depth()
        feed.stop_depth()  # already off: no second line
        assert "depth released instruments=1" in caplog.text
        assert caplog.text.count("depth stopped") == 1
        caplog.clear()
        refused, broker, _ = _make()
        monkeypatch.setattr(broker, "subscribe_depth", lambda *args: None)
        refused.subscribe([_reliance()], depth="20")
    assert "depth did not start instruments=1" in caplog.text
    assert "depth started" not in caplog.text


class TestFeedSupervisorIntegration:
    def test_start_enters_recovery_and_quote_records_event(self) -> None:
        from tradex_market_data.feed.readiness import FeedState

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())
        feed.start([_reliance()])

        assert feed.supervisor.state is FeedState.RESYNCHRONIZING
        assert feed.supervisor.last_event_at is None

        fake.emit_quote(_quote(_reliance()))

        assert feed.supervisor.state is FeedState.RESYNCHRONIZING
        assert feed.supervisor.last_event_at is not None

    def test_stop_marks_feed_degraded(self) -> None:
        from tradex_market_data.feed.readiness import FeedState

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())
        feed.start([_reliance()])
        feed.stop()

        assert feed.supervisor.state is FeedState.DEGRADED


    def test_stale_feed_marks_supervisor_degraded(self) -> None:
        from datetime import UTC, datetime, timedelta

        from tradex_market_data.feed.readiness import FeedState

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus(), stale_after=0.1)
        feed.start([_reliance()])
        feed._last_tick[_reliance().instrument_id] = datetime.now(UTC) - timedelta(seconds=1)
        feed.supervisor.recovery_succeeded(
            last_event_at=datetime.now(UTC),
            recovered_through=datetime.now(UTC),
        )

        feed.check_stale()

        assert feed.supervisor.state is FeedState.DEGRADED


class TestStaleFeed:
    def test_stale_feed_emitted_when_no_ticks(self) -> None:
        from datetime import UTC, datetime, timedelta

        from tradex_domain.events import StaleFeed

        fake = _FakeBroker()
        bus = ReactiveBus()
        feed = MarketFeed(broker=fake, bus=bus, stale_after=0.1)
        feed.subscribe([_reliance()])
        received: list[StaleFeed] = []
        bus.of_type(StaleFeed).subscribe(received.append)
        fake.emit_quote(_quote(_reliance()))
        # Make last tick appear stale
        iid = _reliance().instrument_id
        feed._last_tick[iid] = datetime.now(UTC) - timedelta(seconds=1)
        stale = feed.check_stale()
        assert len(stale) == 1
        assert len(received) == 1
        assert received[0].instrument == _reliance()
        assert received[0].age_seconds > 0.1
        assert received[0].last_timestamp is not None

    def test_stale_feed_not_emitted_when_fresh(self) -> None:
        from tradex_domain.events import StaleFeed

        fake = _FakeBroker()
        bus = ReactiveBus()
        feed = MarketFeed(broker=fake, bus=bus, stale_after=30.0)
        feed.subscribe([_reliance()])
        received: list[StaleFeed] = []
        bus.of_type(StaleFeed).subscribe(received.append)
        fake.emit_quote(_quote(_reliance()))
        stale = feed.check_stale()
        assert stale == []
        assert received == []

    def test_stale_feed_importable_from_runtime(self) -> None:
        from tradex_domain.events import StaleFeed as DomainStale
        from tradex_market_data.feed.service import StaleFeed as MFStale

        assert MFStale is DomainStale


class TestFeedRegistryThreadSafe:
    def test_feed_registry_thread_safe(self) -> None:
        import threading

        fake = _FakeBroker(has_depth_30=True)
        bus = ReactiveBus()
        feed = MarketFeed(broker=fake, bus=bus)
        reg = FeedRegistry(feed)
        # concurrent subscribes must not lose counts — requires lock
        assert hasattr(reg, "_lock")
        n_threads = 10
        n_iter = 100

        def worker() -> None:
            for _ in range(n_iter):
                reg.subscribe([_reliance()])

        threads = [threading.Thread(target=worker) for _ in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert reg._counts[_reliance().instrument_id] == n_threads * n_iter

    def test_market_feed_atomic_subscribe_no_phantom_on_failure(self) -> None:
        class FailingBroker(_FakeBroker):
            def subscribe_quotes(self, instruments, handler):  # type: ignore[override]
                raise RuntimeError("wire fail")

        fake = FailingBroker()
        bus = ReactiveBus()
        feed = MarketFeed(broker=fake, bus=bus)
        try:
            feed.subscribe([_reliance()])
        except RuntimeError:
            pass
        assert feed.instruments == frozenset()
        assert feed.active is False


# ---------------------------------------------------------------------------
# Wave A1: notify_reconnect and auto-recovery triggers
# ---------------------------------------------------------------------------


def _quote_ts(instrument: Instrument, ts: Any) -> Quote:
    """Helper: Quote with explicit timestamp for integrity-trigger tests."""
    from decimal import Decimal
    return Quote(instrument=instrument, ltp=Price(value=Decimal("100")), timestamp=ts)


class TestNotifyReconnect:
    """notify_reconnect() marks the supervisor RESYNCHRONIZING without running recovery."""

    def test_notify_reconnect_marks_resynchronizing(self) -> None:
        from tradex_market_data.feed.readiness import FeedState

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())
        # Start and reach READY via manual supervisor manipulation.
        feed.start([_reliance()])
        feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)
        assert feed.supervisor.state is FeedState.READY

        feed.notify_reconnect()

        assert feed.supervisor.state is FeedState.RESYNCHRONIZING
        assert feed.supervisor.ready is False

    def test_notify_reconnect_increments_generation(self) -> None:
        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())
        feed.start([_reliance()])  # generation = 1
        feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)

        gen_before = feed.supervisor.generation
        feed.notify_reconnect()

        assert feed.supervisor.generation == gen_before + 1

    def test_notify_reconnect_does_not_auto_recover(self) -> None:
        """notify_reconnect must never call the recovery coordinator automatically."""
        from tradex_market_data.feed.recovery import FeedRecoveryOutcome

        calls: list[int] = []

        class _FakeRecovery:
            def recover(self) -> object:
                calls.append(1)
                return FeedRecoveryOutcome(ok=True, generation=1)

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())
        feed.set_recovery(_FakeRecovery())
        # start() is the cold boot and drives recovery itself — it is the one
        # moment the feed has to become ready — so by the time this test's
        # subject is reached recovery has already run once. What it must never
        # do is run again.
        feed.start([_reliance()])
        assert len(calls) == 1, "the cold start should have run recovery once"

        feed.notify_reconnect()

        # Recovery must NOT have been called implicitly.
        assert len(calls) == 1, (
            "notify_reconnect ran the recovery coordinator again "
            f"({len(calls)} calls); a demotion is not a reconciliation"
        )


class TestAutoRecoveryTriggers:
    """LARGE_JUMP / MISSING_BAR violations trigger the recovery coordinator."""

    def _make_ready_feed(self) -> tuple[MarketFeed, _FakeBroker]:
        from tradex_market_data.feed.integrity import FeedIntegrityTracker

        fake = _FakeBroker()
        integrity = FeedIntegrityTracker(large_jump_seconds=1.0)
        feed = MarketFeed(broker=fake, bus=ReactiveBus(), integrity=integrity)
        feed.subscribe([_reliance()])
        feed.supervisor.recovery_started()
        feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)
        return feed, fake

    def test_large_jump_triggers_recovery(self) -> None:
        import threading
        from datetime import UTC, datetime

        recovery_called = threading.Event()

        class _FakeRecovery:
            def recover(self) -> object:
                recovery_called.set()
                return None

        feed, fake = self._make_ready_feed()
        feed.set_recovery(_FakeRecovery())

        t1 = datetime(2026, 9, 24, 10, 0, 0, tzinfo=UTC)
        t2 = datetime(2026, 9, 24, 10, 5, 0, tzinfo=UTC)  # 5-min jump > 1s threshold
        fake.emit_quote(_quote_ts(_reliance(), t1))
        fake.emit_quote(_quote_ts(_reliance(), t2))

        assert recovery_called.wait(timeout=2.0), "Recovery not triggered on LARGE_JUMP"

    def test_large_jump_does_not_double_trigger(self) -> None:
        """A second LARGE_JUMP while recovery is already running is a no-op."""
        import threading
        import time
        from datetime import UTC, datetime

        calls: list[None] = []
        barrier = threading.Barrier(2)

        class _SlowRecovery:
            def recover(self) -> object:
                calls.append(None)
                try:
                    barrier.wait(timeout=2.0)
                except threading.BrokenBarrierError:
                    pass
                return None

        feed, fake = self._make_ready_feed()
        feed.set_recovery(_SlowRecovery())

        t0 = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
        t1 = datetime(2026, 9, 24, 10, 5, tzinfo=UTC)
        t2 = datetime(2026, 9, 24, 10, 10, tzinfo=UTC)
        fake.emit_quote(_quote_ts(_reliance(), t0))
        fake.emit_quote(_quote_ts(_reliance(), t1))  # triggers recovery → RESYNCHRONIZING
        time.sleep(0.05)  # let daemon thread start and call recovery_started()
        fake.emit_quote(_quote_ts(_reliance(), t2))  # second jump: already RESYNCHRONIZING → no-op

        barrier.wait(timeout=2.0)
        assert len(calls) == 1, "Recovery was double-triggered"

    def test_missing_bar_triggers_recovery(self) -> None:
        import threading

        from tradex_market_data.aggregator import BarFrame
        from tradex_market_data.feed.integrity import FeedIntegrityTracker

        recovery_called = threading.Event()

        class _FakeRecovery:
            def recover(self) -> object:
                recovery_called.set()
                return None

        fake = _FakeBroker()
        integrity = FeedIntegrityTracker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus(), integrity=integrity)
        feed.set_recovery(_FakeRecovery())
        feed.supervisor.recovery_started()
        feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)

        base = 1_774_000_000
        # First bar establishes anchor; second has a gap (120s = 1 missing 1m bar).
        feed.on_bar_frame(BarFrame("NSE:RELIANCE", "1m", base, 1.0, 1.0, 1.0, 1.0, 1.0, True))
        feed.on_bar_frame(BarFrame("NSE:RELIANCE", "1m", base + 120, 1.0, 1.0, 1.0, 1.0, 1.0, True))

        assert recovery_called.wait(timeout=2.0), "Recovery not triggered on MISSING_BAR"

    def test_duplicate_bar_does_not_trigger_recovery(self) -> None:
        """Duplicate closed bars (DUPLICATE_CLOSED_BAR) must NOT trigger recovery."""
        import threading

        from tradex_market_data.aggregator import BarFrame
        from tradex_market_data.feed.integrity import FeedIntegrityTracker

        recovery_called = threading.Event()

        class _FakeRecovery:
            def recover(self) -> object:
                recovery_called.set()
                return None

        fake = _FakeBroker()
        integrity = FeedIntegrityTracker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus(), integrity=integrity)
        feed.set_recovery(_FakeRecovery())
        feed.supervisor.recovery_started()
        feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)

        base = 1_774_000_000
        feed.on_bar_frame(BarFrame("NSE:RELIANCE", "1m", base, 1.0, 1.0, 1.0, 1.0, 1.0, True))
        feed.on_bar_frame(BarFrame("NSE:RELIANCE", "1m", base, 1.0, 1.0, 1.0, 1.0, 1.0, True))

        assert not recovery_called.wait(timeout=0.2), (
            "Recovery incorrectly triggered on duplicate bar"
        )

    def test_no_recovery_without_coordinator(self) -> None:
        """Violations without a wired coordinator are observation-only (no crash)."""
        from datetime import UTC, datetime

        from tradex_market_data.feed.integrity import FeedIntegrityTracker

        fake = _FakeBroker()
        integrity = FeedIntegrityTracker(large_jump_seconds=1.0)
        feed = MarketFeed(broker=fake, bus=ReactiveBus(), integrity=integrity)
        feed.subscribe([_reliance()])

        t1 = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
        t2 = datetime(2026, 9, 24, 10, 5, tzinfo=UTC)
        # Must not raise even with no recovery coordinator wired.
        fake.emit_quote(_quote_ts(_reliance(), t1))
        fake.emit_quote(_quote_ts(_reliance(), t2))

    def test_on_bar_frame_is_noop_without_integrity_tracker(self) -> None:
        """on_bar_frame with no integrity tracker must not crash."""
        from tradex_market_data.aggregator import BarFrame

        fake = _FakeBroker()
        feed = MarketFeed(broker=fake, bus=ReactiveBus())  # no integrity tracker
        # Must not raise.
        feed.on_bar_frame(
            BarFrame("NSE:RELIANCE", "1m", 1_774_000_000, 1.0, 1.0, 1.0, 1.0, 1.0, True)
        )


class TestStreamFailover:
    """A dead stream (the whole tape silent in market hours) moves to the next
    connected broker; one quiet symbol, a closed market, or a standby that
    refuses the subscription does not move it."""

    @staticmethod
    def _silent_feed(
        monkeypatch: Any, *, in_session: bool = True, quiet: int = 2
    ) -> tuple[MarketFeed, _FakeBroker, _FakeBroker, ReactiveBus]:
        from datetime import UTC, datetime, timedelta

        from tradex_market_data.feed import service

        monkeypatch.setattr(service, "in_session_hours", lambda now: in_session)
        a, b = _FakeBroker(), _FakeBroker()
        bus = ReactiveBus()
        feed = MarketFeed(broker=a, bus=bus, stale_after=30.0)
        feed.set_brokers({"dhan": a, "upstox": b})
        both = [_reliance(), _tcs()]
        feed.subscribe(both)
        for inst in both:
            a.emit_quote(_quote(inst))
        for inst in both[:quiet]:
            feed._last_tick[inst.instrument_id] = datetime.now(UTC) - timedelta(seconds=60)
        return feed, a, b, bus

    def test_a_silent_tape_moves_to_the_standby_and_keeps_publishing(
        self, monkeypatch: Any
    ) -> None:
        feed, a, b, bus = self._silent_feed(monkeypatch)
        assert feed.source == "dhan"
        feed.check_stale()
        assert feed.source == "upstox"
        assert [i.instrument_id for i in b.quote_subs[0][0]] == [
            _reliance().instrument_id, _tcs().instrument_id,
        ]
        assert a.unsubscribed and b.reconnect_hook is not None
        # The abandoned socket keeps reconnecting: its hook must be gone, or
        # each reopen marks the healthy feed as recovering again.
        assert a.reconnect_hook is None
        seen: list[Quote] = []
        bus.of_type(Quote).subscribe(seen.append)
        a.emit_quote(_quote(_reliance()))  # the old stream no longer feeds the bus
        assert seen == []
        b.emit_quote(_quote(_reliance(), "1320"))
        assert len(seen) == 1

    def test_a_standby_that_has_not_ticked_is_not_left_again(self, monkeypatch: Any) -> None:
        feed, a, _b, _bus = self._silent_feed(monkeypatch)
        feed.check_stale()
        feed.check_stale()  # still silent: both venues quiet, no ping-pong
        assert feed.source == "upstox"
        assert len(a.quote_subs) == 1

    def test_one_quiet_symbol_does_not_move_the_stream(self, monkeypatch: Any) -> None:
        feed, _a, b, _bus = self._silent_feed(monkeypatch, quiet=1)
        assert len(feed.check_stale()) == 1
        assert feed.source == "dhan" and b.quote_subs == []

    def test_a_closed_market_does_not_move_the_stream(self, monkeypatch: Any) -> None:
        feed, _a, b, _bus = self._silent_feed(monkeypatch, in_session=False)
        feed.check_stale()
        assert feed.source == "dhan" and b.quote_subs == []

    def test_a_standby_that_refuses_leaves_the_feed_where_it_was(
        self, monkeypatch: Any
    ) -> None:
        feed, a, b, _bus = self._silent_feed(monkeypatch)

        def refuse(instruments: Any, handler: Any) -> str:
            raise OSError("standby socket down")

        b.subscribe_quotes = refuse  # type: ignore[method-assign]
        feed.check_stale()
        assert feed.source == "dhan" and a.unsubscribed == []


def test_monitor_publishes_stream_gauges() -> None:
    metrics = MetricsRegistry()
    feed, _, _ = _make(_FakeBroker(has_depth_30=True))
    feed.subscribe([_reliance(), _tcs()])
    feed.subscribe([_reliance()], depth="30")
    FeedStaleMonitor(feed, metrics=metrics).poll_once()
    assert metrics.get("feed_broker_streams") == 2
    assert metrics.get("feed_subscribed_instruments", channel="quote") == 2
    assert metrics.get("feed_subscribed_instruments", channel="depth") == 1
