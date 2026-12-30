"""Per-broker limits live in LIMITS_BY_BROKER; no legacy aggregate."""
import pytest
from tradex_config import broker_limits as bl


def test_limits_by_broker_maps_each_venue_to_its_own_object() -> None:
    assert bl.LIMITS_BY_BROKER == {
        "dhan": bl.DHAN_LIMITS,
        "upstox": bl.UPSTOX_LIMITS,
        "paper": bl.PAPER_LIMITS,
    }
    assert bl.DHAN_LIMITS.max_intraday_days == 90
    assert bl.UPSTOX_LIMITS.max_intraday_days == 30
    assert bl.PAPER_LIMITS.max_intraday_days is None


def test_legacy_aggregate_is_gone() -> None:
    assert not hasattr(bl, "BROKER_LIMITS")
    assert not hasattr(bl, "BrokerIntradayLimits")


def test_limits_are_frozen() -> None:
    with pytest.raises(Exception):
        bl.DHAN_LIMITS.max_intraday_days = 10  # type: ignore[misc]
