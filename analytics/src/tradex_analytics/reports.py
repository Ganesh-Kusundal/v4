"""Performance reports — analytics for trading performance."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from tradex_domain.timezones import IST_ZONE
from tradex_domain.utils import q2

NumericValue = float | Decimal

# Annualisation basis. Every Sharpe, volatility, Sortino, Calmar and
# annualised-return figure the platform produces is scaled by these, so they
# live here once and are imported elsewhere rather than restated.
#   TRADING_DAYS_PER_YEAR: ~252 NYSE/NSE trading sessions per calendar year.
#   SESSION_MINUTES_PER_DAY: 375 NSE minutes per session (6h15m, 09:15-15:30).
# Changing either changes every annualised metric, so treat as fixed.
TRADING_DAYS_PER_YEAR: int = 252
SESSION_MINUTES_PER_DAY: int = 375

__all__ = [
    "SESSION_MINUTES_PER_DAY",
    "TRADING_DAYS_PER_YEAR",
    "calendar_pnl_breakdown",
    "calmar_ratio",
    "drawdown_durations_days",
    "max_drawdown",
    "max_drawdown_amount",
    "recovery_factor",
    "sharpe_ratio",
    "sortino_ratio",
    "tearsheet",
    "total_return",
]


def _to_float(value: NumericValue) -> float:
    """Convert Decimal or float to float."""
    if isinstance(value, Decimal):
        return float(value)
    return value


def _periods_per_year(frequency: str) -> int:
    """Periods per year for annualisation — ponytail: NSE 375 min/day.

    Derived from :data:`TRADING_DAYS_PER_YEAR` and
    :data:`SESSION_MINUTES_PER_DAY`; sub-daily bars multiply the day count by
    the bars per session (375 / bar-minutes). Unknown frequencies fall back to
    the daily count.
    """
    days = TRADING_DAYS_PER_YEAR
    minutes = SESSION_MINUTES_PER_DAY
    f = str(frequency).lower().strip()
    mapping: dict[str, int] = {
        "daily": days,
        "1d": days,
        "d1": days,
        "1w": 52,
        "w1": 52,
        "weekly": 52,
        "hour": int(days * (minutes / 60)),  # 375/60
        "1h": int(days * (minutes / 60)),
        "h1": int(days * (minutes / 60)),
        "60m": int(days * (minutes / 60)),
        "30m": int(days * (minutes / 30)),
        "m30": int(days * (minutes / 30)),
        "15m": int(days * (minutes / 15)),
        "m15": int(days * (minutes / 15)),
        "5m": int(days * (minutes / 5)),
        "m5": int(days * (minutes / 5)),
        "1m": int(days * minutes),
        "m1": int(days * minutes),
    }
    return mapping.get(f, TRADING_DAYS_PER_YEAR)


def periods_per_year(frequency: str) -> int:
    """Public annualisation factor for a bar frequency.

    A thin public wrapper over the canonical frequency map, so a caller that
    needs to annualise its own series (e.g. volatility, Calmar) reads the same
    periods the Sharpe/Sortino ratios use rather than re-deriving the mapping.
    """
    return _periods_per_year(frequency)


def sharpe_ratio(
    returns: list,
    risk_free_rate: float = 0.0,
    frequency: str = "daily",
) -> float:
    """Calculate Sharpe Ratio.

    Args:
        returns: List of returns (Decimal or float)
        risk_free_rate: Risk-free rate (annualized, default: 0.0)
        frequency: Bar frequency for annualisation (e.g. "daily", "1m", "hour").
            Ponytail: accepts Timeframe-inferred strings; defaults to daily.

    Returns:
        Sharpe ratio (annualized)
    """
    # ponytail: allow frequency as second positional arg (sharpe_ratio(rets, "1m"))
    if isinstance(risk_free_rate, str):
        frequency = risk_free_rate
        risk_free_rate = 0.0
    if not returns:
        return 0.0

    floats = [_to_float(r) for r in returns]
    n = len(floats)

    if n < 2:
        return 0.0

    # Mean return
    mean_return = sum(floats) / n

    # Standard deviation
    variance = sum((r - mean_return) ** 2 for r in floats) / (n - 1)
    std_dev = math.sqrt(variance) if variance > 0 else 0.0

    if std_dev == 0:
        return 0.0

    periods = _periods_per_year(frequency)
    annualized_return = mean_return * periods
    annualized_std = std_dev * math.sqrt(periods)

    return (annualized_return - risk_free_rate) / annualized_std


def sortino_ratio(
    returns: list,
    risk_free_rate: float = 0.0,
    frequency: str = "daily",
) -> float:
    """Calculate the Sortino Ratio (annualized).

    Same numerator as :func:`sharpe_ratio`, but the denominator is downside
    deviation about a zero minimum-acceptable-return, so upside volatility is
    not penalised. Returns ``0.0`` when there is no downside at all (a
    perfectly monotonic winner has no downside risk to divide by).

    Args:
        returns: List of returns (Decimal or float)
        risk_free_rate: Risk-free rate (annualized, default: 0.0)
        frequency: Bar frequency for annualisation (e.g. "daily", "1m").
    """
    # ponytail: mirror sharpe_ratio's positional-frequency shorthand.
    if isinstance(risk_free_rate, str):
        frequency = risk_free_rate
        risk_free_rate = 0.0
    if not returns:
        return 0.0

    floats = [_to_float(r) for r in returns]
    n = len(floats)
    if n < 2:
        return 0.0

    periods = _periods_per_year(frequency)
    annualized_return = (sum(floats) / n) * periods

    downside = [r for r in floats if r < 0]
    if not downside:
        return 0.0

    # Downside deviation divides by n (total periods), not len(downside) —
    # the periods without a loss still count as periods with no downside.
    downside_dev = math.sqrt(sum(r * r for r in downside) / n) * math.sqrt(periods)
    if downside_dev == 0:
        return 0.0

    return (annualized_return - risk_free_rate) / downside_dev


def max_drawdown(equity_curve: list) -> float:
    """Calculate maximum drawdown from equity curve.

    Args:
        equity_curve: List of equity values (Decimal or float)

    Returns:
        Maximum drawdown as a negative percentage
    """
    if not equity_curve:
        return 0.0

    floats = [_to_float(e) for e in equity_curve]

    if len(floats) < 2:
        return 0.0

    peak = floats[0]
    max_dd = 0.0

    for value in floats:
        if value > peak:
            peak = value
        drawdown = (value - peak) / peak if peak > 0 else 0.0
        if drawdown < max_dd:
            max_dd = drawdown

    return max_dd


def max_drawdown_amount(equity_curve: Sequence[NumericValue]) -> float:
    """Calculate the largest peak-to-trough decline in currency units (>= 0.0)."""
    if len(equity_curve) < 2:
        return 0.0

    floats = [float(_to_float(e)) for e in equity_curve]
    peak = floats[0]
    max_drop = 0.0
    for value in floats:
        if value > peak:
            peak = value
        drop = peak - value
        if drop > max_drop:
            max_drop = drop
    return max_drop


def recovery_factor(
    net_profit: NumericValue,
    equity_curve: Sequence[NumericValue],
) -> float | None:
    """Return net profit divided by currency max drawdown, or ``None`` if undefined."""
    dd_amt = max_drawdown_amount(equity_curve)
    if dd_amt <= 0.0 or not math.isfinite(dd_amt):
        return None
    profit = float(net_profit)
    if not math.isfinite(profit):
        return None
    return profit / dd_amt


def calmar_ratio(cagr_value: float | None, max_dd: float) -> float | None:
    """Return CAGR divided by ``abs(max_dd)``, or ``None`` when undefined."""
    if cagr_value is None or not math.isfinite(cagr_value):
        return None
    dd = abs(float(max_dd))
    if dd == 0.0 or not math.isfinite(dd):
        return None
    return float(cagr_value) / dd


def _delta_days(start: Any, end: Any) -> float:
    if isinstance(start, datetime) and isinstance(end, datetime):
        return (end - start).total_seconds() / 86400.0
    start_s = start.timestamp() if isinstance(start, datetime) else float(start)
    end_s = end.timestamp() if isinstance(end, datetime) else float(end)
    return (end_s - start_s) / 86400.0


def drawdown_durations_days(
    points: Sequence[Mapping[str, Any]],
) -> dict[str, float | None]:
    """Compute average and max drawdown episode durations in calendar days.

    Accepts equity points ``[{"time": epoch_sec_or_datetime, "value": float}, ...]``.
    ``avg_drawdown_duration_days`` averages recovered episodes only (``None`` if
    none recovered); ``max_drawdown_duration_days`` covers all episodes including
    an open trailing episode measured to ``points[-1]["time"]`` (``None`` if no
    episodes). Returns both ``None`` for empty, single-point, non-positive, or
    non-finite inputs.
    """
    empty: dict[str, float | None] = {
        "avg_drawdown_duration_days": None,
        "max_drawdown_duration_days": None,
    }
    if len(points) < 2:
        return empty

    values: list[float] = []
    times: list[Any] = []
    for p in points:
        val = float(_to_float(p["value"]))
        t = p["time"]
        if not math.isfinite(val) or val <= 0.0:
            return empty
        if isinstance(t, bool) or not isinstance(t, (int, float, datetime)):
            return empty
        if isinstance(t, (int, float)) and not math.isfinite(float(t)):
            return empty
        values.append(val)
        times.append(t)

    episodes = drawdown_episodes(values)["episodes"]
    if not episodes:
        return empty

    recovered_days: list[float] = []
    all_days: list[float] = []
    for ep in episodes:
        end_time = times[ep["recovery_index"]] if ep["recovered"] else times[-1]
        dur = _delta_days(times[ep["peak_index"]], end_time)
        if not math.isfinite(dur):
            return empty
        all_days.append(dur)
        if ep["recovered"]:
            recovered_days.append(dur)

    return {
        "avg_drawdown_duration_days": (
            sum(recovered_days) / len(recovered_days) if recovered_days else None
        ),
        "max_drawdown_duration_days": max(all_days),
    }


def drawdown_episodes(equity_curve: Sequence[float]) -> dict[str, Any]:
    """Decompose an equity curve into discrete drawdown episodes + aggregates.

    An *episode* is one peak-to-recovery decline. Ported from Vibe-Trading's
    ``drawdown_distribution_analysis`` (MIT) into a pure-Python, dependency-free
    form so a live/backtest loop can build the same risk-x-ray without pandas.

    Args:
        equity_curve: Equity/wealth values (Decimal or float), strictly positive.

    Returns:
        dict with ``max_drawdown`` (positive fraction), ``max_drawdown_duration``
        (bars), ``avg_drawdown_depth``, ``avg_drawdown_duration``, ``ulcer_index``
        (RMS drawdown), ``pain_index`` (mean drawdown), ``episode_count``, and
        ``episodes`` — each ``{peak_index, trough_index, recovery_index,
        max_depth, duration, recovered}``.

    Raises:
        ValueError: if the curve is empty or any value is not strictly positive.
    """
    values = [_to_float(e) for e in equity_curve]
    if not values:
        raise ValueError("equity_curve is empty")
    if any(v <= 0 for v in values):
        raise ValueError("equity_curve must be strictly positive")

    n = len(values)
    # Per-bar drawdown fraction (positive): 1 - value / running_peak.
    dd = [0.0] * n
    running_peak = values[0]
    for i, value in enumerate(values):
        if value > running_peak:
            running_peak = value
        dd[i] = 1.0 - value / running_peak if running_peak > 0 else 0.0

    episodes: list[dict] = []
    in_drawdown = False
    peak_idx = 0
    trough_idx = 0
    max_depth = 0.0
    for i in range(n):
        if values[i] >= values[peak_idx]:
            if in_drawdown:
                episodes.append(
                    {
                        "peak_index": peak_idx,
                        "trough_index": trough_idx,
                        "recovery_index": i,
                        "max_depth": max_depth,
                        "duration": i - peak_idx,
                        "recovered": True,
                    }
                )
                in_drawdown = False
            peak_idx = i
            trough_idx = i
            max_depth = 0.0
        else:
            in_drawdown = True
            if dd[i] > max_depth:
                max_depth = dd[i]
                trough_idx = i
    if in_drawdown:
        episodes.append(
            {
                "peak_index": peak_idx,
                "trough_index": trough_idx,
                "recovery_index": None,
                "max_depth": max_depth,
                "duration": (n - 1) - peak_idx,
                "recovered": False,
            }
        )

    depths = [e["max_depth"] for e in episodes]
    durations = [e["duration"] for e in episodes]
    return {
        "max_drawdown": max(depths) if depths else 0.0,
        "max_drawdown_duration": max(durations) if durations else 0,
        "avg_drawdown_depth": sum(depths) / len(depths) if depths else 0.0,
        "avg_drawdown_duration": sum(durations) / len(durations) if durations else 0.0,
        "ulcer_index": (sum(d * d for d in dd) / n) ** 0.5,
        "pain_index": sum(dd) / n,
        "episode_count": len(episodes),
        "episodes": episodes,
    }


def _to_finite_decimal(raw: Any) -> Decimal | None:
    """Convert a finite numeric value (int, float, Decimal) to Decimal."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if not isinstance(raw, (int, float)):
        return None
    if isinstance(raw, float) and not math.isfinite(raw):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _to_ist_datetime(raw: Any) -> datetime | None:
    """Convert epoch seconds or a datetime into an IST-aware datetime."""
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            return raw.replace(tzinfo=IST_ZONE)
        return raw.astimezone(IST_ZONE)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    ts = float(raw)
    if not math.isfinite(ts):
        return None
    try:
        return datetime.fromtimestamp(ts, tz=IST_ZONE)
    except (OverflowError, OSError, ValueError):
        return None


