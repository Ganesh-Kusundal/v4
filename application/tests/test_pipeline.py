"""W3A T1/T5/T11/T13: the one pipeline construction site and its guards."""

from __future__ import annotations

import ast
import dataclasses
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_application.pipeline import (
    ExecutionKnobs,
    Guards,
    ListEventSource,
    MemoryBaselineStore,
    build_pipeline,
)
from tradex_domain.clocks import SimClock
from tradex_domain.plan import PlanSpec
from tradex_domain.risk_budget import UNBOUNDED, RiskLimits
from tradex_domain.strategy import StrategySpec
from tradex_domain.value_objects import Money
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import SimulatedFillSource
from tradex_execution.idempotency import DurableFillDedup, FillDedup, MemoryIdempotencyGuard
from tradex_execution.recovery import InMemoryEventStore
from tradex_execution.risk_baseline_store import SQLiteRiskBaselineStore
from tradex_execution.sqlite_event_store import SQLiteEventStore
from tradex_execution.sqlite_store import SQLiteIdempotencyGuard

_LIMITS = RiskLimits(
    max_order_value=UNBOUNDED,
    max_position_value=UNBOUNDED,
    max_orders_per_minute=-1,
    max_daily_loss_amt=UNBOUNDED,
    max_drawdown_pct=UNBOUNDED,
)


def _plan() -> PlanSpec:
    return PlanSpec(
        universe=("NSE:RELIANCE",),
        screen=None,
        scan=None,
        strategy=StrategySpec(id="t"),
        risk=_LIMITS,
        sizing={},
        fill_model="simulated",
    )


def _pipeline(**overrides: object) -> object:
    kwargs: dict[str, object] = {
        "plan": _plan(),
        "source": ListEventSource([]),
        "order_events": ListEventSource([]),
        "clock": SimClock(),
        "fill_source": SimulatedFillSource(),
        "journal": InMemoryEventStore(),
        "limits": _LIMITS,
        "guards": Guards.memory(),
        "on_handler_error": "abort",
        "opening_cash": Money(amount=Decimal("100000")),
        "cash_source": None,
        "fees": FeeCalculator(),
        "metrics": None,
        "bus_threading": "plain",
        "corporate_actions": None,
        "execution": ExecutionKnobs.backtest(),
    }
    kwargs.update(overrides)
    return build_pipeline(**kwargs)  # type: ignore[arg-type]


def test_unanchored_engine_does_not_bind_a_zero_cash_provider() -> None:
    """An engine with no cash ledger must not read as a zero balance.

    Regression (wave-3a gate): the ledger-existence test read
    ``cash_snapshot().cash is not None``, but an unanchored snapshot is a
    disabled ZERO — never None — so a backtest-mode boot bound a provider
    returning 0 and the risk cash gate denied every BUY. The anchored
    control pins the other side: a seeded opening balance still binds.
    """
    anchored = _pipeline()
    try:
        assert anchored.risk_manager.cash_provider_bound is True  # type: ignore[attr-defined]
        assert anchored.risk_manager._cash_provider() == Decimal("100000")  # type: ignore[attr-defined]
    finally:
        anchored.close()  # type: ignore[attr-defined]

    unanchored = _pipeline(
        opening_cash=None,
        guards=Guards.memory(fail_closed_cash=False),
    )
    try:
        assert unanchored.engine.cash_anchor_missing is True  # type: ignore[attr-defined]
        assert unanchored.risk_manager.cash_provider_bound is False  # type: ignore[attr-defined]
    finally:
        unanchored.close()  # type: ignore[attr-defined]


def test_live_pipeline_has_every_guard(tmp_path: Path) -> None:
    """R8 gate: a live-shaped pipeline carries every Guards field, none None."""
    db = tmp_path / "live.db"
    store = SQLiteEventStore(db)
    guards = Guards(
        idempotency_guard=SQLiteIdempotencyGuard(db),
        fill_dedup=DurableFillDedup(store),
        risk_baseline_store=SQLiteRiskBaselineStore(db),
        feed_readiness=object(),
        require_durable_events=True,
        fail_closed_cash=True,
    )
    pipeline = _pipeline(
        guards=guards,
        journal=store,
        on_handler_error="count_and_continue",
        bus_threading="serialized",
        cash_source=lambda: Decimal("100000"),
    )
    try:
        for f in dataclasses.fields(Guards):
            assert getattr(pipeline.guards, f.name) is not None, f.name
        assert pipeline.guards.require_durable_events is True
        assert pipeline.guards.fail_closed_cash is True
        assert pipeline.engine._require_risk is True
        assert pipeline.engine._require_feed is True
        assert pipeline.engine._require_durable_events is True
        assert pipeline.engine.orders_allowed().allowed is True
    finally:
        pipeline.close()  # type: ignore[attr-defined]
        store.close()


