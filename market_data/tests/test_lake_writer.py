"""W1B: single LakeWriter — lock inside upsert, CONFLICT_REJECT everywhere, T8 ops."""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.lake_writer import LakeWriter
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    ConflictingObservationError,
    ParquetStorage,
)
from tradex_market_data.paths import lake_lock

_DAY = datetime(2026, 8, 3)  # a Monday


def _frame(symbol: str = "X", *, close: float = 100.0, start: datetime | None = None,
           minutes: int = 1) -> pd.DataFrame:
    start = start or _DAY.replace(hour=9, minute=15)
    stamps = [start + timedelta(minutes=i) for i in range(minutes)]
    return pd.DataFrame({
        "symbol": symbol, "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": stamps, "open": close, "high": close, "low": close,
        "close": close, "volume": 1000,
    })


def test_upsert_takes_lake_lock(tmp_path) -> None:
    """A writer in another thread waits while the lake lock is held."""
    store = ParquetStorage(tmp_path)
    done = threading.Event()

    def _write() -> None:
        store.upsert(_frame())
        done.set()

    with lake_lock(tmp_path):
        t = threading.Thread(target=_write)
        t.start()
        assert not done.wait(0.6), "upsert completed while another holder owned the lake"
    t.join(timeout=5)
    assert done.is_set()
    assert len(store.read(symbols=["X"])) == 1


