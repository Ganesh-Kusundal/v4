"""Tests for parallel grid_search, ProcessPoolExecutor fallback, and swing validation profile."""

from __future__ import annotations

import pickle
import sqlite3
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

# Ensure spawned ProcessPoolExecutor workers can import this test module under --import-mode=importlib
for _parent in (Path(__file__).resolve().parents[1], Path(__file__).resolve().parents[2]):
    _p = str(_parent)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tradex_analytics.validation_report import (
    PROMOTION_CRITERIA,
    SWING_PROMOTION_CRITERIA,
    TradeValidationReport,
    rehydrate_report,
)
from tradex_domain import OHLC, Candle, Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.rule_set import RuleSet
from tradex_domain.value_objects import Price, Quantity
from tradex_execution.brain_ledger import BrainLedger
from tradex_execution.validation_report_store import ValidationReportStore
from tradex_replay.backtest import BacktestResult
from tradex_replay.brain import BrainConfig, neighbour_proposer, run_brain
from tradex_replay.brain_final import final_validation
from tradex_replay.optimization import grid_search

INST = Equity.of("NSE", "AAA")
CAP = 1_000_000.0
SEED = RuleSet(strategy_id="sma_cross", params={"fast": 5, "slow": 20})


def _top_level_eval(params: dict[str, Any]) -> BacktestResult:
    score = float(params["a"] * 10 + params["b"])
    return BacktestResult(
        total_return=score / 100.0,
        sharpe=score,
        max_drawdown=-0.01,
        num_trades=10,
        fills=[],
        equity_curve=[100.0, 100.0 + score],
    )


