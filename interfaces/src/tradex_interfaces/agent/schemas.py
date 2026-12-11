"""Pure normalization/validation helpers and the read-only MCP allowlist.

This module is the single source of truth for which tools the agent server
exposes and what arguments they accept. It contains no I/O and no broker/LLM
imports so it can be used by both the server dispatch and the tool layer.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, StrictInt
from tradex_domain.enums import ExchangeId
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME

from tradex_interfaces.contracts import BacktestConfig

# Read-only tool allowlist. ``tools/list`` and dispatch both source from here.
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "backtest",
    "data_coverage",
    "list_strategies",
    "market_history",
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
        from tradex_interfaces.contracts import BacktestConfig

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


TOOL_ARG_MODELS: dict[str, type[_ToolArgs]] = {
    "backtest": BacktestArgs,
    "data_coverage": DataCoverageArgs,
    "list_strategies": ListStrategiesArgs,
    "market_history": MarketHistoryArgs,
}


def parse_tool_args(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Shape-check ``arguments`` against the tool's model; return only what was sent.

    Raises ``pydantic.ValidationError`` (a ``ValueError``) on an unknown or
    mistyped key, before any tool function or engine constructor runs.
    """
    return TOOL_ARG_MODELS[name].model_validate(arguments).model_dump(exclude_unset=True)


# Tool specs are the public MCP advertisement. Keep in sync with allowlist.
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
]


def tool_specs() -> list[dict[str, Any]]:
    """Return allowlisted MCP tool specs (defensive copy)."""
    return [dict(spec) for spec in TOOL_SPECS]
