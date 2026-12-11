"""Task 10 (11): recovered bars reach strategies before the gate opens.

The coordinator counted recovered bars and, in the production composition,
discarded them: it was built with no ``on_history`` hook, and the session bar
aggregator was wired without an ``on_bar_frame`` hook, so neither delivery
nor ``record_closed_bar`` had a production caller. Strategies' indicators
never saw the disconnect window, yet the supervisor still went READY.

These tests mirror the production boot order, not the coordinator in
isolation: the coordinator is constructed first (as ``_compose_live_feed``
does), the ``SessionBarAggregator`` second (as ``boot`` does, with the
coordinator's ``record_closed_bar`` as its frame hook), and the coordinator's
history hook is then bound to the aggregator (as ``boot`` now does before
the feed's cold start). Bars are asserted on the bus ``Candle`` stream --
the exact stream ``ReactiveStrategyEngine`` subscribes to -- and the
supervisor state is sampled inside the delivery hook to prove delivery
precedes READY.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tradex_domain.instruments import Equity, Instrument
from tradex_domain.market import Candle
from tradex_market_data.aggregator import BarFrame, SessionBarAggregator
from tradex_market_data.feed.readiness import FeedState, FeedSupervisor
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
from tradex_reactive.bus import ReactiveBus

_EVENT_AT = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
_BASE_EPOCH = int(_EVENT_AT.timestamp())
#: Two minutes after the last event: no tail hole for a replay ending at
#: ``_BASE_EPOCH + 60`` (the bucket starting at the clock instant is forming).
_NOW = datetime(2026, 9, 24, 4, 2, tzinfo=UTC)
_RELIANCE = Equity.of("NSE", "RELIANCE")


def _bar(epoch: int) -> BarFrame:
    return BarFrame(
        instrument="NSE:RELIANCE",
        timeframe="1m",
        time=epoch,
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=10.0,
        closed=True,
    )


class _FakeFeed:
    def __init__(self, instruments: tuple[Instrument, ...]) -> None:
        self.supervisor = FeedSupervisor()
        self._instruments = instruments

    def snapshot_instruments(self) -> tuple[Instrument, ...]:
        return self._instruments


class _Provider:
    def __init__(self, bars: object) -> None:
        self.bars = bars

    def fetch_bars(self, instrument, timeframe, start, end):  # noqa: ANN001
        return self.bars


def _feed_after_disconnect() -> _FakeFeed:
    feed = _FakeFeed((_RELIANCE,))
    feed.supervisor.connected()
    feed.supervisor.recovery_started()
    feed.supervisor.recovery_succeeded(
        last_event_at=_EVENT_AT, recovered_through=_EVENT_AT
    )
    feed.supervisor.disconnected()
    return feed


def _wired(bars: object):
    """Coordinator + aggregator wired in boot order; returns the pieces."""
    feed = _feed_after_disconnect()
    bus = ReactiveBus()
    candles: list[Candle] = []
    bus.of_type(Candle).subscribe(candles.append)
    coordinator = FeedRecoveryCoordinator(
        feed,
        supervisor=feed.supervisor,
        history_provider=_Provider(bars),
        clock=lambda: _NOW,
    )
    aggregator = SessionBarAggregator(
        bus,
        [_RELIANCE],
        on_bar_frame=coordinator.record_closed_bar,
    )
    states_at_delivery: list[FeedState] = []

    def _deliver(recovered: tuple) -> None:
        states_at_delivery.append(feed.supervisor.state)
        aggregator.ingest_recovered_bars(recovered)

    coordinator.set_on_history(_deliver)
    return feed, bus, candles, coordinator, aggregator, states_at_delivery


def test_recovered_bars_reach_the_bus_before_ready_deduped_and_sorted() -> None:
    feed, _bus, candles, coordinator, _agg, states = _wired(
        # Duplicate and out of order, as a history fetch may well return.
        [_bar(_BASE_EPOCH + 60), _bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)]
    )

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.bars_replayed == 2
    # Delivery happened, in time order, exactly once per bar...
    assert [int(c.timestamp.timestamp()) for c in candles] == [
        _BASE_EPOCH,
        _BASE_EPOCH + 60,
    ]
    # ...and strictly before the supervisor was allowed to say READY.
    assert states and all(state is not FeedState.READY for state in states)
    assert feed.supervisor.state is FeedState.READY


def test_recovered_bars_advance_the_coordinator_and_aggregator_last_closed() -> None:
    """The live-path records exist after recovery, not just the Candles.

    ``record_closed_bar`` (via the aggregator's frame hook) is what makes the
    *next* recovery fetch from the recovered bar instead of re-counting the
    same hole, and the aggregator's ``last_closed_time`` is what keeps a
    duplicate replay from being published a second time.
    """
    _feed, _bus, candles, coordinator, aggregator, _states = _wired(
        [_bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)]
    )

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert coordinator.last_closed_bar("NSE:RELIANCE").time == _BASE_EPOCH + 60
    agg = aggregator.aggregator_for("NSE:RELIANCE")
    assert agg is not None
    assert agg.last_closed_time == _BASE_EPOCH + 60
    assert len(candles) == 2


def test_a_second_recovery_does_not_republish_the_same_bars() -> None:
    """Dedupe is across recoveries, not only within one replay.

    The provider ignores the fetch window and returns the same bars again;
    the aggregator's ledger (fed by the first delivery) must refuse the
    duplicates so a strategy's indicator never ingests a bar twice.
    """
    feed, _bus, candles, coordinator, _agg, _states = _wired(
        [_bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)]
    )
    assert coordinator.recover().ok is True
    assert len(candles) == 2

    feed.supervisor.disconnected()  # the next reconnect
    outcome = coordinator.recover()

    assert outcome.ok is True
    assert len(candles) == 2, "recovered bars were published twice"
