"""R02: the boot tape is subscribed on MarketFeed directly, before FeedRegistry
exists. A client that subscribes then unsubscribes a tape symbol must not drop
it from the feed or the wire (and the supervisor must not go DEGRADED)."""

from __future__ import annotations

import sys
from pathlib import Path

from tradex_domain.instruments import Equity
from tradex_market_data.feed.readiness import FeedState
from tradex_market_data.feed.service import FeedRegistry, MarketFeed
from tradex_reactive.bus import ReactiveBus

# Sibling test module: this directory is not a package, so it goes on the path.
sys.path.insert(0, str(Path(__file__).parent))
from test_market_feed import _FakeBroker  # noqa: E402

RELIANCE = Equity.of("NSE", "RELIANCE")
TCS = Equity.of("NSE", "TCS")


def _boot_feed() -> tuple[MarketFeed, _FakeBroker]:
    broker = _FakeBroker()
    feed = MarketFeed(broker=broker, bus=ReactiveBus())
    feed.start([RELIANCE])  # the boot tape, bypassing any registry
    feed.supervisor.recovery_started()
    feed.supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)
    return feed, broker


def test_client_unsubscribe_keeps_boot_tape_symbol() -> None:
    feed, broker = _boot_feed()
    registry = FeedRegistry(feed)
    registry.subscribe([RELIANCE])
    registry.unsubscribe([RELIANCE])
    assert RELIANCE.instrument_id in feed.instruments
    assert broker.unsubscribed_instruments_calls == []
    assert feed.supervisor.state is FeedState.READY


def test_unmatched_unsubscribe_of_tape_symbol_is_ignored() -> None:
    feed, broker = _boot_feed()
    registry = FeedRegistry(feed)
    registry.unsubscribe([RELIANCE])
    assert RELIANCE.instrument_id in feed.instruments
    assert broker.unsubscribed_instruments_calls == []


def test_registry_added_symbol_still_dropped_by_last_client() -> None:
    feed, broker = _boot_feed()
    registry = FeedRegistry(feed)
    registry.subscribe([TCS])
    registry.unsubscribe([TCS])
    assert TCS.instrument_id not in feed.instruments
    assert RELIANCE.instrument_id in feed.instruments
