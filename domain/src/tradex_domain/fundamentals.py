"""Reference-data fundamentals contract (Phase 1: float, shares, face value, sector)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from tradex_domain.value_objects import InstrumentId

#: Field names a consumer may request via ``?fields=`` in Phase 1.
PHASE1_FIELDS: tuple[str, ...] = (
    "float_shares",
    "shares_outstanding",
    "face_value",
    "sector",
    "industry",
    "isin",
)

_INT_FIELDS = ("float_shares", "shares_outstanding")
_STR_FIELDS = ("source", "sector", "industry", "isin")


@dataclass(frozen=True, slots=True)
class FundamentalsSnapshot:
    """Immutable reference-data row for one instrument at one ``as_of`` date."""

    instrument_id: InstrumentId
    as_of: date
    source: str
    float_shares: int | None = None
    shares_outstanding: int | None = None
    face_value: Decimal | None = None
    sector: str | None = None
    industry: str | None = None
    isin: str | None = None

    def __post_init__(self) -> None:
        for name in _INT_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, int):
                raise TypeError(f"{name} must be int or None, got {type(value).__name__}")
        if self.face_value is not None and not isinstance(self.face_value, Decimal):
            object.__setattr__(self, "face_value", Decimal(str(self.face_value)))
        for name in _STR_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be str or None, got {type(value).__name__}")

    def to_dict(self) -> dict[str, object]:
        """Wire form; ``None`` fields omitted so consumers never see a spurious zero."""
        out: dict[str, object] = {
            "instrument_id": str(self.instrument_id),
            "as_of": self.as_of.isoformat(),
            "source": self.source,
        }
        for name in ("float_shares", "shares_outstanding"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.face_value is not None:
            out["face_value"] = str(self.face_value)
        for name in ("sector", "industry", "isin"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


class FundamentalsProvider(Protocol):
    """Pluggable fundamentals source. Implementations live in ``tradex_market_data``."""

    name: str

    def supports(self, capability: str) -> bool: ...

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]: ...


__all__ = ["PHASE1_FIELDS", "FundamentalsSnapshot", "FundamentalsProvider"]
