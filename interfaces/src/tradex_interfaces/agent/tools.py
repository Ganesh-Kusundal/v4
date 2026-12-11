"""Pure, JSON-safe research tools over the deterministic core.

These are the functions an MCP/agent layer calls. They take domain objects (or
JSON-friendly primitives) and return JSON-safe dicts; they never import an LLM or
a broker. The deterministic core (``BacktestEngine``) stays the single source of
truth — these tools only serialize and adapt.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tradex_analytics import ValidationReportError, round_trips_from_fills
from tradex_market_data.window_loader import MarketWindowLoader

from tradex_interfaces.agent.schemas import (
    DEFAULT_HISTORY_LIMIT,
    validate_backtest_args,
    validate_data_coverage_args,
    validate_market_history_args,
)
from tradex_interfaces.agent.schemas import TOOL_SPECS as TOOL_SPECS


def _as_datetime(value: str | datetime) -> datetime:
    """Accept what the validators now hand back, and still accept raw ISO text."""
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _pair_round_trips(
    fills: list[Any], candles: list[Any]
) -> tuple[int | None, list[dict[str, Any]]]:
    """Count closed round trips beside the fill count.

    ``num_trades`` counts fills; a scale-in closed by one order is one round
    trip and three fills. Returning ``None`` rather than a number when the
    pairing is ambiguous (a multi-symbol run without instruments on the
    records) keeps the tool from inventing a trade count.
    """
    try:
        trips = round_trips_from_fills(fills, bars=candles)
    except ValidationReportError:
        return None, []
    return len(trips), [trip.to_dict() for trip in trips]


def bars_to_records(candles: list[Any]) -> list[dict[str, Any]]:
    """Serialize candles to JSON-safe records (ISO timestamp, float OHLCV)."""
    records: list[dict[str, Any]] = []
    for candle in candles:
        ts = candle.timestamp
        records.append(
            {
                "timestamp": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                "open": float(candle.ohlc.open.value),
                "high": float(candle.ohlc.high.value),
                "low": float(candle.ohlc.low.value),
                "close": float(candle.ohlc.close.value),
                "volume": float(candle.volume.value),
            }
        )
    return records


def result_to_dict(
    result: Any,
    *,
    correlation_id: str | None = None,
    as_of: str | None = None,
    source: str | None = None,
    num_round_trips: int | None = None,
    trades: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize a ``BacktestResult`` to a JSON-safe dict (metrics + episodes).

    ``num_trades`` is a **fill** count. ``num_round_trips`` is the number of
    closed positions, and it is the number a person means by "trades"; both
    are published so no consumer has to guess which one it is reading.
    """
    out: dict[str, Any] = {
        "metrics": {
            "total_return": result.total_return,
            "sharpe": result.sharpe,
            "max_drawdown": result.max_drawdown,
            "sortino": result.sortino,
            "calmar": result.calmar,
            "volatility": result.volatility,
            "win_rate": result.win_rate,
            "profit_factor": result.profit_factor,
            "expectancy": result.expectancy,
            "exposure": result.exposure,
            "ulcer_index": result.ulcer_index,
            "pain_index": result.pain_index,
            "num_trades": result.num_trades,
            "num_round_trips": num_round_trips,
            "num_rejected": result.num_rejected,
            "num_unfilled": result.num_unfilled,
            "total_fees": result.total_fees,
        },
        "equity_curve": list(result.equity_curve),
        "drawdown_episodes": [dict(ep) for ep in result.drawdown_episodes],
        "trades": list(trades or []),
    }
    if correlation_id is not None:
        out["correlation_id"] = str(correlation_id)
    if as_of is not None:
        out["as_of"] = as_of
    if source is not None:
        out["source"] = source
    return out


#: Slippage the shared backtest entry assumes, in basis points of fill
#: price (mirrors the chart route's ``_BACKTEST_SLIPPAGE_BPS``; same knob as
#: the canonical script's ``--slippage-bps``).
_BACKTEST_SLIPPAGE_BPS = "5"


