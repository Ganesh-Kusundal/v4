"""Market data objects (FDS 05 §6.1/§6.2/§6.8, decisions D-4/D-5/D-11)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

from tradex_domain.enums import ExchangeId, Timeframe
from tradex_domain.errors import CapabilityNotSupportedError
from tradex_domain.instruments import Instrument
from tradex_domain.market_calendar import IST, to_ist_naive
from tradex_domain.serialization import Serializable
from tradex_domain.value_objects import Price, Quantity

#: Venue-wide depth constraint: order-book depth for supported liquid exchanges.
#: NSE, NFO (derivatives), BSE, BFO, MCX (commodities).
_DEPTH_SUPPORTED_EXCHANGES: frozenset[str] = frozenset({
    ExchangeId.NSE,
    ExchangeId.NFO,
    ExchangeId.BSE,
    ExchangeId.BFO,
    ExchangeId.MCX,
})


def require_depth_supported(instrument: Instrument) -> None:
    """Raise ``CapabilityNotSupportedError`` unless *instrument* can carry a book."""
    if str(instrument.exchange) not in _DEPTH_SUPPORTED_EXCHANGES:
        raise CapabilityNotSupportedError(
            f"market depth is not supported on {instrument.exchange} "
            f"(supported: {sorted(_DEPTH_SUPPORTED_EXCHANGES)})"
        )


@dataclass(frozen=True, slots=True)
class OHLC(Serializable):
    open: Price
    high: Price
    low: Price
    close: Price

    @property
    def is_bullish(self) -> bool:
        return self.close.value > self.open.value

    @property
    def range(self) -> Price:
        """High minus low."""
        return Price(value=self.high.value - self.low.value)


@dataclass(frozen=True, slots=True)
class Depth(Serializable):
    instrument: Instrument
    bids: tuple[tuple[Price, Quantity], ...] = ()
    asks: tuple[tuple[Price, Quantity], ...] = ()
    timestamp: datetime | None = None

    def __post_init__(self) -> None:
        """Validate the book: bids must be price-descending, asks ascending.

        The best level is always ``bids[0]`` / ``asks[0]``, so producers must
        hand over an ordered book or the mismatch is loud at the boundary.
        """
        self._validate_side(self.bids, descending=True, side="bids")
        self._validate_side(self.asks, descending=False, side="asks")

    @staticmethod
    def _validate_side(
        levels: tuple[tuple[Price, Quantity], ...],
        *,
        descending: bool,
        side: str,
    ) -> None:
        previous: Decimal | None = None
        for level in levels:
            if (
                not isinstance(level, tuple)
                or len(level) != 2
                or not isinstance(level[0], Price)
                or not isinstance(level[1], Quantity)
            ):
                raise ValueError(f"Depth {side} levels must be (Price, Quantity) pairs")
            price = level[0].value
            if previous is not None:
                if descending and price > previous:
                    raise ValueError(
                        f"Depth {side} must be price-descending "
                        f"(got {price} after {previous})"
                    )
                if not descending and price < previous:
                    raise ValueError(
                        f"Depth {side} must be price-ascending "
                        f"(got {price} after {previous})"
                    )
            previous = price

    @property
    def best_bid(self) -> Price | None:
        """Highest bid price, or None if no bids."""
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Price | None:
        """Lowest ask price, or None if no asks."""
        return self.asks[0][0] if self.asks else None

    @property
    def mid_price(self) -> Price | None:
        """Mid-point between best bid and best ask."""
        if self.best_bid is None or self.best_ask is None:
            return None
        return Price(value=(self.best_bid.value + self.best_ask.value) / 2)

    @property
    def spread(self) -> Price | None:
        """Difference between best ask and best bid."""
        if self.best_bid is None or self.best_ask is None:
            return None
        return Price(value=self.best_ask.value - self.best_bid.value)


@dataclass(frozen=True, slots=True)
class Quote(Serializable):
    instrument: Instrument
    ltp: Price
    bid: Price | None = None
    ask: Price | None = None
    #: Broker's own previous-session close: day change must be single-source.
    prev_close: Price | None = None
    volume: Quantity | None = None
    open_interest: Quantity | None = None
    ohlc: OHLC | None = None
    depth: Depth | None = None
    #: Required, keyword-only: a quote carries the venue/feed time it was observed
    #: at; nothing may stamp "now" on its behalf.
    timestamp: datetime = field(kw_only=True)
    exchange: str = ""
    provider: str = ""
    metadata: dict[str, object] | None = None

    @property
    def spread(self) -> Price | None:
        """Ask minus bid, or None if either is missing."""
        if self.ask is None or self.bid is None:
            return None
        return Price(value=self.ask.value - self.bid.value)

    @property
    def mid_price(self) -> Price | None:
        """Average of ask and bid."""
        if self.ask is None or self.bid is None:
            return None
        return Price(value=(self.ask.value + self.bid.value) / 2)


@dataclass(frozen=True, slots=True)
class Candle(Serializable):
    instrument: Instrument
    timeframe: Timeframe
    ohlc: OHLC
    volume: Quantity
    timestamp: datetime
    #: ``False`` while the bar is still forming. A ``Candle`` has always meant a
    #: finished bar, so ``True`` is the default that keeps every existing
    #: construction meaning what it meant (recorded choice, W2A T1).
    closed: bool = True
    #: The exchange session this bar belongs to. ``None`` = not stated by the
    #: producer; it is never guessed from ``timestamp`` (naive IST in the lake,
    #: aware UTC on live paths), so nothing is defaulted into a wrong day.
    session_date: date | None = None

    @property
    def is_bullish(self) -> bool:
        return self.ohlc.close.value > self.ohlc.open.value

    @property
    def is_bearish(self) -> bool:
        return self.ohlc.close.value < self.ohlc.open.value


@dataclass(frozen=True, slots=True)
class HistoricalSeries(Serializable):
    """Canonical time-series return type (FDS 05 §6.2, D-5)."""

    instrument: Instrument
    timeframe: Timeframe
    candles: list[Candle]
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        # A series label its candles contradict is the F8 relabelling defect
        # made durable: the scanner used to build exactly this (any nonempty
        # buffer stamped with the requested timeframe) and every consumer
        # downstream trusted the label. Refusing at construction turns that
        # silent corruption into a loud error at the one site that can fix it.
        # Empty series stay valid ("no data" is a legitimate answer), and a
        # series of matching candles is the only other shape.
        for candle in self.candles:
            if candle.timeframe is not self.timeframe:
                raise ValueError(
                    f"HistoricalSeries timeframe {self.timeframe!r} does not "
                    f"match candle timeframe {candle.timeframe!r}"
                )

    def resample(self, timeframe: Timeframe) -> HistoricalSeries:
        from tradex_domain.market import _bucketize

        buckets = _bucketize(self.candles, timeframe)
        candles = [b for b in buckets.values()]
        # The window follows the bucketed candles, not the source window: a
        # query that asked wider than the data must not claim coverage the
        # buckets were clipped out of (Report 2 X8). Empty stays empty with
        # the source window, which is the only honest bound left.
        return HistoricalSeries(
            instrument=self.instrument,
            timeframe=timeframe,
            candles=candles,
            start=candles[0].timestamp if candles else self.start,
            end=candles[-1].timestamp if candles else self.end,
        )

    def __len__(self) -> int:
        return len(self.candles)

    def __iter__(self) -> object:
        return iter(self.candles)

    def __getitem__(self, index: int | slice) -> Candle | HistoricalSeries:  # type: ignore[valid-type]
        if isinstance(index, slice):
            sliced_candles = cast("list[Candle]", self.candles[index])
            return HistoricalSeries(
                instrument=self.instrument,
                timeframe=self.timeframe,
                candles=sliced_candles,
                start=sliced_candles[0].timestamp if sliced_candles else self.start,
                end=sliced_candles[-1].timestamp if sliced_candles else self.end,
            )
        return self.candles[index]


def _aggregate(chunk: list[Candle]) -> Candle:
    # Lazy import: ohlcv.py imports Candle from this module, so a module-level
    # import would cycle. By call time both are fully loaded.
    from tradex_domain.ohlcv import aggregate_candles

    return aggregate_candles(chunk)


def _bucketize(candles: list[Candle], timeframe: Timeframe) -> dict[int, Candle]:
    """Group M1 candles into one candle per bar of *timeframe*.

    The grid is :func:`tradex_domain.timeframe.bucket_start` — the one
    session-anchored definition, shared with the live aggregator and the bulk
    provider. It used to floor to the epoch here, which put 30m bars at 09:00
    and hourly ones at 08:30 while the live feed had already moved to the 09:15
    open: a 30 minute backtest and a 30 minute chart reading different bars.
    """
    from tradex_domain.timeframe import bucket_seconds, bucket_start

    seconds = bucket_seconds(timeframe)
    buckets: dict[int, list[Candle]] = {}
    for candle in candles:
        start = bucket_start(candle.timestamp, seconds)
        # Keyed on the true epoch second of the IST bucket start, so the keys
        # stay comparable and ordered across days; the candle itself is stamped
        # with the naive IST wall clock the datalake stores.
        key = int(start.replace(tzinfo=IST).timestamp())
        buckets.setdefault(key, []).append(candle)
    out: dict[int, Candle] = {}
    for key, chunk in buckets.items():
        agg = _aggregate(chunk)
        # Override timeframe to target (_aggregate uses the source candle's timeframe)
        # and timestamp to the bucket START, not the last candle's close time —
        # so M1→M5/D1 bars are open-aligned for indicators/backtests.
        out[key] = Candle(
            instrument=agg.instrument,
            timeframe=timeframe,
            ohlc=agg.ohlc,
            volume=agg.volume,
            timestamp=to_ist_naive(datetime.fromtimestamp(key, tz=UTC)),
        )
    return out


__all__ = [
    "Candle",
    "Depth",
    "HistoricalSeries",
    "OHLC",
    "Quote",
    "require_depth_supported",
]
