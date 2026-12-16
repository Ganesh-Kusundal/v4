"""Tests for boot() safety gates — mode validation, live gates, wiring."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from tradex_brokers.common.capabilities import dhan_capabilities
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import BrokerId
from tradex_runtime.startup import boot

from trading.tests.risk_support import permissive_risk


class TestBootModeValidation:
    """boot() validates the mode against an allowlist."""

    def test_paper_mode_boots(self) -> None:
        cfg = AppConfig(risk=permissive_risk(), mode="paper")
        session = boot(cfg)
        assert session.state.value == "READY"
        session.stop()

    def test_backtest_mode_boots(self) -> None:
        cfg = AppConfig(risk=permissive_risk(), mode="backtest")
        session = boot(cfg)
        assert session.state.value == "READY"
        session.stop()

    def test_unknown_mode_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown mode"):
            AppConfig(risk=permissive_risk(), mode="unknown_mode")

    def test_empty_mode_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown mode"):
            AppConfig(risk=permissive_risk(), mode="")


class TestAppConfigBrokerIdValidation:
    """PE-14: AppConfig.from_dict rejects invalid broker_id instead of
    silently defaulting to PAPER."""

    def test_invalid_broker_id_raises(self) -> None:
        with pytest.raises(ValueError, match="invalid broker_id.*DHA"):
            AppConfig.from_dict({"broker_id": "DHA"})

    def test_valid_broker_id_accepted(self) -> None:
        cfg = AppConfig.from_dict({"broker_id": "DHAN"})
        assert cfg.broker_id == BrokerId.DHAN

    def test_default_broker_id_is_paper(self) -> None:
        cfg = AppConfig.from_dict({})
        assert cfg.broker_id == BrokerId.PAPER


class TestBootLiveGates:
    """boot() enforces live-mode safety gates."""

    def test_live_with_paper_broker_raises(self) -> None:
        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.PAPER, live_enabled=True,
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        with pytest.raises(ValueError, match="live mode requires a non-paper broker"):
            boot(cfg)

    def test_live_without_live_enabled_raises(self) -> None:
        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=False,
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        with pytest.raises(ValueError, match="live mode requires live_enabled"):
            boot(cfg)


class TestBootSessionMode:
    """boot() stores mode on the session."""

    def test_session_has_mode(self) -> None:
        cfg = AppConfig(risk=permissive_risk(), mode="paper")
        session = boot(cfg)
        assert session.mode == "paper"
        session.stop()

    def test_backtest_session_mode(self) -> None:
        cfg = AppConfig(risk=permissive_risk(), mode="backtest")
        session = boot(cfg)
        assert session.mode == "backtest"
        session.stop()


class TestBootStreamBackendWiring:
    """boot() wires the broker order/portfolio stream backend into the session."""

    def _fake_broker(self, backend: MagicMock | None = None) -> MagicMock:
        broker = MagicMock()
        broker.capabilities = dhan_capabilities()
        broker.stream_backend.return_value = backend or MagicMock()
        return broker

    def test_live_boot_wires_stream_backend(
        self, named_tape, monkeypatch, tmp_path,
    ) -> None:
        import tradex_runtime.live as live_mod

        backend = MagicMock()
        broker = self._fake_broker(backend)
        monkeypatch.setattr(live_mod, "build_broker_from_env", lambda _p, **_kw: broker)

        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=True,
            persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        session = boot(cfg)
        try:
            assert session._stream_backend is backend
            assert session._stream_backend is backend
        finally:
            session.stop()

    def test_live_boot_refuses_when_order_stream_backend_fails(self, monkeypatch, tmp_path) -> None:
        import tradex_runtime.live as live_mod

        broker = self._fake_broker()
        broker.stream_backend.side_effect = RuntimeError("no ws transport")
        monkeypatch.setattr(live_mod, "build_broker_from_env", lambda _p, **_kw: broker)

        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=True,
            persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        with pytest.raises(RuntimeError, match="order-stream backend"):
            boot(cfg)

    def test_live_boot_refuses_without_order_stream_backend(self, monkeypatch, tmp_path) -> None:
        import tradex_runtime.live as live_mod

        broker = self._fake_broker()
        broker.stream_backend.return_value = None
        monkeypatch.setattr(live_mod, "build_broker_from_env", lambda _p, **_kw: broker)

        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=True,
            persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        with pytest.raises(ValueError, match="order-stream backend"):
            boot(cfg)

    def test_paper_boot_has_no_stream_backend(self) -> None:
        cfg = AppConfig(risk=permissive_risk(), mode="paper")
        session = boot(cfg)
        try:
            assert session._stream_backend is None
        finally:
            session.stop()


class TestBootPersistenceWiring:
    """boot() wires the durable idempotency guard when persistence is set."""

    def test_persistence_path_wires_sqlite_guard(self, tmp_path) -> None:
        from tradex_config.schema import PersistenceConfig
        from tradex_execution.sqlite_store import SQLiteIdempotencyGuard

        cfg = AppConfig(risk=permissive_risk(),
            mode="paper",
            persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
        )
        session = boot(cfg)
        try:
            guard = session.engine._guard  # noqa: SLF001 – wiring probe
            assert isinstance(guard, SQLiteIdempotencyGuard)
        finally:
            session.stop()

    def test_default_boot_wires_sqlite_idempotency_guard(self) -> None:
        """Paper boot without an explicit persistence path still gets a durable guard."""
        from tradex_execution.sqlite_store import SQLiteIdempotencyGuard

        session = boot(AppConfig(risk=permissive_risk(), mode="paper"))
        try:
            assert isinstance(session.engine._guard, SQLiteIdempotencyGuard)  # noqa: SLF001
        finally:
            session.stop()

    def test_live_boot_derives_default_persistence_path(
        self, monkeypatch, tmp_path
    ) -> None:
        # W1A T1 (journal always): a live boot without an explicit persistence
        # path no longer raises — _compose_durability derives
        # default_persistence_path(mode, broker) under the runtime dir.
        # Supersedes the pre-W1A "requires persistence path" expectation.
        import tradex_runtime.live as live_mod

        monkeypatch.setenv("TRADEX_RUNTIME_DIR", str(tmp_path))
        broker = MagicMock()
        broker.capabilities = dhan_capabilities()
        backend = MagicMock()
        backend.subscribe_orders = MagicMock()
        broker.stream_backend.return_value = backend
        broker.get_orderbook.return_value = []
        broker.get_positions.return_value = []
        broker.master_loader = None
        monkeypatch.setattr(live_mod, "build_broker_from_env", lambda _p, **_kw: broker)

        cfg = AppConfig(
            risk=permissive_risk(), mode="live",
            broker_id=BrokerId.DHAN, live_enabled=True,
            runtime_dir=str(tmp_path),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
        )
        session = boot(cfg)
        try:
            assert session.engine._require_durable_events is True  # noqa: SLF001
            assert session.engine._event_store is not None  # noqa: SLF001
        finally:
            session.stop()
