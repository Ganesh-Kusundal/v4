"""SyncService — bounded, coverage-validated datalake sync."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd
from tradex_domain import OHLC, Candle, Equity, HistoricalSeries, Price, Quantity, Timeframe
from tradex_domain.market_calendar import IST, to_ist_naive
from tradex_market_data.sync_service import (
    SyncConfig,
    SyncService,
    series_to_frame,
    servable_bounds,
)

START = datetime(2026, 8, 3, 9, 15)
END = datetime(2026, 8, 3, 15, 30)


def _eq(symbol: str) -> Equity:
    return Equity.of("NSE", symbol)


def _candle(inst, ts: datetime) -> Candle:
    # Real broker output: tz-aware UTC at the correct instant for the IST
    # wall-clock timestamp (provider_common.parse_timestamp pins naive strings
    # to UTC). Tagging the IST wall clock as UTC — the old fixture's bug —
    # shifts every session 5.5h and fails coverage validation.
    return Candle(
        instrument=inst,
        timeframe=Timeframe.M1,
        ohlc=OHLC(
            open=Price(value=Decimal("100")),
            high=Price(value=Decimal("101")),
            low=Price(value=Decimal("99")),
            close=Price(value=Decimal("100")),
        ),
        volume=Quantity(value=Decimal("1000")),
        timestamp=ts.replace(tzinfo=IST).astimezone(UTC),
    )


def _full_series(inst, start: datetime, end: datetime) -> HistoricalSeries:
    stamps, t = [], start
    while t <= end:
        stamps.append(t)
        t += timedelta(minutes=1)
    return HistoricalSeries(
        instrument=inst,
        timeframe=Timeframe.M1,
        candles=[_candle(inst, s) for s in stamps],
        start=start,
        end=end,
    )


class _Store:
    def __init__(self) -> None:
        self.rows = 0

    def upsert(self, df: pd.DataFrame, *, conflict: str = "replace") -> int:
        self.rows += len(df)
        return len(df)

    def read(self, **kw) -> pd.DataFrame:
        return pd.DataFrame()

    def date_range(self, symbol):
        return None


class _MemStore:
    """In-memory store: upsert records frames; read returns them filtered.

    ``_Store`` always reads empty, so converge could never observe the
    coverage its own sync pass wrote and would loop to the pass cap. This
    stand-in closes that loop: the second scan sees the written candles.
    """

    def __init__(self) -> None:
        self.frames: list[pd.DataFrame] = []

    def upsert(self, df: pd.DataFrame, *, conflict: str = "replace") -> int:
        self.frames.append(df)
        return len(df)

    def read(self, *, symbols, start, end, timeframe) -> pd.DataFrame:
        if not self.frames:
            return pd.DataFrame()
        df = pd.concat(self.frames, ignore_index=True)
        df = df[df["symbol"].isin(symbols)]
        ts = pd.to_datetime(df["timestamp"])
        return df[(ts >= pd.Timestamp(start)) & (ts <= pd.Timestamp(end))]

    def date_range(self, symbol):
        return None


class FakeBroker:
    """Programmable broker: rate-limit N times, truncate, sleep, or serve."""

    def __init__(self, *, fail_first=0, partial=False, delay_s=0.0) -> None:
        self._fail_first = fail_first
        self._partial = partial
        self._delay_s = delay_s
        self._calls: dict[str, int] = {}
        self.rate_limiter = None

    def history(self, inst, timeframe, start, end):
        sym = inst.symbol
        self._calls[sym] = self._calls.get(sym, 0) + 1
        if self._delay_s:
            time.sleep(self._delay_s)
        if self._calls[sym] <= self._fail_first:
            raise RuntimeError("429 rate limited")
        if self._partial:
            half = start + (end - start) / 2
            return _full_series(inst, start, half)
        return _full_series(inst, start, end)


def _service(broker, *, budget_s=30.0, backoff_s=0.0, validate=True) -> SyncService:
    return SyncService(
        broker,
        _Store(),
        SyncConfig(
            timeframe="1m",
            budget_seconds=budget_s,
            initial_backoff_s=backoff_s,
            validate_coverage=validate,
        ),
    )


def test_sync_fetches_and_writes_normal() -> None:
    svc = _service(FakeBroker())
    report = svc.sync([_eq("X")], START, END)
    assert report.fetched == 1
    assert report.written > 0
    assert report.failed == {}


def test_sync_retries_rate_limit_then_succeeds() -> None:
    svc = _service(FakeBroker(fail_first=1), backoff_s=0.0)
    report = svc.sync([_eq("X"), _eq("Y")], START, END)
    assert report.failed == {}
    assert report.fetched == 2


def test_sync_respects_budget() -> None:
    svc = _service(FakeBroker(delay_s=5.0), budget_s=1.0)
    t0 = time.monotonic()
    report = svc.sync([_eq("X"), _eq("Y")], START, END)
    assert time.monotonic() - t0 < 3.0  # never hangs
    assert report.resumable is True


def test_budget_expiry_reports_failed_not_skipped() -> None:
    """T4: symbols the budget never reached are failed, not skipped — a
    skipped symbol reads as 'not its fault', a failed one as 'rerun me'."""
    svc = _service(FakeBroker(delay_s=5.0), budget_s=1.0)
    report = svc.sync([_eq("X"), _eq("Y")], START, END)
    assert report.skipped == []
    assert report.failed == {"X": "budget_exhausted", "Y": "budget_exhausted"}
    assert report.resumable is True


def test_converge_with_unrooted_store_creates_no_lock_file(tmp_path, monkeypatch) -> None:
    """I2: a duck-typed in-memory store has no identifiable lake root, so
    converge must not fall back to the real datalake_root() and create a
    lock file there."""
    real_lake = tmp_path / "real_lake"
    real_lake.mkdir()
    monkeypatch.setenv("TRADEX_DATALAKE_ROOT", str(real_lake))
    svc = SyncService(FakeBroker(), _MemStore(), SyncConfig(timeframe="1m"))
    report = svc.converge([_eq("X")], START, END)
    assert report.converged is True
    assert not (real_lake / ".lake.lock").exists()


def test_sync_detects_partial_response() -> None:
    svc = _service(FakeBroker(partial=True))
    report = svc.sync([_eq("X")], START, END)
    assert "X" in report.failed
    assert report.failed["X"] == "partial_response"
    assert report.written == 0


def test_converge_terminates_when_clean() -> None:
    svc = SyncService(FakeBroker(), _MemStore(), SyncConfig(timeframe="1m"))
    report = svc.converge([_eq("X")], START, END)
    assert report.converged is True


def test_converge_stops_at_budget() -> None:
    svc = _service(FakeBroker(delay_s=5.0), budget_s=1.0)
    t0 = time.monotonic()
    report = svc.converge([_eq("X"), _eq("Y")], START, END)
    assert time.monotonic() - t0 < 4.0
    assert report.converged is False
    assert report.resumable is True


def _truncated_series(inst, start, end, *, drop_minutes):
    """A full session's series with its tail cut off, as a venue serves it."""
    full = _full_series(inst, start, end)
    cutoff = end - timedelta(minutes=drop_minutes)
    return HistoricalSeries(
        instrument=inst,
        timeframe=Timeframe.M1,
        candles=[c for c in full.candles if to_ist_naive(c.timestamp) <= cutoff],
        start=start,
        end=end,
    )


