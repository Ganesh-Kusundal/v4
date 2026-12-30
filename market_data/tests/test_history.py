from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta, timezone

import pytest
from gateway_support import (
    FakeBroker,
    FakeClock,
    FakeWindowLoader,
    compat_app,
    equity,
    gateway_config,
    make_candle,
)
from tradex_domain import Timeframe
from tradex_domain.market import HistoricalSeries
from tradex_market_data.budget import REQUEST_BUDGET_SECONDS, request_budget
from tradex_market_data.directory import InstrumentDirectory
from tradex_market_data.errors import BudgetExhausted, GatewayError
from tradex_market_data.feed.broker_runtime import BrokerRuntime
from tradex_market_data.feed.router import MarketDataRouter
from tradex_market_data.history import MAX_BARS, HistoryService


def _service(
    loader: FakeWindowLoader,
    *brokers: FakeBroker,
    executor: object | None = None,
    clock: Callable[[], float] | None = None,
) -> HistoryService:
    runtimes = {broker.name: BrokerRuntime(broker.name, broker) for broker in brokers}
    directory = InstrumentDirectory(runtimes)
    router = MarketDataRouter(gateway_config(), runtimes)
    return HistoryService(
        directory,
        router,
        window_loader=loader,
        executor=executor,
        clock=time.monotonic if clock is None else clock,
    )


def test_datalake_hit_serves_without_broker():
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    loader = FakeWindowLoader((make_candle(equity(), moment),))
    service = _service(loader, FakeBroker("dhan"), FakeBroker("upstox"))
    result = service.history(
        "NSE:RELIANCE",
        "1m",
        moment,
        moment + timedelta(minutes=1),
    )
    assert result["source"] == "datalake"
    assert result["broker"] is None
    assert result["bars"][0]["t"] == int(moment.timestamp() * 1000)
    assert loader.calls == 1


def test_empty_datalake_falls_through_to_broker_and_caches():
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    upstox = FakeBroker("upstox")
    upstox.history_impl = lambda instrument, tf, start, end: HistoricalSeries(
        instrument=instrument,
        timeframe=tf,
        candles=[make_candle(instrument, end, timeframe=tf)],
        start=start,
        end=end,
    )
    loader = FakeWindowLoader(())
    service = _service(loader, FakeBroker("dhan"), upstox)
    start, end = moment, moment + timedelta(minutes=1)
    first = service.history("NSE:RELIANCE", "1m", start, end)
    second = service.history("NSE:RELIANCE", "1m", start, end)
    assert first["source"] == "broker"
    assert first["broker"] == "upstox"
    assert second["cached"] is True
    assert sum(1 for call in upstox.calls if call[0] == "history") == 1


def test_unsupported_timeframe_resamples_from_fallback():
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)

    def history(instrument, tf, start, end):
        if str(tf) == "30m":
            raise ValueError("unsupported timeframe")
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[
                make_candle(instrument, moment, timeframe=tf),
                make_candle(instrument, moment + timedelta(minutes=15), timeframe=tf),
            ],
            start=start,
            end=end,
        )

    upstox = FakeBroker("upstox")
    upstox.history_impl = history
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "30m", moment, moment + timedelta(minutes=30))
    assert result["timeframe"] == "30m"
    assert any(call[2] == "15m" for call in upstox.calls if call[0] == "history")


def test_fill_gaps_merges_broker_tail():
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    end = moment + timedelta(minutes=15)
    loader = FakeWindowLoader((make_candle(equity(), moment),))

    def history(instrument, tf, start, end):
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[make_candle(instrument, end, timeframe=tf)],
            start=start,
            end=end,
        )

    upstox = FakeBroker("upstox")
    upstox.history_impl = history
    service = _service(loader, FakeBroker("dhan"), upstox)
    result = service.history("NSE:RELIANCE", "1m", moment, end, fill_gaps=True)
    assert result["source"] == "datalake"
    assert len(result["bars"]) == 2


