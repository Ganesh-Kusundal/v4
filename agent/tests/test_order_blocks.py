"""An order block is the last down candle before the break of a swing high: by hand."""

from tradex_agent.order_blocks import build_order_blocks

# (open, high, low, close). Swing high 110 at bar 3; bar 6 is the last down candle
# before bar 9 closes above 110.
_RALLY = [
    (100, 101, 99, 100.5),
    (100.5, 103, 100, 102.5),
    (102.5, 106, 102, 105.5),
    (105.5, 110, 105, 108),
    (108, 108.5, 105, 105.5),
    (105.5, 106, 103, 103.5),
    (103.5, 104.5, 101.5, 102),
    (102, 106, 101.8, 105.5),
    (105.5, 109.5, 105, 109),
    (109, 112, 108.5, 111.5),
    (111.5, 113, 110.5, 112.5),
    (112.5, 114, 111, 113),
    (113, 114.5, 112, 114),
]


def _bars(rows: list[tuple[float, float, float, float]]) -> list[dict]:
    return [
        {
            "timestamp": f"2025-03-04T09:{15 + i:02d}:00",
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "volume": 10.0,
        }
        for i, (o, h, lo, c) in enumerate(rows)
    ]


def test_bullish_block_is_the_last_down_candle_before_the_break() -> None:
    out = build_order_blocks("ABC", _bars(_RALLY))
    assert out["ok"] and len(out["zones"]) == 1
    zone = out["zones"][0]
    assert (zone["label"], zone["kind"]) == ("Bull OB 1", "bullish")
    assert (zone["top"], zone["bottom"]) == (104.5, 101.5)
    assert zone["formed"] == "2025-03-04T09:21:00" and zone["confirmed"] == "2025-03-04T09:24:00"
    assert zone["broke_level"] == 110 and zone["status"] == "untested"


def test_a_return_into_the_zone_is_tested_and_a_close_through_drops_it() -> None:
    tested = build_order_blocks("ABC", _bars([*_RALLY, (114, 114, 103, 104)]))
    assert [z["status"] for z in tested["zones"] if z["kind"] == "bullish"] == ["tested"]
    broken = build_order_blocks("ABC", _bars([*_RALLY, (114, 114, 99, 100)]))
    assert [z for z in broken["zones"] if z["kind"] == "bullish"] == []


def test_too_few_bars_is_refused() -> None:
    out = build_order_blocks("ABC", _bars(_RALLY[:5]))
    assert out["ok"] is False and out["error"] == "not_enough_bars"