class _FixedSeriesBroker:
    """Returns one canned series whatever it is asked for."""

    def __init__(self, series) -> None:
        self._series = series
        self.rate_limiter = None

    def history(self, inst, timeframe, start, end):
        return self._series


def test_sync_accepts_a_series_truncated_by_the_venue_ceiling() -> None:
    """Dhan's 1m series stops at 15:14, so a window ending at the close can
    never be covered to its last minute. Rejecting it would mark every symbol
    partial_response and write nothing — the regression simple_sync avoids."""
    inst = _eq("X")
    broker = _FixedSeriesBroker(_truncated_series(inst, START, END, drop_minutes=16))
    report = _service(broker).sync([inst], START, END)
    assert report.failed == {}
    assert report.fetched == 1
    assert report.written > 0


def test_sync_still_rejects_a_series_short_of_the_window() -> None:
    """Negative control: a response stopping well before the window is partial."""
    inst = _eq("X")
    broker = _FixedSeriesBroker(_truncated_series(inst, START, END, drop_minutes=120))
    report = _service(broker).sync([inst], START, END)
    assert report.failed.get("X") == "partial_response"
    assert report.written == 0


class _RecordingBroker(FakeBroker):
    """FakeBroker that remembers the exact windows it was asked for."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.windows: list[tuple[datetime, datetime]] = []

    def history(self, inst, timeframe, start, end):
        self.windows.append((start, end))
        return super().history(inst, timeframe, start, end)


class _NoHistoryBroker:
    """A broker that advertises it cannot serve history (e.g. PaperBroker)."""

    supports_history = False

    def __init__(self) -> None:
        self.calls = 0
        self.rate_limiter = None

    def history(self, inst, timeframe, start, end):
        self.calls += 1
        raise RuntimeError("paper broker has no historical data source")


def test_sync_skips_a_broker_without_history_instead_of_retrying() -> None:
    """The broker's own supports_history guard must short-circuit the batch:
    calling history() at all here is the bug (it retries forever otherwise)."""
    broker = _NoHistoryBroker()
    svc = _service(broker, budget_s=30.0)
    t0 = time.monotonic()
    report = svc.sync([_eq("X"), _eq("Y")], START, END)
    assert time.monotonic() - t0 < 2.0
    assert broker.calls == 0
    assert sorted(report.skipped) == ["X", "Y"]
    assert report.failed == {}


def test_sync_range_scoped_fetch_asks_only_for_the_ranges() -> None:
    """A range-scoped sync must not widen the request to the whole window —
    asking Dhan for a full session to fill a tail hole returns the wrong bars."""
    broker = _RecordingBroker()
    svc = _service(broker)
    inst = _eq("X")
    hole = [(datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5))]
    report = svc.sync([inst], START, END, ranges={str(inst.instrument_id): hole})
    assert report.failed == {}
    assert report.fetched == 1
    assert report.written > 0
    assert broker.windows == [(datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5))]


def test_scan_honours_holidays() -> None:
    """A holiday is not an expected session, so a symbol with no bars that day
    is complete, not gapped. The scan window spans three weekdays and the
    store holds the first and third — the middle one is the holiday."""
    from tradex_market_data.sync_service import series_to_frame

    inst = _eq("X")
    aug5 = datetime(2026, 8, 5, 9, 15)
    end = datetime(2026, 8, 5, 15, 30)
    holiday = datetime(2026, 8, 4).date()  # Tue, between the two stored days

    store = _MemStore()
    store.frames.append(series_to_frame(_full_series(inst, START, END), inst.symbol))
    store.frames.append(
        series_to_frame(_full_series(inst, aug5, end), inst.symbol)
    )
    svc = SyncService(FakeBroker(), store, SyncConfig(timeframe="1m"))

    assert svc.scan([inst], START, end, holidays={holiday}).gaps == []
    # control: without the exclusion the holiday IS an expected session
    assert len(svc.scan([inst], START, end).gaps) == 1


def test_converge_does_not_refetch_a_deterministic_failure() -> None:
    """A truncated response reproduces on every pass, so re-fetching it only
    burns the budget. converge must try each symbol once and stop."""
    broker = FakeBroker(partial=True)
    svc = _service(broker, budget_s=30.0, backoff_s=0.0)
    report = svc.converge([_eq("X")], START, END)
    assert report.converged is False
    assert report.resumable is True
    assert report.failed.get("X") == "partial_response"
    assert broker._calls["X"] == 1  # not 10 passes of the same partial


def _frame_missing_interior(inst, start, end, drop_from, minutes):
    """A full session's frame with a short interior run removed."""
    from tradex_market_data.sync_service import series_to_frame

    df = series_to_frame(_full_series(inst, start, end), inst.symbol)
    ts = pd.to_datetime(df["timestamp"])
    drop = (ts >= pd.Timestamp(drop_from)) & (
        ts < pd.Timestamp(drop_from) + pd.Timedelta(minutes=minutes)
    )
    return df[~drop]


