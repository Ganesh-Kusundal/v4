"""One stock's session, measured the way the desk measures a candidate.

The VWAP status, opening range, breakout volume, volume pace, ATR and beta
come from ``tradex_application.desk``: this module gathers them from stored
bars and adds only plain differences (gap, day change, spread to the index).
Pure: bars in, JSON out. It reads no quote, order book or news, and the result
says so. A figure the bars cannot give is ``None``, never an estimate.
"""

from __future__ import annotations

from typing import Any

from tradex_application.desk.candidate import (
    BREAKOUT_VOLUME_MULTIPLE,
    CHASING_THRESHOLD_PCT,
    RS_THRESHOLD_PCT,
    VWAP_ABOVE,
    VWAP_BELOW,
    compute_session_vwap_orb,
    daily_atr14_mean,
    legacy_ols_beta,
    prev_session_close,
)
from tradex_application.desk.indicators import (
    SESSION_MINUTES,
    SESSION_OPEN_MINUTES,
    Bar,
    ols_beta,
    opening_range,
    session_vwap,
    volume_pace,
)

BAR_MINUTES = 5
_CLOSE = SESSION_OPEN_MINUTES + SESSION_MINUTES  # 15:30
#: What a candidate import also reads, and this lake-only view does not.
NOT_MEASURED = ("live quote", "order book", "news", "trading restrictions")


def _bars(records: list[dict[str, Any]]) -> list[Bar]:
    bars = [
        Bar(
            str(r["timestamp"])[:19].replace(" ", "T"),
            float(r["open"]),
            float(r["high"]),
            float(r["low"]),
            float(r["close"]),
            float(r["volume"]),
        )
        for r in records
    ]
    return sorted(bars, key=lambda b: b.time)


def _minute(b: Bar) -> int:
    return int(b.time[11:13]) * 60 + int(b.time[14:16])


def _pct(now: float, then: float | None) -> float | None:
    return round((now - then) / then * 100, 2) if then else None


