"""JS number semantics the parity fixtures were captured under."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal


def to_fixed(x: float, n: int) -> float:
    """``Number(x.toFixed(n))``: exact binary value, ties away from zero."""
    return float(Decimal(x).quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP))


def round_to_tick(price: float, tick: float = 0.05) -> float:
    tick = tick if math.isfinite(tick) and tick > 0 else 0.05
    return to_fixed(math.floor(price / tick + 0.5) * tick, 2)
