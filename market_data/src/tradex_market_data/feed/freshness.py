"""FreshnessTracker: sole owner of tick-freshness state (C11 separation).

Tracks, per instrument:
- ``last_tick`` — freshness timestamp, including switch baselines (a
  baseline reset makes an instrument "fresh" without any tick arriving);
- ``last_real_tick`` — only actual published ticks. This is the signal
  that distinguishes "feed was alive, then died" (switch-eligible) from
  "instrument is simply quiet / never ticked" (never switch on it).

Also owns market-session gating: staleness only counts while at least one
wanted instrument's market is open (NSE calendar; MCX 09:00–23:30 window).
Thread-safe: broker recv threads record ticks while the supervisor actor
reads staleness concurrently.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from datetime import datetime
from datetime import time as _time_of_day

from tradex_domain.instruments import Instrument
from tradex_domain.market_calendar import IST, NSETradingCalendar


class FreshnessTracker:
    def __init__(
        self,
        clock: Callable[[], float],
        *,
        stale_after_seconds: float,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock
        self._stale_after = stale_after_seconds
        self._wall_clock = wall_clock or (lambda: datetime.now(IST))
        self._nse_calendar = NSETradingCalendar()
        self._lock = threading.RLock()
        self.last_tick: dict[str, float] = {}
        self.last_real_tick: dict[str, float] = {}

    def record_tick(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            self.last_tick[key] = now
            self.last_real_tick[key] = now

    def reset_baseline(self, keys: Iterable[str], now: float) -> None:
        """Mark instruments fresh as of a switch, without inventing ticks."""
        with self._lock:
            for key in keys:
                self.last_tick[key] = now

    def prune(self, wanted_keys: set[str]) -> None:
        with self._lock:
            for key in list(self.last_tick):
                if key not in wanted_keys:
                    self.last_tick.pop(key, None)
            for key in list(self.last_real_tick):
                if key not in wanted_keys:
                    self.last_real_tick.pop(key, None)

    def stale_instruments(self, now: float, wanted: set[str]) -> list[str]:
        with self._lock:
            return sorted(
                key
                for key in wanted
                if now - self.last_tick.get(key, 0.0) > self._stale_after
            )

    def switch_eligible(self, keys: set[str]) -> bool:
        """All-stale is only a broker-death signal if the feed was ever
        proven alive on these instruments (a real tick exists)."""
        with self._lock:
            return any(key in self.last_real_tick for key in keys)

    def freshest_tick(self) -> float | None:
        with self._lock:
            return max(self.last_tick.values(), default=None)

    def instrument_market_open(self, instrument: Instrument) -> bool:
        now = self._wall_clock()
        exchange = str(instrument.instrument_id.exchange).upper()
        if exchange == "MCX":
            return now.weekday() < 5 and _time_of_day(9, 0) <= now.time() <= _time_of_day(23, 30)
        return self._nse_calendar.is_market_open(now)

    def any_market_open(self, instruments: Iterable[Instrument]) -> bool:
        return any(self.instrument_market_open(inst) for inst in instruments)
