"""Tests for ParquetStorage — Hive-partitioned Parquet store.

Two groups live here:

* the store's basic behaviour (read/write, pruning, session guard), and
* the **ingestion contract** (T03, finding F17) proved at the storage level:
  duplicates collapse, a conflicting observation is refused or announced,
  and a row that fails validation is quarantined instead of being stored.

Evidence policy for the ingestion-contract group below: every case in it is
a *hand-written validation case* — a minimal frame written on purpose to
trip one rule. None of those rows is market data and none is presented as
such. This checkout holds no capture of a vendor revision and no capture of
an invalid payload, so the *recorded* qualification of those branches is
BLOCKED; what is proved here is the rule itself.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, time

import pandas as pd
import pytest
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    CONFLICT_REPLACE,
    REASON_CONFLICT,
    REASON_NON_FINITE,
    REASON_OHLC_INVARIANT,
    REASON_UNORDERED,
    REASON_VOLUME_MISSING,
    ConflictingObservationError,
    ParquetStorage,
)


def _frame(rows: list[dict]) -> pd.DataFrame:
    defaults = dict(symbol="RELIANCE", exchange="NSE", kind="equity",
                    timeframe="1m", volume=1000)
    for r in rows:
        for k, v in defaults.items():
            r.setdefault(k, v)
    return pd.DataFrame(rows)


class TestParquetStorage:
    def test_upsert_and_read(self, tmp_path):
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-07-01 09:16:00", open=100, high=102, low=99, close=101),
        ])
        written = store.upsert(df)
        assert written == 2

        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 2

    def test_upsert_is_idempotent(self, tmp_path):
        """Re-upserting same data replaces overlapping rows, not duplicates."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
        ])
        store.upsert(df)
        store.upsert(df)  # same data again
        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 1  # not 2

    def test_upsert_replaces_overlapping(self, tmp_path):
        """New data for same timestamp replaces old values."""
        store = ParquetStorage(tmp_path)
        df1 = _frame([dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100)])
        df2 = _frame([dict(timestamp="2026-07-01 09:15:00",
                           open=200, high=201, low=199, close=200)])
        store.upsert(df1)
        store.upsert(df2)
        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 1
        assert float(result.iloc[0]["open"]) == 200.0

    def test_read_with_date_filter(self, tmp_path):
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-08-03 09:15:00", open=200, high=201, low=199, close=200),
        ])
        store.upsert(df)
        result = store.read(symbols=["RELIANCE"],
                           start=datetime(2026, 7, 15), end=datetime(2026, 8, 15))
        assert len(result) == 1

    def test_symbols_list(self, tmp_path):
        store = ParquetStorage(tmp_path)
        df = _frame([dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100)])
        store.upsert(df)
        assert "RELIANCE" in store.symbols()

    def test_empty_upsert_returns_zero(self, tmp_path):
        store = ParquetStorage(tmp_path)
        assert store.upsert(pd.DataFrame()) == 0

    def test_upsert_drops_phantom_session_rows(self, tmp_path):
        """Write path strips non-NSE-session bars: weekend + pre/post market.

        Regression for the 2026-02-01 phantom Sunday session (~187k rows)
        the old path stored because read-time strip was time-of-day only.
        """
        store = ParquetStorage(tmp_path)
        df = _frame([
            # Sunday full session — must be dropped
            dict(timestamp="2026-02-01 09:15:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-02-01 15:29:00", open=100, high=101, low=99, close=100),
            # pre-market / post-market — dropped
            dict(timestamp="2026-07-10 03:45:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-07-10 16:00:00", open=100, high=101, low=99, close=100),
            # a genuine weekday-session bar — kept
            dict(timestamp="2026-07-10 10:00:00", open=100, high=101, low=99, close=100),
        ])
        written = store.upsert(df)
        assert written == 1  # only the real session bar

        result = store.read(symbols=["RELIANCE"], strip_post_market=False)
        assert len(result) == 1
        assert result.iloc[0]["timestamp"].hour == 10

    def test_read_strips_weekend_and_offsession(self, tmp_path):
        """read(strip_post_market=True) excludes weekends + pre/post-market."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-02-01 10:00:00", open=100, high=101, low=99, close=100),  # Sun
            dict(timestamp="2026-02-03 10:00:00", open=100, high=101, low=99, close=100),  # Tue
            dict(timestamp="2026-02-03 08:00:00", open=100, high=101, low=99, close=100),  # pre
        ])
        store.upsert(df)  # write guard already drops all but the Tue bar
        # Write raw phantom rows around the guard to exercise read-stripping:
        p = tmp_path / "ohlcv" / "symbol=RELIANCE" / "year=2026" / "month=02" / "data.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = _frame([
            dict(timestamp="2026-02-01 10:00:00", open=1, high=2, low=0.5, close=1.5),  # Sun
        ])
        raw["timestamp"] = pd.to_datetime(raw["timestamp"])
        store._write_parquet(raw, p)
        all_rows = store.read(symbols=["RELIANCE"], strip_post_market=False)
        stripped = store.read(symbols=["RELIANCE"], strip_post_market=True)
        assert all_rows["timestamp"].dt.dayofweek.eq(6).any()   # Sunday present raw
        assert len(stripped) > 0
        assert not stripped["timestamp"].dt.dayofweek.eq(6).any()  # stripped on read
        assert stripped["timestamp"].dt.time.between(
            time(9, 15), time(15, 30)).all()

    def test_read_empty_store(self, tmp_path):
        store = ParquetStorage(tmp_path)
        result = store.read(symbols=["NONEXISTENT"])
        assert result.empty

    def test_clear(self, tmp_path):
        store = ParquetStorage(tmp_path)
        df = _frame([dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100)])
        store.upsert(df)
        store.clear()
        assert store.read(symbols=["RELIANCE"]).empty

    def test_multiple_symbols(self, tmp_path):
        store = ParquetStorage(tmp_path)
        df1 = _frame([dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100)])
        df2 = _frame([dict(timestamp="2026-07-01 09:15:00",
                           open=200, high=201, low=199, close=200)])
        df2["symbol"] = "TCS"
        store.upsert(pd.concat([df1, df2], ignore_index=True))
        syms = store.symbols()
        assert "RELIANCE" in syms
        assert "TCS" in syms

    def test_partition_pruning(self, tmp_path):
        """Read only scans the months that overlap the date range."""
        store = ParquetStorage(tmp_path)
        # Data spanning 3 months
        rows = []
        for month in [6, 7, 8]:
            rows.append(dict(timestamp=f"2026-{month:02d}-15 09:15:00",
                            open=100, high=101, low=99, close=100))
        store.upsert(_frame(rows))
        # Read only July
        result = store.read(symbols=["RELIANCE"],
                           start=datetime(2026, 7, 1), end=datetime(2026, 7, 31))
        assert len(result) == 1

    def test_read_strips_post_market_bars_by_default(self, tmp_path):
        """Bars outside 09:15-15:30 IST are excluded from read() by default."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-07-01 17:00:00", open=100, high=101, low=99, close=100),
        ])
        store.upsert(df)
        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 1
        assert result["timestamp"].dt.time.max() <= time(15, 30)

    def test_read_keeps_post_market_bars_when_disabled(self, tmp_path):
        """strip_post_market=False returns the raw stored bars.

        Uses ``_write_parquet`` to place phantom bars directly (the write
        guard now strips them on upsert), isolating read-flag behavior.
        """
        store = ParquetStorage(tmp_path)
        p = tmp_path / "ohlcv" / "symbol=RELIANCE" / "year=2026" / "month=07" / "data.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)
        raw = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-07-01 17:00:00", open=100, high=101, low=99, close=100),
        ])
        raw["timestamp"] = pd.to_datetime(raw["timestamp"])
        store._write_parquet(raw, p)
        result = store.read(symbols=["RELIANCE"], strip_post_market=False)
        assert len(result) == 2

    def test_upsert_is_idempotent_with_content_check(self, tmp_path):
        """Re-upserting same data produces identical content, not just same count."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-07-01 09:15:00", open=100, high=101, low=99, close=100),
        ])
        store.upsert(df)
        first_read = store.read(symbols=["RELIANCE"])
        store.upsert(df)  # same data again
        second_read = store.read(symbols=["RELIANCE"])
        assert first_read.equals(second_read), "re-upsert must produce identical content"

    def test_concurrent_upserts_same_partition(self, tmp_path):
        """Two threads upserting different data to the same partition must not lose data."""
        store = ParquetStorage(tmp_path)
        df1 = _frame([dict(timestamp="2026-07-01 09:15:00",
                           open=100, high=101, low=99, close=100)])
        df2 = _frame([dict(timestamp="2026-07-01 09:16:00",
                           open=200, high=201, low=199, close=200)])

        errors: list[Exception] = []

        def upsert1():
            try:
                store.upsert(df1)
            except Exception as e:
                errors.append(e)

        def upsert2():
            try:
                store.upsert(df2)
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=upsert1)
        t2 = threading.Thread(target=upsert2)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert not errors, f"concurrent upserts raised: {errors}"
        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 2, "both rows must be present after concurrent upserts"

    def test_write_parquet_same_dedup_as_upsert(self, tmp_path):
        """_write_parquet must use the same dedup semantics as upsert (new replaces old)."""
        store = ParquetStorage(tmp_path)
        p = tmp_path / "ohlcv" / "symbol=RELIANCE" / "year=2026" / "month=07" / "data.parquet"
        p.parent.mkdir(parents=True, exist_ok=True)

        # Write initial data via _write_parquet
        df_old = _frame([dict(timestamp="2026-07-01 09:15:00",
                              open=100, high=101, low=99, close=100)])
        df_old["timestamp"] = pd.to_datetime(df_old["timestamp"])
        store._write_parquet(df_old, p)

        # Overwrite with new data via _write_parquet — new must replace old
        df_new = _frame([dict(timestamp="2026-07-01 09:15:00",
                              open=999, high=1000, low=998, close=999)])
        df_new["timestamp"] = pd.to_datetime(df_new["timestamp"])
        store._write_parquet(df_new, p)

        result = store.read(symbols=["RELIANCE"], strip_post_market=False)
        assert len(result) == 1
        assert float(result.iloc[0]["open"]) == 999.0, "new data must replace old"

    def test_upsert_converts_tzaware_utc_to_naive_ist(self, tmp_path):
        """04:00Z is 09:30 IST: convert on write, never strip the tz and keep 04:00."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp=datetime(2026, 1, 5, 4, 0, tzinfo=UTC),
                 open=100, high=101, low=99, close=100),
        ])
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        assert store.upsert(df) == 1

        result = store.read(symbols=["RELIANCE"])
        assert len(result) == 1
        stamp = result.iloc[0]["timestamp"]
        assert stamp.tzinfo is None
        assert stamp == pd.Timestamp("2026-01-05 09:30:00")

    def test_read_bounds_convert_tzaware_utc_to_ist(self, tmp_path):
        """Aware bounds are IST-converted: 04:00Z..04:30Z is the 09:30..10:00 IST window."""
        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-01-05 09:30:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-01-05 10:00:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-01-05 10:01:00", open=100, high=101, low=99, close=100),
        ])
        assert store.upsert(df) == 3

        result = store.read(
            symbols=["RELIANCE"],
            start=datetime(2026, 1, 5, 4, 0, tzinfo=UTC),   # 09:30 IST
            end=datetime(2026, 1, 5, 4, 30, tzinfo=UTC),    # 10:00 IST
        )
        assert [str(t) for t in result["timestamp"]] == [
            "2026-01-05 09:30:00",
            "2026-01-05 10:00:00",
        ]

    def test_bulk_provider_history_converts_tzaware_bounds(self, tmp_path):
        """BulkPrefetchMarketProvider.history converts aware bounds to IST, not strips."""
        from tradex_domain.enums import Timeframe
        from tradex_domain.instruments import Equity
        from tradex_market_data.market_provider import BulkPrefetchMarketProvider

        store = ParquetStorage(tmp_path)
        df = _frame([
            dict(timestamp="2026-01-05 09:30:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-01-05 10:00:00", open=100, high=101, low=99, close=100),
        ])
        assert store.upsert(df) == 2
        provider = BulkPrefetchMarketProvider(
            ["RELIANCE"],
            datetime(2026, 1, 5, 9, 0), datetime(2026, 1, 5, 11, 0),
            store=store,
        )
        series = provider.history(
            Equity.of("NSE", "RELIANCE"), Timeframe.M1,
            datetime(2026, 1, 5, 4, 0, tzinfo=UTC),   # 09:30 IST
            datetime(2026, 1, 5, 4, 30, tzinfo=UTC),  # 10:00 IST
        )
        assert [c.timestamp for c in series.candles] == [
            datetime(2026, 1, 5, 9, 30),
            datetime(2026, 1, 5, 10, 0),
        ]


