"""Candidate assembly (T4): raw market evidence in, ``Candidate``/``MarketEvidence`` out.

Ports ``buildIndianCandidateFromMarket`` (marketData.ts) merged with the
draft half of ``buildLiveCandidateDraft`` (intradayEdge.ts), plus
``computeSessionVwapAndOrb`` (intradayAnalytics.ts) for the VWAP/ORB/ATR15m
evidence. Pure: every fetch result (quote, book, news, restrictions, bars)
arrives as an argument; the desk imports no market-data surface (R7).

Circuit-prone is deliberately NOT derived here. The Node draft mapped the
core series (EQ/BE/BZ/BL) onto the flag; that mapping is the confirmed
defect and the correct predicate is an owner decision with no evidence in
the tree. ``assemble_candidate`` therefore leaves ``is_circuit_prone`` at
the caller-supplied explicit value (default ``None`` = unknown, gates fail
closed). ``RestrictionsInput.series`` is carried for provenance only.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal, TypeGuard

from tradex_domain.enums import PositionSide
from tradex_domain.risk_budget import RiskLimits
from tradex_domain.timezones import IST_ZONE

from tradex_application.desk._num import round_to_tick, to_fixed
from tradex_application.desk.indicators import (
    SESSION_MINUTES,
    SESSION_OPEN_MINUTES,
    Bar,
    ols_beta,
    opening_range,
    volume_pace,
    wilder_atr,
)
from tradex_application.desk.sizing import PositionPlan, plan_position
from tradex_application.desk.types import Candidate, MarketEvidence

# Thresholds (each pinned on both sides by test_desk_candidate.py).
VWAP_DIST_PCT = 0.08
VWAP_TAIL_FRACTION = 0.67
BREAKOUT_VOLUME_MULTIPLE = 1.2
RS_THRESHOLD_PCT = 0.65
NEAR_52W_FRACTION = 0.03
FREE_FLOAT_THRESHOLD_PCT = 10.0
EX_DATE_WINDOW_DAYS = 3
CHASING_THRESHOLD_PCT = 10.0
SL_15M_ATR_MULTIPLIER = 1.5
SL_DAILY_ATR_FRACTION = 0.35
SL_FALLBACK_DAILY_FRACTION = 0.5
TARGET_SL_MULTIPLE = 2
LEGACY_BETA_ALIGNED_MIN = 16
LEGACY_BETA_CLAMP = (0.1, 3.5)

VWAP_ABOVE = "Above VWAP (Support Holding)"
VWAP_BELOW = "Below VWAP (Resistance Rejecting)"
VWAP_CHOPPY = "Choppy Around VWAP"


def _round2(x: float) -> float:
    return to_fixed(x, 2)


def _finite_pos(x: float | None) -> TypeGuard[float]:
    return x is not None and math.isfinite(x) and x > 0


def bar_session_day(t: str | float | int | None) -> str | None:
    """IST session date of a bar stamp: ISO date prefix, or epoch read in IST."""
    if t is None:
        return None
    if isinstance(t, str):
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", t.strip())
        return m.group(1) if m else None
    if not math.isfinite(t) or t <= 0:
        return None
    ms = t if t > 1e11 else t * 1000
    return datetime.fromtimestamp(ms / 1000, tz=UTC).astimezone(IST_ZONE).date().isoformat()


def is_weekend_date_iso(iso_date: str) -> bool:
    try:
        return date.fromisoformat(iso_date).weekday() >= 5
    except ValueError:
        return False


def _last_bar_day(bars: list[Bar]) -> str | None:
    return bar_session_day(bars[-1].time) if bars else None


def session_day_from_bars(bars: list[Bar], quote_ts: float | None = None) -> str | None:
    """Newest bar date wins; a stamp day wins only when a bar exists on it."""
    bar_day = _last_bar_day(bars)
    if quote_ts is None or not math.isfinite(quote_ts) or quote_ts <= 0:
        return bar_day
    stamp = bar_session_day(quote_ts)
    if not stamp:
        return bar_day
    return stamp if any(bar_session_day(b.time) == stamp for b in bars) else bar_day


@dataclass(frozen=True, slots=True)
class CandidateQuote:
    ltp: float | None = None
    prev_close: float | None = None
    ts: float | None = None  # epoch seconds (or ms): broker feeds mix both
    open: float | None = None


def resolve_quote_session_day(
    bars: list[Bar],
    quote: CandidateQuote | None = None,
    *,
    quote_ts: float | None = None,
) -> str | None:
    """Port of ``resolveQuoteSessionDay``: weekend/repeat stamps snap to bars;
    a newer weekday stamp prices a live-lag session and keeps its own day."""
    ts = quote_ts if quote_ts is not None else (quote.ts if quote else None)
    if ts is None or not math.isfinite(ts) or ts <= 0:
        return session_day_from_bars(bars)
    quote_day = bar_session_day(ts)
    if not quote_day:
        return session_day_from_bars(bars)
    last = bars[-1] if bars else None
    last_day = bar_session_day(last.time) if last else None
    if last is not None and last_day is not None and quote_day > last_day:
        ltp = quote.ltp if quote else None
        close_match = _finite_pos(ltp) and abs(ltp - last.close) <= max(0.05, last.close * 0.0002)
        qopen = quote.open if quote else None
        open_match = not _finite_pos(qopen) or abs(qopen - last.open) <= max(
            0.05, last.open * 0.0002
        )
        if is_weekend_date_iso(quote_day) or (
            (quote.prev_close if quote else None) is None and close_match and open_match
        ):
            return session_day_from_bars(bars)
        if not is_weekend_date_iso(quote_day):
            return quote_day
        return session_day_from_bars(bars)
    return session_day_from_bars(bars, ts)


def prev_session_close(bars: list[Bar], session_day: str | None) -> float | None:
    if not session_day:
        return None
    for b in reversed(bars):
        if (bar_session_day(b.time) or "") < session_day:
            return b.close
    return None


def day_baseline_pct(
    last: float, bars: list[Bar], quote: CandidateQuote | None, session_day: str | None
) -> float | None:
    prev_close = quote.prev_close if quote and _finite_pos(quote.prev_close) else None
    quote_open = quote.open if quote and _finite_pos(quote.open) else None
    prev = prev_close
    if prev is None:
        prev = prev_session_close(bars, session_day)
    if prev is None:
        prev = quote_open
    if prev is None or prev <= 0:
        return None
    return (last - prev) / prev * 100


def _minute_of_day(time: str) -> int:
    return int(time[11:13]) * 60 + int(time[14:16])


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) / 2


@dataclass(frozen=True, slots=True)
class SessionMetrics:
    session_date: str
    bar_count: int
    last_close: float
    vwap: float
    vwap_upper1: float
    vwap_lower1: float
    vwap_status: str
    orb15_high: float
    orb15_low: float
    orb30_high: float
    orb30_low: float
    orb_direction: str
    orb_breakout_with_volume: bool
    breakout_volume_multiple: float
    atr15m: float
    atr15m_pct: float
    or_complete: bool | None = None
    volume_pace_ratio: float | None = None
    volume_pace_method: str | None = None


def compute_session_vwap_orb(
    bars: list[Bar],
    *,
    orb_minutes: int = 15,
    live_price: float | None = None,
    target_session_date: str | None = None,
) -> SessionMetrics | None:
    """Port of ``computeSessionVwapAndOrb`` over IST wall-clock bars."""
    normalized: list[Bar] = []
    for b in bars:
        try:
            minute = _minute_of_day(b.time)
        except (ValueError, IndexError):
            continue
        if not math.isfinite(b.close) or b.close <= 0:
            continue
        if minute < SESSION_OPEN_MINUTES or minute > SESSION_OPEN_MINUTES + SESSION_MINUTES:
            continue
        normalized.append(
            Bar(
                b.time[:19],
                b.open if _finite_pos(b.open) else b.close,
                b.high if _finite_pos(b.high) else b.close,
                b.low if _finite_pos(b.low) else b.close,
                b.close,
                max(0.0, b.volume) if math.isfinite(b.volume) else 0.0,
            )
        )
    if len(normalized) < 3:
        return None
    dedup: dict[str, Bar] = {}
    for b in sorted(normalized, key=lambda x: x.time):
        dedup[b.time] = b
    all_bars = [dedup[k] for k in sorted(dedup)]
    sessions = sorted({b.time[:10] for b in all_bars})
    if not sessions:
        return None
    chosen = target_session_date if target_session_date in sessions else sessions[-1]
    session_bars = [b for b in all_bars if b.time[:10] == chosen]
    if len(session_bars) < 3:
        return None

    cum_vol = cum_tv = cum_t2v = 0.0
    vwap_series: list[float] = []
    for b in session_bars:
        tp = (b.high + b.low + b.close) / 3
        vol = b.volume if b.volume > 0 else 1.0
        cum_vol += vol
        cum_tv += tp * vol
        cum_t2v += tp * tp * vol
        vwap_series.append(cum_tv / cum_vol)
    vwap = vwap_series[-1]
    sigma = math.sqrt(max(0.0, cum_t2v / cum_vol - vwap * vwap))
    last_bar = session_bars[-1]
    effective = live_price if _finite_pos(live_price) else last_bar.close

    tail_count = min(3, len(session_bars))
    tail_bars = session_bars[-tail_count:]
    tail_vwaps = vwap_series[-tail_count:]
    closes_above = sum(1 for b, v in zip(tail_bars, tail_vwaps, strict=True) if b.close > v)
    closes_below = sum(1 for b, v in zip(tail_bars, tail_vwaps, strict=True) if b.close < v)
    tail_need = math.ceil(tail_count * VWAP_TAIL_FRACTION)
    dist_pct = (effective - vwap) / vwap * 100 if vwap > 0 else 0.0
    if effective > vwap and (dist_pct >= VWAP_DIST_PCT or closes_above >= tail_need):
        vwap_status = VWAP_ABOVE
    elif effective < vwap and (dist_pct <= -VWAP_DIST_PCT or closes_below >= tail_need):
        vwap_status = VWAP_BELOW
    else:
        vwap_status = VWAP_CHOPPY

    def _orb(end_minute: int, fallback_count: int) -> tuple[float, float]:
        seed = [
            b for b in session_bars if SESSION_OPEN_MINUTES <= _minute_of_day(b.time) < end_minute
        ]
        if not seed:
            seed = session_bars[:fallback_count]
        return max(b.high for b in seed), min(b.low for b in seed)

    orb15_high, orb15_low = _orb(570, 3)
    orb30_high, orb30_low = _orb(585, 6)
    use30 = orb_minutes == 30 and len(session_bars) > 6
    ref_high, ref_low = (orb30_high, orb30_low) if use30 else (orb15_high, orb15_low)
    post_orb = session_bars[6 if use30 else 3 :]

    direction = (
        "BULLISH" if effective > ref_high else "BEARISH" if effective < ref_low else "INSIDE"
    )
    med_vol = _median([b.volume for b in session_bars if b.volume > 0])
    breakout_multiple = 0.0
    if post_orb and med_vol > 0:
        if direction == "BULLISH":
            hits = [b for b in post_orb if b.close > ref_high or b.high > ref_high]
        elif direction == "BEARISH":
            hits = [b for b in post_orb if b.close < ref_low or b.low < ref_low]
        else:
            hits = []
        peak = max((b.volume for b in hits[-6:]), default=last_bar.volume)
        breakout_multiple = peak / med_vol
    orb_breakout = direction != "INSIDE" and (
        med_vol == 0 or breakout_multiple >= BREAKOUT_VOLUME_MULTIPLE
    )

    buckets: dict[tuple[str, int], Bar] = {}
    for b in all_bars:
        offset = (_minute_of_day(b.time) - SESSION_OPEN_MINUTES) // 15 * 15
        key = (b.time[:10], offset)
        prev = buckets.get(key)
        start_minute = SESSION_OPEN_MINUTES + offset
        start = f"{key[0]}T{start_minute // 60:02d}:{start_minute % 60:02d}:00"
        if prev is None:
            buckets[key] = Bar(start, b.open, b.high, b.low, b.close, b.volume)
        else:
            buckets[key] = Bar(
                start,
                prev.open,
                max(prev.high, b.high),
                min(prev.low, b.low),
                b.close,
                prev.volume + b.volume,
            )
    bars15m = [buckets[k] for k in sorted(buckets)]
    atr15m = wilder_atr(bars15m, 14) or 0.0
    if atr15m == 0 and len(bars15m) >= 2:
        sl = bars15m[-15:]
        trs = [
            max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
            for p, c in zip(sl, sl[1:], strict=False)
        ]
        atr15m = sum(trs) / len(trs) if trs else 0.0
    atr15m_pct = atr15m / effective * 100 if effective > 0 and atr15m > 0 else 0.0

    return SessionMetrics(
        session_date=chosen,
        bar_count=len(session_bars),
        last_close=_round2(effective),
        vwap=_round2(vwap),
        vwap_upper1=_round2(vwap + sigma),
        vwap_lower1=_round2(max(0.05, vwap - sigma)),
        vwap_status=vwap_status,
        orb15_high=_round2(orb15_high),
        orb15_low=_round2(orb15_low),
        orb30_high=_round2(orb30_high),
        orb30_low=_round2(orb30_low),
        orb_direction=direction,
        orb_breakout_with_volume=orb_breakout,
        breakout_volume_multiple=_round2(breakout_multiple),
        atr15m=_round2(atr15m),
        atr15m_pct=_round2(atr15m_pct),
    )


def daily_atr14_mean(bars: list[Bar]) -> float:
    """``computeAtr14``: plain mean TR over the last 15 bars (not Wilder)."""
    if len(bars) < 2:
        return 0.0
    sl = bars[-15:]
    trs = [
        max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
        for p, c in zip(sl, sl[1:], strict=False)
    ]
    return sum(trs) / len(trs) if trs else 0.0


def legacy_ols_beta(
    stock_bars: list[Bar], bench_bars: list[Bar], max_bars: int = 65
) -> float | None:
    """Clamped date-aligned beta (``computeOlsBeta``); the screener fallback."""
    bench = {b.time[:10]: b.close for b in bench_bars[-max_bars:] if b.close > 0}
    aligned = [
        (b.close, bench[b.time[:10]])
        for b in stock_bars[-max_bars:]
        if b.time[:10] in bench and b.close > 0
    ]
    if len(aligned) < LEGACY_BETA_ALIGNED_MIN:
        return None
    rs = [(aligned[i][0] - aligned[i - 1][0]) / aligned[i - 1][0] for i in range(1, len(aligned))]
    rm = [(aligned[i][1] - aligned[i - 1][1]) / aligned[i - 1][1] for i in range(1, len(aligned))]
    n = len(rs)
    ms, mm = sum(rs) / n, sum(rm) / n
    var_m = sum((r - mm) ** 2 for r in rm)
    if var_m <= 1e-12:
        return None
    raw = sum((s - ms) * (r - mm) for s, r in zip(rs, rm, strict=True)) / var_m
    if not math.isfinite(raw):
        return None
    return _round2(min(LEGACY_BETA_CLAMP[1], max(LEGACY_BETA_CLAMP[0], raw)))


def prior_weekday(iso_date: str) -> str:
    d = date.fromisoformat(iso_date) - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def _prior_close_ms(session_day: str) -> int | None:
    try:
        prior = date.fromisoformat(prior_weekday(session_day))
    except ValueError:
        return None
    # 15:30 IST is 10:00 UTC on the prior trading weekday.
    return int(datetime(prior.year, prior.month, prior.day, 10, 0, tzinfo=UTC).timestamp() * 1000)


@dataclass(frozen=True, slots=True)
class NewsItem:
    heading: str
    published_time: float | None = None  # epoch seconds or ms
    summary: str = ""
    article_link: str | None = None


@dataclass(frozen=True, slots=True)
class NewsHeadline:
    title: str
    published_at: str
    url: str | None = None


@dataclass(frozen=True, slots=True)
class RestrictionsInput:
    series: str | None = None  # provenance only: never derives circuit-prone here
    is_t2t: str | None = None  # "yes" | "no" | anything else = unknown
    free_float_pct: float | None = None
    ex_dates: tuple[str, ...] = ()
    source: str = "unavailable"


@dataclass(frozen=True, slots=True)
class ExistingCandidate:
    chasing_confirmed: bool | None = None
    total_capital: float | None = None
    max_risk_pct: float | None = None
    planned_stop_loss: float | None = None
    planned_target: float | None = None
    side: str | None = None
    product_mode: str | None = None
    key_levels_note: str = ""
    catalyst_type: str | None = None
    atr_timeframe: str | None = None
    # (is_circuit_prone, is_t2t, is_low_free_float, corporate_action_verified)
    restrictions: tuple[bool | None, bool | None, bool | None, bool] | None = None


@dataclass(frozen=True, slots=True)
class CandidateInputs:
    symbol: str
    sector: str
    daily_bars: tuple[Bar, ...] = ()
    nifty_bars: tuple[Bar, ...] = ()
    session_bars: tuple[Bar, ...] = ()
    prior_session_bars: tuple[Bar, ...] = ()
    session_bar_timeframe: Literal["5m", "15m"] = "15m"
    quote: CandidateQuote | None = None
    bid_price: float | None = None
    ask_price: float | None = None
    bid_depth_qty: float | None = None
    news: tuple[NewsItem, ...] = ()
    restrictions: RestrictionsInput | None = None
    tick_size_raw: float | None = None
    now_minutes_ist: int | None = None
    orb_minutes: int = 15
    catalyst_type: str | None = None
    catalyst_description: str | None = None
    existing: ExistingCandidate | None = None
    name: str | None = None
    yahoo_symbol: str | None = None
    sector_change_pct: float | None = None
    # Explicit caller evidence only (see module docstring); default unknown.
    is_circuit_prone: bool | None = None


@dataclass(frozen=True, slots=True)
class AssembledCandidate:
    candidate: Candidate
    market: MarketEvidence
    plan: PositionPlan
    symbol: str
    sector: str
    name: str
    session_day: str | None
    current_price: float
    day_change_pct: float
    gap_pct: float
    nifty_change_pct: float
    near_52week_extreme: bool
    tick_size: float
    avg_daily_volume: float
    daily_atr14: float
    metrics: SessionMetrics | None
    news_headlines: tuple[NewsHeadline, ...]
    is_fresh_news: bool
    restriction_source: str


def classify_headline_catalyst(
    headlines: list[NewsHeadline] | tuple[NewsHeadline, ...], fallback: str | None = None
) -> str:
    if fallback:
        return fallback
    primary = (headlines[0].title if headlines else "").lower()
    if re.search(
        r"(q[1-4]\b|quarter|results|earnings|profit|ebitda|revenue|dividend|guidance)", primary
    ):
        return "Quarterly Results"
    if re.search(r"(fed|fomc|rbi|inflation|cpi|crude|tariff|us\s+market|nasdaq|global)", primary):
        return "Global Cues"
    return "Sector News"


def format_inr(amount: float, decimals: int = 2) -> str:
    """``₹`` with Indian digit grouping (en-IN), as ``formatInrCurrency`` renders."""
    if not math.isfinite(amount):
        return "₹0"
    sign = "-" if amount < 0 else ""
    text = f"{to_fixed(abs(amount), decimals):.{decimals}f}"
    int_part, _, frac = text.partition(".")
    return f"{sign}₹{_indian_group(int_part)}{('.' + frac) if decimals else ''}"


def _indian_group(int_part: str) -> str:
    if len(int_part) <= 3:
        return int_part
    head, tail = int_part[:-3], int_part[-3:]
    groups = []
    while len(head) > 2:
        groups.append(head[-2:])
        head = head[:-2]
    if head:
        groups.append(head)
    return ",".join(reversed(groups)) + "," + tail


def _js_round_int(x: float) -> int:
    return math.floor(x + 0.5) if x >= 0 else math.ceil(x - 0.5)


def assemble_candidate(inputs: CandidateInputs, limits: RiskLimits) -> AssembledCandidate:
    clean = inputs.symbol.strip().upper()
    clean = re.sub(r"\.(NS|BO)$", "", clean, flags=re.IGNORECASE)
    yahoo = inputs.yahoo_symbol or f"{clean}.NS"
    sector = inputs.sector
    if not sector.strip():
        raise ValueError("sector is required (universe/fundamentals seam supplies it)")
    daily = list(inputs.daily_bars)
    nifty = list(inputs.nifty_bars)
    quote = inputs.quote

    session_day = resolve_quote_session_day(daily, quote)
    usable = quote is not None and _finite_pos(quote.ltp) and _finite_pos(quote.prev_close)
    last_bar = daily[-1] if daily else None
    last_price = _round2(quote.ltp) if usable else _round2(last_bar.close) if last_bar else 0.0
    assert quote is not None or not usable
    if usable:
        assert quote is not None and quote.prev_close is not None
        prev_close = _round2(quote.prev_close)
    else:
        prev_close = _round2(daily[-2].close if len(daily) >= 2 else last_price)
    day_change = _round2((last_price - prev_close) / prev_close * 100) if prev_close > 0 else 0.0
    session_open = (
        quote.open
        if usable and quote is not None and _finite_pos(quote.open)
        else (last_bar.open if last_bar else None)
    )
    gap_pct = (
        _round2((session_open - prev_close) / prev_close * 100)
        if prev_close > 0 and _finite_pos(session_open)
        else 0.0
    )

    nifty_last = nifty[-1].close if nifty else 0.0
    nifty_day = bar_session_day(nifty[-1].time) if nifty else None
    nifty_chg = day_baseline_pct(nifty_last, nifty, None, nifty_day) if nifty_last > 0 else None
    nifty_change = 0.0 if nifty_chg is None else _round2(nifty_chg)

    vol_slice = daily[-21:-1]
    if vol_slice:
        avg_daily = float(_js_round_int(sum(b.volume for b in vol_slice) / len(vol_slice)))
    else:
        avg_daily = float(last_bar.volume) if last_bar else 0.0
    daily_atr = _round2(max(0.5, daily_atr14_mean(daily))) if len(daily) >= 2 else 0.0
    daily_atr_pct = (
        _round2(daily_atr / last_price * 100) if last_price > 0 and daily_atr > 0 else 0.0
    )

    highs = [b.high for b in daily[-252:]]
    lows = [b.low for b in daily[-252:]]
    high52 = max(highs) if highs else last_price
    low52 = min(lows) if lows else last_price
    near52 = (high52 > 0 and (high52 - last_price) / high52 <= NEAR_52W_FRACTION) or (
        low52 > 0 and (last_price - low52) / low52 <= NEAR_52W_FRACTION
    )

    # Intraday evidence: session-bars metrics, measured pace, OR completeness.
    session_bars = list(inputs.session_bars)
    metrics: SessionMetrics | None = None
    pace_ratio: float | None = None
    pace_method: str | None = None
    or_complete = False
    if session_day and len(session_bars) >= 2:
        metrics = compute_session_vwap_orb(
            session_bars,
            orb_minutes=inputs.orb_minutes,
            live_price=last_price,
            target_session_date=session_day,
        )
        or_complete = opening_range(session_bars, inputs.session_bar_timeframe)[2]
        if inputs.now_minutes_ist is not None:
            pace = volume_pace(
                session_bars,
                [list(inputs.prior_session_bars)] if inputs.prior_session_bars else [],
                avg_daily,
                inputs.now_minutes_ist,
            )
            pace_ratio, pace_method = pace.ratio, pace.method
    if metrics is not None:
        if not or_complete:
            metrics = replace(metrics, orb_breakout_with_volume=False)
        metrics = replace(
            metrics,
            or_complete=or_complete or metrics.or_complete is True,
            volume_pace_ratio=pace_ratio if pace_ratio is not None else metrics.volume_pace_ratio,
            volume_pace_method=pace_method
            if pace_method is not None
            else metrics.volume_pace_method,
        )

    measured, _pairs = ols_beta([b.close for b in daily], [b.close for b in nifty])
    beta = measured if measured is not None else legacy_ols_beta(daily, nifty)

    # News evidence: published after the prior session close AND mentions
    # symbol/name/sector (needles >= 3 chars). Only the first 3 items count.
    needles = [n.strip().upper() for n in (clean, inputs.name or "", sector) if len(n.strip()) >= 3]
    prior_close_ms = _prior_close_ms(session_day) if session_day else None
    headlines: list[NewsHeadline] = []
    is_fresh = False
    for item in inputs.news[:3]:
        title = item.heading.strip()
        if not title:
            continue
        pub_ms = 0
        if (
            item.published_time is not None
            and math.isfinite(item.published_time)
            and item.published_time > 0
        ):
            pub_ms = int(
                item.published_time if item.published_time > 1e11 else item.published_time * 1000
            )
        pub_iso = (
            datetime.fromtimestamp(pub_ms / 1000, tz=UTC).astimezone(IST_ZONE).date().isoformat()
            if pub_ms > 0
            else ""
        )
        mentions = any(n in f"{title} {item.summary}".upper() for n in needles)
        if pub_ms > 0 and prior_close_ms is not None and pub_ms > prior_close_ms and mentions:
            is_fresh = True
        headlines.append(NewsHeadline(title, pub_iso or session_day or "", item.article_link))

    tick = inputs.tick_size_raw if _finite_pos(inputs.tick_size_raw) else 0.05
    real_bid = inputs.bid_price if _finite_pos(inputs.bid_price) else None
    real_ask = inputs.ask_price if _finite_pos(inputs.ask_price) else None
    has_book = real_bid is not None and real_ask is not None
    bid_depth = (
        float(_js_round_int(inputs.bid_depth_qty))
        if inputs.bid_depth_qty is not None and inputs.bid_depth_qty > 0
        else None
    )

    # Draft plan geometry (buildLiveCandidateDraft).
    if metrics is not None and metrics.atr15m > 0:
        sl_dist = max(
            tick * 4, metrics.atr15m * SL_15M_ATR_MULTIPLIER, daily_atr * SL_DAILY_ATR_FRACTION
        )
    else:
        sl_dist = max(1.0, daily_atr * SL_FALLBACK_DAILY_FRACTION)
    est_sl = round_to_tick(max(1.0, last_price - sl_dist), tick)
    est_target = round_to_tick(last_price + sl_dist * TARGET_SL_MULTIPLE, tick)

    rel_spread = day_change - nifty_change
    rs = (
        "Strong Outperformer"
        if rel_spread >= RS_THRESHOLD_PCT
        else "Strong Underperformer"
        if rel_spread <= -RS_THRESHOLD_PCT
        else "In-Line / Weak"
    )

    ex = inputs.existing
    level_notes: list[str] = []
    if metrics is not None:
        level_notes.append(f"VWAP {format_inr(metrics.vwap)}")
        lo = metrics.orb30_low if inputs.orb_minutes == 30 else metrics.orb15_low
        hi = metrics.orb30_high if inputs.orb_minutes == 30 else metrics.orb15_high
        level_notes.append(f"{inputs.orb_minutes}m ORB {format_inr(lo)}–{format_inr(hi)}")
        if metrics.atr15m > 0:
            level_notes.append(f"15m ATR {format_inr(metrics.atr15m)} ({metrics.atr15m_pct:.2f}%)")
    else:
        level_notes.append(
            f"{yahoo} · NSE Daily ATR {format_inr(daily_atr)} ({daily_atr_pct:.2f}%)"
        )
    level_notes.append(f"β {beta:.2f}" if beta is not None else "β unknown")

    spread_step = (
        _round2(max(tick, real_ask - real_bid)) if has_book else 0.1 if last_price >= 1000 else tick
    )
    provisional = Candidate(
        symbol=clean,
        planned_entry=last_price,
        planned_stop_loss=ex.planned_stop_loss if ex and ex.planned_stop_loss else est_sl,
        planned_quantity=0,
        total_capital=ex.total_capital if ex and ex.total_capital is not None else 100_000.0,
        max_risk_pct=ex.max_risk_pct if ex and ex.max_risk_pct is not None else 1.0,
        planned_target=ex.planned_target if ex and ex.planned_target is not None else est_target,
        side=ex.side if ex and ex.side else PositionSide.LONG,
        product_mode=ex.product_mode if ex and ex.product_mode else "MIS",
        tick_size=tick,
        key_levels_note=ex.key_levels_note
        if ex and ex.key_levels_note
        else " · ".join(level_notes),
    )
    plan = plan_position(provisional, limits)

    r = inputs.restrictions
    if ex is not None and ex.restrictions is not None:
        is_circuit, is_t2t, is_low_float, corp_verified = ex.restrictions
    else:
        is_circuit = inputs.is_circuit_prone  # explicit only; never from series
        is_t2t = None
        if r is not None:
            is_t2t = True if r.is_t2t == "yes" else False if r.is_t2t == "no" else None
        is_low_float = (
            None
            if r is None or r.free_float_pct is None
            else r.free_float_pct < FREE_FLOAT_THRESHOLD_PCT
        )
        corp_verified = False
        if r is not None and session_day:
            try:
                ref = date.fromisoformat(session_day)
                corp_verified = any(
                    abs((date.fromisoformat(d) - ref).days) <= EX_DATE_WINDOW_DAYS
                    for d in r.ex_dates
                    if _valid_date(d)
                )
            except ValueError:
                corp_verified = False

    catalyst = classify_headline_catalyst(
        headlines, inputs.catalyst_type or (ex.catalyst_type if ex else None)
    )
    chasing = (
        ex.chasing_confirmed
        if ex is not None and ex.chasing_confirmed is not None
        else abs(day_change) < CHASING_THRESHOLD_PCT
    )
    candidate = replace(
        provisional,
        planned_entry=plan.planned_entry,
        planned_stop_loss=plan.planned_stop_loss,
        planned_target=plan.planned_target,
        planned_quantity=plan.calculated_quantity,
        side=plan.side,
        product_mode=plan.product_mode,
        tick_size=plan.tick_size,
        key_levels_note=plan.key_levels_note,
        chasing_confirmed=chasing,
        is_circuit_prone=is_circuit,
        is_t2t=is_t2t,
        is_low_free_float=is_low_float,
        corporate_action_verified=corp_verified,
        catalyst_type=catalyst,
        is_fresh_news=is_fresh,
        vwap_status=metrics.vwap_status if metrics else VWAP_CHOPPY,
        orb_breakout_with_volume=metrics.orb_breakout_with_volume if metrics else False,
        relative_strength_vs_nifty=rs,
    )
    market = MarketEvidence(
        price=last_price,
        day_change_pct=day_change,
        avg_daily_volume=avg_daily,
        bid_price=real_bid if real_bid is not None else last_price,
        ask_price=real_ask if real_ask is not None else _round2(last_price + spread_step),
        atr14=metrics.atr15m if metrics is not None and metrics.atr15m > 0 else daily_atr,
        atr_timeframe="15m"
        if metrics is not None and metrics.atr15m > 0
        else (ex.atr_timeframe if ex and ex.atr_timeframe else "Daily"),
        beta=beta,
        book_observed=has_book,
        bid_depth_qty=bid_depth,
    )
    return AssembledCandidate(
        candidate=candidate,
        market=market,
        plan=plan,
        symbol=clean,
        sector=sector,
        name=inputs.name or f"{clean} (NSE)",
        session_day=session_day,
        current_price=last_price,
        day_change_pct=day_change,
        gap_pct=gap_pct,
        nifty_change_pct=nifty_change,
        near_52week_extreme=near52,
        tick_size=tick,
        avg_daily_volume=avg_daily,
        daily_atr14=daily_atr,
        metrics=metrics,
        news_headlines=tuple(headlines),
        is_fresh_news=is_fresh,
        restriction_source=r.source if r is not None else "unavailable",
    )


def _valid_date(d: str) -> bool:
    try:
        date.fromisoformat(d)
        return True
    except ValueError:
        return False