def _r2(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def build_intraday_edge(
    symbol: str,
    intraday: list[dict[str, Any]],
    daily: list[dict[str, Any]],
    bench_daily: list[dict[str, Any]],
    *,
    exchange: str = "NSE",
    benchmark: str = "NIFTY",
    sector: str | None = None,
    session_date: str | None = None,
) -> dict[str, Any]:
    """Measure one session from 5-minute bars; the last stored one by default."""
    head = {"view": "intraday_edge", "symbol": symbol, "exchange": exchange}
    bars = [b for b in _bars(intraday) if SESSION_OPEN_MINUTES <= _minute(b) <= _CLOSE]
    days = sorted({b.time[:10] for b in bars})
    day = session_date or (days[-1] if days else None)
    if day not in days:
        return {
            **head,
            "ok": False,
            "error": "no_session_bars",
            "detail": f"no stored {BAR_MINUTES}-minute bars for {symbol}"
            + (f" on {day}" if day else ""),
            "last_session": days[-1] if days else None,
        }
    session = [b for b in bars if b.time[:10] == day]
    metrics = compute_session_vwap_orb(session, target_session_date=day)
    if metrics is None:
        return {
            **head,
            "ok": False,
            "error": "not_enough_session_bars",
            "detail": f"{len(session)} bars on {day}; three are needed",
        }
    earlier = [d for d in days if d < day]
    prior = [b for b in bars if b.time[:10] == earlier[-1]] if earlier else []

    through = [b for b in _bars(daily) if b.time[:10] <= day]
    before = [b for b in through if b.time[:10] < day]
    bench = [b for b in _bars(bench_daily) if b.time[:10] <= day]

    first, last = session[0], session[-1]
    prev_close = prev_session_close(through, day)
    change = _pct(last.close, prev_close)
    volume = sum(b.volume for b in session)
    average_20d = sum(b.volume for b in before[-20:]) / len(before[-20:]) if before else None

    status = {VWAP_ABOVE: "above", VWAP_BELOW: "below"}.get(metrics.vwap_status, "choppy")
    # The desk's rule: a breakout counts only when the opening range is whole.
    or_complete = opening_range(session, "5m")[2]
    breakout = metrics.orb_breakout_with_volume and or_complete
    # "Now" is the end of the last stored bar, so a finished session reads as whole.
    pace = volume_pace(
        session,
        [prior] if prior else [],
        average_20d or 0.0,
        min(_CLOSE, _minute(last) + BAR_MINUTES),
    )

    # The index is compared only when it has a bar for the same day.
    same_day = len(bench) >= 2 and bench[-1].time[:10] == day
    bench_change = _pct(bench[-1].close, bench[-2].close) if same_day else None
    spread = None if change is None or bench_change is None else round(change - bench_change, 2)
    strength = (
        None
        if spread is None
        else "outperform"
        if spread >= RS_THRESHOLD_PCT
        else "underperform"
        if spread <= -RS_THRESHOLD_PCT
        else "in_line"
    )
    bench_close = {b.time[:10]: b.close for b in bench}
    paired = [(b.close, bench_close[b.time[:10]]) for b in through if b.time[:10] in bench_close]
    beta, _ = ols_beta([s for s, _ in paired], [m for _, m in paired])
    if beta is None:
        beta = legacy_ols_beta(through, bench)

    leans = {
        "vwap": {"above": "long", "below": "short"}.get(status, "neutral"),
        "opening_range": "neutral"
        if not breakout
        else "long"
        if metrics.orb_direction == "BULLISH"
        else "short",
        "relative_strength": {"outperform": "long", "underperform": "short"}.get(
            strength or "", "neutral"
        ),
    }
    sides = set(leans.values())
    atr_daily = daily_atr14_mean(through) if len(through) >= 2 else None

    return {
        **head,
        "ok": True,
        "sector": sector,
        "benchmark": benchmark,
        "source": "datalake",
        "session": {
            "date": day,
            "first_bar": first.time[11:16],
            "last_bar": last.time[11:16],
            "bars": len(session),
            "bar_minutes": BAR_MINUTES,
        },
        "price": {
            "last": _r2(last.close),
            "prev_close": _r2(prev_close),
            "open": _r2(first.open),
            "high": _r2(max(b.high for b in session)),
            "low": _r2(min(b.low for b in session)),
            "change_pct": change,
            "gap_pct": _pct(first.open, prev_close),
        },
        "vwap": {
            "value": metrics.vwap,
            "upper": metrics.vwap_upper1,
            "lower": metrics.vwap_lower1,
            "distance_pct": _pct(last.close, metrics.vwap),
            "status": status,
            "label": metrics.vwap_status,
        },
        "opening_range": {
            "minutes": 15,
            "high": metrics.orb15_high,
            "low": metrics.orb15_low,
            "complete": or_complete,
            "direction": metrics.orb_direction.lower(),
            "breakout_with_volume": breakout,
            "volume_multiple": metrics.breakout_volume_multiple,
            "volume_multiple_needed": BREAKOUT_VOLUME_MULTIPLE,
        },
        "volume": {
            "session": volume,
            "pace_ratio": _r2(pace.ratio),
            "pace_method": pace.method,
            "pace_against": earlier[-1] if prior else None,
            "average_20d": _r2(average_20d),
            "share_of_average_pct": round(volume / average_20d * 100, 1) if average_20d else None,
        },
        "relative": {
            "stock_pct": change,
            "benchmark_pct": bench_change,
            "spread_pct": spread,
            "strength": strength,
            "threshold_pct": RS_THRESHOLD_PCT,
            "beta": _r2(beta),
        },
        "volatility": {
            "atr_15m": metrics.atr15m or None,
            "atr_15m_pct": metrics.atr15m_pct or None,
            "atr_daily": _r2(atr_daily),
            "atr_daily_pct": round(atr_daily / last.close * 100, 2) if atr_daily else None,
        },
        "leans": leans,
        # The desk's technical gate wants all three to lean; this also wants one direction.
        "aligned": next(iter(sides)) if len(sides) == 1 and "neutral" not in sides else None,
        "extended": None if change is None else abs(change) >= CHASING_THRESHOLD_PCT,
        "not_measured": list(NOT_MEASURED),
        # Last, so trimming a long result for the model drops bars, not figures.
        "chart": [
            {
                "time": b.time,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "vwap": _r2(v),
            }
            for b, v in zip(session, session_vwap(session), strict=True)
        ],
    }
