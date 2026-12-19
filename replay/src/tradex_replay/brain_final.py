"""The strategy brain's final step: the version in force, once, through the gate.

Split from :mod:`tradex_replay.brain` (the loop) only for size; it reads the
ledger the loop wrote and claims the holdout before reading it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from functools import partial
from typing import Any

from tradex_analytics.research_validity import deflated_sharpe, param_stability_share_of_grid
from tradex_analytics.validation_report import TradeValidationReport
from tradex_domain.rule_set import STRATEGY_PARAM_GRIDS, RuleSet
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore

from tradex_replay.brain import (
    BrainConfig,
    LoadBars,
    Proposer,
    RunFn,
    SelectSymbols,
    _state,
    _window,
    finish_slices,
    holdout,
    params_runner,
    slices,
    warmup_bar_count,
)
from tradex_replay.optimization import grid_search
from tradex_replay.validation import generate_validation_report_by_date
from tradex_replay.walk_forward import group_by_date, iter_oos_segments_by_date


def _evaluate_grid_params(
    params: dict[str, Any],
    *,
    run_fn: RunFn,
    base_dict: dict[str, Any],
    train: Sequence[Any],
) -> Any:
    """Top-level picklable evaluator for parallel ``grid_search`` in :func:`final_validation`."""
    base = RuleSet.from_dict(base_dict)
    return run_fn(replace(base, params={**base.params, **params}), train)


def final_validation(
    ledger: BrainLedger,
    run_id: str,
    *,
    config: BrainConfig,
    load_bars: LoadBars,
    run_fn: RunFn,
    stress_run_fn: RunFn,
    store: ValidationReportStore,
    max_workers: int = 1,
    select_symbols: SelectSymbols | None = None,
) -> TradeValidationReport:
    """The version in force, once, through the six-criterion gate on the holdout.

    One fold: train on the bars of the ``train_days`` calendar days before the
    holdout, score on the holdout (both counted in trading days with bars, which
    is what the entry point counts). The deflated Sharpe deflates the holdout
    Sharpe against every candidate Sharpe the run recorded plus itself; the
    stability share comes from the parameter grid on the training span. A run whose
    slices have all run is finished first (its last tested proposals decided).
    """
    state = _state(ledger, run_id)
    if state == "running" and len(ledger.cycles(run_id)) == len(slices(config)):
        finish_slices(ledger, run_id, config=config)
        state = "finished"
    if state != "finished" and state != "validated":  # a validated run fails on the claim
        raise ValueError(f"run {run_id} is {state}; only a finished run is validated")
    if not ledger.trial_sharpes(run_id):
        raise ValueError(f"run {run_id} tested no candidate, so there is no trial to deflate "
                         "the holdout Sharpe against; the holdout stays unread")
    ledger.mark_holdout_used(run_id)  # before any holdout bar is read
    rule_set = ledger.versions(run_id)[-1]
    h_start, h_end = holdout(config)
    active = (
        tuple(select_symbols(rule_set, config.symbols, h_start - timedelta(days=config.train_days), h_end))
        if select_symbols is not None and rule_set.selector is not None
        else config.symbols
    )
    data = load_bars(active, config.timeframe,
                     *_window(h_start - timedelta(days=config.train_days), h_end))
    by_date, dates = group_by_date(data)
    train_days = sum(1 for d in dates if d < h_start)
    test_days = len(dates) - train_days
    warm = warmup_bar_count(rule_set.strategy_id, rule_set.params, len(active))
    run, stress = params_runner(run_fn, rule_set), params_runner(stress_run_fn, rule_set)

    train = [bar for d in dates[:train_days] for bar in by_date[d]]
    grid = {k: list(v) for k, v in STRATEGY_PARAM_GRIDS[rule_set.strategy_id].items()}
    trials = grid_search(
        grid,
        partial(_evaluate_grid_params, run_fn=run_fn, base_dict=rule_set.to_dict(), train=train),
        max_workers=max_workers,
    )
    stability = param_stability_share_of_grid(
        [r.score for r in trials.results], total_cells=trials.total_combinations
    )
    # Scored like a trial: the holdout bars only, warm from the walk's own warm-up.
    holdout_sharpe = 0.0
    for _, segment in iter_oos_segments_by_date(by_date, dates, train_days=train_days,
                                                test_days=test_days, warmup_bars=warm):
        scored = segment.scored_bars
        warmup = segment.oos_input[: len(segment.oos_input) - len(scored)]
        holdout_sharpe = run_fn(rule_set, scored, warmup=warmup).sharpe
    deflated = deflated_sharpe([*ledger.trial_sharpes(run_id), holdout_sharpe],
                               observed=holdout_sharpe)
    profile = (
        "swing"
        if config.timeframe in ("1d", "1w") and config.square_off is None
        else "intraday"
    )
    report = generate_validation_report_by_date(
        data,
        strategy_id=rule_set.strategy_id,
        # The run id keeps two runs that end on one rule set from replacing each
        # other's report (the store keeps one per strategy and parameter set).
        parameters={**{k: v for k, v in rule_set.to_dict().items() if k != "version"},
                    "run_id": run_id},
        run_fn=run,
        optimize_fn=lambda _train: dict(rule_set.params),
        stress_run_fn=stress,
        deflated_sharpe=deflated.value if deflated is not None else None,
        param_stability_share_of_grid=stability,
        train_days=train_days,
        test_days=test_days,
        warmup_bars=warm,
        report_id=f"{run_id}-holdout",
        store=store,
        profile=profile,
    )
    ledger.set_state(run_id, "validated")
    return report
