"""A one-page summary of a stock, computed from stored daily bars.

One call gathers what a reader otherwise asks for in six: where the price is,
how it has done against the index, where it sits in its 52-week range and
against its averages, how much it moves, and what each calendar month has
done. The function is pure (bars in, JSON out) so the figures can be checked
against hand arithmetic. A figure the history is too short for is ``None``,
never an estimate.
"""

from __future__ import annotations

import math
from typing import Any

YEAR = 252  # trading sessions
#: Return periods as (label, sessions back).
PERIODS: tuple[tuple[str, int], ...] = (
    ("1D", 1),
    ("1W", 5),
    ("1M", 21),
    ("3M", 63),
    ("6M", 126),
    ("1Y", YEAR),
)
SMA_LENGTHS = (20, 50, 200)
SEASONALITY_YEARS = 5


def _pct(now: float, then: float | None) -> float | None:
    return round((now / then - 1) * 100, 2) if then else None


def _sma(closes: list[float], length: int, at: int) -> float | None:
    """Mean of the ``length`` closes ending at index ``at`` (inclusive)."""
    if at + 1 < length:
        return None
    return sum(closes[at + 1 - length : at + 1]) / length


def _close_on_or_before(days: list[str], closes: list[float], day: str) -> float | None:
    """The close of the last session not after ``day`` (ISO dates sort as text)."""
    found = None
    for d, c in zip(days, closes, strict=True):
        if d > day:
            break
        found = c
    return found


def _returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]


def _max_drawdown(days: list[str], closes: list[float]) -> dict[str, Any] | None:
    if len(closes) < 2:
        return None
    peak, peak_day = closes[0], days[0]
    worst: dict[str, Any] = {"pct": 0.0, "peak": days[0], "trough": days[0]}
    for day, close in zip(days, closes, strict=True):
        if close > peak:
            peak, peak_day = close, day
        drop = (close / peak - 1) * 100
        if drop < worst["pct"]:
            worst = {"pct": round(drop, 2), "peak": peak_day, "trough": day}
    return worst


def _beta(
    days: list[str], closes: list[float], bench_days: list[str], bench_closes: list[float]
) -> float | None:
    """Slope of the stock's daily return on the index's, over sessions both have."""
    bench = dict(zip(bench_days, bench_closes, strict=True))
    pairs = [(c, bench[d]) for d, c in zip(days, closes, strict=True) if d in bench]
    if len(pairs) < 61:
        return None
    xs = _returns([b for _, b in pairs])
    ys = _returns([s for s, _ in pairs])
    if len(xs) != len(ys):
        return None
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    var = sum((x - mx) ** 2 for x in xs)
    if var == 0:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / var, 2)


def _seasonality(days: list[str], closes: list[float]) -> dict[str, Any]:
    """Each calendar month's return by year: month-end close over the prior month-end."""
    month_end: dict[tuple[int, int], float] = {}
    for day, close in zip(days, closes, strict=True):
        month_end[(int(day[:4]), int(day[5:7]))] = close  # the last one written wins
    keys = sorted(month_end)
    grid: dict[int, list[float | None]] = {}
    for prev, cur in zip(keys, keys[1:], strict=False):
        consecutive = (prev[0] * 12 + prev[1]) + 1 == cur[0] * 12 + cur[1]
        if consecutive:
            grid.setdefault(cur[0], [None] * 12)[cur[1] - 1] = _pct(month_end[cur], month_end[prev])
    years = sorted(grid)[-SEASONALITY_YEARS:]
    rows = [grid[y] for y in years]
    average: list[float | None] = []
    for m in range(12):
        seen = [r[m] for r in rows if r[m] is not None]
        average.append(round(sum(seen) / len(seen), 2) if seen else None)
    return {"years": years, "rows": rows, "average": average}


