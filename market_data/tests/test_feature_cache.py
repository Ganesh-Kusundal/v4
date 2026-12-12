"""W3F T2 — the feature cache returns what a recompute would, and never stale.

A cache that is merely fast is a liability: a hit that does not equal the
recompute is a silent wrong answer, and the numbers look the same as a right
one. Every test here compares the hit against the recompute, or shows that a
changed input is a miss.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path

from tradex_market_data.features import FeatureCache, FeatureRequest
from tradex_market_data.lake_writer import LakeWriter

_START = datetime(2026, 6, 1)
_END = datetime(2026, 6, 30)


def _request(**overrides) -> FeatureRequest:
    base = dict(
        instrument="RELIANCE",
        calculation_id="sma",
        parameters={"length": 20},
        timeframe="1m",
        start=_START,
        end=_END,
        bars_digest="abc123",
    )
    base.update(overrides)
    return FeatureRequest(**base)


def _cache(root: Path) -> FeatureCache:
    return FeatureCache(LakeWriter(root))


def _values() -> list[float | None]:
    # A warmup of three unknown bars, then values: None must survive the round
    # trip, because "unknown" is not zero.
    return [None, None, None, 100.5, 101.25, 99.75]


def test_feature_cache_hit_equals_recompute(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    calls = {"n": 0}

    def compute() -> list[float | None]:
        calls["n"] += 1
        return _values()

    first = cache.get(_request(), compute)
    second = cache.get(_request(), compute)

    assert first == second == _values()
    assert calls["n"] == 1, "the second read recomputed instead of hitting"
    assert (cache.hits, cache.misses) == (1, 1)


def test_the_values_are_written_through_the_lake_writer(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.get(_request(), _values)

    path = cache.path_for(_request())
    assert path.is_file()
    assert path.parent == tmp_path / "features" / "RELIANCE"
    assert path.name == f"{_request().key()}.parquet"


def test_a_changed_bar_digest_is_a_miss(tmp_path: Path) -> None:
    """Same spec, different bars: the stored values are about other bars."""
    cache = _cache(tmp_path)
    calls = {"n": 0}

    def compute() -> list[float | None]:
        calls["n"] += 1
        return _values()

    cache.get(_request(), compute)
    cache.get(_request(bars_digest="def456"), compute)

    assert calls["n"] == 2
    assert cache.misses == 2


def test_a_changed_parameter_is_a_miss(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    calls = {"n": 0}

    def compute() -> list[float | None]:
        calls["n"] += 1
        return _values()

    cache.get(_request(), compute)
    cache.get(_request(parameters={"length": 50}), compute)

    assert calls["n"] == 2


def test_a_changed_window_is_a_miss(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.get(_request(), _values)
    cache.get(_request(end=datetime(2026, 7, 31)), _values)

    assert cache.misses == 2


def test_an_unchanged_request_is_stable_across_instances(tmp_path: Path) -> None:
    """The key is a hash of the inputs, not of the process."""
    _cache(tmp_path).get(_request(), _values)
    second = _cache(tmp_path)

    assert second.peek(_request()) == _values()
    assert second.misses == 0


def test_peek_does_not_compute(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    assert cache.peek(_request()) is None
    assert (cache.hits, cache.misses) == (0, 0)


def test_only_the_value_column_is_stored(tmp_path: Path) -> None:
    import pandas as pd

    cache = _cache(tmp_path)
    cache.put(_request(), [Decimal("1.5"), Decimal("2.5")])  # type: ignore[list-item]

    frame = pd.read_parquet(cache.path_for(_request()))
    assert list(frame.columns) == ["index", "value"]
