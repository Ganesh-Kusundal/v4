"""The edge view's figures are the desk's measurements over stored bars: check them by hand."""

from tradex_agent.intraday_edge import build_intraday_edge


def _flat(day: str, closes: list[float], volumes: list[float], start: int = 555) -> list[dict]:
    """Five-minute bars with open = high = low = close, so the typical price is the close."""
    return [
        {
            "timestamp": f"{day}T{(start + 5 * i) // 60:02d}:{(start + 5 * i) % 60:02d}:00",
            "open": c,
            "high": c,
            "low": c,
            "close": c,
            "volume": v,
        }
        for i, (c, v) in enumerate(zip(closes, volumes, strict=True))
    ]


def _day(day: str, open_: float, high: float, low: float, close: float, volume: float) -> dict:
    return {
        "timestamp": f"{day}T00:00:00",
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


PRIOR = _flat("2025-03-03", [100.0] * 6, [100.0] * 6)
DAILY = [
    _day("2025-02-28", 100, 100, 100, 100, 1000),
    _day("2025-03-03", 100, 100, 100, 100, 3000),
]
VOLUMES = [100.0, 100.0, 100.0, 300.0, 100.0, 100.0]


def test_the_figures_match_hand_arithmetic() -> None:
    session = _flat("2025-03-04", [102.0, 102.0, 102.0, 104.0, 104.0, 104.0], VOLUMES)
    daily = [*DAILY, _day("2025-03-04", 102, 104, 102, 104, 800)]
    bench = [_day("2025-03-03", 200, 200, 200, 200, 0), _day("2025-03-04", 200, 202, 200, 202, 0)]

    edge = build_intraday_edge("ABC", PRIOR + session, daily, bench, sector="Metals")

    assert (edge["ok"], edge["view"], edge["sector"]) == (True, "intraday_edge", "Metals")
    assert edge["session"] == {
        "date": "2025-03-04",
        "first_bar": "09:15",
        "last_bar": "09:40",
        "bars": 6,
        "bar_minutes": 5,
    }
    price = edge["price"]
    assert (price["last"], price["prev_close"], price["open"]) == (104.0, 100.0, 102.0)
    assert (price["change_pct"], price["gap_pct"]) == (4.0, 2.0)

    # (102 x 300 + 104 x 500) / 800
    assert edge["vwap"]["value"] == 103.25
    assert edge["vwap"]["distance_pct"] == round((104 - 103.25) / 103.25 * 100, 2)
    assert edge["vwap"]["status"] == "above"

    # Range 102-102 from the first three bars; the 300-share bar is 3x the median 100.
    opening = edge["opening_range"]
    assert (opening["high"], opening["low"], opening["complete"]) == (102.0, 102.0, True)
    assert (opening["direction"], opening["breakout_with_volume"]) == ("bullish", True)
    assert (opening["volume_multiple"], opening["volume_multiple_needed"]) == (3.0, 1.2)

    # 800 traded by 09:45 against 600 by 09:45 the session before; 20-day mean (1000+3000)/2.
    volume = edge["volume"]
    assert (volume["session"], volume["pace_ratio"], volume["pace_method"]) == (
        800.0,
        1.33,
        "same-minutes",
    )
    assert (volume["pace_against"], volume["average_20d"]) == ("2025-03-03", 2000.0)
    assert volume["share_of_average_pct"] == 40.0

    relative = edge["relative"]
    assert (relative["benchmark_pct"], relative["spread_pct"]) == (1.0, 3.0)
    assert (relative["strength"], relative["beta"]) == ("outperform", None)  # 2 pairs: no beta

    # Daily true ranges 0 and 4; the two 15-minute buckets differ by 2.
    assert edge["volatility"] == {
        "atr_15m": 2.0,
        "atr_15m_pct": 1.92,
        "atr_daily": 2.0,
        "atr_daily_pct": 1.92,
    }
    assert edge["leans"] == {"vwap": "long", "opening_range": "long", "relative_strength": "long"}
    assert (edge["aligned"], edge["extended"]) == ("long", False)
    assert [row["vwap"] for row in edge["chart"]] == [102.0, 102.0, 102.0, 103.0, 103.14, 103.25]
    assert list(edge)[-1] == "chart"


def test_a_weak_session_leans_short() -> None:
    session = _flat("2025-03-04", [98.0, 98.0, 98.0, 96.0, 96.0, 96.0], VOLUMES)
    daily = [*DAILY, _day("2025-03-04", 98, 98, 96, 96, 800)]
    bench = [_day("2025-03-03", 200, 200, 200, 200, 0), _day("2025-03-04", 200, 202, 200, 202, 0)]

    edge = build_intraday_edge("ABC", PRIOR + session, daily, bench)

    assert (edge["vwap"]["status"], edge["opening_range"]["direction"]) == ("below", "bearish")
    assert (edge["relative"]["spread_pct"], edge["relative"]["strength"]) == (-5.0, "underperform")
    assert edge["aligned"] == "short"


def test_what_the_bars_cannot_give_is_none_not_a_guess() -> None:
    # No 09:15 bar, no earlier session, no daily history, no index bar.
    session = _flat("2025-03-04", [102.0, 102.0, 104.0, 104.0], [100, 100, 100, 300], start=560)

    edge = build_intraday_edge("ABC", session, [], [])

    opening = edge["opening_range"]
    assert (opening["complete"], opening["direction"]) == (False, "bullish")
    assert opening["breakout_with_volume"] is False  # an incomplete range is not a breakout
    assert edge["leans"]["opening_range"] == "neutral"
    assert (edge["price"]["prev_close"], edge["price"]["change_pct"]) == (None, None)
    assert edge["price"]["gap_pct"] is None
    volume = edge["volume"]
    assert (volume["pace_ratio"], volume["pace_method"]) == (None, "elapsed-fraction")
    assert (volume["pace_against"], volume["average_20d"]) == (None, None)
    relative = edge["relative"]
    assert (relative["benchmark_pct"], relative["strength"], relative["beta"]) == (None, None, None)
    assert edge["volatility"]["atr_daily"] is None
    assert (edge["aligned"], edge["extended"]) == (None, None)


def test_a_day_with_no_bars_is_refused_with_the_last_stored_session() -> None:
    session = _flat("2025-03-04", [102.0] * 6, VOLUMES)

    edge = build_intraday_edge("ABC", session, [], [], session_date="2025-03-05")

    assert (edge["ok"], edge["error"]) == (False, "no_session_bars")
    assert edge["last_session"] == "2025-03-04"
    assert build_intraday_edge("ABC", [], [], [])["last_session"] is None
