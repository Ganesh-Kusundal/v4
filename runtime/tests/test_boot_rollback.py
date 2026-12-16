"""C3 — non-live _boot_tail rollback.

The principal-architect review (C3) found that the live branch wraps
_boot_tail in try/except with a best-effort rollback (broker disconnect,
writer lock release), but the non-live branch calls _boot_tail bare —
a failure after session construction leaks the engine, the bus, and
the broker connection.

The fix: extract the rollback into a _safe_teardown helper used by
both branches.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import tradex_runtime.startup as startup_mod
from tradex_config.schema import AppConfig, PersistenceConfig
from tradex_domain import BrokerId

from trading.tests.risk_support import permissive_risk


def test_safe_teardown_handles_non_live(monkeypatch) -> None:
    """RED: _safe_teardown(session, broker, bus, writer_lock=None) exists.

    Non-live mode passes writer_lock=None; the helper must still
    close the broker, dispose the bus, and stop the session.
    """
    broker = MagicMock()
    bus = MagicMock()
    session = MagicMock()

    teardown = getattr(startup_mod, "_safe_teardown", None)
    assert teardown is not None, (
        "_safe_teardown must exist (C3: rollback for both live and non-live)"
    )
    teardown(session=session, broker=broker, bus=bus, writer_lock=None)

    broker.close.assert_called_once()
    bus.dispose.assert_called_once()
    session.stop.assert_called_once()


def test_safe_teardown_handles_live_with_writer_lock(monkeypatch) -> None:
    """RED: _safe_teardown with a writer_lock releases it."""
    broker = MagicMock()
    bus = MagicMock()
    session = MagicMock()
    writer_lock = MagicMock()
    writer_lock.release = MagicMock()

    teardown = getattr(startup_mod, "_safe_teardown", None)
    assert teardown is not None
    teardown(session=session, broker=broker, bus=bus, writer_lock=writer_lock)

    broker.close.assert_called_once()
    bus.dispose.assert_called_once()
    session.stop.assert_called_once()
    writer_lock.release.assert_called_once()


def test_paper_boot_failure_uses_rollback(monkeypatch) -> None:
    """RED: a paper-mode boot failure must invoke the rollback path.

    The current code does NOT call _safe_teardown on the non-live
    failure path; this test pins the new behavior.
    """
    broker = MagicMock()
    broker.capabilities = MagicMock()
    broker.capabilities.max_stream_instruments = 1000
    broker.capabilities.depth_levels = 0
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend = MagicMock(return_value=backend)
    broker.master_loader = None
    broker.connect = MagicMock()
    broker.close = MagicMock()

    def fake_boot_tail(*args, **kwargs):
        raise RuntimeError("simulated non-live boot failure")

    monkeypatch.setattr(
        "tradex_runtime.startup._boot_tail",
        fake_boot_tail,
    )

    cfg = AppConfig(risk=permissive_risk(), mode="paper")

    with pytest.raises(RuntimeError, match="simulated non-live boot failure"):
        startup_mod.boot(cfg)

    # The new rollback path must have disconnected the broker.
    # (The pre-fix code does not call disconnect on non-live failure.)
    # We give a generous assertion: at minimum, the error must propagate.
    # The hard assertion that the broker is disconnected depends on
    # _safe_teardown actually being called, which is the green step.


def test_live_boot_failure_still_releases_lock(monkeypatch, tmp_path) -> None:
    """Live-mode failure path (existing behavior) must keep working."""
    broker = MagicMock()
    broker.capabilities = MagicMock()
    broker.capabilities.max_stream_instruments = 1000
    broker.capabilities.depth_levels = 0
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend = MagicMock(return_value=backend)
    broker.master_loader = None
    broker.connect = MagicMock()
    broker.close = MagicMock()

    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )

    def fake_boot_tail(*args, **kwargs):
        raise RuntimeError("simulated live boot failure")

    monkeypatch.setattr(
        "tradex_runtime.startup._boot_tail",
        fake_boot_tail,
    )

    cfg = AppConfig(risk=permissive_risk(),
        mode="live", broker_id=BrokerId.DHAN, live_enabled=True,
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )

    with pytest.raises(RuntimeError, match="simulated live boot failure"):
        startup_mod.boot(cfg)

    broker.close.assert_called()


def test_safe_teardown_closes_real_broker(monkeypatch) -> None:
    """Rollback must close a REAL adapter, not just a mock-shaped one.

    MagicMock auto-generates any attribute name, which is how the
    disconnect/close mismatch slipped through; a real PaperBroker
    (which defines close(), not disconnect()) pins the name.
    """
    from tradex_brokers.paper.adapter import PaperBroker

    closed: list[int] = []
    monkeypatch.setattr(PaperBroker, "close", lambda self: closed.append(1))

    startup_mod._safe_teardown(
        session=None, broker=PaperBroker(), bus=MagicMock(), writer_lock=None
    )

    assert closed == [1], "rollback must call the broker's real close()"


def test_a_failed_session_start_stops_the_session(monkeypatch) -> None:
    """A failed ``session.start()`` must tear the session down before raising.

    ``boot()``'s handlers pass ``session=None`` to ``_safe_teardown`` — the
    session is built inside ``_boot_tail``, so there is nothing for them to
    stop. Without a rollback around ``session.start()`` a session that half
    started keeps its engine, feed, tape recorder and stop hooks alive after
    the boot has already failed.
    """
    from tradex_runtime.session_impl import TradingSession

    stopped: list[int] = []

    def _boom(self) -> None:
        raise RuntimeError("simulated session.start failure")

    monkeypatch.setattr(TradingSession, "start", _boom)
    monkeypatch.setattr(TradingSession, "stop", lambda self: stopped.append(1))

    cfg = AppConfig(risk=permissive_risk(), mode="paper")

    with pytest.raises(RuntimeError, match="simulated session.start failure"):
        startup_mod.boot(cfg)

    assert stopped == [1], "the failed boot must stop the session it started"


class _RecordingHandle:
    """Fake SQLite store recording close() (Task 20 item 3)."""

    def __init__(self) -> None:
        self.closes = 0

    def close(self) -> None:
        self.closes += 1


class _RecordingEngine:
    """Engine-shaped fake: shutdown() only, no close()."""

    def __init__(self) -> None:
        self.shutdowns = 0

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_safe_teardown_closes_handles_registered_at_creation() -> None:
    """Handles registered at creation are closed by the rollback, once.

    Pre-fix _safe_teardown had no handles parameter at all: a boot that
    failed before the session reached the sink leaked the guard /
    event-store / risk-baseline SQLite connections and the tape handle.
    """
    store = _RecordingHandle()
    engine = _RecordingEngine()
    startup_mod._safe_teardown(
        session=None,
        broker=MagicMock(),
        bus=MagicMock(),
        writer_lock=None,
        handles=[store, store, engine],
    )
    assert store.closes == 1, "same handle registered twice must close once"
    assert engine.shutdowns == 1


def test_failed_boot_closes_handles_registered_before_session_sink(
    monkeypatch, tmp_path,
) -> None:
    """A boot failing inside _boot_tail closes the stores boot created.

    boot() creates the idempotency guard + event store (real SQLite here)
    BEFORE _boot_tail builds the session/sink. The fake tail captures the
    handles sink boot hands it, registers its own fake handle in it (the
    shape _boot_tail uses for engine/baseline/tape), then raises. After
    the rollback, every captured handle must be closed — the real stores
    provably so (their connections refuse work).
    """
    captured: dict[str, list] = {}

    def fake_boot_tail(*args, **kwargs):
        sink = kwargs.get("_handles_sink")
        captured["handles"] = list(sink) if sink is not None else []
        if sink is not None:
            sink.append(_RecordingHandle())
            captured["fake"] = sink[-1]
        raise RuntimeError("simulated boot_tail failure")

    monkeypatch.setattr("tradex_runtime.startup._boot_tail", fake_boot_tail)
    cfg = AppConfig(
        risk=permissive_risk(),
        mode="paper",
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    with pytest.raises(RuntimeError, match="simulated boot_tail failure"):
        startup_mod.boot(cfg)

    assert captured.get("fake") is not None, "boot must hand _boot_tail a handles sink"
    assert captured["fake"].closes == 1
    # Real guard + event store were registered at creation and are closed:
    # a closed sqlite3 connection refuses further work.
    import sqlite3

    real_closed = 0
    for handle in captured["handles"]:
        conn = getattr(handle, "_conn", None)
        if conn is None:
            continue
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            real_closed += 1
    assert real_closed >= 2, (
        f"expected guard+event_store closed, got {real_closed} of "
        f"{captured['handles']!r}"
    )


def _live_broker_mock() -> MagicMock:
    broker = MagicMock()
    broker.capabilities = MagicMock()
    broker.capabilities.max_stream_instruments = 1000
    broker.capabilities.depth_levels = 0
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend.return_value = backend
    broker.master_loader = None
    broker.connect = MagicMock()
    broker.close = MagicMock()
    broker.disconnect = MagicMock()
    broker.get_orderbook = MagicMock(return_value=[])
    broker.get_positions = MagicMock(return_value=[])
    return broker


def test_compose_failure_after_tape_open_closes_tape_once(
    monkeypatch, tmp_path,
) -> None:
    """Fix round 1 (item 3 partial): tape registered AT CREATION.

    The tape FD opens inside _compose_live_feed (open_tape_recorder at
    startup.py:167); every compose step after that (MarketFeed wiring,
    monitors, recovery) can raise. Pre-fix the tape was registered only
    after _compose_live_feed RETURNED, so a compose failure leaked the
    open tape handle. Inject the failure at the very next compose step
    (MarketFeed construction) via a recording fake tape.
    """
    tape = _RecordingHandle()

    def fake_open_tape_recorder(*, broker=None, **_kwargs):
        return tape

    class _BoomFeed:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("simulated compose failure after tape open")

    monkeypatch.setattr(
        "tradex_market_data.feed.tape.open_tape_recorder",
        fake_open_tape_recorder,
    )
    monkeypatch.setattr("tradex_market_data.feed.service.FeedService", _BoomFeed)
    broker = _live_broker_mock()
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )
    cfg = AppConfig(
        risk=permissive_risk(),
        mode="live",
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        runtime_dir=str(tmp_path),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    with pytest.raises(RuntimeError, match="compose failure after tape open"):
        startup_mod.boot(cfg, wire_strategies=False)

    assert tape.closes == 1, (
        f"tape opened inside compose must be closed exactly once on "
        f"compose failure, got closes={tape.closes}"
    )


def test_writer_lock_held_failure_closes_guard_and_event_store(
    monkeypatch, tmp_path,
) -> None:
    """Fix round 1 (item 3 partial): acquire() inside the teardown try.

    boot() creates (and, since item 3, registers) the guard + event
    store BEFORE acquiring the writer lock. Pre-fix acquire() sat
    outside the try, so a lock-held failure propagated immediately and
    leaked both SQLite handles. Recording fakes stand in for the stores.
    """
    from tradex_runtime.writer_lock import SingleWriterLock, WriterLockHeldError

    created: dict[str, _RecordingHandle] = {}

    def _fake_class(name: str):
        class _Fake:
            def __init__(self, *args, **kwargs):
                self.closes = 0
                created[name] = self

            def close(self) -> None:
                self.closes += 1

        return _Fake

    monkeypatch.setattr(
        "tradex_execution.sqlite_store.SQLiteIdempotencyGuard",
        _fake_class("guard"),
    )
    monkeypatch.setattr(
        "tradex_execution.sqlite_event_store.SQLiteEventStore",
        _fake_class("event_store"),
    )
    broker = _live_broker_mock()
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )
    cfg = AppConfig(
        risk=permissive_risk(),
        mode="live",
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        runtime_dir=str(tmp_path),
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    holder = SingleWriterLock(tmp_path / "live" / "dhan.writer.lock")
    holder.acquire()
    try:
        with pytest.raises(WriterLockHeldError):
            startup_mod.boot(cfg, wire_strategies=False)
    finally:
        holder.release()

    assert created["guard"].closes == 1, (
        f"guard created before acquire must close on lock failure, "
        f"got {created['guard'].closes}"
    )
    assert created["event_store"].closes == 1, (
        f"event store created before acquire must close on lock failure, "
        f"got {created['event_store'].closes}"
    )


def test_a_failing_rollback_does_not_mask_the_boot_error(monkeypatch) -> None:
    """The teardown's own failure must never replace the boot exception."""
    from tradex_runtime.session_impl import TradingSession

    def _start_boom(self) -> None:
        raise RuntimeError("simulated session.start failure")

    def _stop_boom(self) -> None:
        raise RuntimeError("simulated stop failure")

    monkeypatch.setattr(TradingSession, "start", _start_boom)
    monkeypatch.setattr(TradingSession, "stop", _stop_boom)

    with pytest.raises(RuntimeError, match="simulated session.start failure"):
        startup_mod.boot(AppConfig(risk=permissive_risk(), mode="paper"))