@pytest.mark.parametrize(
    "field",
    ["idempotency_guard", "fill_dedup", "risk_baseline_store", "feed_readiness"],
)
def test_guard_field_may_not_be_none(field: str) -> None:
    values: dict[str, object] = {
        "idempotency_guard": MemoryIdempotencyGuard(),
        "fill_dedup": FillDedup(),
        "risk_baseline_store": MemoryBaselineStore(),
        "feed_readiness": object(),
        "require_durable_events": False,
        "fail_closed_cash": True,
    }
    values[field] = None
    with pytest.raises(ValueError, match="may not be None"):
        Guards(**values)  # type: ignore[arg-type]


def test_fees_are_mandatory() -> None:
    with pytest.raises(ValueError, match="fees are mandatory"):
        _pipeline(fees=None)  # type: ignore[arg-type]


def test_stage_order_is_universe_screen_scan_strategy_risk() -> None:
    journal = InMemoryEventStore()
    pipeline = _pipeline(journal=journal)
    assert pipeline.stage_log == ["universe", "screen", "scan", "strategy", "risk"]  # type: ignore[attr-defined]
    # T11 second half (fix round): stage evidence is journalled, including
    # pass-through (spec_present=False) execution.
    from tradex_domain.events import ScanCompleted, ScreenEvaluated

    events = list(journal.replay("*"))
    screen = [e for e in events if isinstance(e, ScreenEvaluated)]
    scan = [e for e in events if isinstance(e, ScanCompleted)]
    assert len(screen) == 1 and len(scan) == 1
    assert screen[0].spec_present is False and screen[0].universe_count == 1
    assert screen[0].screened_count == 1 and screen[0].spec_hash
    assert scan[0].spec_present is False and scan[0].bindings_count == 1
    assert scan[0].run_id == screen[0].run_id
    pipeline.close()  # type: ignore[attr-defined]


def test_backtest_and_paper_use_same_pipeline_object_graph() -> None:
    """T1: backtest and paper pipelines are the same object graph."""
    backtest = _pipeline()
    paper = _pipeline(
        on_handler_error="count_and_continue",
        bus_threading="serialized",
        cash_source=lambda: Decimal("100000"),
    )
    try:
        for attr in (
            "cache", "risk_manager", "engine", "strategy_engine",
            "mark_to_market", "sizer",
        ):
            assert type(getattr(backtest, attr)) is type(getattr(paper, attr)), attr
        # One protective model, constructed next to the simulated source.
        assert type(backtest.protection) is type(paper.protection)  # type: ignore[attr-defined]
        assert backtest.protection.__class__.__name__ == "ProtectiveExitModel"  # type: ignore[attr-defined]
        assert backtest.protection._policy == paper.protection._policy  # type: ignore[attr-defined]
        assert backtest.protection._stop_gap_bps == paper.protection._stop_gap_bps  # type: ignore[attr-defined]
    finally:
        backtest.close()  # type: ignore[attr-defined]
        paper.close()  # type: ignore[attr-defined]


def test_one_construction_site() -> None:
    """T5 guard: ``ReactiveStrategyEngine(`` appears only in pipeline.py."""
    repo = Path(__file__).resolve().parents[2]
    offenders: list[str] = []
    for pkg in ("application", "runtime", "replay", "interfaces", "execution", "strategy"):
        src = repo / pkg / "src"
        if not src.exists():
            continue
        for py in src.rglob("*.py"):
            if py.name == "pipeline.py" and "tradex_application" in str(py):
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id == "ReactiveStrategyEngine":
                        offenders.append(f"{py.relative_to(repo)}:{node.lineno}")
    assert offenders == []
