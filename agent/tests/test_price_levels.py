"""Levels are the turns in the bars: check them by hand on a small zigzag."""

from tradex_agent.price_levels import build_price_levels


def _bars(closes: list[float]) -> list[dict]:
    return [
        {
            "timestamp": f"2025-03-04T09:{15 + i:02d}:00",
            "open": c,
            "high": c + 0.5,
            "low": c - 0.5,
            "close": c,
            "volume": 10.0,
        }
        for i, c in enumerate(closes)
    ]


def test_two_tops_near_each_other_are_one_resistance_and_the_dip_is_support() -> None:
    # Tops at 110 and 110.4 (0.4 apart, inside one bar range of 1.0), a dip to 100.
    closes = [104, 105, 107, 110, 107, 105, 103, 100, 103, 105, 107, 110.4, 108, 106, 105]
    prev = {"high": 120, "low": 90, "close": 0}
    out = build_price_levels("ABC", _bars(closes), prev_session=prev)

    assert out["ok"] and out["last"] == 105
    by_label = {lv["label"]: lv for lv in out["levels"]}
    assert by_label["R1"]["value"] == 110.7 and by_label["R1"]["touches"] == 2
    assert by_label["R1"]["last_touch"] == "2025-03-04T09:26:00"
    assert by_label["S1"]["value"] == 99.5 and by_label["S1"]["kind"] == "support"
    assert by_label["Prev high"]["kind"] == "resistance"
    assert by_label["Prev low"]["kind"] == "support"
    assert "Prev close" not in by_label  # a missing figure is left out, not drawn at zero
    values = [lv["value"] for lv in out["levels"]]
    assert values == sorted(values, reverse=True)
    assert out["bars"][-1]["close"] == 105


def test_too_few_bars_is_refused() -> None:
    out = build_price_levels("ABC", _bars([1, 2, 3]))
    assert out["ok"] is False and out["error"] == "not_enough_bars"


def test_hourly_bars_fold_into_two_four_hour_bars_a_session() -> None:
    from tradex_agent.tools import _four_hour_bars

    hours = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    hourly = [
        {
            "timestamp": f"2025-03-0{d}T{h}:00",
            "open": 100.0 + i,
            "high": 101.0 + i,
            "low": 99.0 + i,
            "close": 100.5 + i,
            "volume": 10.0,
        }
        for d in (4, 5)
        for i, h in enumerate(hours)
    ]
    out = _four_hour_bars(hourly)

    assert [b["timestamp"][5:16] for b in out] == [
        "03-04T09:15",
        "03-04T13:15",
        "03-05T09:15",
        "03-05T13:15",
    ]
    assert out[0] == {
        "timestamp": "2025-03-04T09:15:00",
        "open": 100.0,
        "high": 104.0,
        "low": 99.0,
        "close": 103.5,
        "volume": 40.0,
    }
    assert out[1]["open"] == 104.0 and out[1]["close"] == 106.5 and out[1]["volume"] == 30.0
    assert hourly[0]["high"] == 101.0  # the hourly bars are not changed
