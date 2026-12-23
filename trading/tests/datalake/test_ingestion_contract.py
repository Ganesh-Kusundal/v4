"""T03 — the ingestion contract: duplicates, conflicts, and validation.

Evidence rules for this file (they are not negotiable):

* The **replay / idempotency** branch is exercised with the *recorded* ITC
  partition — ``trading/tests/fixtures/recorded/ohlcv_ITC_2026_12_1m.parquet``,
  a byte-for-byte copy of the real Dhan-sourced datalake partition
  ``data/ohlcv/symbol=ITC/year=2026/month=12/data.parquet`` (sha256
  ``e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3``).
  No market value in this file is invented, interpolated or filled.
* Every **validation** branch is exercised with a *hand-written validation
  case*: a minimal frame written on purpose to make the rule fire. Those
  rows are not market data and are not presented as such — they are the
  trigger for the rule, nothing more. The recorded lake contains no invalid
  payload, so the "a recorded invalid payload never reaches the qualified
  store" qualification stays BLOCKED (no such evidence exists in this
  repository; see the T02 manifest).
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pandas as pd
import pytest
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    CONFLICT_REPLACE,
    REASON_CONFLICT,
    REASON_NON_FINITE,
    REASON_OHLC_INVARIANT,
    REASON_UNORDERED,
    REASON_VOLUME_INVALID,
    REASON_VOLUME_MISSING,
    ConflictingObservationError,
    ParquetStorage,
)
from tradex_observability.metrics import MetricsRegistry

#: The counter that carries the conflict count to the operator.
CONFLICT_METRIC = "datalake_ingest_conflict_total"

#: The recorded fixture and the sha256 the T02 manifest recorded for it.
RECORDED = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "recorded"
    / "ohlcv_ITC_2026_12_1m.parquet"
)
RECORDED_SHA256 = "e3c43fddb37dc36d47eb1d7d3f7dfa339d7626763987bdd5ef8640fe571eeec3"
RECORDED_ROWS = 2449


def _recorded_frame() -> pd.DataFrame:
    """The recorded ITC partition, unmodified."""
    return pd.read_parquet(RECORDED)


def _row(
    timestamp: str,
    *,
    symbol: str = "RELIANCE",
    open: float = 100.0,
    high: float = 101.0,
    low: float = 99.0,
    close: float = 100.0,
    volume=1000,
) -> dict:
    """A hand-written validation case: one row, minimal, to trip one rule."""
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


def _values(frame: pd.DataFrame) -> pd.DataFrame:
    """The value columns of a frame, sorted, for content comparison."""
    columns = ["symbol", "timeframe", "timestamp", "open", "high", "low", "close", "volume"]
    out = frame[columns].copy()
    out["timestamp"] = pd.to_datetime(out["timestamp"])
    return out.sort_values(["symbol", "timestamp"]).reset_index(drop=True)


def _quarantined(base: Path, reason: str) -> list[Path]:
    directory = base / "ingest_quarantine"
    if not directory.exists():
        return []
    return sorted(directory.glob(f"*{reason}*"))


# ------------------------------------------------------------------ recorded evidence


def test_the_recorded_fixture_is_byte_identical_to_the_manifest_hash():
    """The evidence this file relies on is the evidence T02 recorded."""
    digest = hashlib.sha256(RECORDED.read_bytes()).hexdigest()
    assert digest == RECORDED_SHA256
    assert len(_recorded_frame()) == RECORDED_ROWS


def test_a_replayed_recorded_batch_stores_the_same_rows_once(tmp_path):
    """A replayed recorded batch is idempotent: the same rows, stored once.

    This is the recorded-evidence branch of the card's acceptance: the batch
    that was captured from the real lake is written, written again, and the
    lake must hold one copy of every observation with the captured values.
    """
    store = ParquetStorage(tmp_path)
    frame = _recorded_frame()

    written = store.upsert(frame)
    assert written == RECORDED_ROWS
    first = _values(store.read(symbols=["ITC"]))
    assert len(first) == RECORDED_ROWS

    replayed = store.upsert(frame)  # the very same captured batch again
    assert replayed == 0, "a replayed batch must not write any row"
    second = _values(store.read(symbols=["ITC"]))

    assert len(second) == RECORDED_ROWS
    assert first.equals(second), "a replayed batch must not change the stored rows"
    assert first.equals(_values(frame)), "the stored rows must be the captured ones"

    report = store.last_ingest_report
    assert report.rows_in == RECORDED_ROWS
    assert report.rows_written == 0
    assert report.duplicates == RECORDED_ROWS
    assert report.conflicts == 0
    assert report.rejected == 0


def test_a_recorded_batch_repeated_inside_one_batch_is_stored_once(tmp_path):
    """The same captured batch twice in one call must not double the rows."""
    store = ParquetStorage(tmp_path)
    frame = _recorded_frame()

    written = store.upsert(pd.concat([frame, frame], ignore_index=True))
    assert written == RECORDED_ROWS

    stored = store.read(symbols=["ITC"])
    assert len(stored) == RECORDED_ROWS
    assert _values(stored).equals(_values(frame))
    assert store.last_ingest_report.duplicates == RECORDED_ROWS


def test_a_recorded_batch_is_not_rewritten_in_the_historic_lake(tmp_path):
    """The replay writes to its own store; the recorded fixture is untouched."""
    before = hashlib.sha256(RECORDED.read_bytes()).hexdigest()
    store = ParquetStorage(tmp_path)
    frame = _recorded_frame()
    store.upsert(frame)
    store.upsert(frame)
    after = hashlib.sha256(RECORDED.read_bytes()).hexdigest()
    assert before == after == RECORDED_SHA256


# ------------------------------------------------------- conflicts (hand-written cases)


def test_a_conflicting_same_key_observation_is_refused_and_the_stored_one_stands(tmp_path):
    """Same key, different content: the write fails loudly, nothing is overwritten.

    Hand-written validation case — there is no recorded conflicting capture
    in this repository, so the *recorded* qualification of this branch stays
    BLOCKED. The rule itself is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    stored_row = _row("2026-07-01 09:15:00", close=100.0)
    other_row = _row("2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0,
                     close=250.0)

    store.upsert(pd.DataFrame([stored_row]))

    with pytest.raises(ConflictingObservationError) as excinfo:
        store.upsert(pd.DataFrame([other_row]), conflict=CONFLICT_REJECT)

    report = excinfo.value.report
    assert report.conflicts == 1
    assert report.conflict_symbols == ("RELIANCE",)
    assert report.reason_count(REASON_CONFLICT) == 1

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 100.0, "the stored observation must stand"

    files = _quarantined(tmp_path, REASON_CONFLICT)
    assert len(files) == 1, "the refused observation must be quarantined, not dropped"
    refused = pd.read_parquet(files[0])
    assert refused["reject_reason"].tolist() == [REASON_CONFLICT]
    assert float(refused.iloc[0]["close"]) == 250.0, (
        "the quarantine keeps what the vendor sent, verbatim"
    )


