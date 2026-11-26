"""Reference-data fundamentals contract (Phase 1: float, shares, face value, sector)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol, runtime_checkable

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
        if not isinstance(self.instrument_id, InstrumentId):
            raise TypeError(
                f"instrument_id must be InstrumentId, got {type(self.instrument_id).__name__}"
            )
        # datetime is a subclass of date but would leak a timestamp onto the wire.
        if isinstance(self.as_of, datetime) or not isinstance(self.as_of, date):
            raise TypeError(f"as_of must be date, got {type(self.as_of).__name__}")
        for name in _INT_FIELDS:
            value = getattr(self, name)
            # bool is a subclass of int; reject it so True never serializes as 1.
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError(f"{name} must be int or None, got {type(value).__name__}")
        if self.face_value is not None and not isinstance(self.face_value, Decimal):
            try:
                object.__setattr__(self, "face_value", Decimal(str(self.face_value)))
            except InvalidOperation as exc:
                raise ValueError(f"face_value is not a valid decimal: {self.face_value!r}") from exc
        for name in _STR_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be str or None, got {type(value).__name__}")

    def to_dict(self) -> dict[str, object]:
        """Wire form; ``None`` fields omitted so consumers never see a spurious zero.

        There is intentionally no ``from_dict``: store reload is Task 2.
        """
        out: dict[str, object] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if value is None:
                continue
            if f.name == "instrument_id":
                out[f.name] = str(value)
            elif f.name == "as_of":
                out[f.name] = value.isoformat()
            elif f.name == "face_value":
                out[f.name] = str(value)
            else:
                out[f.name] = value
        return out


@runtime_checkable
class FundamentalsProvider(Protocol):
    """Pluggable fundamentals source. Implementations live in ``tradex_market_data``."""

    name: str

    def supports(self, capability: str) -> bool: ...

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]: ...


__all__ = ["PHASE1_FIELDS", "FundamentalsSnapshot", "FundamentalsProvider"]
