"""Parameter optimization for backtesting.

Provides grid search (optionally parallel) and walk-forward optimization
over strategy parameters.
"""

from __future__ import annotations

import itertools
import math
import pickle
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Any

from tradex_replay.backtest import BacktestResult


@dataclass(frozen=True, slots=True)
class OptimizationResult:
    """Result from a single parameter combination."""

    params: dict[str, Any]
    result: BacktestResult
    score: float = 0.0

    def __post_init__(self) -> None:
        # 0.0 is the unset sentinel: an explicit score of 0.0 is indistinguishable
        # from unset by design, so _default_score overrides it — accepted limitation.
        if self.score == 0.0:
            object.__setattr__(self, "score", _default_score(self.result))


@dataclass(frozen=True, slots=True)
class GridSearchResult:
    """Result from a grid search optimization."""

    results: tuple[OptimizationResult, ...]
    best: OptimizationResult | None = None
    total_combinations: int = 0

    @property
    def top_n(self) -> list[OptimizationResult]:
        """Return results sorted by score descending."""
        return sorted(self.results, key=lambda r: r.score, reverse=True)


def _default_score(result: BacktestResult) -> float:
    """Risk-adjusted default score: Sharpe, floored to 0.0 when not finite.

    Raw ``total_return`` as the default ranks a high-return,
    high-drawdown grid point above a steadier one — the classic
    overfitting trap. Sharpe is already computed on every
    ``BacktestResult``, so the default ranks on risk-adjusted return.
    A non-finite Sharpe (flat or single-observation equity curve)
    scores 0.0 rather than poisoning ``max``/``sorted`` with NaN.
    """
    return result.sharpe if math.isfinite(result.sharpe) else 0.0


def _init_worker(parent_sys_path: list[str]) -> None:
    """Ensure spawned workers inherit ``sys.path`` from the parent process."""
    for entry in reversed(parent_sys_path):
        if entry not in sys.path:
            sys.path.insert(0, entry)


def _evaluate_combo(
    task: tuple[
        list[str],
        tuple[Any, ...],
        Callable[[dict[str, Any]], BacktestResult],
        Callable[[BacktestResult], float] | None,
    ],
) -> OptimizationResult:
    """Top-level picklable worker for ``ProcessPoolExecutor`` in :func:`grid_search`."""
    keys, combo, run_fn, score_fn = task
    params = dict(zip(keys, combo))
    bt_result = run_fn(params)
    score = score_fn(bt_result) if score_fn else _default_score(bt_result)
    return OptimizationResult(params=params, result=bt_result, score=score)


def grid_search(
    param_grid: dict[str, Sequence[Any]],
    run_fn: Callable[[dict[str, Any]], BacktestResult],
    score_fn: Callable[[BacktestResult], float] | None = None,
    *,
    max_workers: int = 1,
) -> GridSearchResult:
    """Run a grid search over parameter combinations.

    Parameters
    ----------
    param_grid : dict[str, Sequence[Any]]
        Parameter names mapped to sequences of values to try.
        Example: {"fast_period": [5, 10, 20], "slow_period": [30, 50, 100]}
    run_fn : Callable
        Function that takes a param dict and returns a BacktestResult.
    score_fn : Callable | None
        Function to score a BacktestResult. Defaults to risk-adjusted
        Sharpe (see ``_default_score``).
    max_workers : int
        Parallelism for evaluating combinations (default 1 = sequential).
        When > 1 and there are multiple combinations, runs via
        ``ProcessPoolExecutor`` if ``run_fn`` and ``score_fn`` are picklable,
        falling back to sequential execution otherwise.

    Returns
    -------
    GridSearchResult
        Results from all parameter combinations (order preserved).

    Example
    -------
    >>> def run_backtest(params):
    ...     engine = BacktestEngine()
    ...     strategy = MyStrategy(**params)
    ...     return engine.run(strategy, data)
    >>> result = grid_search(
    ...     {"fast": [5, 10], "slow": [30, 50]},
    ...     run_backtest,
    ... )
    >>> print(result.best.params)
    """
    keys = list(param_grid.keys())
    values = list(param_grid.values())
    combinations = list(itertools.product(*values))

    def _evaluate(combo: tuple[Any, ...]) -> OptimizationResult:
        return _evaluate_combo((keys, combo, run_fn, score_fn))

    if max_workers > 1 and len(combinations) > 1:
        try:
            pickle.dumps((run_fn, score_fn, keys, combinations))
        except (pickle.PicklingError, AttributeError, TypeError):
            evaluated = [_evaluate(c) for c in combinations]
        else:
            tasks = [(keys, c, run_fn, score_fn) for c in combinations]
            with ProcessPoolExecutor(
                max_workers=max_workers,
                initializer=_init_worker,
                initargs=(list(sys.path),),
            ) as pool:
                evaluated = list(pool.map(_evaluate_combo, tasks))
    else:
        evaluated = [_evaluate(c) for c in combinations]

    results = [r for r in evaluated if r is not None]
    best = max(results, key=lambda r: r.score) if results else None

    return GridSearchResult(
        results=tuple(results),
        best=best,
        total_combinations=len(combinations),
    )


def make_grid_optimizer(
    param_grid: dict[str, Sequence[Any]],
    run_fn: Callable[[dict[str, Any], Sequence[Any]], BacktestResult],
    score_fn: Callable[[BacktestResult], float] | None = None,
    *,
    max_workers: int = 1,
) -> Callable[[Sequence[Any]], dict[str, Any]]:
    """Build a walk-forward ``optimize_fn`` from a parameter grid.

    The returned callable matches ``run_walk_forward``'s ``optimize_fn``
    signature: given training data, run ``grid_search`` over it (binding the
    data into ``run_fn``) and return the best params (``{}`` when nothing
    succeeded).

    Parameters
    ----------
    param_grid : dict[str, Sequence[Any]]
        Parameter grid passed through to :func:`grid_search`.
    run_fn : Callable
        Function taking ``(params, data_subset)`` and returning a BacktestResult.
    score_fn : Callable | None
        Scoring function passed through to :func:`grid_search`.
    max_workers : int
        Parallelism for each grid search (default 1 = sequential).

    Returns
    -------
    Callable[[Sequence[Any]], dict[str, Any]]
        An ``optimize_fn`` for ``run_walk_forward``.
    """

    def optimize_fn(train_data: Sequence[Any]) -> dict[str, Any]:
        result = grid_search(
            param_grid,
            lambda params: run_fn(params, train_data),
            score_fn=score_fn,
            max_workers=max_workers,
        )
        return dict(result.best.params) if result.best is not None else {}

    return optimize_fn


