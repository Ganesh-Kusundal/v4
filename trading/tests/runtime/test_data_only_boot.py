"""Data-only boot: broker + bus with NO trading spine (arch gap C).

The gateway is a read-only data plane. Its boot must not construct the
ExecutionEngine/RiskManager/MTM, must not open the SQLite event store or
idempotency guard, and must not take the live single-writer lock — otherwise
the data plane can block (or be blocked by) the trading process and writes
the trading event DB on every start.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_config.schema import AppConfig, PersistenceConfig
from tradex_domain import BrokerId
from tradex_runtime.startup import boot
from trading.tests.runtime.test_cash_reconciliation import _broker, _cfg


class _FakeBroker:
    """Minimal live-broker double: connect/verify/history/ltp/close."""

    def __init__(self) -> None:
        self.capabilities = SimpleNamespace(depth_levels=20)
        self.connected = False
        self.closed = False
        self.history_result = object()
        self.ltp_result = object()

    def connect(self) -> None:
        self.connected = True

    def verify_connection(self) -> bool:
        return True

    def history(self, instrument, timeframe=None, start=None, end=None):
        return self.history_result

    def ltp(self, instrument):
        return self.ltp_result

    def close(self) -> None:
        self.closed = True


def _live_config(tmp_path, *, live_orders_enabled: bool = False) -> AppConfig:
    return AppConfig(
        broker_id=BrokerId.DHAN,
        mode="live",
        live_enabled=True,
        live_orders_enabled=live_orders_enabled,
        runtime_dir=str(tmp_path / "runtime"),
        persistence=PersistenceConfig(path=str(tmp_path / "events.db")),
    )


def test_data_only_boot_constructs_no_trading_spine(tmp_path) -> None:
    broker = _FakeBroker()
    session = boot(_live_config(tmp_path), broker=broker, data_only=True)
    try:
        # Usable data plane: the standard broker interface works.
        assert session.broker is broker
        assert broker.connected
        assert broker.history(object()) is broker.history_result
        assert broker.ltp(object()) is broker.ltp_result

        # No trading spine was constructed.
        assert session.engine is None
        assert session.cache is None
        assert session.event_store is None

        # No SQLite curiosity: neither the event store at the configured
        # persistence path nor any other database file was created.
        assert not (tmp_path / "events.db").exists()
        assert list(tmp_path.rglob("*.db")) == []
        assert list(tmp_path.rglob("*.sqlite*")) == []

        # No single-writer lock: the live writer lockfile was never taken.
        assert list(tmp_path.rglob("*.writer.lock")) == []
    finally:
        session.stop()

    assert broker.closed


def test_second_data_only_boot_same_runtime_dir_succeeds(tmp_path) -> None:
    """Two concurrent data-only boots share a runtime dir without a lock fight."""
    cfg = _live_config(tmp_path)
    first_broker, second_broker = _FakeBroker(), _FakeBroker()

    first = boot(cfg, broker=first_broker, data_only=True)
    try:
        second = boot(cfg, broker=second_broker, data_only=True)
        try:
            assert second.broker is second_broker
        finally:
            second.stop()
    finally:
        first.stop()


def test_data_only_boot_skips_the_tape_gate(monkeypatch, tmp_path) -> None:
    """No tape named, no history: a cold_start_feed=False boot reaches READY.

    Pre-existing tape-gate semantics of the NORMAL boot path (kept here so
    this file remains the one home for data-only boot coverage): the gate
    stays for anything that can submit orders.
    """
    from tradex_runtime import startup as sm
    from tradex_runtime.session_impl import SessionState

    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda *a, **k: _broker(Decimal("1000")),
    )
    cfg = _cfg(tmp_path)
    assert cfg.live_orders_enabled is False

    session = sm.boot(cfg, wire_strategies=False, cold_start_feed=False)
    try:
        assert session.state == SessionState.READY
        assert session.market_feed is not None
        assert not session.market_feed.active, (
            "the cold start subscribed the feed despite cold_start_feed=False"
        )
    finally:
        session.stop()


def test_orders_enabled_boot_refuses_to_skip_the_tape_gate(tmp_path) -> None:
    """A session that can submit live orders never gets the tape gate waived."""
    from tradex_runtime import startup as sm

    cfg = replace(_cfg(tmp_path), live_orders_enabled=True)
    with pytest.raises(ValueError, match="cold_start_feed"):
        sm.boot(cfg, wire_strategies=False, cold_start_feed=False)


def test_data_only_boot_refuses_live_orders(tmp_path) -> None:
    """A session that can submit live orders must never be data-only."""
    with pytest.raises(ValueError, match="data_only"):
        boot(
            _live_config(tmp_path, live_orders_enabled=True),
            broker=_FakeBroker(),
            data_only=True,
        )


def test_data_only_session_state_is_str_enum_aligned(tmp_path) -> None:
    """DataOnlySession.state carries the SessionState StrEnum shape.

    ``SessionState`` (session_impl) is a ``StrEnum``: trading code compares
    ``session.state == SessionState.READY``. The data-only session must
    answer the same comparisons without importing session_impl (that would
    drag execution/strategy into the severed gateway graph), so its state
    is a local StrEnum with identical values.
    """
    from enum import StrEnum

    from tradex_runtime.session_impl import SessionState

    session = boot(_live_config(tmp_path), broker=_FakeBroker(), data_only=True)
    try:
        assert isinstance(session.state, StrEnum), (
            f"state must be a StrEnum like SessionState's, got {type(session.state)!r}"
        )
        assert session.state == SessionState.READY
        assert session.state == "READY"
    finally:
        session.stop()
    assert session.state == SessionState.STOPPED
    assert session.state == "STOPPED"


def test_data_only_session_live_orders_enabled_is_false(tmp_path) -> None:
    """Data-only session must read as orders-disabled (interfaces default True).

    ``create_app`` does ``getattr(session, "_live_orders_enabled",
    getattr(session, "live_orders_enabled", True))`` — without the attr a
    data-only session would silently read as live-orders-enabled.
    """
    session = boot(_live_config(tmp_path), broker=_FakeBroker(), data_only=True)
    try:
        assert getattr(session, "live_orders_enabled", None) is False
    finally:
        session.stop()
