"""Historical bars: datalake-first for NSE spot equity, broker otherwise."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import Executor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from tradex_config.broker_limits import DHAN_MAX_INTRADAY_DAYS, UPSTOX_MAX_INTRADAY_DAYS
from tradex_domain.enums import AssetClass, Timeframe
from tradex_domain.instruments import Instrument
from tradex_domain.market import OHLC, Candle, HistoricalSeries
from tradex_domain.timeframe import TIMEFRAMES, interval_seconds
from tradex_domain.timezones import IST_ZONE
from tradex_domain.value_objects import Price, Quantity

from tradex_market_data.budget import REQUEST_BUDGET_SECONDS, current_budget, request_budget
from tradex_market_data.cache import SingleFlight, TTLCache
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import (
    BadRequest,
    BrokerUnavailable,
    BudgetExhausted,
    GatewayError,
    UnsupportedTimeframe,
)
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.window_loader import MarketSource, MarketWindowLoader

SOURCE_TTL_SECONDS = 600.0

#: The longest window one history request may span, in days (ten years). It is
#: clipped in :meth:`HistoryService.history`, before the cache key and before the
#: chunk fan-out, for every source. What that bound does *not* do is limit the
#: reply: ten years of ``1m`` is 122 Upstox chunks (its declared cap is 30 days)
#: and hundreds of thousands of bars, so the window bound alone only stops
#: multi-decade requests. ``MAX_BARS`` below is the bound that stops a payload.
MAX_WINDOW_DAYS = 3650

#: Bars one history reply may carry, for every source. The bound used to live only
#: in the Yahoo adapter's own slice, so a broker or datalake source had none at all
#: and the service shipped whatever the fan-out collected. It is applied in
#: :meth:`HistoryService._result` — which every source passes through — and the chunk
#: walk goes *newest first* so the bars a cap keeps are the recent ones a chart
#: wants rather than a decade-old tail.
MAX_BARS = 5000

_RESAMPLE_FROM: dict[Timeframe, Timeframe] = {
    Timeframe.M30: Timeframe.M15,
    Timeframe.H1: Timeframe.M15,
    Timeframe.D1: Timeframe.H1,
    Timeframe.W1: Timeframe.D1,
}


def to_epoch_ms(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST_ZONE)
    return int(moment.timestamp() * 1000)


def _to_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=IST_ZONE)
    return moment.astimezone(UTC)


def _clip_start(start: datetime, end: datetime) -> datetime:
    """The earliest window a single request may serve: *end* minus the bound."""
    return max(start, end - timedelta(days=MAX_WINDOW_DAYS))


# Clipped as UTC when naive, but serialized as IST by to_epoch_ms/_bar_dict.
def _candle_utc(candle: Candle) -> datetime:
    # Broker timestamps are UTC; a naive one is taken as UTC, not IST.
    ts = candle.timestamp
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


@dataclass(frozen=True)
class HistoryResult(HistoricalSeries):
    """``HistoricalSeries`` at the service boundary (T11) carrying the wire dict.

    HTTP consumers use :attr:`wire` (the exact pre-move dict shape);
    mapping dunders delegate to it so existing dict-style callers keep
    working during the transition. The series itself is the survivor
    return type — no dicts cross the service boundary.
    """

    wire: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def __getitem__(self, key: str) -> Any:
        return self.wire[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.wire.get(key, default)

    def keys(self):  # type: ignore[override]
        return self.wire.keys()

    def items(self):  # type: ignore[override]
        return self.wire.items()

    def values(self):  # type: ignore[override]
        return self.wire.values()

    def __contains__(self, key: object) -> bool:
        return key in self.wire

    def __iter__(self) -> Iterator[str]:
        return iter(self.wire)


def _wire_to_series(
    instrument: Instrument,
    tf: Timeframe,
    start: datetime,
    end: datetime,
    wire: dict[str, Any],
) -> HistoryResult:
    candles = [
        Candle(
            instrument=instrument,
            timeframe=tf,
            ohlc=OHLC(
                open=Price(value=Decimal(str(bar["o"]))),
                high=Price(value=Decimal(str(bar["h"]))),
                low=Price(value=Decimal(str(bar["l"]))),
                close=Price(value=Decimal(str(bar["c"]))),
            ),
            volume=Quantity(value=Decimal(str(bar["v"]))),
            timestamp=datetime.fromtimestamp(bar["t"] / 1000, tz=UTC),
        )
        for bar in wire.get("bars", [])
    ]
    return HistoryResult(
        instrument=instrument, timeframe=tf, candles=candles, start=start, end=end, wire=wire
    )


class HistoryService:
    def __init__(
        self,
        directory: InstrumentDirectory,
        router: MarketDataRouter,
        *,
        window_loader: MarketWindowLoader | None = None,
        clock: Callable[[], float] = time.monotonic,
        executor: Executor | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._directory = directory
        self._router = router
        self._loader = window_loader
        self._clock = clock
        self._executor = executor
        self._timeout = timeout
        self._cache = TTLCache()
        self._flight = SingleFlight()

    def attach_executor(self, executor: Executor, timeout: float) -> None:
        """Set the batch executor and its timeout, unless one is already set."""
        if self._executor is None:
            self._executor, self._timeout = executor, timeout

    def history(
        self,
        instrument_id: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        source: str = "auto",
        broker: str | None = None,
        fill_gaps: bool = False,
    ) -> HistoryResult:
        if source not in {"auto", "datalake", "broker"}:
            raise BadRequest(f"invalid source: {source!r}")
        try:
            tf = Timeframe(timeframe)
        except ValueError as exc:
            raise UnsupportedTimeframe(f"unsupported timeframe: {timeframe!r}") from exc
        start_utc, end_utc = _to_utc(start), _to_utc(end)
        if end_utc <= start_utc:
            raise BadRequest("'to' must be later than 'from'")
        # Clipped before the cache key, so a 25-year and a 12-year request share
        # one answer for the window actually served, and ``coverage`` reports the
        # window the caller got rather than the one it asked for.
        start_utc = _clip_start(start_utc, end_utc)
        resolved = self._directory.resolve(instrument_id, capability="history")
        instrument = resolved.instrument
        broker = self._directory.route(resolved, broker)
        key = (
            str(resolved.instrument_id),
            tf.value,
            start_utc.isoformat(),
            end_utc.isoformat(),
            source,
            broker,
            fill_gaps,
        )
        now = self._clock()
        cached = self._cache.get(key, now)
        if cached is not None:
            return _wire_to_series(
                instrument, tf, start_utc, end_utc, {**cached, "cached": True}
            )
        with self._flight.lock(key):
            cached = self._cache.get(key, now)
            if cached is not None:
                return _wire_to_series(
                    instrument, tf, start_utc, end_utc, {**cached, "cached": True}
                )
            with request_budget(REQUEST_BUDGET_SECONDS, self._clock):
                # The window the transport loop honours, so a broker that answers a
                # chunk in a second cannot hold this thread for the whole fan-out.
                result = self._load(
                    instrument,
                    tf,
                    start_utc,
                    end_utc,
                    source=source,
                    broker=broker,
                    fill_gaps=fill_gaps,
                    external=resolved.source,
                )
            if resolved.source is not None:
                # An external source keeps daily history for ten minutes, no
                # matter how old the window is.
                ttl = SOURCE_TTL_SECONDS
            else:
                ttl = 3600.0 if end_utc < datetime.now(UTC) - timedelta(days=1) else 5.0
            self._cache.put(key, result, ttl, now)
            return _wire_to_series(instrument, tf, start_utc, end_utc, result)

    def history_wire(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Dict wire shape for HTTP layers (compat router, core routes)."""
        return self.history(*args, **kwargs).wire

    def series(self, *args: Any, **kwargs: Any) -> HistoricalSeries:
        """Service-boundary alias: always a ``HistoricalSeries``."""
        return self.history(*args, **kwargs)

    def batch(
        self, requests: list[dict[str, Any]], *, fill_gaps: bool = False
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = [{} for _ in requests]

        def run(index: int, payload: dict[str, Any]) -> None:
            try:
                end = _parse_moment(payload.get("to")) if payload.get("to") else datetime.now(UTC)
                start = (
                    _parse_moment(payload.get("from_"))
                    if payload.get("from_")
                    else end - timedelta(days=5)
                )
                result = self.history(
                    payload["instrument_id"],
                    payload.get("timeframe", "1m"),
                    start,
                    end,
                    source=payload.get("source", "auto"),
                    broker=payload.get("broker"),
                    fill_gaps=payload.get("fill_gaps", fill_gaps),
                )
                results[index] = result.wire if isinstance(result, HistoryResult) else result
            except GatewayError as exc:
                results[index] = {
                    "instrument_id": payload.get("instrument_id"),
                    **exc.to_envelope(),
                }
            except Exception:  # noqa: BLE001 - one request must not sink the batch
                # Canonical wire message: unexpected exception text can carry
                # internal details; the full text stays in logs only.
                results[index] = {
                    "instrument_id": payload.get("instrument_id"),
                    "error": {
                        "code": "internal_error",
                        "message": "internal error",
                        "broker": None,
                        "retryable": False,
                        "retry_after": None,
                    },
                }

        if self._executor is None or not requests:
            # Direct callers (unit tests) without a pool: run in order, here.
            for index, payload in enumerate(requests):
                run(index, payload)
            return results

        # Every item goes to the injected executor, which is the dedicated
        # batch pool and never the request pool. That separation is the whole
        # safety argument: the route runs batch() itself on an
        # app.state.executor worker and batch() blocks there, so children
        # submitted into that pool would queue behind the very parents that
        # wait for them and nothing would ever complete. Results stay
        # index-aligned because each task writes its own slot.
        futures = [
            self._executor.submit(run, index, payload) for index, payload in enumerate(requests)
        ]
        deadline = time.monotonic() + self._timeout
        for index, future in enumerate(futures):
            try:
                future.result(timeout=max(0.0, deadline - time.monotonic()))
            except FuturesTimeout:
                # shortcut: the worker thread keeps running after the wait times
                # out; only the wait is bounded. Upgrade when adapters expose
                # cancellable calls.
                future.cancel()
                results[index] = {
                    "instrument_id": requests[index].get("instrument_id"),
                    **BrokerUnavailable("request timed out").to_envelope(),
                }
        return results

    def _load(
        self,
        instrument: Instrument,
        tf: Timeframe,
        start: datetime,
        end: datetime,
        *,
        source: str,
        broker: str | None,
        fill_gaps: bool,
        external: str | None = None,
    ) -> dict[str, Any]:
        if external is None and source != "broker" and _datalake_eligible(instrument):
            bars, datalake_source = self._from_datalake(instrument, tf, start, end)
            if bars:
                if fill_gaps:
                    bars = self._fill_tail(instrument, tf, bars, end, preferred=broker)
                return self._result(
                    instrument, tf, start, end, bars, "datalake", None, chunk_stopped=False
                )
            if source == "datalake":
                return self._result(
                    instrument, tf, start, end, [], "none", None, chunk_stopped=False
                )

        (series, chunk_stopped), broker_name = self._router.call(
            "history",
            lambda adapter: self._broker_series(adapter, instrument, tf, start, end),
            preferred=broker,
        )
        bars = [_bar_dict(candle) for candle in series.candles]
        origin = external if external is not None else "broker"
        return self._result(
            instrument, tf, start, end, bars, origin, broker_name, chunk_stopped=chunk_stopped
        )

    def _from_datalake(
        self, instrument: Instrument, tf: Timeframe, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], str]:
        if self._loader is None:
            self._loader = MarketWindowLoader()
        loader = self._loader
        try:
            window = loader.load(instrument, tf, start, end, allow_broker=False)
        except Exception:  # noqa: BLE001 - a lake miss must fall through to brokers
            return [], "none"
        if window.source is MarketSource.DATALAKE and window.candles:
            return [_bar_dict(candle) for candle in window.candles], "datalake"
        return [], "none"

    def _fill_tail(
        self,
        instrument: Instrument,
        tf: Timeframe,
        bars: list[dict[str, Any]],
        end: datetime,
        *,
        preferred: str | None,
    ) -> list[dict[str, Any]]:
        last_ms = bars[-1]["t"]
        end_ms = to_epoch_ms(end)
        if last_ms >= end_ms:
            return bars
        tail_start = datetime.fromtimestamp(last_ms / 1000, tz=UTC)
        try:
            (series, _tail_stopped), _tail_broker = self._router.call(
                "history",
                lambda adapter: self._broker_series(adapter, instrument, tf, tail_start, end),
                preferred=preferred,
            )
        except GatewayError:
            return bars
        # The tail's own cap verdict is dropped on purpose: ``_fill_tail`` returns bars,
        # not a verdict, and those bars are merged into the datalake ones, so the merged
        # length is what ``_result`` compares against ``MAX_BARS``. An over-cap tail
        # therefore still reports ``truncated``; only a tail that stopped at the cap and
        # then deduped below it would not, and that needs a gap of 5000+ raw candles.
        merged = {bar["t"]: bar for bar in bars}
        for candle in series.candles:
            bar = _bar_dict(candle)
            merged[bar["t"]] = bar
        return [merged[key] for key in sorted(merged)]

    def _broker_series(
        self,
        broker: Any,
        instrument: Instrument,
        tf: Timeframe,
        start: datetime,
        end: datetime,
    ) -> tuple[HistoricalSeries, bool]:
        """The candles for the window, and whether the chunk walk stopped at the cap.

        The pair is returned, not unpacked, on the direct leg: this ``except ValueError``
        exists so a broker that rejects a timeframe falls back to resampling, and an
        unpack written *inside* the ``try`` would turn a threading mistake into a
        ``ValueError`` that same handler swallows — a silent wrong-timeframe fallback
        instead of a crash.
        """
        try:
            return _fetch_chunks(broker, instrument, tf, start, end)
        except ValueError:
            fallback = _RESAMPLE_FROM.get(tf)
            if fallback is None:
                raise
            base, stopped = _fetch_chunks(broker, instrument, fallback, start, end)
            return base.resample(tf), stopped

    def _result(
        self,
        instrument: Instrument,
        tf: Timeframe,
        start: datetime,
        end: datetime,
        bars: list[dict[str, Any]],
        source: str,
        broker: str | None,
        *,
        chunk_stopped: bool,
    ) -> dict[str, Any]:
        expected = _expected_bars(tf, start, end)
        # Every source passes through here, so this is the only place the cap can
        # actually bound the reply. The chunk walk stops at the cap *between*
        # chunks, but one Upstox 30-day ``1m`` chunk is ~11k bars on its own, and a
        # datalake reply is never chunked at all: truncating only inside the walk
        # left both over the cap. The newest bars are kept, because the newest-first
        # walk exists so the cap holds the recent end of the window a chart renders.
        #
        # ``truncated`` is the honest half of that sentence, and it needs both tests:
        # ``chunk_stopped`` because a walk that stopped at the cap can still land
        # *below* it once duplicate boundary timestamps are dropped — the raw walk hit
        # the cap, so the window it covers is not the one asked for — and the length
        # test because the sources that are never chunked can exceed the cap in one
        # answer. A ``>=`` on the length alone would miss the first case, which is the
        # under-report this key exists to remove. A reply that under-reports the cut is
        # the same lie ``complete`` used to tell.
        truncated = chunk_stopped or len(bars) > MAX_BARS
        if len(bars) > MAX_BARS:
            bars = bars[-MAX_BARS:]
        last_ms = bars[-1]["t"] if bars else None
        tolerance = 2 * _tf_millis(tf)
        # ``complete`` is a right-edge test only: the newest bar reaches the requested
        # end. It says nothing about the left edge or about a cap cut, which is why a
        # 10-year ``1m`` reply that kept its newest 5000 bars is ``complete`` and
        # ``truncated`` in the same breath.
        complete = bool(bars) and last_ms is not None and last_ms >= to_epoch_ms(end) - tolerance
        return {
            "instrument": str(instrument.instrument_id),
            "timeframe": tf.value,
            "source": source,
            "broker": broker,
            "bars": bars,
            "coverage": {
                "from": start.isoformat(),
                "to": end.isoformat(),
                "requested": expected,
                "returned": len(bars),
                "complete": complete,
                "truncated": truncated,
            },
            "degraded": source == "none",
            "cached": False,
        }


