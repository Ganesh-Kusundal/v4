"""Chart data API — closed-bar history for the openalgo-charts frontend.

The backend is the only brain: bars come from the parquet datalake (offline,
rate-limit-free) with a broker fallback, resampling is single-sourced through
``HistoricalSeries.resample``, and timestamps are converted IST-naive -> UTC
seconds at this edge so the chart's gapless axis and its default
``Asia/Kolkata`` zone render IST wall clock without any client-side math.

Every bar served here is a *closed* bar: the forming bar belongs to the live
subscription (see ``runtime/bar_aggregator``), never to this endpoint.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from tradex_domain.constants import DEFAULT_INITIAL_CAPITAL
from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market_calendar import to_ist_naive
from tradex_domain.timeframe import INTERVAL_TO_TIMEFRAME
from tradex_domain.timezones import IST_ZONE

from tradex_interfaces.contracts import (
    BacktestRequest,
    BacktestResponse,
    IndicatorCatalogueResponse,
    IndicatorComputeRequest,
    IndicatorComputeResponse,
    ProfileResponse,
    ScannerRunRequest,
    ScannerRunResponse,
    SeasonalityRequest,
    SeasonalityResponse,
    SeriesComputeRequest,
    SeriesTransformResponse,
    StrategiesResponse,
    WorkspaceDetail,
    WorkspacePutResponse,
    WorkspaceSummary,
)

#: Interval codes the chart may request, mapped to canonical Timeframes.
#: Single-sourced in the domain (:data:`tradex_domain.timeframe.
#: INTERVAL_TO_TIMEFRAME`) so this REST table and the WS/replay consumers
#: cannot drift; the alias keeps the historical route-local name. Deliberately
#: no monthly code: neither side has calendar-month bucketing yet (the chart
#: library refuses to guess that 'M' means 30 days), so offering it would
#: promise a bar we cannot build correctly.
INTERVAL_TIMEFRAME = INTERVAL_TO_TIMEFRAME

#: Default window when the caller passes no ``from``: ~10 trading days back,
#: enough for a first paint of any intraday interval; daily requests should
#: pass an explicit range.
_DEFAULT_LOOKBACK = timedelta(days=10)


#: Domain OrderStatus -> chart trade-tier status. Exhaustive over the enum:
#: a future member arriving must fail loudly here rather than silently render
#: as undefined in the chart's order lines.
_ORDER_STATUS_MAP: dict[str, str] = {
    "NEW": "pending",
    "PENDING": "pending",
    "SUBMITTED": "pending",
    "ACK": "working",
    "PARTIALLY_FILLED": "partial",
    "FILLED": "filled",
    "CANCELLED": "cancelled",
    "REJECTED": "rejected",
    # F-44: UNKNOWN gets its own tier. It is a broker row the process cannot
    # interpret, so the outcome is genuinely unknown — which is a *different*
    # answer from REJECTED, where the venue decided. The two were collapsed
    # here, and this is the surface an operator reads to decide whether to
    # flatten a position: "we do not know" and "the venue said no" call for
    # opposite actions. The distinction is already carried by the backend
    # (``/api/charts/safety`` ages UNKNOWN rows and counts unresolved ones);
    # the chart was the one surface that dropped it. Presentation only — no
    # engine state changes with it.
    "UNKNOWN": "unknown",
}


def chart_order_status(status: Any) -> str:
    """Map one domain OrderStatus to the chart's status union.

    Raises on unmapped values so a new enum member fails at this seam, not
    as undefined behavior in the browser.
    """
    key = str(getattr(status, "value", status)).upper()
    mapped = _ORDER_STATUS_MAP.get(key)
    if mapped is None:
        raise ValueError(f"unmapped OrderStatus: {key!r}")
    return mapped


_STRATEGY_PARAM_TYPES: dict[str, str] = {
    "fast": "int",
    "slow": "int",
    "period": "int",
    "lookback": "int",
    "atr_period": "int",
    "stop_atr": "float",
    "reward": "float",
}

#: Default values for strategy parameters, keyed by strategy then param.
#: Sourced from each strategy's ``__init__`` defaults so the UI and the engine
#: agree on what a fresh pane runs without the user touching a slider.
_STRATEGY_DEFAULTS: dict[str, dict[str, float]] = {
    "sma_cross": {"fast": 5, "slow": 20},
    "mean_reversion": {"period": 14},
    "bracket_breakout": {"lookback": 20, "atr_period": 14, "stop_atr": 1.5, "reward": 2.0},
}

#: name -> module path under strategy.extensions.strategies.
_STRATEGY_FACTORIES: dict[str, str] = {
    "sma_cross": "sma_cross.SmaCrossStrategy",
    "mean_reversion": "mean_reversion.MeanReversionStrategy",
    # The protective-level producer: every entry declares a stop and a target,
    # so this is the strategy whose chart carries a bracket.
    "bracket_breakout": "bracket_breakout.BracketBreakoutStrategy",
}


def _build_strategy(name: str, instrument: Any, params: dict[str, Any]) -> Any:
    """Instantiate a known single-symbol strategy for the backtest endpoint.

    Only strategies whose constructor takes (strategy_id, instrument, **params)
    are exposed here — the same shape the backtest script builds.
    """
    path = _STRATEGY_FACTORIES.get(name)
    if path is None:
        raise HTTPException(
            status_code=422,
            detail=f"unknown strategy {name!r}; one of {sorted(_STRATEGY_FACTORIES)}",
        )
    module_name, class_name = path.split(".")
    import importlib

    try:
        cls = getattr(
            importlib.import_module(f"tradex_strategy.extensions.strategies.{module_name}"),
            class_name,
        )
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"strategy unavailable: {exc}") from exc

    known = _STRATEGY_PARAM_TYPES.keys()
    unknown = set(params) - set(known)
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown params: {sorted(unknown)}")
    clean_params: dict[str, Any] = {}
    allowed = set(_STRATEGY_DEFAULTS.get(name, {}).keys())
    for key, value in params.items():
        if key not in allowed:
            continue
        kind = _STRATEGY_PARAM_TYPES.get(key)
        if kind is None:
            continue
        clean_params[key] = int(value) if kind == "int" else float(value)
    try:
        return cls(strategy_id=f"{name}_chart", instrument=instrument, **clean_params)
    except TypeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _backtest_candles(instrument: Any, tf: Timeframe, start: datetime, end: datetime) -> list[Any]:
    """Load resampled candles for a backtest window from the datalake.

    Routes through :class:`~tradex_market_data.window_loader.MarketWindowLoader`
    so chart history, backtest and replay share one resolution path.
    """
    from tradex_market_data.window_loader import MarketWindowLoader

    return list(MarketWindowLoader().load(instrument, tf, start, end).candles)


#: Slippage the chart's backtests assume, in basis points of fill price. Stated
#: rather than defaulted to zero: a run that assumes free fills is not a
#: backtest, and an unfilled-by-assumption cost is indistinguishable from a
#: strategy that does not trade. 5 bps is the same knob ``--slippage-bps``
#: exposes on the canonical script, so the two can be compared directly.
_BACKTEST_SLIPPAGE_BPS = Decimal("5")


def _backtest_engine(initial_capital: Any = None) -> Any:
    """Build the ``BacktestEngine`` the chart backtest runs on.

    ``initial_capital`` accepts a bare capital value, ``None`` (the default), or
    a request-body dict carrying ``initial_capital`` for backward compatibility
    with the pre-d9eeeecb call shape. Falsy values fall back to the default, as
    the old ``body.get("initial_capital") or DEFAULT`` did.

    The three things that make a run's numbers mean something, all of them
    non-optional here (AC-2):

    - a ``RiskManager``, which is what makes the engine open a cash ledger
      anchored to ``initial_capital`` with its debit floor armed. Without one
      the floor is off, an order the capital cannot pay for books anyway, and
      the equity curve comes out flattering with no error anywhere.
    - a ``FeeCalculator``. Not decoration: the risk gate compares a BUY's
      *notional* against cash and the ledger floor compares *notional + fee*,
      so the fee is the only thing that can make the last affordable order
      unaffordable. A run with costs switched off cannot reach the floor at
      all.
    - a slippage model, for the reason above.

    Costs are on unconditionally. A caller must not be able to switch them off
    in a run whose output is read as evidence for promoting a strategy.
    """
    # One entry (W1E T4): the chart builds its engine through the same
    # builder the agent tool uses, so fees/slippage/risk are on identically
    # everywhere. This wrapper keeps this route's input shapes: a bare
    # capital, ``None``, or the pre-d9eeeecb dict body; falsy falls back to
    # the default, as ``body.get("initial_capital") or DEFAULT`` did.
    # (The research surface passes allow_short=True explicitly — the class
    # default is False since W2D; see agent.tools.build_backtest_engine.)
    from tradex_agent.tools import build_backtest_engine

    from tradex_interfaces.contracts import BacktestConfig

    if isinstance(initial_capital, dict):
        initial_capital = initial_capital.get("initial_capital")
    capital = int(initial_capital) if initial_capital else int(DEFAULT_INITIAL_CAPITAL)
    return build_backtest_engine(BacktestConfig(initial_capital=capital))



def _ist_to_utc_seconds(ts: datetime) -> int:
    """Timestamp -> UTC epoch seconds for the chart.

    Naive input is the datalake contract (IST wall clock), so it is labelled
    IST. Aware input is CONVERTED to IST first (mirroring ``_fill_time``
    below): relabelling an aware stamp would move it by the zone offset —
    09:15Z emitted as 09:15 IST is really 03:45Z.
    """
    if ts.tzinfo is None:
        return int(ts.replace(tzinfo=IST_ZONE).timestamp())
    return int(ts.astimezone(IST_ZONE).timestamp())


def _scanner_decision_instant(raw: str | None) -> datetime:
    """The instant a scanner run is decided at, as a naive IST wall clock.

    The scan's clock is stated by the caller, not invented here: a naive
    value is read as IST wall clock (the platform's own timestamp
    convention, the one the datalake stores) and an aware value is
    converted to IST, so ``2026-09-30T15:30:00+05:30`` and
    ``2026-09-30T15:30:00`` are the same decision.

    A missing or malformed value is refused rather than guessed.  A scan
    with no clock cannot say what its answer is "as of", and a wall-clock
    default would put the answer at an instant nobody asked about.
    """
    if raw is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "as_of is required: post the ISO 8601 instant the scan is "
                "decided at, e.g. '2026-09-30T15:30:00' (IST) or "
                "'2026-09-30T15:30:00+05:30'"
            ),
        )
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=(
                "as_of must be an ISO 8601 instant, e.g. "
                f"'2026-09-30T15:30:00' or '2026-09-30T15:30:00+05:30'; got {raw!r}"
            ),
        ) from None
    return to_ist_naive(parsed)


@lru_cache(maxsize=4)
def _get_store(base_path: str) -> Any:
    """Cached ParquetStorage per base path (construction is cheap but not free)."""
    from tradex_market_data.parquet_storage import ParquetStorage

    return ParquetStorage(base_path)



def _resolve_instrument(exchange: str, symbol: str) -> Equity:
    try:
        return Equity.of(exchange, symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class WorkspacePutBody(BaseModel):
    """PUT /workspace body: opaque engine-state blob + optimistic revision."""
    data: dict[str, Any]
    revision: int | None = None
    force: bool = False


def _validate_layout_id(layout_id: str) -> None:
    if not layout_id or len(layout_id) > 256:
        raise HTTPException(status_code=422, detail="layout_id must be 1..256 chars")


def _report_extras(
    result: Any,
    candles: list[Any],
    equity_points: list[dict[str, Any]],
    capital: float,
    square_off: bool,
) -> dict[str, Any]:
    """Standard metrics, round trips and the buy-and-hold curve for one run.

    Trip P&L is gross of fees: ``round_trips_from_fills`` rows carry no costs,
    so ``compute_statistics`` over them is gross too. The figures it cannot
    define (no winner, no loser, no trade) are reported as ``None``.
    """
    from tradex_analytics import compute_statistics, round_trips_from_fills, total_return
    from tradex_analytics.reports import buy_and_hold, cagr
    from tradex_analytics.trade_metrics import average_holding_minutes, max_consecutive_losses

    fills = sorted(
        (f for f in result.fills if not f["rejected"]), key=lambda f: to_ist_naive(f["time"])
    )
    # What closed each trip: the first fill at the trip's exit time that
    # opposes the position it found.
    exit_reasons: dict[datetime, str] = {}
    position = 0.0
    day_end_open: dict[Any, bool] = {}
    day_last = {c.timestamp.date(): c.timestamp for c in candles}
    last_bars = sorted(day_last.values())
    next_bar = 0
    for f in fills:
        when = to_ist_naive(f["time"])
        while next_bar < len(last_bars) and last_bars[next_bar] < when:
            day_end_open[last_bars[next_bar].date()] = abs(position) > 1e-9
            next_bar += 1
        signed = f["qty"] if f["side"] == "BUY" else -f["qty"]
        if position * signed < 0:
            # Filled records carry no signal reason (it is "" until the
            # pipeline propagates one); the protective exit's kind is the
            # only attribution they hold.
            exit_reasons.setdefault(when, f.get("exit_kind") or f["reason"] or None)
        position += signed
    while next_bar < len(last_bars):
        day_end_open[last_bars[next_bar].date()] = abs(position) > 1e-9
        next_bar += 1

    trips = round_trips_from_fills(result.fills)
    round_trips = [
        {
            "entry_time": _ist_to_utc_seconds(t.entry_time),
            "exit_time": _ist_to_utc_seconds(t.exit_time),
            "side": t.side,
            "qty": float(t.quantity),
            "entry_price": float(t.entry_price),
            "exit_price": float(t.exit_price),
            "gross_pnl": float(t.gross_pnl),
            "return_pct": float(t.gross_pnl / (t.entry_price * t.quantity)) * 100,
            "holding_minutes": t.holding_period.total_seconds() / 60,
            "exit_reason": exit_reasons.get(to_ist_naive(t.exit_time)),
        }
        for t in trips
    ]
    closes = [float(c.ohlc.close.value) for c in candles[len(candles) - len(equity_points):]]
    held = buy_and_hold(closes, capital)
    benchmark_curve = [
        {"time": p["time"], "value": v} for p, v in zip(equity_points, held, strict=True)
    ]
    days = (candles[-1].timestamp - candles[0].timestamp).total_seconds() / 86400 if candles else 0
    stats = compute_statistics(trips)

    def _if(condition: bool, value: float) -> float | None:
        return value if condition else None

    has_trades = stats.total_trades > 0
    return {
        "metrics": {
            "num_round_trips": stats.total_trades,
            "win_rate": _if(has_trades, stats.win_rate),
            "profit_factor": _if(stats.losing_trades > 0, stats.profit_factor),
            "expectancy": _if(has_trades, float(stats.expectancy)),
            "avg_win": _if(stats.winning_trades > 0, float(stats.average_winner)),
            "avg_loss": _if(stats.losing_trades > 0, float(stats.average_loser)),
            "largest_win": _if(stats.winning_trades > 0, float(stats.largest_win)),
            "largest_loss": _if(stats.losing_trades > 0, float(stats.largest_loss)),
            "avg_holding_minutes": _if(has_trades, average_holding_minutes(trips)),
            "max_consecutive_losses": max_consecutive_losses(trips) if has_trades else None,
            "net_profit": equity_points[-1]["value"] - capital if equity_points else None,
            "benchmark_return": total_return(held) if held else None,
            "cagr": cagr(float(result.total_return), days),
            "volatility": float(result.volatility),
            "sortino": float(result.sortino),
            "calmar": float(result.calmar),
            "exposure": float(result.exposure),
            "open_at_day_end": sum(day_end_open.values()) if square_off else None,
        },
        "round_trips": round_trips,
        "benchmark_curve": benchmark_curve,
    }


def _backtest_driver_payload(
    result: Any,
    candles: list[Any],
    *,
    report: bool = False,
    initial_capital: float | None = None,
    square_off: bool = False,
) -> dict[str, Any]:
    """BacktestResult + candles -> the chart/research wire payload (one mapping).

    Metrics, equity points and fill markers exactly as the chart backtest
    route has always meant them; research runs (T5) and the lake simulator
    driver path (T6) reuse this so every driver-backed route agrees.

    ``report=True`` adds the standard metrics, ``round_trips`` and
    ``benchmark_curve`` (research runs only: ``BacktestResponse`` forbids
    extra top-level keys). ``initial_capital`` defaults to the curve's seed.
    """
    capital = float(initial_capital or (result.equity_curve[0] if result.equity_curve else 0))
    # The engine's curve is the initial-capital seed followed by one
    # mark per candle; drop the seed so point i rides candle i's time.
    # Any other length is not that shape, so tail-align rather than guess.
    curve = result.equity_curve
    if len(curve) == len(candles) + 1:
        curve = curve[1:]
    equity_points = [
        {"time": _ist_to_utc_seconds(c.timestamp), "value": float(v)}
        for c, v in zip(candles[len(candles) - len(curve):], curve, strict=False)
    ]
    # Markers come from recorded FILLS (real prices/timestamps from the
    # execution pipeline), not strategy signals — an unfilled or rejected
    # signal has no price to draw. Rejections ride the same list flagged
    # so the chart can render them as error markers.
    trades = [
        {
            "time": _ist_to_utc_seconds(f["time"]),
            "side": f["side"],
            "price": f["price"],
            "qty": f.get("qty"),
            "reason": f["reason"],
            "rejected": f["rejected"],
            # The protective legs the order carried, when the strategy
            # declared them. `null` is not "no protection" — it is "this
            # order declared none", and the chart draws only what is here
            # rather than inventing a level.
            "stop": f.get("stop"),
            "target": f.get("target"),
        }
        for f in result.fills
    ]
    payload = {
        "metrics": {
            "total_return": float(result.total_return),
            "sharpe": float(result.sharpe),
            "max_drawdown": float(result.max_drawdown),
            "num_trades": result.num_trades,
            "num_rejected": result.num_rejected,
            # Signals with no bar after the one they were decided on, so
            # the run could not fill them (AC-1). Surfaced so a reviewer
            # can see trades + unfilled + rejected accounts for the
            # signals rather than quietly not.
            "num_unfilled": result.num_unfilled,
            "total_fees": float(result.total_fees),
        },
        "equity_curve": equity_points,
        "trades": trades,
    }
    if report:
        extras = _report_extras(result, candles, equity_points, capital, square_off)
        payload["metrics"].update(extras.pop("metrics"))
        payload.update(extras)
    return payload


def _bars_from_datalake(
    session: Any, instrument: Any, tf: Timeframe, start: datetime, end: datetime, limit: int
) -> tuple[list[dict[str, Any]], int | None]:
    """Datalake bars via the shared :class:`MarketWindowLoader`.

    Candle construction and resampling stay single-sourced in
    ``ParquetMarketProvider``; this endpoint adds only the IST→UTC edge
    conversion for the chart wire format.
    """
    from tradex_market_data.window_loader import MarketWindowLoader, series_from_window

    window = MarketWindowLoader(
        metrics=getattr(session, "metrics", None),
    ).load(instrument, tf, start, end)
    return _serialize_series(series_from_window(window), limit)


async def _compute_indicator_endpoint_impl(
    session: Any,
    body: IndicatorComputeRequest,
) -> IndicatorComputeResponse:
    """Body of the ``compute_indicator_endpoint`` route (see its docstring)."""
    indicator_id = body.id
    if not indicator_id:
        raise HTTPException(status_code=422, detail="body must include string 'id'")
    params = body.params or {}
    tf = INTERVAL_TIMEFRAME.get(body.interval)
    if tf is None:
        raise HTTPException(status_code=422, detail="unsupported interval")
    instrument = _resolve_instrument(body.exchange, body.symbol)
    # Resolve the id and its params BEFORE reading the lake. A malformed
    # request is malformed whatever the window holds — and the default
    # window (no from/to -> "now minus lookback") often covers no data at
    # all, so validating after the read meant an empty lake answered 200
    # with an empty plot and this 422 was unreachable for the default
    # request shape. Validation is separated from computation because a few
    # indicators (vortex) cannot compute over an empty candle list at all,
    # so "nothing to compute" must not mean "compute nothing". Same order
    # as /seasonality, which already validates first.
    try:
        from tradex_analytics.indicators import validate_indicator_request

        merged_params = validate_indicator_request(indicator_id, params)[1]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    start, end = _window(body.from_utc, body.to_utc)

    # The 20k-bar lake read, candle rebuild, indicator compute and point
    # alignment are the expensive part (CPU + parquet I/O) and run on a
    # worker thread — /ws/stream shares this loop. ``compute_indicator``
    # is a pure function over the candles built in the thread, and the
    # HTTPException raised there propagates through to_thread unchanged.
    def _compute_sync() -> IndicatorComputeResponse:
        bars, _ = _bars_from_datalake(session, instrument, tf, start, end, limit=20000)
        if not bars:
            return IndicatorComputeResponse(
                id=indicator_id, points=[], meta={"source": "none"}
            )

        # Compute over the exact candle list the serialized bars came
        # from, so plot indexes and bar times cannot drift apart.
        try:
            from tradex_analytics.indicators import compute_indicator

            values = compute_indicator(
                indicator_id, _candles_for_bars(instrument, bars), merged_params
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        plot_keys = list(values.keys())
        points: list[dict[str, Any]] = []
        n = max((len(v) for v in values.values()), default=0)
        # Indicators emit None-padded warmups of the input length; align
        # each plot's list tail against the bar list so short outputs map.
        for i in range(n):
            point: dict[str, Any] = {}
            for key in plot_keys:
                series_values = values[key]
                offset = len(series_values) - n
                idx = i + offset
                v = series_values[idx] if 0 <= idx < len(series_values) else None
                point[key] = None if v is None else round(float(v), 10)
            points.append({"time": bars[i]["time"], **point})
        return IndicatorComputeResponse(
            id=indicator_id,
            points=points,
            meta={"source": "datalake", "params": params},
        )

    return await asyncio.to_thread(_compute_sync)


async def _compute_transform_endpoint_impl(
    transform_id: str,
    body: SeriesComputeRequest,
) -> SeriesTransformResponse:
    """Body of the ``compute_transform_endpoint`` route (see its docstring)."""
    bars = body.bars or []
    if not bars:
        raise HTTPException(
            status_code=422, detail="transform requires a non-empty bars array"
        )
    params = body.params or {}

    def _transform_sync() -> list[dict[str, Any]]:
        from tradex_analytics.transforms import compute_transform

        return compute_transform(transform_id, bars, params)

    try:
        result = await asyncio.to_thread(_transform_sync)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return SeriesTransformResponse(id=transform_id, bars=result)


async def _compute_profile_endpoint_impl(
    profile_id: str,
    body: SeriesComputeRequest,
) -> ProfileResponse:
    """Body of the ``compute_profile_endpoint`` route (see its docstring)."""
    bars = body.bars or []
    if not bars:
        raise HTTPException(
            status_code=422, detail="profile requires a non-empty bars array"
        )
    params = body.params or {}

    def _profile_sync() -> Any:
        from tradex_analytics.profiles import compute_profile
        from tradex_analytics.seasonality import compute_seasonality

        if profile_id == "seasonality":
            return compute_seasonality(bars, params)
        return compute_profile(profile_id, bars, params)

    try:
        result = await asyncio.to_thread(_profile_sync)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ProfileResponse(id=profile_id, result=result)


async def _compute_seasonality_endpoint_impl(
    session: Any,
    body: SeasonalityRequest,
    startYear: int | None,
    ignoredMonths: str | None,
    cutoffPercent: float | None,
    tablePosition: str | None,
    tableWidth: float | None,
    tableHeight: float | None,
    showAvg: bool | None,
    showStDev: bool | None,
    showPos: bool | None,
) -> SeasonalityResponse:
    """Body of the ``compute_seasonality_endpoint`` route (see its docstring)."""
    from tradex_analytics.seasonality import (
        compute_seasonality,
        normalize_seasonality_params,
    )

    raw_params = body.params or {}
    merged_raw = dict(raw_params)
    for _key, _val in (
        ("startYear", startYear),
        ("ignoredMonths", ignoredMonths),
        ("cutoffPercent", cutoffPercent),
        ("tablePosition", tablePosition),
        ("tableWidth", tableWidth),
        ("tableHeight", tableHeight),
        ("showAvg", showAvg),
        ("showStDev", showStDev),
        ("showPos", showPos),
    ):
        if _val is not None:
            merged_raw[_key] = _val
    try:
        params = normalize_seasonality_params(merged_raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    tf = INTERVAL_TIMEFRAME.get(body.interval)
    if tf is None:
        raise HTTPException(status_code=422, detail="unsupported interval")
    instrument = _resolve_instrument(body.exchange, body.symbol)
    start, end = _window(body.from_utc, body.to_utc)

    def _seasonality_sync() -> SeasonalityResponse:
        # 20k-bar lake read + seasonality tabulation off the loop.
        bars, _ = _bars_from_datalake(session, instrument, tf, start, end, limit=20000)
        if not bars:
            return SeasonalityResponse(
                table={"rows": [], "options": {}},
                meta={"source": "none", "params": params},
            )
        try:
            table = compute_seasonality(bars, params)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return SeasonalityResponse(
            table=table, meta={"source": "datalake", "params": params}
        )

    return await asyncio.to_thread(_seasonality_sync)


async def _list_strategies_impl() -> StrategiesResponse:
    """Body of the ``list_strategies`` route (see its docstring)."""
    from tradex_strategy.extensions import all_scanners, all_strategies
    from tradex_strategy.extensions import scanners as scanners_pkg

    strategies = [
        {
            "id": type(s).__name__,
            "strategy_id": getattr(s, "strategy_id", ""),
            "version": getattr(s, "version", "1.0.0"),
        }
        for s in all_strategies
    ]
    # Backtestable strategies carry their param schema — name, type and
    # default — so the UI builds editable forms from the response instead of
    # hardcoding each strategy's shape.
    backtestable = [
        {
            "id": name,
            "params": [
                {
                    "name": param,
                    "type": _STRATEGY_PARAM_TYPES[param],
                    "default": _STRATEGY_DEFAULTS[name][param],
                }
                for param in sorted(_STRATEGY_DEFAULTS[name])
            ],
        }
        for name in _STRATEGY_FACTORIES
    ]
    # ScannerDefinition is an anonymous frozen dataclass, so identity
    # lives in the declaring package's __all__ names, not the type.
    name_by_id = {
        id(obj): name
        for name in getattr(scanners_pkg, "__all__", ())
        if (obj := getattr(scanners_pkg, name, None)) is not None
    }
    scanners = [
        {
            "id": name_by_id.get(id(sc), type(sc).__name__),
            "universe_size": len(sc.universe),
            "conditions": [c.name for c in sc.conditions],
            "rank_by": sc.rank_by,
            "limit": sc.limit,
        }
        for sc in all_scanners
    ]
    return StrategiesResponse(
        strategies=strategies,
        scanners=scanners,
        backtestable=backtestable,
    )


async def _run_backtest_impl(body: BacktestRequest) -> BacktestResponse:
    """Body of the ``run_backtest`` route (see its docstring)."""
    import asyncio
    from datetime import timedelta

    symbol = body.symbol
    exchange = body.exchange
    if not symbol:
        raise HTTPException(status_code=422, detail="'symbol' required")
    # One normalization path (domain/timeframe INTERVAL_TO_TIMEFRAME): the
    # table already carries every daily spelling ("1d", "1D", "d", "D"),
    # and Timeframe members compare equal to their string values, so the
    # alias maps straight onto the canonical member — no second lookup.
    raw_interval = body.interval
    tf = INTERVAL_TIMEFRAME.get(raw_interval)
    if tf is None:
        raise HTTPException(status_code=422, detail="unsupported interval")
    instrument = _resolve_instrument(exchange, symbol)
    start, end = _window(body.from_utc, body.to_utc)

    # Validate strategy before the empty-lake early return so unknown names
    # always 422 (scanner validates id first for the same reason).
    strategy = _build_strategy(
        body.strategy,
        instrument,
        body.params or {},
    )

    candles = await asyncio.to_thread(
        _backtest_candles, instrument, tf, start - timedelta(days=1), end
    )
    if not candles:
        # No bars is an error, not a 200 with empty metrics (W1E T3):
        # an empty result here means the lake has nothing for this
        # window, and serving it as a successful empty backtest is
        # indistinguishable from a strategy that simply never traded.
        raise HTTPException(
            status_code=404,
            detail=f"no bars for {exchange}:{symbol} in the requested window",
        )

    engine = _backtest_engine(body.initial_capital)
    try:
        result = await asyncio.to_thread(engine.run, strategy, candles)
    except ValueError as exc:
        # The run overran its capital. The engine raises rather than
        # absorbing it (AC-2); a request whose premise cannot be funded is
        # a bad request, not a server fault, so it is 422 with the same
        # message the operator would see in the engine's log.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # The fail-closed risk gate refuses an unaffordable BUY before the
    # ledger floor can raise, so the run "completes" with every order
    # rejected. A run that never traded because the cash gate denied it is
    # the same unaffordable request: 422, not a flat curve.
    # shortcut: reads the last deny reason off the engine's risk manager;
    # upgrade to a per-reason count if a mixed-reason run must be told apart.
    risk = getattr(engine, "_risk_manager", None)
    if (
        result.num_trades == 0
        and result.num_rejected > 0
        and getattr(risk, "_last_deny_reason", "") == "insufficient_cash"
    ):
        raise HTTPException(
            status_code=422,
            detail="insufficient buying power: the initial capital cannot "
            "pay for the strategy's orders",
        )

    return BacktestResponse(**_backtest_driver_payload(result, candles))


async def _run_scanner_impl(body: ScannerRunRequest) -> ScannerRunResponse:
    """Body of the ``run_scanner`` route (see its docstring)."""
    import asyncio

    from tradex_market_data.market_provider import BulkPrefetchMarketProvider
    from tradex_strategy.core.scanner import (
        ScannerClockUnavailableError,
        ScannerDataUnavailableError,
        ScannerEngine,
        ScannerProviderUnavailableError,
        ScannerRankUnavailableError,
        ScannerUniverseUnavailableError,
    )
    from tradex_strategy.extensions import scanners as scanners_pkg

    scanner_id = body.id
    definition = next(
        (
            obj
            for name in getattr(scanners_pkg, "__all__", ())
            if name == scanner_id
            and (obj := getattr(scanners_pkg, name, None)) is not None
        ),
        None,
    )
    if definition is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown scanner {scanner_id!r}; one of "
            f"{list(getattr(scanners_pkg, '__all__', ()))}",
        )
    window_days = body.window_days
    if not 5 <= window_days <= 120:
        raise HTTPException(status_code=422, detail="window_days must be 5..120")
    # The decision instant, normalized to naive IST wall clock.  This is
    # the one clock the whole scan runs on: the provider window ends
    # here and the engine's anchor is this value, so the data read and
    # the data decided on are the same data.
    decision = _scanner_decision_instant(body.as_of)
    # One multi-symbol read covers every universe partition in a single
    # pass; per-instrument history() then slices memory instead of
    # re-walking Hive partitions 500 times (~100 s -> seconds).
    symbols = list({getattr(i, "symbol") for i in definition.universe})
    try:
        market = await asyncio.to_thread(
            BulkPrefetchMarketProvider,
            symbols,
            decision - timedelta(days=window_days),
            decision,
        )
    except Exception as exc:
        # Provider construction is part of the route's own read, not the
        # caller's request: same 502 as a provider read failing inside
        # the engine (W1E T7; this used to escape as an unhandled 500).
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    engine = ScannerEngine(
        market,
        window_days=window_days,
        as_of=decision,
        require_decision_clock=True,
    )
    try:
        results = await asyncio.to_thread(engine.run, definition)
    except (
        ScannerProviderUnavailableError,
        ScannerUniverseUnavailableError,
    ) as exc:
        # 502 Bad Gateway, deliberately not 422 and not 503.
        #
        # Not 422: the client's request was processable.  It named a
        # registered scanner and a well-formed instant, and the thing that
        # was missing was on this side of the wire — a history read that
        # raised, or a universe that came back empty.  422 is the honest
        # answer only for the window itself being unanswerable (the
        # ``ScannerDataUnavailableError`` arm below), where the instant the
        # caller chose is outside everything recorded.
        #
        # Not 503: this application reserves that status for
        # ``no_session`` / ``live_orders_disabled`` in its error envelope
        # (see ``fastapi_app._STATUS_CODE_MAP``), and this route runs
        # offline over the datalake with no session at all.  Saying
        # "service unavailable" here would claim an outage of the endpoint
        # rather than the failure of one dependency read, and existing
        # clients key off the ``no_session`` code.
        #
        # 502 says what happened: the upstream this route reads from --
        # the market provider, or the universe source — did not give an
        # answer.  Retryable, and nothing about the caller's request needs
        # to change for the retry to be worth making.
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ScannerDataUnavailableError as exc:
        # The window was named and the datalake has nothing in it:
        # an explicit error, not "nothing matched".
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ScannerClockUnavailableError, ScannerRankUnavailableError) as exc:
        # The engine refused to decide/rank on this request's terms
        # (W1E T7): a refusal the caller can act on, answered 422
        # instead of escaping as an unhandled 500.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ScannerRunResponse(
        scanner=scanner_id,
        window_days=window_days,
        # What the scan could actually read.  ``results`` alone cannot say
        # "these 12 names matched" from "12 of 500 names were readable and
        # those 12 matched": one live symbol hides every dead one in a
        # total bar count, so the per-instrument outcome travels with the
        # answer.  Counts are exact; the symbol lists are previews.
        coverage=engine.scan_coverage,
        results=[
            {
                "symbol": r.instrument.symbol,
                "exchange": str(r.instrument.exchange.value),
                "score": r.score,
                "matched": r.matched_conditions,
                "values": r.indicator_values,
                "rank": r.rank,
            }
            for r in results
        ],
    )


def create_chart_router(
    session: Any | None, workspace_db_path: str | Path = ":memory:"
) -> APIRouter:
    """Build the /api/charts router bound to an optional TradingSession."""
    router = APIRouter(prefix="/api", tags=["charts"])

    # ------------------------------------------------------------- indicators

    @router.get(
        "/analytics/indicators",
        response_model=IndicatorCatalogueResponse,

    )
    async def list_indicators() -> IndicatorCatalogueResponse:
        """The whole indicator catalogue: ids, param schemas, plot shapes.

        The frontend builds its indicator menu entirely from this; adding an
        entry to the backend registry is the entire act of shipping an
        indicator to the UI.
        """
        from tradex_analytics.indicators import indicator_catalogue

        indicators = await asyncio.to_thread(indicator_catalogue)
        return IndicatorCatalogueResponse(indicators=indicators)

    @router.post(
        "/analytics/indicators/compute",
        response_model=IndicatorComputeResponse,
    )
    async def compute_indicator_endpoint(
        body: IndicatorComputeRequest,
    ) -> IndicatorComputeResponse:
        """Compute one registered indicator over the SAME bar window the
        chart holds, so returned points are index-aligned with its bars.

        Body: {exchange, symbol, interval, from?, to?, id, params?}.
        Points carry null (never NaN — json.dumps would emit a bare NaN and
        break JSON parsing) wherever the indicator has no value yet.
        """
        return await _compute_indicator_endpoint_impl(session, body)

    @router.post(
        "/analytics/transforms/{transform_id}",
        response_model=SeriesTransformResponse,
    )
    async def compute_transform_endpoint(
        transform_id: str, body: SeriesComputeRequest
    ) -> SeriesTransformResponse:
        """Rebucket a bar window through one series transform (stateless).

        Body: {id, params?, bars: [{time, open, high, low, close, volume}]}.
        No datalake or session is touched — the chart posts its visible
        window and gets the transformed bars back verbatim.
        """
        return await _compute_transform_endpoint_impl(transform_id, body)

    @router.post(
        "/analytics/profiles/{profile_id}",
        response_model=ProfileResponse,
    )
    async def compute_profile_endpoint(
        profile_id: str, body: SeriesComputeRequest
    ) -> ProfileResponse:
        """Compute one profile study (or the seasonality table) over the bar
        window the chart holds (stateless).

        Body: {id, params?, bars: [{time, open, high, low, close, volume}]}.
        Seasonality dispatches to ``compute_seasonality`` (it returns a table,
        not a profile); every other id routes to ``compute_profile``. No
        datalake or session is touched — bars come from the request body.
        """
        return await _compute_profile_endpoint_impl(profile_id, body)

    @router.post(
        "/analytics/seasonality",
        response_model=SeasonalityResponse,
    )
    async def compute_seasonality_endpoint(
        body: SeasonalityRequest,
        startYear: int | None = Query(default=None),
        ignoredMonths: str | None = Query(default=None),
        cutoffPercent: float | None = Query(default=None),
        tablePosition: str | None = Query(default=None),
        tableWidth: float | None = Query(default=None),
        tableHeight: float | None = Query(default=None),
        showAvg: bool | None = Query(default=None),
        showStDev: bool | None = Query(default=None),
        showPos: bool | None = Query(default=None),
    ) -> SeasonalityResponse:
        """Monthly seasonality heatmap over a datalake bar window.

        Body: {exchange, symbol, interval, from?, to?, params?}. ``params``
        accepts the engine's camelCase settings (startYear, cutoffPercent,
        ...) or snake_case; the query params above override the same keys
        when present. Bars come from the parquet datalake (offline, like
        the compute endpoint) already in the {time, close} shape
        ``compute_seasonality`` tabulates. An unknown symbol yields an
        empty table, never a 500.
        """
        return await _compute_seasonality_endpoint_impl(
            session,
            body,
            startYear,
            ignoredMonths,
            cutoffPercent,
            tablePosition,
            tableWidth,
            tableHeight,
            showAvg,
            showStDev,
            showPos,
        )

    # ------------------------------------------------------------------ trading


    # ---------------------------------------------------------------- account


    # ---------------------------------------------------------------- strategies

    @router.get(
        "/analytics/strategies", response_model=StrategiesResponse,
    )
    async def list_strategies() -> StrategiesResponse:
        """Auto-discovered strategies (extensions package) + scanners."""
        return await _list_strategies_impl()

    # ----------------------------------------------------------------- safety


    @router.post(
        "/analytics/backtest",
        response_model=BacktestResponse,
    )
    async def run_backtest(body: BacktestRequest) -> BacktestResponse:
        """Backtest one strategy over a datalake window via BacktestEngine.

        Body: {exchange, symbol, interval, from?, to?, strategy, params?,
        initial_capital?}. The engine is the SAME spine live uses
        (ExecutionEngine + PositionAccountant + fees); this endpoint only wires
        datalake bars into it. Trades come back as chart markers; the equity
        curve as an overlayable line.

        The engine is built by :func:`_backtest_engine`, so fees, slippage and
        the cash gate are always on. A run whose capital cannot pay for a fill
        raises out of the engine and is answered 422 with the typed error
        envelope — the alternative, which is what this route used to do, is a
        200 carrying a curve that flatters the strategy (AC-2).

        The engine grinds the window bar by bar, so ``run`` is handed to a
        worker thread: ``/ws/stream`` shares this event loop, and a backtest
        left on it stalls the live feed for its whole duration.
        """
        return await _run_backtest_impl(body)


    @router.post(
        "/analytics/scanner/run",
        response_model=ScannerRunResponse,
    )
    async def run_scanner(body: ScannerRunRequest) -> ScannerRunResponse:
        """Run one discovered scanner across its universe via ScannerEngine.

        Body: {id, window_days?, as_of?}. The engine is the same one the strategy
        runtime uses; the market provider reads the datalake, so scanning is
        offline and deterministic (no broker calls). The scan is CPU/IO bound
        over every universe partition, so it runs in a worker thread — the
        event loop must stay free for bar streaming while it grinds.

        ``as_of`` is the decision instant: the clock the scan is made at,
        and the end of the provider read window.  It is required — a scan
        with no clock has no "as of", and the old behaviour (a wall-clock
        window that the engine never even received, so every scan read
        nothing and reported a successful empty result) is the defect this
        replaces.

        Three answers, and the status says which one it is:

        * 200 with ``results`` and a ``coverage`` object — the scan ran.
          Coverage states how many instruments were readable, how many held
          no bar, and how many of those held none because a read raised.  An
          empty ``results`` here is the honest "nothing matched", and it is
          only believed because the coverage beside it says the universe was
          actually read.
        * 422 — the named window is one the datalake has nothing in.  The
          caller chose an instant the record cannot answer.
        * 502 — the route's own input failed: a provider read raised, or the
          scanner's universe was empty, so nothing could be read at all.  Not
          the caller's request being wrong, and not this endpoint being
          unavailable; the rationale is at the ``except`` below.
        """
        return await _run_scanner_impl(body)

    # ------------------------------------------------------------------ helpers



    from tradex_interfaces.workspace_store import WorkspaceBlobTooLarge, WorkspaceStore

    workspace = WorkspaceStore(workspace_db_path)

    @router.get("/charts/workspace", response_model=list[WorkspaceSummary])
    async def list_workspaces() -> list[WorkspaceSummary]:
        """Workspace metadata (no blobs): layout ids with revision + updated_at."""
        return await asyncio.to_thread(workspace.list)

    @router.get("/charts/workspace/{layout_id}", response_model=WorkspaceDetail)
    async def get_workspace(layout_id: str) -> WorkspaceDetail:
        _validate_layout_id(layout_id)
        stored = await asyncio.to_thread(workspace.get, layout_id)
        if stored is None:
            raise HTTPException(status_code=404, detail=f"no workspace {layout_id!r}")
        return stored

    @router.put(
        "/charts/workspace/{layout_id}",
        response_model=WorkspacePutResponse,
    )
    async def put_workspace(layout_id: str, body: WorkspacePutBody) -> WorkspacePutResponse:
        _validate_layout_id(layout_id)

        def _put_sync() -> tuple[int, bool, str | None]:
            new_revision, conflicted = workspace.put(
                layout_id, body.data, body.revision, bool(body.force)
            )
            updated_at = None
            if not conflicted:
                stored = workspace.get(layout_id)
                updated_at = stored["updated_at"] if stored is not None else None
            return new_revision, conflicted, updated_at

        try:
            new_revision, conflicted, updated_at = await asyncio.to_thread(_put_sync)
        except WorkspaceBlobTooLarge as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        if conflicted:
            raise HTTPException(
                status_code=409,
                detail={"message": "stale revision", "stored_revision": new_revision},
            )
        return {
            "layout_id": layout_id,
            "revision": new_revision,
            "updated_at": updated_at,
        }

    @router.delete(
        "/charts/workspace/{layout_id}",
        status_code=204,
    )
    async def delete_workspace(layout_id: str) -> None:
        _validate_layout_id(layout_id)
        await asyncio.to_thread(workspace.delete, layout_id)

    return router


# ---------------------------------------------------------------------------
# Serialization helpers (module level: shared by Task 3's compute endpoint)
# ---------------------------------------------------------------------------


def _window(from_utc: int | None, to_utc: int | None) -> tuple[datetime, datetime]:
    """Chart UTC-seconds window -> naive datetimes (interpreted as IST)."""
    ist = IST_ZONE
    for value in (from_utc, to_utc):
        # Seconds, not milliseconds: Date.now() here is year 50,000-odd.
        if value is not None and not 0 <= value < 4_102_444_800:  # 2100-01-01
            raise HTTPException(
                status_code=422, detail="from/to must be UTC seconds before 2100"
            )
    if to_utc is not None:
        end = datetime.fromtimestamp(to_utc, tz=UTC).astimezone(ist).replace(tzinfo=None)
    else:
        end = datetime.now(ist).replace(tzinfo=None)
    if from_utc is not None:
        start = datetime.fromtimestamp(from_utc, tz=UTC).astimezone(ist).replace(tzinfo=None)
    else:
        start = end - _DEFAULT_LOOKBACK
    return start, end


def _candles_for_bars(instrument: Any, bars: list[dict[str, Any]]) -> list[Any]:
    """Rebuild domain Candles from serialized bars (compute path).

    The indicator functions read ``.ohlc.high/.low/.close`` and ``.volume``
    off domain Candles; this rebuilds them from the exact dicts the response
    serves so compute and chart data are index-aligned by construction.
    """
    from tradex_domain import make_candle
    from tradex_domain.enums import Timeframe

    tf = Timeframe.M1  # timeframe label only; indicators never bucket on it
    return [
        make_candle(
            instrument,
            tf,
            open=b["open"],
            high=b["high"],
            low=b["low"],
            close=b["close"],
            volume=int(b.get("volume", 0) or 0),
            timestamp=datetime.fromtimestamp(b["time"], tz=UTC),
        )
        for b in bars
    ]


def _serialize_series(series: Any, limit: int) -> tuple[list[dict[str, Any]], int | None]:
    """HistoricalSeries -> chart Bar dicts + last-closed UTC second.

    Bars arrive oldest-first from resample; truncation keeps the TAIL (the
    most recent ``limit`` bars), which is what a chart wants.
    """
    candles = series.candles[-limit:] if len(series.candles) > limit else series.candles
    bars = [
        {
            "time": _ist_to_utc_seconds(c.timestamp),
            "open": float(c.ohlc.open.value),
            "high": float(c.ohlc.high.value),
            "low": float(c.ohlc.low.value),
            "close": float(c.ohlc.close.value),
            "volume": float(c.volume.value),
        }
        for c in candles
    ]
    last_closed = bars[-1]["time"] if bars else None
    return bars, last_closed  # type: ignore[return-value]
