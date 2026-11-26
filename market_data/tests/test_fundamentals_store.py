"""Tests for the standalone small-parquet ``FundamentalsStore``."""

from __future__ import annotations

import errno
import logging
from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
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


def test_transient_oserror_propagates_and_leaves_the_store_file_alone(tmp_path, monkeypatch):
    """IMPORTANT: an fd/process limit is not a corrupt file.

    ``_CORRUPT_FILE_ERRORS`` used to carry bare ``OSError`` (it does cover
    ``EMFILE``/``EACCES``/an NFS blip), so a transient resource limit moved a whole
    healthy ``fundamentals.parquet`` into ``quarantine/`` and served the store as
    empty. The read must fail loudly and keep the file where it is.
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    path = tmp_path / "fundamentals.parquet"

    def _emfile(*args, **kwargs):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr("tradex_market_data.fundamentals.store.pq.read_table", _emfile)
    with pytest.raises(OSError) as excinfo:
        store.read(_iid())
    assert excinfo.value.errno == errno.EMFILE
    assert path.exists()  # not moved, not quarantined
    assert not (tmp_path / "quarantine").exists()
    # the same for the other two read entrypoints, which share the ``_load`` chokepoint
    with pytest.raises(OSError):
        store.read_many([_iid()])
    with pytest.raises(OSError):
        store.is_fresh(_iid(), max_age_days=99, today=date(2026, 11, 26))


def test_snappy_page_rot_quarantines_and_self_heals(tmp_path):
    """IMPORTANT: real page corruption raises ``OSError(errno=None)``, not an Arrow*.

    The truncated-file shape hits ``ArrowInvalid``, but a healthy-footer file with
    rot inside the compressed pages surfaces as a bare ``OSError`` with no errno
    ("Corrupt snappy compressed data"). The read site discriminates on ``errno``:
    unset -> decoder complaint -> quarantine; set -> transient fault -> propagate.
    Without the arm the store is hard-down until a human deletes the file (upsert
    reads first, so even rebuild raises).
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap(f"SYM{i:04d}") for i in range(1500)])
    path = tmp_path / "fundamentals.parquet"
    raw = bytearray(path.read_bytes())
    cut = len(raw) // 2
    for i in range(cut, min(cut + 2000, len(raw) - 8)):
        raw[i] ^= 0xFF
    path.write_bytes(bytes(raw))

    assert store.read(_iid("SYM0000")) is None  # served as empty...
    assert not path.exists()  # ...because the file moved
    assert (tmp_path / "quarantine").exists()
    assert store.upsert([_snap()]) == 1  # self-heal on the write path
    assert store.read(_iid()).float_shares == 6_637_879_195


def test_file_deleted_between_exists_and_read_is_empty_not_an_error(tmp_path, monkeypatch, caplog):
    """A race with a sync run must read as empty, quietly, and move nothing.

    ``FileNotFoundError`` arrived through the ``OSError`` arm of
    ``_CORRUPT_FILE_ERRORS``: :meth:`FundamentalsStore._quarantine` then stat'd the
    missing file and logged a whole traceback, i.e. a normal concurrent write looked
    like a destroyed store.
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])
    path = tmp_path / "fundamentals.parquet"

    def _vanish(*args, **kwargs):
        path.unlink()
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))

    monkeypatch.setattr("tradex_market_data.fundamentals.store.pq.read_table", _vanish)
    with caplog.at_level(logging.DEBUG):
        assert store.read(_iid()) is None
        assert store.read_many([_iid()]) == {}
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not (tmp_path / "quarantine").exists()


def test_non_date_as_of_column_reads_as_empty_instead_of_raising(tmp_path):
    """A legacy/hand-written string ``effective_as_of`` must not 500 the read path.

    ``_row_to_snapshot`` raises ``TypeError: as_of must be date, got str`` for such a
    row and nothing upstream wrapped it, so one hand-patched file took every
    fundamentals request down. The drop happens inside :meth:`_load`, *before* the
    latest-wins sort (sorting str against date raises ``TypeError`` itself).
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap("RELIANCE")])
    path = tmp_path / "fundamentals.parquet"
    frame = pq.read_table(str(path)).to_pandas()
    frame["effective_as_of"] = frame["effective_as_of"].astype(str)
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), str(path))

    assert store.read(_iid()) is None
    assert store.read_many([_iid(), _iid("TCS")]) == {}
    assert store.is_fresh(_iid(), max_age_days=999, today=date(2026, 11, 26)) is False
    # the store still works: the next upsert writes a properly dated row over it
    assert store.upsert([_snap("TCS", as_of=date(2026, 5, 1))]) == 1
    assert store.read(_iid("TCS")).as_of == date(2026, 5, 1)


def test_timestamp_as_of_column_still_reads_as_a_date(tmp_path):
    """A ``timestamp``-typed legacy column is a usable date, unlike a string one.

    ``_row_to_snapshot`` already normalises it through ``.date()``; pinning it here
    keeps the F4 drop rule ("not a ``date`` instance") from silently deleting readable
    rows along with the junk ones.
    """
    store = FundamentalsStore(tmp_path)
    store.upsert([_snap("RELIANCE")])
    path = tmp_path / "fundamentals.parquet"
    frame = pq.read_table(str(path)).to_pandas()
    frame["effective_as_of"] = pd.to_datetime(frame["effective_as_of"])
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), str(path))

    got = store.read(_iid())
    assert got is not None
    assert got.as_of == date(2026, 11, 1)
    assert not isinstance(got.as_of, datetime)


def test_store_parses_the_file_once_until_it_changes(tmp_path, monkeypatch):
    """F6: the read path memoises the parsed table by ``(path, mtime_ns, size)``.

    Every gateway request went through ``_load``, i.e. a full parquet parse of a file
    that a per-instrument read of six columns does not need to re-decode. The memo is
    keyed on the file's stat, so a write from this process *or* another (the sync cron)
    changes the key and misses; ``upsert`` clears it as well.
    """
    seen: list[str] = []
    real = pq.read_table

    def counting(*args, **kwargs):
        seen.append(str(args[0] if args else kwargs.get("source")))
        return real(*args, **kwargs)

    monkeypatch.setattr("tradex_market_data.fundamentals.store.pq.read_table", counting)

    store = FundamentalsStore(tmp_path)
    store.upsert([_snap()])  # cold file: nothing to parse on the read-before-write
    assert store.read(_iid()) is not None
    assert len(seen) == 1
    assert store.read(_iid()) is not None
    assert set(store.read_many([_iid(), _iid("TCS")])) == {"NSE:RELIANCE"}
    assert store.is_fresh(_iid(), max_age_days=99, today=date(2026, 11, 26)) is True
    assert len(seen) == 1  # three more reads, zero more parses

    store.upsert([_snap("TCS")])  # the read-before-write still rides the memo
    assert len(seen) == 1
    assert set(store.read_many([_iid(), _iid("TCS")])) == {"NSE:RELIANCE", "NSE:TCS"}
    assert len(seen) == 2  # the write invalidated it, and the new row is visible

    # a second instance over the same directory sees the file it did not write
    assert FundamentalsStore(tmp_path).read(_iid("TCS")).float_shares == 6_637_879_195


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