# ---------------------------------------------------------------------------
# The ingestion contract at the storage level (T03, finding F17)
#
# Hand-written validation cases only. This checkout holds no capture of a
# vendor revision and no capture of an invalid payload, so the *recorded*
# qualification of the branches below is BLOCKED — what is proved here is the
# rule the write path must honour. Every case stays inside ``tmp_path``.
# ---------------------------------------------------------------------------


def _ingest_row(
    timestamp: str,
    *,
    symbol: str = "RELIANCE",
    open: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    volume=1000,
) -> dict:
    """A hand-written validation case: one minimal row, made to trip one rule."""
    return {
        "symbol": symbol,
        "exchange": "NSE",
        "kind": "equity",
        "timeframe": "1m",
        "timestamp": timestamp,
        "open": open,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _ingest_quarantine(base) -> list:
    """The files under ``<base>/ingest_quarantine`` (the refused-row quarantine)."""
    directory = base / "ingest_quarantine"
    if not directory.exists():
        return []
    return sorted(directory.iterdir())


def test_replaying_the_same_batch_stores_one_row_per_key_and_counts_duplicates(tmp_path):
    """The same batch written twice must leave one row per key, not two.

    The rule matters because the write path used to drop the stored rows and
    concatenate the incoming batch, so every replay grew the partition. The
    second write must report the rows as duplicates, not as new rows.

    Hand-written validation case: the replay branch has no recorded vendor
    revision in this checkout, so the *recorded* qualification of it is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _ingest_row("2026-07-01 09:15:00"),
        _ingest_row("2026-07-01 09:16:00"),
    ])

    assert store.upsert(frame) == 2
    assert store.upsert(frame) == 0, "a replayed batch must not write any row"

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 2, "one row per key, however often the batch is replayed"
    assert stored["timestamp"].is_unique

    report = store.last_ingest_report
    assert report.rows_in == 2
    assert report.rows_written == 0
    assert report.duplicates == 2, "the replayed rows are duplicates, not new rows"
    assert report.conflicts == 0


def test_a_conflicting_same_key_observation_is_refused_and_the_stored_one_survives(tmp_path):
    """Under the reject policy a same-key row that disagrees is refused.

    The stored observation must survive unchanged, the refusal must be loud
    (``ConflictingObservationError``), and the refused row must be kept under
    ``<base>/ingest_quarantine`` as evidence of what the vendor sent.

    Hand-written validation case: this checkout holds no capture of a vendor
    revision, so the *recorded* qualification of this branch is BLOCKED; the
    rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([_ingest_row("2026-07-01 09:15:00", close=100.0)]))
    revised = _ingest_row(
        "2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0,
    )

    with pytest.raises(ConflictingObservationError) as excinfo:
        store.upsert(pd.DataFrame([revised]), conflict=CONFLICT_REJECT)

    report = excinfo.value.report
    assert report.conflicts == 1
    assert report.reason_count(REASON_CONFLICT) == 1

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 100.0, "the stored observation must survive"

    files = _ingest_quarantine(tmp_path)
    assert len(files) == 1, "the refused observation must be quarantined, not dropped"
    assert REASON_CONFLICT in files[0].name, "the file name carries the reason"
    refused = pd.read_parquet(files[0])
    assert refused["reject_reason"].tolist() == [REASON_CONFLICT]
    assert float(refused.iloc[0]["close"]) == 250.0, (
        "the quarantine keeps what the vendor sent, verbatim"
    )


