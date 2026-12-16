"""R01: an order-stream DEGRADED must be recoverable, and a quiet healthy
account must not degrade. Real FeedSupervisor + OrderStreamWatchdog +
FeedStaleMonitor; only the clock, the feed shell and the REST probe are fakes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from tradex_market_data.feed.monitor import FeedStaleMonitor
from tradex_market_data.feed.readiness import FeedState, FeedSupervisor
from tradex_runtime.feed_monitor import ORDER_FEED_READY_AFTER, OrderStreamWatchdog


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _rig(probe=None):
    supervisor = FeedSupervisor()
    supervisor.connected()
    supervisor.recovery_started()
    supervisor.recovery_succeeded(last_event_at=None, recovered_through=None)
    clock = _Clock()
    kwargs = {"probe": probe} if probe is not None else {}
    watchdog = OrderStreamWatchdog(supervisor, clock=clock, **kwargs)
    feed = SimpleNamespace(supervisor=supervisor, active=False)
    monitor = FeedStaleMonitor(
        feed, order_watchdog=watchdog, interval_seconds=1.0, clock=clock
    )
    watchdog.mark_subscribed()
    return supervisor, watchdog, monitor, clock


def _run(monitor, clock, seconds: float, step: float = 10.0) -> None:
    for _ in range(int(seconds / step)):
        clock.advance(step)
        monitor.poll_once()


def test_degraded_never_ready_recovers_on_first_frame() -> None:
    supervisor, watchdog, monitor, clock = _rig()
    _run(monitor, clock, ORDER_FEED_READY_AFTER + 20)
    assert supervisor.state is FeedState.DEGRADED
    watchdog.record_frame()
    monitor.poll_once()
    assert supervisor.state is FeedState.READY


def test_degraded_silent_after_live_recovers_on_next_frame() -> None:
    supervisor, watchdog, monitor, clock = _rig()
    watchdog.record_frame()
    _run(monitor, clock, 80)
    assert supervisor.state is FeedState.DEGRADED
    watchdog.record_frame()
    monitor.poll_once()
    assert supervisor.state is FeedState.READY


def test_reset_after_reconnect_restores_what_the_watchdog_took() -> None:
    supervisor, watchdog, monitor, clock = _rig()
    _run(monitor, clock, ORDER_FEED_READY_AFTER + 20)
    assert supervisor.state is FeedState.DEGRADED
    watchdog.reset()
    monitor.poll_once()
    assert supervisor.state is FeedState.READY


def test_watchdog_does_not_restore_a_degrade_it_did_not_cause() -> None:
    supervisor, watchdog, monitor, clock = _rig()
    watchdog.record_frame()
    supervisor.mark_stale()  # quote-side cause
    monitor.poll_once()
    assert supervisor.state is FeedState.DEGRADED


def test_quiet_healthy_account_with_rest_health_never_degrades() -> None:
    supervisor, _, monitor, clock = _rig(probe=lambda: True)
    _run(monitor, clock, 600)
    assert supervisor.state is FeedState.READY


def test_quiet_after_first_frame_with_rest_health_never_degrades() -> None:
    supervisor, watchdog, monitor, clock = _rig(probe=lambda: True)
    watchdog.record_frame()
    _run(monitor, clock, 600)
    assert supervisor.state is FeedState.READY


def test_failing_rest_health_degrades_then_recovers_when_it_passes() -> None:
    ok = {"v": False}
    supervisor, _, monitor, clock = _rig(probe=lambda: ok["v"])
    _run(monitor, clock, ORDER_FEED_READY_AFTER + 20)
    assert supervisor.state is FeedState.DEGRADED
    ok["v"] = True
    _run(monitor, clock, 40)
    assert supervisor.state is FeedState.READY


def test_raising_probe_counts_as_no_evidence() -> None:
    def boom() -> bool:
        raise RuntimeError("rest down")

    supervisor, _, monitor, clock = _rig(probe=boom)
    _run(monitor, clock, ORDER_FEED_READY_AFTER + 20)
    assert supervisor.state is FeedState.DEGRADED


def test_watchdog_does_not_claim_a_degrade_that_was_already_there() -> None:
    supervisor, watchdog, monitor, clock = _rig()
    supervisor.mark_stale()  # DEGRADED for a non-order-stream reason first
    _run(monitor, clock, 120)  # order stream also goes silent past NEVER_READY
    assert supervisor.state is FeedState.DEGRADED
    watchdog.record_frame()
    _run(monitor, clock, 30)
    assert supervisor.state is FeedState.DEGRADED  # not ours to restore