def test_converge_does_not_report_clean_over_a_floored_hole() -> None:
    """A real hole under min_gap_stamps is not a clean lake — converge must say
    so instead of returning converged=True (the blind spot CLAUDE.md records)."""
    inst = _eq("X")
    store = _MemStore()
    store.frames.append(
        _frame_missing_interior(inst, START, END, datetime(2026, 8, 3, 10, 0), 5)
    )
    svc = SyncService(
        FakeBroker(), store, SyncConfig(timeframe="1m", min_gap_stamps=15)
    )
    report = svc.converge([inst], START, END)
    assert report.converged is False
    assert report.under_floored == ("X",)
    assert report.resumable is False  # a rerun at this floor changes nothing


def test_coverage_accepts_utc_candles_at_ist_instants() -> None:
    """A broker returning tz-aware UTC candles at the correct instants for a
    09:15-15:30 IST window must pass coverage — not be flagged partial_response.
    """
    inst = _eq("X")
    series = _full_series(inst, START, END)
    first_utc = series.candles[0].timestamp
    last_utc = series.candles[-1].timestamp
    assert first_utc.tzinfo is not None
    assert to_ist_naive(first_utc) == START
    assert to_ist_naive(last_utc) == END
    svc = _service(FakeBroker())
    assert svc._covers(series, [(START, datetime(2026, 8, 3, 15, 14))], set()) is True
    report = svc.sync([inst], START, END)
    assert report.failed == {}
    assert report.fetched == 1
    assert report.written > 0


