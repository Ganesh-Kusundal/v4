"""Pure, JSON-safe research tools over the deterministic core.

These are the functions an MCP/agent layer calls. They take domain objects (or
JSON-friendly primitives) and return JSON-safe dicts; they never import an LLM or
a broker. The deterministic core (``BacktestEngine``) stays the single source of
truth — these tools only serialize and adapt.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from tradex_analytics import ValidationReportError, round_trips_from_fills
from tradex_domain.timezones import IST_ZONE
from tradex_domain.utils import q2
from tradex_domain.value_objects import Money
from tradex_execution.fees import FeeCalculator
from tradex_execution.fill_sources import DEFAULT_STOP_GAP_BPS
from tradex_market_data.window_loader import MarketWindowLoader

from tradex_agent.schemas import (
    DEFAULT_HISTORY_LIMIT,
    DEFAULT_SEARCH_LIMIT,
    MAX_SEARCH_LIMIT,
    validate_backtest_args,
    validate_data_coverage_args,
    validate_exchange,
    validate_market_history_args,
    validate_symbol,
)
from tradex_agent.schemas import TOOL_SPECS as TOOL_SPECS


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


class _ScaledFeeCalculator(FeeCalculator):
    """Every fee the schedule charges, times ``multiplier`` (the cost stress).

    Each leg is linear in turnover, so scaling the total scales every leg; the
    per-order brokerage cap scales with it because the accrual stays unscaled.
    """

    def __init__(self, multiplier: Decimal) -> None:
        super().__init__()
        self._multiplier = multiplier

    def calculate(self, fill: Any) -> Money:
        return Money(amount=q2(super().calculate(fill).amount * self._multiplier))

    def calculate_capped(self, fill: Any, accrued_brokerage: Decimal) -> tuple[Money, Decimal]:
        fee, accrued = super().calculate_capped(fill, accrued_brokerage)
        return Money(amount=q2(fee.amount * self._multiplier)), accrued


def build_backtest_engine(
    config: Any = None,
    *,
    risk_limits: Any = None,
    max_order_value: Any = None,
    risk_fraction: Any = None,
    cost_multiplier: float = 1.0,
    strict_brackets: bool = True,
    execution_policy: str = "ohlc",
) -> Any:
    """Build the one ``BacktestEngine`` every backtest entry runs on (W1E T4).

    Costs and risk are always on (AC-2): a ``FeeCalculator``, a
    ``RiskManager`` failing closed on an unknown cash balance (which is what
    arms the cash ledger floor), and the 5 bps slippage model. ``config`` is
    a :class:`~tradex_agent.schemas.BacktestConfig` (or a plain dict
    coerced through it — unknown keys are rejected, never ignored).

    ``risk_limits`` (domain ``RiskLimits``) and the two sizing values can only
    tighten a run: they cap orders, they never switch costs or the cash floor off.

    ``cost_multiplier`` scales the slippage rate, a stop exit's modelled gap
    past its trigger and every fee (the 2x cost stress); at ``1.0`` the engine
    is built exactly as without it.
    """
    from tradex_execution.risk import RiskManager
    from tradex_execution.slippage import PercentageSlippageModel

    # Resolved here, not at module import: the class is looked up on its
    # module at build time so tests can substitute it there.
    from tradex_replay.backtest import BacktestEngine

    from tradex_agent.schemas import BacktestConfig

    cfg = (
        config
        if isinstance(config, BacktestConfig)
        else BacktestConfig(**dict(config or {}))
    )
    # Research surface keeps shorts on: RiskManager's own default is now False (W2D).
    risk = RiskManager(allow_short=True, limits=risk_limits)
    risk.fail_closed_cash = True
    sizing = {"max_order_value": max_order_value, "risk_fraction": risk_fraction}
    fees = FeeCalculator()
    slippage = Decimal(_BACKTEST_SLIPPAGE_BPS) / Decimal("10000")
    stress: dict[str, Any] = {}
    if cost_multiplier != 1.0:
        multiplier = Decimal(str(cost_multiplier))
        fees, slippage = _ScaledFeeCalculator(multiplier), slippage * multiplier
        stress["stop_gap_bps"] = DEFAULT_STOP_GAP_BPS * multiplier
    return BacktestEngine(
        **stress,
        **{k: v for k, v in sizing.items() if v is not None},
        fee_calculator=fees,
        risk_manager=risk,
        slippage_model=PercentageSlippageModel(slippage),
        strict_brackets=strict_brackets,
        execution_policy=execution_policy,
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


# ---------------------------------------------------------------------------
# The ported Node tools (W4D T2)
#
# Every one of these is an adapter: validate the arguments, call the service the
# REST route calls, return JSON. The services come from the running app
# (``agent.services``), so a tool never builds an engine, a store or a broker of
# its own. The four lake tools call the lake route's own functions, because that
# module is the only place their SQL and window logic exists.
# ---------------------------------------------------------------------------


# Three of the ported tools answer to a registry name a module-level function
# already owns (`get_quote` and `search_instruments` in `routes/market_data.py`,
# `get_market_overview` in `tradex_application.market_overview`). The tool
# function carries a distinct name; the tool the model sees keeps the Node name.


def _canonical_id(symbol: str, exchange: str = "NSE") -> str:
    """``RELIANCE`` + ``NSE`` -> ``NSE:RELIANCE`` (the services resolve that form)."""
    return f"{validate_exchange(exchange)}:{validate_symbol(symbol)}"


def _with_index_fallback(call: Any, canonical: str, symbol: str) -> Any:
    """Retry an unknown ``EXCHANGE:SYMBOL`` as an index before giving up.

    An index is not listed under the equity exchange: the Dhan master holds
    ``NIFTY`` as ``IDX:NIFTY``, so ``NSE:NIFTY`` is unknown and a caller who
    simply said "NIFTY" got "unknown instrument". A caller who already passed a
    canonical id is not second-guessed.
    """
    from tradex_market_data.errors import InstrumentNotFound

    try:
        return call(canonical)
    except InstrumentNotFound:
        if ":" in str(symbol):
            raise
        return call(f"IDX:{validate_symbol(symbol)}")


def _service(name: str) -> Any:
    """The app service a tool answers from; refuses with a stated reason when unbound."""
    from tradex_agent.services import require

    return require(name)


def _lake() -> Any:
    """The lake query functions, bound by the interface layer and loaded on first use."""
    from tradex_agent.services import bound

    return bound("lake")


def instrument_search(
    *, query: str, asset_class: str | None = None, limit: int = DEFAULT_SEARCH_LIMIT
) -> dict[str, Any]:
    """MCP tool: search the broker instrument masters."""
    text = str(query or "").strip()
    if not text:
        raise ValueError("invalid query: must be non-empty")
    capped = max(1, min(MAX_SEARCH_LIMIT, int(limit)))
    rows = _service("directory").search(text, asset_class=asset_class, limit=capped)
    if rows:
        return {"query": text, "count": len(rows), "results": rows, "source": "instruments"}
    # No master loaded (the paper broker has none): answer from the symbols the
    # lake stores, so a symbol check still works. Six empty searches in a row is
    # what the model did with a bare [] here.
    needle = (text.upper().split(":")[-1].split() or [""])[0]
    stored = sorted(
        p.name.split("=", 1)[1] for p in _lake().ohlcv_base_path().glob("symbol=*")
    )
    hits = [s for s in stored if needle and needle in s][:capped]
    return {
        "query": text,
        "count": len(hits),
        "results": [
            {"instrument_id": f"NSE:{s}", "symbol": s, "exchange": "NSE", "asset_class": "equity"}
            for s in hits
        ],
        "source": "datalake",
        "note": "the instrument master is not loaded; matched against stored datalake symbols",
    }


def instrument_quote(
    *, symbol: str, exchange: str = "NSE", broker: str | None = None
) -> dict[str, Any]:
    """MCP tool: the routed live quote for one instrument."""
    quotes = _service("quotes")
    payload = _with_index_fallback(
        lambda iid: quotes.quote(iid, broker), _canonical_id(symbol, exchange), symbol
    )
    return dict(payload)


def get_market_depth(
    *,
    symbol: str,
    exchange: str = "NSE",
    levels: int = 5,
    broker: str | None = None,
) -> dict[str, Any]:
    """MCP tool: order-book depth for one instrument from DepthService."""
    depth = _service("depth")
    payload = _with_index_fallback(
        lambda iid: depth.depth(iid, int(levels), broker),
        _canonical_id(symbol, exchange),
        symbol,
    )
    return dict(payload)


def get_fundamentals(
    *,
    symbols: list[str],
    fields: list[str] | None = None,
    source: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """MCP tool: stored reference fundamentals, filled from providers when cold."""
    wanted = [str(s).strip() for s in symbols if str(s).strip()]
    if not wanted:
        raise ValueError("invalid symbols: must name at least one instrument")
    items = _service("fundamentals").fundamentals(
        wanted, fields=fields, source=source, refresh=refresh
    )
    return {"count": len(items), "items": items, "source": "fundamentals"}


def get_options_chain(
    *,
    underlying: str,
    expiry: str | None = None,
    exchange: str = "NSE",
    live: bool = False,
) -> dict[str, Any]:
    """MCP tool: the option chain for one underlying (nearest expiry by default)."""
    chains = _service("chains")
    payload = _with_index_fallback(
        lambda iid: chains.option_chain(iid, expiry=expiry, live=live),
        _canonical_id(underlying, exchange),
        underlying,
    )
    return dict(payload)


def get_futures_contracts(*, underlying: str, exchange: str = "NSE") -> dict[str, Any]:
    """MCP tool: futures contracts for one underlying, front month first."""
    chains = _service("chains")
    payload = _with_index_fallback(
        chains.futures, _canonical_id(underlying, exchange), underlying
    )
    return dict(payload)


def market_overview_tiles(*, range_input: str = "3M", market: str = "IN") -> dict[str, Any]:
    """MCP tool: benchmark and sector tiles over a range.

    The computation is ``tradex_application.market_overview`` and the loader is
    the overview route's own datalake loader (bound by the interface layer),
    so the tool and the route answer from one series source and one implementation.
    """
    from tradex_application.market_overview import get_market_overview as compute

    from tradex_agent.services import bound

    return compute(
        bound("overview_loader"),
        range_input=range_input,
        market_input=market,
        stock_breadth=_lake().latest_breadth,
    )


def get_market_news(
    *, symbols: list[str], page_size: int | None = None, broker: str | None = None
) -> dict[str, Any]:
    """MCP tool: recent news for one or more instruments, newest first."""
    wanted = [str(s).strip() for s in symbols if str(s).strip()]
    if not wanted:
        raise ValueError("invalid symbols: name at least one instrument")
    return dict(_service("news").news(wanted, broker=broker, page_size=page_size))


def get_portfolio(*, broker: str | None = None) -> dict[str, Any]:
    """MCP tool: holdings, positions and funds across the configured brokers."""
    return dict(_service("portfolio").portfolio(broker))


def get_system_health() -> dict[str, Any]:
    """MCP tool: readiness of the running app (session and feed state)."""
    from tradex_agent.services import bound, current

    return dict(bound("readiness")(current().session).model_dump(exclude_none=True))


def get_broker_status() -> dict[str, Any]:
    """MCP tool: connected brokers, capabilities, health, budgets, and feed state."""
    return dict(_api("GET", "/api/system/status"))


def screen_universe_momentum(
    *,
    lookback_days: int = 63,
    direction: str = "strong",
    limit: int = 15,
    min_price: float = 20,
    only_above_sma50: bool = False,
) -> dict[str, Any]:
    """MCP tool: rank the stored universe by momentum over a lookback window."""
    lookback = max(10, min(252, int(lookback_days)))
    way = "weak" if str(direction).strip().lower() == "weak" else "strong"
    capped = max(1, min(50, int(limit)))
    return dict(
        _lake().run_momentum(
            lookback, way, capped, max(0.0, float(min_price)), bool(only_above_sma50)
        )
    )


def get_market_breadth(*, dma: int = 50, days: int = 10) -> dict[str, Any]:
    """MCP tool: how many stored symbols are above a moving average."""
    window = max(5, min(200, int(dma)))
    span = max(1, min(60, int(days)))
    return dict(_lake().run_breadth(window, span))


def get_top_movers(
    *, date: str | None = None, direction: str = "gainers", limit: int = 15
) -> dict[str, Any]:
    """MCP tool: close-to-close top gainers/losers of the stored universe for one day."""
    # Identical calls (a model retrying, two turns asking the same thing) share
    # one scan through the lake routes' single-flight cache.
    key = ("agent_top_movers", str(date or "")[:10], str(direction).strip().lower()[:3], int(limit))
    return dict(
        _lake().cached_lake_call(
            key, lambda: _top_movers(date=date, direction=direction, limit=limit)
        )
    )


def _top_movers(*, date: str | None, direction: str, limit: int) -> dict[str, Any]:
    from duck_analytics.config import months_between

    latest_day, _ = _lake().latest_lake_date()
    if not latest_day:
        return {"ok": False, "error": "lake_empty", "detail": "no stored session bars"}
    latest_day = str(latest_day)[:10]
    # fromisoformat is the injection guard: ``day`` is interpolated into the SQL below.
    day = datetime.fromisoformat(str(date).strip()[:10]).date() if date else None
    day_s = day.isoformat() if day else latest_day
    order = "ASC" if str(direction).strip().lower().startswith("los") else "DESC"
    capped = max(1, min(50, int(limit)))
    end = datetime.fromisoformat(day_s).date()
    # Only the months the comparison reads: 18s over the whole-lake view, ~1s scoped.
    res = _lake().run_query(
        f"""WITH d AS (
              SELECT symbol, CAST(timestamp AS DATE) AS day,
                     arg_max(close, timestamp) AS close, max(timestamp) AS last_ts
              FROM ohlcv
              WHERE timestamp >= DATE '{day_s}' - INTERVAL 10 DAY
                AND timestamp < DATE '{day_s}' + INTERVAL 1 DAY
              GROUP BY 1, 2),
            r AS (
              SELECT symbol, day, close, last_ts,
                     lag(close) OVER (PARTITION BY symbol ORDER BY day) AS prev_close,
                     lag(day) OVER (PARTITION BY symbol ORDER BY day) AS prev_day
              FROM d)
            SELECT symbol, prev_close, close,
                   round((close / prev_close - 1) * 100, 2) AS pct_change,
                   prev_day, count(*) OVER () AS n, max(last_ts) OVER () AS last_bar
            FROM r
            WHERE day = DATE '{day_s}'
              -- a symbol missing the previous session would report a multi-day move
              AND prev_day = (SELECT max(day) FROM d WHERE day < DATE '{day_s}')
            ORDER BY pct_change {order}, symbol""",
        capped,
        months=months_between(end - timedelta(days=10), end),
    )
    if not res.get("ok") and res.get("error") != "empty_scope":
        return dict(res)
    rows = res.get("rows") or []
    out: dict[str, Any] = {
        "ok": True,
        "source": "datalake",
        "day": day_s,
        "direction": "losers" if order == "ASC" else "gainers",
        "lake_latest_day": latest_day,
        "symbols_compared": int(rows[0][5]) if rows else 0,
        "prev_day": str(rows[0][4])[:10] if rows else None,
        "day_last_bar": rows[0][6] if rows else None,
        "rows": [
            {"symbol": r[0], "prev_close": r[1], "close": r[2], "pct_change": r[3]} for r in rows
        ],
    }
    if not rows:
        out["note"] = (
            f"no stored bars for {day_s} with a previous session; the lake's latest day is "
            f"{latest_day}"
        )
    return out


def query_datalake_sql(
    *,
    sql: str,
    limit: int = 100,
    symbols: list[str] | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """MCP tool: one read-only SQL statement through the guarded DuckDB service.

    ``symbols`` and ``start``/``end`` scope the views to those partitions: the
    statement then sees only that part of the lake and runs in a fraction of
    the time. They narrow what is read; the SQL still does its own filtering.
    """
    from duck_analytics.config import months_between

    text = str(sql or "").strip()
    if not text:
        raise ValueError("invalid sql: must be non-empty")
    capped = max(1, min(500, int(limit)))
    scope = tuple(sorted({str(s).strip().upper() for s in symbols or [] if str(s).strip()}))
    months: tuple[tuple[int, int], ...] = ()
    if start:
        first = datetime.fromisoformat(str(start).strip()[:10]).date()
        last = datetime.now().date()
        if end:
            last = datetime.fromisoformat(str(end).strip()[:10]).date()
        if last < first:
            raise ValueError("invalid window: end is before start")
        months = months_between(first, last)
    # Single-flight on the exact statement: a model that re-sends a slow query
    # waits for the first run instead of starting a second scan beside it.
    result = dict(
        _lake().cached_lake_call(
            ("agent_sql", text, capped, scope, months),
            lambda: _lake().run_query(text, capped, symbols=scope, months=months),
        )
    )
    if not scope and not months:
        result["hint"] = (
            "this read the whole lake; pass symbols and/or start/end to make it fast"
        )
    return result


def run_intraday_screener(**params: Any) -> dict[str, Any]:
    """MCP tool: run the intraday screener over the stored universe.

    Arguments arrive as the route's own request body does, so the tool and the
    route cannot diverge on a filter default.
    """
    return dict(_lake().run_intraday_screener_run(dict(params)))


def backtest_intraday_screener(**params: Any) -> dict[str, Any]:
    """MCP tool: backtest the intraday screener over the stored sessions."""
    return dict(_lake().run_intraday_screener_backtest(dict(params)))


def screen_test(
    *, name: str | None = None, lookback_days: int = 30, **params: Any
) -> dict[str, Any]:
    """MCP tool: today's picks for a screen and how its picks did over past sessions.

    ``name`` loads a saved screen; any filter given with it overrides the saved one.
    """
    from tradex_agent import screens

    saved: dict[str, Any] = {}
    key = None
    if name:
        key = screens.clean_name(name)
        entry = screens.load_screens().get(key)
        if entry is None:
            return {
                "view": "screen_test",
                "ok": False,
                "error": "unknown_screen",
                "detail": f"no saved screen named {key!r}",
                "saved": sorted(screens.load_screens()),
            }
        saved = dict(entry["params"])
    # The engine flattens at 15:10, so that is the latest exit a test can make.
    merged = {"entry_time": "09:50", "exit_time": "15:10", "top_k_per_day": 5, **saved}
    merged.update({k: v for k, v in params.items() if v is not None})
    merged["lookback_days"] = int(lookback_days)
    lake = _lake()
    run = lake.run_intraday_screener_run(
        {
            **{k: merged[k] for k in screens.FILTERS if k in merged},
            "max_picks": merged["top_k_per_day"],
        }
    )
    backtest = lake.run_intraday_screener_backtest({**merged, "all_trades": True})
    return screens.build_screen_test(merged, dict(run), dict(backtest), name=key)


def screen_save(*, name: str, **params: Any) -> dict[str, Any]:
    """MCP tool: save a screen's filters and trade rules under a name."""
    from tradex_agent import screens

    entry = screens.save_screen(name, params)
    return {"view": "screens", "ok": True, "saved": screens.clean_name(name), **entry}