def calendar_pnl_breakdown(
    equity_points: Sequence[Mapping[str, Any]],
    *,
    initial_capital: float,
) -> dict[str, dict[str, Any] | None]:
    """Identify best year, best month, and worst month P&L on IST calendar boundaries.

    Each period's P&L is ``period_end_equity - equity_entering_period``, using
    ``initial_capital`` for the first period and the preceding observed period's
    closing equity thereafter. Returns all ``None`` values when
    *equity_points* is empty or contains non-finite / invalid entries.
    """
    empty: dict[str, dict[str, Any] | None] = {
        "best_year": None,
        "best_month": None,
        "worst_month": None,
    }
    start_equity = _to_finite_decimal(initial_capital)
    if not equity_points or start_equity is None:
        return empty

    parsed: list[tuple[datetime, Decimal]] = []
    for p in equity_points:
        dt = _to_ist_datetime(p["time"])
        value = _to_finite_decimal(p["value"])
        if dt is None or value is None:
            return empty
        parsed.append((dt, value))

    parsed.sort(key=lambda item: item[0])

    year_ends: dict[str, Decimal] = {}
    month_ends: dict[str, Decimal] = {}
    for dt, value in parsed:
        year_ends[f"{dt.year:04d}"] = value
        month_ends[f"{dt.year:04d}-{dt.month:02d}"] = value

    def _period_deltas(ends: dict[str, Decimal]) -> list[dict[str, Any]]:
        prev = start_equity
        deltas: list[dict[str, Any]] = []
        for period, end_equity in ends.items():
            delta = q2(end_equity - prev)
            deltas.append({"period": period, "pnl": float(delta)})
            prev = end_equity
        return deltas

    year_deltas = _period_deltas(year_ends)
    month_deltas = _period_deltas(month_ends)
    return {
        "best_year": max(year_deltas, key=lambda b: b["pnl"]),
        "best_month": max(month_deltas, key=lambda b: b["pnl"]),
        "worst_month": min(month_deltas, key=lambda b: b["pnl"]),
    }