def test_broker_bars_are_clipped_to_the_requested_window():
    ist = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2026, 11, 3, 14, 59, tzinfo=ist)
    end = datetime(2026, 11, 3, 15, 0, tzinfo=ist)

    def history(instrument, tf, window_start, window_end):
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[
                make_candle(instrument, datetime(2026, 11, 3, 9, 15, tzinfo=ist), timeframe=tf),
                make_candle(instrument, datetime(2026, 11, 3, 14, 55, tzinfo=ist), timeframe=tf),
                make_candle(instrument, datetime(2026, 11, 3, 15, 0, tzinfo=ist), timeframe=tf),
            ],
            start=window_start,
            end=window_end,
        )

    upstox = FakeBroker("upstox")
    upstox.history_impl = history
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "5m", start, end)
    times = [bar["t"] for bar in result["bars"]]
    assert times == [
        int(datetime(2026, 11, 3, 14, 55, tzinfo=ist).timestamp() * 1000),
        int(datetime(2026, 11, 3, 15, 0, tzinfo=ist).timestamp() * 1000),
    ]


def test_batch_naive_timestamps_are_rejected():
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), FakeBroker("upstox"))
    results = service.batch(
        [
            {
                "instrument_id": "IDX:NIFTY",
                "from_": "2026-11-06T09:15:00",
                "to": "2026-11-06T09:16:00",
            }
        ]
    )
    assert results[0]["error"]["code"] == "invalid_request"
    assert "UTC offset" in results[0]["error"]["message"]


def test_datalake_only_source_returns_empty_when_lake_misses():
    moment = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), FakeBroker("upstox"))
    result = service.history(
        "NSE:RELIANCE",
        "1m",
        moment,
        moment + timedelta(minutes=1),
        source="datalake",
    )
    assert result["source"] == "none"
    assert result["degraded"] is True


def _recording_history(windows: list[tuple[datetime, datetime]]):
    def history(instrument, tf, start, end):
        windows.append((start, end))
        return HistoricalSeries(
            instrument=instrument, timeframe=tf, candles=[], start=start, end=end
        )

    return history


def test_dhan_uses_its_declared_90_day_chunk_cap():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=60)
    windows: list[tuple[datetime, datetime]] = []
    dhan = FakeBroker("dhan")
    dhan.capabilities = dataclasses.replace(dhan.capabilities, max_history_days=90)
    dhan.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), dhan, FakeBroker("upstox"))
    service.history("IDX:NIFTY", "1m", start, end, broker="dhan")
    assert len(windows) == 1
    assert windows[0] == (start, end)


def test_upstox_still_chunks_at_its_30_day_cap():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=60)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    # Order is the newest-first walk (see the 10-year cap tests); the split is the
    # declared cap either way, so compare the windows themselves.
    assert len(windows) == 2
    assert sorted(windows) == [
        (start, start + timedelta(days=30)),
        (start + timedelta(days=30), end),
    ]


def test_a_non_default_cap_reaches_the_window_split_through_the_capability():
    """45 days is nobody's default: it can only come from the declared field.

    The pre-cap code split intraday windows at min(dhan 90, upstox 30) for
    every broker and a name-keyed branch would split a Dhan request at 90, so
    both answers differ from the 45/45/10 a declared 45-day cap produces.
    """
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=100)
    windows: list[tuple[datetime, datetime]] = []
    dhan = FakeBroker("dhan")
    dhan.capabilities = dataclasses.replace(dhan.capabilities, max_history_days=45)
    dhan.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), dhan, FakeBroker("upstox"))
    service.history("IDX:NIFTY", "1m", start, end, broker="dhan")
    assert sorted(windows) == [
        (start, start + timedelta(days=45)),
        (start + timedelta(days=45), start + timedelta(days=90)),
        (start + timedelta(days=90), end),
    ]


