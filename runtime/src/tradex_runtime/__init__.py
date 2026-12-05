"""Runtime utilities for the TradeX v4 trading platform.

Provides boot composition root, trading calendar, metrics, and live
broker construction.

Exports are lazy (PEP 562, T19b): importing a light submodule such as
``tradex_runtime.data_only`` — the gateway's data-plane entry — must not
drag the full trading spine (``startup`` -> execution/strategy) into the
importing process. ``from tradex_runtime import boot`` and friends resolve
on first access exactly as before.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tradex_domain.market_calendar import NSETradingCalendar

    from tradex_runtime.clocks import LiveClock, ReplayClock, SimClock
    from tradex_runtime.context import RuntimeContext
    from tradex_runtime.environments import (
        EnvironmentFactory,
        EnvironmentType,
        TradingEnvironment,
    )
    from tradex_runtime.live import (
        build_broker_from_env,
        build_dhan_from_env,
        build_upstox_from_env,
        load_env_file,
        provider_environment,
        resolve_fetch,
    )
    from tradex_runtime.metrics import MetricsRegistry
    from tradex_runtime.session import SessionState, TradingSession
    from tradex_runtime.startup import boot
    from tradex_runtime.streaming import (
        BackendStreamSubscription,
        StreamSubscription,
    )

__all__ = [
    "BackendStreamSubscription",
    "EnvironmentFactory",
    "EnvironmentType",
    "LiveClock",
    "MetricsRegistry",
    "NSETradingCalendar",
    "ReplayClock",
    "RuntimeContext",
    "SessionState",
    "SimClock",
    "StreamSubscription",
    "TradingEnvironment",
    "TradingSession",
    "boot",
    "build_broker_from_env",
    "build_dhan_from_env",
    "build_upstox_from_env",
    "load_env_file",
    "provider_environment",
    "resolve_fetch",
]

_LAZY_IMPORTS: dict[str, str] = {
    "BackendStreamSubscription": "tradex_runtime.streaming",
    "EnvironmentFactory": "tradex_runtime.environments",
    "EnvironmentType": "tradex_runtime.environments",
    "LiveClock": "tradex_runtime.clocks",
    "MetricsRegistry": "tradex_runtime.metrics",
    "NSETradingCalendar": "tradex_domain.market_calendar",
    "ReplayClock": "tradex_runtime.clocks",
    "RuntimeContext": "tradex_runtime.context",
    "SessionState": "tradex_runtime.session",
    "SimClock": "tradex_runtime.clocks",
    "StreamSubscription": "tradex_runtime.streaming",
    "TradingEnvironment": "tradex_runtime.environments",
    "TradingSession": "tradex_runtime.session",
    "boot": "tradex_runtime.startup",
    "build_broker_from_env": "tradex_runtime.live",
    "build_dhan_from_env": "tradex_runtime.live",
    "build_upstox_from_env": "tradex_runtime.live",
    "load_env_file": "tradex_runtime.live",
    "provider_environment": "tradex_runtime.live",
    "resolve_fetch": "tradex_runtime.live",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_IMPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
