"""The tear sheet's figures are plain arithmetic over daily bars: check them by hand."""

from datetime import date, timedelta

from tradex_agent.tear_sheet import build_tear_sheet


def _bars(closes: list[float], start: date = date(2025, 1, 1)) -> list[dict]:
    """One bar per calendar day (weekends included: the maths only needs order)."""
    return [
        {
            "timestamp": (start + timedelta(days=i)).isoformat() + "T00:00:00",
            "open": c,
            "high": c + 1,
            "low": c - 1,
            "close": c,
            "volume": 100.0 + i,
        }
        for i, c in enumerate(closes)
    ]


def test_the_figures_match_hand_arithmetic() -> None:
    closes = [100.0] * 280 + [110.0, 121.0]  # flat, then two +10% days
    bench = [50.0] * 281 + [51.0]  # flat, then +2% on the last day
    sheet = build_tear_sheet("ABC", _bars(closes), _bars(bench), sector="Metals")

    assert (sheet["view"], sheet["symbol"], sheet["sector"]) == ("stock_tear_sheet", "ABC", "Metals")
    assert sheet["as_of"] == "2025-10-09"  # the last bar, not today
    assert sheet["price"]["change_pct"] == 10.0
    by_period = {r["period"]: r for r in sheet["returns"]}
    assert (by_period["1D"]["stock_pct"], by_period["1D"]["benchmark_pct"]) == (10.0, 2.0)
    assert (by_period["1W"]["stock_pct"], by_period["1W"]["benchmark_pct"]) == (21.0, 2.0)
    assert by_period["1Y"]["stock_pct"] == 21.0

    rng = sheet["range_52w"]
    assert (rng["low"], rng["high"], rng["high_date"]) == (99.0, 122.0, "2025-10-09")
    assert rng["position_pct"] == round((121 - 99) / 23 * 100, 1)
    assert rng["from_high_pct"] == round((121 / 122 - 1) * 100, 2)

    sma20 = (100 * 18 + 110 + 121) / 20
    assert sheet["trend"][0] == {
        "label": "SMA 20",
        "value": round(sma20, 2),
        "gap_pct": round((121 / sma20 - 1) * 100, 2),
    }
    assert sheet["volume"]["ratio"] == round(381 / (sum(range(361, 381)) / 20), 2)
    assert sheet["risk"]["max_drawdown_1y"]["pct"] == 0.0  # it never fell
    assert len(sheet["chart"]) == 252 and sheet["chart"][-1]["sma200"] is not None
    assert list(sheet)[-1] == "chart"  # the long list is last, where a size cap trims


def test_seasonality_is_month_end_over_prior_month_end() -> None:
    # Jan ends at 100, Feb at 110, Mar at 99.
    closes = [100.0] * 31 + [110.0] * 28 + [99.0] * 31
    grid = build_tear_sheet("ABC", _bars(closes), [])["seasonality"]
    assert grid["years"] == [2025]
    assert grid["rows"][0][:3] == [None, 10.0, -10.0]  # January has no prior month stored
    assert grid["average"][1] == 10.0


def test_short_history_gives_blanks_not_guesses() -> None:
    sheet = build_tear_sheet("NEW", _bars([10.0, 11.0, 12.0]), [])
    by_period = {r["period"]: r for r in sheet["returns"]}
    assert by_period["1D"]["stock_pct"] == round((12 / 11 - 1) * 100, 2)
    assert by_period["1D"]["benchmark_pct"] is None  # no index bars were given
    assert by_period["1M"]["stock_pct"] is None
    assert sheet["trend"][0]["value"] is None and sheet["risk"]["beta_1y"] is None
    assert sheet["risk"]["annual_volatility_pct"] is None

    refused = build_tear_sheet("NONE", [], [])
    assert refused["ok"] is False and refused["error"] == "not_enough_history"


def test_beta_is_the_slope_against_the_index() -> None:
    bench, stock = [100.0], [100.0]
    for i in range(120):
        move = 0.01 if i % 2 else -0.005
        bench.append(bench[-1] * (1 + move))
        stock.append(stock[-1] * (1 + 2 * move))  # the stock moves twice the index
    assert build_tear_sheet("ABC", _bars(stock), _bars(bench))["risk"]["beta_1y"] == 2.0