def test_a_reject_conflict_writes_no_partition_at_all(tmp_path):
    """CONFLICT_REJECT must raise before the first partition write.

    Regression: the merge used to write each partition inside the loop and
    raise only after the last one, so a conflict in a later month left
    earlier months persisted while the error claimed "stored rows
    unchanged". A batch spanning two partitions — a clean new row in July
    and a conflicting row in August — must store neither.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([_ingest_row("2026-08-03 09:15:00", close=100.0)]))

    batch = pd.DataFrame([
        _ingest_row("2026-07-01 09:15:00", close=100.0),
        _ingest_row(
            "2026-08-03 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0,
        ),
    ])
    with pytest.raises(ConflictingObservationError):
        store.upsert(batch, conflict=CONFLICT_REJECT)

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1, "only the pre-existing August row may remain"
    assert str(stored.iloc[0]["timestamp"]).startswith("2026-08-03")
    july_dir = tmp_path / "ohlcv" / "symbol=RELIANCE" / "year=2026" / "month=07"
    assert not july_dir.exists(), "the clean July partition must not be written"


def test_a_conflicting_same_key_observation_is_replaced_under_the_repair_policy(
    tmp_path, caplog
):
    """Under the repair policy the incoming row wins — and says so.

    ``CONFLICT_REPLACE`` is the documented repair authority of
    ``LakeWriter.reconcile``. A replacement under it must never
    be silent: it is counted as a conflict and announced on an ERROR record.

    Hand-written validation case: this checkout holds no capture of a vendor
    revision, so the *recorded* qualification of this branch is BLOCKED; the
    rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([_ingest_row("2026-07-01 09:15:00", close=100.0)]))
    revised = _ingest_row(
        "2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0,
    )

    with caplog.at_level(logging.ERROR):
        store.upsert(pd.DataFrame([revised]), conflict=CONFLICT_REPLACE)

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 250.0, "the repair authority replaces"

    report = store.last_ingest_report
    assert report.conflicts == 1, "a replacement is a counted conflict"
    assert report.reason_count(REASON_CONFLICT) == 1

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert any("replaced it" in r.getMessage() for r in errors), (
        "a replacement must be announced, never silent"
    )


