"""Lake service layer: data access, SQL screeners, and simulations."""

from tradex_interfaces.lake.daily_bars import (
    daily_candles,
    load_daily_bars,
    load_daily_bars_batch,
)
from tradex_interfaces.lake.gap_sync import (
    gap_sync_status,
    record_report,
    reset_gap_sync_job_for_tests,
    run_gap_sync,
    start_background,
)
from tradex_interfaces.lake.intraday import (
    OFFICIAL_CHANGE_TIMEOUT_S,
    RANK_COLUMNS,
    apply_official_change,
    build_intraday_screener_ctes,
    invalid_rank_by,
    lake_day_coverage,
    parse_hhmm,
    run_intraday_screener,
    run_intraday_screener_run,
    with_official_change,
)
from tradex_interfaces.lake.intraday_backtest import run_intraday_screener_backtest
from tradex_interfaces.lake.queries import (
    run_bars,
    run_date_range,
    run_query,
    run_schema,
    run_symbols,
)
from tradex_interfaces.lake.screeners import latest_breadth, run_breadth, run_momentum
from tradex_interfaces.lake.simulator import (
    VALID_STRATEGIES,
    SimulateValidationError,
    align_equity_curves,
    compute_corr,
    compute_correlation,
    run_correlation,
    run_portfolio,
    run_simulate,
    sanitize_simulate_params,
    simulate_strategy,
)

__all__ = [
    "OFFICIAL_CHANGE_TIMEOUT_S",
    "VALID_STRATEGIES",
    "SimulateValidationError",
    "RANK_COLUMNS",
    "align_equity_curves",
    "apply_official_change",
    "build_intraday_screener_ctes",
    "compute_corr",
    "compute_correlation",
    "daily_candles",
    "gap_sync_status",
    "invalid_rank_by",
    "lake_day_coverage",
    "latest_breadth",
    "load_daily_bars",
    "load_daily_bars_batch",
    "parse_hhmm",
    "record_report",
    "reset_gap_sync_job_for_tests",
    "run_gap_sync",
    "start_background",
    "run_correlation",
    "run_intraday_screener",
    "run_intraday_screener_backtest",
    "run_intraday_screener_run",
    "with_official_change",
    "run_bars",
    "run_breadth",
    "run_date_range",
    "run_momentum",
    "run_portfolio",
    "run_simulate",
    "run_query",
    "run_schema",
    "run_symbols",
    "sanitize_simulate_params",
    "simulate_strategy",
]
