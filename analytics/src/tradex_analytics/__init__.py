"""Analytics module — technical indicators and performance reports."""

from tradex_analytics import options
from tradex_analytics._math import (
    sma,
)
from tradex_analytics._round_trips import (
    days_open_at_close,
    exit_reasons,
    square_off_end_of_day,
)
from tradex_analytics.engine import AnalyticsEngine
from tradex_analytics.incremental import (
    StatefulIndicator,
    StreamingEMA,
    StreamingRSI,
    StreamingSMA,
)
from tradex_analytics.indicators import (
    ema,
    macd,
    roc,
    rsi,
)
from tradex_analytics.probability import win_rate
from tradex_analytics.reports import (
    drawdown_episodes,
    max_drawdown,
    sharpe_ratio,
    sortino_ratio,
    total_return,
)
from tradex_analytics.trade_metrics import (
    Statistics,
    StrategyPnl,
    Trade,
    build_backtest_report,
    compute_statistics,
    pnl_by_strategy,
    positions_pnl_by_strategy,
    round_trip_trades,
    trade_summary,
)
from tradex_analytics.validation_report import (
    COST_STRESS_MULTIPLIER,
    GATING_FIELDS,
    MIN_DEFLATED_SHARPE,
    MIN_OOS_ROUND_TRIPS,
    MIN_OOS_SHARPE,
    MIN_OOS_SPAN_DAYS,
    MIN_PARAM_STABILITY_SHARE,
    PROMOTION_CRITERIA,
    REPORT_FIELDS,
    SWING_PROMOTION_CRITERIA,
    PromotionCriterion,
    TradeValidationReport,
    ValidationReportError,
    concatenated_oos_sharpe,
    count_round_trips,
    oos_fills_in,
    parameter_set_hash,
    round_trips_from_fills,
)

__all__ = [
    "COST_STRESS_MULTIPLIER",
    "GATING_FIELDS",
    "MIN_DEFLATED_SHARPE",
    "MIN_OOS_ROUND_TRIPS",
    "MIN_OOS_SHARPE",
    "MIN_OOS_SPAN_DAYS",
    "MIN_PARAM_STABILITY_SHARE",
    "PROMOTION_CRITERIA",
    "REPORT_FIELDS",
    "SWING_PROMOTION_CRITERIA",
    "AnalyticsEngine",
    "PromotionCriterion",
    "Statistics",
    "Trade",
    "TradeValidationReport",
    "ValidationReportError",
    "compute_statistics",
    "concatenated_oos_sharpe",
    "count_round_trips",
    "drawdown_episodes",
    "ema",
    "macd",
    "max_drawdown",
    "oos_fills_in",
    "options",
    "parameter_set_hash",
    "roc",
    "StrategyPnl",
    "pnl_by_strategy",
    "positions_pnl_by_strategy",
    "round_trip_trades",
    "round_trips_from_fills",
    "days_open_at_close",
    "square_off_end_of_day",
    "exit_reasons",
    "build_backtest_report",
    "trade_summary",
    "rsi",
    "sharpe_ratio",
    "sma",
    "sortino_ratio",
    "StatefulIndicator",
    "StreamingEMA",
    "StreamingRSI",
    "StreamingSMA",
    "total_return",
    "win_rate",
]
