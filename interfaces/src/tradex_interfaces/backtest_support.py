"""Shared backtest strategy, candle loader, engine, and payload mapping."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from tradex_application.backtest_runs import (
    STRATEGY_DEFAULTS,
    STRATEGY_FACTORIES,
    STRATEGY_PARAM_TYPES,
)
from tradex_domain.constants import DEFAULT_INITIAL_CAPITAL
from tradex_domain.enums import Timeframe
from tradex_domain.timezones import IST_ZONE


def build_strategy(name: str, instrument: Any, params: dict[str, Any]) -> Any:
    """Instantiate a known single-symbol strategy for the backtest endpoint.

    Only strategies whose constructor takes (strategy_id, instrument, **params)
    are exposed here — the same shape the backtest script builds.
    """
    path = STRATEGY_FACTORIES.get(name)
    if path is None:
        raise HTTPException(
            status_code=422,
            detail=f"unknown strategy {name!r}; one of {sorted(STRATEGY_FACTORIES)}",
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

    known = STRATEGY_PARAM_TYPES.keys()
    unknown = set(params) - set(known)
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown params: {sorted(unknown)}")
    clean_params: dict[str, Any] = {}
    allowed = set(STRATEGY_DEFAULTS.get(name, {}).keys())
    for key, value in params.items():
        if key not in allowed:
            continue
        kind = STRATEGY_PARAM_TYPES.get(key)
        if kind is None:
            continue
        clean_params[key] = int(value) if kind == "int" else float(value)
    try:
        return cls(strategy_id=f"{name}_chart", instrument=instrument, **clean_params)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def backtest_candles(instrument: Any, tf: Timeframe, start: datetime, end: datetime) -> list[Any]:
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
BACKTEST_SLIPPAGE_BPS = Decimal("5")


def backtest_engine(initial_capital: Any = None, **limits: Any) -> Any:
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
    capital = (
        Decimal(str(initial_capital)) if initial_capital else DEFAULT_INITIAL_CAPITAL
    )
    # ``limits``: a run spec's risk, sizing and execution policy.
    return build_backtest_engine(BacktestConfig(initial_capital=float(capital)), **limits)



def ist_to_utc_seconds(ts: datetime) -> int:
    """Timestamp -> UTC epoch seconds for the chart.

    Naive input is the datalake contract (IST wall clock), so it is labelled
    IST. Aware input is CONVERTED to IST first (mirroring ``_fill_time``
    below): relabelling an aware stamp would move it by the zone offset —
    09:15Z emitted as 09:15 IST is really 03:45Z.
    """
    if ts.tzinfo is None:
        return int(ts.replace(tzinfo=IST_ZONE).timestamp())
    return int(ts.astimezone(IST_ZONE).timestamp())


def backtest_driver_payload(
    result: Any,
    candles: list[Any],
    *,
    report: bool = False,
    initial_capital: float | None = None,
    intraday: bool = False,
    square_off: bool = False,
    square_off_trigger: Any | None = None,
) -> dict[str, Any]:
    """BacktestResult + candles -> the chart/research wire payload (one mapping).

    Metrics, equity points and fill markers exactly as the chart backtest
    route has always meant them; research runs (T5) and the lake simulator
    driver path (T6) reuse this so every driver-backed route agrees.

    ``report=True`` merges in ``tradex_analytics.build_backtest_report`` (research
    runs only: ``BacktestResponse`` forbids extra top-level keys): the standard
    metrics, ``round_trips``, ``benchmark_curve``, ``drawdown_episodes``,
    ``calendar_summary``, and ``drawdown`` on each equity point.
    ``initial_capital`` defaults to the curve's seed.
    """
    # The engine's curve is the initial-capital seed followed by one
    # mark per candle; drop the seed so point i rides candle i's time.
    # Any other length is not that shape, so tail-align rather than guess.
    curve = result.equity_curve
    if len(curve) == len(candles) + 1:
        curve = curve[1:]
    equity_points = [
        {"time": ist_to_utc_seconds(c.timestamp), "value": float(v)}
        for c, v in zip(candles[len(candles) - len(curve):], curve, strict=False)
    ]
    # Markers come from recorded FILLS (real prices/timestamps from the
    # execution pipeline), not strategy signals — an unfilled or rejected
    # signal has no price to draw. Rejections ride the same list flagged
    # so the chart can render them as error markers.
    trades = [
        {
            "time": ist_to_utc_seconds(f["time"]),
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
    payload: dict[str, Any] = {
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
        # The seed (first equity value) is the capital when none was stated.
        capital = float(initial_capital or (result.equity_curve[0] if result.equity_curve else 0))
        from tradex_analytics import build_backtest_report

        extras = build_backtest_report(
            result,
            equity_points=equity_points,
            bar_times=[c.timestamp for c in candles],
            closes=[float(c.ohlc.close.value) for c in candles],
            capital=capital,
            to_epoch=ist_to_utc_seconds,
            intraday=intraday,
            square_off=square_off,
            square_off_trigger=square_off_trigger,
        )
        payload["metrics"].update(extras.pop("metrics"))
        payload.update(extras)
    return payload