def test_a_conflicting_same_key_observation_is_replaced_under_the_repair_policy(tmp_path):
    """The documented repair authority still replaces — and says so.

    ``CONFLICT_REPLACE`` is the historic storage contract and the documented
    authority of ``LakeWriter.reconcile`` ("``upsert`` replaces
    by ``(symbol, timeframe, timestamp)``, so re-fetching a day overwrites
    exactly the bars it covers"). The replacement is never silent: it is
    counted and reported.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)]))
    store.upsert(
        pd.DataFrame([_row("2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0,
                           close=250.0)]),
        conflict=CONFLICT_REPLACE,
    )

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 250.0
    assert store.last_ingest_report.conflicts == 1


def test_the_same_key_twice_with_different_content_in_one_batch_is_refused(tmp_path):
    """Two copies of one key that disagree: neither is stored."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", close=100.0),
        _row("2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0),
    ])

    with pytest.raises(ConflictingObservationError) as excinfo:
        store.upsert(frame, conflict=CONFLICT_REJECT)

    assert excinfo.value.report.conflicts == 2
    assert store.read(symbols=["RELIANCE"]).empty
    assert len(_quarantined(tmp_path, REASON_CONFLICT)) == 1


def test_the_conflict_counter_carries_the_number_of_conflicts_not_the_number_of_symbols(
    tmp_path,
):
    """One symbol with two conflicts must count 2, not 1.

    The counter is the operator's only view of how much of a batch was
    refused. Counting symbols would report a single bad symbol holding two
    contradictions as the same as two bad symbols holding one each, and a
    batch that contradicts itself on every bar would read as 1.
    """
    registry = MetricsRegistry()
    store = ParquetStorage(tmp_path, metrics=registry)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", close=100.0),
        _row("2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0),
    ])

    with pytest.raises(ConflictingObservationError):
        store.upsert(frame, conflict=CONFLICT_REJECT)

    assert registry.get(CONFLICT_METRIC, symbol="RELIANCE") == 2.0


