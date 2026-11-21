"""Pure, JSON-safe research tools over the deterministic core.

These are the functions an MCP/agent layer calls. They take domain objects (or
JSON-friendly primitives) and return JSON-safe dicts; they never import an LLM or
a broker. The deterministic core (``BacktestEngine``) stays the single source of
truth — these tools only serialize and adapt.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tradex_market_data.window_loader import MarketWindowLoader
from tradex_replay.backtest import BacktestEngine

from tradex_interfaces.agent.schemas import TOOL_SPECS as TOOL_SPECS
from tradex_interfaces.agent.schemas import validate_backtest_args, validate_market_history_args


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
) -> dict[str, Any]:
    """Serialize a ``BacktestResult`` to a JSON-safe dict (metrics + episodes)."""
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
            "num_rejected": result.num_rejected,
            "num_unfilled": result.num_unfilled,
            "total_fees": result.total_fees,
        },
        "equity_curve": list(result.equity_curve),
        "drawdown_episodes": [dict(ep) for ep in result.drawdown_episodes],
    }
    if correlation_id is not None:
        out["correlation_id"] = str(correlation_id)
    if as_of is not None:
        out["as_of"] = as_of
    if source is not None:
        out["source"] = source
    return out


def run_backtest(
    strategy: Any,
    candles: list[Any],
    *,
    config: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Run ``BacktestEngine`` over ``(strategy, candles)`` and serialize the result.

    ``config`` is passed straight to ``BacktestEngine.__init__`` (e.g.
    ``initial_capital``, ``slippage_model``, ``partial_fills``). This is the
    single core tool every higher-level surface (HTTP, MCP, agent) reuses.
    """
    engine = BacktestEngine(**dict(config or {}))
    result = engine.run(strategy, list(candles))
    as_of = None
    if candles:
        ts = candles[-1].timestamp
        as_of = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
    return result_to_dict(
        result, correlation_id=correlation_id, as_of=as_of, source="backtest"
    )


def _load_candles(instrument: Any, timeframe: Any, start: datetime, end: datetime) -> list[Any]:
    from tradex_market_data.window_loader import MarketWindowLoader

    return list(MarketWindowLoader().load(instrument, timeframe, start, end).candles)


def backtest(
    *,
    strategy: str,
    symbol: str,
    exchange: str = "NSE",
    interval: str = "1D",
    start: str,
    end: str,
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
    from datetime import datetime as _dt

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
    start = str(args["start"])
    end = str(args["end"])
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

    start_dt = _dt.fromisoformat(str(start).replace("Z", "+00:00"))
    end_dt = _dt.fromisoformat(str(end).replace("Z", "+00:00"))
    candles = _load_candles(instrument, timeframe, start_dt, end_dt)
    if not candles:
        raise FileNotFoundError(f"no datalake bars for {exchange}:{symbol} {interval} in window")

    merged = dict(config or {})
    merged.setdefault("initial_capital", initial_capital)
    return run_backtest(
        strategy_obj, candles, config=merged, correlation_id=correlation_id
    )


def list_strategies() -> list[str]:
    """MCP tool: list registered strategy-definition ids."""
    from tradex_strategy.extensions import all_definitions

    return sorted({d.spec.id for d in all_definitions})


def market_history(
    *,
    symbol: str,
    exchange: str = "NSE",
    interval: str = "1D",
    start: str,
    end: str,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """MCP tool: read-only OHLCV history from the datalake.

    Returns JSON-safe window metadata and bars. No broker auth side effects.
    """
    from datetime import datetime as _dt

    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME

    raw_args: dict[str, Any] = {
        "symbol": symbol,
        "exchange": exchange,
        "interval": interval,
        "start": start,
        "end": end,
    }
    if correlation_id is not None:
        raw_args["correlation_id"] = correlation_id
    args = validate_market_history_args(raw_args)
    symbol = str(args["symbol"])
    exchange = str(args["exchange"])
    interval = str(args["interval"])
    start = str(args["start"])
    end = str(args["end"])
    correlation_id = args.get("correlation_id")

    tf_raw = INTERVAL_TO_TIMEFRAME.get(interval, interval)
    timeframe = Timeframe(tf_raw)
    instrument = Equity.of(exchange, symbol)
    start_dt = _dt.fromisoformat(start.replace("Z", "+00:00"))
    end_dt = _dt.fromisoformat(end.replace("Z", "+00:00"))

    window = MarketWindowLoader().load(
        instrument, timeframe, start_dt, end_dt, allow_broker=False
    )
    bars = bars_to_records(list(window.candles))
    as_of = bars[-1]["timestamp"] if bars else end
    out: dict[str, Any] = {
        "symbol": symbol,
        "exchange": exchange,
        "interval": interval,
        "start": start,
        "end": end,
        "source": window.source.value,
        "as_of": as_of,
        "count": len(bars),
        "bars": bars,
    }
    if correlation_id is not None:
        out["correlation_id"] = str(correlation_id)
    return out
