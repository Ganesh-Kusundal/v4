"""Broker cap and last-minute resolution come from the adapter or named table."""
from dataclasses import dataclass
from datetime import time
from types import SimpleNamespace

from tradex_config.broker_limits import BrokerLimits
from tradex_domain.enums import Timeframe
from tradex_market_data.parallel_fetcher import _cap_for_broker
from tradex_market_data.sync_service import _resolve_last_1m


@dataclass
class _Broker:
    limits: object = None


def test_cap_prefers_adapter_limits() -> None:
    broker = _Broker(limits=BrokerLimits(max_intraday_days=7, last_1m=time(15, 10)))
    assert _cap_for_broker(broker, "dhan", Timeframe.M1) == 7


def test_cap_falls_back_to_named_limit_without_adapter_limits() -> None:
    assert _cap_for_broker(_Broker(), "dhan", Timeframe.M1) == 90
    assert _cap_for_broker(_Broker(), "upstox", Timeframe.M1) == 30
    assert _cap_for_broker(_Broker(), "dhan", Timeframe.D1) is None


def test_last_1m_prefers_adapter_limits_then_named_table() -> None:
    broker = _Broker(limits=BrokerLimits(max_intraday_days=90, last_1m=time(15, 10)))
    assert _resolve_last_1m(broker, "dhan") == time(15, 10)
    assert _resolve_last_1m(SimpleNamespace(), "upstox") == time(15, 29)
    assert _resolve_last_1m(SimpleNamespace(), "dhan") == time(15, 14)
