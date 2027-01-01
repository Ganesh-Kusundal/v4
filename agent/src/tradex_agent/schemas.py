"""Pure normalization/validation helpers and the read-only MCP allowlist.

This module is the single source of truth for which tools the agent server
exposes and what arguments they accept. It contains no I/O and no broker/LLM
imports so it can be used by both the server dispatch and the tool layer.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from tradex_domain.enums import ExchangeId
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME


class BacktestConfig(BaseModel):
    """Typed backtest-engine knobs (W1E T4) — the one config both the chart
    and agent backtest entries accept.

    Deliberately value-only: ``fee_calculator`` / ``slippage_model`` /
    ``risk_manager`` are **not** fields, so no caller can switch costs or the
    cash floor off in a run whose numbers are read as evidence. Unknown keys
    are rejected (``extra="forbid"``) rather than silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    initial_capital: float | None = None
    partial_fills: bool = False
    max_fill_fraction: float | None = None
    latency_bars: int = 0


# Read-only tool allowlist. ``tools/list`` and dispatch both source from here.
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "backtest",
    "backtest_intraday_screener",
    "compute_indicator",
    "data_coverage",
    "get_broker_status",
    "get_correlation",
    "get_fundamentals",
    "get_futures_contracts",
    "get_market_breadth",
    "get_market_depth",
    "get_market_news",
    "get_market_overview",
    "get_nse_market",
    "get_options_chain",
    "get_portfolio",
    "get_quote",
    "get_seasonality",
    "get_system_health",
    "get_top_movers",
    "get_trading_state",
    "intraday_edge",
    "list_indicators",
    "list_scanners",
    "list_strategies",
    "market_history",
    "propose_order",
    "query_datalake_sql",
    "run_intraday_screener",
    "run_scanner",
    "screen_universe_momentum",
    "search_instruments",
    "stock_tear_sheet",
    "window_moves",
    "screen_test",
    "screen_save",
    "screen_list",
    "screen_delete",
    "price_levels",
    "order_blocks",
    "volume_profile",
)

# Any tool name containing one of these tokens is treated as order-capable and
# denied at the MCP boundary. Read-only Phase 1/2 must never expose them.
_ORDER_CAPABLE_SUBSTRINGS: tuple[str, ...] = (
    "place",
    "modify",
    "cancel",
    "kill",
)
_ORDER_CAPABLE_PATTERNS: tuple[re.Pattern[str], ...] = (re.compile(r"(?<![a-z])live(?![a-z])"),)

_SYMBOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._&-]{0,63}$")


def is_order_capable_name(name: str) -> bool:
    """Return True when a tool name looks order/live-capable.

    The check is intentionally conservative: forbidden order tokens are matched
    as case-insensitive substrings, and live-capable names are matched on word
    boundaries so we deny enable_live/live_toggle without blocking unrelated
    words like "deliver".
    """
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    if any(token in lowered for token in _ORDER_CAPABLE_SUBSTRINGS):
        return True
    return any(pattern.search(lowered) is not None for pattern in _ORDER_CAPABLE_PATTERNS)


def validate_symbol(value: Any, *, field: str = "symbol") -> str:
    symbol = str(value or "").strip().upper()
    if not symbol:
        raise ValueError(f"invalid {field}: must be non-empty")
    if not _SYMBOL_RE.fullmatch(symbol):
        raise ValueError(f"invalid {field}: {value!r}")
    return symbol


def validate_exchange(value: Any, *, field: str = "exchange") -> str:
    exchange = str(value or "").strip().upper()
    if not exchange:
        raise ValueError(f"invalid {field}: must be non-empty")
    try:
        ExchangeId(exchange)
    except Exception as exc:
        raise ValueError(f"invalid {field}: {value!r}") from exc
    return exchange


def validate_interval(value: Any, *, field: str = "interval") -> str:
    interval = str(value or "").strip()
    if not interval:
        raise ValueError(f"invalid {field}: must be non-empty")
    if interval not in INTERVAL_TO_TIMEFRAME:
        raise ValueError(f"invalid {field}: {value!r}")
    return interval


#: Bars a single ``market_history`` call returns when no ``limit`` is given.
DEFAULT_HISTORY_LIMIT: int = 2000

#: Hard ceiling on bars per call. A year of 1-minute bars is ~94k, which is
#: more than any consumer needs in one tool result and enough to exhaust a
#: model's context long before the user sees an answer.
MAX_HISTORY_LIMIT: int = 5000

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_iso_date(value: Any, *, field: str, end_of_day: bool = False) -> datetime:
    """Parse an ISO date/datetime into a ``datetime``.

    A **date-only** value names a whole day, not an instant: as a ``start`` it
    is that day's open, and as an ``end`` it is that day's last bar. Returning
    midnight for ``end`` would silently drop the final session, because the
    store masks ``timestamp <= end``.
    """
    if isinstance(value, datetime):
        parsed = value
        raw = parsed.isoformat()
    else:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError(f"invalid {field}: must be non-empty")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception as exc:
            raise ValueError(f"invalid {field}: {value!r}") from exc
    if end_of_day and _DATE_ONLY_RE.match(raw):
        parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
    return parsed


def _comparable(moment: datetime) -> datetime:
    """Normalize to naive IST for ordering.

    Aware input is CONVERTED to IST, never stripped: stripping would compare
    wall clocks from different zones (04:00Z vs 09:00+05:30 reads ordered
    while the instants are inverted). Naive input is the platform's IST wall
    clock and passes through untouched.
    """
    return to_ist_naive(moment)


