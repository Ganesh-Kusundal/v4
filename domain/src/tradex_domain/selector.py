"""Pure domain intraday selector contract (`tradex_domain.selector`).

Defines the immutable configuration (`SelectorSpec`), candidate snapshot
(`IntradayCandidate`), ranked output (`DailyWatchlist`), and deterministic
ranking function (`rank_intraday_candidates`) using stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

SELECTOR_RANK_CHOICES: tuple[str, ...] = (
    "rel_vol",
    "pre_ret",
    "gap_pct",
    "orb_strength",
    "abs_morn_x_or",
)
_ABS_MORN_X_OR_MIN_BARS = 20
_DIRECTIONS: tuple[str, ...] = ("long", "short", "both")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2})$")
_HUNDRED = Decimal("100")
_ZERO = Decimal("0")
_ONE = Decimal("1")


class SelectorError(ValueError):
    """Raised when a selector specification or input violates domain invariants."""


def _validate_int_range(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SelectorError(f"{name} must be an integer, got {value!r}")
    if not (low <= value <= high):
        raise SelectorError(f"{name} must be in [{low}, {high}], got {value}")
    return value


def _validate_decimal(name: str, value: Any, *, allow_none: bool = False) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise SelectorError(f"{name} must not be None")
    if not isinstance(value, Decimal) or not value.is_finite():
        raise SelectorError(f"{name} must be a finite Decimal, got {value!r}")
    return value


def _parse_decimal(name: str, raw: Any, *, allow_none: bool = True) -> Decimal | None:
    if raw is None:
        if allow_none:
            return None
        raise SelectorError(f"{name} must not be None")
    if isinstance(raw, bool):
        raise SelectorError(f"{name} must not be a bool")
    try:
        val = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise SelectorError(f"invalid Decimal for {name}: {raw!r}") from exc
    if not val.is_finite():
        raise SelectorError(f"{name} must be finite, got {raw!r}")
    return val


def _validate_scan_time(value: Any) -> str:
    if not isinstance(value, str):
        raise SelectorError(f"scan_time must be a string, got {value!r}")
    match = _TIME_RE.fullmatch(value)
    if match is None:
        raise SelectorError(f"scan_time must be HH:MM, got {value!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise SelectorError(f"scan_time is not a valid wall-clock time: {value!r}")
    if not ("09:20" <= value <= "11:30"):
        raise SelectorError(f"scan_time must be between 09:20 and 11:30, got {value!r}")
    return value


def _fmt_decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = value.normalize()
    # Avoid scientific notation (e.g. 1E+2) for clean canonical serialization.
    return format(normalized, "f") if normalized != _ZERO else "0"


@dataclass(frozen=True, slots=True)
class SelectorSpec:
    """Validated, hashable specification for intraday candidate selection."""

    scan_time: str = "09:45"
    rank_by: str = "rel_vol"
    top_k: int = 5
    direction: str = "long"
    min_price: Decimal = Decimal("50")
    max_price: Decimal | None = None
    vol_lookback_days: int = 14
    above_sma_days: int | None = 20
    gap_min_pct: Decimal | None = None
    gap_max_pct: Decimal | None = None
    pre_ret_min_pct: Decimal | None = None
    pre_ret_max_pct: Decimal | None = None
    rel_vol_min: Decimal | None = Decimal("1.5")
    close_pos_min: Decimal | None = None

    def __post_init__(self) -> None:
        _validate_scan_time(self.scan_time)
        if self.rank_by not in SELECTOR_RANK_CHOICES:
            raise SelectorError(
                f"rank_by must be one of {SELECTOR_RANK_CHOICES}, got {self.rank_by!r}"
            )
        _validate_int_range("top_k", self.top_k, 1, 15)
        if self.direction not in _DIRECTIONS:
            raise SelectorError(
                f"direction must be one of {_DIRECTIONS}, got {self.direction!r}"
            )

        min_px = _validate_decimal("min_price", self.min_price)
        assert min_px is not None
        if min_px < _ZERO:
            raise SelectorError(f"min_price must be >= 0, got {min_px}")
        max_px = _validate_decimal("max_price", self.max_price, allow_none=True)
        if max_px is not None and max_px < min_px:
            raise SelectorError(f"max_price ({max_px}) must be >= min_price ({min_px})")

        _validate_int_range("vol_lookback_days", self.vol_lookback_days, 3, 60)
        if self.above_sma_days is not None:
            _validate_int_range("above_sma_days", self.above_sma_days, 5, 200)

        gap_min = _validate_decimal("gap_min_pct", self.gap_min_pct, allow_none=True)
        gap_max = _validate_decimal("gap_max_pct", self.gap_max_pct, allow_none=True)
        if gap_min is not None and gap_max is not None and gap_min > gap_max:
            raise SelectorError(f"gap_min_pct ({gap_min}) must be <= gap_max_pct ({gap_max})")

        pre_min = _validate_decimal("pre_ret_min_pct", self.pre_ret_min_pct, allow_none=True)
        pre_max = _validate_decimal("pre_ret_max_pct", self.pre_ret_max_pct, allow_none=True)
        if pre_min is not None and pre_max is not None and pre_min > pre_max:
            raise SelectorError(
                f"pre_ret_min_pct ({pre_min}) must be <= pre_ret_max_pct ({pre_max})"
            )

        rel_vol = _validate_decimal("rel_vol_min", self.rel_vol_min, allow_none=True)
        if rel_vol is not None and rel_vol < _ZERO:
            raise SelectorError(f"rel_vol_min must be >= 0, got {rel_vol}")

        close_pos = _validate_decimal("close_pos_min", self.close_pos_min, allow_none=True)
        if close_pos is not None and not (_ZERO <= close_pos <= _ONE):
            raise SelectorError(f"close_pos_min must be in [0, 1], got {close_pos}")

    @property
    def before_scan_only(self) -> bool:
        """`abs_morn_x_or` uses bars that start before `scan_time`; other rules include it."""
        return self.rank_by == "abs_morn_x_or"

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dictionary with canonical Decimal strings."""
        return {
            "scan_time": self.scan_time,
            "rank_by": self.rank_by,
            "top_k": self.top_k,
            "direction": self.direction,
            "min_price": _fmt_decimal(self.min_price),
            "max_price": _fmt_decimal(self.max_price),
            "vol_lookback_days": self.vol_lookback_days,
            "above_sma_days": self.above_sma_days,
            "gap_min_pct": _fmt_decimal(self.gap_min_pct),
            "gap_max_pct": _fmt_decimal(self.gap_max_pct),
            "pre_ret_min_pct": _fmt_decimal(self.pre_ret_min_pct),
            "pre_ret_max_pct": _fmt_decimal(self.pre_ret_max_pct),
            "rel_vol_min": _fmt_decimal(self.rel_vol_min),
            "close_pos_min": _fmt_decimal(self.close_pos_min),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SelectorSpec:
        """Deserialize and validate a `SelectorSpec` from a mapping."""
        if not isinstance(data, Mapping):
            raise SelectorError(f"SelectorSpec.from_dict expects a Mapping, got {type(data)!r}")
        min_price = _parse_decimal("min_price", data.get("min_price", "50"), allow_none=False)
        assert min_price is not None
        return cls(
            scan_time=data.get("scan_time", "09:45"),
            rank_by=data.get("rank_by", "rel_vol"),
            top_k=data.get("top_k", 5),
            direction=data.get("direction", "long"),
            min_price=min_price,
            max_price=_parse_decimal("max_price", data.get("max_price")),
            vol_lookback_days=data.get("vol_lookback_days", 14),
            above_sma_days=data.get("above_sma_days", 20),
            gap_min_pct=_parse_decimal("gap_min_pct", data.get("gap_min_pct")),
            gap_max_pct=_parse_decimal("gap_max_pct", data.get("gap_max_pct")),
            pre_ret_min_pct=_parse_decimal("pre_ret_min_pct", data.get("pre_ret_min_pct")),
            pre_ret_max_pct=_parse_decimal("pre_ret_max_pct", data.get("pre_ret_max_pct")),
            rel_vol_min=_parse_decimal("rel_vol_min", data.get("rel_vol_min", "1.5")),
            close_pos_min=_parse_decimal("close_pos_min", data.get("close_pos_min")),
        )

    @property
    def selector_hash(self) -> str:
        """Return deterministic SHA-256 hex digest of the canonical spec."""
        canonical = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class IntradayCandidate:
    """Point-in-time intraday snapshot for a single symbol at `scan_time`."""

    symbol: str
    day: date
    open_px: Decimal
    scan_px: Decimal
    hi_scan: Decimal
    lo_scan: Decimal
    prev_close: Decimal
    prev_sma: Decimal | None
    scan_volume: int
    avg_scan_volume: Decimal
    hist_vol_count: int
    scan_bars: int = 0

    @property
    def gap_pct(self) -> Decimal:
        """Overnight gap percentage from previous close to day open."""
        if self.prev_close <= _ZERO:
            return _ZERO
        return (self.open_px - self.prev_close) / self.prev_close * _HUNDRED

    @property
    def pre_ret_pct(self) -> Decimal:
        """Intraday return percentage from day open to scan price."""
        if self.open_px <= _ZERO:
            return _ZERO
        return (self.scan_px - self.open_px) / self.open_px * _HUNDRED

    @property
    def rel_vol(self) -> Decimal:
        """Relative volume ratio against historical average scan volume."""
        if self.avg_scan_volume <= _ZERO:
            return _ZERO
        return Decimal(self.scan_volume) / self.avg_scan_volume

    @property
    def close_pos(self) -> Decimal:
        """Position of scan price within the [lo_scan, hi_scan] range in [0, 1]."""
        span = self.hi_scan - self.lo_scan
        if span <= _ZERO:
            return _ZERO
        return (self.scan_px - self.lo_scan) / span

    @property
    def orb_strength(self) -> Decimal:
        """Opening-range breakout strength: `pre_ret_pct * rel_vol`."""
        return self.pre_ret_pct * self.rel_vol

    @property
    def or_width_pct(self) -> Decimal:
        """High-low range up to the scan as a percentage of the day open."""
        if self.open_px <= _ZERO:
            return _ZERO
        return (self.hi_scan - self.lo_scan) / self.open_px * _HUNDRED


@dataclass(frozen=True, slots=True)
class DailyWatchlist:
    """Deterministic ranked watchlist output for a single trading day."""

    day: date
    scan_time: str
    picks: tuple[str, ...]
    scores: Mapping[str, Decimal]


def _passes_filters(c: IntradayCandidate, spec: SelectorSpec, day: date) -> bool:
    if c.day != day:
        return False
    if c.open_px <= _ZERO or c.scan_px <= _ZERO:
        return False
    if spec.rank_by == "abs_morn_x_or":
        # Same-day rule: needs enough bars today, not a prior-day baseline.
        if c.scan_bars < _ABS_MORN_X_OR_MIN_BARS:
            return False
    elif (
        c.hist_vol_count < spec.vol_lookback_days
        or c.avg_scan_volume <= _ZERO
        or c.prev_close <= _ZERO
    ):
        return False
    if c.scan_px < spec.min_price:
        return False
    if spec.max_price is not None and c.scan_px > spec.max_price:
        return False

    if spec.above_sma_days is not None:
        if spec.direction == "long" and (c.prev_sma is None or c.scan_px <= c.prev_sma):
            return False
        if spec.direction == "short" and (c.prev_sma is None or c.scan_px >= c.prev_sma):
            return False

    if spec.gap_min_pct is not None and c.gap_pct < spec.gap_min_pct:
        return False
    if spec.gap_max_pct is not None and c.gap_pct > spec.gap_max_pct:
        return False
    if spec.pre_ret_min_pct is not None and c.pre_ret_pct < spec.pre_ret_min_pct:
        return False
    if spec.pre_ret_max_pct is not None and c.pre_ret_pct > spec.pre_ret_max_pct:
        return False
    if spec.rel_vol_min is not None and c.rel_vol < spec.rel_vol_min:
        return False
    if spec.close_pos_min is not None and c.close_pos < spec.close_pos_min:
        return False
    return True


def _directional_value(val: Decimal, direction: str) -> Decimal:
    if direction == "short":
        return -val
    if direction == "both":
        return abs(val)
    return val


def _rank_score(c: IntradayCandidate, spec: SelectorSpec) -> Decimal:
    if spec.rank_by == "rel_vol":
        return c.rel_vol
    if spec.rank_by == "pre_ret":
        return _directional_value(c.pre_ret_pct, spec.direction)
    if spec.rank_by == "gap_pct":
        return _directional_value(c.gap_pct, spec.direction)
    if spec.rank_by == "abs_morn_x_or":
        return abs(c.pre_ret_pct) * c.or_width_pct
    return _directional_value(c.orb_strength, spec.direction)


def _sort_key(c: IntradayCandidate, spec: SelectorSpec) -> tuple[Decimal, Decimal, Decimal, str]:
    primary = _rank_score(c, spec)
    if spec.rank_by == "abs_morn_x_or":
        return (-primary, _ZERO, _ZERO, c.symbol)
    pre_ret_tie = _directional_value(c.pre_ret_pct, spec.direction)
    return (-primary, -pre_ret_tie, -c.rel_vol, c.symbol)


def rank_intraday_candidates(
    candidates: Sequence[IntradayCandidate],
    spec: SelectorSpec,
    *,
    day: date,
) -> DailyWatchlist:
    """Filter, deterministically rank, and truncate intraday candidates to top-K."""
    eligible = [c for c in candidates if _passes_filters(c, spec, day)]
    ranked = sorted(eligible, key=lambda c: _sort_key(c, spec))[: spec.top_k]
    return DailyWatchlist(
        day=day,
        scan_time=spec.scan_time,
        picks=tuple(c.symbol for c in ranked),
        scores={c.symbol: _rank_score(c, spec) for c in ranked},
    )


__all__ = [
    "SELECTOR_RANK_CHOICES",
    "DailyWatchlist",
    "IntradayCandidate",
    "SelectorError",
    "SelectorSpec",
    "rank_intraday_candidates",
]