def test_converge_does_not_chase_the_dhan_tail() -> None:
    """A session that ends at 15:14 is complete. 15:15–15:29 is the venue ceiling."""
    inst = _eq("X")
    store = _MemStore()
    store.frames.append(series_to_frame(
        _truncated_series(inst, START, END, drop_minutes=16), inst.symbol,
    ))
    svc = SyncService(FakeBroker(), store, SyncConfig(timeframe="1m", min_gap_stamps=1))
    report = svc.converge([inst], START, END)
    assert report.converged is True
    assert report.fetched == 0


def test_sync_writes_only_the_requested_minutes() -> None:
    """A broker that returns the whole session must not overwrite the rest of the day."""
    inst = _eq("X")
    hole = [(datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5))]

    class _Capture(_Store):
        def __init__(self) -> None:
            super().__init__()
            self.frames: list[pd.DataFrame] = []

        def upsert(self, df: pd.DataFrame, *, conflict: str = "replace") -> int:
            self.frames.append(df)
            return super().upsert(df)

    store = _Capture()
    svc = SyncService(
        _FixedSeriesBroker(_full_series(inst, START, END)),
        store,
        SyncConfig(timeframe="1m", budget_seconds=30, initial_backoff_s=0),
    )
    report = svc.sync([inst], START, END, ranges={str(inst.instrument_id): hole})
    assert report.failed == {}
    assert report.written == 6
    ts = pd.to_datetime(store.frames[0]["timestamp"])
    assert ts.min() == pd.Timestamp("2026-08-03 10:00")
    assert ts.max() == pd.Timestamp("2026-08-03 10:05")


def test_sync_rejects_a_hole_filled_only_by_a_phantom() -> None:
    """A 16:00 bar does not cover a missing 10:03, and nothing is written."""
    inst = _eq("X")
    hole = [(datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5))]
    full = _full_series(inst, hole[0][0], hole[0][1])
    candles = [
        c for c in full.candles
        if to_ist_naive(c.timestamp) != datetime(2026, 8, 3, 10, 3)
    ]
    candles.append(_candle(inst, datetime(2026, 8, 3, 16, 0)))
    series = HistoricalSeries(
        instrument=inst, timeframe=Timeframe.M1, candles=candles,
        start=hole[0][0], end=hole[0][1],
    )
    report = _service(_FixedSeriesBroker(series)).sync(
        [inst], START, END, ranges={str(inst.instrument_id): hole},
    )
    assert report.failed.get("X") == "partial_response"
    assert report.written == 0


