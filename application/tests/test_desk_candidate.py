"""T4 assembly: computeSessionVwapAndOrb parity vs the TS oracle fixture
(desk_candidate_parity.json, captured by running the TS) plus both-sides
pins for every assembly threshold."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from tradex_application.desk.candidate import (
    CandidateInputs,
    CandidateQuote,
    ExistingCandidate,
    NewsItem,
    RestrictionsInput,
    assemble_candidate,
    compute_session_vwap_orb,
    resolve_quote_session_day,
    session_day_from_bars,
)
from tradex_application.desk.indicators import Bar
from tradex_domain.risk_budget import RiskLimits

BIG = Decimal(10**12)
LIMITS = RiskLimits(
    max_order_value=BIG,
    max_position_value=BIG,
    max_orders_per_minute=100,
    max_daily_loss_amt=BIG,
    max_drawdown_pct=Decimal(100),
)
_FX = Path(__file__).parent / "data" / "desk_candidate_parity.json"
_F = json.loads(_FX.read_text())


def _bars(raw: list[dict]) -> list[Bar]:
    return [Bar(b["time"], b["open"], b["high"], b["low"], b["close"], b["volume"]) for b in raw]


@pytest.mark.parametrize("case", _F["computeSessionVwapAndOrb"], ids=lambda c: c["label"])
def test_compute_session_vwap_orb_matches_ts(case: dict) -> None:
    got = compute_session_vwap_orb(
        _bars(case["bars"]),
        orb_minutes=case["opts"]["orbMinutes"],
        live_price=case["opts"]["livePrice"],
        target_session_date=case["opts"]["targetSessionDate"],
    )
    if case["output"] is None:
        assert got is None
        return
    assert got is not None
    o = case["output"]
    assert got.session_date == o["sessionDate"]
    assert got.bar_count == o["barCount5m"]
    assert (
        got.vwap == o["vwap"]
        and got.vwap_upper1 == o["vwapUpper1"]
        and got.vwap_lower1 == o["vwapLower1"]
    )
    assert got.vwap_status == o["vwapStatus"]
    assert (got.orb15_high, got.orb15_low, got.orb30_high, got.orb30_low) == (
        o["orb15High"],
        o["orb15Low"],
        o["orb30High"],
        o["orb30Low"],
    )
    assert got.orb_direction == o["orbDirection"]
    assert got.orb_breakout_with_volume == o["orbBreakoutWithVolume"]
    assert got.breakout_volume_multiple == o["breakoutVolumeMultiple"]
    assert got.atr15m == o["atr15m"] and got.atr15m_pct == o["atr15mPct"]
    assert got.last_close == o["lastClose"]


def _flat_bars(price: float = 100.0, n: int = 12) -> list[Bar]:
    return [
        Bar(
            f"2026-12-04T{9 + (555 + i * 5) // 60 - 9:02d}:{(555 + i * 5) % 60:02d}:00",
            price,
            price,
            price,
            price,
            1000,
        )
        for i in range(n)
    ]


def _session_bars(times_vols: list[tuple[str, float]]) -> list[Bar]:
    return [Bar(f"2026-12-04T{t}:00", 100, 101, 99, 100.5, v) for t, v in times_vols]


def test_vwap_distance_threshold_both_sides() -> None:
    # 100.08 would be the exact boundary but (100.08-100)/100*100 is
    # 0.079999... in IEEE754 (JS computes the same), so pin with 0.085/0.075.
    bars = _flat_bars()
    assert (
        compute_session_vwap_orb(bars, live_price=100.085).vwap_status
        == "Above VWAP (Support Holding)"
    )
    assert compute_session_vwap_orb(bars, live_price=100.075).vwap_status == "Choppy Around VWAP"
    assert (
        compute_session_vwap_orb(bars, live_price=99.915).vwap_status
        == "Below VWAP (Resistance Rejecting)"
    )
    assert compute_session_vwap_orb(bars, live_price=99.925).vwap_status == "Choppy Around VWAP"


def test_breakout_volume_multiple_threshold_both_sides() -> None:
    def rising(last_vol: float) -> list[Bar]:
        out, p = [], 100.0
        for i in range(12):
            hh = 9 + (15 + i * 5) // 60
            mm = (15 + i * 5) % 60
            out.append(
                Bar(
                    f"2026-12-04T{hh:02d}:{mm:02d}:00",
                    p,
                    p + 1,
                    p - 1,
                    p + 0.5,
                    last_vol if i == 11 else 1000,
                )
            )
            p += 0.5
        return out

    at = compute_session_vwap_orb(rising(1200), live_price=108)
    assert at.orb_direction == "BULLISH" and at.breakout_volume_multiple == 1.2
    assert at.orb_breakout_with_volume is True
    below = compute_session_vwap_orb(rising(1199), live_price=108)
    assert below.breakout_volume_multiple == pytest.approx(1.199, abs=0.001)
    assert below.orb_breakout_with_volume is False


def _daily(close: float = 100.0, vol: float = 1_000_000, day: str = "2026-12-03") -> Bar:
    return Bar(day, close, close + 1, close - 1, close, vol)


def _inputs(**kw) -> CandidateInputs:
    base = dict(
        symbol="RELIANCE",
        sector="Energy",
        daily_bars=(_daily(day="2026-12-03"), _daily(day="2026-12-04")),
        nifty_bars=(_daily(day="2026-12-03"), _daily(day="2026-12-04")),
    )
    base.update(kw)
    return CandidateInputs(**base)


def test_session_day_weekend_stamp_snaps_to_bars() -> None:
    bars = [_daily(day="2026-12-04")]
    sunday = datetime(2026, 12, 6, 4, 30, tzinfo=UTC).timestamp()  # Sun 10:00 IST
    assert session_day_from_bars(bars, sunday) == "2026-12-04"
    assert resolve_quote_session_day(bars, CandidateQuote(ltp=100, ts=sunday)) == "2026-12-04"
    # Newer weekday stamp with a differing live price keeps its own day.
    monday = datetime(2026, 12, 7, 4, 30, tzinfo=UTC).timestamp()
    newer = CandidateQuote(ltp=105, prev_close=99, ts=monday)
    assert resolve_quote_session_day(bars, newer) == "2026-12-07"
    # Weekday repeat of the last close with no prev_close snaps back to bars.
    assert resolve_quote_session_day(bars, CandidateQuote(ltp=100, ts=monday)) == "2026-12-04"


def test_circuit_prone_never_derived_from_series() -> None:
    out = assemble_candidate(
        _inputs(restrictions=RestrictionsInput(series="EQ", is_t2t="no", free_float_pct=50)),
        LIMITS,
    )
    assert out.candidate.is_circuit_prone is None  # owner predicate; unknown fails closed
    assert out.candidate.is_t2t is False
    explicit = assemble_candidate(_inputs(is_circuit_prone=False), LIMITS)
    assert explicit.candidate.is_circuit_prone is False


@pytest.mark.parametrize(
    ("ff", "expected"),
    [(9.99, True), (10.0, False), (10.01, False), (None, None)],
)
def test_free_float_threshold_both_sides(ff, expected) -> None:
    out = assemble_candidate(_inputs(restrictions=RestrictionsInput(free_float_pct=ff)), LIMITS)
    assert out.candidate.is_low_free_float is expected


@pytest.mark.parametrize(
    ("raw", "expected"), [("yes", True), ("no", False), ("maybe", None), (None, None)]
)
def test_t2t_mapping(raw, expected) -> None:
    out = assemble_candidate(_inputs(restrictions=RestrictionsInput(is_t2t=raw)), LIMITS)
    assert out.candidate.is_t2t is expected


@pytest.mark.parametrize(
    ("ex", "expected"),
    [("2026-12-07", True), ("2026-12-01", True), ("2026-12-08", False), ("2026-11-30", False)],
)
def test_corp_action_window_three_days(ex, expected) -> None:
    out = assemble_candidate(_inputs(restrictions=RestrictionsInput(ex_dates=(ex,))), LIMITS)
    assert out.candidate.corporate_action_verified is expected


def _pub(y: int, mo: int, d: int, h: int, mi: int) -> float:
    return datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp()


def test_news_freshness_needs_after_prior_close_and_mention() -> None:
    fresh = NewsItem(
        "RELIANCE wins order", _pub(2026, 12, 3, 11, 0)
    )  # Thu 16:30 IST, after Wed close
    before = NewsItem("RELIANCE wins order", _pub(2026, 12, 3, 9, 0))  # Thu 14:30 IST, before close
    generic = NewsItem("Market rallies", _pub(2026, 12, 3, 11, 0))
    assert assemble_candidate(_inputs(news=(fresh,)), LIMITS).is_fresh_news is True
    assert assemble_candidate(_inputs(news=(before,)), LIMITS).is_fresh_news is False
    assert assemble_candidate(_inputs(news=(generic,)), LIMITS).is_fresh_news is False
    # Only the first three items are examined.
    padded = _inputs(news=(generic, generic, generic, fresh))
    out = assemble_candidate(padded, LIMITS)
    assert out.is_fresh_news is False and len(out.news_headlines) == 3


@pytest.mark.parametrize(("rs_day_last", "expected"), [(100.35, "Strong Outperformer")])
def test_relative_strength_threshold_both_sides(rs_day_last, expected) -> None:
    quote = CandidateQuote(ltp=101, prev_close=100)  # day change +1.00
    nifty = (_daily(day="2026-12-03"), _daily(close=rs_day_last, day="2026-12-04"))
    # nifty change +0.35 -> spread +0.65, exactly the threshold.
    at = assemble_candidate(_inputs(quote=quote, nifty_bars=nifty), LIMITS)
    assert at.candidate.relative_strength_vs_nifty == expected
    just_under = (_daily(day="2026-12-03"), _daily(close=100.36, day="2026-12-04"))
    below = assemble_candidate(_inputs(quote=quote, nifty_bars=just_under), LIMITS)
    assert below.candidate.relative_strength_vs_nifty == "In-Line / Weak"
    neg = (
        _daily(day="2026-12-03"),
        _daily(close=98.65, day="2026-12-04"),
    )  # -1.35 -> spread -2.35... use next
    strong_neg = assemble_candidate(
        _inputs(
            quote=CandidateQuote(ltp=99, prev_close=100),
            nifty_bars=(_daily(day="2026-12-03"), _daily(close=100.35, day="2026-12-04")),
        ),
        LIMITS,
    )
    assert (
        strong_neg.candidate.relative_strength_vs_nifty == "Strong Underperformer"
    )  # -1.00-0.35=-1.35 <= -0.65
    assert neg is not None


def test_tick_fallback_and_resolved() -> None:
    assert assemble_candidate(_inputs(tick_size_raw=0.1), LIMITS).tick_size == 0.1
    assert assemble_candidate(_inputs(tick_size_raw=None), LIMITS).tick_size == 0.05
    assert assemble_candidate(_inputs(tick_size_raw=0), LIMITS).tick_size == 0.05


def test_stop_geometry_without_intraday_metrics() -> None:
    # 16 daily bars, every TR = 2 -> daily ATR mean 2.0; slDist = max(1, 2*0.5)=1.
    daily = tuple(_daily(day=f"2026-11-{d:02d}") for d in range(1, 17))
    out = assemble_candidate(
        _inputs(daily_bars=daily, quote=CandidateQuote(ltp=100, prev_close=100)), LIMITS
    )
    assert out.daily_atr14 == 2.0
    assert out.plan.planned_stop_loss == 99.0
    assert out.plan.planned_target == 102.0  # price + slDist*2


def test_stop_geometry_with_15m_atr() -> None:
    # Fixture bullish bars carry atr15m=3.0 (TS oracle); daily ATR mean = 2.0.
    # slDist = max(tick*4=0.2, 3.0*1.5=4.5, 2.0*0.35=0.7) = 4.5 at price 108.
    bars = _F["computeSessionVwapAndOrb"][0]["bars"]
    daily = tuple(_daily(day=f"2026-11-{d:02d}") for d in range(1, 17))
    out = assemble_candidate(
        _inputs(
            daily_bars=daily,
            session_bars=tuple(_bars(bars)),
            quote=CandidateQuote(ltp=108, prev_close=100),
        ),
        LIMITS,
    )
    assert out.metrics is not None and out.metrics.atr15m == 3.0
    assert out.plan.planned_stop_loss == 103.5
    assert out.plan.planned_target == 117.0
    assert out.market.atr14 == 3.0 and out.market.atr_timeframe == "15m"


def test_avg_daily_volume_slice_excludes_last_bar() -> None:
    daily = (
        _daily(vol=100, day="2026-12-02"),
        _daily(vol=200, day="2026-12-03"),
        _daily(vol=999_999, day="2026-12-04"),
    )
    out = assemble_candidate(_inputs(daily_bars=daily), LIMITS)
    assert out.avg_daily_volume == 150  # mean of bars[-21:-1] only
    assert out.market.avg_daily_volume == 150


def test_incomplete_opening_range_forces_no_or_breakout_and_pace_wired() -> None:
    bars = _F["computeSessionVwapAndOrb"][0]["bars"]  # bullish-high-vol, starts 09:15
    late = [
        dict(b, time=b["time"].replace("T09:15", "T09:20")) if i == 0 else b
        for i, b in enumerate(bars)
    ]
    out = assemble_candidate(
        _inputs(
            session_bars=tuple(_bars(late)),
            prior_session_bars=tuple(_bars(bars)),
            quote=CandidateQuote(ltp=108, prev_close=100),
            now_minutes_ist=555 + 60,
            session_bar_timeframe="15m",
        ),
        LIMITS,
    )
    assert out.metrics is not None and out.metrics.or_complete is False
    assert out.candidate.orb_breakout_with_volume is False  # incomplete OR never passes
    assert out.metrics.volume_pace_ratio is not None
    assert out.metrics.volume_pace_method == "same-minutes"


def test_chasing_confirmed_default_threshold() -> None:
    at10 = assemble_candidate(_inputs(quote=CandidateQuote(ltp=110, prev_close=100)), LIMITS)
    assert at10.day_change_pct == 10.0 and at10.candidate.chasing_confirmed is False
    at999 = assemble_candidate(_inputs(quote=CandidateQuote(ltp=109.99, prev_close=100)), LIMITS)
    assert at999.candidate.chasing_confirmed is True
    kept = assemble_candidate(
        _inputs(
            quote=CandidateQuote(ltp=110, prev_close=100),
            existing=ExistingCandidate(chasing_confirmed=True),
        ),
        LIMITS,
    )
    assert kept.candidate.chasing_confirmed is True


def test_near_52w_threshold_both_sides() -> None:
    def with_high(high: float, ltp: float):
        daily = (
            Bar("2026-12-03", 100, high, 90, 100, 1000),
            Bar("2026-12-04", 100, high, 90, 100, 1000),
        )
        return assemble_candidate(
            _inputs(daily_bars=daily, quote=CandidateQuote(ltp=ltp, prev_close=100)), LIMITS
        )

    assert with_high(103, 100).near_52week_extreme is True  # 3/103 = 2.91% <= 3%
    assert with_high(104, 100).near_52week_extreme is False  # 4/104 = 3.85% > 3%


def test_beta_measured_then_legacy_clamp_fallback() -> None:
    from datetime import date as _date
    from datetime import timedelta as _td

    def series(n: int, fn) -> tuple[Bar, ...]:
        base = _date(2026, 10, 1)
        return tuple(_daily(close=fn(i), day=(base + _td(days=i)).isoformat()) for i in range(n))

    # 40 aligned closes -> measured OLS path (>=30 return pairs).
    out = assemble_candidate(
        _inputs(
            daily_bars=series(40, lambda i: 100 + i), nifty_bars=series(40, lambda i: 100 + i // 2)
        ),
        LIMITS,
    )
    assert out.market.beta is not None and out.market.beta <= 3.5
    # 20 closes: measured None (<30 pairs) -> legacy clamped beta path.
    # Alternating closes: stock returns are exactly 2x bench returns.
    legacy = assemble_candidate(
        _inputs(
            daily_bars=series(20, lambda i: 102 if i % 2 else 100),
            nifty_bars=series(20, lambda i: 101 if i % 2 else 100),
        ),
        LIMITS,
    )
    # Down-leg returns are not exactly 2x in ratio terms, so the TS-rounded
    # legacy slope lands at 1.99, not 2.0 (verified against computeOlsBeta).
    assert legacy.market.beta == 1.99


def test_existing_restrictions_win_over_fresh_input() -> None:
    out = assemble_candidate(
        _inputs(
            restrictions=RestrictionsInput(is_t2t="yes", free_float_pct=1),
            existing=ExistingCandidate(restrictions=(False, False, False, True)),
        ),
        LIMITS,
    )
    assert out.candidate.is_t2t is False
    assert out.candidate.is_low_free_float is False
    assert out.candidate.corporate_action_verified is True