def test_a_missing_volume_is_refused_and_is_never_stored_as_zero(tmp_path):
    """A volume nobody reported must not become a 0.

    The write path used to coerce an absent volume with ``fillna(0)``, so a
    bar the source said nothing about claimed a volume of zero — the same
    value a genuinely reported zero has. The row must be refused with the
    reason ``volume_missing`` and never reach the lake.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([_ingest_row("2026-07-01 09:15:00", volume=None)])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty, (
        "a row with no reported volume must not reach the lake"
    )
    report = store.last_ingest_report
    assert report.rejected == 1
    assert report.reason_count(REASON_VOLUME_MISSING) == 1


def test_a_reported_zero_volume_is_stored_as_zero(tmp_path):
    """A reported zero is a real observation, not an unknown.

    It matters that the two are not the same thing: refusing every zero
    would throw away real bars, and storing an absent volume as zero would
    invent one. A zero the source did report is kept and survives the read.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)

    written = store.upsert(pd.DataFrame([_ingest_row("2026-07-01 09:15:00", volume=0)]))

    assert written == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert int(stored.iloc[0]["volume"]) == 0
    report = store.last_ingest_report
    assert report.rejected == 0
    assert report.reason_count(REASON_VOLUME_MISSING) == 0


def test_a_non_finite_price_is_refused(tmp_path):
    """NaN and infinity are not prices.

    A price the source never sent must be refused with the reason
    ``non_finite_ohlcv`` rather than stored as a number the lake would then
    trade against.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([_ingest_row("2026-07-01 09:15:00", close=float("nan"))])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty
    report = store.last_ingest_report
    assert report.rejected == 1
    assert report.reason_count(REASON_NON_FINITE) == 1


def test_a_broken_ohlc_relationship_is_refused(tmp_path):
    """A bar whose high is below its low, or whose close is outside the band,
    is not a bar.

    Both shapes are refused with the reason ``ohlc_invariant``: a stored row
    whose close is above its high would corrupt every indicator computed
    from it.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _ingest_row("2026-07-01 09:15:00", open=100.0, high=99.0, low=101.0, close=100.0),
        _ingest_row("2026-07-01 09:16:00", open=100.0, high=101.0, low=99.0, close=102.0),
    ])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty
    report = store.last_ingest_report
    assert report.rejected == 2
    assert report.reason_count(REASON_OHLC_INVARIANT) == 2