def test_a_covered_hole_is_written_when_its_sibling_is_short() -> None:
    """One missing minute must not discard a hole that came back complete."""
    inst = _eq("X")
    morning = (datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5))
    later = (datetime(2026, 8, 3, 11, 0), datetime(2026, 8, 3, 11, 5))

    class _MorningOnly:
        """Serves nothing after 11:00, however the request is shaped (both holes
        ride in one request since the fetch spans were coalesced)."""

        rate_limiter = None

        def history(self, inst, timeframe, start, end):
            full = _full_series(inst, start, end)
            return HistoricalSeries(
                instrument=inst,
                timeframe=Timeframe.M1,
                candles=[c for c in full.candles if to_ist_naive(c.timestamp) <= later[0]],
                start=start,
                end=end,
            )

    report = _service(_MorningOnly()).sync(
        [inst], START, END,
        ranges={str(inst.instrument_id): [morning, later]},
        now=datetime(2026, 8, 4, 10, 0),
    )
    assert report.failed.get("X") == "partial_response"
    assert report.written == 6


def test_scan_stops_before_the_minute_that_is_still_forming() -> None:
    """At 10:00:30 the 10:00 bar has not closed. 09:59 is the last required stamp."""
    inst = _eq("X")
    now = datetime(2026, 8, 3, 10, 0, 30)
    store = _MemStore()
    store.frames.append(series_to_frame(
        _full_series(inst, START, datetime(2026, 8, 3, 9, 59)), inst.symbol,
    ))
    svc = SyncService(FakeBroker(), store, SyncConfig(timeframe="1m"))
    assert svc.scan([inst], START, now, now=now).gaps == []


def test_a_date_only_end_includes_that_session() -> None:
    """`--end 2026-08-05` is midnight. That session is in the window."""
    now = datetime(2026, 8, 6, 10, 0)
    bounds = servable_bounds(datetime(2026, 8, 5), datetime(2026, 8, 5), now, set())
    assert bounds == (
        datetime(2026, 8, 5, 9, 15),
        datetime(2026, 8, 5, 15, 14),
    )


def test_a_second_sync_on_the_same_lake_is_refused(tmp_path) -> None:
    """Two syncs would exceed the shared Dhan rate and race on partitions."""
    from tradex_market_data.sync_service import SyncLocked, sync_lock

    with sync_lock(tmp_path):
        try:
            with sync_lock(tmp_path):
                raise AssertionError("second sync acquired the lock")
        except SyncLocked:
            pass
    with sync_lock(tmp_path):  # released on exit
        pass


def test_repair_order_is_partial_day_then_whole_session_then_open() -> None:
    from tradex_market_data.sync_service import _priority

    day = datetime(2026, 8, 3)
    hole = [(day.replace(hour=10, minute=0), day.replace(hour=10, minute=20))]
    session = [(day.replace(hour=9, minute=16), day.replace(hour=15, minute=14))]
    opens = [(day.replace(hour=9, minute=15), day.replace(hour=9, minute=15))]
    ordered = sorted([opens, session, hole], key=_priority)
    assert ordered == [hole, session, opens]


def _stored_row(timestamp: datetime, *, close: float, volume: int = 1000) -> dict:
    """A hand-written validation case: one stored row, minimal."""
    return {
        "symbol": "X",
        "exchange": "NSE",
        "kind": "equity",
        "timeframe": "1m",
        "timestamp": timestamp,
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": volume,
    }


def test_a_conflicting_observation_fails_the_symbol_loudly_and_keeps_the_stored_one(
    tmp_path,
) -> None:
    """T03: a same-key observation that disagrees with the stored one is
    refused — it never silently replaces the stored observation, and the
    symbol is reported as failed with the reason.

    Hand-written validation case: the repository holds no recorded capture of
    a vendor revision, so the *recorded* qualification of this branch is
    BLOCKED. What is proved here is the rule.
    """
    import pandas as pd
    from tradex_market_data.parquet_storage import ParquetStorage

    inst = _eq("X")
    store = ParquetStorage(tmp_path)
    # The stored observation at 09:15 says 200; the broker will say 100.
    store.upsert(pd.DataFrame([_stored_row(START, close=200.0)]))

    svc = SyncService(
        _FixedSeriesBroker(_full_series(inst, START, END)),
        store,
        SyncConfig(timeframe="1m", budget_seconds=30, initial_backoff_s=0),
    )
    report = svc.sync([inst], START, END)

    assert report.failed.get("X") == "conflicting_observation"
    assert report.conflicts == 1
    stored = store.read(symbols=["X"])
    kept = stored[stored["timestamp"] == pd.Timestamp(START)]
    assert len(kept) == 1
    assert float(kept.iloc[0]["close"]) == 200.0, (
        "the stored observation must survive the refused vendor revision"
    )
    assert list((tmp_path / "ingest_quarantine").glob("*")) != []


