"""Watch the order flow of a few instruments, on the live feed or as a demo.

Everything is in memory: a restart loses it. A live watch copies the served bus's
quotes and depth into its :class:`OrderFlowBook`; a demo watch makes its own market
on its own thread and never touches the feed.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from random import Random
from typing import Any

from tradex_analytics.orderflow import OrderFlowBook
from tradex_domain.constants import DEFAULT_TICK_SIZE
from tradex_domain.instruments import instrument_from_id
from tradex_domain.market import Depth, Quote
from tradex_domain.value_objects import InstrumentId

log = logging.getLogger(__name__)

MAX_WATCHED = 3
_CLIENT = "orderflow"
_STALE_S = 10.0
#: Without a depth event for this long, a quote's own few levels are used instead.
_DEPTH_SILENT_S = 5.0
_DEMO_HISTORY_S = 300
_DEMO_STEP_S = 0.25
_DEMO_LEVELS = 20
_DEMO_PRICE = 1000


class WatchLimitError(RuntimeError):
    """Too many instruments are watched already; the message says which."""


class OrderFlowService:
    """The watched books, at most :data:`MAX_WATCHED` at once.

    Args:
        served_bus: the served session's bus, only read; unused by a demo.
        registry: the ``FeedRegistry`` live watches subscribe through.
        now: the clock, in epoch seconds.
        demo_thread: ``False`` runs no demo thread and leaves
            :meth:`DemoMarket.step` to the caller.
    """

    def __init__(
        self,
        served_bus: Any,
        registry: Any,
        *,
        now: Callable[[], float] = time.time,
        demo_thread: bool = True,
    ) -> None:
        self._bus = served_bus
        self._registry = registry
        self._now = now
        self._demo_thread = demo_thread
        # Held through a whole watch, unwatch or stop, feed calls included. The
        # feed's own thread and snapshot() never take it.
        self._control = threading.Lock()
        self._watches: dict[str, _LiveWatch | _DemoWatch] = {}

    def watch(
        self, instrument_id: str, demo: bool = False, tick_size: float | None = None
    ) -> None:
        """Start watching; a no-op when already watched in the same mode.

        The other mode's watch, if any, is replaced once the new one runs.
        """
        instrument = instrument_from_id(InstrumentId.parse(instrument_id))
        key = str(instrument.instrument_id)
        with self._control:
            old = self._watches.get(key)
            if old is not None and old.demo == demo:
                return
            if old is None and len(self._watches) >= MAX_WATCHED:
                raise WatchLimitError(
                    f"at most {MAX_WATCHED} instruments can be watched at once; "
                    f"stop one of {', '.join(self._watches)} first"
                )
            book = OrderFlowBook(
                float(tick_size or instrument.tick_size or DEFAULT_TICK_SIZE)
            )
            self._watches[key] = (
                _DemoWatch(book, self._now, key, self._demo_thread)
                if demo
                else _LiveWatch(book, self._now, instrument, self._bus, self._registry)
            )
            if old is not None:
                old.close()

    def unwatch(self, instrument_id: str) -> None:
        """Stop watching and leave the feed; a no-op when not watched."""
        with self._control:
            watch = self._watches.pop(str(InstrumentId.parse(instrument_id)), None)
            if watch is not None:
                watch.close()

    def watching(self) -> list[dict[str, Any]]:
        return [{"instrument": key, "demo": w.demo} for key, w in list(self._watches.items())]

    def snapshot(
        self, instrument_id: str, since_t: float = 0, since_trade: int = 0
    ) -> dict[str, Any] | None:
        """The book and how fresh it is, or ``None`` when not watched."""
        key = str(InstrumentId.parse(instrument_id))
        watch = self._watches.get(key)
        if watch is None:
            return None
        return {"instrument": key, "demo": watch.demo, **watch.snapshot(since_t, since_trade)}

    def stop(self) -> None:
        """Drop every watch. Idempotent."""
        with self._control:
            while self._watches:
                self._watches.popitem()[1].close()


class _Watch:
    """A book, its lock, and how fresh its quotes are."""

    demo = False

    def __init__(self, book: OrderFlowBook, now: Callable[[], float]) -> None:
        self._book = book
        self._now = now
        self._lock = threading.Lock()
        self._quoted_at: float | None = None
        self._depth_at: float | None = None

    def snapshot(self, since_t: float, since_trade: int) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            book = self._book.snapshot(now, since_t, since_trade)
            age = None if self._quoted_at is None else max(0.0, now - self._quoted_at)
        status, message = self._freshness(age, has_book=book["depth_levels"] > 0)
        return {"status": status, "message": message, "last_quote_age_s": age, **book}

    def _freshness(self, age: float | None, *, has_book: bool) -> tuple[str, str]:
        if age is None:
            return "waiting", "Waiting for the first quote; the market may be closed."
        if age > _STALE_S:
            return "stale", f"No quote for {age:.0f} s; the market may be closed."
        return "live", "" if has_book else "No order book received yet."


class _LiveWatch(_Watch):
    def __init__(
        self,
        book: OrderFlowBook,
        now: Callable[[], float],
        instrument: Any,
        bus: Any,
        registry: Any,
    ) -> None:
        super().__init__(book, now)
        self._instrument = instrument
        self._registry = registry
        # Before the feed, so its first events are not missed.
        self._subscriptions = [
            bus.of_type(Quote).subscribe(self._on_quote),
            bus.of_type(Depth).subscribe(self._on_depth),
        ]
        try:
            registry.subscribe((instrument,), depth="20", client=_CLIENT)
        except Exception:
            self._leave_bus()
            raise

    def _on_quote(self, quote: Quote) -> None:
        if quote.instrument.instrument_id != self._instrument.instrument_id:
            return
        with self._lock:
            now = self._quoted_at = self._now()
            self._book.on_quote(
                now,
                quote.ltp.value,
                quote.bid and quote.bid.value,
                quote.ask and quote.ask.value,
                quote.volume and quote.volume.value,
            )
            if quote.depth is not None and (
                self._depth_at is None or now - self._depth_at > _DEPTH_SILENT_S
            ):
                self._take(now, quote.depth)

    def _on_depth(self, depth: Depth) -> None:
        if depth.instrument.instrument_id != self._instrument.instrument_id:
            return
        with self._lock:
            now = self._depth_at = self._now()
            self._take(now, depth)

    def _take(self, now: float, depth: Depth) -> None:
        self._book.on_depth(
            now,
            [(price.value, size.value) for price, size in depth.bids],
            [(price.value, size.value) for price, size in depth.asks],
        )

    def _leave_bus(self) -> None:
        for subscription in self._subscriptions:
            subscription.dispose()

    def close(self) -> None:
        self._leave_bus()
        try:
            self._registry.unsubscribe((self._instrument,), client=_CLIENT)
        except Exception:  # noqa: BLE001 - the watch is over either way
            log.warning("order flow: feed unsubscribe failed", exc_info=True)


class _DemoWatch(_Watch):
    demo = True

    def __init__(
        self, book: OrderFlowBook, now: Callable[[], float], seed: str, thread: bool
    ) -> None:
        super().__init__(book, now)
        self._market = DemoMarket(book, seed)
        end = self._now()
        for i in range(int(_DEMO_HISTORY_S / _DEMO_STEP_S), 0, -1):
            self._market.step(end - i * _DEMO_STEP_S)
        self._quoted_at = end
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if thread:
            self._thread = threading.Thread(target=self._run, name="orderflow-demo", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(_DEMO_STEP_S):
            with self._lock:
                self._quoted_at = self._now()
                self._market.step(self._quoted_at)

    def _freshness(self, age: float | None, *, has_book: bool) -> tuple[str, str]:
        return "live", "Demo: made-up prices, not the market."

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)


class DemoMarket:
    """A made-up market: a random walk, resting walls and bursts of trades."""

    def __init__(self, book: OrderFlowBook, seed: str) -> None:
        self._book = book
        self._random = Random(seed)
        self._bid = round(_DEMO_PRICE / book.tick_size)  # prices here are in ticks
        self._sizes: dict[int, int] = {}
        self._walls: dict[int, tuple[int, float]] = {}  # price -> size, end time
        self._volume = 1
        self._burst_until = 0.0
        self._buy_share = 0.5

    def step(self, t: float) -> None:
        """Send one quote and then one book, both at time *t*."""
        rnd = self._random
        bid, ask = self._bid, self._bid + 1
        if rnd.random() < 0.01:
            self._burst_until = t + 5
            self._buy_share = rnd.choice((0.15, 0.85))
        burst = t < self._burst_until
        buying = rnd.random() < (self._buy_share if burst else 0.5)
        if burst or rnd.random() < 0.5:
            self._volume += rnd.randint(1, 150) * (8 if burst else 1)
        price = self._price(ask if buying else bid)
        self._book.on_quote(t, price, self._price(bid), self._price(ask), self._volume)

        if rnd.random() < 0.2:
            self._bid += 1 if buying else -1
        bids = [self._bid - i for i in range(_DEMO_LEVELS)]
        asks = [self._bid + 1 + i for i in range(_DEMO_LEVELS)]
        if rnd.random() < 0.01:
            wall = rnd.choice(bids[4:] + asks[4:])
            self._walls[wall] = (rnd.randint(4000, 9000), t + rnd.randint(60, 180))
        # A wall ends with its time, or once the price reaches it.
        self._walls = {
            p: wall for p, wall in self._walls.items()
            if wall[1] > t and p not in (bids[0], asks[0])
        }
        self._book.on_depth(t, self._side(bids), self._side(asks))

    def _side(self, prices: list[int]) -> list[tuple[float, int]]:
        for price in prices:
            if price not in self._sizes or self._random.random() < 0.1:
                self._sizes[price] = self._random.randint(100, 900)
        return [
            (self._price(p), self._walls[p][0] if p in self._walls else self._sizes[p])
            for p in prices
        ]

    def _price(self, ticks: int) -> float:
        return round(ticks * self._book.tick_size, 4)


__all__ = ["DemoMarket", "OrderFlowService", "WatchLimitError"]
