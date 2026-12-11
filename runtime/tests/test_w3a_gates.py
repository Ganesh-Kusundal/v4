"""W3A T13 gate tests (R8): guards on boot, reconciliation before entry,
OMS recovery on boot — through the real ``boot()`` root rewire (T15)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from tradex_config.schema import AppConfig, PersistenceConfig, RiskConfig
from tradex_domain import (
    UNBOUNDED,
    Account,
    AccountId,
    BrokerId,
    Mode,
    Money,
    Position,
    Price,
    Quantity,
)
from tradex_domain.enums import OrderSide, OrderStatus, OrderType, TimeInForce
from tradex_domain.events import OrderFilled, OrderPlaced
from tradex_domain.execution import Fill, Order
from tradex_domain.instruments import Equity
from tradex_domain.value_objects import OrderId
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_runtime.startup import boot


def _risk() -> RiskConfig:
    return RiskConfig(
        max_order_value=Decimal("10000000"),
        max_position_value=Decimal("10000000"),
        max_orders_per_minute=1000,
        max_daily_loss_amt=UNBOUNDED,
        max_drawdown_pct=UNBOUNDED,
        allow_short=True,
    )


def _eq() -> Equity:
    return Equity.of("NSE", "RELIANCE")


def test_oms_recovery_runs_on_boot(tmp_path: Path) -> None:
    """R8: a pre-existing journal is folded into the cache during boot,
    before the session can enter an order (recovery precedes start)."""
    db = tmp_path / "oms.db"
    store = SQLiteEventStore(db)
    order = Order(
        order_id=OrderId("pre-boot-1"),
        instrument=_eq(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Quantity(Decimal("100")),
        price=Price(Decimal("2500")),
        time_in_force=TimeInForce.DAY,
        status=OrderStatus.ACK,
    )
    fill = Fill(
        order_id=OrderId("pre-boot-1"),
        instrument=_eq(),
        side=OrderSide.BUY,
        quantity=Quantity(Decimal("100")),
        price=Price(Decimal("2500")),
    )
    store.append(OrderPlaced(order=order))
    store.append(OrderFilled(fill=fill))
    store.close()

    cfg = AppConfig(
        risk=_risk(),
        persistence=PersistenceConfig(path=str(db)),
        runtime_dir=str(tmp_path / "runtime"),
    )
    session = boot(cfg, wire_strategies=False)
    try:
        cache = session.engine.cache
        assert cache.get_order("pre-boot-1") is not None
        pos = cache.get_position(_eq())
        assert pos is not None and pos.quantity.value == Decimal("100")
    finally:
        session.stop()


class _FakeStreamBackend:
    def subscribe_orders(self, handler: object) -> object:
        return handler

    def unsubscribe(self, handler: object) -> None:
        return None


class _FakeLiveBroker:
    """Minimal live-shaped broker: connected, drifted venue book."""

    provider = "dhan"
    broker_id = BrokerId.DHAN

    def connect(self) -> None:
        return None

    def close(self) -> None:
        return None

    def verify_connection(self) -> bool:
        return True

    def stream_backend(self) -> _FakeStreamBackend:
        return _FakeStreamBackend()

    def get_orderbook(self) -> list:
        return []

    def get_positions(self) -> list:
        return [Position(
            instrument=_eq(),
            quantity=Quantity(Decimal("15")),
            avg_price=Price(Decimal("100")),
            realized_pnl=Money(Decimal("0")),
            unrealized_pnl=Money(Decimal("0")),
        )]

    def get_account(self) -> Account:
        return Account(
            account_id=AccountId("test-account"), balance=Money(Decimal("1000")),
        )


def test_startup_reconciliation_runs_before_entry(tmp_path: Path) -> None:
    """R8: live startup reconciliation trips before session.start() —
    a drifted book cannot reach READY, so no entry is possible."""
    db = tmp_path / "live.db"
    cfg = AppConfig(
        broker_id=BrokerId.DHAN,
        mode=Mode.LIVE,
        live_enabled=True,
        risk=_risk(),
        persistence=PersistenceConfig(path=str(db)),
        runtime_dir=str(tmp_path / "runtime"),
    )
    session = boot(
        cfg,
        broker=_FakeLiveBroker(),
        wire_strategies=False,
        cold_start_feed=False,
    )
    try:
        # Reconciliation found venue quantity with no local book: HIGH drift.
        assert session.engine.kill_switch is True
        # Session never started: entry is refused by the one order gate.
        assert str(session.state) != "READY"
        verdict = session.engine.orders_allowed()
        assert verdict.allowed is False
        assert session.engine.cache.all_orders() == []
    finally:
        session.stop()


def test_live_pipeline_has_every_guard(tmp_path: Path) -> None:
    """R8 (runtime side): a paper boot wires every Guards field durably."""
    db = tmp_path / "paper.db"
    cfg = AppConfig(
        risk=_risk(),
        persistence=PersistenceConfig(path=str(db)),
        runtime_dir=str(tmp_path / "runtime"),
    )
    session = boot(cfg, wire_strategies=False)
    try:
        engine = session.engine
        assert engine._event_store is not None
        assert engine._guard is not None
        assert engine._fill_dedup.__class__.__name__ == "DurableFillDedup"
        assert engine._require_risk is True
        assert engine._require_feed is True
        assert engine._require_durable_events is True
        assert engine._risk.fail_closed_cash is True
    finally:
        session.stop()