def test_timestamps_that_go_backwards_inside_one_symbol_are_refused(tmp_path):
    """A batch whose clock runs backwards is not a sequence of minutes.

    The row that goes backwards is refused with the reason
    ``unordered_timestamp``; the row before it is kept.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _ingest_row("2026-07-01 09:16:00"),
        _ingest_row("2026-07-01 09:15:00"),
    ])

    written = store.upsert(frame)

    assert written == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert pd.Timestamp(stored.iloc[0]["timestamp"]) == pd.Timestamp("2026-07-01 09:16:00")
    report = store.last_ingest_report
    assert report.reason_count(REASON_UNORDERED) == 1


def test_an_unknown_conflict_policy_is_refused_and_names_the_value(tmp_path):
    """A policy nobody wrote down must not be treated as replace.

    Silently falling back to the repair policy would let a caller overwrite a
    stored observation while believing it was being refused, so the unknown
    value is named in the error.

    Hand-written validation case: this checkout holds no capture of a vendor
    revision, so the *recorded* qualification of this branch is BLOCKED; the
    rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)

    with pytest.raises(ValueError) as excinfo:
        store.upsert(
            pd.DataFrame([_ingest_row("2026-07-01 09:15:00")]), conflict="overwrite",
        )

    assert "overwrite" in str(excinfo.value), "the error must name the unknown value"


