"""Increment 3a: recovery epoch regressions (Finding 6, probes P1/P2).

A blocked recovery must not apply its verdict after the feed stopped,
disconnected, or reconnected to a new generation: no READY, no HALTED,
no history seeding of closed-bar anchors, no ``FeedRecovered`` publish.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from tradex_domain.events import FeedRecovered
from tradex_domain.instruments import Equity, Instrument
from tradex_market_data.aggregator import BarFrame
from tradex_market_data.feed.readiness import FeedState, FeedSupervisor
from tradex_market_data.feed.recovery import FeedRecoveryCoordinator
from tradex_reactive.bus import ReactiveBus

_EVENT_AT = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
_BASE_EPOCH = int(_EVENT_AT.timestamp())
_NOW = datetime(2026, 9, 24, 4, 2, tzinfo=UTC)
_TS = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)


def _bar(epoch: int) -> BarFrame:
    return BarFrame(
        instrument="NSE:RELIANCE",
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
    def __init__(self, instruments: tuple[Instrument, ...] = ()) -> None:
        self.supervisor = FeedSupervisor()
        self._instruments = instruments or (Equity.of("NSE", "RELIANCE"),)

    def snapshot_instruments(self) -> tuple[Instrument, ...]:
        return self._instruments


class _BlockingProvider:
    """Fetch that parks until released, so the test can invalidate mid-flight."""

    def __init__(self, bars: object = (), *, error: Exception | None = None) -> None:
        self.bars = bars
        self.error = error
        self.entered = threading.Event()
        self.release = threading.Event()

    def fetch_bars(self, instrument: Any, timeframe: str, start: Any, end: Any) -> Any:
        self.entered.set()
        assert self.release.wait(5.0), "test forgot to release the blocked fetch"
        if self.error is not None:
            raise self.error
        return self.bars


class _StaticProvider:
    def __init__(self, bars: object = ()) -> None:
        self.bars = bars

    def fetch_bars(self, instrument: Any, timeframe: str, start: Any, end: Any) -> Any:
        return self.bars


def _coordinator(
    feed: _FakeFeed,
    provider: Any,
    *,
    on_history: Callable[[tuple[Any, ...]], None] | None = None,
    bus: Any | None = None,
) -> FeedRecoveryCoordinator:
    return FeedRecoveryCoordinator(
        feed,
        supervisor=feed.supervisor,
        history_provider=provider,
        on_history=on_history,
        bus=bus,
        clock=lambda: _NOW,
    )


def _run_blocked_recovery(
    coordinator: FeedRecoveryCoordinator, provider: _BlockingProvider
) -> dict[str, Any]:
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = coordinator.recover()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert provider.entered.wait(5.0), "recovery never reached the history fetch"
    return {"thread": thread, "outcome": outcome}


def _finish(board: dict[str, Any], provider: _BlockingProvider) -> Any:
    provider.release.set()
    board["thread"].join(5.0)
    assert not board["thread"].is_alive(), "recovery thread did not finish"
    assert "error" not in board["outcome"], f"recover() raised: {board['outcome'].get('error')!r}"
    return board["outcome"]["result"]


def _ready_feed() -> _FakeFeed:
    feed = _FakeFeed()
    feed.supervisor.connected()
    epoch = feed.supervisor.recovery_started()
    feed.supervisor.recovery_succeeded(
        last_event_at=_EVENT_AT, recovered_through=_EVENT_AT, epoch=epoch
    )
    assert feed.supervisor.ready
    return feed


# -- supervisor epoch primitives -------------------------------------------


def test_supervisor_rejects_stale_success_after_disconnect() -> None:
    sup = FeedSupervisor()
    sup.connected()
    epoch = sup.recovery_started()
    sup.disconnected()

    result = sup.recovery_succeeded(
        last_event_at=_TS, recovered_through=_TS, epoch=epoch
    )

    assert result.ok is False
    assert sup.state is not FeedState.READY
    assert not sup.ready


def test_supervisor_rejects_stale_failure_after_reconnect() -> None:
    sup = FeedSupervisor()
    sup.connected()
    epoch = sup.recovery_started()
    sup.connected()  # new generation supersedes the in-flight recovery
    sup.recovery_started()

    result = sup.recovery_failed("late failure", epoch=epoch)

    assert result.ok is False
    assert sup.state is FeedState.RESYNCHRONIZING
    assert sup.state is not FeedState.HALTED


def test_supervisor_accepts_current_epoch_success() -> None:
    sup = FeedSupervisor()
    sup.connected()
    epoch = sup.recovery_started()

    result = sup.recovery_succeeded(
        last_event_at=_TS, recovered_through=_TS, epoch=epoch
    )

    assert result.ok is True
    assert sup.ready
    assert sup.is_current(epoch)


def test_epochless_success_is_rejected_once_an_epoch_exists() -> None:
    """Legacy (epoch-less) callers must not resurrect readiness either."""
    sup = FeedSupervisor()
    sup.connected()
    sup.recovery_started()
    sup.disconnected()

    result = sup.recovery_succeeded(last_event_at=_TS, recovered_through=_TS)

    assert result.ok is False
    assert not sup.ready


def test_connected_invalidates_epoch_and_bumps_generation() -> None:
    sup = FeedSupervisor()
    sup.connected()
    epoch = sup.recovery_started()
    assert sup.is_current(epoch)
    sup.disconnected()
    assert not sup.is_current(epoch)
    sup.connected()
    assert sup.generation == 2
    assert not sup.is_current(epoch)


# -- coordinator end-to-end (blocked fetch, invalidate mid-flight) ---------


def test_late_success_after_disconnect_does_not_seed_publish_or_ready() -> None:
    feed = _ready_feed()
    bus = ReactiveBus()
    received: list[FeedRecovered] = []
    bus.of_type(FeedRecovered).subscribe(received.append)
    seeded: list[tuple[Any, ...]] = []
    provider = _BlockingProvider([_bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)])
    coordinator = _coordinator(feed, provider, on_history=seeded.append, bus=bus)

    board = _run_blocked_recovery(coordinator, provider)
    feed.supervisor.disconnected()
    outcome = _finish(board, provider)

    assert outcome.ok is False
    assert feed.supervisor.state is FeedState.DEGRADED
    assert not feed.supervisor.ready
    assert seeded == []
    assert received == []
    # No closed-bar anchors recorded from the stale replay either.
    assert coordinator.last_closed_bar("NSE:RELIANCE") is None


def test_late_failure_after_reconnect_does_not_halt_new_generation() -> None:
    feed = _ready_feed()
    provider = _BlockingProvider(error=RuntimeError("history API down"))
    coordinator = _coordinator(feed, provider)

    board = _run_blocked_recovery(coordinator, provider)
    feed.supervisor.connected()  # generation 2
    feed.supervisor.recovery_started()
    outcome = _finish(board, provider)

    assert outcome.ok is False
    assert feed.supervisor.state is FeedState.RESYNCHRONIZING
    assert feed.supervisor.state is not FeedState.HALTED
    assert feed.supervisor.generation == 2


def test_late_success_after_stop_disconnect_does_not_ready() -> None:
    """stop() reaches the supervisor only as a disconnect (market_feed.py:450)."""
    feed = _ready_feed()
    provider = _BlockingProvider([_bar(_BASE_EPOCH)])
    coordinator = _coordinator(feed, provider)

    board = _run_blocked_recovery(coordinator, provider)
    feed.supervisor.disconnected()  # what MarketFeed.stop() drives
    outcome = _finish(board, provider)

    assert outcome.ok is False
    assert not feed.supervisor.ready


def test_current_epoch_recovery_still_succeeds_and_publishes() -> None:
    feed = _ready_feed()
    bus = ReactiveBus()
    received: list[FeedRecovered] = []
    bus.of_type(FeedRecovered).subscribe(received.append)
    seeded: list[tuple[Any, ...]] = []
    coordinator = _coordinator(
        feed,
        _StaticProvider([_bar(_BASE_EPOCH), _bar(_BASE_EPOCH + 60)]),
        on_history=seeded.append,
        bus=bus,
    )

    outcome = coordinator.recover()

    assert outcome.ok is True
    assert outcome.generation == 1
    assert feed.supervisor.ready
    assert len(seeded) == 1
    assert len(received) == 1
    assert received[0].generation == 1


def test_current_epoch_failure_still_halts() -> None:
    feed = _ready_feed()
    provider = _BlockingProvider(error=RuntimeError("history API down"))
    provider.release.set()  # do not block: straight-line failure path
    coordinator = _coordinator(feed, provider)

    outcome = coordinator.recover()

    assert outcome.ok is False
    assert feed.supervisor.state is FeedState.HALTED