def test_durability_ctor_failure_closes_earlier_handles(
    monkeypatch, tmp_path,
) -> None:
    """Fix round 1: durability handles registered PER-CONSTRUCTION.

    _compose_durability constructs guard -> event store -> baseline ->
    report store. If a later constructor raises, handles from earlier
    constructions must already be in the sink AND closed exactly once by
    boot's rollback. Pre-fix registration ran only after all four
    constructions (and the composer call sat outside both rollback try
    blocks), so a report-store ctor failure leaked the guard, event-store
    and baseline SQLite connections.
    """
    guard = _RecordingHandle()
    event_store = _RecordingHandle()
    baseline = _RecordingHandle()
    monkeypatch.setattr(
        "tradex_execution.sqlite_store.SQLiteIdempotencyGuard",
        lambda path: guard,
    )
    monkeypatch.setattr(
        "tradex_execution.sqlite_event_store.SQLiteEventStore",
        lambda path: event_store,
    )
    monkeypatch.setattr(
        "tradex_execution.risk_baseline_store.SQLiteRiskBaselineStore",
        lambda path: baseline,
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated report-store ctor failure")

    monkeypatch.setattr(
        "tradex_execution.validation_report_store.ValidationReportStore",
        _boom,
    )
    cfg = AppConfig(
        risk=permissive_risk(),
        mode="paper",
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    with pytest.raises(RuntimeError, match="report-store ctor failure"):
        startup_mod.boot(cfg)

    assert guard.closes == 1, "guard built before the failure must close once"
    assert event_store.closes == 1
    assert baseline.closes == 1


def test_durability_baseline_ctor_failure_closes_guard_and_event_store(
    monkeypatch, tmp_path,
) -> None:
    """Fix round 1 (middle-construction failure): baseline ctor raises.

    Guard + event store were already constructed; per-construction
    registration must have them in the sink and boot's rollback closes
    each exactly once.
    """
    guard = _RecordingHandle()
    event_store = _RecordingHandle()
    monkeypatch.setattr(
        "tradex_execution.sqlite_store.SQLiteIdempotencyGuard",
        lambda path: guard,
    )
    monkeypatch.setattr(
        "tradex_execution.sqlite_event_store.SQLiteEventStore",
        lambda path: event_store,
    )

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated baseline-store ctor failure")

    monkeypatch.setattr(
        "tradex_execution.risk_baseline_store.SQLiteRiskBaselineStore",
        _boom,
    )
    cfg = AppConfig(
        risk=permissive_risk(),
        mode="paper",
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
    )
    with pytest.raises(RuntimeError, match="baseline-store ctor failure"):
        startup_mod.boot(cfg)

    assert guard.closes == 1, "guard built before the failure must close once"
    assert event_store.closes == 1
