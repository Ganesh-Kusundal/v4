"""Tests for the standalone small-parquet ``FundamentalsStore``."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore


def _iid(symbol: str = "RELIANCE") -> InstrumentId:
    return InstrumentId.equity("NSE", symbol)


def _snap(symbol="RELIANCE", as_of=date(2026, 11, 1), **kw) -> FundamentalsSnapshot:
    defaults = dict(
        float_shares=6_637_879_195,
        shares_outstanding=6_770_988_900,
        face_value=Decimal("10.00"),
        sector="Energy",
        isin="INE002A01018",
    )
    defaults.update(kw)
    return FundamentalsSnapshot(_iid(symbol), as_of, "nse", **defaults)


def test_round_trip_single(tmp_path):
    store = FundamentalsStore(tmp_path)
    assert store.upsert([_snap()]) == 1
    got = store.read(_iid())
    assert got is not None
    assert got.float_shares == 6_637_879_195
    assert got.face_value == Decimal("10.00")
    assert got.source == "nse"


def test_latest_as_of_wins_on_reupsert(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap(as_of=date(2026, 1, 1), float_shares=111)])
    store.upsert([_snap(as_of=date(2026, 6, 1), float_shares=222)])
    assert store.read(_iid()).float_shares == 222


def test_older_as_of_does_not_overwrite(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap(as_of=date(2026, 6, 1), float_shares=222)])
    store.upsert([_snap(as_of=date(2026, 1, 1), float_shares=111)])
    assert store.read(_iid()).float_shares == 222


def test_read_many_and_missing(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap("RELIANCE"), _snap("TCS")])
    out = store.read_many([_iid("RELIANCE"), _iid("TCS"), _iid("HDFCBANK")])
    assert set(out) == {"NSE:RELIANCE", "NSE:TCS"}


def test_accepts_string_id(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    assert store.read("NSE:RELIANCE") is not None


def test_is_fresh(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap(as_of=date(2026, 11, 20))])
    assert store.is_fresh(_iid(), max_age_days=7, today=date(2026, 11, 26)) is True
    assert store.is_fresh(_iid(), max_age_days=3, today=date(2026, 11, 26)) is False
    assert store.is_fresh(_iid("NOPE"), max_age_days=99, today=date(2026, 11, 26)) is False


def test_empty_upsert_writes_nothing(tmp_path):
    store = FundamentalsStore(tmp_path)
    assert store.upsert([]) == 0
    assert store.read(_iid()) is None


def test_as_of_round_trips_as_plain_date(tmp_path):
    """The latest-wins sort depends on ``effective_as_of`` coming back a ``date``.

    A pandas ``Timestamp`` (a ``datetime`` subclass) would be rejected by the
    snapshot contract, so this is the round-trip the store has to get right.
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    got = store.read(_iid())
    assert isinstance(got.as_of, date)
    assert not isinstance(got.as_of, datetime)
    assert got.as_of == date(2026, 11, 1)


def test_same_as_of_reupsert_replaces(tmp_path):
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap(as_of=date(2026, 6, 1), float_shares=222)])
    store.upsert([_snap(as_of=date(2026, 6, 1), float_shares=333)])
    assert store.read(_iid()).float_shares == 333


def test_sparse_and_dense_rows_keep_exact_counts(tmp_path):
    """A null column must not cost precision to the rows that do have a value."""
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap("RELIANCE"), _snap("TCS", float_shares=None, shares_outstanding=None)])
    assert store.read(_iid("RELIANCE")).float_shares == 6_637_879_195
    tcs = store.read(_iid("TCS"))
    assert tcs.float_shares is None and tcs.shares_outstanding is None
    assert tcs.source == "nse"


def test_default_base_dir_is_fundamentals_under_datalake_root(tmp_path, monkeypatch):
    """No-arg construction lands on ``<datalake_root()>/fundamentals``, not cwd."""
    import tradex_market_data.paths as paths

    monkeypatch.setattr(paths, "datalake_root", lambda: str(tmp_path / "lake"))
    FundamentalsStore()
    assert (tmp_path / "lake" / "fundamentals").is_dir()


def test_blank_source_reads_back_non_null(tmp_path):
    """``source`` is part of the snapshot contract even for a hand-written row."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    path = tmp_path / "fundamentals.parquet"
    frame = pq.read_table(str(path)).to_pandas()
    frame["source"] = ""
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), str(path))
    assert store.read(_iid()).source == "store"
