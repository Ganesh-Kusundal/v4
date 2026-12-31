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