def test_a_store_without_a_conflict_policy_fails_loudly(tmp_path) -> None:
    """W1B (deliberately replaces the codified silent-REPLACE fallback test
    ``test_a_store_without_a_conflict_policy_is_reported``): a store that
    cannot express CONFLICT_REJECT is refused with TypeError before any
    write — never silently fallen back to REPLACE."""
    import pytest

    called: list[bool] = []

    class _LegacyStore(_Store):
        def upsert(self, df):  # type: ignore[override] — no policy parameter
            called.append(True)
            return len(df)

    inst = _eq("X")
    svc = SyncService(
        _FixedSeriesBroker(_full_series(inst, START, END)),
        _LegacyStore(),
        SyncConfig(timeframe="1m", budget_seconds=30, initial_backoff_s=0),
    )
    with pytest.raises(TypeError, match="conflict"):
        svc.sync([inst], START, END)
    assert called == [], "legacy store must not be called at all"


def test_fallback_broker_uses_its_own_limits(tmp_path) -> None:
    """T9/R10: a fallback broker's own last-1m ceiling governs the sync.

    The broker serves only to 15:20. Under Dhan's 15:14 ceiling that covers
    every servable minute and sync succeeds; under this broker's declared
    15:29 ceiling minutes 15:21-15:29 are required and missing, so the
    symbol must fail as partial — proof the fallback's limits, not the
    primary's, were used."""
    from types import SimpleNamespace

    inst = _eq("X")
    truncated_end = END.replace(hour=15, minute=20)
    broker = _FixedSeriesBroker(_full_series(inst, START, truncated_end))
    broker.limits = SimpleNamespace(last_1m=datetime(2026, 8, 3, 15, 29).time(),
                                    max_intraday_days=30)
    svc = SyncService(
        broker,
        _Store(),
        SyncConfig(timeframe="1m", budget_seconds=30, initial_backoff_s=0),
        broker_name="upstox",
    )
    from datetime import time as _time

    assert svc.last_1m == _time(15, 29)
    assert svc.broker_name == "upstox"
    report = svc.sync([inst], START, END)
    assert report.failed.get("X") == "partial_response"
    assert report.written == 0


def test_holes_on_neighbouring_days_ride_in_one_request() -> None:
    """One call carries a multi-day span; a call per missing session made a
    9-session catch-up cost 9 requests a symbol (measured 2026-12-13: ~43 min
    for 500 symbols against ~8). What is written is still only the holes."""
    broker = _RecordingBroker()
    svc = _service(broker)
    inst = _eq("X")
    holes = [
        (datetime(2026, 8, 3, 9, 15), datetime(2026, 8, 3, 15, 14)),
        (datetime(2026, 8, 4, 9, 15), datetime(2026, 8, 4, 15, 14)),
        (datetime(2026, 8, 5, 10, 0), datetime(2026, 8, 5, 10, 5)),
    ]
    report = svc.sync(
        [inst], holes[0][0], datetime(2026, 8, 5, 15, 14),
        ranges={str(inst.instrument_id): holes},
    )
    assert broker.windows == [(datetime(2026, 8, 3, 9, 15), datetime(2026, 8, 5, 10, 5))]
    assert report.failed == {}
    assert report.written == 360 + 360 + 6


def test_holes_far_apart_stay_separate_requests() -> None:
    """A sparse symbol must not pull the weeks between its holes."""
    broker = _RecordingBroker()
    svc = _service(broker)
    inst = _eq("X")
    holes = [
        (datetime(2026, 8, 3, 10, 0), datetime(2026, 8, 3, 10, 5)),
        (datetime(2026, 8, 12, 10, 0), datetime(2026, 8, 12, 10, 5)),
    ]
    report = svc.sync(
        [inst], datetime(2026, 8, 3, 9, 15), datetime(2026, 8, 12, 15, 14),
        ranges={str(inst.instrument_id): holes},
    )
    assert sorted(broker.windows) == holes
    assert report.written == 12


