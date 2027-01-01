"""Run tick lab through today's session on live quotes and simulated fills.

The session is apart from the served one: its own pipeline, bus and cash. All it
takes from the server is a copy of the picks' quotes, and it can only send orders
to its own :class:`SimulatedFillSource`. State is in memory: a restart loses it.

Quotes reach it in two steps. The handler on the served bus only queues them, so
paper work never holds up the live order path; :meth:`TickLabPaperSession.poll`,
on the session's own thread, trades them.

Hand-over from stored to live bars: the feed is subscribed during some minute P,
which the feed therefore saw only in part. The session waits for the stored bars
of P, warms up through P, and drops every quote of P or earlier. So each minute
comes from one source, whole, and the first order can come in P+1.

``momentum_flag`` and ``mtf_zone`` pick again at every one of ``ROLLING_SCANS``. The stocks a scan
adds are handed over the same way, with a pipeline of their own, so the stocks
already trading are not touched.

Minutes the feed did not deliver are not filled in from the lake: ``health`` and
the message in :meth:`TickLabPaperSession.state` report them.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from queue import Empty, Full, Queue
from typing import Any

from tradex_domain import Timeframe
from tradex_domain.instruments import Equity
from tradex_domain.market import Quote
from tradex_domain.market_calendar import IST, MARKET_CLOSE, is_trading_day, to_ist_naive
from tradex_market_data.aggregator import SessionBarAggregator
from tradex_market_data.intraday_selector import scan_coverage, stored_trading_days
from tradex_market_data.paths import datalake_root
from tradex_reactive.bus import ReactiveBus

from tradex_runtime import ticklab_day
from tradex_runtime.ticklab_day import (
    MOMENTUM,
    ROLLING_SCANS,
    build_day_pipeline,
    first_entry_time,
    fresh_headlines,
    in_order,
    load_bars,
    select_picks,
    summarise,
    warmup_start,
)

log = logging.getLogger(__name__)

SCAN_TIME = "09:45"
#: A scan whose bars are still not stored this long after it is given up.
_SCAN_GIVE_UP = timedelta(minutes=30)
#: The strategy closes everything at the 15:15 open, so a later start cannot trade.
_LAST_START = time(15, 15)
#: A minute after the close, for the last quotes to arrive.
_FINISH = time(15, 31)
#: Share of the stocks that must have their last bar before the scan.
_READY_SHARE = 0.98
_SCAN_RETRY = timedelta(seconds=30)
_HANDOVER_RETRY = timedelta(seconds=5)
_HANDOVER_WAIT = timedelta(minutes=3)
#: The live sync replaces lake files all session long, and a read can land on one.
_READ_RETRY = timedelta(seconds=5)
_READ_TRIES = 6
_MINUTE = timedelta(minutes=1)
_STALE = timedelta(seconds=120)
#: Many minutes of quotes for a few stocks; past it, quotes are dropped and counted.
_QUEUE_SIZE = 50_000
_CLIENT = "ticklab-paper"
_ACTIVE = ("waiting_for_scan", "waiting_for_bars", "running")
_IN_MEMORY = "Kept in memory only: a server restart loses it."


class _ReadAgainError(Exception):
    """A lake read failed and will be tried again."""


class PaperRefusedError(RuntimeError):
    """The paper session cannot start now; the message says why."""


def _scan_times(strategy: str | None) -> tuple[str, ...]:
    return ROLLING_SCANS if strategy in MOMENTUM else (SCAN_TIME,)


@dataclass
class _Batch:
    """The stocks one scan added, warmed up through the minute *through*."""

    symbols: tuple[str, ...]
    instruments: tuple[Any, ...]
    through: datetime
    pipeline: Any = None
    candle_bus: Any = None
    aggregator: Any = None
    closed: list[Any] = field(default_factory=list)
    #: Quotes that came while the batch waited for its stored bars.
    held: list[Quote] = field(default_factory=list)
    #: Cached ``(first_day, stored_bars)`` across ``late``-minute retries.
    cached_warmup: tuple[date, dict[str, list[Any]]] | None = None


class TickLabPaperSession:
    """One paper session at a time, started and stopped explicitly.

    Started late, it first replays the day's stored bars into the indicators.
    That places no orders, so it begins flat, trading from the current minute.

    Args:
        bus: the served session's bus, only read for ``Quote``.
        registry: the ``FeedRegistry`` the picks are subscribed through.
        now: the clock; naive values are IST.
        poll_seconds: how often the session's thread runs :meth:`poll`; ``None``
            starts no thread and leaves the calls to the caller.
        news: ``NewsService.news``; without it, or when it fails, the momentum
            picks are ranked without news.
    """

    def __init__(
        self,
        bus: Any,
        registry: Any,
        *,
        now: Callable[[], datetime] | None = None,
        poll_seconds: float | None = 1.0,
        news: Callable[[list[str]], dict[str, Any]] | None = None,
    ) -> None:
        self._news = news
        self._served_bus = bus
        self._registry = registry
        self._clock = now or (lambda: datetime.now(IST))
        self._poll_seconds = poll_seconds
        # Guards every field below, and with them the pipeline and its unlocked
        # bus. Never held during a lake read or a feed call.
        self._lock = threading.RLock()
        # Held by start() and stop() throughout, so an old stop() cannot detach a
        # new session. The session's own thread never takes it.
        self._control = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "idle"
        self._message = f"No paper session since the server started. {_IN_MEMORY}"
        self._reset({}, None)

    def _reset(self, params: dict[str, Any], started_at: datetime | None) -> None:
        self._params = params
        self._started_at = started_at
        self._retry_at: datetime | None = None
        self._ended_at: datetime | None = None
        self._failed_reads: Counter[Callable[..., Any]] = Counter()
        self._quotes: Queue[Quote] = Queue(_QUEUE_SIZE)
        self._dropped = 0
        self._arrived: dict[str, datetime] = {}
        self._last_print: dict[str, datetime] = {}
        self._subscription: Any = None
        self._subscribed: tuple[Any, ...] = ()
        self._wanted: set[Any] = set()
        self._candidates: dict[str, Any] = {}
        self._notes: dict[str, dict[str, Any]] = {}
        #: Scans still to come, the stocks picked so far, and of those the ones
        #: trading (``None`` until the first scan is done).
        self._scans = list(_scan_times(params.get("strategy")))
        self._known: tuple[str, ...] = ()
        self._symbols: tuple[str, ...] | None = None
        self._bars: dict[str, list[Any]] = {}
        self._pending: _Batch | None = None
        self._batches: list[_Batch] = []
        self._batch_of: dict[str, _Batch] = {}
        self._timeline_cache: dict[str, list[dict[str, Any]]] = {}
        self._timeline_fill_counts: dict[str, int] = {}
        self._timeline_day_over = False

    @property
    def _rolling(self) -> bool:
        return len(_scan_times(self._params.get("strategy"))) > 1

    @property
    def _first_scan(self) -> str:
        return _scan_times(self._params.get("strategy"))[0]

    # -- controls ------------------------------------------------------------------

    def start(
        self,
        *,
        top_k: int = 3,
        capital: int = 1_000_000,
        slippage_bps: float = 5.0,
        flip: bool = False,
        stop_pct: float | None = None,
        target_pct: float | None = None,
        tick_exits: bool = False,
        max_trades: int | None = None,
        entry_start: str | None = None,
        strategy: str = "halftrend",
    ) -> None:
        """Start today's session; the parameters are :func:`run_day`'s.

        The stocks are picked from the bars before 09:45, at once if it is later.
        ``momentum_flag`` and ``mtf_zone`` pick at every rolling scan instead, the ones already
        past at once, and ignores ``entry_start``: a stock may be bought from
        the scan that picked it.
        """
        params = {
            "top_k": top_k, "capital": capital, "slippage_bps": slippage_bps, "flip": flip,
            "stop_pct": stop_pct, "target_pct": target_pct, "tick_exits": tick_exits,
            "max_trades": max_trades, "entry_start": entry_start, "strategy": strategy,
        }
        scans = _scan_times(strategy)
        if len(scans) == 1:
            first_entry_time(entry_start, SCAN_TIME)
        with self._control, self._lock:
            now = self._now()
            if self._status in _ACTIVE:
                raise PaperRefusedError("a paper session is already running")
            if self._thread is not None and self._thread.is_alive():
                raise PaperRefusedError("the last paper session is still stopping")
            if not is_trading_day(now.date()):
                raise PaperRefusedError(f"{now.date()} is not a trading day")
            if now.time() >= _LAST_START:
                raise PaperRefusedError("too late: the strategy is flat from 15:15")
            self._reset(params, now)
            waiting = now < self._at(time.fromisoformat(scans[0]))
            self._status = "waiting_for_scan" if waiting else "waiting_for_bars"
            when = (
                f"every 5 minutes from {scans[0]} to {scans[-1]}"
                if len(scans) > 1
                else f"at {SCAN_TIME}"
            )
            self._message = f"Picks stocks {when}." if waiting else "Picking stocks."
            self._stop.clear()
            if self._poll_seconds is not None:
                self._thread = threading.Thread(
                    target=self._work, name="ticklab-paper", daemon=True
                )
                self._thread.start()

    def stop(self, timeout_s: float = 10.0) -> None:
        """Stop trading and leave the feed; the last state stays readable. Idempotent."""
        with self._control:
            self._stop.set()
            self._end("stopped", f"Stopped at {self._now():%H:%M}. {_IN_MEMORY}")
            thread = self._thread
            if thread is not None:
                thread.join(timeout=timeout_s)
            self._detach()

    def state(self) -> dict[str, Any]:
        """Status and, once stocks are picked and warmed up, the result so far.

        ``run`` has :func:`run_day`'s shape, with times in naive IST. ``health`` says
        what the feed did not deliver; both stand still once the session ends.
        """
        with self._lock:
            health, warnings = self._health()
            return {
                "status": self._status,
                "message": " ".join([self._message, *warnings]),
                "health": health,
                "started_at": self._started_at,
                "params": dict(self._params) or None,
                "run": self._summary(),
            }

    # -- the session's own thread ----------------------------------------------------

    def _work(self) -> None:
        try:
            while True:
                self.poll()
                if self._status not in _ACTIVE or self._stop.wait(self._poll_seconds):
                    return
        finally:
            self._detach()

    def poll(self) -> None:
        """Take the next step that is due: pick, warm up, or trade what arrived."""
        try:
            if self._status not in _ACTIVE:
                return
            if self._status == "running":
                self._trade()
            if self._status not in _ACTIVE:
                pass
            elif self._pending is not None:
                if self._retry_at is None or self._now() >= self._retry_at:
                    self._warm_up()
            elif self._scans and self._now() >= (
                self._retry_at or self._at(time.fromisoformat(self._scans[0]))
            ):
                self._pick()
        except _ReadAgainError:
            return
        except Exception as exc:  # noqa: BLE001 - shown in the state, never only logged
            log.exception("tick lab paper session failed")
            self._end("error", f"{type(exc).__name__}: {exc}")
        if self._status not in _ACTIVE:
            self._detach()

    def _read(self, read: Callable[..., Any], *args: Any) -> Any:
        try:
            result = read(*args)
        except Exception as exc:
            self._failed_reads[read] += 1
            if self._failed_reads[read] >= _READ_TRIES:
                raise
            log.warning("tick lab paper: lake read failed, trying again", exc_info=True)
            self._retry_at = self._now() + _READ_RETRY
            raise _ReadAgainError from exc
        # Per read: the coverage check before a failing scan must not reset the scan's.
        del self._failed_reads[read]
        return result

    def _pick(self) -> None:
        now, root = self._now(), datalake_root()
        due = [t for t in self._scans if self._at(time.fromisoformat(t)) <= now]
        scan = due[-1]
        ready, expected = self._read(scan_coverage, root, self._day, scan)
        if not expected or ready < expected * _READY_SHARE:
            have = f"{ready} of {expected} stocks have today's bars up to {scan}"
            if now < self._at(time.fromisoformat(scan)) + _SCAN_GIVE_UP:
                self._retry_at = now + _SCAN_RETRY
                self._say(
                    "running" if self._batches else "waiting_for_bars",
                    f"Waiting for the lake: {have}.",
                )
                return
            del self._scans[: len(due)]
            self._retry_at = None
            if not self._scans and not self._known:
                self._end("error", f"Gave up: only {have}. Is the live lake sync running?")
            return
        p = self._params
        candidates: dict[str, Any] = {}
        notes: dict[str, dict[str, Any]] = {}
        new: list[str] = []
        for t in due:  # all read before anything is kept: a failed read starts over
            found, symbols, found_notes = self._read(
                select_picks, root, self._day, t, p["top_k"], p["strategy"], self._fresh_news
            )
            fresh = [s for s in symbols if s not in self._known and s not in new]
            new += fresh
            if self._rolling:
                candidates |= {s: found[s] for s in fresh}
                notes |= {s: found_notes[s] | {"picked_at": t} for s in fresh}
            else:
                candidates, notes = found, found_notes
        del self._scans[: len(due)]
        self._retry_at = None
        with self._lock:
            self._candidates |= candidates
            self._notes |= notes
            if not new and self._symbols is None:
                self._symbols = ()
        if not new:
            if not self._scans and not self._known:
                self._end("finished", "No stock passed the pick rule today.")
            elif not self._known:
                self._say(
                    "waiting_for_scan",
                    f"No stock passed the pick rule at {scan}. Next scan at {self._scans[0]}.",
                )
            return
        instruments = tuple(Equity.of("NSE", s) for s in new)
        with self._lock:
            if self._status not in _ACTIVE:
                return
            subscribed = self._subscribed + instruments
            self._subscribed = subscribed
            self._wanted |= {i.instrument_id for i in instruments}
            if self._subscription is None:
                self._subscription = self._served_bus.of_type(Quote).subscribe(self._queue)
        self._registry.subscribe(instruments, client=_CLIENT)
        through = self._now().replace(second=0, microsecond=0)
        with self._lock:
            self._subscribed = subscribed  # a stop() meanwhile may have cleared it
            self._known += tuple(new)
            self._pending = _Batch(tuple(new), instruments, through)
            self._retry_at = through + _MINUTE
        self._say(
            "running" if self._batches else "waiting_for_bars",
            f"Picked {', '.join(new)}. Waiting for their stored {through:%H:%M} bars.",
        )

    def _queue(self, quote: Quote) -> None:
        """On the served bus's thread: only queue, never trade."""
        if quote.instrument.instrument_id in self._wanted:
            self._arrived[quote.instrument.symbol] = self._now()
            try:
                self._quotes.put_nowait(quote)
            except Full:
                self._dropped += 1

    def _fresh_news(self, symbols: tuple[str, ...]) -> dict[str, str]:
        """Headlines since the last close. News only orders the picks, so a failure costs none."""
        if self._news is None:
            return {}
        last = self._now().date() - timedelta(days=1)
        while not is_trading_day(last):
            last -= timedelta(days=1)
        try:
            items = self._news([f"NSE:{s}" for s in symbols])["items"]
        except Exception:
            log.warning("ticklab paper: no news, the picks are ranked without it", exc_info=True)
            return {}
        return fresh_headlines(items, datetime.combine(last, MARKET_CLOSE, tzinfo=IST))

    def _warm_up(self) -> None:
        batch = self._pending
        assert batch is not None
        now, through, symbols = self._now(), batch.through, batch.symbols
        if batch.cached_warmup is None:
            first = warmup_start(self._read(stored_trading_days, datalake_root()), self._day)
            stored_bars = self._read(load_bars, symbols, first, self._day, None)
            batch.cached_warmup = (first, stored_bars)
        else:
            first, stored_bars = batch.cached_warmup
            late = [
                s
                for s in symbols
                if not any(c.timestamp == through for c in stored_bars.get(s, ()))
            ]
            if late:
                tail = self._read(load_bars, tuple(late), self._day, self._day, None)
                for symbol, candles in tail.items():
                    by_ts = {c.timestamp: c for c in stored_bars.get(symbol, ())}
                    for candle in candles:
                        by_ts[candle.timestamp] = candle
                    stored_bars[symbol] = [by_ts[ts] for ts in sorted(by_ts)]
        bars = {
            symbol: [c for c in stored_bars.get(symbol, ()) if c.timestamp <= through]
            for symbol in symbols
        }
        late = [s for s, b in bars.items() if not b or b[-1].timestamp != through]
        if late and now < through + _MINUTE + _HANDOVER_WAIT:
            self._retry_at = now + _HANDOVER_RETRY
            return
        p = self._params
        # shortcut: each batch has its own cash, the full capital, so the batches
        # together could hold more than the capital. Five years of stored days never
        # ran short on one shared account; share it if "Stocks to pick" times the
        # amount per stock is ever allowed above the capital.
        pipeline = build_day_pipeline(
            symbols,
            p["capital"],
            p["slippage_bps"],
            p["tick_exits"],
            capital_per_stock=Decimal(p["capital"]) / p["top_k"],
            entry_start=(
                self._first_scan if self._rolling else first_entry_time(p["entry_start"], SCAN_TIME)
            ),
            entry_starts=(
                {s: self._notes[s]["picked_at"] for s in symbols} if self._rolling else None
            ),
            max_trades=p["max_trades"],
            flip=p["flip"],
            stop_pct=p["stop_pct"],
            target_pct=p["target_pct"],
            strategy=p["strategy"],
        )
        for bar in in_order(bars):
            pipeline.step(bar, warmup=True)
        pipeline.end_warmup()
        missing = f" No stored {through:%H:%M} bar for {', '.join(late)}." if late else ""
        with self._lock:
            if self._status not in _ACTIVE:  # stopped during the warm-up
                pipeline.close()
                return
            added = bool(self._batches)
            self._bars |= bars
            batch.pipeline = pipeline
            # A bus of its own: a closed bar must reach the pipeline before the
            # quote that closed it does.
            batch.candle_bus = ReactiveBus()
            batch.aggregator = SessionBarAggregator(
                batch.candle_bus, batch.instruments, Timeframe.M1, on_candle=batch.closed.append
            )
            self._batches.append(batch)
            self._batch_of |= dict.fromkeys(symbols, batch)
            self._symbols = (self._symbols or ()) + symbols
            self._pending, self._retry_at = None, None
            batch.cached_warmup = None
            for quote in batch.held:
                self._on_quote(quote)
            batch.held.clear()
        start = f"{through + _MINUTE:%H:%M}"
        self._say(
            "running",
            (
                f"Paper trading; added {', '.join(symbols)} from {start}."
                if added
                else f"Paper trading from {start}; earlier minutes only warmed up the indicators."
            )
            + f"{missing} {_IN_MEMORY}",
        )

    def _trade(self) -> None:
        with self._lock:
            while self._status == "running":
                try:
                    quote = self._quotes.get_nowait()
                except Empty:
                    break
                self._on_quote(quote)
            if self._status == "running" and self._now() >= self._at(_FINISH):
                for batch in self._batches:
                    batch.aggregator.flush()
                    self._deliver_closed(batch)
                self._end("finished", f"The session is over. {_IN_MEMORY}")

    def _on_quote(self, quote: Quote) -> None:
        if quote.timestamp is None:
            return
        batch = self._batch_of.get(quote.instrument.symbol)
        if batch is None:  # picked, still waiting for its stored bars
            if self._pending is not None:
                self._pending.held.append(quote)
            return
        stamp = to_ist_naive(quote.timestamp)
        if not batch.through + _MINUTE <= stamp < self._at(MARKET_CLOSE):
            return
        # The pipeline runs on the lake's clock, naive IST.
        quote = replace(quote, timestamp=stamp)
        self._last_print[quote.instrument.symbol] = stamp
        batch.candle_bus.publish(quote)
        self._deliver_closed(batch)
        batch.pipeline.bus.publish(quote)
        self._raise_failure(batch)

    def _deliver_closed(self, batch: _Batch) -> None:
        while batch.closed:
            bar = batch.closed.pop(0)
            bar = replace(bar, timestamp=to_ist_naive(bar.timestamp))
            seen = self._bars[bar.instrument.symbol]
            if seen and bar.timestamp <= seen[-1].timestamp:
                continue  # rebuilt from a late print: that minute was delivered
            seen.append(bar)
            batch.pipeline.push_candle(bar)
            self._raise_failure(batch)
            self._update_timeline_on_bar(batch, bar)

    def _update_timeline_on_bar(self, batch: _Batch, bar: Any) -> None:
        symbol = bar.instrument.symbol
        cached = self._timeline_cache.get(symbol)
        if cached is None:
            return
        own = self._symbol_own_fills(batch, symbol)
        if len(own) != self._timeline_fill_counts.get(symbol):
            self._timeline_cache.pop(symbol, None)
            self._timeline_fill_counts.pop(symbol, None)
            return
        scan_dt = self._at(time.fromisoformat(self._first_scan))
        if bar.timestamp >= scan_dt:
            slippage = ticklab_day._slippage(self._params["slippage_bps"])
            cached.append(ticklab_day._timeline_point(own, bar, slippage))

    @staticmethod
    def _symbol_own_fills(batch: _Batch, symbol: str) -> list[dict[str, Any]]:
        instrument_id = str(Equity.of("NSE", symbol).instrument_id)
        return [
            {k: r[k] for k in ("time", "side", "price", "qty", "fee")}
            | {"reason": r.get("exit_kind") or r["reason"]}
            for r in batch.pipeline.recorded_fills
            if r["instrument"] == instrument_id and not r["rejected"]
        ]

    @staticmethod
    def _raise_failure(batch: _Batch) -> None:
        if batch.pipeline.pipeline_errors:
            raise batch.pipeline.pipeline_errors[0]

    # -- shared bits -------------------------------------------------------------------

    def _now(self) -> datetime:
        return to_ist_naive(self._clock())

    @property
    def _day(self) -> date:
        assert self._started_at is not None
        return self._started_at.date()

    def _at(self, moment: time) -> datetime:
        return datetime.combine(self._day, moment)

    def _say(self, status: str, message: str) -> None:
        """Set the state, unless the session ended meanwhile."""
        with self._lock:
            if self._status in _ACTIVE:
                self._status, self._message = status, message

    def _end(self, status: str, message: str) -> None:
        with self._lock:
            if self._status in _ACTIVE:
                self._say(status, message)
                self._ended_at = self._now()
                for batch in self._batches:
                    batch.pipeline.close()

    def _detach(self) -> None:
        with self._lock:
            subscription, self._subscription = self._subscription, None
            instruments, self._subscribed = self._subscribed, ()
        if subscription is not None:
            subscription.dispose()
        if instruments:
            try:
                self._registry.unsubscribe(instruments, client=_CLIENT)
            except Exception:  # noqa: BLE001 - the session is over either way
                log.warning("tick lab paper: feed unsubscribe failed", exc_info=True)

    def _health(self) -> tuple[dict[str, Any] | None, list[str]]:
        """What the feed did not deliver, and the sentences that say so."""
        if not self._batches:
            return None, []
        until = min(self._ended_at or self._now(), self._at(MARKET_CLOSE))
        missed: dict[str, int] = {}
        ages: dict[str, float] = {}
        for symbol in self._symbols or ():
            live_from = self._batch_of[symbol].through + _MINUTE
            elapsed = max(0, (until - live_from) // _MINUTE)
            have = {c.timestamp for c in self._bars[symbol]}
            if symbol in self._last_print:  # that minute's bar closes at the next print
                have.add(self._last_print[symbol].replace(second=0, microsecond=0))
            # shortcut: a minute nobody traded counts too; telling them apart needs a
            # lake read per call, and the lake's live bars can have the same gaps.
            missed[symbol] = sum(live_from + i * _MINUTE not in have for i in range(elapsed))
            last = self._arrived.get(symbol, live_from)
            ages[symbol] = max(0.0, (until - last).total_seconds())
        silent = {s: age for s, age in ages.items() if age > _STALE.total_seconds()}
        total = sum(missed.values())
        warnings = [
            f"No quotes for {s} in the last {age / 60:.0f} min." for s, age in silent.items()
        ]
        if silent:
            warnings.append("A position still held there is valued at its last price.")
        if total:
            warnings.append(
                f"Minutes of bars missed: {total} (minutes without a trade count too), "
                "so results may differ from a backtest."
            )
        if self._dropped:
            warnings.append(f"Quotes dropped because trading fell behind: {self._dropped}.")
        health = {
            "missed_minutes": total,
            "missed_by_symbol": missed,
            "last_quote_age_s": max(ages.values()) if self._arrived else None,
            "stale": bool(silent),
            "dropped_quotes": self._dropped,
        }
        return health, warnings

    def _summary(self) -> dict[str, Any] | None:
        if self._symbols is None:
            return None
        p = self._params
        day_over = self._status == "finished"
        if day_over != self._timeline_day_over:
            self._timeline_cache.clear()
            self._timeline_fill_counts.clear()
            self._timeline_day_over = day_over
        scan_dt = self._at(time.fromisoformat(self._first_scan))
        slippage = ticklab_day._slippage(p["slippage_bps"])
        precomputed: dict[str, list[dict[str, Any]]] = {}
        for symbol in self._symbols:
            own = self._symbol_own_fills(self._batch_of[symbol], symbol)
            fill_count = len(own)
            cached = self._timeline_cache.get(symbol)
            bars = self._bars.get(symbol, ())
            last_bar_ts = bars[-1].timestamp if bars else None
            expected_last_ts = (
                last_bar_ts if (last_bar_ts is not None and last_bar_ts >= scan_dt) else None
            )
            cached_last_ts = cached[-1]["time"] if cached else None
            if (
                cached is None
                or fill_count != self._timeline_fill_counts.get(symbol)
                or cached_last_ts != expected_last_ts
            ):
                fills = (
                    own + ticklab_day._close_at_last_bar(own, bars[-1], slippage, day_over=day_over)
                    if bars
                    else list(own)
                )
                minutes = [b for b in bars if b.timestamp >= scan_dt]
                cached = ticklab_day._timeline(fills, minutes, slippage)
                self._timeline_cache[symbol] = cached
                self._timeline_fill_counts[symbol] = fill_count
            precomputed[symbol] = list(cached)
        return summarise(
            self._day,
            self._candidates,
            self._symbols,
            self._bars,
            [r for batch in self._batches for r in batch.pipeline.recorded_fills],
            top_k=p["top_k"],
            scan_time=self._first_scan,
            entry_start=(
                self._first_scan if self._rolling else first_entry_time(p["entry_start"], SCAN_TIME)
            ),
            capital=p["capital"],
            slippage_bps=p["slippage_bps"],
            day_over=day_over,
            notes=self._notes,
            precomputed_timelines=precomputed,
        )


__all__ = ["SCAN_TIME", "PaperRefusedError", "TickLabPaperSession"]
