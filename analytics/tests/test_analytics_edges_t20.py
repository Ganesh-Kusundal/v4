"""Task 20 item 7: analytics edges that hung or poisoned forever.

- ``price_buckets`` with a non-positive tick: step<0 looped forever
  (``p += step`` never reaches ``hi``), step=0 divided by zero — and a
  corrupt huge-range bar made an unbounded bucket list. Step must be
  positive and the bucket count capped, in the profile callers too.
- RSI on a perfectly flat series (avg_gain == avg_loss == 0) reported
  100.0 — maximally overbought for a market that never moved. Must be
  None (undefined), while all-gains stays 100 and all-losses stays 0.
- ``_rolling_sum`` returned all-None from the first interior None
  forever; like ``_sma_skip_none`` it must count bad entries in the
  window and resume once the window is clean again.
"""

from __future__ import annotations

import pytest
from tradex_analytics._math import _rolling_sum
from tradex_analytics.indicators import rsi
from tradex_analytics.profiles import (
    compute_tpo,
    compute_volume_profile,
    price_buckets,
)


class TestPriceBuckets:
    def test_zero_step_raises_value_error(self) -> None:
        with pytest.raises(ValueError):
            price_buckets(100.0, 101.0, 0.0)

    @pytest.mark.timeout(5)
    def test_negative_step_raises_instead_of_hanging(self) -> None:
        with pytest.raises(ValueError):
            price_buckets(100.0, 101.0, -0.05)

    @pytest.mark.timeout(5)
    def test_huge_range_bar_is_capped_not_materialised(self) -> None:
        with pytest.raises(ValueError):
            price_buckets(0.0, 1e9, 0.05)

    @pytest.mark.timeout(5)
    def test_volume_profile_cap_propagates(self) -> None:
        bars = [{"low": 0.0, "high": 1e9, "volume": 10}]
        with pytest.raises(ValueError):
            compute_volume_profile(bars, 0.05)

    @pytest.mark.timeout(5)
    def test_tpo_cap_propagates(self) -> None:
        bars = [{"low": 0.0, "high": 1e9}]
        with pytest.raises(ValueError):
            compute_tpo(bars, 1, 0.05)

    def test_normal_small_range_still_buckets(self) -> None:
        buckets = price_buckets(100.0, 100.2, 0.05)
        assert buckets[0] == 100.0
        assert buckets[-1] == 100.2
        assert len(buckets) == 5


class TestRsiFlatSeries:
    def test_flat_series_is_none_not_100(self) -> None:
        result = rsi([5.0] * 20, 14)
        assert result[:14] == [None] * 14
        assert result[14:] == [None] * 6

    def test_all_gains_still_100(self) -> None:
        rising = [float(i) for i in range(1, 30)]
        assert rsi(rising, 14)[-1] == 100.0

    def test_all_losses_still_0(self) -> None:
        falling = [float(i) for i in range(30, 1, -1)]
        assert rsi(falling, 14)[-1] == 0.0


class TestRollingSumResumes:
    def test_interior_none_blanks_only_its_window(self) -> None:
        out = _rolling_sum([1.0, 2.0, None, 4.0, 5.0, 6.0, 7.0], 3)  # type: ignore[arg-type]
        assert out[0:5] == [None] * 5
        assert out[5] == 15.0  # 4+5+6, first clean window after the gap
        assert out[6] == 18.0  # 5+6+7

    def test_no_none_behaves_as_before(self) -> None:
        assert _rolling_sum([1.0, 2.0, 3.0, 4.0], 2) == [None, 3.0, 5.0, 7.0]
