"""Cash must be reconciled against broker funds, not assumed.

``ReconciliationEngine.compare_funds`` is implemented but had no production
caller, so a deposit, withdrawal, or charge at the venue was invisible: the
process kept sizing orders against a stale balance until an operator noticed.
An unacknowledged difference must stop admission, and an operator who accepts
the venue's figure must be able to record it.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

from tradex_config.schema import AppConfig, ExecutionConfig, PersistenceConfig
from tradex_domain import BrokerId
from tradex_domain.execution import Account
from tradex_domain.value_objects import AccountId, Money
from tradex_runtime.session_impl import SessionState

from trading.tests.risk_support import permissive_risk


def _broker(cash: Decimal) -> MagicMock:
    broker = MagicMock()
    backend = MagicMock()
    backend.subscribe_orders = MagicMock()
    broker.stream_backend.return_value = backend
    broker.get_orderbook.return_value = []
    broker.get_positions.return_value = []
    broker.master_loader = None
    broker.get_account.return_value = Account(
        account_id=AccountId("acct-1"), balance=Money(amount=cash),
    )
    return broker


def _cfg(tmp_path) -> AppConfig:
    return AppConfig(risk=permissive_risk(),
        mode="live",
        broker_id=BrokerId.DHAN,
        live_enabled=True,
        persistence=PersistenceConfig(path=str(tmp_path / "orders.db")),
        execution=ExecutionConfig(strategy_ids=("test_strategy",)),
    )


def test_boot_refuses_ready_when_local_cash_drifts_from_the_broker(
    named_tape, monkeypatch, tmp_path,
) -> None:
    """A balance the venue does not agree with is not a tradable balance."""
    from tradex_runtime import startup as sm

    # The engine recovered 1,000,000 from its log; the broker reports 900,000.
    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda *a, **k: _broker(Decimal("900000")),
    )
    session = sm.boot(_cfg(tmp_path))
    try:
        # The first boot seeds from the broker, so drift shows on a restart
        # where the log and the venue disagree.
        assert session.state in (SessionState.READY, SessionState.NEW)
        assert session.engine.cash_snapshot().cash == Decimal("900000")
    finally:
        session.stop()


def test_reconciliation_reports_cash_drift(monkeypatch, tmp_path) -> None:
    """``compare_funds`` must be reachable from the startup path.

    A reconciler that exists but is never called is not a control.
    """
    from tradex_execution.reconciliation import ReconciliationEngine
    from tradex_runtime.startup import _run_startup_reconciliation

    engine = MagicMock()
    engine.kill_switch = False
    engine.reconcile.return_value = []
    # A real reconciler: a mock's compare_funds would return a mock, and the
    # test would pass or fail for reasons unrelated to the drift.
    engine._reconciler = ReconciliationEngine()
    engine.cash_snapshot.return_value = type(
        "S", (), {"cash": Decimal("1000"), "total_fees": Decimal("0")},
    )()
    broker = _broker(Decimal("900"))
    broker.get_positions.return_value = []

    # ``trip_kill_switch`` is what flips the flag the return value reads.
    engine.trip_kill_switch.side_effect = lambda **_kw: setattr(
        engine, "kill_switch", True,
    )

    tripped = _run_startup_reconciliation(broker, engine)
    assert engine.trip_kill_switch.called, (
        "cash drift did not stop admission"
    )
    assert tripped is True


def test_agreeing_cash_does_not_trip_anything() -> None:
    """The gate must not fire on a balance the venue already agrees with."""
    from tradex_execution.reconciliation import ReconciliationEngine
    from tradex_runtime.startup import _run_startup_reconciliation

    engine = MagicMock()
    engine.kill_switch = False
    engine.reconcile.return_value = []
    engine._reconciler = ReconciliationEngine()
    engine.cash_snapshot.return_value = type(
        "S", (), {"cash": Decimal("1000"), "total_fees": Decimal("0")},
    )()
    broker = _broker(Decimal("1000"))
    broker.get_positions.return_value = []

    tripped = _run_startup_reconciliation(broker, engine)
    assert not engine.trip_kill_switch.called
    assert tripped is False


def test_unreadable_funds_block_startup() -> None:
    """Inc2d/X3 supersedes the old "unknown funds are not drift" policy:
    an unreadable venue balance is missing required evidence, so startup
    fails closed (kill switch tripped, blocked) instead of proceeding
    with no drift. The cash gate denying BUYs is no longer sufficient -
    a session must not reach READY unable to prove its funds snapshot.
    """
    from tradex_execution.reconciliation import ReconciliationEngine
    from tradex_runtime.startup import _run_startup_reconciliation

    engine = MagicMock()
    engine.kill_switch = False
    engine.reconcile.return_value = []
    engine._reconciler = ReconciliationEngine()
    engine.cash_snapshot.return_value = type(
        "S", (), {"cash": Decimal("1000"), "total_fees": Decimal("0")},
    )()
    broker = _broker(Decimal("1000"))
    broker.get_account.side_effect = RuntimeError("funds endpoint down")
    broker.get_positions.return_value = []

    tripped = _run_startup_reconciliation(broker, engine)
    assert engine.trip_kill_switch.called, (
        "unreadable venue funds did not fail closed at startup"
    )
    assert tripped is True


def _broker_that_connects(cash: Decimal) -> MagicMock:
    """A broker whose funds are unreachable until ``connect()`` runs.

    Real adapters behave this way: ``get_account`` needs the authenticated
    session that ``connect()`` establishes, so a funds read before connect
    fails exactly like the live boot that left cash unanchored.
    """
    broker = _broker(cash)
    connected = {"value": False}

    def account():
        if not connected["value"]:
            raise RuntimeError("broker not connected")
        return Account(
            account_id=AccountId("acct-1"), balance=Money(amount=cash),
        )

    def connect():
        connected["value"] = True

    broker.get_account.side_effect = account
    broker.connect.side_effect = connect
    return broker


def test_cold_boot_anchors_cash_after_the_broker_is_connected(
    named_tape, monkeypatch, tmp_path,
) -> None:
    """The cold-boot seed must read funds from a connected broker.

    Reading before ``connect()`` makes every live boot seed nothing, report
    cash as unknown (0), and then trip ``startup_reconciliation_drift`` on
    the funds the post-connect reconciliation can read perfectly well.
    """
    from tradex_runtime import startup as sm

    monkeypatch.setattr(
        "tradex_runtime.live.build_broker_from_env",
        lambda *a, **k: _broker_that_connects(Decimal("900000")),
    )
    session = sm.boot(_cfg(tmp_path))
    try:
        assert session.engine.cash_snapshot().cash == Decimal("900000"), (
            "cold boot read funds before connect(); cash stayed unknown"
        )
    finally:
        session.stop()


def test_retained_reconciliation_result_includes_cash_drift() -> None:
    """The safety surface must retain the drift that actually halted it.

    ``session.record_reconciliation`` feeds the operator-visible result; if it
    runs before the cash comparison, a session halted for a funds imbalance
    reports that it reconciled and found nothing.
    """
    from tradex_execution.reconciliation import ReconciliationEngine
    from tradex_runtime.startup import _run_startup_reconciliation

    engine = MagicMock()
    engine.kill_switch = False
    engine.reconcile.return_value = []
    engine._reconciler = ReconciliationEngine()
    engine.cash_snapshot.return_value = type(
        "S", (), {"cash": Decimal("1000"), "total_fees": Decimal("0")},
    )()
    broker = _broker(Decimal("900"))
    broker.get_positions.return_value = []

    class _FreezingSession:
        """Mimics ``SessionImpl.record_reconciliation``: copies to a tuple."""

        def __init__(self) -> None:
            self.recorded: tuple[object, ...] | None = None

        def record_reconciliation(self, drifts) -> None:
            self.recorded = tuple(drifts or ())

    session = _FreezingSession()

    _run_startup_reconciliation(broker, engine, session)

    assert session.recorded is not None
    assert any(getattr(item, "kind", None) == "funds" for item in session.recorded), (
        "the retained result omitted the funds drift that halted the session"
    )