def test_the_next_batch_is_fetched_while_this_one_is_written() -> None:
    """Fetch and write overlap: writing a batch must not stall the venue.

    Measured 2026-12-13 on 500 symbols: ~3s of lake write per 20-symbol batch,
    ~75s of every run, during which nothing was being fetched. The write stays
    on the calling thread; the *next fetch* runs beside it. The store here
    blocks its first write until the broker has been
    asked for the second symbol — sequential code never asks, and times out."""
    import threading

    second_requested = threading.Event()
    overlapped: list[bool] = []

    class _Broker(FakeBroker):
        def history(self, inst, timeframe, start, end):
            if inst.symbol == "B":
                second_requested.set()
            return super().history(inst, timeframe, start, end)

    class _SlowStore(_Store):
        def upsert(self, df: pd.DataFrame, *, conflict: str = "replace") -> int:
            if not overlapped:
                overlapped.append(second_requested.wait(timeout=2.0))
            return super().upsert(df)

    svc = SyncService(
        _Broker(),
        _SlowStore(),
        SyncConfig(timeframe="1m", batch_size=1, max_workers=1, budget_seconds=30,
                   initial_backoff_s=0),
    )
    report = svc.sync([_eq("A"), _eq("B"), _eq("C")], START, END)
    assert overlapped == [True]
    assert report.failed == {}
    assert report.fetched == 3


def test_live_write_finishes_while_a_sync_waits_on_the_broker(tmp_path) -> None:
    """A converge stuck on the network must not hold the lake lock: the live
    feed's one-bar write for another symbol has to land meanwhile."""
    import threading

    from tradex_market_data.parquet_storage import ParquetStorage

    waiting, release = threading.Event(), threading.Event()

    class _Broker(FakeBroker):
        def history(self, inst, timeframe, start, end):
            waiting.set()
            release.wait(timeout=10)
            return super().history(inst, timeframe, start, end)

    store = ParquetStorage(tmp_path)
    svc = SyncService(_Broker(), store, SyncConfig(timeframe="1m"))
    bar = series_to_frame(_full_series(_eq("Y"), START, START), "Y")
    syncer = threading.Thread(
        target=svc.converge, args=([_eq("X")], START, END), daemon=True
    )
    writer = threading.Thread(target=store.upsert, args=(bar,), daemon=True)
    try:
        syncer.start()
        assert waiting.wait(timeout=5)
        writer.start()
        writer.join(timeout=2)
        assert not writer.is_alive()
    finally:
        release.set()
    syncer.join(timeout=10)
    assert not syncer.is_alive()
    assert set(store.symbols()) == {"X", "Y"}


class _LateOpenBroker:
    """Serves every minute from *first* on: the stock did not trade before it."""

    rate_limiter = None

    def __init__(self, first: datetime) -> None:
        self._first = first

    def history(self, inst, timeframe, start, end):
        return _full_series(inst, self._first, END)


def test_a_day_missing_only_minutes_before_the_first_trade_converges() -> None:
    """3MINDIA, 2026-12-29: first trade 09:18, so no venue has 09:15-09:17.
    The day used to be refused whole and retried forever."""
    store = _MemStore()
    svc = SyncService(
        _LateOpenBroker(START.replace(minute=18)), store, SyncConfig(timeframe="1m")
    )

    report = svc.converge([_eq("X")], START, END)

    assert report.failed == {}
    assert report.converged is True
    stored = pd.to_datetime(pd.concat(store.frames)["timestamp"])
    assert stored.min() == START.replace(minute=18)


def test_a_day_that_starts_long_after_the_open_is_still_refused() -> None:
    """A response that begins at 09:45 is a cut-short answer, not a late trade."""
    store = _MemStore()
    svc = SyncService(
        _LateOpenBroker(START.replace(minute=45)), store, SyncConfig(timeframe="1m")
    )

    report = svc.converge([_eq("X")], START, END)

    assert report.failed == {"X": "partial_response"}
    assert store.frames == []
