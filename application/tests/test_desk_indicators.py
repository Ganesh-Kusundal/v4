"""Desk indicator math: parity with indicators.json; hand-derived for the two
indicators the fixture never captured (openingRange, volumePace)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tradex_application.desk.indicators import (
    Bar,
    ols_beta,
    opening_range,
    session_vwap,
    volume_pace,
    wilder_atr,
)
from tradex_application.desk.workspace import reconcile_status

_FX = Path(__file__).resolve().parents[2] / "tests/golden/fixtures/ts_parity/indicators.json"
_F = json.loads(_FX.read_text())["functions"]


def _bars(raw: list[dict]) -> list[Bar]:
    return [Bar(b["time"], b["open"], b["high"], b["low"], b["close"], b["volume"]) for b in raw]


@pytest.mark.parametrize("case", _F["sessionVwap"], ids=lambda c: c["label"])
def test_session_vwap_matches_fixture(case: dict) -> None:
    assert session_vwap(_bars(case["bars"])) == case["output"]


@pytest.mark.parametrize("case", _F["wilderAtr"], ids=lambda c: c["label"])
def test_wilder_atr_matches_fixture(case: dict) -> None:
    got = wilder_atr(_bars(case["bars"]), case.get("period", 14))
    if case["output"] is None:
        assert got is None
    else:
        assert got == pytest.approx(case["output"], abs=1e-9)


@pytest.mark.parametrize("case", _F["olsBeta"], ids=lambda c: c["label"])
def test_ols_beta_matches_fixture(case: dict) -> None:
    beta, sessions = ols_beta(case["stockCloses"], case["benchCloses"])
    out = case["output"]
    assert sessions == out["sessions"]
    if out["beta"] is None:
        assert beta is None
    else:
        assert beta == pytest.approx(out["beta"], abs=1e-9)


def _b(t: str, h: float, lo: float, v: float = 100) -> Bar:
    return Bar(f"2026-12-04T{t}:00", lo, h, lo, h, v)


def test_opening_range_15m_first_bar_only_when_starting_at_0915() -> None:
    assert opening_range([_b("09:15", 110, 90), _b("09:30", 150, 80)], "15m") == (110, 90, True)
    assert opening_range([_b("09:16", 110, 90)], "15m") == (None, None, False)
    assert opening_range([], "15m") == (None, None, False)


def test_opening_range_5m_needs_three_bars_never_shifts() -> None:
    bars = [_b("09:15", 110, 95), _b("09:20", 115, 92), _b("09:25", 112, 90)]
    assert opening_range(bars, "5m") == (115, 90, True)
    assert opening_range(bars[:2], "5m") == (None, None, False)


def test_volume_pace_same_minutes_and_elapsed_fraction() -> None:
    today = [_b("09:15", 1, 1, 300), _b("09:16", 1, 1, 300)]
    prior = [[_b("09:15", 1, 1, 200), _b("09:16", 1, 1, 200), _b("09:40", 1, 1, 999)]]
    r = volume_pace(today, prior, 0, now_minutes_ist=555 + 2)
    assert (r.ratio, r.method, r.elapsed_minutes) == (1.5, "same-minutes", 2)
    f = volume_pace(today, [], 375_000, now_minutes_ist=555 + 75)  # expected 75_000
    assert f.method == "elapsed-fraction" and f.ratio == pytest.approx(600 / 75_000)
    assert volume_pace(today, [], 0, now_minutes_ist=600).ratio is None  # unknown, never 0


def test_reconcile_status_never_demotes_an_active_trade() -> None:
    assert reconcile_status("ACTIVE_TRADE", auto_rejected=True, all_passed=False) == "ACTIVE_TRADE"
    assert reconcile_status("ACTIVE_TRADE", auto_rejected=False, all_passed=False) == "ACTIVE_TRADE"
    assert reconcile_status("FINAL_WATCHLIST", auto_rejected=False, all_passed=False) == "RAW"
    assert reconcile_status("FINAL_WATCHLIST", auto_rejected=True, all_passed=False) == "REJECTED"
    assert reconcile_status("REJECTED", auto_rejected=False, all_passed=False) == "RAW"
    assert reconcile_status("RAW", auto_rejected=False, all_passed=True) == "RAW"
