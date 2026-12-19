"""Point-in-time market regime value objects and VIX bucket classification."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType

VIX_LOW = Decimal("13")
VIX_HIGH = Decimal("18")

_VALID_TRENDS = frozenset({"up", "chop", "down"})
_VALID_VIX_BUCKETS = frozenset({"low", "normal", "high"})
_VALID_SOURCES = frozenset({"indices", "synthetic_proxy", "unavailable"})


def classify_vix(vix_level: Decimal | None) -> str | None:
    """Classify an India VIX level into ``low`` (<13), ``normal`` (<=18), or ``high`` (>18)."""
    if vix_level is None:
        return None
    if vix_level < VIX_LOW:
        return "low"
    if vix_level <= VIX_HIGH:
        return "normal"
    return "high"


@dataclass(frozen=True, slots=True)
class MarketRegimePoint:
    """Immutable point-in-time snapshot of market regime and breadth."""

    timestamp: datetime
    index_trend: str | None
    vix_level: Decimal | None
    vix_bucket: str | None
    breadth_pct: Decimal | None
    sector_rs: Mapping[str, Decimal] = field(default_factory=lambda: MappingProxyType({}))
    source: str = "unavailable"

    def __post_init__(self) -> None:
        if self.index_trend is not None and self.index_trend not in _VALID_TRENDS:
            raise ValueError(f"invalid index_trend: {self.index_trend!r}")
        if self.vix_bucket is not None and self.vix_bucket not in _VALID_VIX_BUCKETS:
            raise ValueError(f"invalid vix_bucket: {self.vix_bucket!r}")
        if self.source not in _VALID_SOURCES:
            raise ValueError(f"invalid source: {self.source!r}")
        if not isinstance(self.sector_rs, MappingProxyType):
            object.__setattr__(self, "sector_rs", MappingProxyType(dict(self.sector_rs)))


__all__ = [
    "MarketRegimePoint",
    "VIX_HIGH",
    "VIX_LOW",
    "classify_vix",
]