def _datalake_eligible(instrument: Instrument) -> bool:
    return instrument.asset_class is AssetClass.EQUITY and str(instrument.exchange) == "NSE"


def _fetch_chunks(
    broker: Any,
    instrument: Instrument,
    tf: Timeframe,
    start: datetime,
    end: datetime,
) -> tuple[HistoricalSeries, bool]:
    """Collect the newest ``MAX_BARS`` from a chunked window, inside the request window.

    Chunks are walked newest first: the forward walk had to ask for every chunk in
    the window before it could truncate, so a legal 10-year ``1m`` request cost 122
    Upstox calls and returned a decade of data no chart renders. Stopping at the
    response cap keeps the same request to ``MAX_BARS`` worth of chunks — the recent
    ones — and the ambient request budget (:mod:`tradex_market_data.budget`) bounds the
    walk in time as well, because a broker that answers slowly would otherwise hold
    its executor thread for the whole fan-out.

    The second value is that stop: whether the walk ended on the cap rather than on the
    window's oldest chunk. It cannot be read back out of the series, because the dedupe
    below drops the chunks a broker returned twice at a boundary, so a walk that asked
    for 5000 bars can hand back 4980 of them and still not cover the window.
    """
    candles: list[Candle] = []
    stopped_at_cap = False
    step = timedelta(seconds=interval_seconds(tf))
    max_history_days = getattr(getattr(broker, "capabilities", None), "max_history_days", None)
    budget = current_budget()
    windows = _windows(tf, start, end, max_history_days)
    for window_start, window_end in reversed(windows):
        if budget is not None and budget.spent():
            # The gateway's own typed refusal, not ``tradex_domain``'s SDK error:
            # the request budget is a gateway concept, and an SDK-typed raise is
            # only answerable because ``MarketDataRouter.call`` happens to translate
            # it. Raised anywhere else it would reach a route as an unmapped 500 or
            # land in ``batch``'s ``except Exception`` as ``internal_error``.
            raise BudgetExhausted(
                "history request window spent", retry_after=budget.retry_after
            )
        series = broker.history(instrument, tf, window_start, window_end)
        # Brokers widen an intraday request to the whole day; keep only bars
        # that overlap the requested window. A bar is included when its span
        # (timestamp .. timestamp + timeframe) intersects it.
        lo, hi = _to_utc(window_start), _to_utc(window_end)
        candles.extend(
            candle
            for candle in series.candles
            if _candle_utc(candle) + step > lo and _candle_utc(candle) <= hi
        )
        if len(candles) >= MAX_BARS:
            stopped_at_cap = True
            break
    unique: dict[datetime, Candle] = {}
    for candle in candles:
        unique[candle.timestamp] = candle
    ordered = [unique[key] for key in sorted(unique)]
    # Brokers answer at their native timeframe inside a wider request window;
    # the merged series is labelled with the requested timeframe, so restamp
    # honestly (the domain refuses M1 candles under a wider series label).
    if any(c.timeframe is not tf for c in ordered):
        ordered = [
            Candle(
                instrument=c.instrument, timeframe=tf, ohlc=c.ohlc,
                volume=c.volume, timestamp=c.timestamp,
            )
            for c in ordered
        ]
    return (
        HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=ordered,
            start=start,
            end=end,
        ),
        stopped_at_cap,
    )


