"""Point of control and value area on three prices: check them by hand."""

import pytest
from tradex_agent.volume_profile import build_volume_profile


def _bar(price: float, volume: float) -> dict:
    return {
        "timestamp": "2025-03-04T09:15:00",
        "open": price,
        "high": price,
        "low": price,
        "close": price,
        "volume": volume,
    }


def test_poc_is_the_heaviest_price_and_the_value_area_grows_to_70_percent() -> None:
    out = build_volume_profile("ABC", [_bar(100, 10), _bar(101, 50), _bar(102, 20)])
    assert out["ok"] and out["total_volume"] == 80 and out["bucket_size"] == 0.05
    # 50 at 101, then the heavier neighbour (20 at 102) reaches 70 of 80: past 70%.
    assert out["poc"] == pytest.approx(101)
    assert out["vah"] == pytest.approx(102) and out["val"] == pytest.approx(101)
    assert [lv["label"] for lv in out["levels"]] == ["VAH", "POC", "VAL"]
    top = out["heaviest_prices"][0]
    assert top == {"price": pytest.approx(101), "volume": 50, "share_pct": 62.5}


def test_bars_without_volume_are_refused() -> None:
    assert build_volume_profile("ABC", [_bar(100, 0)])["error"] == "no_volume"