def build_tear_sheet(
    symbol: str,
    bars: list[dict[str, Any]],
    bench_bars: list[dict[str, Any]],
    *,
    exchange: str = "NSE",
    benchmark: str = "NIFTY",
    company: str | None = None,
    sector: str | None = None,
) -> dict[str, Any]:
    """The tear sheet for ``symbol`` from ascending daily ``bars`` and index bars."""
    if len(bars) < 2:
        return {
            "ok": False,
            "error": "not_enough_history",
            "detail": f"{symbol} has {len(bars)} stored daily bars; a tear sheet needs at least 2",
        }
    days = [str(b["timestamp"])[:10] for b in bars]
    closes = [float(b["close"]) for b in bars]
    bench_days = [str(b["timestamp"])[:10] for b in bench_bars]
    bench_closes = [float(b["close"]) for b in bench_bars]
    last, last_day, n = closes[-1], days[-1], len(bars)
    bench_last = _close_on_or_before(bench_days, bench_closes, last_day)

    def versus(ref_day: str, ref_close: float) -> dict[str, Any]:
        bench_ref = _close_on_or_before(bench_days, bench_closes, ref_day)
        return {
            "stock_pct": _pct(last, ref_close),
            "benchmark_pct": _pct(bench_last, bench_ref) if bench_last else None,
            "since": ref_day,
        }

    returns: list[dict[str, Any]] = []
    for label, back in PERIODS:
        if n > back:
            returns.append({"period": label, **versus(days[-1 - back], closes[-1 - back])})
        else:
            returns.append({"period": label, "stock_pct": None, "benchmark_pct": None, "since": None})
    prior_year = [i for i, d in enumerate(days) if d[:4] < last_day[:4]]
    if prior_year:
        i = prior_year[-1]
        returns.append({"period": "YTD", **versus(days[i], closes[i])})

    year = bars[-YEAR:]
    year_days, year_closes = days[-YEAR:], closes[-YEAR:]
    hi = max(year, key=lambda b: float(b["high"]))
    lo = min(year, key=lambda b: float(b["low"]))
    hi_v, lo_v = float(hi["high"]), float(lo["low"])
    span = hi_v - lo_v

    trend = []
    for length in SMA_LENGTHS:
        value = _sma(closes, length, n - 1)
        trend.append(
            {
                "label": f"SMA {length}",
                "value": round(value, 2) if value is not None else None,
                "gap_pct": _pct(last, value),
            }
        )

    daily = _returns(year_closes)
    vol = None
    if len(daily) >= 20:
        mean = sum(daily) / len(daily)
        vol = round(math.sqrt(sum((r - mean) ** 2 for r in daily) / (len(daily) - 1) * YEAR) * 100, 2)
    true_ranges = [
        max(
            float(b["high"]) - float(b["low"]),
            abs(float(b["high"]) - closes[i - 1]),
            abs(float(b["low"]) - closes[i - 1]),
        )
        for i, b in enumerate(bars)
        if i >= max(1, n - 14)
    ]
    atr_pct = round(sum(true_ranges) / len(true_ranges) / last * 100, 2) if true_ranges else None

    volumes = [float(b["volume"]) for b in bars]
    prior_20 = volumes[-21:-1]
    avg_20 = sum(prior_20) / len(prior_20) if prior_20 else None

    chart = []
    for i in range(max(0, n - YEAR), n):
        sma50, sma200 = _sma(closes, 50, i), _sma(closes, 200, i)
        chart.append(
            {
                "date": days[i],
                "open": float(bars[i]["open"]),
                "high": float(bars[i]["high"]),
                "low": float(bars[i]["low"]),
                "close": closes[i],
                "volume": volumes[i],
                "sma50": round(sma50, 2) if sma50 is not None else None,
                "sma200": round(sma200, 2) if sma200 is not None else None,
            }
        )

    return {
        "ok": True,
        "view": "stock_tear_sheet",
        "symbol": symbol,
        "exchange": exchange,
        "company": company,
        "sector": sector,
        "benchmark": benchmark,
        "source": "datalake",
        "as_of": last_day,
        "coverage": {"first": days[0], "last": last_day, "sessions": n},
        "price": {
            "close": last,
            "prev_close": closes[-2],
            "change_pct": _pct(last, closes[-2]),
            "open": float(bars[-1]["open"]),
            "high": float(bars[-1]["high"]),
            "low": float(bars[-1]["low"]),
            "volume": volumes[-1],
        },
        "returns": returns,
        "range_52w": {
            "sessions": len(year),
            "low": lo_v,
            "low_date": str(lo["timestamp"])[:10],
            "high": hi_v,
            "high_date": str(hi["timestamp"])[:10],
            "position_pct": round((last - lo_v) / span * 100, 1) if span > 0 else None,
            "from_high_pct": _pct(last, hi_v),
        },
        "trend": trend,
        "risk": {
            "annual_volatility_pct": vol,
            "atr_14_pct": atr_pct,
            "max_drawdown_1y": _max_drawdown(year_days, year_closes),
            "beta_1y": _beta(year_days, year_closes, bench_days, bench_closes),
        },
        "volume": {
            "last": volumes[-1],
            "average_20d": round(avg_20) if avg_20 else None,
            "ratio": round(volumes[-1] / avg_20, 2) if avg_20 else None,
        },
        "seasonality": _seasonality(days, closes),
        # Last, and the only long list: a size-capped copy of this result trims here.
        "chart": chart,
    }


__all__ = ["PERIODS", "build_tear_sheet"]