def screen_list() -> dict[str, Any]:
    """MCP tool: the saved screens."""
    from tradex_agent import screens

    return {
        "view": "screens",
        "ok": True,
        "screens": [
            {"name": key, "saved_at": entry.get("saved_at"), **entry.get("params", {})}
            for key, entry in sorted(screens.load_screens().items())
        ],
    }


def screen_delete(*, name: str) -> dict[str, Any]:
    """MCP tool: delete one saved screen."""
    from tradex_agent import screens

    gone = screens.delete_screen(name)
    return {"view": "screens", "ok": gone, "deleted": screens.clean_name(name) if gone else None}


_API_TIMEOUT_S = 120.0


def _api(method: str, path: str, *, body: Any = None) -> Any:
    """Call one of the app's own read routes in-process.

    The indicator, scanner and seasonality logic lives inside the route
    handlers, so the tool runs the route itself: the chat then answers with
    exactly what the chart or the screener page would show. Paths are fixed by
    the callers below; nothing here is reachable with a model-chosen path.
    """
    import asyncio

    import httpx

    from tradex_agent.services import current

    services = current()
    app, loop = services.service("app"), services.service("loop")

    async def call() -> Any:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.request(
                method, path, json=body, timeout=_API_TIMEOUT_S
            )

    response = asyncio.run_coroutine_threadsafe(call(), loop).result(_API_TIMEOUT_S + 5)
    try:
        payload = response.json()
    except ValueError:
        payload = {"detail": response.text[:300]}
    if response.status_code >= 400:
        err = payload.get("error") if isinstance(payload, dict) else None
        detail = (
            err.get("message") if isinstance(err, dict) else (payload or {}).get("detail")
        ) or payload
        return {"ok": False, "error": f"http_{response.status_code}", "detail": detail}
    return payload


