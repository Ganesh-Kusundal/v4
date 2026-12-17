"""``tradex-brain``: the strategy brain's command line.

``validate`` runs one strategy's parameter grid through the existing
six-criterion gate (``tradex_replay.validation``) over lake bars, prints the
criteria and the verdict, and stores the report. Exit code 0 only if it passed.
"""

from __future__ import annotations

import argparse
import time as clock
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from tradex_analytics import (
    COST_STRESS_MULTIPLIER,
    deflated_sharpe,
    param_stability_share_of_grid,
)
from tradex_domain.paths import default_runtime_dir
from tradex_domain.rule_set import STRATEGY_PARAM_GRIDS, RuleSet
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_replay.optimization import GridSearchResult, grid_search
from tradex_replay.validation import (
    ValidationRunError,
    generate_validation_report_by_date,
    rehydrate_report,
)
from tradex_replay.walk_forward import WalkForwardFoldError, group_by_date

from tradex_agent.brain_runs import full_params, load_bars, make_run_fn

#: Strategies the gate cannot judge yet, and why (one line each).
_NOT_VALIDATED = {
    "bracket_breakout": "bracket_breakout is not validated: an entry that never fills "
    "(dropped by the rule gate or the square-off) leaves a phantom position that "
    "blocks its next entries",
}


def default_brain_db() -> Path:
    """The brain's own SQLite file: reports here, and the brain ledger beside them."""
    return default_runtime_dir() / "brain" / "brain.sqlite"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tradex-brain")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="run the six-criterion gate on lake bars")
    validate.add_argument("--strategy", required=True, choices=sorted(STRATEGY_PARAM_GRIDS))
    validate.add_argument("--symbols", required=True, help="comma separated NSE symbols")
    validate.add_argument("--timeframe", required=True)
    validate.add_argument("--from", dest="start", required=True, type=date.fromisoformat)
    validate.add_argument("--to", dest="end", required=True, type=date.fromisoformat)
    validate.add_argument(
        "--train-days", type=int, default=250, help="training window, in trading days"
    )
    validate.add_argument("--test-days", type=int, default=65, help="test window, in trading days")
    validate.add_argument(
        "--db",
        type=Path,
        default=None,
        help="report store (default: the brain's own file). A passing report is visible "
        "to promotion only when this points at the session journal.",
    )
    return parser


def validate(args: argparse.Namespace) -> int:
    started = clock.monotonic()
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    bars = load_bars(
        symbols,
        args.timeframe,
        datetime.combine(args.start, time.min),
        datetime.combine(args.end, time(23, 59)),
    )
    if not bars:
        print(f"no lake bars for {symbols} {args.timeframe} in {args.start}..{args.end}")
        return 1

    base = RuleSet(strategy_id=args.strategy, params={})
    grid = {k: list(v) for k, v in STRATEGY_PARAM_GRIDS[args.strategy].items()}
    run_fn, stress_fn = make_run_fn(), make_run_fn(cost_multiplier=COST_STRESS_MULTIPLIER)

    def run(params: dict[str, Any], window: Sequence[Any]) -> Any:
        return run_fn(replace(base, params=params), window)

    def stress(params: dict[str, Any], window: Sequence[Any]) -> Any:
        return stress_fn(replace(base, params=params), window)

    searches: dict[tuple[Any, Any, int], GridSearchResult] = {}

    def search(train: Sequence[Any]) -> GridSearchResult:
        key = (train[0].timestamp, train[-1].timestamp, len(train))
        if key not in searches:  # the first fold trains on the statistics span
            searches[key] = grid_search(grid, lambda params: run(params, train))
        return searches[key]

    def optimize(train: Sequence[Any]) -> dict[str, Any]:
        best = search(train).best
        assert best is not None  # the grid is never empty
        return dict(best.params)

    # The trial statistics come from one search over the first training span,
    # the only bars no fold ever scores.
    by_date, dates = group_by_date(bars)
    if len(dates) < args.train_days + args.test_days:
        # The walk forward counts trading days with bars, not calendar days.
        print(f"no verdict: {len(dates)} trading days of bars cannot hold one fold of "
              f"{args.train_days} training + {args.test_days} test days")
        return 1
    span =[bar for day in dates[: args.train_days] for bar in by_date[day]]
    trials = search(span)
    scores = [r.score for r in trials.results]  # the default score is the trial's Sharpe
    deflated = deflated_sharpe(scores)
    stability = param_stability_share_of_grid(scores, total_cells=trials.total_combinations)
    if deflated is None or stability is None:
        print(f"no verdict: {len(scores)} grid trial(s) cannot give a deflated Sharpe "
              "and a stability share")
        return 1

    lookback = max(
        int(v)
        for v in [*full_params(args.strategy).values(), *(x for xs in grid.values() for x in xs)]
    )
    db = args.db or default_brain_db()
    db.parent.mkdir(parents=True, exist_ok=True)
    store = ValidationReportStore(db, rehydrate=rehydrate_report)
    try:
        report = generate_validation_report_by_date(
            bars,
            strategy_id=args.strategy,
            parameters=full_params(args.strategy, trials.best.params if trials.best else {}),
            run_fn=run,
            optimize_fn=optimize,
            stress_run_fn=stress,
            deflated_sharpe=deflated.value,
            param_stability_share_of_grid=stability,
            train_days=args.train_days,
            test_days=args.test_days,
            # The carried warm-up counts interleaved bars of every symbol.
            warmup_bars=(lookback + 1) * len(symbols),
            store=store,
        )
    except (ValidationRunError, WalkForwardFoldError) as exc:
        print(f"no verdict: {exc}")
        return 1
    finally:
        store.close()

    for criterion in report.criteria:
        verdict = "PASS" if criterion.satisfied_by(report) else "FAIL"
        print(f"{verdict}  {criterion.describe()}  (value {criterion.value_of(report):g})")
    print(f"passed: {report.passed}")
    print(f"stored: report {report.report_id} in {db}")
    print(f"wall time: {clock.monotonic() - started:.1f}s")
    return 0 if report.passed else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.strategy in _NOT_VALIDATED:
        parser.error(_NOT_VALIDATED[args.strategy])
    return validate(args)


if __name__ == "__main__":
    raise SystemExit(main())