@pytest.mark.parametrize(("range_days", "expected_windows"), [(90, 1), (91, 2)])
def test_the_declared_cap_splits_only_when_the_range_exceeds_it(
    range_days: int, expected_windows: int
) -> None:
    """A range of exactly the declared cap is one request; one day more is two."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=range_days)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=90)
    upstox.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    assert len(windows) == expected_windows


def test_a_window_wider_than_the_bound_is_clipped_for_every_source():
    """A 25-year request is a clipped ten-year one: one chunk, not a fan-out.

    The bound used to live only in the Yahoo adapter's truncation, so the service
    handed the whole window to the chunker: ~7 chart calls for a daily source and
    a reply over the 5000-bar cap.
    """
    end = datetime(2026, 11, 20, tzinfo=UTC)
    start = end - timedelta(days=25 * 365)
    windows: list[tuple[datetime, datetime]] = []
    dhan = FakeBroker("dhan")
    dhan.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), dhan, FakeBroker("upstox"))
    result = service.history("IDX:NIFTY", "1d", start, end, source="broker", broker="dhan")
    assert windows == [(end - timedelta(days=3650), end)]
    assert result["coverage"]["returned"] <= 5000
    assert datetime.fromisoformat(result["coverage"]["from"]) == end - timedelta(days=3650)


def test_a_clipped_window_shares_one_cache_entry():
    """The clipped window is what is cached, so an over-wide poll is one read."""
    end = datetime(2026, 11, 20, tzinfo=UTC)
    windows: list[tuple[datetime, datetime]] = []
    dhan = FakeBroker("dhan")
    dhan.history_impl = _recording_history(windows)
    service = _service(FakeWindowLoader(()), dhan, FakeBroker("upstox"))
    service.history(
        "IDX:NIFTY", "1d", end - timedelta(days=25 * 365), end, source="broker", broker="dhan"
    )
    service.history(
        "IDX:NIFTY", "1d", end - timedelta(days=12 * 365), end, source="broker", broker="dhan"
    )
    assert len(windows) == 1


def _dense_history(
    windows: list[tuple[datetime, datetime]],
    bars_per_chunk: int,
    clock: FakeClock | None = None,
    seconds_per_chunk: float = 0.0,
):
    """Record each chunk window and answer it with a dense minute-bar run.

    Unlike :func:`_recording_history` this answers bars rather than an empty series,
    because a cap that only stops the loop *between* chunks is invisible to an empty
    source: the overshoot has to be inside one chunk to show up in the reply.
    """

    def history(instrument, tf, start, end):
        windows.append((start, end))
        if clock is not None:
            clock.advance(seconds_per_chunk)
        step = timedelta(minutes=1)
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[
                make_candle(instrument, end - step * (index + 1), timeframe=tf)
                for index in range(bars_per_chunk)
            ],
            start=start,
            end=end,
        )

    return history


def test_a_ten_year_minute_request_is_capped_in_chunks_and_in_bars():
    """A legal 10-year ``1m`` request costs one chunk and ships at most ``MAX_BARS``.

    Two separate runaway, both reachable from ``GET /v1/history/{id}?timeframe=1m``
    and ``POST /v1/history/batch``:

    * the forward chunk walk asked for every one of the 122 windows a 10-year ``1m``
      range splits into on a 30-day adapter before it could truncate, and
    * the ``>= MAX_BARS`` check sat *after* a whole chunk, so the reply carried that
      chunk in full — one Upstox 30-day ``1m`` chunk is ~11k bars, more than twice
      the cap, and a datalake or broker reply never passed a cap at all.

    The walk now goes newest first and :meth:`HistoryService._result` truncates, so
    the reply is the recent end of the window in exactly ``MAX_BARS`` bars.
    """
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _dense_history(windows, MAX_BARS + 1000)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "1m", start, end, broker="upstox")

    # A single chunk already overshoots the cap, so the walk stops after one call:
    # 1 where the forward walk needed all 122 windows in the clipped range.
    assert len(windows) == 1
    # And the chunk it asked for is the newest end of the window, not the decade-ago
    # start a forward walk would have opened with.
    assert windows[0][1] == end
    assert len(result["bars"]) <= 5000
    assert len(result["bars"]) == MAX_BARS
    assert result["coverage"]["returned"] == len(result["bars"])
    # The kept bars are the recent ones a chart renders, so the reply still covers
    # the end of the window (a forward walk plus truncation would not).
    assert result["coverage"]["complete"] is True


def _doubled_history(
    windows: list[tuple[datetime, datetime]],
    unique_per_chunk: int,
):
    """Record each chunk window and answer it with every bar served twice.

    A broker that hands the boundary bar back from both chunks it belongs to is what
    makes the raw walk and the reply diverge: :func:`_fetch_chunks` counts the candles
    it *collected* when it decides to stop and dedupes by timestamp afterwards, so a
    walk can break on ``MAX_BARS`` and still ship half as many unique bars.
    """

    def history(instrument, tf, start, end):
        windows.append((start, end))
        step = timedelta(minutes=1)
        candles = [
            make_candle(instrument, end - step * (index + 1), timeframe=tf)
            for index in range(unique_per_chunk)
        ]
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[bar for candle in candles for bar in (candle, candle)],
            start=start,
            end=end,
        )

    return history


def test_a_capped_ten_year_minute_reply_reports_itself_truncated():
    """A 10-year ``1m`` reply cut to ``MAX_BARS`` must say so on the wire.

    ``coverage.complete`` is a right-edge test, so the reply that kept its newest 5000
    bars of a 5.26M-bar window reads ``complete: true``. That is the lie Decision A
    exists to remove; ``truncated`` is the honest half, and the kept range still has to
    be the recent end a chart renders.
    """
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _dense_history(windows, MAX_BARS + 1000)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    coverage = result["coverage"]

    assert coverage["truncated"] is True
    assert coverage["returned"] == MAX_BARS == len(result["bars"])
    assert coverage["complete"] is True
    # ``bars[0]`` is the oldest bar that survived the cut: MAX_BARS minutes before the
    # newest one, i.e. the recent end of the window, not a decade-old tail.
    assert result["bars"][0]["t"] == int((end - timedelta(minutes=MAX_BARS)).timestamp() * 1000)


def test_a_reply_that_fits_under_the_cap_reports_no_cut():
    """Nothing dropped, nothing reported as dropped — on both halves of the test.

    The first shape is a broker window the walk never reaches the cap on. The second is
    a datalake reply of *exactly* ``MAX_BARS`` bars: the lake is never chunked, so its
    verdict is the length alone, and a ``len(bars) >= MAX_BARS`` heuristic would call
    an exact fill a cut.
    """
    end = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _dense_history(windows, MAX_BARS - 1000)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "1m", end - timedelta(days=3), end, broker="upstox")
    assert len(windows) == 1
    assert result["coverage"]["returned"] == MAX_BARS - 1000
    assert result["coverage"]["truncated"] is False

    loader = FakeWindowLoader(
        tuple(
            make_candle(equity(), end - timedelta(minutes=MAX_BARS - index))
            for index in range(MAX_BARS)
        )
    )
    served = _service(loader, FakeBroker("dhan"), FakeBroker("upstox")).history(
        "NSE:RELIANCE", "1m", end - timedelta(days=10), end
    )
    assert served["source"] == "datalake"
    assert served["coverage"]["returned"] == MAX_BARS
    assert served["coverage"]["truncated"] is False


def test_a_datalake_reply_over_the_cap_reports_truncated():
    """The source that is never chunked can only be caught by the length test.

    ``chunk_stopped`` is false on the datalake path — the capped walk is the broker
    fan-out — so without ``len(bars) > MAX_BARS`` a lake window of 10000 bars would
    ship 5000 of them and report no cut.
    """
    end = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    loader = FakeWindowLoader(
        tuple(
            make_candle(equity(), end - timedelta(minutes=2 * MAX_BARS - index))
            for index in range(2 * MAX_BARS)
        )
    )
    service = _service(loader, FakeBroker("dhan"), FakeBroker("upstox"))
    result = service.history("NSE:RELIANCE", "1m", end - timedelta(days=10), end)
    assert result["source"] == "datalake"
    assert result["coverage"]["returned"] == MAX_BARS
    assert result["coverage"]["truncated"] is True


def test_a_walk_stopped_at_the_cap_reports_truncated_below_it():
    """The case the heuristic misses, and the reason the exact variant was chosen.

    Every bar here is served twice, so the raw walk breaks on ``MAX_BARS`` while the
    dedupe lands the reply at half the cap. ``returned`` says nothing was cut and
    ``complete`` says the window is covered, yet the older 3646 days of the request
    were never fetched: only the walk's own verdict can report that.
    """
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _doubled_history(windows, MAX_BARS // 2 + 100)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)
    result = service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    coverage = result["coverage"]

    # One chunk was enough to hit the cap, so the walk stopped with the window unfetched.
    assert len(windows) == 1
    assert coverage["returned"] == MAX_BARS // 2 + 100 < MAX_BARS
    assert coverage["truncated"] is True


def test_a_cached_replay_keeps_the_truncated_flag():
    """Truncation must not depend on whether this reply came from the cache.

    ``history`` answers a hit with ``{**cached, "cached": True}``, so the key has to
    ride along in the stored payload rather than be recomputed on the load path.
    """
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _dense_history(windows, MAX_BARS + 1000)
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)

    first = service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    second = service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    assert second["cached"] is True
    assert first["coverage"]["truncated"] is True
    assert second["coverage"] == first["coverage"]
    assert second["coverage"]["returned"] == MAX_BARS
    assert sum(1 for call in upstox.calls if call[0] == "history") == 1


def test_the_resample_leg_keeps_the_cap_verdict():
    """The pair survives both legs of :meth:`HistoryService._broker_series`.

    The ``except ValueError`` there exists so a broker that rejects a timeframe falls
    back to resampling, and ``HistoricalSeries`` iterates its candles — so an unpack
    added inside that ``try`` is either swallowed into a silent wrong-timeframe answer
    or folds into two ``Candle`` objects. The shape of the pair is pinned here instead,
    on the direct leg and on the ``_RESAMPLE_FROM`` leg.
    """
    end = datetime(2026, 11, 6, 9, 15, tzinfo=UTC)
    start = end - timedelta(days=4)
    windows: list[tuple[datetime, datetime]] = []
    dense = _dense_history(windows, MAX_BARS + 100)

    def history(instrument, tf, window_start, window_end):
        if tf is Timeframe.M30:
            raise ValueError("unsupported timeframe")
        return dense(instrument, tf, window_start, window_end)

    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=90)
    upstox.history_impl = history
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox)

    direct, direct_stopped = service._broker_series(
        upstox, equity(), Timeframe.M15, start, end
    )
    resampled, resampled_stopped = service._broker_series(
        upstox, equity(), Timeframe.M30, start, end
    )
    assert direct_stopped is True
    assert resampled_stopped is True
    assert direct.timeframe is Timeframe.M15
    assert resampled.timeframe is Timeframe.M30


def test_a_slow_chunk_walk_refuses_with_the_typed_budget_error():
    """A broker that spends the window mid-fan-out is refused with a typed 429.

    The walk raised ``tradex_domain.errors.BudgetExhaustedError``, an ``SDKError``
    rather than a ``GatewayError``: ``batch()``'s ``except GatewayError`` could not
    see it, so the refused instrument fell into the ``except Exception`` branch and
    was reported as ``internal_error`` with ``retry_after: null`` instead of a
    retryable ``budget_exhausted``.
    """
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    clock = FakeClock()
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    # Below the cap, so the walk keeps going and the budget is what stops it.
    upstox.history_impl = _dense_history(
        windows, 60, clock=clock, seconds_per_chunk=REQUEST_BUDGET_SECONDS / 2
    )
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), upstox, clock=clock)
    with pytest.raises(BudgetExhausted) as excinfo:
        service.history("IDX:NIFTY", "1m", start, end, broker="upstox")
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after == REQUEST_BUDGET_SECONDS
    # It stopped on the deadline, not by walking out the fan-out.
    assert len(windows) < 122


def test_batch_reports_a_spent_budget_per_item_and_still_serves_the_rest():
    """One instrument out of time must not become ``internal_error``, nor sink the batch."""
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = end - timedelta(days=3650)
    clock = FakeClock()
    slow_windows: list[tuple[datetime, datetime]] = []
    fast_windows: list[tuple[datetime, datetime]] = []
    slow = FakeBroker("upstox")
    slow.capabilities = dataclasses.replace(slow.capabilities, max_history_days=30)
    slow.history_impl = _dense_history(
        slow_windows, 60, clock=clock, seconds_per_chunk=REQUEST_BUDGET_SECONDS / 2
    )
    fast = FakeBroker("dhan")
    fast.history_impl = _dense_history(fast_windows, 60)
    service = _service(FakeWindowLoader(()), slow, fast, clock=clock)
    results = service.batch(
        [
            {
                "instrument_id": "IDX:NIFTY",
                "timeframe": "1m",
                "broker": "upstox",
                "from_": start.isoformat(),
                "to": end.isoformat(),
            },
            {
                # A one-day window: cheap enough to answer after the first item
                # spent the shared fake clock, which is the point — a refused
                # instrument must not take the served one down with it.
                "instrument_id": "IDX:NIFTY",
                "timeframe": "1m",
                "broker": "dhan",
                "from_": (end - timedelta(days=1)).isoformat(),
                "to": end.isoformat(),
            },
        ]
    )
    refused = results[0]["error"]
    assert refused["code"] == "budget_exhausted"
    assert refused["retryable"] is True
    assert refused["retry_after"] == REQUEST_BUDGET_SECONDS
    assert results[1]["bars"]
    assert len(slow_windows) < 122


def test_the_chunk_walk_refuses_with_a_gateway_error_not_an_sdk_error():
    """The budget raise is typed where it is made, not only where it happens to pass.

    The walk raised ``tradex_domain.errors.BudgetExhaustedError`` (an ``SDKError``)
    and relied on ``MarketDataRouter.call`` translating it, which is the only reason
    the route answered 429 at all. ``_fetch_chunks`` is a module function with callers
    outside the router, and for those the same raise is an unmapped 500 with no
    ``retry_after`` — or ``internal_error`` in a batch envelope.
    """
    from tradex_market_data.history import _fetch_chunks

    end = datetime(2026, 1, 1, tzinfo=UTC)
    clock = FakeClock()
    windows: list[tuple[datetime, datetime]] = []
    upstox = FakeBroker("upstox")
    upstox.capabilities = dataclasses.replace(upstox.capabilities, max_history_days=30)
    upstox.history_impl = _dense_history(
        windows, 60, clock=clock, seconds_per_chunk=REQUEST_BUDGET_SECONDS
    )
    with request_budget(REQUEST_BUDGET_SECONDS, clock):
        with pytest.raises(GatewayError) as excinfo:
            _fetch_chunks(upstox, equity(), Timeframe.M1, end - timedelta(days=3650), end)
    assert isinstance(excinfo.value, BudgetExhausted)
    assert excinfo.value.status == 429
    assert excinfo.value.retry_after == REQUEST_BUDGET_SECONDS
    assert len(windows) < 122


class _Completed:
    """Future double for a callable that already ran."""

    def result(self, timeout=None):
        return None


class _InlineExecutor:
    """Executor double that runs each submitted callable immediately, here."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def submit(self, fn, *args, **kwargs):
        self.calls.append((fn, args, kwargs))
        fn(*args, **kwargs)
        return _Completed()


