"""Tests for fail-closed feed recovery (runtime.feed_recovery)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tradex_domain.events import FeedRecovered
from tradex_domain.instruments import Equity, Instrument
from tradex_market_data.aggregator import BarFrame
from tradex_market_data.feed.readiness import FeedState, FeedSupervisor
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
from tradex_reactive.bus import ReactiveBus
from tradex_runtime.metrics import MetricsRegistry

_EVENT_AT = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
_BASE_EPOCH = int(_EVENT_AT.timestamp())
#: The coordinator clock for scenarios that do not pin one: two minutes after
#: the last event, so a replay ending at ``_BASE_EPOCH`` has no tail hole (the
#: bucket that starts at the clock instant is still forming, never missing).
_NOW = datetime(2026, 9, 24, 4, 2, tzinfo=UTC)


def _reliance() -> Instrument:
    return Equity.of("NSE", "RELIANCE")


def _bar(epoch: int, *, symbol: str = "RELIANCE") -> BarFrame:
    return BarFrame(
        instrument=f"NSE:{symbol}",
        timeframe="1m",
        time=epoch,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=1.0,
        closed=True,
    )


class _FakeFeed:
    """Feed shape the coordinator needs (supervisor + instrument snapshot)."""

    def __init__(self, instruments: tuple[Instrument, ...]) -> None:
        self.supervisor = FeedSupervisor()
        self._instruments = instruments

    def snapshot_instruments(self) -> tuple[Instrument, ...]:
        return self._instruments


class _Provider:
    def __init__(self, bars: object = ()) -> None:
        self.bars = bars
        self.calls: list[tuple[str, str, object, object]] = []

    def fetch_bars(self, instrument, timeframe, start, end):  # noqa: ANN001
        self.calls.append((str(instrument.instrument_id), timeframe, start, end))
        if isinstance(self.bars, Exception):
            raise self.bars
        return self.bars


class _ExplodingProvider:
    def fetch_bars(self, instrument, timeframe, start, end):  # noqa: ANN001
        raise RuntimeError("history API down")


def _feed_ready_for_recovery() -> _FakeFeed:
    feed = _FakeFeed((_reliance(),))
    feed.supervisor.connected()
    feed.supervisor.recovery_started()
    feed.supervisor.recovery_succeeded(
        last_event_at=_EVENT_AT, recovered_through=_EVENT_AT
    )
    feed.supervisor.disconnected()  # the reconnect that triggered recovery
    return feed


def _coordinator(feed: _FakeFeed, **kwargs: object) -> FeedRecoveryCoordinator:
    kwargs.setdefault("clock", lambda: _NOW)
    return FeedRecoveryCoordinator(feed, supervisor=feed.supervisor, **kwargs)


def test_without_history_provider_recovery_fails_closed() -> None:
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(feed)

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "history provider" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED


def test_without_instruments_recovery_fails() -> None:
    feed = _FakeFeed(())
    feed.supervisor.connected()
    coordinator = _coordinator(feed, history_provider=_Provider([_bar(_BASE_EPOCH)]))

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert outcome.error == "no instruments subscribed"
    assert feed.supervisor.state is FeedState.HALTED


def test_provider_failure_halts_and_counts() -> None:
    registry = MetricsRegistry()
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_ExplodingProvider(),
        metrics=registry,
    )

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "history API down" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED
    assert registry.get("feed_recovery_failures_total") == 1


def test_successful_recovery_reaches_ready_and_publishes_event() -> None:
    bus = ReactiveBus()
    received: list[FeedRecovered] = []
    bus.of_type(FeedRecovered).subscribe(received.append)
    feed = _feed_ready_for_recovery()
    provider = _Provider([_bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)])
    coordinator = _coordinator(feed, history_provider=provider, bus=bus)

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.bars_replayed == 2
    assert outcome.missing_bars == 0
    assert outcome.generation == 1
    assert feed.supervisor.state is FeedState.READY
    assert feed.supervisor.ready is True
    assert len(received) == 1
    assert received[0].generation == 1
    assert received[0].bars_replayed == 2
    assert received[0].instruments == ("NSE:RELIANCE",)


def test_recovery_dedupes_replayed_bars() -> None:
    feed = _feed_ready_for_recovery()
    bar = _bar(_BASE_EPOCH)
    coordinator = _coordinator(feed, history_provider=_Provider([bar, bar]))

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.bars_replayed == 1


def test_recovery_counts_missing_bars_from_last_closed_bar() -> None:
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH + 180)]),
    )
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.missing_bars == 2


def test_hole_over_allowance_fails_closed_and_halts() -> None:
    """F-43: a replay whose hole exceeds the allowance must not return READY.

    The docstring promises the feed goes HALTED when the replay proves a hole
    larger than the allowance. Counting the hole was never enough -- this is
    the control that fails when the gate is removed, and it pins the *default*
    allowance so a config change cannot quietly widen what is tolerated.
    """
    feed = _feed_ready_for_recovery()
    registry = MetricsRegistry()
    coordinator = _coordinator(
        feed,
        # Last closed bar at _BASE_EPOCH, first replayed bar at +1800 => 29
        # missing, over the default allowance of 20.
        history_provider=_Provider([_bar(_BASE_EPOCH + 1800)]),
        metrics=registry,
    )
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "29 missing bars" in str(outcome.error)
    assert "allowance of 20" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED
    assert registry.get("feed_recovery_failures_total") == 1


def test_hole_at_default_allowance_still_reaches_ready() -> None:
    """F-43 positive control: a hole exactly at the allowance is tolerated."""
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        # +1260 => exactly 20 missing, the default allowance. The bound is
        # inclusive: rejecting at the limit would halt on any 20-minute hole.
        history_provider=_Provider([_bar(_BASE_EPOCH + 1260)]),
    )
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.missing_bars == 20
    assert feed.supervisor.state is FeedState.READY


def test_allowance_is_configurable() -> None:
    """F-43: the bound is configuration, not a constant buried in recover().

    A 2-bar hole is under the default of 20, so this only fails closed because
    the coordinator was told 1.
    """
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH + 180)]),
        max_missing_bars=1,
    )
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert feed.supervisor.state is FeedState.HALTED


def test_zero_allowance_tolerates_no_hole() -> None:
    """F-43: ``0`` is a real bound, not a disabled switch.

    A one-bar hole (last closed at T, first replayed at T+120) is rejected,
    while the same shape under the default allowance is accepted.
    """
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH + 120)]),
        max_missing_bars=0,
    )
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    assert coordinator.recover().ok is False


def test_negative_allowance_is_rejected() -> None:
    feed = _feed_ready_for_recovery()

    with pytest.raises(ValueError):
        _coordinator(feed, max_missing_bars=-1)


def test_fetch_window_starts_at_last_closed_bar() -> None:
    feed = _feed_ready_for_recovery()
    provider = _Provider([_bar(_BASE_EPOCH + 60)])
    coordinator = _coordinator(feed, history_provider=provider)
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    coordinator.recover()

    _, _, start, end = provider.calls[0]
    assert start == datetime.fromtimestamp(_BASE_EPOCH, tz=UTC)
    assert end >= start


def test_seeding_hook_receives_recovered_bars() -> None:
    feed = _feed_ready_for_recovery()
    seeded: list[tuple[object, ...]] = []
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH + 60), _bar(_BASE_EPOCH)]),
        on_history=seeded.append,
    )

    coordinator.recover()

    assert len(seeded) == 1
    assert [bar.time for bar in seeded[0]] == [_BASE_EPOCH, _BASE_EPOCH + 60]


def test_seeding_failure_fails_closed() -> None:
    def _boom(bars: object) -> None:
        raise RuntimeError("aggregator unavailable")

    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH)]),
        on_history=_boom,
    )

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "history seeding failed" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED


def test_empty_replay_with_no_prior_event_fails_closed() -> None:
    feed = _FakeFeed((_reliance(),))
    feed.supervisor.connected()
    feed.supervisor.recovery_started()
    coordinator = _coordinator(feed, history_provider=_Provider([]))

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert outcome.error == "history replay returned no bars"
    assert feed.supervisor.state is FeedState.HALTED


def test_empty_replay_with_prior_event_is_accepted() -> None:
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(feed, history_provider=_Provider([]))

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.bars_replayed == 0
    assert feed.supervisor.state is FeedState.READY


def test_empty_replay_three_hours_after_last_event_fails_closed() -> None:
    """Task 10 (11): the tail is a hole, not a quiet tape.

    An empty replay with a prior event used to be accepted unconditionally, so
    a three-hour outage whose history fetch came back empty still opened the
    gate READY. The buckets that should have closed between the last event
    and the recovery instant are missing bars like any interior hole.
    """
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([]),
        clock=lambda: datetime(2026, 9, 24, 7, 0, tzinfo=UTC),
    )

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "missing bars" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED
    assert feed.supervisor.ready is False


def test_replay_ending_long_before_the_recovery_instant_fails_closed() -> None:
    """Task 10 (11): head/internal counting alone misses a stale tail.

    Replay delivers the ``_BASE_EPOCH`` bar and nothing after it, yet the
    recovery instant is three hours later: 179 buckets (the ones starting at
    +60s through +10740s) should have closed by then and did not arrive.
    """
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH)]),
        clock=lambda: datetime(2026, 9, 24, 7, 0, tzinfo=UTC),
    )

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert "179 missing bars" in str(outcome.error)
    assert feed.supervisor.state is FeedState.HALTED


def test_tail_hole_within_allowance_still_reaches_ready() -> None:
    """Positive control: a short tail inside the allowance is tolerated.

    The last replayed bar is ``_BASE_EPOCH`` and the recovery instant is ten
    minutes later, so the nine buckets that should have closed in between are
    missing -- inside the default allowance of 20. (The bucket starting at
    the recovery instant is still forming, so it is not missing.)
    """
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(
        feed,
        history_provider=_Provider([_bar(_BASE_EPOCH)]),
        clock=lambda: datetime(2026, 9, 24, 4, 10, tzinfo=UTC),
    )

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.missing_bars == 9
    assert feed.supervisor.state is FeedState.READY


def test_record_closed_bar_keeps_the_newest() -> None:
    feed = _feed_ready_for_recovery()
    coordinator = _coordinator(feed)

    coordinator.record_closed_bar(_bar(_BASE_EPOCH + 60))
    coordinator.record_closed_bar(_bar(_BASE_EPOCH))

    assert coordinator.last_closed_bar("NSE:RELIANCE").time == _BASE_EPOCH + 60