def _ist_epoch(day: str, *, end_of_day: bool = False) -> int:
    """A YYYY-MM-DD IST day as the chart routes' epoch seconds."""
    stamp = datetime.fromisoformat(str(day).strip()[:10]).replace(tzinfo=IST_ZONE)
    return int((stamp + timedelta(days=1 if end_of_day else 0)).timestamp())


def _ist_text(epoch: Any) -> Any:
    """Chart time (epoch seconds) as readable IST text.

    Measured, not assumed: the last 5m bar of a session comes back as 09:40 UTC,
    which is 15:10 IST, so the routes send real epochs.
    """
    try:
        stamp = datetime.fromtimestamp(int(epoch), IST_ZONE)
    except (TypeError, ValueError, OverflowError):
        return epoch
    return stamp.replace(tzinfo=None).isoformat()


def get_nse_market(
    *, view: str = "summary", symbol: str | None = None, index: str | None = None
) -> dict[str, Any]:
    """MCP tool: one of NSE's own market views, as the NSE route serves it."""
    query = urlencode({k: v for k, v in {"symbol": symbol, "index": index}.items() if v})
    return dict(_api("GET", f"/api/market/nse/{view}" + (f"?{query}" if query else "")))


def list_indicators() -> dict[str, Any]:
    """MCP tool: the indicator registry, compacted to ids and parameter defaults."""
    data = _api("GET", "/api/analytics/indicators")
    if data.get("ok") is False:
        return dict(data)
    return {
        "source": "analytics registry",
        "indicators": [
            {
                "id": i.get("id"),
                "name": i.get("name"),
                "category": i.get("category"),
                "params": {p.get("name"): p.get("default") for p in i.get("params") or []},
            }
            for i in data.get("indicators") or []
        ],
    }


