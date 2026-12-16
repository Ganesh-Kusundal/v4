"""Live boot must wire fail-closed engine gates and refuse READY without durability."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import tradex_runtime.startup as startup_mod
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import BrokerId
from tradex_runtime.session_impl import SessionState

from trading.tests.risk_support import permissive_risk


def _fake_live_broker() -> MagicMock:
    broker = MagicMock()
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend.return_value = backend
    broker.get_orderbook.return_value = []
    broker.get_positions.return_value = []
    broker.master_loader = None
    return broker


def _live_cfg(tmp_path) -> AppConfig:
    return AppConfig(risk=permissive_risk(),
        mode="live",
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
        execution=ExecutionConfig(strategy_ids=("test_strategy",)),
    )


def test_live_boot_wires_fail_closed_engine_flags(
    named_tape, monkeypatch, tmp_path,
) -> None:
    """Live ExecutionEngine must require risk, feed, and durable events."""
    broker = _fake_live_broker()
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )

    session = startup_mod.boot(_live_cfg(tmp_path))
    try:
        engine = session.engine
        assert engine._require_risk is True  # noqa: SLF001
        assert engine._require_feed is True  # noqa: SLF001
        assert engine._require_durable_events is True  # noqa: SLF001
        assert engine._event_store is not None  # noqa: SLF001
    finally:
        session.stop()


def test_live_boot_without_event_store_refuses_ready(monkeypatch, tmp_path) -> None:
    """Missing durable event store must skip session.start() (fail-closed)."""
    broker = _fake_live_broker()
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )
    import tradex_runtime.startup as runtime_startup

    real_tail = runtime_startup._boot_tail

    def _tail_without_event_store(*args, **kwargs):
        kwargs["event_store"] = None
        return real_tail(*args, **kwargs)

    monkeypatch.setattr(runtime_startup, "_boot_tail", _tail_without_event_store)

    # W3A: the journal is a mandatory pipeline input, so a missing event
    # store refuses the boot outright — stronger than refusing READY.
    with pytest.raises(ValueError, match="journal is mandatory"):
        startup_mod.boot(_live_cfg(tmp_path))


def test_paper_boot_requires_durable_events() -> None:
    """Journal always (W1A T1): paper boots durable too — durable-events is
    no longer a live-only gate, and neither is the feed gate (W3B T3: paper
    reaches READY through the same recovery verdict). W3A: risk is mandatory
    in every mode (``require_risk`` on — limits are a pipeline input, C6)."""
    session = startup_mod.boot(AppConfig(risk=permissive_risk(), mode="paper"))
    try:
        engine = session.engine
        assert engine._require_risk is True  # noqa: SLF001
        assert engine._require_feed is True  # noqa: SLF001
        assert engine._require_durable_events is True  # noqa: SLF001
        assert session.state == SessionState.READY
        assert session.feed_supervisor.ready
    finally:
        session.stop()
