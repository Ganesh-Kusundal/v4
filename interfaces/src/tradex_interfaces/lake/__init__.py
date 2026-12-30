"""Lake service layer: data access, SQL screeners, and simulations."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, str] = {
    "OFFICIAL_CHANGE_TIMEOUT_S": "intraday",
    "VALID_STRATEGIES": "simulator",
    "SimulateValidationError": "simulator",
    "RANK_COLUMNS": "intraday",
    "align_equity_curves": "simulator",
    "apply_official_change": "intraday",
    "build_intraday_screener_ctes": "intraday",
    "cached_lake_call": "store",
    "compute_corr": "simulator",
    "compute_correlation": "simulator",
    "daily_candles": "daily_bars",
    "gap_sync_status": "gap_sync",
    "invalid_rank_by": "intraday",
    "invalidate_lake_cache": "store",
    "lake_day_coverage": "intraday",
    "latest_breadth": "screeners",
    "latest_lake_date": "store",
    "load_daily_bars": "daily_bars",
    "load_daily_bars_batch": "daily_bars",
    "ohlcv_base_path": "store",
    "parse_hhmm": "intraday",
    "record_report": "gap_sync",
    "reset_gap_sync_job_for_tests": "gap_sync",
    "run_bars": "queries",
    "run_breadth": "screeners",
    "run_correlation": "simulator",
    "run_date_range": "queries",
    "run_gap_sync": "gap_sync",
    "run_intraday_screener": "intraday",
    "run_intraday_screener_backtest": "intraday_backtest",
    "run_intraday_screener_run": "intraday",
    "run_momentum": "screeners",
    "run_portfolio": "simulator",
    "run_query": "queries",
    "run_schema": "queries",
    "run_simulate": "simulator",
    "run_symbols": "queries",
    "sanitize_simulate_params": "simulator",
    "simulate_strategy": "simulator",
    "start_background": "gap_sync",
    "with_official_change": "intraday",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"tradex_interfaces.lake.{module_name}")
    return getattr(module, name)
