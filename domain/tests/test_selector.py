"""Tests for pure domain intraday selector contract (`tradex_domain.selector`)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tradex_domain.selector import (
    SELECTOR_RANK_CHOICES,
    DailyWatchlist,
    IntradayCandidate,
    SelectorError,
    SelectorSpec,
    rank_intraday_candidates,
)

DAY = date(2026, 1, 2)


def _candidate(
    symbol: str,
    *,
    day: date = DAY,
    open_px: str = "100",
    scan_px: str = "102",
    hi_scan: str = "103",
    lo_scan: str = "99",
    prev_close: str = "99",
    prev_sma: str | None = "95",
    scan_volume: int = 2000,
    avg_scan_volume: str = "1000",
    hist_vol_count: int = 14,
) -> IntradayCandidate:
    return IntradayCandidate(
        symbol=symbol,
        day=day,
        open_px=Decimal(open_px),
        scan_px=Decimal(scan_px),
        hi_scan=Decimal(hi_scan),
        lo_scan=Decimal(lo_scan),
        prev_close=Decimal(prev_close),
        prev_sma=Decimal(prev_sma) if prev_sma is not None else None,
        scan_volume=scan_volume,
        avg_scan_volume=Decimal(avg_scan_volume),
        hist_vol_count=hist_vol_count,
    )


def test_selector_spec_round_trip_and_bounds():
    spec = SelectorSpec(
        scan_time="09:45",
        rank_by="rel_vol",
        top_k=5,
        rel_vol_min=Decimal("1.5"),
    )
    assert SelectorSpec.from_dict(spec.to_dict()) == spec
    assert spec.selector_hash == SelectorSpec.from_dict(spec.to_dict()).selector_hash
    assert len(spec.selector_hash) == 64

    other = SelectorSpec(scan_time="10:00", rank_by="rel_vol", top_k=5, rel_vol_min=Decimal("1.5"))
    assert other.selector_hash != spec.selector_hash

    with pytest.raises(SelectorError):
        SelectorSpec(scan_time="15:00")  # outside 09:20..11:30
    with pytest.raises(SelectorError):
        SelectorSpec(scan_time="09:19")
    with pytest.raises(SelectorError):
        SelectorSpec(scan_time="bad")
    with pytest.raises(SelectorError):
        SelectorSpec(scan_time="09:45\n")
    with pytest.raises(SelectorError):
        SelectorSpec(top_k=0)
    with pytest.raises(SelectorError):
        SelectorSpec(top_k=16)
    with pytest.raises(SelectorError):
        SelectorSpec(rank_by="invalid_metric")
    with pytest.raises(SelectorError):
        SelectorSpec(direction="sideways")
    with pytest.raises(SelectorError):
        SelectorSpec(vol_lookback_days=2)
    with pytest.raises(SelectorError):
        SelectorSpec(vol_lookback_days=61)
    with pytest.raises(SelectorError):
        SelectorSpec(above_sma_days=4)
    with pytest.raises(SelectorError):
        SelectorSpec(above_sma_days=201)
    with pytest.raises(SelectorError):
        SelectorSpec(min_price=Decimal("100"), max_price=Decimal("90"))
    with pytest.raises(SelectorError):
        SelectorSpec(gap_min_pct=Decimal("2"), gap_max_pct=Decimal("1"))
    with pytest.raises(SelectorError):
        SelectorSpec(pre_ret_min_pct=Decimal("2"), pre_ret_max_pct=Decimal("1"))
    with pytest.raises(SelectorError):
        SelectorSpec(close_pos_min=Decimal("1.2"))

    assert SELECTOR_RANK_CHOICES == (
        "rel_vol",
        "pre_ret",
        "gap_pct",
        "orb_strength",
        "abs_morn_x_or",
    )


def test_intraday_candidate_computed_properties():
    c = _candidate(
        "RELIANCE",
        open_px="102",
        scan_px="105",
        hi_scan="106",
        lo_scan="101",
        prev_close="100",
        scan_volume=3000,
        avg_scan_volume="1500",
    )
    assert c.gap_pct == Decimal("2")
    assert c.rel_vol == Decimal("2")
    assert c.close_pos == Decimal("0.8")
    expected_pre_ret = (Decimal("105") - Decimal("102")) / Decimal("102") * Decimal("100")
    assert c.pre_ret_pct == expected_pre_ret
    assert c.orb_strength == expected_pre_ret * Decimal("2")

    flat = _candidate("FLAT", hi_scan="100", lo_scan="100", scan_px="100")
    assert flat.close_pos == Decimal("0")


def test_rank_intraday_candidates_filters_sorts_and_tiebreaks_deterministically():
    # long direction filters above_sma_days, min_price, rel_vol_min,
    # ranks top_k with symbol ASC tiebreak
    c_low_vol = _candidate("LOW_VOL", scan_volume=1000, avg_scan_volume="1000")  # rel_vol 1.0 < 1.5
    c_below_sma = _candidate("BELOW_SMA", scan_px="90", prev_sma="95", scan_volume=5000)
    c_low_px = _candidate("PENNY", scan_px="40", prev_sma="30", scan_volume=5000)
    c_short_hist = _candidate("NEW_IPO", hist_vol_count=5, scan_volume=5000)
    c_other_day = _candidate("WRONG_DAY", day=date(2026, 1, 3), scan_volume=5000)

    c_tie_b = _candidate("B_TIE", scan_px="102", scan_volume=2000, avg_scan_volume="1000")
    c_tie_a = _candidate("A_TIE", scan_px="102", scan_volume=2000, avg_scan_volume="1000")
    c_top = _candidate("TOP", scan_px="102", scan_volume=3500, avg_scan_volume="1000")

    wl = rank_intraday_candidates(
        [c_low_vol, c_below_sma, c_low_px, c_short_hist, c_other_day, c_tie_b, c_tie_a, c_top],
        SelectorSpec(top_k=2, rel_vol_min=Decimal("1.5")),
        day=DAY,
    )
    assert isinstance(wl, DailyWatchlist)
    assert wl.day == DAY
    assert wl.scan_time == "09:45"
    assert wl.picks == ("TOP", "A_TIE")
    assert wl.scores["TOP"] == Decimal("3.5")
    assert wl.scores["A_TIE"] == Decimal("2")


def test_rank_intraday_candidates_short_direction_sorts_pre_ret_ascending():
    c_up = _candidate("UP", open_px="100", scan_px="103", prev_sma="110")
    c_down_big = _candidate("DOWN_BIG", open_px="100", scan_px="95", prev_sma="110")
    c_down_small = _candidate("DOWN_SMALL", open_px="100", scan_px="98", prev_sma="110")

    wl = rank_intraday_candidates(
        [c_up, c_down_big, c_down_small],
        SelectorSpec(
            direction="short",
            rank_by="pre_ret",
            top_k=2,
            rel_vol_min=None,
            above_sma_days=None,
        ),
        day=DAY,
    )
    assert wl.picks == ("DOWN_BIG", "DOWN_SMALL")


def test_rank_intraday_candidates_both_direction_uses_abs_and_neutral_sma():
    c_down_big = _candidate("DOWN_BIG", open_px="100", scan_px="94", prev_sma=None)
    c_up_med = _candidate("UP_MED", open_px="100", scan_px="104", prev_sma="120")
    c_flat = _candidate("FLAT", open_px="100", scan_px="101", prev_sma="90")

    wl = rank_intraday_candidates(
        [c_flat, c_up_med, c_down_big],
        SelectorSpec(
            direction="both",
            rank_by="pre_ret",
            top_k=2,
            rel_vol_min=None,
            above_sma_days=20,
        ),
        day=DAY,
    )
    assert wl.picks == ("DOWN_BIG", "UP_MED")
    assert wl.scores["DOWN_BIG"] == Decimal("6")
    assert wl.scores["UP_MED"] == Decimal("4")


def test_rank_intraday_candidates_optional_filters_and_rank_modes():
    c_ok = _candidate(
        "OK",
        prev_close="100",
        open_px="102",
        scan_px="104",
        hi_scan="105",
        lo_scan="101",
        scan_volume=3000,
        avg_scan_volume="1000",
    )
    c_too_high_px = _candidate("EXPENSIVE", scan_px="600", hi_scan="605", lo_scan="595")
    c_weak_close = _candidate("WEAK_CLOSE", hi_scan="110", lo_scan="100", scan_px="101")
    c_overextended = _candidate(
        "EXTENDED", open_px="100", scan_px="115", hi_scan="115", lo_scan="100"
    )

    wl = rank_intraday_candidates(
        [c_ok, c_too_high_px, c_weak_close, c_overextended],
        SelectorSpec(
            rank_by="orb_strength",
            max_price=Decimal("500"),
            gap_min_pct=Decimal("1"),
            gap_max_pct=Decimal("5"),
            pre_ret_min_pct=Decimal("0.5"),
            pre_ret_max_pct=Decimal("5"),
            close_pos_min=Decimal("0.5"),
            above_sma_days=None,
            rel_vol_min=None,
        ),
        day=DAY,
    )
    assert wl.picks == ("OK",)
    assert wl.scores["OK"] == c_ok.orb_strength

    wl_gap = rank_intraday_candidates(
        [
            _candidate("GAP_SMALL", prev_close="100", open_px="101"),
            _candidate("GAP_BIG", prev_close="100", open_px="104"),
        ],
        SelectorSpec(rank_by="gap_pct", above_sma_days=None, rel_vol_min=None),
        day=DAY,
    )
    assert wl_gap.picks == ("GAP_BIG", "GAP_SMALL")