def test_the_ingest_report_as_dict_carries_the_counts_and_the_reasons(tmp_path):
    """The report must cross a process boundary intact.

    The sync service publishes these counts to operators, so ``as_dict``
    must carry the same numbers the report holds, and ``reason_count`` must
    agree with the reasons mapping it exposes.

    Hand-written validation case: this checkout holds no capture of an
    invalid payload, so the *recorded* qualification of this branch is
    BLOCKED; the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([
        _ingest_row("2026-07-01 09:15:00"),
        _ingest_row("2026-07-01 09:16:00", close=float("nan")),
    ]))

    report = store.last_ingest_report
    payload = report.as_dict()

    assert payload["rows_in"] == 2
    assert payload["rows_written"] == 1
    assert payload["rejected"] == 1
    assert payload["conflicts"] == 0
    assert payload["duplicates"] == 0
    assert payload["symbols"] == ["RELIANCE"]
    assert payload["reasons"] == {REASON_NON_FINITE: 1}
    assert report.reason_count(REASON_NON_FINITE) == payload["reasons"][REASON_NON_FINITE]


def test_rows_outside_the_nse_session_are_dropped_and_counted(tmp_path):
    """A bar outside the 09:15-15:30 weekday session is a known phantom.

    Vendors emit weekend and pre/post-market bars; those are dropped at the
    write chokepoint and counted, so a phantom session cannot quietly pad
    the lake, and they are not confused with a refused (invalid) row.

    Hand-written validation case: this checkout holds no capture of a vendor
    revision, so the *recorded* qualification of this branch is BLOCKED; the
    rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _ingest_row("2026-07-04 10:00:00"),  # Saturday
        _ingest_row("2026-07-01 16:30:00"),  # after the close
        _ingest_row("2026-07-01 10:00:00"),  # a real session bar
    ])

    written = store.upsert(frame)

    assert written == 1
    report = store.last_ingest_report
    assert report.dropped_non_session == 2, "the phantom bars are counted"
    assert report.rejected == 0, "a phantom bar is dropped, not refused"
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert pd.Timestamp(stored.iloc[0]["timestamp"]) == pd.Timestamp("2026-07-01 10:00:00")
