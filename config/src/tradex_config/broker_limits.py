"""Broker-specific limits and constraints.

Centralizes broker-specific configuration constants like intraday day limits
to avoid scattered magic values across the codebase.

Two shapes live here:

* :class:`BrokerLimits` — the **per-broker** shape (``max_intraday_days``,
  ``last_1m``) a single adapter exposes via ``BaseBroker.limits``. No adapter
  returns another broker's fields, and paper declares its own (no venue cap:
  both fields ``None``, because paper has no history source at all).
* :class:`BrokerIntradayLimits` / ``BROKER_LIMITS`` — the legacy aggregate
  singleton holding every broker's fields in one object. Kept until the
  remaining broker-name-keyed readers (parallel fetcher, gap detector, sync
  service) switch to ``BaseBroker.limits`` (W1B/W3B); its values are the same
  numbers, sourced from the per-broker constants below where a field exists.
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

#: Broker name -> that broker's own limits (never a merged aggregate).
LIMITS_BY_BROKER: dict[str, BrokerLimits] = {
    "dhan": DHAN_LIMITS,
    "upstox": UPSTOX_LIMITS,
    "paper": PAPER_LIMITS,
}


@dataclass(frozen=True)
class BrokerIntradayLimits:
    """Legacy aggregate of every broker's intraday fields (see module docstring)."""

    dhan_max_days: int = DHAN_LIMITS.max_intraday_days or 90
    upstox_max_days: int = UPSTOX_LIMITS.max_intraday_days or 30
    dhan_last_1m: time = DHAN_LIMITS.last_1m or time(15, 14)


# Singleton instance for easy import
BROKER_LIMITS = BrokerIntradayLimits()
