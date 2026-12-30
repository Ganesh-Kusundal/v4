"""Broker-specific limits and constraints.

One shape lives here:

* :class:`BrokerLimits` — the **per-broker** shape (``max_intraday_days``,
  ``last_1m``) that a single adapter exposes via ``BaseBroker.limits``. No
  adapter returns another broker's fields, and paper declares its own (no venue
  cap: both fields ``None``, because paper has no history source at all).
* ``LIMITS_BY_BROKER`` — the only aggregate: broker name -> that broker's own
  limits object. Callers read the named entry, never a merged object.
"""

from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class BrokerLimits:
    """Per-broker intraday limits — the shape ``BaseBroker.limits`` returns.

    ``max_intraday_days`` is the most days of intraday data one venue request
    serves (``None`` = no venue cap, or no history source). ``last_1m`` is
    the last NSE 1-minute stamp the venue's intraday endpoint actually
    returns (``None`` = no venue ceiling to classify against).
    """

    max_intraday_days: int | None
    last_1m: time | None


#: Dhan ``/charts/intraday`` serves at most 90 days per request and its NSE
#: 1-minute series stops at 15:14 (measured; see CLAUDE.md datalake facts).
DHAN_LIMITS = BrokerLimits(max_intraday_days=90, last_1m=time(15, 14))
#: Upstox serves at most 30 days of minute candles per request and the full
#: 09:15–15:29 session.
UPSTOX_LIMITS = BrokerLimits(max_intraday_days=30, last_1m=time(15, 29))
#: Paper is an in-memory simulation with no historical data source.
PAPER_LIMITS = BrokerLimits(max_intraday_days=None, last_1m=None)

# Non-optional reads of the two venues' ceilings, for code that needs a value.
assert DHAN_LIMITS.last_1m is not None and DHAN_LIMITS.max_intraday_days is not None
assert UPSTOX_LIMITS.last_1m is not None and UPSTOX_LIMITS.max_intraday_days is not None
DHAN_LAST_1M: time = DHAN_LIMITS.last_1m
DHAN_MAX_INTRADAY_DAYS: int = DHAN_LIMITS.max_intraday_days
UPSTOX_LAST_1M: time = UPSTOX_LIMITS.last_1m
UPSTOX_MAX_INTRADAY_DAYS: int = UPSTOX_LIMITS.max_intraday_days

#: Broker name -> that broker's own limits (never a merged aggregate).
LIMITS_BY_BROKER: dict[str, BrokerLimits] = {
    "dhan": DHAN_LIMITS,
    "upstox": UPSTOX_LIMITS,
    "paper": PAPER_LIMITS,
}


__all__ = [
    "DHAN_LAST_1M",
    "DHAN_LIMITS",
    "DHAN_MAX_INTRADAY_DAYS",
    "LIMITS_BY_BROKER",
    "PAPER_LIMITS",
    "UPSTOX_LAST_1M",
    "UPSTOX_LIMITS",
    "UPSTOX_MAX_INTRADAY_DAYS",
    "BrokerLimits",
]