def _two_item_batch(first_minute: int) -> list[dict[str, object]]:
    base = datetime(2026, 11, 6, 9, 0, tzinfo=UTC)
    return [
        {
            "instrument_id": "IDX:NIFTY",
            "timeframe": "1m",
            "from_": (base + timedelta(minutes=first_minute)).isoformat(),
            "to": (base + timedelta(minutes=first_minute + 1)).isoformat(),
        },
        {
            "instrument_id": "IDX:NIFTY",
            "timeframe": "1m",
            "from_": (base + timedelta(minutes=first_minute + 2)).isoformat(),
            "to": (base + timedelta(minutes=first_minute + 3)).isoformat(),
        },
    ]


def _bar_brokers(delay: float = 0.05) -> tuple[FakeBroker, FakeBroker]:
    dhan, upstox = FakeBroker("dhan"), FakeBroker("upstox")

    def history(instrument, tf, start, end):
        time.sleep(delay)
        return HistoricalSeries(
            instrument=instrument,
            timeframe=tf,
            candles=[make_candle(instrument, end, timeframe=tf)],
            start=start,
            end=end,
        )

    dhan.history_impl = upstox.history_impl = history
    return dhan, upstox


def test_batch_uses_the_injected_executor_without_a_nested_pool():
    items = _two_item_batch(0)
    executor = _InlineExecutor()
    service = _service(
        FakeWindowLoader(()), FakeBroker("dhan"), FakeBroker("upstox"), executor=executor
    )
    results = service.batch(items)
    # Every item is handed to the injected executor: batch() never builds a
    # pool of its own (a nested ThreadPoolExecutor would leave this count at
    # zero) and it never assumes the calling thread may run an item.
    assert len(executor.calls) == 2
    assert [item["broker"] for item in results] == ["upstox", "upstox"]
    assert [item["coverage"]["from"] for item in results] == [
        "2026-11-06T09:00:00+00:00",
        "2026-11-06T09:02:00+00:00",
    ]


