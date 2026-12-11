"""The ports the single-process runtime is wired through (W2A T1).

One definition per capability. ``protocols.py`` keeps the older names
(``EventStore``, ``MarketDataProvider``, ``OrderGateway``) as aliases of the
ports below for one wave — each alias is removed by the wave that owns its
callers, not forked here.

``IndicatorValue`` is one bar of one indicator: a mapping keyed by the spec's
plot names (single-output indicators use the key ``"value"``), warm-up plots
``None``. It is deliberately not a ``float`` alias — Bollinger, MACD, Ichimoku
and the rest emit several plots per bar.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from tradex_domain.enums import Timeframe
from tradex_domain.instruments import Instrument
from tradex_domain.value_objects import Price

if TYPE_CHECKING:
    from tradex_domain.events import DomainEvent

IndicatorValue = Mapping[str, float | None]


@runtime_checkable
class Clock(Protocol):
    """The only source of "now". Backtest/replay inject a deterministic one."""

    def now(self) -> datetime: ...


@runtime_checkable
class TradingClock(Clock, Protocol):
    """Clock with simulation controls (``advance``, ``is_live``)."""

    def advance(self, to: datetime) -> None: ...

    def is_live(self) -> bool: ...


@runtime_checkable
class MarketDataPort(Protocol):
    """Unified market data access across live, paper, backtest and replay."""

    def get_bar(
        self, instrument: Instrument, timeframe: Timeframe, ts: datetime
    ) -> object | None: ...

    def get_bars(
        self,
        instrument: Instrument,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> list: ...

    def get_quote(self, instrument: Instrument) -> object: ...

    def get_ltp(self, instrument: Instrument) -> Price: ...


@runtime_checkable
class BrokerOrdersPort(Protocol):
    """Unified order execution (live broker, paper, simulated)."""

    def submit_order(self, request: object) -> object: ...

    def cancel_order(self, order_id: object) -> object: ...

    def modify_order(self, order_id: object, request: object) -> object: ...

    def get_order(self, order_id: object) -> object: ...

    def get_fills(self, order_id: object) -> list: ...


@runtime_checkable
class JournalPort(Protocol):
    """Append-only domain event journal."""

    def append(self, event: DomainEvent) -> int: ...

    def replay(self, stream: str = "orders") -> Iterator[DomainEvent]: ...


@runtime_checkable
class LakePort(Protocol):
    """Read side of the historical bar store (the parquet datalake)."""

    def read(
        self, symbols: Iterable[str], start: datetime, end: datetime
    ) -> object: ...

    def symbols(self) -> list[str]: ...

    def date_range(self, symbol: str) -> tuple[datetime, datetime] | None: ...


@runtime_checkable
class EventSource(Protocol):
    """Anything that yields domain events in order (live bus, journal, replay)."""

    def events(self) -> Iterator[DomainEvent]: ...


__all__ = [
    "BrokerOrdersPort",
    "Clock",
    "EventSource",
    "IndicatorValue",
    "JournalPort",
    "LakePort",
    "MarketDataPort",
    "TradingClock",
]