def validate_window(start: datetime, end: datetime) -> None:
    """Refuse an inverted window before any I/O happens.

    An inverted window used to return an empty series, which is
    indistinguishable from "the lake has no bars here" — the exact confusion
    the coverage tool and the prompt rules exist to prevent.
    """
    if _comparable(start) > _comparable(end):
        raise ValueError("invalid window: start is after end")


def validate_limit(value: Any) -> int:
    """Validate the per-call bar cap. ``True`` is not an int here."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"invalid limit: {value!r}")
    if value < 1 or value > MAX_HISTORY_LIMIT:
        raise ValueError(f"invalid limit: must be between 1 and {MAX_HISTORY_LIMIT}")
    return value


_BACKTEST_ALLOWED_KEYS: tuple[str, ...] = (
    "strategy",
    "symbol",
    "exchange",
    "interval",
    "start",
    "end",
    "initial_capital",
    "params",
    "config",
    "correlation_id",
)


def validate_backtest_args(arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize backtest tool arguments.

    Returns a new dict with normalized values; does not mutate the input.
    Unknown keys are rejected explicitly so the MCP boundary returns a clear
    validation error instead of leaking a TypeError from the tool signature.
    """
    args = dict(arguments or {})

    unknown = sorted(set(args) - set(_BACKTEST_ALLOWED_KEYS))
    if unknown:
        raise ValueError(f"unknown argument(s): {', '.join(unknown)}")

    strategy = str(args.get("strategy") or "").strip()
    if not strategy:
        raise ValueError("invalid strategy: must be non-empty")

    normalized: dict[str, Any] = dict(args)
    normalized["strategy"] = strategy
    normalized["symbol"] = validate_symbol(args.get("symbol"))
    normalized["exchange"] = validate_exchange(args.get("exchange", "NSE"))
    normalized["interval"] = validate_interval(args.get("interval", "1D"))
    normalized["start"] = validate_iso_date(args.get("start"), field="start")
    normalized["end"] = validate_iso_date(args.get("end"), field="end", end_of_day=True)
    validate_window(normalized["start"], normalized["end"])

    params = args.get("params")
    if params is not None and not isinstance(params, dict):
        raise ValueError("invalid params: must be an object")
    if params is not None:
        normalized["params"] = dict(params)

    if "initial_capital" in args:
        raw_cap = args["initial_capital"]
        if isinstance(raw_cap, bool):
            raise ValueError("invalid initial_capital: must be a number")
        try:
            cap = float(raw_cap)
        except Exception as exc:
            raise ValueError("invalid initial_capital: must be a number") from exc
        if not math.isfinite(cap) or cap <= 0:
            raise ValueError("invalid initial_capital: must be > 0 and finite")
        normalized["initial_capital"] = cap

    config = args.get("config")
    if config is not None and not isinstance(config, dict):
        raise ValueError("invalid config: must be an object")
    if config is not None:
        # Typed config (W1E T4): unknown keys are rejected here at the MCP
        # boundary instead of leaking into BacktestEngine(**config).
        try:
            BacktestConfig(**config)
        except Exception as exc:
            raise ValueError(f"invalid config: {exc}") from exc
        normalized["config"] = dict(config)

    if "correlation_id" in args:
        cid = args.get("correlation_id")
        if cid is not None:
            cid = str(cid).strip()
            if not cid:
                raise ValueError("invalid correlation_id: must be non-empty")
            normalized["correlation_id"] = cid

    return normalized


_MARKET_HISTORY_ALLOWED_KEYS: tuple[str, ...] = (
    "symbol",
    "exchange",
    "interval",
    "start",
    "end",
    "limit",
    "correlation_id",
)


