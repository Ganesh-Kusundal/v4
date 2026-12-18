"""C2 — reconcile before session.start().

The principal-architect review (C2) found that startup.py called
``session.start()`` (line 456) BEFORE reconciliation (lines 461-503).
The strategy engine is already subscribed; a critical drift
discovered during reconciliation can leave the session trading on
a diverged book.

The fix: extract reconciliation into a helper, run it BEFORE
``session.start()``, and trip the kill switch (refuse to start) if
critical drift is found.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import Account, AccountId, BrokerId, Equity, Money, Position, Price, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.reconciliation import DriftItem, DriftSeverity
from tradex_reactive.bus import ReactiveBus
from tradex_runtime import startup as startup_mod

from trading.tests.risk_support import permissive_risk


@pytest.mark.parametrize("initially_halted", [False, True])
@pytest.mark.parametrize(
    ("local_qty", "venue_qty", "venue_avg", "must_block"),
    [
        (10, 15, 100, True),
        (None, 10, 100, True),
        (10, None, 100, True),
        (10, -10, 100, True),
        (0, 10, 100, True),
        (10, 0, 100, True),
        (10, 10, 100, False),
        (-10, -10, 100, False),
        (None, 0, 100, False),
        (10, 10, 101, False),
    ],
)
def test_position_reconciliation_blocks_startup_on_quantity_drift(
    initially_halted, local_qty, venue_qty, venue_avg, must_block,
) -> None:
    def positions(qty, avg):
        if qty is None:
            return []
        return [Position(
            instrument=Equity.of("NSE", "RELIANCE"),
            quantity=Quantity(Decimal(qty)),
            avg_price=Price(Decimal(avg)),
            realized_pnl=Money(Decimal("0")),
            unrealized_pnl=Money(Decimal("0")),
        )]

    local_positions = positions(local_qty, 100)
    venue_positions = positions(venue_qty, venue_avg)
    broker = SimpleNamespace(
        get_orderbook=lambda: [],
        get_positions=lambda: venue_positions,
        get_account=lambda: Account(
            account_id=AccountId("test-account"), balance=Money(Decimal("1000")),
        ),
    )
    recorded_drifts = []
    session = SimpleNamespace(record_reconciliation=recorded_drifts.extend)
    bus = ReactiveBus()
    engine = ExecutionEngine(bus, SimulatedFillSource(), cash=Decimal("1000"))
    try:
        engine.cache.set_positions(local_positions)
        if initially_halted:
            engine.trip_kill_switch(reason="configured_default")

        blocked = startup_mod._run_startup_reconciliation(broker, engine, session)

        assert blocked is must_block
        assert engine.kill_switch is (initially_halted or must_block)
        assert engine.cache.all_positions() == local_positions
        if must_block:
            assert len(recorded_drifts) == 1
            assert recorded_drifts[0].severity == DriftSeverity.HIGH
            assert recorded_drifts[0].symbol == "NSE:RELIANCE"
    finally:
        engine.shutdown()
        bus.dispose()


def _patched_boot_with_drift(
    monkeypatch, drift_items: list[DriftItem], tmp_path
):
    """Build a live-mode boot with a fake broker that returns a fixed drift.

    Returns a tuple (cfg, broker).
    """
    broker = MagicMock()
    broker.capabilities = MagicMock()
    broker.capabilities.max_stream_instruments = 1000
    broker.capabilities.depth_levels = 0
    broker.get_orderbook.return_value = []
    broker.get_positions.return_value = []
    # Inc2d: cash is a required snapshot; a readable account keeps the
    # no-drift / low-drift fixtures on their intended paths.
    broker.get_account.return_value = Account(
        account_id=AccountId("test-account"), balance=Money(Decimal("1000")),
    )
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend = MagicMock(return_value=backend)
    broker.master_loader = None
    broker.connect = MagicMock()

    def fake_reconcile(self, local, broker_positions_arg):
        return list(drift_items)

    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda _pid, **_kw: broker,
    )
    monkeypatch.setattr(
        "tradex_execution.engine.ReconciliationEngine.reconcile",
        fake_reconcile,
    )
    cfg = AppConfig(risk=permissive_risk(), mode="live", broker_id=BrokerId.DHAN, live_enabled=True,
                    persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
                    execution=ExecutionConfig(strategy_ids=("test_strategy",)))
    return cfg, broker


def test_critical_drift_prevents_session_from_reaching_ready(monkeypatch, tmp_path) -> None:
    """RED: a critical drift at startup must leave session.state != READY.

    Before the fix: session.start() runs first, then reconciliation
    trips the kill switch, but the session is already READY.
    After the fix: reconciliation runs first, the session is left
    in NEW state (or stopped) when critical drift is detected.
    """
    drift = DriftItem(
        kind="position",
        key="NSE:RELIANCE",
        severity=DriftSeverity.CRITICAL,
        reason="local 100 vs broker 0",
    )
    cfg, _broker = _patched_boot_with_drift(monkeypatch, [drift], tmp_path)

    # Should not raise, but should not be READY either.
    session = startup_mod.boot(cfg)
    try:
        assert session.state.value != "READY", (
            "Critical drift must prevent the session from reaching READY "
            "(C2: reconcile before session.start())"
        )
        # The kill switch must be tripped.
        assert session.engine.kill_switch is True
    finally:
        try:
            session.stop()
        except Exception:
            pass


def test_no_drift_lets_session_reach_ready(named_tape, monkeypatch, tmp_path) -> None:
    """With no drift, the session still reaches READY (regression guard)."""
    cfg, _broker = _patched_boot_with_drift(monkeypatch, [], tmp_path)

    session = startup_mod.boot(cfg)
    try:
        assert session.state.value == "READY"
        assert session.engine.kill_switch is False
    finally:
        session.stop()


def test_low_drift_does_not_block_ready(named_tape, monkeypatch, tmp_path) -> None:
    """Only HIGH/CRITICAL drift must block; LOW/MEDIUM may proceed with a log."""
    drift = DriftItem(
        kind="position",
        key="NSE:RELIANCE",
        severity=DriftSeverity.LOW,
        reason="minor qty diff",
    )
    cfg, _broker = _patched_boot_with_drift(monkeypatch, [drift], tmp_path)

    session = startup_mod.boot(cfg)
    try:
        assert session.state.value == "READY", (
            "LOW drift must not block the session; only HIGH/CRITICAL does"
        )
    finally:
        session.stop()
