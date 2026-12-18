"""W3C T5: the three monitors read time only from the injected Clock port.

Each monitor accepts a ``Clock`` (``now() -> datetime``); the legacy
zero-arg callables stay accepted for existing callers. Decisions — session
close due?, last-reconcile stamp, master-cache filename date — follow the
injected clock, never the wall.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from tradex_domain.clocks import SimClock
from tradex_domain.market_calendar import IST
from tradex_runtime.master_lifecycle import MasterFileCache
from tradex_runtime.reconciliation_monitor import ReconciliationMonitor
from tradex_runtime.session_close import SessionCloseFlush

EPOCH = datetime(2026, 12, 11, 9, 45, tzinfo=IST)  # 04:15 UTC


def test_session_close_flush_accepts_clock_port() -> None:
    flushed: list[int] = []
    sim = SimClock(datetime(2026, 12, 11, 15, 29, tzinfo=IST))
    closer = SessionCloseFlush(lambda: flushed.append(1), clock=sim)
    assert closer.flush_if_due() is False
    sim.advance(datetime(2026, 12, 11, 15, 31, tzinfo=IST))
    assert closer.flush_if_due() is True
    assert flushed == [1]
    sim.advance(datetime(2026, 12, 12, 15, 31, tzinfo=IST))
    assert closer.flush_if_due() is True
    assert flushed == [1, 1]


def test_reconciliation_monitor_accepts_clock_port() -> None:
    sim = SimClock(datetime(2026, 12, 11, 4, 0, tzinfo=UTC))
    monitor = ReconciliationMonitor(reconcile=lambda: ("drift",), clock=sim, interval_seconds=60.0)
    monitor.poll_once()
    assert monitor.last_checked_at == datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
    sim.advance(datetime(2026, 12, 11, 4, 5, tzinfo=UTC))
    monitor.poll_once()
    assert monitor.last_checked_at == datetime(2026, 12, 11, 4, 5, tzinfo=UTC)


def test_master_cache_accepts_clock_port(tmp_path: Path) -> None:
    sim = SimClock(EPOCH)
    cache = MasterFileCache(tmp_path, prefix="nse_", suffix=".csv", clock=sim)
    assert cache.cache_path().name == "nse_2026-12-11.csv"
    # IST date rolls at 18:30 UTC; the UTC date is still the 11th then, so a
    # UTC-stamped filename would be a day stale here.
    sim.set(datetime(2026, 12, 11, 19, 0, tzinfo=UTC))
    assert cache.cache_path().name == "nse_2026-12-12.csv"


def test_master_cache_cleanup_uses_clock_port(tmp_path: Path) -> None:
    sim = SimClock(EPOCH)
    cache = MasterFileCache(tmp_path, prefix="nse_", suffix=".csv", clock=sim)
    stale = tmp_path / "nse_2026-11-30.csv"
    stale.write_text("x")
    fresh = tmp_path / "nse_2026-12-10.csv"
    fresh.write_text("x")
    old = EPOCH - timedelta(days=30)
    Path(stale).touch()
    import os

    os.utime(stale, (old.timestamp(), old.timestamp()))
    os.utime(fresh, (EPOCH.timestamp(), EPOCH.timestamp()))
    cache._cleanup_old()
    assert not stale.exists()
    assert fresh.exists()