def test_lake_lock_is_reentrant_in_one_thread(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    with lake_lock(tmp_path):
        # converge -> sync -> upsert all nest in one thread; must not deadlock.
        assert writer.upsert(_frame()) == 1
    assert len(writer.store.read(symbols=["X"])) == 1


def test_concurrent_writer_and_reader_see_whole_partitions(tmp_path) -> None:
    store = ParquetStorage(tmp_path)
    store.upsert(_frame(minutes=10))
    allowed = {10}
    stop = threading.Event()
    failures: list[str] = []

    def _reader() -> None:
        while not stop.is_set():
            try:
                n = len(store.read(symbols=["X"]))
                if n not in allowed:
                    failures.append(f"reader saw partial partition: {n} rows")
                    return
            except Exception as exc:  # noqa: BLE001 — reported below
                failures.append(f"reader raised: {exc!r}")
                return

    reader = threading.Thread(target=_reader)
    reader.start()
    start = _DAY.replace(hour=9, minute=25)
    for i in range(5):
        store.upsert(_frame(start=start + timedelta(days=i)))
        allowed.add(10 + i + 1)
        time.sleep(0.01)
    stop.set()
    reader.join(timeout=5)
    assert failures == []
    assert len(store.read(symbols=["X"])) == 15


def test_lake_writer_rejects_conflicting_observation(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    assert writer.upsert(_frame(close=100.0)) == 1
    with pytest.raises(ConflictingObservationError):
        writer.upsert(_frame(close=200.0))
    stored = writer.store.read(symbols=["X"])
    assert float(stored.iloc[0]["close"]) == 100.0


def test_lake_writer_passes_conflict_reject_explicitly(tmp_path) -> None:
    seen: dict[str, object] = {}

    class _RecordingStore:
        def upsert(self, df, *, conflict=None):
            seen["conflict"] = conflict
            return len(df)

    writer = LakeWriter(root=tmp_path, store=_RecordingStore())
    assert writer.upsert(_frame()) == 1
    assert seen["conflict"] == CONFLICT_REJECT


def test_lake_writer_fails_loudly_when_store_lacks_conflict_policy(tmp_path) -> None:
    called: list[bool] = []

    class _LegacyStore:
        def upsert(self, df):  # no conflict parameter — the old silent-REPLACE shape
            called.append(True)
            return len(df)

    writer = LakeWriter(root=tmp_path, store=_LegacyStore())
    with pytest.raises(TypeError, match="conflict"):
        writer.upsert(_frame())
    assert called == [], "a store without the policy must be refused, never called"


class _Provider:
    name = "fake"

    def __init__(self, snaps):
        self._snaps = snaps

    def fetch(self, ids):
        return list(self._snaps)


def _snap(symbol: str = "RELIANCE") -> FundamentalsSnapshot:
    return FundamentalsSnapshot(
        InstrumentId.equity("NSE", symbol), date(2026, 11, 1), "fake",
        float_shares=100, shares_outstanding=200, face_value=Decimal("10"),
        sector="Energy", industry="Oil", isin="INE000000001",
    )


def test_lake_writer_sync_fundamentals(tmp_path) -> None:
    iid = InstrumentId.equity("NSE", "RELIANCE")
    store = FundamentalsStore(tmp_path / "fund")
    writer = LakeWriter(root=tmp_path, fundamentals_store=store)
    assert writer.sync_fundamentals([iid], providers=[_Provider([_snap()])]) == 1
    assert store.read(iid).float_shares == 100


def test_lake_writer_sync_fundamentals_dry_run_writes_nothing(tmp_path) -> None:
    iid = InstrumentId.equity("NSE", "RELIANCE")
    store = FundamentalsStore(tmp_path / "fund")
    writer = LakeWriter(root=tmp_path, fundamentals_store=store)
    assert writer.sync_fundamentals(
        [iid], providers=[_Provider([_snap()])], dry_run=True
    ) == 0
    assert store.read(iid) is None


def test_lake_writer_sync_universe_dry_run_is_pure(tmp_path) -> None:
    lake = tmp_path / "lake"
    for sym in ("KEEPME", "GONE"):
        (lake / "ohlcv" / f"symbol={sym}").mkdir(parents=True)
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    (csv_dir / "u_list.csv").write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "A,x,KEEPME,EQ,INE000000001\n"
    )

    class _Registry:
        def provider_key(self, iid):
            return None

    class _Broker:
        registry = _Registry()

    writer = LakeWriter(root=lake, broker=_Broker())
    delta = writer.sync_universe("u", csv_dir=csv_dir, dry_run=True)
    assert delta.removed == ["GONE"]
    assert (lake / "ohlcv" / "symbol=GONE").exists()
    assert not (lake / ".universe_metadata.json").exists()


def test_fetcher_chunk_cap_comes_from_broker_limits() -> None:
    """T9: auto-chunking uses the fallback broker's own max_intraday_days."""
    from types import SimpleNamespace

    from tradex_domain import (
        OHLC,
        Candle,
        Equity,
        HistoricalSeries,
        Price,
        Quantity,
        Timeframe,
    )

    inst = Equity.of("NSE", "X")
    calls: list[datetime] = []

    class _Broker:
        limits = SimpleNamespace(max_intraday_days=1, last_1m=None)
        rate_limiter = None

        def history(self, instrument, timeframe, start, end):
            calls.append(start)
            one = Price(value=Decimal("1"))
            candle = Candle(
                instrument=inst, timeframe=Timeframe.M1,
                ohlc=OHLC(open=one, high=one, low=one, close=one),
                volume=Quantity(value=Decimal("1")),
                timestamp=start,
            )
            return HistoricalSeries(
                instrument=inst, timeframe=Timeframe.M1, candles=[candle],
                start=start, end=end,
            )

    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher

    fetcher = ParallelHistoryFetcher({"upstox": _Broker()}, max_workers=1)
    start = datetime(2026, 8, 3, 9, 15)
    results, errors = fetcher.fetch([inst], Timeframe.M1, start, start + timedelta(days=3))
    assert errors == []
    assert str(inst.instrument_id) in results
    assert len(calls) == 3, f"1-day cap must chunk a 3-day range into 3 calls, got {len(calls)}"


def test_store_lake_root_for_ohlcv_suffixed_store(tmp_path) -> None:
    """I1: converge must lock the same root upsert locks (_ohlcv_root.parent),
    even when the store was constructed with an ohlcv-suffixed base_path."""
    from tradex_market_data.paths import store_lake_root

    plain = ParquetStorage(tmp_path / "lake")
    suffixed = ParquetStorage(tmp_path / "lake" / "ohlcv")
    assert store_lake_root(plain) == plain._ohlcv_root.parent
    assert store_lake_root(suffixed) == plain._ohlcv_root.parent
    assert store_lake_root(object()) is None


def test_clean_phantom_strips_post_market_and_dry_run_is_pure(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    stamps = pd.date_range("2026-08-03 09:15", "2026-08-03 16:00", freq="1min")
    frame = pd.DataFrame({
        "symbol": "X", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": stamps, "open": 100.0, "high": 100.0, "low": 100.0,
        "close": 100.0, "volume": 1000,
    })
    target = tmp_path / "ohlcv" / "symbol=X" / "year=2026" / "month=08" / "data.parquet"
    writer.rewrite_parquet(target, frame)

    dry = writer.clean_phantom(dry_run=True)
    assert dry.bars_after < dry.bars_before
    assert len(pd.read_parquet(target)) == dry.bars_before, "dry run must not rewrite"

    done = writer.clean_phantom()
    assert done.bars_after == done.bars_before - done.removed
    kept = pd.read_parquet(target)
    assert len(kept) == done.bars_after
    assert pd.to_datetime(kept["timestamp"]).max() <= pd.Timestamp("2026-08-03 15:30")


def test_rename_symbol_moves_and_relabels(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    writer.upsert(_frame(symbol="OLD"))
    report = writer.rename_symbol("OLD", "NEW")
    assert report.files_moved == 1
    assert report.rows_moved == 1
    assert not (tmp_path / "ohlcv" / "symbol=OLD").exists()
    stored = writer.store.read(symbols=["NEW"])
    assert list(stored["symbol"]) == ["NEW"]


def test_rename_symbol_refuses_existing_target_and_dry_run_is_pure(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    writer.upsert(_frame(symbol="OLD"))
    writer.upsert(_frame(symbol="TAKEN"))
    with pytest.raises(FileExistsError):
        writer.rename_symbol("OLD", "TAKEN")
    dry = writer.rename_symbol("OLD", "NEW", dry_run=True)
    assert dry.files_moved == 1
    assert (tmp_path / "ohlcv" / "symbol=OLD").exists(), "dry run must move nothing"
    assert not (tmp_path / "ohlcv" / "symbol=NEW").exists()


def test_rename_symbol_refuses_traversal_names(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    with pytest.raises(ValueError):
        writer.rename_symbol("../evil", "NEW")


def test_reconcile_dry_run_then_apply_requires_repair_authority(tmp_path, monkeypatch) -> None:
    """I3: the reconcile op carries explicit repair authority — apply without
    it is refused; with it, the day is rewritten via CONFLICT_REPLACE."""
    from tradex_market_data import reconcile as reconcile_mod

    writer = LakeWriter(root=tmp_path)
    store = writer.store
    day = "2026-02-04"
    stamps = pd.date_range(f"{day} 09:15", periods=375, freq="1min")
    lake = pd.DataFrame({
        "symbol": "X", "exchange": "NSE", "kind": "equity", "timeframe": "1m",
        "timestamp": stamps, "open": 200.0, "high": 200.0, "low": 200.0,
        "close": 200.0, "volume": 1000,
    })
    source = lake.copy()
    source["close"] = source["open"] = source["high"] = source["low"] = 100.0
    store.upsert(lake)
    monkeypatch.setattr(reconcile_mod, "fetch_source", lambda *a, **kw: source)

    dry = writer.reconcile(["X"], broker=object())
    assert dry.reports[0].days_rewritten == 0
    assert float(store.read(symbols=["X"]).iloc[0]["close"]) == 200.0

    with pytest.raises(PermissionError, match="repair_authority"):
        writer.reconcile(["X"], broker=object(), apply=True)

    applied = writer.reconcile(["X"], broker=object(), apply=True, repair_authority=True)
    assert applied.reports[0].days_rewritten == 1
    assert applied.reports[0].residual == 0
    assert float(store.read(symbols=["X"]).iloc[0]["close"]) == 100.0


def test_stats_op_measures_the_lake(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    writer.upsert(_frame(minutes=5))
    report = writer.stats()
    assert report["rows"] == 5
    assert report["symbols"] == 1
    assert report["empty"] is False


def test_rate_gate_timeout_is_a_failed_symbol_not_a_silent_pass() -> None:
    """T4: when the rate gate times out, history() is never called and the
    symbol lands in fetch errors as rate_limit_gate_timeout."""
    from tradex_domain import Equity, Timeframe
    from tradex_market_data.parallel_fetcher import ParallelHistoryFetcher

    calls: list[str] = []

    class _Broker:
        def history(self, instrument, timeframe, start, end):  # pragma: no cover
            calls.append(str(instrument))
            raise AssertionError("history must not be called after a gate timeout")

    class _DeadLimiter:
        def acquire(self, bucket, timeout=None):
            return False

    fetcher = ParallelHistoryFetcher(
        {"dhan": _Broker()}, max_workers=1, rate_limiter=_DeadLimiter()  # type: ignore[arg-type]
    )
    inst = Equity.of("NSE", "X")
    start = datetime(2026, 8, 3, 9, 15)
    results, errors = fetcher.fetch([inst], Timeframe.M1, start, start + timedelta(days=1))
    assert results == {}
    assert calls == []
    assert any("rate_limit_gate_timeout" in e for e in errors), errors


def test_lake_writer_rewrite_parquet_goes_through_writer(tmp_path) -> None:
    writer = LakeWriter(root=tmp_path)
    target = tmp_path / "part" / "data.parquet"
    target.parent.mkdir()
    writer.rewrite_parquet(target, _frame())
    out = pd.read_parquet(target)
    assert len(out) == 1
    assert not list(target.parent.glob(".tmp-*"))


def test_backfill_does_not_hold_the_lake_lock_while_it_fetches(tmp_path, monkeypatch) -> None:
    """A lock held across the fetches stalls the live per-minute flush."""
    import fcntl

    seen: list[bool] = []

    def _fake_backfill(*_args, **_kwargs):
        with open(tmp_path / ".lake.lock", "w") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append(True)
            except BlockingIOError:
                seen.append(False)

    monkeypatch.setattr("tradex_market_data.backfill.run_backfill", _fake_backfill)
    LakeWriter(root=tmp_path).backfill(
        brokers={}, instruments=[], start=datetime(2026, 8, 3), end=datetime(2026, 8, 4)
    )
    assert seen == [True]

