"""JS number-formatting semantics (``Number(x.toFixed(n))``, ``Math.round``) for TS parity.

Python ``round`` is half-even on exact binary ties; JS rounds the exact binary value half up
(away from zero for ``toFixed``). Local to analytics: it must not import application code.
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal


def to_fixed_str(x: float, n: int) -> str:
    """``x.toFixed(n)`` for finite ``x`` (exact binary value, ties away from zero)."""
    return str(Decimal(x).quantize(Decimal(1).scaleb(-n), rounding=ROUND_HALF_UP))


def r(x: float, n: int) -> float:
    """``Number(x.toFixed(n))``; non-finite values pass through."""
    return float(to_fixed_str(x, n)) if math.isfinite(x) else x


def js_round(x: float) -> int:
    """``Math.round``: ties toward +infinity."""
    return math.floor(x + 0.5)
