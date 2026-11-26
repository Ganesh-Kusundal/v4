"""Tests for the standalone small-parquet ``FundamentalsStore``."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore


class _FakeCounter:
    """Duck-types ``MetricsRegistry.counter(name) -> .inc(**labels)``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def inc(self, amount: float = 1, **labels: object) -> None:
        self.calls.append({"amount": amount, **labels})


class _FakeMetrics:
    def __init__(self) -> None:
        self.counters: dict[str, _FakeCounter] = {}

    def counter(self, name: str, help_text: str = "") -> _FakeCounter:
        return self.counters.setdefault(name, _FakeCounter())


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
    store.upsert([_snap("RELIANCE"), _snap("TCS", float_shares=1_019_251_435)])
    out = store.read_many([_iid("RELIANCE"), _iid("TCS"), _iid("HDFCBANK")])
    assert set(out) == {"NSE:RELIANCE", "NSE:TCS"}
    assert out["NSE:TCS"].float_shares == 1_019_251_435
    assert out["NSE:TCS"].instrument_id == _iid("TCS")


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

    root = tmp_path / "lake"
    monkeypatch.setattr(paths, "datalake_root", lambda: str(root))
    store = FundamentalsStore()
    assert (root / "fundamentals").is_dir()
    store.upsert([_snap()])
    assert (root / "fundamentals" / "fundamentals.parquet").is_file()
    assert not list(tmp_path.glob("fundamentals.parquet"))


def test_blank_source_reads_back_non_null(tmp_path):
    """``source`` is part of the snapshot contract even for a hand-written row."""
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    path = tmp_path / "fundamentals.parquet"
    frame = pq.read_table(str(path)).to_pandas()
    frame["source"] = ""
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), str(path))
    assert store.read(_iid()).source == "store"


def test_declared_arrow_types_are_batch_shape_independent(tmp_path):
    """Nulls in one batch must not change the on-disk types another batch sees.

    Without an explicit schema, ``pa.Table.from_pandas`` infers per batch, so
    ``float_shares`` lands as ``double`` whenever a row is null and ``int64``
    when none is — two writes of the same logical store produce two files.
    """
    dense = tmp_path / "dense"
    sparse = tmp_path / "sparse"
    FundamentalsStore(dense).upsert([_snap("RELIANCE"), _snap("TCS")])
    FundamentalsStore(sparse).upsert(
        [_snap("RELIANCE"), _snap("TCS", float_shares=None, shares_outstanding=None)]
    )
    expected = {
        "instrument_id": pa.string(),
        "effective_as_of": pa.date32(),
        "source": pa.string(),
        "float_shares": pa.int64(),
        "shares_outstanding": pa.int64(),
        "face_value": pa.string(),
        "sector": pa.string(),
        "industry": pa.string(),
        "isin": pa.string(),
    }
    for directory in (dense, sparse):
        schema = pq.ParquetFile(str(directory / "fundamentals.parquet")).schema_arrow
        assert [field.name for field in schema] == list(expected)
        for name, arrow_type in expected.items():
            field = schema.field(name)
            assert field.type == arrow_type, (directory, name, field.type)
            assert field.nullable, (directory, name)


def test_unparseable_id_reads_as_miss(tmp_path):
    """A bare symbol is not a canonical id: read as absent, never raise."""
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    assert store.read("RELIANCE") is None
    assert store.read("not an id") is None
    assert set(store.read_many(["RELIANCE", "NSE:TCS"])) == set()
    assert set(store.read_many(["RELIANCE", _iid()])) == {"NSE:RELIANCE"}
    assert store.is_fresh("RELIANCE", max_age_days=99, today=date(2026, 11, 26)) is False


def test_null_effective_as_of_row_reads_as_miss(tmp_path):
    """A hand-patched row with no date must not raise out of ``read``."""
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap("RELIANCE")])
    path = tmp_path / "fundamentals.parquet"
    frame = pq.read_table(str(path)).to_pandas()
    frame.loc[len(frame)] = {
        "instrument_id": "NSE:TCS",
        "effective_as_of": None,
        "source": "nse",
        "float_shares": 1,
        "shares_outstanding": 1,
        "face_value": "10.00",
        "sector": "IT",
        "industry": "IT Services",
        "isin": "INE000A01010",
    }
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), str(path))
    assert store.read(_iid("TCS")) is None
    assert store.read(_iid("RELIANCE")).float_shares == 6_637_879_195
    assert set(store.read_many([_iid("TCS"), _iid("RELIANCE")])) == {"NSE:RELIANCE"}
    # the dated row survives, and the next upsert drops the undated one
    assert store.upsert([_snap("TCS", as_of=date(2026, 5, 1))]) == 1
    assert store.read(_iid("TCS")).as_of == date(2026, 5, 1)
    assert pq.read_table(str(path)).to_pandas()["effective_as_of"].notna().all()


def test_corrupt_parquet_quarantines_and_rebuilds(tmp_path):
    """IMPORTANT: a truncated file reads as empty and the store self-heals.

    ``upsert`` reads before it writes, so an unguarded read would make one bad
    file permanent — every ``read`` and every rebuild raises ``ArrowInvalid``.
    """
    metrics = _FakeMetrics()
    store = FundamentalsStore(tmp_path, metrics=metrics)
    path = tmp_path / "fundamentals.parquet"
    path.write_bytes(b"PAR1\x00\x00\x00 truncated")

    assert store.read(_iid()) is None
    assert store.read_many([_iid()]) == {}
    assert store.is_fresh(_iid(), max_age_days=99, today=date(2026, 11, 26)) is False

    assert store.upsert([_snap()]) == 1
    assert store.read(_iid()).float_shares == 6_637_879_195

    quarantined = sorted((tmp_path / "quarantine").iterdir())
    assert len(quarantined) == 1
    assert quarantined[0].name.endswith("-fundamentals.parquet")
    assert quarantined[0].read_bytes() == b"PAR1\x00\x00\x00 truncated"
    assert metrics.counters["fundamentals_quarantine_total"].calls
    assert store.upsert([_snap("TCS")]) == 1
    assert set(store.read_many([_iid(), _iid("TCS")])) == {"NSE:RELIANCE", "NSE:TCS"}


def test_default_root_is_fundamentals_dir_under_the_datalake(tmp_path, monkeypatch):
    """``root`` is the store's own layout, and a default store round-trips there.

    Pinned because the directory is a contract, not an implementation detail: a
    writer that re-derived it from ``datalake_root()`` one level up would put a
    backfill where the default-constructed reader never looks.

    The default is resolved by calling ``paths.datalake_root()`` inside
    ``__init__``, so patching that module attribute moves it; the
    ``TRADEX_DATALAKE_ROOT`` env var is read once at import, so setting it here
    would do nothing.
    """
    monkeypatch.setattr("tradex_market_data.paths.datalake_root", lambda: str(tmp_path))

    store = FundamentalsStore(None)
    assert store.root == tmp_path / "fundamentals"
    assert FundamentalsStore(tmp_path / "custom").root == tmp_path / "custom"

    assert store.upsert([_snap()]) == 1
    assert (tmp_path / "fundamentals" / "fundamentals.parquet").exists()
    assert FundamentalsStore(None).read(_iid()).float_shares == 6_637_879_195