def compute_indicator(
    *,
    symbol: str,
    indicator: str,
    interval: str = "1D",
    params: dict[str, Any] | None = None,
    start: str | None = None,
    end: str | None = None,
    tail: int = 30,
    exchange: str = "NSE",
) -> dict[str, Any]:
    """MCP tool: one registered indicator over stored bars, last ``tail`` points."""
    body: dict[str, Any] = {
        "id": str(indicator).strip().lower(),
        "exchange": exchange,
        "symbol": str(symbol).strip().upper(),
        "interval": interval,
        "params": params or {},
    }
    if end:
        body["to"] = _ist_epoch(end, end_of_day=True)
    daily = str(interval).lower().endswith("d")
    floor = _ist_epoch(start) if start else None
    if start:
        # Compute over earlier bars too: an indicator started at `start` is empty
        # for its first `length` points, which is most of a short window.
        first = datetime.fromisoformat(str(start).strip()[:10]) - timedelta(days=500 if daily else 10)
        body["from"] = _ist_epoch(first.date().isoformat())
    elif daily:
        # The route's default window is 10 days: too few daily bars for most indicators.
        anchor = datetime.fromisoformat(str(end)[:10]) if end else datetime.now()
        body["from"] = _ist_epoch((anchor - timedelta(days=500)).date().isoformat())
    data = _api("POST", "/api/analytics/indicators/compute", body=body)
    if data.get("ok") is False:
        return dict(data)
    points = data.get("points") or []
    if floor is not None:
        # Only the window asked for is returned; a 1m session is 375 points.
        points = [pt for pt in points if isinstance(pt.get("time"), (int, float)) and pt["time"] >= floor]
        shown = points[-400:]
    else:
        shown = points[-max(1, min(200, int(tail))) :]
    return {
        "indicator": data.get("id"),
        "symbol": body["symbol"],
        "interval": interval,
        "params": (data.get("meta") or {}).get("params", body["params"]),
        "source": (data.get("meta") or {}).get("source"),
        "count": len(points),
        "points": [{**pt, "time": _ist_text(pt.get("time"))} for pt in shown],
    }


