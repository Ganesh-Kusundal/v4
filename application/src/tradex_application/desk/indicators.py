"""Pure intraday indicator math (port of ``intradayIndicators.ts``).

No fetch, no wall clock: ``now_minutes_ist`` is an argument. Bars carry an ISO
IST wall-clock ``time`` string, as the Node ``IntradayBar`` does. One
implementation each; the duplicates in ``intradayAnalytics.ts`` are not ported
(the fixture matches this family).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from tradex_application.desk._num import to_fixed

SESSION_OPEN_MINUTES = 555  # 09:15 IST
SESSION_MINUTES = 375  # 09:15-15:30 IST


@dataclass(frozen=True, slots=True)
class Bar:
    time: str  # "YYYY-MM-DDTHH:MM:SS" IST
    open: float
    high: float
    low: float
    close: float
    volume: float


def _minute(b: Bar) -> int:
    return int(b.time[11:13]) * 60 + int(b.time[14:16])


def _vol(b: Bar) -> float:
    return max(0.0, b.volume)


def session_vwap(bars: list[Bar]) -> list[float | None]:
    out: list[float | None] = []
    day: str | None = None
    cum_v = cum_tv = 0.0
    for b in bars:
        if b.time[:10] != day:
            day, cum_v, cum_tv = b.time[:10], 0.0, 0.0
        v = _vol(b)
        cum_v += v
        cum_tv += (b.high + b.low + b.close) / 3 * v
        out.append(to_fixed(cum_tv / cum_v, 4) if cum_v > 0 else None)
    return out


def opening_range(
    bars: list[Bar], timeframe: Literal["5m", "15m"]
) -> tuple[float | None, float | None, bool]:
    """(high, low, complete). Incomplete is unknown (None), never silently shifted."""
    incomplete = (None, None, False)
    if not bars or _minute(bars[0]) != SESSION_OPEN_MINUTES:
        return incomplete
    if timeframe == "15m":
        return (bars[0].high, bars[0].low, True)
    window = []
    for m in (SESSION_OPEN_MINUTES, SESSION_OPEN_MINUTES + 5, SESSION_OPEN_MINUTES + 10):
        found = next((b for b in bars if _minute(b) == m), None)
        if found is None:
            return incomplete
        window.append(found)
    return (max(b.high for b in window), min(b.low for b in window), True)


def wilder_atr(bars: list[Bar], period: int = 14) -> float | None:
    if period <= 0 or len(bars) < period:
        return None
    trs = [
        b.high - b.low
        if i == 0
        else max(b.high - b.low, abs(b.high - bars[i - 1].close), abs(b.low - bars[i - 1].close))
        for i, b in enumerate(bars)
    ]
    prev = sum(trs[:period]) / period
    for tr in trs[period:]:
        prev = (prev * (period - 1) + tr) / period
    return prev


@dataclass(frozen=True, slots=True)
class VolumePace:
    ratio: float | None  # None = unknown (expected volume zero), never 0
    method: Literal["same-minutes", "elapsed-fraction"]
    elapsed_minutes: int


def volume_pace(
    today: list[Bar], prior_sessions: list[list[Bar]], avg_daily_volume: float, now_minutes_ist: int
) -> VolumePace:
    elapsed = max(0, min(SESSION_MINUTES, now_minutes_ist - SESSION_OPEN_MINUTES))
    traded = sum(_vol(b) for b in today)
    end = SESSION_OPEN_MINUTES + elapsed
    prior = [_vol(b) for s in prior_sessions for b in s if SESSION_OPEN_MINUTES <= _minute(b) < end]
    if prior:
        total = sum(prior)
        return VolumePace(traded / total if total > 0 else None, "same-minutes", elapsed)
    expected = max(0.0, avg_daily_volume) * elapsed / SESSION_MINUTES
    return VolumePace(traded / expected if expected > 0 else None, "elapsed-fraction", elapsed)


def ols_beta(stock: list[float], bench: list[float]) -> tuple[float | None, int]:
    """(beta, return-pair count). None under 30 pairs or zero benchmark variance."""
    sr: list[float] = []
    br: list[float] = []
    for i in range(1, min(len(stock), len(bench))):
        if not (stock[i - 1] > 0 and bench[i - 1] > 0):
            continue
        sr.append((stock[i] - stock[i - 1]) / stock[i - 1])
        br.append((bench[i] - bench[i - 1]) / bench[i - 1])
    n = len(sr)
    if n < 30:
        return None, n
    ms, mb = sum(sr) / n, sum(br) / n
    cov = sum((s - ms) * (b - mb) for s, b in zip(sr, br, strict=True))
    var = sum((b - mb) ** 2 for b in br)
    if not (var > 0 and math.isfinite(var)):
        return None, n
    beta = cov / var
    return (beta if math.isfinite(beta) else None), n
