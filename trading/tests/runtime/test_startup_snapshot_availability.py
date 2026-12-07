"""Inc2d: startup is fail-closed when ANY required broker snapshot is unavailable.

Report 2 X3: startup refused READY only when *both* orderbook and
positions were missing; positions alone missing skipped the position
comparison (``engine.reconcile`` guards each input independently), and a
cash read failure yielded no drift at all. All three snapshots
(positions, orderbook, cash) are required evidence for a trustworthy
book; any single unavailable/partial/unreadable one must leave the
session blocked (kill switch tripped, ``_run_startup_reconciliation``
returns True) regardless of a pre-configured halt.

Switch on/off: a pre-configured ``kill_switch_default=True`` still blocks
when a snapshot is unavailable (unlike the clean-drift observe path).
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from tradex_domain import Account, AccountId, Money
from tradex_execution.engine import ExecutionEngine
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_reactive.bus import ReactiveBus
from tradex_runtime import startup as startup_mod


def _account(amount: str = "1000"):
    return Account(
        account_id=AccountId("test-account"), balance=Money(Decimal(amount)),
    )


def _broker(*, orderbook="ok", positions="ok", cash="ok"):
    """Broker fake: each snapshot is ok / raises / returns-none / partial."""

    def _value(kind):
        if kind == "ok":
            return [] if kind != "cash" else _account()
        if kind == "raise":
            raise RuntimeError(f"{kind} unavailable")
        if kind == "none":
            return None
        raise AssertionError(kind)

    def account():
        if cash == "ok":
            return _account()
        if cash == "raise":
            raise RuntimeError("funds unavailable")
        if cash == "none":
            return None
        if cash == "no-balance":
            return SimpleNamespace(account_id=AccountId("test-account"), balance=None)
        if cash == "garbage":
            return SimpleNamespace(
                account_id=AccountId("test-account"),
                balance=SimpleNamespace(amount="not-a-number"),
            )
        raise AssertionError(cash)

    def book():
        if orderbook == "ok":
            return []
        if orderbook == "raise":
            raise RuntimeError("orderbook unavailable")
        if orderbook == "none":
            return None
        if orderbook == "partial":
            return "not-a-list"  # malformed snapshot payload
        raise AssertionError(orderbook)

    def pos():
        if positions == "ok":
            return []
        if positions == "raise":
            raise RuntimeError("positions unavailable")
        if positions == "none":
            return None
        if positions == "partial":
            return "not-a-list"
        raise AssertionError(positions)

    return SimpleNamespace(
        get_orderbook=book, get_positions=pos, get_account=account,
    )


def _run(broker, *, initially_halted: bool = False) -> tuple[bool, bool]:
    bus = ReactiveBus()
    engine = ExecutionEngine(bus, SimulatedFillSource(), cash=Decimal("1000"))
    try:
        if initially_halted:
            engine.trip_kill_switch(reason="configured_default")
        blocked = startup_mod._run_startup_reconciliation(broker, engine)
        return bool(blocked), bool(engine.kill_switch)
    finally:
        engine.shutdown()
        bus.dispose()


@pytest.mark.parametrize("initially_halted", [False, True])
@pytest.mark.parametrize(
    ("orderbook", "positions", "cash", "must_block"),
    [
        ("ok", "ok", "ok", False),
        # Each required snapshot independently unavailable / None.
        ("raise", "ok", "ok", True),
        ("none", "ok", "ok", True),
        ("ok", "raise", "ok", True),
        ("ok", "none", "ok", True),
        ("ok", "ok", "raise", True),
        ("ok", "ok", "none", True),
        ("ok", "ok", "no-balance", True),
        ("ok", "ok", "garbage", True),
        # Malformed/partial payloads are unavailable evidence too.
        ("partial", "ok", "ok", True),
        ("ok", "partial", "ok", True),
        # Combinations.
        ("raise", "raise", "ok", True),
        ("raise", "ok", "raise", True),
        ("ok", "raise", "raise", True),
        ("none", "none", "none", True),
    ],
)
def test_any_unavailable_snapshot_blocks_startup(
    initially_halted, orderbook, positions, cash, must_block,
) -> None:
    blocked, halted = _run(
        _broker(orderbook=orderbook, positions=positions, cash=cash),
        initially_halted=initially_halted,
    )
    assert blocked is must_block
    assert halted is (initially_halted or must_block)


def test_clean_snapshots_still_pass_with_configured_halt_observe_path() -> None:
    """All-available + pre-halted stays the observe-only path (not blocked)."""
    blocked, halted = _run(_broker(), initially_halted=True)
    assert blocked is False
    assert halted is True