def _top_level_run_fn(
    rule_set: RuleSet, bars: list[Candle], warmup: tuple[Candle, ...] = ()
) -> BacktestResult:
    fast = int(rule_set.params["fast"])
    slow = int(rule_set.params["slow"])
    n = len(bars)
    ret = 0.05 + (fast * 0.001) - (slow * 0.0001)
    sharpe = 1.2 + (fast * 0.05) - (slow * 0.01)
    fills: list[dict[str, Any]] = []
    # Produce enough round trips in scored bars (at most n // 2)
    trips = min(25, n // 2)
    for i in range(trips):
        fills.append(
            {
                "time": bars[2 * i].timestamp,
                "instrument": str(INST.instrument_id),
                "side": "BUY",
                "qty": 1.0,
                "price": 100.0,
                "rejected": False,
            }
        )
        fills.append(
            {
                "time": bars[2 * i + 1].timestamp,
                "instrument": str(INST.instrument_id),
                "side": "SELL",
                "qty": 1.0,
                "price": 102.0,
                "rejected": False,
            }
        )
    return BacktestResult(
        total_return=ret,
        sharpe=sharpe,
        max_drawdown=-0.05,
        num_trades=len(fills),
        fills=fills,
        equity_curve=[CAP * (1 + ret * i / max(n, 1)) for i in range(n + 1)],
    )


def _make_daily_bars(
    start_day: date, end_day: date, *, timeframe: Timeframe = Timeframe.D1
) -> list[Candle]:
    bars: list[Candle] = []
    day = start_day
    while day <= end_day:
        px = Price(value=Decimal(100))
        bars.append(
            Candle(
                instrument=INST,
                timeframe=timeframe,
                ohlc=OHLC(open=px, high=px, low=px, close=px),
                volume=Quantity(value=Decimal(1000)),
                timestamp=datetime.combine(day, time(9, 15)),
            )
        )
        day += timedelta(days=1)
    return bars


def test_parallel_grid_search_matches_sequential_exactly() -> None:
    grid = {"a": [1, 2, 3], "b": [10, 20]}
    seq = grid_search(grid, _top_level_eval, max_workers=1)
    par = grid_search(grid, _top_level_eval, max_workers=2)
    assert [r.score for r in par.results] == [r.score for r in seq.results]
    assert [r.params for r in par.results] == [r.params for r in seq.results]
    assert par.best == seq.best


def test_grid_search_uses_process_pool_only_when_multiple_workers_and_combos() -> None:
    import tradex_replay.optimization as opt_mod

    calls = 0
    real_executor = opt_mod.ProcessPoolExecutor

    class SpyExecutor:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            self._inner = real_executor(*args, **kwargs)

        def __enter__(self) -> Any:
            return self._inner.__enter__()

        def __exit__(self, *args: Any) -> Any:
            return self._inner.__exit__(*args)

    with patch.object(opt_mod, "ProcessPoolExecutor", SpyExecutor):
        # Single combination -> must NOT spawn ProcessPoolExecutor
        grid_search({"a": [1], "b": [10]}, _top_level_eval, max_workers=2)
        assert calls == 0
        # Multiple combinations & max_workers > 1 -> MUST use ProcessPoolExecutor
        grid_search({"a": [1, 2], "b": [10]}, _top_level_eval, max_workers=2)
        assert calls == 1


def test_grid_search_falls_back_to_sequential_when_unpicklable() -> None:
    grid = {"a": [1, 2], "b": [10, 20]}
    offset = 3.0

    def local_eval(params: dict[str, Any]) -> BacktestResult:
        score = float(params["a"] * 10 + params["b"]) + offset
        return BacktestResult(
            total_return=score / 100.0,
            sharpe=score,
            max_drawdown=-0.01,
            num_trades=5,
            fills=[],
            equity_curve=[100.0, 100.0 + score],
        )

    seq = grid_search(grid, local_eval, max_workers=1)
    par = grid_search(grid, local_eval, max_workers=2)
    assert [r.score for r in par.results] == [r.score for r in seq.results]


def test_swing_promotion_criteria_thresholds_and_intraday_unchanged() -> None:
    assert [(c.field, c.threshold, c.strict) for c in SWING_PROMOTION_CRITERIA] == [
        ("oos_sharpe", 0.7, False),
        ("oos_round_trips", 20.0, False),
        ("oos_span_days", 180.0, False),
        ("net_pnl_at_2x_costs", 0.0, True),
        ("deflated_sharpe", 0.0, False),
        ("param_stability_share_of_grid", 0.6, False),
    ]
    assert [(c.field, c.threshold, c.strict) for c in PROMOTION_CRITERIA] == [
        ("oos_sharpe", 1.0, False),
        ("oos_round_trips", 100.0, False),
        ("oos_span_days", 90.0, False),
        ("net_pnl_at_2x_costs", 0.0, True),
        ("deflated_sharpe", 0.0, False),
        ("param_stability_share_of_grid", 0.6, False),
    ]


def test_swing_report_does_not_satisfy_intraday_live_promotion(tmp_path) -> None:
    store = ValidationReportStore(tmp_path / "state.db", rehydrate=rehydrate_report)
    try:
        identity = "sma_cross"
        swing_report = TradeValidationReport(
            report_id="swing-1",
            strategy_id=identity,
            parameter_set_hash="abc123def4560000",
            oos_sharpe=0.8,
            oos_round_trips=25,
            oos_fills=50,
            oos_span_days=200.0,
            expectancy=10.0,
            profit_factor=1.5,
            max_drawdown_pct=-5.0,
            deflated_sharpe=0.1,
            param_stability_share_of_grid=0.75,
            net_pnl_at_2x_costs=1000.0,
            bar_frequency="1d",
            profile="swing",
        )
        assert swing_report.passed is True
        assert swing_report.criteria == SWING_PROMOTION_CRITERIA
        store.save(swing_report)

        # Intraday promotion MUST remain False (default profile="intraday")
        assert not store.is_promotable(identity)
        assert not store.is_promotable(identity, profile="intraday")
        assert store.promotion_status(identity) == "not_evaluated"
        # Explicit swing query sees it
        assert store.is_promotable(identity, profile="swing")
        assert store.promotion_status(identity, profile="swing") == "passed"
    finally:
        store.close()


def test_sqlite_migration_adds_profile_column_defaulting_to_intraday(tmp_path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE tradex_validation_report (
            report_id                     TEXT    NOT NULL,
            strategy_id                   TEXT    NOT NULL,
            parameter_set_hash            TEXT    NOT NULL,
            oos_sharpe                    REAL    NOT NULL,
            oos_round_trips               INTEGER NOT NULL,
            oos_fills                     INTEGER NOT NULL,
            oos_span_days                 REAL    NOT NULL,
            expectancy                    REAL    NOT NULL,
            profit_factor                 REAL    NOT NULL,
            max_drawdown_pct              REAL    NOT NULL,
            deflated_sharpe               REAL    NOT NULL,
            param_stability_share_of_grid REAL    NOT NULL,
            net_pnl_at_2x_costs           REAL    NOT NULL,
            bar_frequency                 TEXT    NOT NULL,
            survives_2x_costs             INTEGER NOT NULL,
            passed                        INTEGER NOT NULL,
            failures                      TEXT    NOT NULL,
            created_at                    TEXT    NOT NULL,
            PRIMARY KEY (report_id),
            UNIQUE (strategy_id, parameter_set_hash)
        );
        INSERT INTO tradex_validation_report VALUES (
            'r1', 'sma_cross', 'hash1', 1.5, 120, 240, 120.0,
            10.0, 1.5, -5.0, 0.2, 0.8, 1000.0, '5m',
            1, 1, '[]', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.commit()
    conn.close()

    store = ValidationReportStore(db_path, rehydrate=rehydrate_report)
    try:
        loaded = store.get("sma_cross", "hash1")
        assert loaded is not None
        assert loaded.profile == "intraday"
        assert store.is_promotable("sma_cross")
        assert not store.is_promotable("sma_cross", profile="swing")
    finally:
        store.close()


@pytest.mark.parametrize("timeframe", ["1d", "1w"])
def test_final_validation_tags_swing_profile_only_for_daily_weekly_without_square_off(
    tmp_path, timeframe: str
) -> None:
    bars = _make_daily_bars(date(2023, 1, 1), date(2024, 9, 1), timeframe=Timeframe(timeframe))

    def load_bars(symbols, tf, start, end):
        return [b for b in bars if start <= b.timestamp <= end]

    swing_config = BrainConfig(
        symbols=("AAA",),
        timeframe=timeframe,
        start=date(2023, 6, 1),
        end=date(2024, 8, 1),
        train_days=90,
        slice_days=90,
        holdout_days=200,
        min_round_trips=3,
        square_off=None,
    )
    ledger = BrainLedger(tmp_path / "brain.db")
    store = ValidationReportStore(tmp_path / "reports.db", rehydrate=rehydrate_report)
    try:
        run_id = run_brain(
            ledger,
            swing_config,
            SEED,
            load_bars=load_bars,
            run_fn=_top_level_run_fn,
            stress_run_fn=_top_level_run_fn,
            proposer=neighbour_proposer,
        )
        report = final_validation(
            ledger,
            run_id,
            config=swing_config,
            load_bars=load_bars,
            run_fn=_top_level_run_fn,
            stress_run_fn=_top_level_run_fn,
            store=store,
            max_workers=2,
        )
        assert report.profile == "swing"
        assert report.bar_frequency == timeframe
        assert report.criteria == SWING_PROMOTION_CRITERIA
        assert not store.is_promotable("sma_cross")
    finally:
        store.close()
        ledger.close()


def test_final_validation_parallel_actually_invokes_process_pool(tmp_path) -> None:
    import tradex_replay.optimization as opt_mod

    payload = SEED.to_dict()
    assert pickle.loads(pickle.dumps(payload)) == payload
    assert RuleSet.from_dict(payload) == SEED

    bars = _make_daily_bars(date(2023, 1, 1), date(2024, 9, 1))

    def load_bars(symbols, timeframe, start, end):
        return [b for b in bars if start <= b.timestamp <= end]

    config = BrainConfig(
        symbols=("AAA",),
        timeframe="1d",
        start=date(2023, 6, 1),
        end=date(2024, 8, 1),
        train_days=90,
        slice_days=90,
        holdout_days=200,
        min_round_trips=3,
        square_off=None,
    )
    ledger = BrainLedger(tmp_path / "brain.db")
    store = ValidationReportStore(tmp_path / "reports.db", rehydrate=rehydrate_report)
    calls = 0
    real_executor = opt_mod.ProcessPoolExecutor

    class SpyExecutor:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal calls
            calls += 1
            self._inner = real_executor(*args, **kwargs)

        def __enter__(self) -> Any:
            return self._inner.__enter__()

        def __exit__(self, *args: Any) -> Any:
            return self._inner.__exit__(*args)

    try:
        run_id = run_brain(
            ledger,
            config,
            SEED,
            load_bars=load_bars,
            run_fn=_top_level_run_fn,
            stress_run_fn=_top_level_run_fn,
            proposer=neighbour_proposer,
        )
        with patch.object(opt_mod, "ProcessPoolExecutor", SpyExecutor):
            report = final_validation(
                ledger,
                run_id,
                config=config,
                load_bars=load_bars,
                run_fn=_top_level_run_fn,
                stress_run_fn=_top_level_run_fn,
                store=store,
                max_workers=2,
            )
        assert calls == 1
        assert report.param_stability_share_of_grid > 0.0
    finally:
        store.close()
        ledger.close()


def test_final_validation_keeps_intraday_profile_when_square_off_set(tmp_path) -> None:
    bars = _make_daily_bars(date(2023, 1, 1), date(2024, 9, 1))

    def load_bars(symbols, timeframe, start, end):
        return [b for b in bars if start <= b.timestamp <= end]

    intraday_square_off_config = BrainConfig(
        symbols=("AAA",),
        timeframe="1d",
        start=date(2023, 6, 1),
        end=date(2024, 8, 1),
        train_days=90,
        slice_days=90,
        holdout_days=200,
        min_round_trips=3,
        square_off="15:15",
    )
    ledger = BrainLedger(tmp_path / "brain.db")
    store = ValidationReportStore(tmp_path / "reports.db", rehydrate=rehydrate_report)
    try:
        run_id = run_brain(
            ledger,
            intraday_square_off_config,
            SEED,
            load_bars=load_bars,
            run_fn=_top_level_run_fn,
            stress_run_fn=_top_level_run_fn,
            proposer=neighbour_proposer,
        )
        report = final_validation(
            ledger,
            run_id,
            config=intraday_square_off_config,
            load_bars=load_bars,
            run_fn=_top_level_run_fn,
            stress_run_fn=_top_level_run_fn,
            store=store,
        )
        assert report.profile == "intraday"
        assert report.criteria == PROMOTION_CRITERIA
    finally:
        store.close()
        ledger.close()