def test_the_conflict_counter_sums_across_symbols(tmp_path):
    """Two symbols, one conflict each, is a total of 2."""
    registry = MetricsRegistry()
    store = ParquetStorage(tmp_path, metrics=registry)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", symbol="RELIANCE", close=100.0),
        _row("2026-07-01 09:15:00", symbol="RELIANCE", open=250.0, high=251.0,
             low=249.0, close=250.0),
        _row("2026-07-01 09:15:00", symbol="TCS", close=100.0),
        _row("2026-07-01 09:15:00", symbol="TCS", open=250.0, high=251.0,
             low=249.0, close=250.0),
    ])

    with pytest.raises(ConflictingObservationError):
        store.upsert(frame, conflict=CONFLICT_REJECT)

    assert registry.get(CONFLICT_METRIC, symbol="RELIANCE") == 2.0
    assert registry.get(CONFLICT_METRIC, symbol="TCS") == 2.0
    assert registry.get(CONFLICT_METRIC) == 4.0


def test_an_in_batch_conflict_is_logged_as_an_error(tmp_path, caplog):
    """Two copies of one key that disagree must reach the operator's log.

    The same-key disagreement inside one batch is refused under either
    policy, so under the repair policy both copies are dropped with only a
    counter and a quarantine file to say so. An operator reading the log has
    to be told, because the counter alone does not name the key.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", close=100.0),
        _row("2026-07-01 09:15:00", open=250.0, high=251.0, low=249.0, close=250.0),
    ])

    with caplog.at_level(logging.ERROR, logger="tradex_market_data.parquet_storage"):
        with pytest.raises(ConflictingObservationError):
            store.upsert(frame, conflict=CONFLICT_REJECT)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors, "an in-batch conflict must be logged as an error"
    assert any("RELIANCE" in r.getMessage() for r in errors), (
        f"the error must name the symbol: {[r.getMessage() for r in errors]}"
    )
    assert any("09:15" in r.getMessage() for r in errors), (
        f"the error must name the key: {[r.getMessage() for r in errors]}"
    )


# ------------------------------------------------------- validation (hand-written cases)


def test_a_missing_volume_is_refused_and_never_stored_as_zero(tmp_path):
    """A volume nobody reported must not become a 0.

    Hand-written validation case: the recorded lake holds no bar with an
    absent volume, so this branch has no recorded evidence (BLOCKED) — but
    the rule is what is proved here.
    """
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([_row("2026-07-01 09:15:00", volume=None)])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty, "an absent volume must not be stored"
    report = store.last_ingest_report
    assert report.rejected == 1
    assert report.reason_count(REASON_VOLUME_MISSING) == 1

    files = _quarantined(tmp_path, REASON_VOLUME_MISSING)
    assert len(files) == 1
    refused = pd.read_parquet(files[0])
    assert refused["reject_reason"].tolist() == [REASON_VOLUME_MISSING]
    assert pd.isna(refused.iloc[0]["volume"]), (
        "the quarantined row keeps the absent volume; it is not laundered into 0"
    )


def test_a_reported_zero_volume_is_real_data_and_is_kept(tmp_path):
    """A genuinely reported 0 is a real observation, not "unknown"."""
    store = ParquetStorage(tmp_path)

    written = store.upsert(pd.DataFrame([_row("2026-07-01 09:15:00", volume=0)]))

    assert written == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert int(stored.iloc[0]["volume"]) == 0
    assert store.last_ingest_report.rejected == 0
    assert store.last_ingest_report.reason_count(REASON_VOLUME_MISSING) == 0


def test_non_finite_prices_are_refused(tmp_path):
    """NaN and infinity are not prices."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", close=float("nan")),
        _row("2026-07-01 09:16:00", high=float("inf")),
    ])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty
    report = store.last_ingest_report
    assert report.rejected == 2
    assert report.reason_count(REASON_NON_FINITE) == 2
    assert len(_quarantined(tmp_path, REASON_NON_FINITE)) == 1