def list_scanners() -> dict[str, Any]:
    """MCP tool: the scanner ids ``run_scanner`` accepts."""
    from tradex_strategy.extensions import scanners

    return {"scanners": list(getattr(scanners, "__all__", ()))}


def run_scanner(*, scanner: str, as_of: str, window_days: int = 30) -> dict[str, Any]:
    """MCP tool: run one registered scanner over its universe as of an instant."""
    data = _api(
        "POST",
        "/api/analytics/scanner/run",
        body={"id": scanner, "as_of": as_of, "window_days": int(window_days)},
    )
    return {**data, "as_of": as_of, "source": "datalake"} if data.get("ok") is not False else data


def get_seasonality(
    *, symbol: str, start_year: int | None = None, exchange: str = "NSE"
) -> dict[str, Any]:
    """MCP tool: the monthly seasonality table for one symbol from daily bars."""
    first = int(start_year) if start_year else datetime.now().year - 5
    body = {
        "exchange": exchange,
        "symbol": str(symbol).strip().upper(),
        "interval": "1D",
        "from": _ist_epoch(f"{first}-01-01"),
        "params": {"startYear": first},
    }
    data = _api("POST", "/api/analytics/seasonality", body=body)
    if data.get("ok") is False:
        return dict(data)
    return {"symbol": body["symbol"], "table": data.get("table"), **(data.get("meta") or {})}


