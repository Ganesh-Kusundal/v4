"""TradingSession.live() starts a daily master-refresh scheduler when the
broker carries a cached MasterLoader, and session.stop() tears it down
(v3 parity - the daemon re-downloads the master so a long-running session
picks up new option series past monthly expiry).
"""

from __future__ import annotations

from unittest.mock import MagicMock

from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import BrokerId
from tradex_runtime.master_lifecycle import MasterLoader
from tradex_runtime.session_impl import TradingSession

from trading.tests.risk_support import permissive_risk


class _BrokerWithMasterLoader:
    """Minimal broker shape that satisfies TradingSession.live() and
    carries a real cached master loader + refresh hook."""

    def verify_connection(self) -> bool:
        return True

    def __init__(self) -> None:
        self.master_loader = MasterLoader(lambda: b"", lambda _raw: [], cache=None)
        self.refreshes = 0

    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def stream_backend(self) -> MagicMock:
        backend = MagicMock()
        backend.subscribe_orders = MagicMock()
        backend.close = MagicMock()
        return backend

    def get_orderbook(self) -> list:
        return []

    def get_positions(self) -> list:
        return []

    def get_account(self):
        # Inc2d: cash is a required startup snapshot; these fakes must
        # answer it readably or boot correctly refuses READY.
        from decimal import Decimal

        from tradex_domain import Account, AccountId, Money

        return Account(
            account_id=AccountId("acct-1"), balance=Money(Decimal("1000000")),
        )

    def subscribe_quotes(self, instruments: list, handler) -> str:
        return "sub-quotes"

    def unsubscribe(self, sub: object) -> None:
        pass

    def ensure_master_fresh(self, *, force_refresh: bool = False) -> None:
        self.master_loader.load(force_refresh=force_refresh)
        self.refreshes += 1

    def set_reconnect_hook(self, cb: object) -> None:
        """No-op — BrokerAdapter protocol member (no live sockets to wire)."""


class _PlainBroker:
    """Live-compatible broker with no master loader (no scheduler expected)."""

    def verify_connection(self) -> bool:
        return True

    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def stream_backend(self) -> MagicMock:
        backend = MagicMock()
        backend.subscribe_orders = MagicMock()
        backend.close = MagicMock()
        return backend

    def get_orderbook(self) -> list:
        return []

    def get_positions(self) -> list:
        return []

    def get_account(self):
        from decimal import Decimal

        from tradex_domain import Account, AccountId, Money

        return Account(
            account_id=AccountId("acct-1"), balance=Money(Decimal("1000000")),
        )

    def subscribe_quotes(self, instruments: list, handler) -> str:
        return "sub-quotes"

    def unsubscribe(self, sub: object) -> None:
        pass

    def set_reconnect_hook(self, cb: object) -> None:
        """No-op — BrokerAdapter protocol member (no live sockets to wire)."""


def test_live_starts_master_refresh_scheduler(named_tape, monkeypatch, tmp_path) -> None:
    import tradex_runtime.live as runtime_live
    import tradex_runtime.session_impl as session_mod

    broker = _BrokerWithMasterLoader()
    monkeypatch.setattr(runtime_live, "build_broker_from_env", lambda _provider, **_kw: broker)
    monkeypatch.setattr(
        session_mod,
        "AppConfig",
        lambda **kwargs: AppConfig(risk=permissive_risk(),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
            **kwargs, persistence=PersistenceConfig(path=str(tmp_path / "orders.db"))
        ),
    )

    session = TradingSession.live(BrokerId.DHAN, confirm=True)
    try:
        assert session._master_scheduler is not None
        assert session._master_scheduler.is_running
        # A manual tick drives the broker hook through the cached loader.
        assert session._master_scheduler.refresh_now() is True
        assert broker.refreshes == 1
    finally:
        session.stop()
    # Teardown: the daemon is stopped and released on session.stop().
    assert session._master_scheduler is None


def test_live_without_loader_starts_no_scheduler(
    named_tape, monkeypatch, tmp_path,
) -> None:
    import tradex_runtime.live as runtime_live
    import tradex_runtime.session_impl as session_mod

    broker = _PlainBroker()
    monkeypatch.setattr(runtime_live, "build_broker_from_env", lambda _provider, **_kw: broker)
    monkeypatch.setattr(
        session_mod,
        "AppConfig",
        lambda **kwargs: AppConfig(risk=permissive_risk(),
            execution=ExecutionConfig(strategy_ids=("test_strategy",)),
            **kwargs, persistence=PersistenceConfig(path=str(tmp_path / "orders.db"))
        ),
    )

    session = TradingSession.live(BrokerId.DHAN, confirm=True)
    try:
        assert session._master_scheduler is None
    finally:
        session.stop()