def test_two_concurrent_batches_finish_on_a_saturated_batch_pool():
    """batch() fans out on the pool it was given, never on the caller's.

    Two parents run on their own 2-worker pool while the service holds a
    separate 2-worker pool. batch() blocks on every child, so parents must
    never be the workers those children are queued behind.
    """
    batch_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gateway-batch")
    caller_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gateway-broker")
    dhan, upstox = _bar_brokers()
    service = _service(FakeWindowLoader(()), dhan, upstox, executor=batch_pool)
    parents = [caller_pool.submit(service.batch, _two_item_batch(offset)) for offset in (0, 10)]
    try:
        _, not_done = wait(parents, timeout=10)
        assert not not_done, "batch parents blocked on a saturated pool"
        results = [item for parent in parents for item in parent.result(timeout=10)]
    finally:
        batch_pool.shutdown(wait=False, cancel_futures=True)
        caller_pool.shutdown(wait=False, cancel_futures=True)
    assert len(results) == 4
    assert all(item["bars"] for item in results), results
    assert not any("error" in item for item in results), results


def test_batch_never_waits_on_the_pool_that_runs_it():
    """Regression: with the real wiring, saturated request workers cannot stall.

    Each route, including POST /v1/history/batch, runs its service call inside
    app.state.executor, and batch() blocks until its children are done. If the
    batch path submits those children back into that same bounded pool, then
    with broker_workers concurrent batches of >=2 items every worker is a
    waiting parent whose children sit behind it in the queue: the children
    never start, the parents never return, and nothing times out. Running item
    0 inline does not break that cycle — it only delays the deadlock.
    """
    from fastapi.testclient import TestClient

    dhan, upstox = _bar_brokers()
    app = compat_app(
        {
            "dhan": BrokerRuntime("dhan", dhan),
            "upstox": BrokerRuntime("upstox", upstox),
        },
        config=gateway_config(broker_workers=2),
    )
    with TestClient(app):
        parents = [
            app.state.executor.submit(app.state.history.batch, _two_item_batch(offset))
            for offset in (0, 10)
        ]
        done, not_done = wait(parents, timeout=10)
        try:
            assert not not_done, (
                "batch() blocked on the request pool: its children are queued "
                "behind the parents that wait for them"
            )
            results = [item for parent in parents for item in parent.result(timeout=10)]
        finally:
            app.state.executor.shutdown(wait=False, cancel_futures=True)
    assert len(results) == 4
    assert all(item["bars"] for item in results), results
    assert not any("error" in item for item in results), results


