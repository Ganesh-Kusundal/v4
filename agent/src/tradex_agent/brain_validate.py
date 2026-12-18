"""The six-criterion gate as a function: ``tradex-brain validate`` and callers that
are not a command line (the MCP tool) both run a rule set through it."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from tradex_analytics import (
    COST_STRESS_MULTIPLIER,
    deflated_sharpe,
    param_stability_share_of_grid,
)
from tradex_analytics.validation_report import TradeValidationReport, rehydrate_report
from tradex_domain import Candle
from tradex_domain.rule_set import STRATEGY_PARAM_GRIDS, RuleSet
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_replay.brain import params_runner, warmup_bar_count
from tradex_replay.optimization import grid_search
from tradex_replay.validation import ValidationRunError, generate_validation_report_by_date
from tradex_replay.walk_forward import WalkForwardFoldError, group_by_date

from tradex_agent.brain_runs import full_params, load_bars, make_run_fn


class NoVerdict(RuntimeError):
    """The gate could not give a verdict; the message says why."""


class NoLakeBars(NoVerdict):
    """The lake holds no bars for the request (the CLI prints this one without a prefix)."""


def validate_rules(
    base: RuleSet,
    symbols: Sequence[str],
    timeframe: str,
    start: date,
    end: date,
    *,
    report_strategy_id: str,
    db: Path,
    train_days: int,
    test_days: int,
    frozen: bool,
    bars: Sequence[Candle] | None = None,
) -> TradeValidationReport:
    """Walk-forward *base* over lake bars and store the report under *report_strategy_id*.

    ``frozen=False`` re-fits the strategy's grid on every training window and reports the
    span's best parameters. ``frozen=True`` scores ``base.params`` as written in every fold.
    Either way *base*'s switches (side, entry window, ...) are what every run uses, and the
    trial statistics come from the grid searched over the first training span.
    """
    if bars is None:
        lo, hi = datetime.combine(start, time.min), datetime.combine(end, time(23, 59))
        bars = load_bars(symbols, timeframe, lo, hi)
    if not bars:
        raise NoLakeBars(f"no lake bars for {list(symbols)} {timeframe} in {start}..{end}")

    strategy = base.strategy_id
    grid = {k: list(v) for k, v in STRATEGY_PARAM_GRIDS[strategy].items()}
    # Memoised, so the first fold's search reuses the statistics span's runs.
    run = params_runner(make_run_fn(), base)
    stress = params_runner(make_run_fn(cost_multiplier=COST_STRESS_MULTIPLIER), base)

    def optimize(train: Sequence[Any]) -> dict[str, Any]:
        if frozen:
            return dict(base.params)
        best = grid_search(grid, lambda params: run(params, train)).best
        assert best is not None  # the grid is never empty
        return dict(best.params)

    # The trial statistics come from one search over the first training span,
    # the only bars no fold ever scores.
    by_date, dates = group_by_date(bars)
    if len(dates) < train_days + test_days:
        # The walk forward counts trading days with bars, not calendar days.
        raise NoVerdict(f"{len(dates)} trading days of bars cannot hold one fold of "
                        f"{train_days} training + {test_days} test days")
    span = [bar for day in dates[:train_days] for bar in by_date[day]]
    trials = grid_search(grid, lambda params: run(params, span))
    scores = [r.score for r in trials.results]  # the default score is the trial's Sharpe
    deflated = deflated_sharpe(scores)
    stability = param_stability_share_of_grid(scores, total_cells=trials.total_combinations)
    if deflated is None or stability is None:
        raise NoVerdict(f"{len(scores)} grid trial(s) cannot give a deflated Sharpe "
                        "and a stability share")

    parameters = (full_params(strategy, base.params) if frozen
                  else full_params(strategy, trials.best.params if trials.best else {}))
    db.parent.mkdir(parents=True, exist_ok=True)
    store = ValidationReportStore(db, rehydrate=rehydrate_report)
    try:
        return generate_validation_report_by_date(
            bars,
            strategy_id=report_strategy_id,
            parameters=parameters,
            run_fn=run,
            optimize_fn=optimize,
            stress_run_fn=stress,
            deflated_sharpe=deflated.value,
            param_stability_share_of_grid=stability,
            train_days=train_days,
            test_days=test_days,
            warmup_bars=warmup_bar_count(strategy, full_params(strategy), len(symbols)),
            store=store,
        )
    except (ValidationRunError, WalkForwardFoldError) as exc:
        raise NoVerdict(str(exc)) from exc
    finally:
        store.close()