def _windows(
    tf: Timeframe,
    start: datetime,
    end: datetime,
    max_history_days: int | None,
) -> list[tuple[datetime, datetime]]:
    intraday = bool(TIMEFRAMES[tf.value]["intraday"])
    if not intraday:
        # Deliberately ``MAX_WINDOW_DAYS``: the service clips every request to
        # that window, so a daily or weekly request is one chunk, not a fan-out.
        cap_days = 3650
    elif isinstance(max_history_days, int) and max_history_days > 0:
        # Chunk at the cap the selected adapter declares for itself (Dhan 90d,
        # Upstox 30d) instead of the tightest shared limit.
        cap_days = max_history_days
    else:
        # The selected adapter declares no cap: fall back to the tightest
        # known broker limit so an intraday window is never over-wide.
        cap_days = min(DHAN_MAX_INTRADAY_DAYS, UPSTOX_MAX_INTRADAY_DAYS)
    windows: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        next_stop = min(cursor + timedelta(days=cap_days), end)
        windows.append((cursor, next_stop))
        cursor = next_stop
    return windows or [(start, end)]


def _tf_millis(tf: Timeframe) -> int:
    return interval_seconds(tf) * 1000


def _expected_bars(tf: Timeframe, start: datetime, end: datetime) -> int:
    seconds = max(1, interval_seconds(tf))
    return max(1, int((end - start).total_seconds() // seconds) + 1)


def _bar_dict(candle: Candle) -> dict[str, Any]:
    return {
        "t": to_epoch_ms(candle.timestamp),
        "o": float(candle.ohlc.open.value),
        "h": float(candle.ohlc.high.value),
        "l": float(candle.ohlc.low.value),
        "c": float(candle.ohlc.close.value),
        "v": float(candle.volume.value),
    }


def _parse_moment(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise BadRequest(f"invalid timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise BadRequest("timestamp must include a UTC offset")
    return _to_utc(parsed)
