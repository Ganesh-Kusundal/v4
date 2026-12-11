"""Standalone small-parquet store for fundamentals snapshots.

Not built on ``ParquetStorage``: that class is hardcoded to the OHLCV Hive layout
(``symbol=/year=/month=``) and the ``["symbol","timeframe","timestamp"]`` dedup key,
neither of which fits one-row-per-instrument reference data. It borrows the
atomic tmp+replace write discipline and the corrupt-file quarantine behaviour
from ``ParquetStorage``.

**Corrupt files are quarantined, not raised** — and only corrupt ones are.
``upsert`` reads before it writes, so an unguarded ``read_table`` on a truncated
``fundamentals.parquet`` would make every read *and* every rebuild raise
``ArrowInvalid`` — the file could never be repaired without a human deleting it.
:meth:`FundamentalsStore._load` is the single read chokepoint: it moves a file the
parquet decoder could not make sense of to
``<root>/quarantine/<mtime>-fundamentals.parquet``, counts it, logs it, and reports
the store as empty so the next ``upsert`` writes a fresh file. An ``OSError`` that is
not a decoder complaint (``EMFILE``, ``EACCES``, a mount that stopped answering) is
re-raised instead: those say something is wrong with the *process*, and moving a
healthy file for them destroys data. A row whose ``effective_as_of`` is null or not a
date is dropped the same way (it cannot be compared, so it can never be the "latest"
row of anything, and :func:`_row_to_snapshot` would raise on it).

That chokepoint parses the file at most once per revision: :meth:`FundamentalsStore._load`
memoises the decoded frame against ``(path, mtime_ns, size)``, so the gateway's per-request
reads and ``upsert``'s read-before-write cost a ``stat``, not a parquet decode.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

if TYPE_CHECKING:  # pragma: no cover - import-cycle avoidance only
    from tradex_observability.metrics import MetricsRegistry

log = logging.getLogger(__name__)

_COLUMNS = [
    "instrument_id",
    "effective_as_of",
    "source",
    "float_shares",
    "shares_outstanding",
    "face_value",
    "sector",
    "industry",
    "isin",
]

#: The on-disk contract, declared rather than inferred. ``from_pandas`` without a
#: schema types each column from the batch in hand, so ``float_shares`` lands as
#: ``double`` whenever a row is null and ``int64`` when none is, and a column that
#: is null in every row lands as ``null`` type — the file you get depends on which
#: instruments happened to be missing data that day. Every field is nullable
#: because every reference field is optional. ``face_value`` is a ``Decimal`` on
#: the wire and a ``string`` on disk (a decimal column would pin scale).
_SCHEMA = pa.schema(
    [
        pa.field("instrument_id", pa.string()),
        pa.field("effective_as_of", pa.date32()),
        pa.field("source", pa.string()),
        pa.field("float_shares", pa.int64()),
        pa.field("shares_outstanding", pa.int64()),
        pa.field("face_value", pa.string()),
        pa.field("sector", pa.string()),
        pa.field("industry", pa.string()),
        pa.field("isin", pa.string()),
    ]
)

#: Parquet read failures that mean "this file is unreadable" rather than "this
#: process is in trouble" — the decoder complained about the *contents*. None of the
#: four is an ``OSError`` subclass (checked against the pinned pyarrow), so the family
#: cannot overlap the I/O one.
#: Bare ``OSError`` used to be listed here (and ``pa.ArrowIOError`` *is* ``OSError``
#: in pyarrow), which meant ``EMFILE``/``EACCES``/a flaky mount moved a perfectly
#: healthy ``fundamentals.parquet`` into ``quarantine/`` and served the store as
#: empty: a transient resource limit destroyed good data. Two additions live
#: outside this tuple, both handled at the read site: ``FileNotFoundError`` means
#: "no file" (never corruption), and a decoder-raised ``OSError`` with ``errno``
#: unset (snappy/thrift page rot reports through it on pyarrow 19) quarantines —
#: a real OS fault carrying ``errno`` propagates instead.
#: ``ArrowMemoryError`` stays absent for the same reason — a file is not guilty
#: because the box was short on RAM.
_CORRUPT_FILE_ERRORS: tuple[type[BaseException], ...] = (
    pa.ArrowInvalid,
    pa.ArrowNotImplementedError,
    pa.ArrowTypeError,
    pa.ArrowSerializationError,
)

#: Counter mirroring ``datalake_quarantine_total`` (see
#: ``deploy/prometheus-rules.yml``); the fundamentals file is a different store,
#: so it gets its own name and a page cannot be de-fused by renaming the OHLCV one.
_QUARANTINE_METRIC = "fundamentals_quarantine_total"

#: Guards quarantine name allocation across store instances (a script and the
#: gateway can point at the same root). ``_load`` runs under ``self._lock`` on the
#: write path, so this must not be that lock.
_quarantine_lock = threading.Lock()


def _to_id(value: InstrumentId | str) -> InstrumentId:
    return value if isinstance(value, InstrumentId) else InstrumentId.parse(value)


def _key(value: InstrumentId | str) -> str | None:
    """Canonical key for *value*, or ``None`` when it is not a canonical id.

    A read is a lookup: handing the store a bare ``"RELIANCE"`` (the shape a
    caller has before directory resolution) must miss, not raise. ``None`` is
    the caller's existing "not found" signal, so no new exception type reaches
    the gateway's error mapping.
    """
    try:
        return str(_to_id(value))
    except ValueError:
        return None


def _empty_frame() -> pd.DataFrame:
    """The store's shape with no rows — what "nothing readable" always returns."""
    return pd.DataFrame(columns=_COLUMNS)