def validate_market_history_args(arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and normalize market_history tool arguments."""
    args = dict(arguments or {})
    unknown = sorted(set(args) - set(_MARKET_HISTORY_ALLOWED_KEYS))
    if unknown:
        raise ValueError(f"unknown argument(s): {', '.join(unknown)}")

    normalized: dict[str, Any] = dict(args)
    normalized["symbol"] = validate_symbol(args.get("symbol"))
    normalized["exchange"] = validate_exchange(args.get("exchange", "NSE"))
    normalized["interval"] = validate_interval(args.get("interval", "1D"))
    normalized["start"] = validate_iso_date(args.get("start"), field="start")
    normalized["end"] = validate_iso_date(args.get("end"), field="end", end_of_day=True)
    validate_window(normalized["start"], normalized["end"])
    normalized["limit"] = validate_limit(args.get("limit", DEFAULT_HISTORY_LIMIT))
    if "correlation_id" in args:
        cid = args.get("correlation_id")
        if cid is not None:
            cid = str(cid).strip()
            if not cid:
                raise ValueError("invalid correlation_id: must be non-empty")
            normalized["correlation_id"] = cid
    return normalized


_DATA_COVERAGE_ALLOWED_KEYS: tuple[str, ...] = ("symbol", "exchange")


def validate_data_coverage_args(arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalize ``data_coverage`` arguments; ``symbol`` is optional.

    No symbol asks a different question — how many symbols the store holds — so
    it is omitted from the result rather than defaulted to a symbol name.
    """
    args = dict(arguments or {})
    unknown = sorted(set(args) - set(_DATA_COVERAGE_ALLOWED_KEYS))
    if unknown:
        raise ValueError(f"unknown argument(s): {', '.join(unknown)}")
    # The default has to be applied here, not only in the tool signature: a
    # client that omits `exchange` sends no key at all, and passing None to the
    # validator made every dispatched coverage call fail as "must be non-empty".
    out: dict[str, Any] = {"exchange": validate_exchange(args.get("exchange", "NSE"))}
    if args.get("symbol") is not None:
        out["symbol"] = validate_symbol(args.get("symbol"))
    return out


class _ToolArgs(BaseModel):
    """Base of every tool's argument model: an unknown key is an error (W4D T1)."""

    model_config = ConfigDict(extra="forbid")


class BacktestArgs(_ToolArgs):
    strategy: str
    symbol: str
    exchange: str = "NSE"
    interval: str = "1D"
    start: str | datetime
    end: str | datetime
    # Any: validate_backtest_args owns the numeric rules (bool is not a number).
    initial_capital: Any = None
    params: dict[str, Any] | None = None
    config: BacktestConfig | None = None
    correlation_id: str | None = None


class MarketHistoryArgs(_ToolArgs):
    symbol: str
    exchange: str = "NSE"
    interval: str = "1D"
    start: str | datetime
    end: str | datetime
    limit: StrictInt = DEFAULT_HISTORY_LIMIT
    correlation_id: str | None = None


class DataCoverageArgs(_ToolArgs):
    symbol: str | None = None
    exchange: str = "NSE"


class ListStrategiesArgs(_ToolArgs):
    pass


# -- the ported Node tools (W4D T2) ------------------------------------------

#: Rows one search or one batch tool returns unless a caller asks for fewer.
DEFAULT_SEARCH_LIMIT: int = 20
MAX_SEARCH_LIMIT: int = 50


class SearchInstrumentsArgs(_ToolArgs):
    query: str
    asset_class: str | None = None
    limit: int = DEFAULT_SEARCH_LIMIT


class GetQuoteArgs(_ToolArgs):
    symbol: str
    exchange: str = "NSE"
    broker: str | None = None


class GetMarketDepthArgs(_ToolArgs):
    symbol: str
    exchange: str = "NSE"
    levels: StrictInt = Field(default=5, ge=1, le=30)
    broker: str | None = None


class GetFundamentalsArgs(_ToolArgs):
    symbols: list[str]
    fields: list[str] | None = None
    source: str | None = None
    refresh: bool = False


class GetOptionsChainArgs(_ToolArgs):
    underlying: str
    expiry: str | None = None
    exchange: str = "NSE"
    live: bool = False


class GetFuturesContractsArgs(_ToolArgs):
    underlying: str
    exchange: str = "NSE"


class GetMarketOverviewArgs(_ToolArgs):
    range: str = "3M"
    market: str = "IN"


class GetMarketNewsArgs(_ToolArgs):
    symbols: list[str]
    page_size: int | None = None
    broker: str | None = None


class GetPortfolioArgs(_ToolArgs):
    broker: str | None = None


class GetSystemHealthArgs(_ToolArgs):
    pass


class ScreenUniverseMomentumArgs(_ToolArgs):
    lookback_days: int = 63
    direction: str = "strong"
    limit: int = 15
    min_price: float = 20
    only_above_sma50: bool = False


class GetMarketBreadthArgs(_ToolArgs):
    dma: int = 50
    days: int = 10


class GetTopMoversArgs(_ToolArgs):
    date: str | None = None
    direction: str = "gainers"
    limit: int = 15


class NoArgs(_ToolArgs):
    pass


class GetNseMarketArgs(_ToolArgs):
    view: Literal["summary", "opening", "closing", "indices", "valuation", "corporate-actions"] = (
        "summary"
    )
    symbol: str | None = None
    index: str | None = None


class ComputeIndicatorArgs(_ToolArgs):
    symbol: str
    indicator: str
    interval: str = "1D"
    params: dict[str, Any] | None = None
    start: str | None = None
    end: str | None = None
    tail: int = 30
    exchange: str = "NSE"


class RunScannerArgs(_ToolArgs):
    scanner: str
    as_of: str
    window_days: int = 30


class GetSeasonalityArgs(_ToolArgs):
    symbol: str
    start_year: int | None = None
    exchange: str = "NSE"


class StockTearSheetArgs(_ToolArgs):
    symbol: str
    exchange: str = "NSE"


class ScreenTestArgs(_ToolArgs):
    name: str | None = None
    lookback_days: int = 30
    scan_time: str | None = None
    direction: str | None = None
    gap_min_pct: float | None = None
    gap_max_pct: float | None = None
    pre_ret_min_pct: float | None = None
    pre_ret_max_pct: float | None = None
    rel_vol_min: float | None = None
    rel_vol_max: float | None = None
    close_pos_min: float | None = None
    above_sma_days: int | None = None
    min_price: float | None = None
    max_price: float | None = None
    rank_by: str | None = None
    vol_lookback_days: int | None = None
    entry_time: str | None = None
    exit_time: str | None = None
    stop_loss_pct: float | None = None
    target_pct: float | None = None
    top_k_per_day: int | None = None


class ScreenSaveArgs(ScreenTestArgs):
    name: str  # type: ignore[assignment]
    lookback_days: int | None = None  # type: ignore[assignment]


class ScreenListArgs(_ToolArgs):
    pass


class ScreenDeleteArgs(_ToolArgs):
    name: str


class WindowMovesArgs(_ToolArgs):
    symbols: list[str]
    start_time: str
    end_time: str
    date: str | None = None
    exchange: str = "NSE"


class PriceLevelsArgs(_ToolArgs):
    symbol: str
    interval: str = "5m"
    date: str | None = None
    exchange: str = "NSE"


class IntradayEdgeArgs(_ToolArgs):
    symbol: str
    date: str | None = None
    exchange: str = "NSE"


class GetCorrelationArgs(_ToolArgs):
    symbols: list[str]
    days: int = 180
    method: str = "pearson"


class QueryDatalakeSqlArgs(_ToolArgs):
    sql: str
    limit: int = 100
    symbols: list[str] | None = None
    start: str | None = None
    end: str | None = None


class RunIntradayScreenerArgs(_ToolArgs):
    scan_time: str | None = None
    vol_lookback_days: int = 14
    above_sma_days: int | None = None
    gap_min_pct: float | None = None
    gap_max_pct: float | None = None
    pre_ret_min_pct: float | None = None
    pre_ret_max_pct: float | None = None
    rel_vol_min: float | None = None
    close_pos_min: float | None = None
    min_price: float = 50
    max_price: float | None = None
    direction: str = "long"
    rank_by: str = "rel_vol"
    max_picks: int = 15
    as_of_date: str = ""


class BacktestIntradayScreenerArgs(_ToolArgs):
    scan_time: str | None = None
    entry_time: str | None = None
    exit_time: str | None = None
    lookback_days: int = 30
    vol_lookback_days: int = 14
    above_sma_days: int | None = None
    gap_min_pct: float | None = None
    gap_max_pct: float | None = None
    pre_ret_min_pct: float | None = None
    pre_ret_max_pct: float | None = None
    rel_vol_min: float | None = None
    close_pos_min: float | None = None
    min_price: float = 50
    max_price: float | None = None
    direction: str = "long"
    rank_by: str = "rel_vol"
    top_k_per_day: int = 5
    stop_loss_pct: float | None = None


class ProposeOrderArgs(_ToolArgs):
    candidate_id: str


TOOL_ARG_MODELS: dict[str, type[_ToolArgs]] = {
    "backtest": BacktestArgs,
    "backtest_intraday_screener": BacktestIntradayScreenerArgs,
    "data_coverage": DataCoverageArgs,
    "get_broker_status": NoArgs,
    "get_fundamentals": GetFundamentalsArgs,
    "get_futures_contracts": GetFuturesContractsArgs,
    "get_market_breadth": GetMarketBreadthArgs,
    "get_market_depth": GetMarketDepthArgs,
    "get_market_news": GetMarketNewsArgs,
    "get_market_overview": GetMarketOverviewArgs,
    "get_nse_market": GetNseMarketArgs,
    "get_options_chain": GetOptionsChainArgs,
    "get_portfolio": GetPortfolioArgs,
    "get_quote": GetQuoteArgs,
    "get_system_health": GetSystemHealthArgs,
    "list_strategies": ListStrategiesArgs,
    "market_history": MarketHistoryArgs,
    "propose_order": ProposeOrderArgs,
    "get_top_movers": GetTopMoversArgs,
    "compute_indicator": ComputeIndicatorArgs,
    "get_correlation": GetCorrelationArgs,
    "get_seasonality": GetSeasonalityArgs,
    "stock_tear_sheet": StockTearSheetArgs,
    "intraday_edge": IntradayEdgeArgs,
    "window_moves": WindowMovesArgs,
    "screen_test": ScreenTestArgs,
    "screen_save": ScreenSaveArgs,
    "screen_list": ScreenListArgs,
    "screen_delete": ScreenDeleteArgs,
    "price_levels": PriceLevelsArgs,
    "order_blocks": PriceLevelsArgs,
    "volume_profile": PriceLevelsArgs,
    "get_trading_state": NoArgs,
    "list_indicators": NoArgs,
    "list_scanners": NoArgs,
    "run_scanner": RunScannerArgs,
    "query_datalake_sql": QueryDatalakeSqlArgs,
    "run_intraday_screener": RunIntradayScreenerArgs,
    "screen_universe_momentum": ScreenUniverseMomentumArgs,
    "search_instruments": SearchInstrumentsArgs,
}


def parse_tool_args(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Shape-check ``arguments`` against the tool's model; return only what was sent.

    Raises ``pydantic.ValidationError`` (a ``ValueError``) on an unknown or
    mistyped key, before any tool function or engine constructor runs.
    """
    return TOOL_ARG_MODELS[name].model_validate(arguments).model_dump(exclude_unset=True)


# Tool specs are the public MCP advertisement. Keep in sync with allowlist.
#: A screen's filters and trade rules, shared by screen_test and screen_save.
_SCREEN_PROPS: dict[str, dict[str, Any]] = {
    "scan_time": {
        "type": "string",
        "description": "HH:MM IST the screen looks at the session, default 09:45.",
    },
    "direction": {"type": "string", "enum": ["long"], "default": "long"},
    "gap_min_pct": {"type": "number", "description": "Open vs previous close, %, at least."},
    "gap_max_pct": {"type": "number"},
    "pre_ret_min_pct": {
        "type": "number",
        "description": "Move from the open to scan time, %, at least.",
    },
    "pre_ret_max_pct": {"type": "number"},
    "rel_vol_min": {
        "type": "number",
        "description": "Volume so far vs its average by scan time, e.g. 2 for 2x.",
    },
    "rel_vol_max": {
        "type": "number",
        "description": "Upper limit for the same ratio, e.g. 10 for at most 10x.",
    },
    "close_pos_min": {
        "type": "number",
        "description": "0-1: where price sits in the range so far (1 = at the high).",
    },
    "above_sma_days": {
        "type": "integer",
        "description": "Previous close above its N-day average.",
    },
    "min_price": {"type": "number", "default": 50},
    "max_price": {"type": "number"},
    "rank_by": {"type": "string", "enum": ["rel_vol", "gap_pct", "pre_ret"], "default": "rel_vol"},
    "vol_lookback_days": {"type": "integer", "default": 14},
    "entry_time": {"type": "string", "description": "HH:MM, after scan_time. Default 09:50."},
    "exit_time": {"type": "string", "description": "HH:MM. Default and latest 15:10."},
    "stop_loss_pct": {"type": "number", "description": "Optional stop, % below entry."},
    "target_pct": {"type": "number", "description": "Optional target, % above entry."},
    "top_k_per_day": {"type": "integer", "default": 5, "description": "Picks taken each day."},
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "backtest",
        "description": (
            "Run a deterministic backtest of a registered strategy over a "
            "datalake window. Returns metrics, equity_curve, drawdown_episodes, "
            "as_of, and source='backtest'; echoes correlation_id when provided. "
            "Costs (fees + slippage) and the cash floor are always on."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy": {"type": "string", "description": "Registered strategy id."},
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
                "interval": {"type": "string", "default": "1D"},
                "start": {"type": "string", "description": "ISO date/datetime."},
                "end": {"type": "string", "description": "ISO date/datetime."},
                "initial_capital": {"type": "number", "default": 100000},
                "params": {
                    "type": "object",
                    "description": "Strategy constructor params (e.g. fast/slow).",
                },
                "config": {
                    "type": "object",
                    "description": (
                        "Typed BacktestConfig (initial_capital, partial_fills, "
                        "max_fill_fraction, latency_bars); unknown keys are "
                        "rejected. Costs (fees + slippage) and the cash floor "
                        "are always on and cannot be configured off."
                    ),
                },
                "correlation_id": {
                    "type": "string",
                    "description": "Optional correlation id echoed in response.",
                },
            },
            "required": ["strategy", "symbol", "start", "end"],
        },
    },
    {
        "name": "list_strategies",
        "description": "List registered strategy ids.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "market_history",
        "description": (
            "Load read-only OHLCV history from the datalake for a symbol/interval window. "
            "Returns symbol, exchange, interval, start, end, source, count, total, "
            "truncated, and bars; as_of is the last bar returned and is absent when "
            "the window is empty. No broker auth side effects."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
                "interval": {"type": "string", "default": "1D"},
                "start": {"type": "string", "description": "ISO date/datetime."},
                "end": {"type": "string", "description": "ISO date/datetime."},
                "limit": {
                    "type": "integer",
                    "default": DEFAULT_HISTORY_LIMIT,
                    "minimum": 1,
                    "maximum": MAX_HISTORY_LIMIT,
                    "description": (
                        "Maximum bars to return. When the window holds more, "
                        "the response sets truncated=true and total>count."
                    ),
                },
                "correlation_id": {
                    "type": "string",
                    "description": "Optional correlation id echoed in response.",
                },
            },
            "required": ["symbol", "start", "end"],
        },
    },
    {
        "name": "data_coverage",
        "description": (
            "Where the datalake's coverage for a symbol begins and ends, read "
            "from the store rather than from a window. Returns symbol, "
            "exchange, first, last, sessions and source='datalake'; first and "
            "last are null and sessions 0 when the symbol has no stored bars "
            "at all. Omit symbol to count the symbols in the store. Call this "
            "before reporting that a symbol or a window has no data."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "description": "Trading symbol; omit to count stored symbols.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
        },
    },
    # -- the ported Node tools (W4D T2) --------------------------------------
    {
        "name": "search_instruments",
        "description": (
            "Search the broker instrument masters by symbol or name. Returns the "
            "matching instruments with their canonical id, asset class and lot "
            "size. Exact symbol matches sort first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Symbol or name fragment."},
                "asset_class": {
                    "type": "string",
                    "description": "Optional filter, e.g. equity, index, option.",
                },
                "limit": {
                    "type": "integer",
                    "default": DEFAULT_SEARCH_LIMIT,
                    "minimum": 1,
                    "maximum": MAX_SEARCH_LIMIT,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_quote",
        "description": (
            "Live last-traded price and quote fields for one instrument, from the "
            "same QuoteService the REST route uses. Returns the quote payload and "
            "the broker or source that answered."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
                "broker": {
                    "type": "string",
                    "description": "Optional broker to pin; default is the routed one.",
                },
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "get_market_depth",
        "description": (
            "Order book market depth (bid/ask levels) for one instrument, via "
            "the wired DepthService. Returns up to `levels` "
            "levels (1-30) and the broker or source that answered."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
                "levels": {"type": "integer", "default": 5, "minimum": 1, "maximum": 30},
                "broker": {
                    "type": "string",
                    "description": "Optional broker to pin; default is the routed one.",
                },
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "get_broker_status",
        "description": (
            "Connected brokers, per-broker capabilities, health, rate-limit budgets, "
            "configured primaries, and feed status from the running app."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_fundamentals",
        "description": (
            "Stored reference fundamentals for one or more instruments, filled from "
            "the configured providers when the store is cold. Returns one payload "
            "per requested instrument, in request order."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Canonical ids or trading symbols, e.g. NSE:TCS.",
                },
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional field subset; all fields when omitted.",
                },
                "source": {"type": "string", "description": "Optional provider name."},
                "refresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "Re-read from the providers instead of the store.",
                },
            },
            "required": ["symbols"],
        },
    },
    {
        "name": "get_options_chain",
        "description": (
            "Option chain for one underlying, nearest expiry unless one is named. "
            "Returns strikes, sides and the chain metadata the REST chain route "
            "returns. Greeks are present only when the chain service enriches them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "underlying": {"type": "string"},
                "expiry": {"type": "string", "description": "ISO expiry date."},
                "exchange": {"type": "string", "default": "NSE"},
                "live": {
                    "type": "boolean",
                    "default": False,
                    "description": "Quote every leg instead of the cached chain.",
                },
            },
            "required": ["underlying"],
        },
    },
    {
        "name": "get_futures_contracts",
        "description": (
            "Futures contracts for one underlying, front month first, with expiry, "
            "lot size and tick size."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "underlying": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["underlying"],
        },
    },
    {
        "name": "get_market_overview",
        "description": (
            "Market overview tiles for Indian or global benchmarks and sectors, over "
            "the chosen range, computed from datalake series by the application "
            "service. Returns the same payload as the overview route."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "range": {
                    "type": "string",
                    "default": "3M",
                    "description": "1W, 1M, 3M, 6M or 1Y.",
                },
                "market": {
                    "type": "string",
                    "default": "IN",
                    "description": "IN for Indian benchmarks, GLOBAL otherwise.",
                },
            },
        },
    },
    {
        "name": "get_nse_market",
        "description": (
            "NSE's own market figures, straight from the exchange. summary: index "
            "levels, sectors, stocks up and down, new 52-week highs and lows, most "
            "active stocks. opening: the opening gap and USD/INR futures. closing: the "
            "session's result. indices: live index levels. valuation: an index's P/E, "
            "P/B and dividend yield with their range. corporate-actions: one stock's "
            "dividends, splits and bonuses with ex-dates (needs symbol). For "
            "information only, never as a reason to trade."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {
                    "type": "string",
                    "enum": [
                        "summary",
                        "opening",
                        "closing",
                        "indices",
                        "valuation",
                        "corporate-actions",
                    ],
                    "default": "summary",
                },
                "symbol": {
                    "type": "string",
                    "description": "NSE symbol, for corporate-actions.",
                },
                "index": {
                    "type": "string",
                    "description": "NSE index name for valuation, e.g. Nifty Bank.",
                },
            },
        },
    },
    {
        "name": "get_market_news",
        "description": (
            "Recent news articles for one or more instruments, newest first, "
            "deduplicated by link. Returns the items and the broker that answered."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Canonical ids or trading symbols.",
                },
                "page_size": {"type": "integer"},
                "broker": {"type": "string", "description": "Optional broker to pin."},
            },
            "required": ["symbols"],
        },
    },
    {
        "name": "get_portfolio",
        "description": (
            "Holdings, positions and funds from the brokers the app is configured "
            "with, priced from quotes. Returns the same payload as the portfolio "
            "route."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "broker": {"type": "string", "description": "Optional broker name."},
            },
        },
    },
    {
        "name": "get_system_health",
        "description": (
            "Readiness of the running app: session state, feed state and whether the "
            "feed is ready. Answers 'ok' with no session bound."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "screen_universe_momentum",
        "description": (
            "Rank the stored universe by momentum over a lookback window. Returns the "
            "ranking rows, the lake date they were measured on and whether the lake "
            "has a gap."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "lookback_days": {"type": "integer", "default": 63},
                "direction": {
                    "type": "string",
                    "default": "strong",
                    "description": "strong or weak.",
                },
                "limit": {"type": "integer", "default": 15},
                "min_price": {"type": "number", "default": 20},
                "only_above_sma50": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "get_market_breadth",
        "description": (
            "Breadth of the stored universe against a moving average: how many "
            "symbols are above it, and the advance/decline split."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dma": {"type": "integer", "default": 50, "description": "Moving-average days."},
                "days": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "get_top_movers",
        "description": (
            "Top gainers or losers of the stored Nifty 500 universe for one trading "
            "day: close-to-close % change against the previous stored session. Use "
            "this for any 'top gainers/losers on <day>' question. Returns the day "
            "used, the previous day, how many symbols had both days "
            "(symbols_compared) and the day's last stored bar — say so when the "
            "coverage is partial or the lake does not reach the day asked for."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "Trading day YYYY-MM-DD (IST). Omit for the latest stored day.",
                },
                "direction": {
                    "type": "string",
                    "default": "gainers",
                    "description": "gainers or losers.",
                },
                "limit": {"type": "integer", "default": 15, "maximum": 50},
            },
        },
    },
    {
        "name": "list_indicators",
        "description": (
            "The technical indicators the analytics registry can compute, with each "
            "one's parameter names and defaults. Call this before compute_indicator "
            "when you are not sure of an id or a parameter name."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "compute_indicator",
        "description": (
            "Compute one registered indicator (rsi, sma, ema, macd, supertrend, "
            "bollinger, atr, vwap ...) over stored bars for a symbol, with the same "
            "engine the charts use. Returns the last `tail` points (time in IST plus "
            "one value per plot) and how many points were computed. With `start`, it "
            "warms up on earlier history and returns every point from `start` on (up "
            "to 400), so pass the same start/end as the bars you chart. Use this instead "
            "of deriving an indicator in SQL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "indicator": {"type": "string", "description": "Indicator id, e.g. rsi."},
                "interval": {
                    "type": "string",
                    "default": "1D",
                    "description": "Bar interval: 1m, 5m, 15m, 1h, 1D ...",
                },
                "params": {
                    "type": "object",
                    "description": "Indicator parameters, e.g. {\"length\": 14}. "
                    "Omitted ones take the registry default.",
                },
                "start": {"type": "string", "description": "YYYY-MM-DD (IST). Optional."},
                "end": {"type": "string", "description": "YYYY-MM-DD (IST). Optional."},
                "tail": {"type": "integer", "default": 30, "maximum": 200},
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol", "indicator"],
        },
    },
    {
        "name": "list_scanners",
        "description": "The registered universe scanners run_scanner can run.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "run_scanner",
        "description": (
            "Run one registered scanner across its universe on stored bars as of a "
            "decision instant. Returns the matches and a coverage object saying how "
            "much of the universe was actually readable: quote the coverage when "
            "results are empty or it is partial."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scanner": {"type": "string", "description": "Id from list_scanners."},
                "as_of": {
                    "type": "string",
                    "description": "Decision instant in IST, e.g. 2026-12-11T15:30:00. "
                    "Must be a time the datalake has bars for.",
                },
                "window_days": {"type": "integer", "default": 30, "minimum": 5, "maximum": 120},
            },
            "required": ["scanner", "as_of"],
        },
    },
    {
        "name": "get_seasonality",
        "description": (
            "Monthly seasonality table for one symbol from stored daily bars: the "
            "return of each calendar month by year, with averages."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "start_year": {"type": "integer", "description": "First year. Optional."},
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "stock_tear_sheet",
        "description": (
            "One-page summary of one stock from stored daily bars, in a single call: "
            "last price and change, returns over 1D/1W/1M/3M/6M/1Y/YTD against NIFTY, "
            "52-week range position, price against its 20/50/200-day averages, "
            "volatility, ATR, worst drawdown and beta over a year, volume against its "
            "20-day average, monthly seasonality and a one-year daily chart. Use this "
            "for 'tear sheet', 'overview', 'summary', 'how is X doing' or 'analyse X'; "
            "do not also load bars or indicators for the same figures."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "price_levels",
        "description": (
            "Support and resistance for one stock in a single call: the prices where it "
            "turned (swing highs and lows of the stored bars, nearby turns merged, with how "
            "many times each was touched), split into resistance above and support below "
            "the last close, plus the previous session's high, low and close. Returns the "
            "bars too, so the chart is drawn with the levels on it: do not also call "
            "market_history. Use this whenever support, resistance or key levels are asked "
            "for, including 'add support and resistance' on a chart already shown."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "interval": {
                    "type": "string",
                    "enum": ["5m", "15m", "1h", "4h", "1D"],
                    "default": "5m",
                    "description": "5m or 15m: one session. 1h, 4h or 1D: the last 120 bars.",
                },
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD. Optional: the last stored session.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "order_blocks",
        "description": (
            "Order blocks for one stock in a single call: the last opposite candle before "
            "price closed beyond a prior swing high (bullish zone) or swing low (bearish "
            "zone), as price zones with when each formed, the level it broke and whether "
            "price has come back to test it. Zones price closed through are left out. "
            "Returns the bars too, so the chart is drawn with the zones on it: do not also "
            "call market_history, and do not answer an order-block question with "
            "price_levels."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "interval": {
                    "type": "string",
                    "enum": ["5m", "15m", "1h", "4h", "1D"],
                    "default": "5m",
                    "description": "5m or 15m: one session. 1h, 4h or 1D: the last 120 bars.",
                },
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD. Optional: the last stored session.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "volume_profile",
        "description": (
            "Volume at price for one stock in a single call: point of control (the heaviest "
            "price), value area high and low (70% of volume), and the heaviest price rows "
            "with their share. Returns the bars too, so the chart is drawn with the profile "
            "on it: do not write SQL or load bars for a volume profile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "interval": {
                    "type": "string",
                    "enum": ["5m", "15m", "1h", "4h", "1D"],
                    "default": "5m",
                    "description": "5m or 15m: one session. 1h, 4h or 1D: the last 120 bars.",
                },
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD. Optional: the last stored session.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
            "additionalProperties": False,
        },
    },
    {
        "name": "screen_test",
        "description": (
            "Build and test an intraday stock screen in ONE call: the stocks it picks in the "
            "latest session, and how its picks did over the last sessions when bought at "
            "entry_time and sold at exit_time (or the stop or target): win rate, average "
            "move, profit factor, equity curve, every trade with the best and worst point it "
            "reached. Use it whenever the user describes, adjusts or reruns a screen or "
            "screener ('gap up over 1% with 2x volume by 09:45', 'make it 3x', 'add a 1% "
            "stop'). To adjust, call it again with every filter of the screen so far plus the "
            "change. name runs a saved screen; filters given with it override the saved ones. "
            "Long only. The page draws the whole result; do not list the trades."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "A saved screen to run."},
                "lookback_days": {
                    "type": "integer",
                    "default": 30,
                    "description": "Sessions tested, 5-180.",
                },
                **_SCREEN_PROPS,
            },
            "required": [],
        },
    },
    {
        "name": "screen_save",
        "description": (
            "Save a screen under a name so it can be run again later with screen_test(name). "
            "Pass every filter and trade rule of the screen exactly as last tested. Saving "
            "under an existing name replaces it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "1-40 characters: letters, digits, space, - or _.",
                },
                **_SCREEN_PROPS,
            },
            "required": ["name"],
        },
    },
    {
        "name": "screen_list",
        "description": "The saved screens with their filters.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "screen_delete",
        "description": "Delete one saved screen by name. Only when the user asks.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "window_moves",
        "description": (
            "How far each of up to 30 stocks moved between two times of one session, in a "
            "single call from stored 1-minute bars: price at the start time, price at the "
            "end time, % change, high, low and volume in between, ranked by % change. A "
            "price at a time is the close of the last bar at or before it. Use this for "
            "'how much did they move from 09:45 to 15:15' or 'what happened after the scan'; "
            "do not load bars or write SQL for it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}},
                "start_time": {"type": "string", "description": "HH:MM, IST."},
                "end_time": {"type": "string", "description": "HH:MM, IST."},
                "date": {
                    "type": "string",
                    "description": "Session date, YYYY-MM-DD. Optional: the last stored session.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbols", "start_time", "end_time"],
        },
    },
    {
        "name": "intraday_edge",
        "description": (
            "One stock's intraday session in a single call, measured the way the desk "
            "measures a candidate, from stored 5-minute bars: gap and day change, session "
            "VWAP with its status (above, below, choppy), the 15-minute opening range with "
            "its direction and whether the breakout had volume, volume pace against the "
            "session before, change against NIFTY and beta, 15-minute and daily ATR, "
            "whether the three signals lean the same way, and the session's bars with "
            "VWAP. Use this for 'intraday edge', 'intraday setup', 'is X above VWAP', "
            "'opening range of X' or 'how is X trading today'; do not also load bars or "
            "indicators for the same figures. It reads no live quote, order book or news."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "date": {
                    "type": "string",
                    "description": "Session date, YYYY-MM-DD. Optional: the last stored session.",
                },
                "exchange": {"type": "string", "default": "NSE"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "get_correlation",
        "description": (
            "Correlation matrix of daily returns between 2 or more stored symbols "
            "over the last `days` sessions, with the coverage each symbol had."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbols": {"type": "array", "items": {"type": "string"}, "minItems": 2},
                "days": {"type": "integer", "default": 180, "minimum": 30, "maximum": 730},
                "method": {
                    "type": "string",
                    "default": "pearson",
                    "description": "pearson or spearman.",
                },
            },
            "required": ["symbols"],
        },
    },
    {
        "name": "get_trading_state",
        "description": (
            "Whether orders are allowed right now and why not: the kill switch, the "
            "live-order arming state and the trading-day state. Read-only."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "query_datalake_sql",
        "description": (
            "Run one read-only SQL statement against the datalake views through the "
            "guarded DuckDB service. The guard parses the statement and rejects "
            "writes, PRAGMA/SET, file functions and multi-statement input. Only two "
            "views exist: ohlcv (09:15-15:30 session bars) and ohlcv_raw (all bars). "
            "Columns: symbol, exchange, kind, timeframe, timestamp (tz-naive IST), "
            "open, high, low, close, volume — 1-minute NSE equity bars of the Nifty "
            "500 universe, plus the partition columns year and month (integers). "
            "Daily close = last bar of the day (cast timestamp to DATE). ALWAYS pass "
            "`symbols` and/or `start`/`end`: the views then hold only those "
            "partitions and the statement takes about a second. Without them it "
            "reads ~230 million rows and is cut off at 60 seconds."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "One SELECT statement."},
                "limit": {"type": "integer", "default": 100, "maximum": 500},
                "symbols": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Symbols the statement reads, e.g. [\"RELIANCE\"]. "
                    "Rows of other symbols are not visible to it.",
                },
                "start": {
                    "type": "string",
                    "description": "First day the statement reads, YYYY-MM-DD (IST). "
                    "Whole months from this one on are visible.",
                },
                "end": {
                    "type": "string",
                    "description": "Last day the statement reads. Defaults to today.",
                },
            },
            "required": ["sql"],
        },
    },
    {
        "name": "run_intraday_screener",
        "description": (
            "Run the intraday screener over the stored universe at a scan time: gap, "
            "relative volume, pre-market move and close position filters, ranked by "
            "the chosen field. Returns the picks with their evidence."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_time": {"type": "string", "default": "09:45", "description": "HH:MM IST."},
                "vol_lookback_days": {"type": "integer", "default": 14},
                "above_sma_days": {"type": "integer"},
                "gap_min_pct": {"type": "number"},
                "gap_max_pct": {"type": "number"},
                "pre_ret_min_pct": {"type": "number"},
                "pre_ret_max_pct": {"type": "number"},
                "rel_vol_min": {"type": "number"},
                "close_pos_min": {"type": "number"},
                "min_price": {"type": "number", "default": 50},
                "max_price": {"type": "number"},
                "direction": {"type": "string", "default": "long"},
                "rank_by": {"type": "string", "default": "rel_vol"},
                "max_picks": {"type": "integer", "default": 15},
                "as_of_date": {"type": "string"},
            },
        },
    },
    {
        "name": "backtest_intraday_screener",
        "description": (
            "Backtest the intraday screener: scan each stored session, enter after "
            "the scan bar and exit at the exit time. Entry time must be later than "
            "the scan time or the run is refused as look-ahead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_time": {"type": "string", "default": "09:45"},
                "entry_time": {"type": "string", "default": "09:50"},
                "exit_time": {"type": "string", "default": "15:15"},
                "lookback_days": {"type": "integer", "default": 30},
                "vol_lookback_days": {"type": "integer", "default": 14},
                "above_sma_days": {"type": "integer"},
                "gap_min_pct": {"type": "number"},
                "gap_max_pct": {"type": "number"},
                "pre_ret_min_pct": {"type": "number"},
                "pre_ret_max_pct": {"type": "number"},
                "rel_vol_min": {"type": "number"},
                "close_pos_min": {"type": "number"},
                "min_price": {"type": "number", "default": 50},
                "max_price": {"type": "number"},
                "direction": {"type": "string", "default": "long"},
                "rank_by": {"type": "string", "default": "rel_vol"},
                "top_k_per_day": {"type": "integer", "default": 5},
                "stop_loss_pct": {"type": "number"},
            },
        },
    },
    {
        "name": "propose_order",
        "description": (
            "Ask the desk to create an order proposal for a candidate id. The "
            "proposal expires in five minutes and a person confirms it in the desk "
            "pane; no tool here confirms, modifies or cancels an order."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidate_id": {"type": "string"},
            },
            "required": ["candidate_id"],
        },
    },
]


def tool_specs() -> list[dict[str, Any]]:
    """Return allowlisted MCP tool specs (defensive copy)."""
    return [dict(spec) for spec in TOOL_SPECS]