def test_a_broken_ohlc_relationship_is_refused(tmp_path):
    """high < close is not a bar."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([_row("2026-07-01 09:15:00", open=100.0, high=100.0,
                               low=99.0, close=101.0)])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty
    report = store.last_ingest_report
    assert report.reason_count(REASON_OHLC_INVARIANT) == 1
    assert len(_quarantined(tmp_path, REASON_OHLC_INVARIANT)) == 1


def test_an_invalid_volume_is_refused(tmp_path):
    """A negative or fractional volume is not a share count."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00", volume=-5),
        _row("2026-07-01 09:16:00", volume=10.5),
    ])

    written = store.upsert(frame)

    assert written == 0
    assert store.read(symbols=["RELIANCE"]).empty
    assert store.last_ingest_report.reason_count(REASON_VOLUME_INVALID) == 2


def test_out_of_order_timestamps_are_refused(tmp_path):
    """A batch whose timestamps go backwards is not a sequence of minutes."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:16:00"),
        _row("2026-07-01 09:15:00"),
    ])

    written = store.upsert(frame)

    assert written == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert pd.Timestamp(stored.iloc[0]["timestamp"]) == pd.Timestamp("2026-07-01 09:16:00")
    assert store.last_ingest_report.reason_count(REASON_UNORDERED) == 1


def test_a_refused_row_does_not_reach_the_qualified_store(tmp_path):
    """The whole point: an invalid row is quarantined, not stored."""
    store = ParquetStorage(tmp_path)
    frame = pd.DataFrame([
        _row("2026-07-01 09:15:00"),
        _row("2026-07-01 09:16:00", close=float("nan")),
    ])

    store.upsert(frame)

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert pd.Timestamp(stored.iloc[0]["timestamp"]) == pd.Timestamp("2026-07-01 09:15:00")
    assert not pd.isna(stored.iloc[0]["close"])


def test_the_refused_row_quarantine_is_separate_from_the_corrupt_file_quarantine(tmp_path):
    """A refused row is not a corrupt file: the two quarantines stay apart.

    ``<base>/quarantine`` is what the AC-15 tests assert holds exactly the
    corrupt files moved out of the lake, so a refused row must not land
    there.
    """
    store = ParquetStorage(tmp_path)
    store.upsert(pd.DataFrame([_row("2026-07-01 09:15:00", close=float("nan"))]))

    assert (tmp_path / "ingest_quarantine").exists()
    corrupt = tmp_path / "quarantine"
    assert not corrupt.exists() or not list(corrupt.iterdir())


def test_an_unknown_conflict_policy_is_refused(tmp_path):
    """A policy nobody wrote down is not silently treated as replace."""
    store = ParquetStorage(tmp_path)
    with pytest.raises(ValueError):
        store.upsert(pd.DataFrame([_row("2026-07-01 09:15:00")]), conflict="whatever")


def test_provisional_row_is_promoted_by_authoritative_under_conflict_reject(tmp_path):
    store = ParquetStorage(tmp_path)
    sampled = pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)])
    sampled["provisional"] = True
    assert store.upsert(sampled, conflict=CONFLICT_REJECT) == 1

    authoritative = pd.DataFrame([_row("2026-07-01 09:15:00", high=106.0, close=105.0)])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 105.0
    assert not bool(stored.iloc[0].get("provisional", False))


def test_provisional_row_never_overwrites_authoritative_row(tmp_path):
    store = ParquetStorage(tmp_path)
    authoritative = pd.DataFrame([_row("2026-07-01 09:15:00", high=106.0, close=105.0)])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1

    sampled = pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)])
    sampled["provisional"] = True
    with pytest.raises(ConflictingObservationError):
        store.upsert(sampled, conflict=CONFLICT_REJECT)

    stored = store.read(symbols=["RELIANCE"])
    assert float(stored.iloc[0]["close"]) == 105.0


def test_authoritative_promotes_same_values_and_clears_provisional_flag(tmp_path):
    store = ParquetStorage(tmp_path)
    sampled = pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)])
    sampled["provisional"] = True
    store.upsert(sampled, conflict=CONFLICT_REJECT)

    authoritative = pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert not bool(stored.iloc[0].get("provisional", False))


# ------------------------------------------------- merge cost (hand-written cases)


def _month(store: ParquetStorage) -> pd.DataFrame:
    """One stored month: 3 sessions of 100 bars, the 09:17 bar provisional."""
    rows = [
        _row(str(stamp))
        for day in ("2026-07-01", "2026-07-02", "2026-07-03")
        for stamp in pd.date_range(f"{day} 09:15:00", periods=100, freq="min")
    ]
    month, _ = store._prepare_frame(pd.DataFrame(rows))
    month["provisional"] = month["timestamp"] == pd.Timestamp("2026-07-01 09:17:00")
    return month


_CASES = {
    "new": [_row("2026-07-06 09:15:00")],
    "duplicate": [_row("2026-07-01 09:15:00")],
    "conflict": [_row("2026-07-01 09:16:00", close=100.5)],
    "promotion": [_row("2026-07-01 09:17:00", close=100.5)],
}
_CASES["mixed"] = [row for rows in list(_CASES.values()) for row in rows]


@pytest.mark.parametrize("policy", [CONFLICT_REPLACE, CONFLICT_REJECT])
@pytest.mark.parametrize("case", list(_CASES))
def test_merge_outcome_is_the_same_beside_a_full_month(tmp_path, policy, case):
    store = ParquetStorage(tmp_path)
    month = _month(store)
    incoming, _ = store._prepare_frame(pd.DataFrame(_CASES[case]))
    colliding = month["timestamp"].isin(incoming["timestamp"])

    def merge(existing):
        return store._merge_partition(existing, incoming, conflict=policy, symbol="RELIANCE")

    small, big = merge(month[colliding]), merge(month)

    assert (big.written, big.duplicates, big.conflicts) == (
        small.written,
        small.duplicates,
        small.conflicts,
    )
    assert big.to_write.equals(small.to_write)
    assert big.refused.equals(small.refused)
    new_rows = 1 if case in ("new", "mixed") else 0
    assert len(big.merged) == len(month) + new_rows

    def content(frame):
        columns = [*_values(frame).columns, "provisional"]
        out = frame.sort_values("timestamp")[columns].reset_index(drop=True)
        out["provisional"] = out["provisional"].eq(True)
        return out

    expected = pd.concat([month[~colliding], small.merged], ignore_index=True)
    pd.testing.assert_frame_equal(content(big.merged), content(expected))


@pytest.mark.parametrize("stamp", ["2026-07-06 09:15:00", "2026-07-01 09:17:00"])
def test_one_bar_does_not_inspect_the_whole_month(tmp_path, monkeypatch, stamp):
    store = ParquetStorage(tmp_path)
    month = _month(store)
    incoming, _ = store._prepare_frame(pd.DataFrame([_row(stamp, close=100.5)]))
    inspected: list[int] = []
    real = ParquetStorage._signatures

    def counting(df):
        inspected.append(len(df))
        return real(df)

    monkeypatch.setattr(ParquetStorage, "_signatures", staticmethod(counting))
    outcome = store._merge_partition(
        month, incoming, conflict=CONFLICT_REPLACE, symbol="RELIANCE"
    )

    assert outcome.written == 1
    assert sum(inspected) <= 2


@pytest.mark.parametrize("stored_unit", ["s", "ms", "us", "ns"])
@pytest.mark.parametrize("incoming_unit", ["s", "ms", "us", "ns", "text"])
def test_merge_finds_the_stored_row_whatever_the_timestamp_dtype(
    tmp_path, stored_unit, incoming_unit
):
    store = ParquetStorage(tmp_path)
    month = _month(store)
    month["timestamp"] = month["timestamp"].astype(f"datetime64[{stored_unit}]")
    incoming = pd.DataFrame([_row("2026-07-01 09:15:00")])
    if incoming_unit != "text":
        incoming["timestamp"] = pd.to_datetime(incoming["timestamp"]).astype(
            f"datetime64[{incoming_unit}]"
        )

    outcome = store._merge_partition(
        month, incoming, conflict=CONFLICT_REPLACE, symbol="RELIANCE"
    )

    assert (outcome.written, outcome.duplicates) == (0, 1)