def stock_tear_sheet(*, symbol: str, exchange: str = "NSE") -> dict[str, Any]:
    """MCP tool: the one-page summary of a stock, from stored daily bars.

    Five years of daily bars feed the seasonality grid; the index is read over
    the same window. Lake only: a symbol with no stored bars is refused with a
    stated reason, not fetched.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.universe import universe_industries

    from tradex_agent.tear_sheet import build_tear_sheet

    code, venue = validate_symbol(symbol), validate_exchange(exchange)
    end = datetime.now()
    start = end - timedelta(days=365 * 5 + 31)
    loader = MarketWindowLoader()

    def daily(name: str) -> list[dict[str, Any]]:
        window = loader.load(Equity.of(venue, name), Timeframe.D1, start, end, allow_broker=False)
        return bars_to_records(list(window.candles))

    try:
        sector = universe_industries().get(code)
    except FileNotFoundError:
        sector = None
    # "NIFTY" is the lake's name for the index; "NIFTY 50" resolves to no bars.
    return build_tear_sheet(code, daily(code), daily("NIFTY"), exchange=venue, sector=sector)


def intraday_edge(
    *, symbol: str, date: str | None = None, exchange: str = "NSE"
) -> dict[str, Any]:
    """MCP tool: one stock's session, measured the way the desk measures a candidate.

    Stored 5-minute bars for the session and the one before it, and 400 sessions
    of daily bars for the stock and the index. Lake only: no quote, order book or
    news is read, and the result names what was left out.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity
    from tradex_domain.universe import universe_industries

    from tradex_agent.intraday_edge import build_intraday_edge

    code, venue = validate_symbol(symbol), validate_exchange(exchange)
    try:
        day = datetime.strptime(str(date)[:10], "%Y-%m-%d") if date else None
    except ValueError:
        raise ValueError(f"invalid date: {date!r} (use YYYY-MM-DD)") from None
    end = day + timedelta(days=1) if day else datetime.now()

    def stored(name: str, timeframe: Any, days: int) -> list[dict[str, Any]]:
        start = end - timedelta(days=days)
        return bars_to_records(_load_candles(Equity.of(venue, name), timeframe, start, end))

    try:
        sector = universe_industries().get(code)
    except FileNotFoundError:
        sector = None
    return build_intraday_edge(
        code,
        stored(code, Timeframe.M5, 10),  # ten days reach the session before a long holiday
        stored(code, Timeframe.D1, 600),
        stored("NIFTY", Timeframe.D1, 600),  # the lake's name for the index
        exchange=venue,
        sector=sector,
        session_date=day.date().isoformat() if day else None,
    )