def build_backtest_engine(config: Any = None) -> Any:
    """Build the one ``BacktestEngine`` every backtest entry runs on (W1E T4).

    Costs and risk are always on (AC-2): a ``FeeCalculator``, a
    ``RiskManager`` failing closed on an unknown cash balance (which is what
    arms the cash ledger floor), and the 5 bps slippage model. ``config`` is
    a :class:`~tradex_interfaces.contracts.BacktestConfig` (or a plain dict
    coerced through it — unknown keys are rejected, never ignored).
    """
    from decimal import Decimal

    from tradex_execution.fees import FeeCalculator
    from tradex_execution.risk import RiskManager
    from tradex_execution.slippage import PercentageSlippageModel

    # Resolved here, not at module import: the class is looked up on its
    # module at build time so tests can substitute it there.
    from tradex_replay.backtest import BacktestEngine

    from tradex_interfaces.contracts import BacktestConfig

    cfg = (
        config
        if isinstance(config, BacktestConfig)
        else BacktestConfig(**dict(config or {}))
    )
    # Research surface keeps shorts on: RiskManager's own default is now False (W2D).
    risk = RiskManager(allow_short=True)
    risk.fail_closed_cash = True
    return BacktestEngine(
        fee_calculator=FeeCalculator(),
        risk_manager=risk,
        slippage_model=PercentageSlippageModel(
            Decimal(_BACKTEST_SLIPPAGE_BPS) / Decimal("10000")
        ),
        **cfg.model_dump(exclude_none=True),
    )


