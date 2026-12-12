"""Read-only context views the engine hands to strategies (Phase 6-7).

``StrategyContext`` used to carry a live ``SessionFacade`` exposing
trade/portfolio/stream/scanner/state/bus — a leaky boundary through which a
strategy could reach services it has no business holding. That field is
gone: these views are the read-only replacement, and the engine owns the
state and hands the strategy something it can read but not write.

- :class:`MarketView` — the latest quote per instrument, as the engine saw
  it on the bus. A read-only window onto the engine's live store.
- :class:`PortfolioView` — a balance + positions snapshot taken when the
  context is built.

Both are deliberately mutator-free. If a strategy could write them, the
views would be a second, invisible order path — the exact failure mode the
``SessionFacade`` boundary had.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from tradex_domain.execution import Position
from tradex_domain.market import Quote
from tradex_domain.value_objects import Money, Price


class MarketView:
    """Read-only view of the latest quote per instrument.

    Wraps the engine's live store in a ``MappingProxyType``: reads see the
    latest quote, writes raise ``TypeError``, and construction is O(1) — it
    does not copy the store, so handing one out per event stays cheap at
    NIFTY-500 scale. (The analytics view is the same shape: a read-only
    facade over a live cache.)
    """

    __slots__ = ("_quotes", "_bars")

    def __init__(
        self,
        quotes: Mapping[Any, Quote],
        *,
        bars: Mapping[Any, Iterable[Any]] | None = None,
    ) -> None:
        # No copy: the proxy wraps the engine's own dict, so a later quote is
        # visible and no per-event allocation scales with the symbol count.
        self._quotes: Mapping[Any, Quote] = MappingProxyType(quotes)
        # Bar series by instrument, when the caller has them (W6A T3). The
        # series are snapshotted as tuples because a bar append during a run
        # must not silently change what an earlier ``at()`` call meant.
        self._bars: dict[Any, tuple[Any, ...]] | None = (
            None
            if bars is None
            else {
                getattr(key, "instrument_id", key): tuple(series)
                for key, series in bars.items()
            }
        )

    def quote(self, instrument: Any) -> Quote | None:
        """Latest quote for *instrument*, or None if none was seen."""
        return self._quotes.get(getattr(instrument, "instrument_id", instrument))

    def ltp(self, instrument: Any) -> Price | None:
        """Last traded price for *instrument*, or None if none was seen."""
        quote = self.quote(instrument)
        return None if quote is None else quote.ltp

    def at(self, ts: Any) -> dict[Any, Any]:
        """Every linked instrument's last bar at or before *ts*, keyed by id.

        This is the cross-instrument read a derivative strategy needs: an option
        bar at ``ts`` may be read against its underlying's state at ``ts``, and
        the underlying's *next* bar is never visible. Causality is enforced by
        the comparison, not by the caller's discipline, and a bar stamped
        exactly at ``ts`` counts as seen.

        An instrument with no bar at or before *ts* is absent from the result,
        not present with a ``None``: "no bar yet" and "a bar whose value is
        unknown" are different answers, and a strategy that could not tell them
        apart would read an unwarmed series as a zero.

        Order is by instrument id so two runs agree. Naive against aware
        timestamps raises ``ValueError`` instead of comparing wall clocks from
        two different timescales.
        """
        if not self._bars:
            return {}
        out: dict[Any, Any] = {}
        for key in sorted(self._bars, key=str):
            bar = _last_at_or_before(self._bars[key], ts)
            if bar is not None:
                out[key] = bar
        return out

    def bar_at(self, instrument: Any, ts: Any) -> Any | None:
        """*instrument*'s last bar at or before *ts*, or None."""
        if not self._bars:
            return None
        key = getattr(instrument, "instrument_id", instrument)
        return _last_at_or_before(self._bars.get(key, ()), ts)

    def __contains__(self, instrument_id: Any) -> bool:
        return instrument_id in self._quotes

    def __len__(self) -> int:
        return len(self._quotes)


class PortfolioView:
    """Read-only balance + positions snapshot."""

    __slots__ = ("_balance", "_positions")

    def __init__(
        self,
        balance: Money | None,
        positions: Iterable[Position],
    ) -> None:
        self._balance = balance
        self._positions: tuple[Position, ...] = tuple(positions)

    @property
    def balance(self) -> Money | None:
        """Account balance, or None when no balance provider is wired."""
        return self._balance

    @property
    def positions(self) -> tuple[Position, ...]:
        """Open positions at the time the context was built."""
        return self._positions

    def position_for(self, instrument: Any) -> Position | None:
        """The open position for *instrument*, or None."""
        inst_id = getattr(instrument, "instrument_id", instrument)
        for position in self._positions:
            if position.instrument.instrument_id == inst_id:
                return position
        return None


def _last_at_or_before(bars: tuple[Any, ...], ts: Any) -> Any | None:
    """The last bar in *bars* stamped at or before *ts* (a binary search).

    Bars are stored in time order by every producer, so the last one that is
    not later than *ts* is the answer — a bisect, not a scan, because this runs
    per instrument per event.
    """

    if not bars:
        return None
    first_stamp = bars[0].timestamp
    if (first_stamp.tzinfo is None) != (getattr(ts, "tzinfo", None) is None):
        raise ValueError(
            "at() was given a timestamp on a different timescale than the bars "
            f"(bar {first_stamp!r}, query {ts!r})"
        )
    lo, hi = 0, len(bars)
    while lo < hi:
        mid = (lo + hi) // 2
        if bars[mid].timestamp <= ts:
            lo = mid + 1
        else:
            hi = mid
    return bars[lo - 1] if lo else None


__all__ = ["MarketView", "PortfolioView"]