def window_moves(
    *,
    symbols: list[str],
    start_time: str,
    end_time: str,
    date: str | None = None,
    exchange: str = "NSE",
) -> dict[str, Any]:
    """MCP tool: how far each stock moved between two times of one session (lake only)."""
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity

    from tradex_agent.window_moves import build_window_moves

    codes = list(dict.fromkeys(validate_symbol(s) for s in symbols))
    if not 1 <= len(codes) <= 30:
        raise ValueError("invalid symbols: give 1 to 30")
    venue = validate_exchange(exchange)
    try:
        day = datetime.strptime(str(date)[:10], "%Y-%m-%d") if date else None
    except ValueError:
        raise ValueError(f"invalid date: {date!r} (use YYYY-MM-DD)") from None
    end = day + timedelta(days=1) if day else datetime.now()
    # A named day needs only itself; without one, ten days reach the last session.
    start = day if day else end - timedelta(days=10)
    bars = {
        code: bars_to_records(_load_candles(Equity.of(venue, code), Timeframe.M1, start, end))
        for code in codes
    }
    return build_window_moves(
        bars, start_time, end_time, session_date=day.date().isoformat() if day else None
    )


def _four_hour_bars(hourly: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hourly bars folded into the session's two 4h bars: 09:15-13:15 and 13:15-15:30."""
    out: list[dict[str, Any]] = []
    slot = None
    for bar in hourly:
        stamp = str(bar["timestamp"])
        late = stamp[11:16] >= "13:15"
        if (stamp[:10], late) != slot:
            slot = (stamp[:10], late)
            out.append({**bar, "timestamp": f"{stamp[:10]}T{'13:15' if late else '09:15'}:00"})
            continue
        last = out[-1]
        last["high"] = max(last["high"], bar["high"])
        last["low"] = min(last["low"], bar["low"])
        last["close"] = bar["close"]
        last["volume"] += bar["volume"]
    return out


def _study_bars(
    view: str, symbol: str, interval: str, date: str | None, exchange: str
) -> tuple[str, str, list[dict[str, Any]], dict[str, float] | None, dict[str, Any] | None]:
    """Bars a chart study is computed on: (symbol, exchange, bars, previous session, refusal).

    5m or 15m: one session, with the session before it for its high, low and
    close. 1h, 4h or 1D: the 120 bars up to ``date``. Lake only.
    """
    from tradex_domain.enums import Timeframe
    from tradex_domain.instruments import Equity

    frames = {
        "5m": Timeframe.M5,
        "15m": Timeframe.M15,
        "1h": Timeframe.H1,
        "4h": Timeframe.H1,  # built from hourly bars: the lake has no 4h frame
        "1D": Timeframe.D1,
    }
    if interval not in frames:
        raise ValueError(f"invalid interval: {interval!r} (use 5m, 15m, 1h, 4h or 1D)")
    code, venue = validate_symbol(symbol), validate_exchange(exchange)
    try:
        day = datetime.strptime(str(date)[:10], "%Y-%m-%d") if date else None
    except ValueError:
        raise ValueError(f"invalid date: {date!r} (use YYYY-MM-DD)") from None
    end = day + timedelta(days=1) if day else datetime.now()
    # Ten days reach the session before a long holiday; the others hold 120 bars
    # (7 hourly or 2 four-hour bars a session).
    span = {"1D": 200, "4h": 100, "1h": 35}.get(interval, 10)
    start = end - timedelta(days=span)
    bars = bars_to_records(_load_candles(Equity.of(venue, code), frames[interval], start, end))
    if interval == "4h":
        bars = _four_hour_bars(bars)
    if interval in ("1h", "4h", "1D"):
        return code, venue, bars[-120:], None, None
    days = sorted({str(b["timestamp"])[:10] for b in bars})
    wanted = day.date().isoformat() if day else (days[-1] if days else None)
    if wanted not in days:
        refusal = {
            "view": view,
            "symbol": code,
            "ok": False,
            "error": "no_session_bars",
            "detail": "no stored bars" + (f" on {wanted}" if wanted else ""),
            "last_session": days[-1] if days else None,
        }
        return code, venue, [], None, refusal
    session = [b for b in bars if str(b["timestamp"])[:10] == wanted]
    before = [b for b in bars if str(b["timestamp"])[:10] == days[days.index(wanted) - 1]]
    prev = (
        {
            "high": max(b["high"] for b in before),
            "low": min(b["low"] for b in before),
            "close": before[-1]["close"],
        }
        if days.index(wanted) > 0
        else None
    )
    return code, venue, session, prev, None


def price_levels(
    *, symbol: str, interval: str = "5m", date: str | None = None, exchange: str = "NSE"
) -> dict[str, Any]:
    """MCP tool: support and resistance for one stock, with the bars to draw them on."""
    from tradex_agent.price_levels import build_price_levels

    code, venue, bars, prev, refusal = _study_bars("price_levels", symbol, interval, date, exchange)
    return refusal or build_price_levels(
        code, bars, exchange=venue, interval=interval, prev_session=prev
    )


def order_blocks(
    *, symbol: str, interval: str = "5m", date: str | None = None, exchange: str = "NSE"
) -> dict[str, Any]:
    """MCP tool: unbroken order-block zones for one stock, with the bars to draw them on."""
    from tradex_agent.order_blocks import build_order_blocks

    code, venue, bars, _, refusal = _study_bars("order_blocks", symbol, interval, date, exchange)
    return refusal or build_order_blocks(code, bars, exchange=venue, interval=interval)


def volume_profile(
    *, symbol: str, interval: str = "5m", date: str | None = None, exchange: str = "NSE"
) -> dict[str, Any]:
    """MCP tool: volume at price (POC, value area) for one stock, with the bars."""
    from tradex_agent.volume_profile import build_volume_profile

    code, venue, bars, _, refusal = _study_bars("volume_profile", symbol, interval, date, exchange)
    return refusal or build_volume_profile(code, bars, exchange=venue, interval=interval)


def get_correlation(
    *, symbols: list[str], days: int = 180, method: str = "pearson"
) -> dict[str, Any]:
    """MCP tool: correlation of daily returns between stored symbols."""
    codes = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if len(codes) < 2:
        raise ValueError("invalid symbols: give at least two")
    return dict(
        _api(
            "POST",
            "/api/lake/correlation",
            body={"codes": codes, "days": int(days), "method": method, "include_regime": False},
        )
    )


def get_trading_state() -> dict[str, Any]:
    """MCP tool: the safety gates and the trading-day state (read-only)."""
    return {"safety": _api("GET", "/api/safety"), "day": _api("GET", "/api/system/day-state")}


def propose_order(*, candidate_id: str) -> dict[str, Any]:
    """MCP tool: ask the desk for an order proposal. There is no confirming sibling.

    The proposal is not an order: it expires in five minutes and a person
    confirms it in the desk pane. That split is why this tool is allowed on a
    surface that must never arm or send a bracket.
    """
    cid = str(candidate_id or "").strip()
    if not cid:
        raise ValueError("invalid candidate_id: must be non-empty")
    proposal = _service("desk").propose(cid)
    return {
        "proposal_id": proposal.proposal_id,
        "candidate_id": proposal.candidate_id,
        "state": proposal.state.value,
        "expires_at": proposal.expires_at.isoformat(),
        "order_id": None,
        "fee_schedule": proposal.fee_schedule,
        "requires_confirmation": True,
    }
