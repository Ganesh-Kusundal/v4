"""Unified signal construction and strategy registry."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from tradex_domain import OrderSide, Signal
from tradex_domain.strategy import Bracket

from tradex_strategy.core.brackets import REDUCE_ONLY_KEY, STOP_KEY, TARGET_KEY, _as_price


def build_signal(
    instrument: Any,
    direction: OrderSide,
    reason: str,
    timestamp: Any = None,
    *,
    strength: float = 1.0,
    stop: Decimal | float | None = None,
    target: Decimal | float | None = None,
    metadata: dict[str, Any] | None = None,
    reduce_only: bool = False,
) -> Signal:
    """``reduce_only`` marks an exit: it may close a position, never open one."""
    meta = dict(metadata) if metadata else {}
    if reduce_only:
        meta[REDUCE_ONLY_KEY] = True
    bracket = None
    if stop is not None and target is not None:
        lo, hi = _as_price(stop, STOP_KEY), _as_price(target, TARGET_KEY)
        if lo is not None and hi is not None:
            bracket = Bracket(stop=lo, target=hi)
        else:  # unusable value: old metadata path, so the order drops it loudly
            meta[STOP_KEY] = stop
            meta[TARGET_KEY] = target
    return Signal(
        instrument=instrument,
        direction=direction,
        strength=strength,
        reason=reason,
        metadata=meta,
        timestamp=timestamp,
        bracket=bracket,
    )


class StrategyRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, Any] = {}

    def register(self, name: str, instance: Any) -> None:
        self._strategies[name] = instance

    def get(self, name: str) -> Any | None:
        return self._strategies.get(name)

    def all(self) -> dict[str, Any]:
        return dict(self._strategies)


_registry = StrategyRegistry()


def register_strategy(name: str, instance: Any) -> None:
    _registry.register(name, instance)


def get_strategy(name: str) -> Any | None:
    return _registry.get(name)