def test_batch_unexpected_error_message_is_canonical():
    """A non-GatewayError in one batch item must not leak its text."""
    service = _service(FakeWindowLoader(()), FakeBroker("dhan"), FakeBroker("upstox"))
    # Missing instrument_id raises KeyError inside history() — a
    # non-GatewayError that reaches the batch handler's fallback branch.
    results = service.batch([{"timeframe": "1m"}])
    assert results[0]["error"]["code"] == "internal_error"
    assert results[0]["error"]["message"] == "internal error"


def test_batch_wait_is_bounded_by_timeout():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    release = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1)
    service = HistoryService.__new__(HistoryService)
    service._executor, service._timeout = pool, 0.2
    service.history = lambda *a, **k: release.wait(5)
    try:
        started = time.monotonic()
        out = service.batch([{"instrument_id": "NSE:X"}])
        assert time.monotonic() - started < 1.5
        assert out[0]["error"]["message"] == "request timed out"
        assert out[0]["error"]["retryable"] is True
    finally:
        release.set()
        pool.shutdown(wait=False)


def test_fetch_chunks_tolerates_naive_candle_timestamp():
    from tradex_market_data.history import _fetch_chunks

    start = datetime(2026, 11, 3, 3, 30, tzinfo=UTC)
    end = datetime(2026, 11, 3, 4, 0, tzinfo=UTC)
    broker = FakeBroker("dhan")
    # naive candle timestamps follow the broker rule: UTC
    broker.history_impl = lambda instrument, tf, ws, we: HistoricalSeries(
        instrument=instrument,
        timeframe=tf,
        candles=[make_candle(instrument, datetime(2026, 11, 3, 3, 45))],
        start=ws,
        end=we,
    )
    series, _stopped = _fetch_chunks(broker, equity(), Timeframe.M1, start, end)
    assert len(series.candles) == 1


def test_attach_executor_does_not_replace_an_existing_one() -> None:
    first, second = ThreadPoolExecutor(1), ThreadPoolExecutor(1)
    directory, router = InstrumentDirectory({}), MarketDataRouter(gateway_config(), {})
    svc = HistoryService(directory, router, executor=first, timeout=1.0)
    svc.attach_executor(second, 9.0)
    assert svc._executor is first and svc._timeout == 1.0
    bare = HistoryService(directory, router)
    bare.attach_executor(second, 9.0)
    assert bare._executor is second and bare._timeout == 9.0
    first.shutdown()
    second.shutdown()