def total_return(equity_curve: list) -> float:
    """Calculate total return from equity curve.

    Args:
        equity_curve: List of equity values (Decimal or float)

    Returns:
        Total return as a percentage
    """
    if not equity_curve:
        return 0.0

    floats = [_to_float(e) for e in equity_curve]

    if len(floats) < 2:
        return 0.0

    initial = floats[0]
    final = floats[-1]

    if initial == 0:
        return 0.0

    return (final - initial) / initial


def buy_and_hold(closes: Sequence[float], capital: float) -> list[float]:
    """The benchmark curve: *capital* invested at the first close, marked at each close.

    Empty without a usable (non-zero) first close.
    """
    if not closes or not closes[0]:
        return []
    return [capital * c / closes[0] for c in closes]


def cagr(total_return: float, days: float) -> float | None:
    """Annualised return over *days* calendar days; ``None`` under 30 (it would mislead)."""
    if days < 30 or total_return <= -1:
        return None
    return (1 + total_return) ** (365 / days) - 1


def tearsheet(returns: Sequence[float] | None = None) -> dict[str, Any]:
    """Generate a comprehensive performance tearsheet.

    Parameters
    ----------
    returns : Sequence[float] | None
        Series of returns. If None, uses internal data.

    Returns
    -------
    dict[str, Any]
        Performance metrics dictionary.

    Notes
    -----
    ``calmar_ratio`` returns ``None`` for series under 30 days or with zero
    drawdown; the tearsheet maps that ``None`` to ``0.0`` (matching
    ``BacktestResult.calmar``). The CAGR horizon is ``len(returns)`` bars —
    bars treated as days.
    """
    if returns is None or len(returns) == 0:
        return {
            "total_return": 0.0,
            "sharpe_ratio": 0.0,
            "max_drawdown": 0.0,
            "volatility": 0.0,
            "sortino_ratio": 0.0,
            "calmar_ratio": 0.0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "num_trades": 0,
        }

    ret_list = list(returns)

    equity_curve = [1.0]
    for r in ret_list:
        equity_curve.append(equity_curve[-1] * (1.0 + r))

    tr = total_return(equity_curve)
    sr = sharpe_ratio(ret_list)
    md = max_drawdown(equity_curve)

    mean_r = sum(ret_list) / len(ret_list) if ret_list else 0
    var_r = sum((r - mean_r) ** 2 for r in ret_list) / max(len(ret_list) - 1, 1)
    vol = math.sqrt(var_r * TRADING_DAYS_PER_YEAR)

    # Canonical ratios — one definition each, so the tearsheet cannot drift
    # from the standalone Sortino/Calmar a caller computes for the same series.
    sortino = sortino_ratio(ret_list)

    calmar_value = calmar_ratio(cagr(tr, len(ret_list)), md)
    calmar = 0.0 if calmar_value is None else calmar_value

    wins = sum(1 for r in ret_list if r > 0)
    win_rate = wins / len(ret_list) if ret_list else 0.0

    gross_profit = sum(r for r in ret_list if r > 0)
    gross_loss = abs(sum(r for r in ret_list if r < 0))
    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0
        else float("inf") if gross_profit > 0 else 0.0
    )

    return {
        "total_return": tr,
        "sharpe_ratio": sr,
        "max_drawdown": md,
        "volatility": vol,
        "sortino_ratio": sortino,
        "calmar_ratio": calmar,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "num_trades": len(ret_list),
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
    }