def run_backtest(
    strategy: Any,
    candles: list[Any],
    *,
    config: Any = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Run ``BacktestEngine`` over ``(strategy, candles)`` and serialize the result.

    ``config`` is a ``BacktestConfig`` (or dict coerced through it); unknown
    keys are rejected. This is the single core tool every higher-level
    surface (HTTP, MCP, agent) reuses, reached through
    :func:`build_backtest_engine` so costs and risk are on by default.
    """
    engine = build_backtest_engine(config)
    result = engine.run(strategy, list(candles))
    as_of = None
    if candles:
        ts = candles[-1].timestamp
        as_of = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
    num_round_trips, trades = _pair_round_trips(result.fills, candles)
    return result_to_dict(
        result,
        correlation_id=correlation_id,
        as_of=as_of,
        source="backtest",
        num_round_trips=num_round_trips,
        trades=trades,
    )


def _load_candles(instrument: Any, timeframe: Any, start: datetime, end: datetime) -> list[Any]:
    return list(MarketWindowLoader().load(instrument, timeframe, start, end).candles)


def backtest(
    *,
    strategy: str,
    symbol: str,
    exchange: str = "NSE",
    interval: str = "1D",
    start: str | datetime,
    end: str | datetime,
    params: dict[str, Any] | None = None,
    initial_capital: float = 100000,
    config: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """MCP tool: backtest a registered strategy over a datalake window.

    Resolves the instrument, timeframe, candles and a *per-instrument* strategy
    instance (from the strategy definition, not a pre-bound instance), then runs
    the same deterministic core as ``run_backtest``. Raises ``ValueError`` for an
    unknown strategy or interval, and ``FileNotFoundError`` when the lake has no
    data.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME
    from tradex_strategy.extensions import all_definitions

    raw_args: dict[str, Any] = {
        "strategy": strategy,
        "symbol": symbol,
        "exchange": exchange,
        "interval": interval,
        "start": start,
        "end": end,
        "initial_capital": initial_capital,
    }
    if params is not None:
        raw_args["params"] = params
    if config is not None:
        raw_args["config"] = config
    if correlation_id is not None:
        raw_args["correlation_id"] = correlation_id
    args = validate_backtest_args(raw_args)

    strategy = str(args["strategy"])
    symbol = str(args["symbol"])
    exchange = str(args["exchange"])
    interval = str(args["interval"])
    params = args.get("params")
    initial_capital = float(args.get("initial_capital", initial_capital))
    config = args.get("config")
    correlation_id = args.get("correlation_id")

    tf_raw = INTERVAL_TO_TIMEFRAME.get(interval, interval)
    timeframe = Timeframe(tf_raw)
    instrument = Equity.of(exchange, symbol)

    definition = next((d for d in all_definitions if d.spec.id == strategy), None)
    if definition is None:
        raise ValueError(f"unknown strategy: {strategy!r}")
    strategy_obj = definition.instantiate(instrument, **(params or {}))

    start_dt = _as_datetime(args["start"])
    end_dt = _as_datetime(args["end"])
    candles = _load_candles(instrument, timeframe, start_dt, end_dt)
    if not candles:
        raise FileNotFoundError(f"no datalake bars for {exchange}:{symbol} {interval} in window")

    merged = dict(config or {})
    merged.setdefault("initial_capital", initial_capital)
    return run_backtest(strategy_obj, candles, config=merged, correlation_id=correlation_id)


def list_strategies() -> list[str]:
    """MCP tool: list registered strategy-definition ids."""
    from tradex_strategy.extensions import all_definitions

    return sorted({d.spec.id for d in all_definitions})


def market_history(
    *,
    symbol: str,
    exchange: str = "NSE",
    interval: str = "1D",
    start: str | datetime,
    end: str | datetime,
    limit: int = DEFAULT_HISTORY_LIMIT,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """MCP tool: read-only OHLCV history from the datalake.

    Returns JSON-safe window metadata and bars. No broker auth side effects.
    A window larger than ``limit`` is truncated explicitly: ``count`` is what
    came back, ``total`` is what the window held, ``truncated`` says so.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME

    raw_args: dict[str, Any] = {
        "symbol": symbol,
        "exchange": exchange,
        "interval": interval,
        "start": start,
        "end": end,
        "limit": limit,
    }
    if correlation_id is not None:
        raw_args["correlation_id"] = correlation_id
    args = validate_market_history_args(raw_args)
    symbol = str(args["symbol"])
    exchange = str(args["exchange"])
    interval = str(args["interval"])
    limit = int(args["limit"])
    correlation_id = args.get("correlation_id")

    tf_raw = INTERVAL_TO_TIMEFRAME.get(interval, interval)
    timeframe = Timeframe(tf_raw)
    instrument = Equity.of(exchange, symbol)
    start_dt = _as_datetime(args["start"])
    end_dt = _as_datetime(args["end"])

    window = MarketWindowLoader().load(instrument, timeframe, start_dt, end_dt, allow_broker=False)
    every_bar = bars_to_records(list(window.candles))
    bars = every_bar[:limit]
    out: dict[str, Any] = {
        "symbol": symbol,
        "exchange": exchange,
        "interval": interval,
        "start": start_dt.isoformat(),
        "end": end_dt.isoformat(),
        "source": window.source.value,
        "count": len(bars),
        "total": len(every_bar),
        "truncated": len(every_bar) > len(bars),
        "bars": bars,
    }
    if bars:
        # The last bar actually returned — never a window edge the tool did
        # not read, which is what made an empty window look current.
        out["as_of"] = bars[-1]["timestamp"]
    if correlation_id is not None:
        out["correlation_id"] = str(correlation_id)
    return out


def data_coverage(*, symbol: str | None = None, exchange: str = "NSE") -> dict[str, Any]:
    """MCP tool: where the datalake's coverage for a symbol begins and ends.

    This answers the question ``market_history`` cannot: an empty window is a
    statement about the dates asked for, because the lake ends at its last
    backfill. Reading the store instead of a window means the answer names the
    real first and last stored bar — and a symbol with **no** stored bars at
    all (usually a symbol resolving to the wrong security) is distinguishable
    from a window the lake has not reached yet.

    ``sessions`` counts the distinct trading days actually present, not the
    calendar span between ``first`` and ``last``: a broken two-year range and a
    complete one look identical otherwise, and the difference is the whole
    point of asking.
    """
    from tradex_market_data.parquet_storage import ParquetStorage
    from tradex_market_data.paths import datalake_root

    raw: dict[str, Any] = {"exchange": exchange}
    if symbol is not None:
        raw["symbol"] = symbol
    args = validate_data_coverage_args(raw)

    store = ParquetStorage(datalake_root())
    out: dict[str, Any] = {
        "symbol": args.get("symbol"),
        "exchange": str(args["exchange"]),
        "first": None,
        "last": None,
        "sessions": 0,
        "source": "datalake",
    }
    if "symbol" not in args:
        out["symbols"] = len(store.symbols())
        return out

    frame = store.read(symbols=[args["symbol"]])
    if frame.empty:
        return out
    stamps = frame["timestamp"]
    out["first"] = stamps.min().isoformat()
    out["last"] = stamps.max().isoformat()
    out["sessions"] = int(stamps.dt.normalize().nunique())
    return out