class FundamentalsStore:
    """One parquet file of latest-per-instrument reference data.

    Args:
        base_dir: directory holding ``fundamentals.parquet``; defaults to
            ``<datalake_root()>/fundamentals``. Tests pass ``tmp_path`` so they
            never touch the real lake.
        metrics: optional metrics registry, duck-typed exactly as
            ``ParquetStorage`` types it — anything exposing
            ``counter(name) -> .inc(**labels)`` works and ``None`` is normal
            (scripts, tests) rather than a bug. Used only to count quarantines.
    """

    def __init__(
        self, base_dir: str | Path | None = None, metrics: MetricsRegistry | None = None
    ) -> None:
        if base_dir is None:
            from tradex_market_data.paths import datalake_root

            base_dir = Path(datalake_root()) / "fundamentals"
        self._root = Path(base_dir)
        self._file = self._root / "fundamentals.parquet"
        self._quarantine_root = self._root / "quarantine"
        self._lock = threading.Lock()
        self._metrics = metrics
        # Memo for ``_load``: ``(stat key, parsed frame)``. Guarded by its own lock
        # because ``_load`` runs inside ``upsert``'s ``self._lock`` — reusing that one
        # here would deadlock.
        self._memo_lock = threading.Lock()
        self._memo: tuple[tuple[str, int, int], pd.DataFrame] | None = None
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Directory holding ``fundamentals.parquet``; datalake ``fundamentals/`` by default."""
        return self._root

    # ------------------------------------------------------------------ read

    def _load(self) -> pd.DataFrame:
        """Read the whole store through the memo; the single chokepoint every read uses.

        Raises anything that is not evidence about the file's contents, and only
        quarantines on that evidence: an unreadable *file* (:data:`_CORRUPT_FILE_ERRORS`)
        is moved aside and reads as empty, so :meth:`upsert` rebuilds it; a vanished
        file — deleted between the ``stat`` and the read, which is a normal concurrent
        ``upsert`` — simply reads as empty, with nothing to move; any other ``OSError``
        (``EMFILE``, ``EACCES``, a mount that stopped answering) propagates, because
        reporting the store as empty for that reason would delete data the process
        merely failed to reach.

        A row whose ``effective_as_of`` is not a usable date is dropped the same way,
        *before* the latest-wins sort: such a row cannot be compared, and
        :func:`_row_to_snapshot` would otherwise raise ``TypeError`` out of
        :meth:`read`. ``pandas`` hands a ``timestamp``-typed column back as
        ``Timestamp`` (a ``datetime``, hence a ``date``), which
        :func:`_row_to_snapshot` normalises with ``.date()``; strings, numbers and
        every null flavour are the ones dropped.

        The parse is memoised against ``(path, st_mtime_ns, st_size)``. A gateway
        request reads six columns for one instrument out of a file that never changed
        since the last request, and a full parquet decode per request is pure latency;
        the stat key makes the invalidation free and correct for writers this process
        does not know about (the sync cron), and :meth:`upsert` clears the memo too.
        Callers get a copy — the memoized frame is never handed out, so a caller cannot
        mutate what the next caller reads.
        """
        key = self._stat_key()
        if key is None:
            return _empty_frame()
        with self._memo_lock:
            memo = self._memo
        if memo is not None and memo[0] == key:
            return memo[1].copy()
        parsed = self._parse()
        if parsed is None:
            # vanished or quarantined: there is no file left to key a memo on.
            return _empty_frame()
        with self._memo_lock:
            self._memo = (key, parsed)
        return parsed.copy()

    def _stat_key(self) -> tuple[str, int, int] | None:
        """Memo key for the file as it stands, or ``None`` when there is no file.

        ``st_mtime_ns`` (not ``st_mtime``) so a rewrite inside the same second still
        rotates the key; ``st_size`` backstops the two writers that do share a clock
        tick. Only ``FileNotFoundError`` is turned into "no file" — the same rule
        :meth:`_load` applies to the read itself.
        """
        try:
            stat = self._file.stat()
        except FileNotFoundError:
            return None
        return (str(self._file), stat.st_mtime_ns, stat.st_size)

    def _parse(self) -> pd.DataFrame | None:
        """Decode the file and normalise it, once. ``None`` means "reads as empty".

        Split out of :meth:`_load` so only a real decode is memoised: the vanished-file
        and quarantine paths return ``None`` rather than an empty frame, because caching
        "empty" against the stat of a file that is no longer there would hide the next
        writer's rows.
        """
        try:
            frame = pq.read_table(str(self._file)).to_pandas()
        except FileNotFoundError as exc:
            log.debug(
                "fundamentals: %s vanished mid-read (%s: %s); the store reads as empty",
                self._file,
                type(exc).__name__,
                exc,
            )
            return None
        except _CORRUPT_FILE_ERRORS as exc:
            self._quarantine(exc)
            return None
        except OSError as exc:
            # pyarrow surfaces page/footer decode failures ("Corrupt snappy
            # compressed data", thrift deserialization errors) as a bare OSError
            # with errno unset, while transient OS faults — EMFILE, EACCES, a
            # flaky mount — always carry one. The errno-less complaint is the
            # common real corruption shape for this file, so it quarantines and
            # self-heals; a genuine OS error must not move a healthy file.
            if exc.errno is None:
                self._quarantine(exc)
                return None
            log.warning("fundamentals store read error: %s", exc)
            raise
        for column in _COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        frame = frame[_COLUMNS]
        dated = frame["effective_as_of"].map(_is_as_of).astype(bool)
        if not dated.all():
            log.warning(
                "fundamentals: dropping %d row(s) from %s with a null or non-date effective_as_of",
                int((~dated).sum()),
                self._file,
            )
            frame = frame[dated]
        return frame

    def read(self, instrument_id: InstrumentId | str) -> FundamentalsSnapshot | None:
        key = _key(instrument_id)
        if key is None:
            return None
        row = self._latest(key)
        return None if row is None else _row_to_snapshot(row)

    def read_many(self, ids: Sequence[InstrumentId | str]) -> dict[str, FundamentalsSnapshot]:
        wanted = {key for key in map(_key, ids) if key is not None}
        frame = self._load()
        out: dict[str, FundamentalsSnapshot] = {}
        if frame.empty or not wanted:
            return out
        latest = (
            frame.sort_values("effective_as_of", kind="stable", na_position="first")
            .groupby("instrument_id")
            .tail(1)
        )
        for _, row in latest.iterrows():
            if row["instrument_id"] in wanted:
                out[row["instrument_id"]] = _row_to_snapshot(row)
        return out

    def is_fresh(self, instrument_id: InstrumentId | str, max_age_days: int, today: date) -> bool:
        snap = self.read(instrument_id)
        if snap is None:
            return False
        return (today - snap.as_of).days <= max_age_days

    def _latest(self, key: str) -> pd.Series | None:
        frame = self._load()
        rows = frame[frame["instrument_id"] == key]
        if rows.empty:
            return None
        return (
            rows.sort_values("effective_as_of", kind="stable", na_position="first").tail(1).iloc[0]
        )

    # -------------------------------------------------------------- quarantine

    def _quarantine(self, error: BaseException) -> None:
        """Move the unreadable file to ``<root>/quarantine`` and count it.

        Never raises: the point of quarantining is that the caller keeps going,
        so a failed move must not replace ``ArrowInvalid`` with an ``OSError``.
        A file that stays put keeps failing loudly on the next read instead of
        being silently forgotten.
        """
        if self._metrics is not None:
            try:
                self._metrics.counter(_QUARANTINE_METRIC).inc(file=self._file.name)
            except Exception:  # noqa: BLE001 - a metric must never break a read
                log.exception("fundamentals: could not publish %s", _QUARANTINE_METRIC)
        try:
            stamp = datetime.fromtimestamp(self._file.stat().st_mtime, tz=UTC)
            prefix = stamp.strftime("%Y%m%dT%H%M%SZ")
            with _quarantine_lock:
                self._quarantine_root.mkdir(parents=True, exist_ok=True)
                destination = self._quarantine_root / f"{prefix}-{self._file.name}"
                n = 0
                while destination.exists():
                    n += 1
                    destination = self._quarantine_root / f"{prefix}-fundamentals-{n}.parquet"
                # os.replace, not Path.rename: a mount boundary would make rename
                # raise EXDEV.
                os.replace(self._file, destination)
        except OSError:
            log.exception(
                "fundamentals: could not move corrupt file %s (%s: %s); leaving it in place",
                self._file,
                type(error).__name__,
                error,
            )
            return
        log.warning(
            "fundamentals: corrupt parquet %s (%s: %s) moved to %s; the store reads as "
            "empty until the next upsert rebuilds it",
            self._file,
            type(error).__name__,
            error,
            destination,
        )

    # ----------------------------------------------------------------- write

    def upsert(self, snapshots: Sequence[FundamentalsSnapshot]) -> int:
        """Persist *snapshots*; latest ``effective_as_of`` per instrument wins.

        Returns the number of incoming rows processed (0 for an empty call,
        which writes nothing). Takes the cross-process ``lake_lock`` so a
        script and a live process cannot race the read-modify-write.

        Lock root derivation (M2, same shape as I1): the default store sits
        at ``<lake>/fundamentals``, so the lake root is its parent and the
        lock is the lake's. An explicitly-rooted store dir is its own root
        — locking its parent would lock some unrelated directory (in tests,
        the shared pytest parent) and diverge from any other holder.
        """
        if not snapshots:
            return 0
        from tradex_market_data.paths import lake_lock

        lock_root = self._root.parent if self._root.name == "fundamentals" else self._root
        new = pd.DataFrame([_snapshot_to_row(s) for s in snapshots])
        with lake_lock(lock_root), self._lock:
            existing = self._load().dropna(axis="columns", how="all")
            combined = new if existing.empty else pd.concat([existing, new], ignore_index=True)
            combined["effective_as_of"] = pd.to_datetime(combined["effective_as_of"])
            # Stable sort over [existing, new] means an equal as_of resolves in
            # favour of the incoming row — a re-run of sync replaces rather than
            # revives the older capture.
            combined = (
                combined.sort_values("effective_as_of", kind="stable", na_position="first")
                .groupby("instrument_id", as_index=False)
                .tail(1)
                .reset_index(drop=True)
            )
            combined["effective_as_of"] = combined["effective_as_of"].dt.date
            self._write_atomic(combined[_COLUMNS])
        return len(new)

    def _write_atomic(self, frame: pd.DataFrame) -> None:
        table = pa.Table.from_pandas(frame, schema=_SCHEMA, preserve_index=False)
        tmp = self._file.parent / f".tmp-{self._file.name}.{os.getpid()}.{threading.get_ident()}"
        pq.write_table(table, str(tmp), use_dictionary=False)
        # Same durability discipline as ParquetStorage._write_atomic
        # (Task 20 item 4): fsync tmp before rename, parent dir after.
        fd = os.open(tmp, os.O_RDWR)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp.replace(self._file)
        dir_fd = os.open(self._file.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        except OSError:  # some filesystems refuse directory fsync
            pass
        finally:
            os.close(dir_fd)
        with self._memo_lock:
            self._memo = None


def _snapshot_to_row(snap: FundamentalsSnapshot) -> dict[str, object]:
    return {
        "instrument_id": str(snap.instrument_id),
        "effective_as_of": snap.as_of,
        "source": snap.source,
        "float_shares": snap.float_shares,
        "shares_outstanding": snap.shares_outstanding,
        "face_value": None if snap.face_value is None else str(snap.face_value),
        "sector": snap.sector,
        "industry": snap.industry,
        "isin": snap.isin,
    }


def _row_to_snapshot(row: pd.Series) -> FundamentalsSnapshot:
    as_of = row["effective_as_of"]
    as_of = as_of.date() if hasattr(as_of, "date") else as_of
    fv = row["face_value"]
    source = row["source"]
    return FundamentalsSnapshot(
        instrument_id=InstrumentId.parse(row["instrument_id"]),
        as_of=as_of,
        # ``source`` is part of the snapshot contract, never null on the wire:
        # a legacy or hand-patched row with a blank column still reads as typed.
        source=source if _notna(source) and str(source).strip() else "store",
        float_shares=int(row["float_shares"]) if _notna(row["float_shares"]) else None,
        shares_outstanding=(
            int(row["shares_outstanding"]) if _notna(row["shares_outstanding"]) else None
        ),
        face_value=Decimal(str(fv)) if _notna(fv) else None,
        sector=row["sector"] if _notna(row["sector"]) else None,
        industry=row["industry"] if _notna(row["industry"]) else None,
        isin=row["isin"] if _notna(row["isin"]) else None,
    )


def _notna(value: object) -> bool:
    """True for a usable scalar; False for None, NaN, ``pd.NA`` and ``NaT``.

    Reference columns whose every stored value is null come back from parquet as
    null-typed columns, so the read path sees several distinct null flavours.
    """
    if value is None:
        return False
    try:
        return not bool(pd.isna(value))
    except (TypeError, ValueError):  # pragma: no cover - non-scalar guard
        return True


def _is_as_of(value: object) -> bool:
    """True when *value* can serve as a snapshot ``as_of``.

    A real ``date`` instance, nulls excluded (``NaT`` is a ``datetime`` subclass, so
    the null test comes first). A ``pandas.Timestamp`` passes: a ``timestamp``-typed
    legacy column is readable data, and :func:`_row_to_snapshot` narrows it with
    ``.date()``. A string, a number or any null flavour is not a date at all — it
    cannot be sorted against one either, so :meth:`FundamentalsStore._load` drops the
    row before the latest-wins sort rather than raising out of :func:`_row_to_snapshot`.
    """
    return _notna(value) and isinstance(value, date)


__all__ = ["FundamentalsStore"]
