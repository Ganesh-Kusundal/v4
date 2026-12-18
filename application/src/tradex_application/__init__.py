"""Application layer — use-case command handlers for TradeX v4.

Sits between HTTP routes (parse / HTTP-map) and ExecutionEngine (domain).
Each handler takes domain objects, dispatches to the engine, returns domain
results, and raises domain/application-level errors — zero HTTP coupling.
"""

from __future__ import annotations

from tradex_application.backtest_runs import (
    BacktestNoBarsError,
    BacktestRunOutput,
    BacktestRunService,
    BacktestRunSpec,
    BacktestTape,
    EffectiveRunSpec,
    build_effective_run_spec,
    effective_spec_hash,
)
from tradex_application.orders import (
    BrokerCapabilityError,
    build_bracket_request,
    cancel_order,
    modify_order,
    submit_bracket_order,
    submit_order,
)
from tradex_application.pipeline import (
    CallableClock,
    ExecutionKnobs,
    Guards,
    ListEventSource,
    MemoryBaselineStore,
    Pipeline,
    StrategyBinding,
    build_pipeline,
)

__all__ = [
    "BacktestNoBarsError",
    "BacktestRunOutput",
    "BacktestRunService",
    "BacktestRunSpec",
    "BacktestTape",
    "EffectiveRunSpec",
    "BrokerCapabilityError",
    "CallableClock",
    "ExecutionKnobs",
    "Guards",
    "ListEventSource",
    "MemoryBaselineStore",
    "Pipeline",
    "StrategyBinding",
    "build_bracket_request",
    "build_effective_run_spec",
    "build_pipeline",
    "effective_spec_hash",
    "cancel_order",
    "modify_order",
    "submit_bracket_order",
    "submit_order",
]
