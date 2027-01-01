"""ParquetStorage — Hive-partitioned Parquet store with upsert semantics.

Layout: ``base_path/ohlcv/symbol={SYMBOL}/year={YYYY}/month={MM}/data.parquet``

**Storage contract:**

- Timestamps: tz-naive IST wall time (no timezone info)
- Volume: int64. Since the ingestion contract below (T03, finding F17) a stored
  ``0`` is a *reported* zero: a bar whose volume the source did not report is
  refused at ingestion and never becomes a ``0``. Rows written before that
  change keep the older meaning (``0 = unknown/missing volume``) and are NOT
  rewritten — this change does not migrate the historic lake, so an old ``0``
  must still be read as "unknown", not as a verified zero.
- Session hours only: 09:15–15:30 IST, weekdays only (weekends/holidays dropped)
- Dedup semantics: for matching (symbol, timeframe, timestamp), new data replaces old

**Ingestion contract (T03, finding F17).** Before this contract the write path
had three holes, all of them at the boundary where a vendor observation
becomes a stored row:

1. *Duplicates survived.* The merge removed the **stored** rows whose key the
   incoming batch carried, then concatenated the incoming batch as it was —
   so a repeated key inside one batch was written twice, and the row count of
   the partition grew with every replay of the same batch.
2. *A conflicting row silently won.* The same merge dropped the stored row and
   wrote the incoming one, whatever the two said. Nothing recorded that the
   stored observation had been overwritten, so a vendor revision and a corrupt
   print were indistinguishable from a repair.
3. *A missing volume became zero.* ``volume`` was coerced with
   ``fillna(0)``, so a bar the source did not report a volume for was stored
   as ``0`` — the same value a genuinely reported zero has. The stored row
   then claimed a volume nobody reported.

The write path now:

- validates every incoming row before it is stored: prices and volume must be
  finite, the OHLC relationship must hold, volume must be *present* (a
  reported ``0`` is real data and is kept; an absent volume is refused, never
  turned into ``0``), and timestamps must be ordered within a symbol;
- refuses a row that fails validation instead of dropping it silently: the row
  is quarantined under ``<base>/ingest_quarantine/`` with its reason, counted
  and reported, so a vendor defect is visible instead of silently shrunk away;
- collapses byte-equivalent same-key observations to a single stored row
  (replaying a batch is idempotent), and refuses a same-key observation whose
  content *disagrees* with the stored one, unless the caller holds the
  documented repair authority (:data:`CONFLICT_REPLACE`).

Partition pruning keeps reads fast: ``read(symbols, start, end)`` only scans
the symbol + year/month partitions that overlap the requested range.

**Predicate pushdown (lane 3e).** Partition pruning is directory-level and
stops at the month: a request for the last week of March still decodes every
row group in ``month=03/data.parquet`` and throws 95% of the rows away in
pandas. ``read()`` now builds a timestamp predicate and hands it to the
parquet reader, so row groups whose statistics fall entirely outside the
window are skipped before any page is decompressed. The predicate is
intentionally loose and inclusive on both ends, so the read stays
*superset-shaped* and the caller's own filters are still applied — the rows
returned are bit-identical to what the old path returned, only fewer are
decoded to produce them.

Upsert is idempotent: re-upserting the same (symbol, timeframe, timestamp)
replaces old rows instead of duplicating them. Since the ingestion contract
above this is stronger: a *repeated* observation (same key, same content) is
stored once and the second copy is counted as a duplicate, and an observation
that *disagrees* with the stored one is refused rather than silently
overwriting it. Concurrent upserts to the same partition are serialized via
per-partition locks.

**Corrupt files are quarantined, not raised (AC-15).** A truncated or
otherwise unreadable ``data.parquet`` used to make ``pyarrow.ArrowInvalid``
propagate out of every read to every call site — chart, scanner, backtest,
replay, recovery — so one bad file made that symbol unreadable everywhere,
permanently, and there was no operator signal. Every parquet read now goes
through :meth:`ParquetStorage._read_partition`, which catches the decode
errors, moves the file to ``<base>/quarantine/<mtime>-<symbol>.parquet``,
increments ``datalake_quarantine_total{symbol,file}`` (the counter
``deploy/prometheus-rules.yml`` pages on) and reports the partition as
absent. The affected symbol therefore reads as an empty series, the other
symbols are unaffected, and the data team is paged. On the two write paths
a quarantined partition is replaced by the incoming rows, so the lake
rebuilds itself on the next backfill. The filtered read goes through the
same chokepoint — it raises ``ArrowInvalid`` from the same call site, so the
quarantine guard covers it without a second ``try``.

Adapted from nTrade's ParquetStorage.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

# ponytail: pyarrow is already installed (ParquetDataCatalog depends on it).
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds
import pyarrow.parquet as pq
from tradex_domain.market_calendar import MARKET_CLOSE, MARKET_OPEN, SPECIAL_SESSIONS
from tradex_domain.timezones import IST_ZONE
from tradex_domain.value_objects import validate_path_symbol

from tradex_market_data.paths import lake_lock

if TYPE_CHECKING:  # pragma: no cover — import cycle avoidance only
    from tradex_observability.metrics import MetricsRegistry

log = logging.getLogger(__name__)

_BASE_COLUMNS = [
    "symbol", "exchange", "kind", "timeframe", "timestamp",
    "open", "high", "low", "close", "volume",
]

#: The one column the read path pushes down (lane 3e). Every range query on
#: the lake is a time range, and the Hive layout already prunes symbol and
#: year/month, so timestamp is the one column whose per-row-group statistics
#: are worth handing to the reader. ``timeframe`` is deliberately NOT pushed
#: down: a file holds one timeframe today, so pushing it would add a
#: predicate that cannot prune anything and would give a caller a way to
#: ask for a silently-empty read by typo'ing the string.
_TIMESTAMP_COLUMN = "timestamp"

#: Parquet read failures that mean "this file is unreadable" and must be
#: quarantined, rather than "this process is in trouble".
#:
#: ``ArrowInvalid`` is the one AC-15 names, and it is what a truncated, empty
#: or garbage-bodied file raises; the other Arrow decode errors are the shapes
#: a file written by a different/broken writer produces instead, and all of
#: them have the same consequence for the lake.
#:
#: Bare ``OSError`` is NOT listed (same rule as ``fundamentals/store.py``): it
#: also covers ``EMFILE``/``EIO``/``EACCES``, and quarantining on those moved a
#: healthy month out of the lake, after which the same upsert rewrote the
#: partition with only the incoming rows. The read site sorts ``OSError`` out:
#: a vanished file is "no file", an errno-less one is a decoder complaint and
#: quarantines, and a real OS fault propagates.
#:
#: ``ArrowMemoryError`` is deliberately absent: it IS an ``ArrowException``,
#: but quarantining a healthy file because the box was short on RAM would
#: destroy good data to hide a transient.
_CORRUPT_FILE_ERRORS: tuple[type[BaseException], ...] = (
    pa.ArrowInvalid,
    pa.ArrowNotImplementedError,
    pa.ArrowTypeError,
    pa.ArrowSerializationError,
)

#: The quarantine counter. This exact name is the one
#: ``deploy/prometheus-rules.yml`` alerts on (``TradeXDatalakeQuarantine``,
#: ``increase(datalake_quarantine_total[15m]) > 0``), so renaming it silently
#: de-fuses a live page. It is a legal Prometheus name, so ``_sanitized``
#: leaves it exactly as written here. Labels are ``symbol`` and ``file``,
#: exactly as the spec states.
_QUARANTINE_METRIC = "datalake_quarantine_total"

#: Guards quarantine target-name allocation so two threads quarantining two
#: different corrupt files for the same symbol in the same second cannot
#: resolve to one destination and one of the files be overwritten.
_quarantine_lock = threading.Lock()

#: Threads for the per-partition read and write of one upsert. Parquet decode,
#: encode and fsync release the GIL, so a one-minute batch of 520 symbols is
#: not one long serial pass that a busy server starves.
_PARTITION_WORKERS = 8


def _map_partitions(fn: Callable[[Any], Any], items: list[Any]) -> list[Any]:
    """``[fn(i) for i in items]``, in order, on threads when there are many."""
    if len(items) < 2 * _PARTITION_WORKERS:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(
        max_workers=_PARTITION_WORKERS, thread_name_prefix="lake-partition"
    ) as pool:
        return list(pool.map(fn, items))

# ponytail: calendar constants single-sourced (domain/market_calendar.py); keep
# local aliases so this module's grep for _MARKET_OPEN still hits.
_MARKET_OPEN = MARKET_OPEN
_MARKET_CLOSE = MARKET_CLOSE

# --------------------------------------------------------------------- ingestion

#: Conflict policies for a same-key observation that disagrees with the stored one.
#:
#: ``CONFLICT_REPLACE`` is the historic storage contract — "for matching
#: (symbol, timeframe, timestamp), new data replaces old" (this module's
#: docstring) — and it stays the default because one *documented* caller
#: depends on that exact rule: the operator repair tool
#: ``LakeWriter.reconcile`` (``tradex_market_data.reconcile``)
#: "``upsert`` replaces by ``(symbol, timeframe, timestamp)``, so re-fetching a
#: day overwrites exactly the bars it covers". That tool is dry-run by default,
#: needs an explicit ``--apply``, guards the rewrite with a coverage floor and
#: confirms it by re-reading — it is the repository's declared precedence rule
#: for *repairing* a stored observation, and it is quoted here rather than
#: re-invented. A replacement under this policy is never silent: it is logged
#: at ERROR, counted, and reported in the ingest report.
#:
#: ``CONFLICT_REJECT`` is the ingestion policy: a same-key observation that
#: disagrees with what is stored is refused, quarantined with its reason, and
#: the write fails loudly (:class:`ConflictingObservationError`). The sync
#: service — the path that wrote the recorded lake — uses it, so a vendor
#: revision can never quietly replace a stored observation.
CONFLICT_REPLACE = "replace"
CONFLICT_REJECT = "reject"
_CONFLICT_POLICIES = (CONFLICT_REPLACE, CONFLICT_REJECT)

#: Why an incoming row was refused. These strings are the operator-facing
#: vocabulary: they appear in the quarantine file, in the ingest report and in
#: the metric labels, so an alert can name the defect.
REASON_NON_FINITE = "non_finite_ohlcv"
REASON_OHLC_INVARIANT = "ohlc_invariant"
REASON_VOLUME_MISSING = "volume_missing"
REASON_VOLUME_INVALID = "volume_invalid"
REASON_UNORDERED = "unordered_timestamp"
REASON_CONFLICT = "conflicting_observation"

#: The columns that make one *observation*. Two rows with the same key and the
#: same values here are the same observation, whatever else they carry.
_VALUE_COLUMNS = ("open", "high", "low", "close", "volume")

#: The key of an observation.
_KEY_COLUMNS = ("symbol", "timeframe", "timestamp")

#: Ingest counters. Separate names from the corrupt-file quarantine counter
#: (``datalake_quarantine_total``): a corrupt *file* and a refused *row* are
#: different failures and must page differently.
_INGEST_DUPLICATE_METRIC = "datalake_ingest_duplicate_total"
_INGEST_CONFLICT_METRIC = "datalake_ingest_conflict_total"
_INGEST_REJECTED_METRIC = "datalake_ingest_rejected_total"


class IngestionError(RuntimeError):
    """Base class for an ingestion failure that must not be absorbed."""


class ConflictingObservationError(IngestionError):
    """A same-key observation disagreed with the stored one and was refused.

    Carries the :class:`IngestReport` of the write that produced it, so the
    caller can publish the counts and the quarantine reasons without
    re-deriving them.
    """

    def __init__(self, message: str, report: IngestReport) -> None:
        super().__init__(message)
        self.report = report


@dataclass(frozen=True)
class IngestReport:
    """What one write did, in the words an operator needs.

    ``duplicates`` counts observations that were *not* stored because the same
    key with the same content was already there. ``conflicts`` counts
    observations that were not stored because the same key carried different
    content. ``rejected`` counts observations refused by a validation rule;
    ``reasons`` says which rule, per reason. A conflict also appears in
    ``reasons`` under :data:`REASON_CONFLICT`, so one mapping names every
    refusal; ``rejected`` and ``conflicts`` are disjoint counts of the two
    kinds of refusal.
    """

    rows_in: int = 0
    rows_written: int = 0
    duplicates: int = 0
    conflicts: int = 0
    rejected: int = 0
    dropped_non_session: int = 0
    reasons: tuple[tuple[str, int], ...] = ()
    symbols: tuple[str, ...] = ()
    conflict_symbols: tuple[str, ...] = ()
    quarantined: tuple[str, ...] = ()

    def reason_count(self, reason: str) -> int:
        """How many rows were refused for *reason*."""
        return dict(self.reasons).get(reason, 0)

    def as_dict(self) -> dict[str, object]:
        """A plain mapping, for a report that crosses a process boundary."""
        return {
            "rows_in": self.rows_in,
            "rows_written": self.rows_written,
            "duplicates": self.duplicates,
            "conflicts": self.conflicts,
            "rejected": self.rejected,
            "dropped_non_session": self.dropped_non_session,
            "reasons": dict(self.reasons),
            "symbols": list(self.symbols),
            "conflict_symbols": list(self.conflict_symbols),
            "quarantined": list(self.quarantined),
        }


def _value_signature(values: tuple[float, ...]) -> tuple:
    """A comparable form of one observation's values.

    NaN is mapped to a string so that two rows that are both missing the same
    value compare equal — a NaN that compared unequal to itself would turn
    every replay of a defective row into a "conflict".
    """
    return tuple("nan" if value != value else float(value) for value in values)


@dataclass(frozen=True)
class _MergeOutcome:
    """What one partition merge did."""

    #: The frame to write: the stored rows that survived, plus the rows to add.
    merged: pd.DataFrame
    #: The incoming rows that are written.
    to_write: pd.DataFrame
    #: The incoming rows that are refused (conflicts only).
    refused: pd.DataFrame
    #: Incoming rows that were already stored unchanged.
    duplicates: int = 0
    #: Incoming rows whose key is stored with different content.
    conflicts: int = 0
    #: How many rows were written.
    written: int = 0
    #: Set by the append path: the whole partition to write, already in Arrow.
    #: ``merged`` is then only the rows to add.
    table: pa.Table | None = None


def market_session_mask(ts: pd.Series) -> pd.Series:
    """Boolean mask: timestamps that are NSE weekday-session bars.

    True for Mon–Fri 09:15–15:30 IST (both bounds inclusive), False otherwise.
    Single source for the session rule so the write path, read path and
    ``clean_datalake`` agree exactly. ponytail: the store is equity-only today
    (``kind=\"equity\"``); when futures/currency land here, extend per-exchange
    hours (see ``DHAN_SESSION_*``) instead of broadening this mask.
    """
    t = ts.dt.time
    mask = (ts.dt.dayofweek < 5) & (t >= _MARKET_OPEN) & (t <= _MARKET_CLOSE)
    # Calendar-declared special sessions (e.g. a Saturday) are sessions too,
    # with their own bounds; the weekday rule alone would drop them (W3B T9).
    # Holidays are deliberately NOT dropped here: that would destroy stored data.
    for day, (open_, close) in SPECIAL_SESSIONS.items():
        on_day = ts.dt.date == day
        if on_day.any():
            mask = (mask & ~on_day) | (on_day & (t >= open_) & (t <= close))
    return mask


class ParquetStorage:
    """Hive-partitioned Parquet store for OHLCV history.

    ``base_path`` is the root directory; the store creates
    ``base_path/ohlcv/symbol=.../year=.../month=.../`` as needed.
    """

    # Per-partition locks serialize concurrent upserts to the same file.
    # Class-level so all instances share the same lock for a given partition key.
    _partition_locks: dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(
        self,
        base_path: str | Path,
        metrics: MetricsRegistry | None = None,
    ):
        self.base_path = Path(base_path)
        # ponytail: if base_path already ends with 'ohlcv', use it directly
        if self.base_path.name == "ohlcv":
            self._ohlcv_root = self.base_path
        else:
            self._ohlcv_root = self.base_path / "ohlcv"
        self._ohlcv_root.mkdir(parents=True, exist_ok=True)
        #: Optional AC-15 metrics registry. Duck-typed exactly as
        #: ``FeeCalculator``/``ExecutionEngine`` type theirs: anything exposing
        #: ``counter(name) -> .inc(**labels)`` works, and ``None`` is normal
        #: (scripts, the chart route's cached store) rather than a bug.
        self._metrics = metrics
        #: Siblings of ``_ohlcv_root`` under the same base path, so the
        #: quarantine directory sits at ``<base>/quarantine`` — which is
        #: ``data/quarantine`` for the production root
        #: (``ParquetStorage("data")``) and lands inside ``tmp_path`` for a
        #: test, with nothing to patch and no chance of a test writing into
        #: the real lake. A base path already named ``ohlcv`` puts it at
        #: ``<ohlcv>/../quarantine``, i.e. beside the store it protects.
        self._quarantine_root = self._ohlcv_root.parent / "quarantine"
        #: The refused-*row* quarantine, a sibling of the corrupt-file
        #: quarantine: ``<base>/ingest_quarantine``. It is a separate
        #: directory on purpose — ``<base>/quarantine`` is asserted by the
        #: AC-15 tests to hold exactly the corrupt files that were moved out
        #: of the lake, and a refused row is not a corrupt file.
        self._ingest_quarantine_root = self._ohlcv_root.parent / "ingest_quarantine"
        #: What the last write did. The sync service reads it to publish
        #: counts and quarantine reasons without re-deriving them.
        self.last_ingest_report: IngestReport = IngestReport()

    @classmethod
    def _get_partition_lock(cls, partition_key: str) -> threading.Lock:
        """Return the lock for *partition_key*, creating it if needed."""
        with cls._locks_guard:
            if partition_key not in cls._partition_locks:
                cls._partition_locks[partition_key] = threading.Lock()
            return cls._partition_locks[partition_key]

    # ------------------------------------------------------------------ quarantine

    def _partition_symbol(self, partition_dir: Path) -> str:
        """The symbol a Hive partition directory belongs to.

        Read off the ``symbol=`` path segment rather than out of the file,
        because the file is unreadable — that is the only situation this is
        ever called in. Falls back to ``"unknown"`` if a caller ever hands in
        a path outside the Hive layout, so the metric is still emitted with a
        usable value instead of a ``KeyError`` replacing the ``ArrowInvalid``.
        """
        for part in reversed(partition_dir.parts):
            if part.startswith("symbol="):
                return part.split("=", 1)[1]
        return "unknown"

    def _quarantine_name(self, path: Path, symbol: str) -> str:
        """Allocate a free ``<mtime>-<symbol>.parquet`` name under the lock.

        The name is the file's mtime rendered as a compact UTC stamp,
        ``YYYYmmddTHHMMSSZ``, for two reasons. It sorts lexicographically in
        chronological order, so ``ls data/quarantine`` reads as a timeline
        without a sort. And it is derived from the corrupt file itself, not
        from the clock, so two quarantines of the same file at different times
        are distinguishable, and a replayed test is deterministic when the
        mtime is pinned.

        The lock is held across the existence check *and* the subsequent move
        so a concurrent quarantine of a second corrupt file for the same
        symbol cannot pick the same free name. That is the one case where
        plain ``os.replace`` would silently destroy the earlier file.
        """
        stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        prefix = f"{stamp.strftime('%Y%m%dT%H%M%SZ')}-{symbol}"
        with _quarantine_lock:
            candidate = self._quarantine_root / f"{prefix}.parquet"
            n = 0
            while candidate.exists():
                n += 1
                candidate = self._quarantine_root / f"{prefix}-{n}.parquet"
            return candidate.name

    def quarantine(
        self, path: Path, error: BaseException, *, symbol: str | None = None
    ) -> str:
        """Move an unreadable parquet file out of the lake and count it.

        *path* is a partition's ``data.parquet`` and *error* the decode
        exception it raised. Returns the quarantine file's name.

        This never raises. The whole point of quarantining is that the caller
        cannot go on reading the file, so a failure to move it (a read-only
        mount, a full disk, a race with another thread that already took the
        file) must not replace ``ArrowInvalid`` with an ``OSError`` and defeat
        the guard. On such a failure the file is left where it is, the error
        is logged, and the counter still fires — a file that stays put and
        keeps failing is a louder signal than a silent skip, because the next
        read quarantines (or re-reports) it again.

        The counter is emitted even when the move fails, and before the move,
        so a quarantine is observable whether or not the file could be moved.
        """
        symbol = symbol or self._partition_symbol(path.parent)
        try:
            file_label = str(path.relative_to(self._ohlcv_root.parent))
        except ValueError:  # a path outside this store; label it as given
            file_label = str(path)

        if self._metrics is not None:
            try:
                self._metrics.counter(_QUARANTINE_METRIC).inc(
                    symbol=symbol, file=file_label
                )
            except Exception:  # noqa: BLE001 — a metric must never break a read
                log.exception("quarantine: could not publish %s", _QUARANTINE_METRIC)

        try:
            self._quarantine_root.mkdir(parents=True, exist_ok=True)
            destination = self._quarantine_root / self._quarantine_name(path, symbol)
            # os.replace, not Path.rename: the quarantine dir is a sibling of
            # the store, so the move can cross a filesystem, where rename
            # raises EXDEV and shutil.move would.
            os.replace(path, destination)
        except OSError:
            log.exception(
                "quarantine: could not move corrupt file %s (%s: %s); "
                "leaving it in place and skipping it for this read",
                path, type(error).__name__, error,
            )
            return ""

        log.error(
            "quarantine: corrupt parquet %s (%s: %s) moved to %s; "
            "%s returns an empty series until the partition is rebuilt",
            file_label, type(error).__name__, error,
            self._quarantine_root / destination.name, symbol,
        )
        return destination.name

    def _read_partition(
        self,
        partition_dir: Path,
        filter: pc.Expression | None = None,
        columns: list[str] | None = None,
    ) -> pa.Table | None:
        """Read one partition's parquet, quarantining it if it is unreadable.

        Returns ``None`` — the caller's signal to drop this partition — for
        every corrupt/unreadable file, so an ``ArrowInvalid`` never escapes
        this method. This is the single chokepoint all three call sites go
        through, so a fourth unguarded read added later is guarded by
        construction rather than by remembering.

        *filter* is an optional :class:`pyarrow.compute.Expression` (lane 3e).
        When it is present the read is a filtered one and row groups whose
        timestamp statistics cannot satisfy the predicate are skipped before
        any page is decompressed, instead of being decoded and discarded in
        pandas. It cannot change the result, only how much is decoded to
        produce it: a row group is skipped only when the predicate provably
        excludes every row in it, and the caller still applies its own bounds.
        """
        parquet_file = partition_dir / "data.parquet"
        if not parquet_file.exists():
            return None
        try:
            if filter is None:
                # The dedup reads in ``upsert`` and ``_write_parquet`` need
                # every row, so they pass no predicate. Keeping both shapes on
                # this one chokepoint keeps AC-15's guard covering exactly the
                # reads it covered before.
                return pq.ParquetFile(parquet_file).read(columns=columns)
            return self._read_filtered(parquet_file, filter, columns=columns)
        except FileNotFoundError:
            return None  # vanished between the exists() check and the read
        except _CORRUPT_FILE_ERRORS as exc:
            self.quarantine(parquet_file, exc)
            return None
        except OSError as exc:
            if exc.errno is not None:
                raise  # a transient OS fault: the file is not guilty
            self.quarantine(parquet_file, exc)
            return None

    @staticmethod
    def _read_filtered(
        path: Path,
        filter: pc.Expression,
        columns: list[str] | None = None,
    ) -> pa.Table:
        """Read one parquet file with *filter* pushed into the reader.

        The whole of lane 3e. ``ParquetFile.read()`` decodes every row group
        in the file and hands all of them to pandas, which then throws most
        away for a narrow window. Building a one-file
        :class:`pyarrow.dataset.ParquetFileFragment` and reading it with the
        predicate makes pyarrow consult each row group's per-column statistics
        and skip the ones that cannot match, so the decode never happens.

        A fragment, not a whole-directory ``ds.dataset()``, on purpose: the
        quarantine chokepoint above needs the read to raise from one call
        site, and a fragment is the narrowest dataset object that still
        accepts a filter and still raises ``ArrowInvalid`` on a truncated file
        — which is what keeps AC-15 intact (verified:
        ``test_parquet_quarantine.py`` passes unchanged).

        When the predicate excludes every row of every partition, ``read()``
        still returns an empty frame — it builds one from its own column list,
        which types every column ``object``, exactly as the unfiltered path
        already did. Matching that is deliberate: the caller's empty-result
        contract is unchanged by this lane, and a typed empty frame is a
        separate improvement for a separate change.
        """
        # One open file for footer and pages: a fragment built from a path opens it
        # twice, and a writer's replace in between looks like corruption.
        with pa.OSFile(str(path)) as source:
            fragment = ds.ParquetFileFormat().make_fragment(source)
            return fragment.to_table(filter=filter, columns=columns)

    # ------------------------------------------------------------------ write

    def upsert(
        self,
        df: pd.DataFrame,
        *,
        conflict: str = CONFLICT_REPLACE,
    ) -> int:
        """Insert-or-replace rows by (symbol, timeframe, timestamp).

        Takes the cross-process ``lake_lock`` for this store's root (W1B T1):
        the lake has one writer at a time, across processes as well as
        threads. Re-entrant, so a caller already holding the lock (a
        reconcile) nests without deadlocking.
        """
        with lake_lock(self._ohlcv_root.parent):
            return self._upsert_unlocked(df, conflict=conflict)

    def _upsert_unlocked(
        self,
        df: pd.DataFrame,
        *,
        conflict: str = CONFLICT_REPLACE,
    ) -> int:
        """Insert-or-replace rows by (symbol, timeframe, timestamp).

        Returns the number of rows written (not net change in file size).
        If the file already had 100 rows and we replace 10, returns 10. A row
        that is already stored unchanged is *not* rewritten and is not
        counted: replaying the same batch is idempotent.

        *conflict* decides what happens when an incoming observation carries a
        key that is already stored with *different* content:

        - :data:`CONFLICT_REJECT` (the ingestion policy): the incoming row is
          refused, quarantined with its reason, and the write ends by raising
          :class:`ConflictingObservationError`. The stored observation is left
          untouched.
        - :data:`CONFLICT_REPLACE` (the default, and the documented repair
          authority of ``LakeWriter.reconcile``): the incoming row
          replaces the stored one — and the replacement is announced (ERROR
          log, counter, ingest report), so it is never silent.

        Rows that fail validation (non-finite prices, a broken OHLC
        relationship, a volume the source never reported, an out-of-order
        timestamp) never reach the store: they are quarantined under
        ``<base>/ingest_quarantine/`` with their reason and counted in
        :attr:`last_ingest_report`.
        """
        if conflict not in _CONFLICT_POLICIES:
            raise ValueError(
                f"unknown conflict policy {conflict!r}; "
                f"expected one of {_CONFLICT_POLICIES}"
            )
        if df is None or df.empty:
            self.last_ingest_report = IngestReport()
            return 0

        prepared, dropped_non_session = self._prepare_frame(df)
        # A repeated observation inside one batch is one observation: it is
        # collapsed *before* the ordering rule runs, so a replayed batch that
        # arrives twice in one call is not mistaken for a batch whose clock
        # went backwards.
        collapsed, batch_duplicates = self._collapse_repeats(prepared)
        accepted, refused, reasons = self._validate_frame(collapsed)
        if not accepted.empty:
            # The surviving rows are known to carry a whole, non-negative
            # volume, so the cast to the lake's int64 column is exact.
            accepted = accepted.copy()
            accepted["volume"] = accepted["volume"].astype("int64")

        rows_in = len(prepared)
        duplicates = batch_duplicates
        conflicts = 0
        written = 0
        conflict_symbols: set[str] = set()
        conflict_counts: dict[str, int] = {}
        symbols: set[str] = set()
        duplicate_counts: dict[str, int] = {}
        quarantined: list[str] = []

        if not refused.empty:
            for reason, group in refused.groupby("reject_reason", sort=True):
                name = self._quarantine_refused(
                    group.drop(columns=["reject_reason"]), reason
                )
                if name:
                    quarantined.append(name)
                for symbol, count in group["symbol"].value_counts().items():
                    self._count(
                        _INGEST_REJECTED_METRIC,
                        int(count),
                        symbol=str(symbol),
                        reason=str(reason),
                    )
                log.error(
                    "ParquetStorage: refused %d row(s) for %s (symbol=%s); "
                    "quarantined, not stored",
                    len(group), reason, ",".join(sorted(group["symbol"].unique())),
                )

        # Phase 1: merge every partition in memory. No writes happen here —
        # under CONFLICT_REJECT a single conflict must leave the lake
        # untouched, which is impossible once earlier partitions are on disk.
        # lake_lock is held for the whole call, so no other writer can
        # interleave between this scan and the write phase.
        pending: list[tuple[str, int, int, Path, str, _MergeOutcome]] = []
        jobs: list[tuple[str, int, int, Path, Path, str, pd.DataFrame]] = []
        for symbol in accepted["symbol"].unique():
            symbols.add(str(symbol))
            sub = accepted[accepted["symbol"] == symbol]
            for (year, month), grp in sub.groupby(
                [sub["timestamp"].dt.year, sub["timestamp"].dt.month]
            ):
                # Resolved-path assertion on the WRITE path too: the symbol
                # is validated in _prepare_frame, but a planted symlink at
                # any partition segment must not redirect the write (or the
                # mkdir below) outside the lake.
                partition_dir = self._assert_inside_root(
                    self._ohlcv_root
                    / f"symbol={symbol}"
                    / f"year={year}"
                    / f"month={int(month):02d}"
                )
                parquet_file = partition_dir / "data.parquet"
                partition_key = f"{symbol}/{year}/{int(month):02d}"
                jobs.append(
                    (partition_key, year, int(month), partition_dir, parquet_file,
                     str(symbol), grp)
                )

        def merge_one(job: tuple[Any, ...]) -> _MergeOutcome:
            partition_key, _year, _month, partition_dir, _file, symbol, grp = job
            with self._get_partition_lock(partition_key):
                existing_table = self._read_partition(partition_dir)
                if existing_table is not None:
                    appended = self._merge_append(
                        existing_table, grp, conflict=conflict, symbol=symbol
                    )
                    if appended is not None:
                        return appended
                existing = (
                    self._as_ingest_frame(existing_table)
                    if existing_table is not None
                    else None
                )
                return self._merge_partition(
                    existing, grp, conflict=conflict, symbol=symbol
                )

        for job, outcome in zip(jobs, _map_partitions(merge_one, jobs), strict=True):
            partition_key, year, month, _dir, parquet_file, symbol, _grp = job
            duplicates += outcome.duplicates
            conflicts += outcome.conflicts
            if outcome.duplicates:
                duplicate_counts[symbol] = (
                    duplicate_counts.get(symbol, 0) + outcome.duplicates
                )
            if outcome.conflicts:
                conflict_symbols.add(symbol)
                conflict_counts[symbol] = (
                    conflict_counts.get(symbol, 0) + outcome.conflicts
                )
                reasons[REASON_CONFLICT] = (
                    reasons.get(REASON_CONFLICT, 0) + outcome.conflicts
                )
                # The refused observation is evidence of what the vendor
                # sent, so it is kept — with its reason — in the
                # quarantine instead of being dropped on the floor.
                name = self._quarantine_refused(outcome.refused, REASON_CONFLICT)
                if name:
                    quarantined.append(name)
            pending.append((partition_key, year, month, parquet_file, symbol, outcome))

        if conflicts and conflict == CONFLICT_REJECT:
            # Nothing has been written yet, so "stored rows unchanged" is
            # literally true — including for partitions merged above.
            report = IngestReport(
                rows_in=rows_in,
                rows_written=0,
                duplicates=duplicates,
                conflicts=conflicts,
                rejected=len(refused),
                dropped_non_session=dropped_non_session,
                reasons=tuple(sorted(reasons.items())),
                symbols=tuple(sorted(symbols)),
                conflict_symbols=tuple(sorted(conflict_symbols)),
                quarantined=tuple(quarantined),
            )
            self.last_ingest_report = report
            for symbol, count in sorted(duplicate_counts.items()):
                self._count(_INGEST_DUPLICATE_METRIC, int(count), symbol=symbol)
            for symbol, count in sorted(conflict_counts.items()):
                self._count(_INGEST_CONFLICT_METRIC, int(count), symbol=symbol)
            raise ConflictingObservationError(
                f"{conflicts} conflicting observation(s) refused "
                f"({', '.join(sorted(conflict_symbols))}); stored rows unchanged",
                report,
            )

        # Phase 2: write. Only reached when every partition merged cleanly
        # (or the policy is REPLACE, where conflicts were merged in).
        to_write = [
            item for item in pending if not item[5].merged.empty and item[5].written
        ]

        def write_one(item: tuple[Any, ...]) -> None:
            partition_key, _year, _month, parquet_file, _symbol, outcome = item
            parquet_file.parent.mkdir(parents=True, exist_ok=True)
            with self._get_partition_lock(partition_key):
                self._write_atomic(
                    outcome.merged if outcome.table is None else outcome.table,
                    parquet_file,
                )

        _map_partitions(write_one, to_write)
        for _key, year, month, _file, symbol, outcome in to_write:
            written += outcome.written
            log.info(
                "upsert: symbol=%s %d-%02d — %d new rows",
                symbol, year, month, outcome.written,
            )

        for symbol, count in sorted(duplicate_counts.items()):
            self._count(_INGEST_DUPLICATE_METRIC, int(count), symbol=symbol)
        for symbol, count in sorted(conflict_counts.items()):
            self._count(_INGEST_CONFLICT_METRIC, int(count), symbol=symbol)

        report = IngestReport(
            rows_in=rows_in,
            rows_written=written,
            duplicates=duplicates,
            conflicts=conflicts,
            rejected=len(refused),
            dropped_non_session=dropped_non_session,
            reasons=tuple(sorted(reasons.items())),
            symbols=tuple(sorted(symbols)),
            conflict_symbols=tuple(sorted(conflict_symbols)),
            quarantined=tuple(quarantined),
        )
        self.last_ingest_report = report
        return written

    # -------------------------------------------------------------- ingestion

    def _count(self, metric: str, amount: int, **labels: str) -> None:
        """Publish *amount* on a counter family, if a registry was given.

        A metric must never break an ingestion: the count is a convenience
        for the operator, the refusal itself is enforced by the write path.
        """
        if self._metrics is None:
            return
        try:
            self._metrics.counter(metric).inc(amount, **labels)
        except Exception:  # noqa: BLE001 — a metric must never break a write
            log.exception("ingest: could not publish %s", metric)

    def _quarantine_refused(self, rows: pd.DataFrame, reason: str) -> str:
        """Write refused rows to the ingest quarantine, with their reason.

        The rows keep their original values — a refused row is evidence of
        what the vendor sent, and rewriting it would defeat the point. The
        file name carries the reason so ``ls`` alone tells an operator what
        happened; the same reason is a column in the file.

        Best effort: a failure to write the quarantine file is logged and the
        rows are still refused (they do not reach the store either way). A
        CSV is written as a fallback when the rows cannot be encoded as
        parquet.
        """
        if rows is None or rows.empty:
            return ""
        try:
            self._ingest_quarantine_root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            candidate = self._ingest_quarantine_root / f"{stamp}-{reason}.parquet"
            n = 0
            while candidate.exists():
                n += 1
                candidate = (
                    self._ingest_quarantine_root
                    / f"{stamp}-{reason}-{n}.parquet"
                )
            payload = rows.copy()
            payload["reject_reason"] = reason
            table = pa.Table.from_pandas(payload, preserve_index=False)
            pq.write_table(table, str(candidate), use_dictionary=False)
            return candidate.name
        except Exception:  # noqa: BLE001 — never fail the write over the file
            log.exception(
                "ingest quarantine: could not write refused rows (%s)", reason
            )
        try:
            self._ingest_quarantine_root.mkdir(parents=True, exist_ok=True)
            fallback = self._ingest_quarantine_root / f"{reason}.csv"
            payload = rows.copy()
            payload["reject_reason"] = reason
            payload.to_csv(fallback, index=False)
            return fallback.name
        except Exception:  # noqa: BLE001
            log.exception(
                "ingest quarantine: could not write refused rows as csv (%s)",
                reason,
            )
            return ""

    @staticmethod
    def _as_ingest_frame(table: pa.Table) -> pd.DataFrame:
        """The stored partition as a frame the merge can compare against."""
        existing = table.to_pandas()
        existing["timestamp"] = pd.to_datetime(existing["timestamp"])
        if getattr(existing["timestamp"].dt, "tz", None) is not None:
            existing["timestamp"] = (
                existing["timestamp"].dt.tz_convert(IST_ZONE).dt.tz_localize(None)
            )
        return existing

    @staticmethod
    def _keys(df: pd.DataFrame) -> list[tuple]:
        """The key of every row: (symbol, timeframe, timestamp)."""
        stamps = df["timestamp"]
        if not pd.api.types.is_datetime64_any_dtype(stamps):
            stamps = pd.to_datetime(stamps)
        return list(zip(df["symbol"], df["timeframe"], stamps))

    @staticmethod
    def _signatures(df: pd.DataFrame) -> list[tuple]:
        """The value of every row: the columns that make an observation."""
        columns = [col for col in _VALUE_COLUMNS if col in df.columns]
        if not columns:
            return [() for _ in range(len(df))]
        try:
            values = df[columns].to_numpy(dtype="float64", na_value=float("nan"))
        except (TypeError, ValueError):
            values = (
                df[columns]
                .apply(pd.to_numeric, errors="coerce")
                .to_numpy(dtype="float64", na_value=float("nan"))
            )
        return [_value_signature(tuple(row)) for row in values]

    @staticmethod
    def _provisional_flags(df: pd.DataFrame) -> list[bool]:
        """Rows explicitly marked as sampled/provisional (absent column = authoritative)."""
        if "provisional" not in df.columns:
            return [False] * len(df)
        return [False if pd.isna(value) else bool(value) for value in df["provisional"]]

    @classmethod
    def _collapse_repeats(cls, df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
        """Collapse byte-equivalent same-key observations inside one batch.

        The same observation twice in one batch *is* one observation: the first
        copy is kept and the rest are counted as duplicates. This runs before
        the ordering rule, so a captured batch that arrives twice in one
        call is a duplicate, not a batch whose clock went backwards.

        Two rows with the same key and *different* content are **not**
        collapsed here: no rule says which one is right, so both are left in
        the frame for the merge to refuse as a conflict.
        """
        if df is None or df.empty:
            return df, 0
        keys = cls._keys(df)
        signatures = cls._signatures(df)
        seen: dict[tuple, tuple] = {}
        keep: list[int] = []
        duplicates = 0
        for pos, key in enumerate(keys):
            signature = signatures[pos]
            known = seen.get(key)
            if known is None:
                seen[key] = signature
                keep.append(pos)
                continue
            if known == signature:
                duplicates += 1
                continue
            keep.append(pos)
        return df.iloc[keep], duplicates

    def _merge_append(
        self,
        stored: pa.Table,
        incoming: pd.DataFrame,
        *,
        conflict: str,
        symbol: str,
    ) -> _MergeOutcome | None:
        """The merge when no stored row shares a timestamp with *incoming*.

        That is every live one-minute write. No stored key can collide, so the
        stored month never becomes a pandas frame: converting it back and forth
        was most of the cost of a write. ``None`` means "not this case" and the
        caller runs the full merge.
        """
        stamps = stored.schema.field("timestamp").type
        if not pa.types.is_timestamp(stamps) or stamps.tz is not None:
            return None
        try:
            wanted = pa.array(pd.to_datetime(incoming["timestamp"]), type=stamps)
            if pc.any(pc.is_in(stored["timestamp"], value_set=wanted)).as_py():
                return None
            outcome = self._merge_partition(
                None, incoming, conflict=conflict, symbol=symbol
            )
            if not outcome.written:
                return outcome
            added = pa.Table.from_pandas(outcome.to_write, preserve_index=False)
            if set(added.column_names) != set(stored.column_names):
                return None
            table = pa.concat_tables(
                [stored, added.select(stored.column_names).cast(stored.schema)]
            )
        except (pa.ArrowException, TypeError, ValueError):
            return None  # an unusual frame: the full merge decides
        return replace(outcome, table=table)

    def _merge_partition(
        self,
        existing: pd.DataFrame | None,
        incoming: pd.DataFrame,
        *,
        conflict: str,
        symbol: str,
    ) -> _MergeOutcome:
        """Merge *incoming* into *existing* under the *conflict* policy.

        Three cases, in this order:

        1. **Repeated inside the batch.** The same key twice with the same
           content is one observation: the first copy is kept and the rest are
           counted as duplicates. The same key twice with *different* content
           has no rule that says which copy is right, so neither is stored —
           that is a conflict under every policy.
        2. **Already stored, same content.** The observation is already in the
           lake: nothing is written and the row is counted as a duplicate.
           This is what makes a replayed batch idempotent.
        3. **Already stored, different content.** A conflict. Under
           :data:`CONFLICT_REJECT` the incoming row is refused and the stored
           observation stands; under :data:`CONFLICT_REPLACE` the incoming row
           replaces it and the replacement is announced.
        """
        if incoming is None or incoming.empty:
            base = existing if existing is not None else incoming
            empty = (
                incoming.iloc[0:0]
                if incoming is not None
                else pd.DataFrame(columns=_BASE_COLUMNS)
            )
            return _MergeOutcome(
                merged=base if base is not None else empty,
                to_write=empty,
                refused=empty,
            )

        keys = self._keys(incoming)
        signatures = self._signatures(incoming)
        incoming_provisional = self._provisional_flags(incoming)

        members: dict[tuple, list[int]] = {}
        for pos, key in enumerate(keys):
            members.setdefault(key, []).append(pos)

        keep: list[int] = []
        refused: list[int] = []
        duplicates = 0
        conflicts = 0
        for positions in members.values():
            if len(positions) == 1:
                keep.append(positions[0])
                continue
            if len({signatures[pos] for pos in positions}) == 1:
                keep.append(positions[0])
                duplicates += len(positions) - 1
            else:
                refused.extend(positions)
                conflicts += len(positions)
                log.error(
                    "ParquetStorage: symbol=%s %s appears %d times in the same "
                    "batch with different observations; every copy was refused",
                    symbol, key, len(positions),
                )

        stored: dict[tuple, tuple] = {}
        stored_provisional: dict[tuple, bool] = {}
        if existing is not None and not existing.empty:
            # Only a stored row sharing a timestamp can share a key; walking the
            # whole month in Python made every live bar write slow.
            hit = existing["timestamp"].isin(pd.to_datetime(incoming["timestamp"]))
            near = existing[hit]
            for key, signature in zip(self._keys(near), self._signatures(near)):
                stored.setdefault(key, signature)
            for key, provisional in zip(
                self._keys(near), self._provisional_flags(near)
            ):
                stored_provisional.setdefault(key, provisional)

        write: list[int] = []
        replaced: set[tuple] = set()
        for pos in keep:
            key = keys[pos]
            known = stored.get(key)
            if known is None:
                write.append(pos)
                continue
            incoming_prov = incoming_provisional[pos]
            existing_prov = stored_provisional.get(key, False)
            if existing_prov and not incoming_prov:
                write.append(pos)
                replaced.add(key)
                log.warning(
                    "ParquetStorage: symbol=%s %s provisional row promoted by "
                    "authoritative observation",
                    symbol,
                    key,
                )
                continue
            if known == signatures[pos]:
                duplicates += 1
                continue
            conflicts += 1
            if conflict == CONFLICT_REPLACE:
                write.append(pos)
                replaced.add(key)
                log.error(
                    "ParquetStorage: symbol=%s %s already stored with a different "
                    "observation; the incoming row replaced it (repair authority)",
                    symbol, key,
                )
            else:
                refused.append(pos)
                log.error(
                    "ParquetStorage: symbol=%s %s already stored with a different "
                    "observation; the incoming row was refused",
                    symbol, key,
                )

        to_write = incoming.iloc[write]
        if existing is None or existing.empty:
            merged = to_write
        elif to_write.empty:
            merged = existing
        elif replaced:
            keep_mask = ~hit.to_numpy()
            keep_mask[~keep_mask] = [key not in replaced for key in self._keys(near)]
            merged = pd.concat(
                [existing[keep_mask], to_write], ignore_index=True
            )
        else:
            merged = pd.concat([existing, to_write], ignore_index=True)

        return _MergeOutcome(
            merged=merged,
            to_write=to_write,
            refused=incoming.iloc[sorted(refused)] if refused else incoming.iloc[0:0],
            duplicates=duplicates,
            conflicts=conflicts,
            written=len(to_write),
        )

    def _validate_frame(
        self, df: pd.DataFrame
    ) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, int]]:
        """Split *df* into the rows that may be stored and the rows that may not.

        A row that fails a rule is *refused*, never silently dropped: the
        refusal is quarantined with its reason, so a vendor defect stays
        visible instead of the lake quietly shrinking.

        The rules:

        - prices and volume must be finite (no NaN, no infinity);
        - the OHLC relationship must hold (high >= max(open, close), low <=
          min(open, close), high >= low, prices > 0);
        - volume must be *present*. A reported ``0`` is real data and is
          kept; a volume the source never reported is refused, because
          storing it as ``0`` would claim a number nobody reported;
        - volume must be a non-negative whole number of shares;
        - timestamps must be ordered within a symbol.
        """
        reasons: dict[str, int] = {}
        if df.empty:
            return df, df.assign(reject_reason=pd.Series(dtype="object")), reasons

        numeric = {
            col: pd.to_numeric(df[col], errors="coerce")
            for col in ("open", "high", "low", "close", "volume")
        }

        def _finite(series: pd.Series) -> pd.Series:
            return series.notna() & (series.abs() != float("inf"))

        prices_finite = (
            _finite(numeric["open"])
            & _finite(numeric["high"])
            & _finite(numeric["low"])
            & _finite(numeric["close"])
        )
        volume_present = numeric["volume"].notna()
        volume_finite = _finite(numeric["volume"])
        volume_whole = (numeric["volume"] % 1 == 0) & volume_finite
        volume_in_range = (numeric["volume"] >= 0) & (numeric["volume"] < 2**63)
        ohlc_ok = (
            (numeric["high"] >= numeric["open"])
            & (numeric["high"] >= numeric["close"])
            & (numeric["low"] <= numeric["open"])
            & (numeric["low"] <= numeric["close"])
            & (numeric["high"] >= numeric["low"])
            & (numeric["open"] > 0)
            & (numeric["high"] > 0)
            & (numeric["low"] > 0)
            & (numeric["close"] > 0)
        )

        assigned = pd.Series("", index=df.index, dtype="object")

        def _assign(mask: pd.Series, reason: str) -> None:
            nonlocal assigned
            take = (assigned == "") & mask.fillna(False)
            assigned[take] = reason

        # Order matters: the first rule that fires names the row, so a row
        # with a NaN price is not also reported as an OHLC violation.
        _assign(~prices_finite | (volume_present & ~volume_finite), REASON_NON_FINITE)
        _assign(~volume_present, REASON_VOLUME_MISSING)
        _assign(
            volume_present & volume_finite & (~volume_whole | ~volume_in_range),
            REASON_VOLUME_INVALID,
        )
        _assign(prices_finite & ~ohlc_ok, REASON_OHLC_INVARIANT)

        # Ordering is checked on the rows that survived the value rules: a
        # refused row must not also make the next row look out of order.
        survivors = df[assigned == ""]
        if not survivors.empty:
            unordered = pd.Series(False, index=survivors.index, dtype="bool")
            for _, group in survivors.groupby(["symbol", "timeframe"], sort=False):
                stamps = group["timestamp"]
                backwards = stamps < stamps.shift(1)
                unordered.loc[group.index[backwards.to_numpy()]] = True
            _assign(unordered, REASON_UNORDERED)

        refused_mask = (assigned != "").to_numpy()
        accepted = df[~refused_mask]
        refused = df[refused_mask].copy()
        refused["reject_reason"] = assigned[refused_mask].to_numpy()
        for reason, count in refused["reject_reason"].value_counts().items():
            reasons[str(reason)] = int(count)
        return accepted, refused, reasons

    def _write_atomic(self, df: pd.DataFrame | pa.Table, path: Path) -> None:
        """Write *df* atomically via tmp+replace to avoid torn reads."""
        # thread id in tmp name: two threads upserting the same partition
        # must not collide on the tmp file (pid alone is not enough).
        tmp = (
            path.parent /
            f".tmp-{path.name}.{os.getpid()}.{threading.get_ident()}"
        )
        table = (
            df if isinstance(df, pa.Table)
            else pa.Table.from_pandas(df, preserve_index=False)
        )
        pq.write_table(table, str(tmp), use_dictionary=False)
        # fsync the tmp file before the rename and the parent dir after
        # it (Task 20 item 4): without both, a crash/OS failure can lose
        # the renamed data even though replace() returned — tmp+replace
        # alone only guarantees atomicity, not durability.
        fd = os.open(tmp, os.O_RDWR)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp.replace(path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        except OSError:  # some filesystems refuse directory fsync
            pass
        finally:
            os.close(dir_fd)

    def _write_parquet(
        self,
        df: pd.DataFrame,
        path: Path,
        *,
        conflict: str = CONFLICT_REPLACE,
    ) -> None:
        """Write a DataFrame to parquet (append + dedupe if file exists).

        Uses the same dedup semantics as :meth:`upsert`: for matching
        (symbol, timeframe, timestamp), new data replaces old.

        External callers may use this directly; it remains atomic and dedupes.
        """
        if path.exists():
            # Site 2 of 3. The dedup read goes through the same guarded
            # chokepoint as upsert() and read(): a corrupt file is quarantined
            # and this write replaces it with the incoming rows rather than
            # raising. The file may no longer exist by the time _read_partition
            # gets to it — quarantine moves it — so `path.exists()` is the
            # fast path, not the guard.
            existing_table = self._read_partition(path.parent)
            if existing_table is not None:
                existing = self._as_ingest_frame(existing_table)
                # Same dedup semantics as upsert: new data replaces old for
                # matching (symbol, timeframe, timestamp) keys, and a repeated
                # observation is stored once.
                outcome = self._merge_partition(
                    existing, df, conflict=conflict, symbol="unknown"
                )
                if not outcome.merged.empty:
                    self._write_atomic(outcome.merged, path)
            else:
                self._write_atomic(df, path)
        else:
            self._write_atomic(df, path)

    def _prepare_frame(self, df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
        """Ensure required columns + types for parquet storage.

        Returns the prepared frame and how many rows the session guard
        dropped. The frame is *not* filtered on value rules here: a row that
        fails a validation rule is refused by :meth:`_validate_frame` and
        quarantined with its reason, which is not the same thing as dropping
        it silently. The one thing still dropped here is a bar outside the
        NSE weekday session — that is a known vendor phantom (a whole Sunday
        session, pre-market, post-15:30), not a data defect.
        """
        df = df.copy()  # ponytail: never mutate caller's DataFrame
        for col in _BASE_COLUMNS:
            if col not in df.columns:
                df[col] = None
        df = df[_BASE_COLUMNS + [c for c in df.columns if c not in _BASE_COLUMNS]].copy()
        # Path-traversal guard: this frame never constructed an instrument,
        # so the domain choke point never saw these symbols. Validate every
        # distinct symbol before any partition path is built from it.
        for symbol in df["symbol"].unique():
            validate_path_symbol(symbol)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        # Storage contract is tz-naive IST wall time: CONVERT aware stamps
        # to IST first — stripping alone would store 04:00 for a 04:00Z bar
        # whose IST wall clock is 09:30 (a silent 5h30m corruption).
        if getattr(df["timestamp"].dt, "tz", None) is not None:
            df["timestamp"] = df["timestamp"].dt.tz_convert(IST_ZONE).dt.tz_localize(None)
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        # NOTE: the volume is NOT filled and NOT cast here. A volume the
        # source never reported used to become 0, which is the same value a
        # genuinely reported zero has — the row then claimed a number nobody
        # reported. The missing volume is now refused by _validate_frame, and
        # the surviving rows are cast to int64 there, once they are known to
        # carry a whole, non-negative volume.

        # Root-cause guard: the storage contract is NSE *weekday-session* bars.
        # Brokers occasionally emit phantom rows (a whole weekend session,
        # pre-market 03:45+, post-15:30). Drop them at the write chokepoint so
        # they never persist — read-time stripping alone hid them and made the
        # lake look clean while 0.7% was garbage (2026-02-01 took a phantom
        # Sunday session). See market_session_mask. (Idempotent: already-clean
        # frames pass through untouched.)
        before_session = len(df)
        df = df[market_session_mask(df["timestamp"])].reset_index(drop=True)
        dropped = before_session - len(df)
        if dropped:
            log.warning(
                "ParquetStorage: dropping %d non-session bars "
                "(weekend/pre-post market)",
                dropped,
            )
        return df, dropped

    # ------------------------------------------------------------------ read

    def _read_cold(
        self,
        symbols: list[str] | None = None,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        timeframe: str | None = None,
        strip_post_market: bool = True,
    ) -> pd.DataFrame:
        """Read OHLCV rows from cold Hive partitions only (excluding ``ohlcv_live``)."""
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        start_ts = pd.Timestamp(start) if start is not None else None
        end_ts = pd.Timestamp(end) if end is not None else None
        # Convert tz-aware bounds to naive IST (never strip: 04:30Z is
        # 10:00 IST, and stripping would truncate the window by 5h30m).
        if start_ts is not None and start_ts.tzinfo is not None:
            start_ts = start_ts.tz_convert(IST_ZONE).tz_localize(None)
        if end_ts is not None and end_ts.tzinfo is not None:
            end_ts = end_ts.tz_convert(IST_ZONE).tz_localize(None)

        hive_paths = self._resolve_partitions(symbols, start_ts, end_ts)
        if not hive_paths:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        # Lane 3e: hand the time bounds to the reader, not just to pandas.
        # ``_pushdown_filter`` is None only when the caller gave no bounds at
        # all, which is the case where nothing can be pruned anyway.
        pushdown = self._pushdown_filter(start_ts, end_ts)

        tables = []
        for pdir in hive_paths:
            # Site 3 of 3, and the one the spec describes: a corrupt partition
            # is quarantined and contributes nothing, so the symbol it held
            # comes back as an empty series and the symbols that were fine
            # still come back. This is the read path every call site (chart,
            # scanner, backtest, replay, recovery) shares.
            table = self._read_partition(pdir, filter=pushdown)
            if table is not None and table.num_rows > 0:
                tables.append(table.to_pandas())

        if not tables:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        result = pd.concat(tables, ignore_index=True)
        result["timestamp"] = pd.to_datetime(result["timestamp"])
        if getattr(result["timestamp"].dt, "tz", None) is not None:
            result["timestamp"] = result["timestamp"].dt.tz_convert(IST_ZONE).dt.tz_localize(None)
        if start_ts is not None:
            result = result[result["timestamp"] >= start_ts]
        if end_ts is not None:
            result = result[result["timestamp"] <= end_ts]
        if timeframe is not None:
            result = result[result["timeframe"] == timeframe]
        if strip_post_market:
            # Session rule (weekday + market hours), single-sourced. Sundays /
            # pre-market blocks are not "post-market noise" but they are the
            # same class of phantom; keep stored & served views consistent.
            result = result[market_session_mask(result["timestamp"])]
        return result.sort_values(["symbol", "timestamp"]).reset_index(drop=True)

    def read(
        self,
        symbols: list[str] | None = None,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        timeframe: str | None = None,
        strip_post_market: bool = True,
    ) -> pd.DataFrame:
        """Read OHLCV data with partition pruning, unioning ``ohlcv_live`` deltas.

        Parameters
        ----------
        strip_post_market : bool
            Drop bars outside the 09:15-15:30 IST market session (default
            True). Dhan emits phantom post-market bars up to 20:00; pass
            ``False`` to read the raw stored bars (e.g. for audit).
        """
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        start_ts = pd.Timestamp(start) if start is not None else None
        end_ts = pd.Timestamp(end) if end is not None else None
        if start_ts is not None and start_ts.tzinfo is not None:
            start_ts = start_ts.tz_convert(IST_ZONE).tz_localize(None)
        if end_ts is not None and end_ts.tzinfo is not None:
            end_ts = end_ts.tz_convert(IST_ZONE).tz_localize(None)

        cold_df = self._read_cold(
            symbols=symbols,
            start=start_ts,
            end=end_ts,
            timeframe=timeframe,
            strip_post_market=strip_post_market,
        )

        from tradex_market_data.live_delta import LiveDeltaStore

        live_store = LiveDeltaStore(self._ohlcv_root.parent)
        live_df = live_store.read(
            symbols=symbols,
            start=start_ts.to_pydatetime() if start_ts is not None else None,
            end=end_ts.to_pydatetime() if end_ts is not None else None,
            timeframe=timeframe,
        )
        if not live_df.empty and strip_post_market:
            live_df = live_df[market_session_mask(live_df["timestamp"])]

        if cold_df.empty and live_df.empty:
            return pd.DataFrame(columns=_BASE_COLUMNS)
        if live_df.empty:
            return cold_df
        if cold_df.empty:
            return live_df.sort_values(["symbol", "timestamp"]).reset_index(drop=True)

        result = pd.concat([cold_df, live_df], ignore_index=True)
        result["timestamp"] = pd.to_datetime(result["timestamp"])
        result = result.drop_duplicates(subset=list(_KEY_COLUMNS), keep="last")
        return result.sort_values(["symbol", "timestamp"]).reset_index(drop=True)

    @staticmethod
    def _pushdown_filter(
        start_ts: pd.Timestamp | None,
        end_ts: pd.Timestamp | None,
    ) -> pc.Expression | None:
        """Build the timestamp predicate handed to the parquet reader.

        Returns ``None`` when neither bound is set, which signals "read
        everything" — the same signal ``read()``'s own Python filters take
        from an absent bound, so the two cannot disagree.

        The bounds deliberately mirror the comparison ``read()`` applies
        itself: the lower bound closes to ``>=`` and the upper to ``<=``, both
        inclusive. Every row the predicate admits is one the caller may keep,
        so it can only make the read *superset-shaped*; it can never drop a row
        the caller wanted. That is what makes the pushdown safe to leave on by
        default rather than behind a flag, and it is also why the caller's own
        filters are still applied afterwards — the predicate widens nothing,
        and the row groups it leaves in can straddle the requested edge.

        Both bounds are sent even though the Hive partition walk has already
        narrowed to the month: inside one month file a request for the last
        week still spans every row group, and that is the case where pruning
        pays.
        """
        terms: list[pc.Expression] = []
        if start_ts is not None:
            terms.append(pc.field(_TIMESTAMP_COLUMN) >= pa.scalar(start_ts))
        if end_ts is not None:
            terms.append(pc.field(_TIMESTAMP_COLUMN) <= pa.scalar(end_ts))
        if not terms:
            return None
        expr = terms[0]
        for term in terms[1:]:
            expr = expr & term
        return expr

    def _assert_inside_root(self, path: Path) -> Path:
        """Return *path* if it resolves inside the ohlcv root, else raise.

        Defense in depth behind ``validate_path_symbol``: also catches a
        symlinked partition dir inside the lake that points outside it.
        """
        if not path.resolve().is_relative_to(self._ohlcv_root.resolve()):
            raise ValueError(f"Partition path escapes datalake root: {path}")
        return path

    def _resolve_partitions(
        self,
        symbols: list[str] | None,
        start_ts: pd.Timestamp | None,
        end_ts: pd.Timestamp | None,
    ) -> list[Path]:
        """Resolve which Hive partition dirs to scan."""
        hive_paths: list[Path] = []
        if start_ts is not None and end_ts is not None:
            for sym in symbols or self._all_symbols():
                validate_path_symbol(sym)
                for period in pd.period_range(start=start_ts, end=end_ts, freq="M"):
                    pdir = self._assert_inside_root(
                        self._ohlcv_root
                        / f"symbol={sym}"
                        / f"year={period.year}"
                        / f"month={period.month:02d}"
                    )
                    if pdir.exists():
                        hive_paths.append(pdir)
        elif symbols is not None:
            for sym in symbols:
                validate_path_symbol(sym)
                sym_dir = self._assert_inside_root(self._ohlcv_root / f"symbol={sym}")
                if sym_dir.exists():
                    hive_paths.extend(p for p in sym_dir.rglob("month=*") if p.is_dir())
        else:
            hive_paths = [
                self._assert_inside_root(p) for p in self._ohlcv_root.rglob("month=*")
            ]
        return hive_paths

    # ------------------------------------------------------------------ metadata

    def symbols(self) -> list[str]:
        """All symbols present in the store."""
        return self._all_symbols()

    def symbol_exchanges(self, symbols: list[str]) -> list[tuple[str, str]]:
        """Distinct ``(symbol, exchange)`` pairs recorded for *symbols*.

        Reads only the ``symbol``/``exchange`` columns of each symbol's newest
        partition (through the quarantine chokepoint) instead of
        materialising every bar — the chart symbol type-ahead needs
        attribution, not history, and a full ``read()`` of the no-needle
        symbol set took minutes on a populated lake. Pairs may repeat
        across partitions; callers dedup. Corrupt partitions contribute
        nothing, exactly as in ``read()``.
        """
        if not symbols:
            return []
        pairs: list[tuple[str, str]] = []
        # One partition per symbol, the newest: a symbol's exchange does not
        # change month to month, and reading all of them took 77s on 27k files.
        newest: dict[Path, Path] = {}
        for pdir in self._resolve_partitions(symbols, None, None):
            sym_dir = pdir.parent.parent
            if sym_dir not in newest or pdir > newest[sym_dir]:
                newest[sym_dir] = pdir
        for pdir in newest.values():
            table = self._read_partition(
                pdir, columns=["symbol", "exchange"]
            )
            if table is None or table.num_rows == 0:
                continue
            frame = table.to_pandas()
            pairs.extend(
                (str(s), str(e))
                for s, e in zip(frame["symbol"], frame["exchange"], strict=True)
                if e is not None and str(e) != ""
            )
        return pairs

    def last_close(self, symbol: str) -> tuple[datetime, float] | None:
        """The newest stored bar's ``(timestamp, close)``, or ``None``."""
        bounds = self.date_range(symbol)
        if bounds is None:
            return None
        frame = self.read(symbols=[symbol], start=bounds[1], end=bounds[1])
        if frame.empty:
            return None
        return bounds[1], float(frame["close"].iloc[-1])

    def _all_symbols(self) -> list[str]:
        if not self._ohlcv_root.exists():
            return []
        return sorted(
            p.name.split("=", 1)[1]
            for p in self._ohlcv_root.iterdir()
            if p.is_dir() and p.name.startswith("symbol=")
        )

    def date_range(
        self, symbol: str, timeframe: str | None = None
    ) -> tuple[datetime, datetime] | None:
        """Min/max timestamp for a symbol.

        Reads only the extreme month partitions, walking inward from both
        ends until a partition carries a row that survives the same filters
        ``read()`` applies (timeframe equality, then the session mask), so
        the result — including ``None`` for an empty symbol and quarantine
        of a corrupt extreme partition — is identical to the former
        full-history ``read()``. Parquet row-group statistics were rejected
        for this: they cannot express the timeframe/session filters, so
        they would change which rows bound the range.
        """
        validate_path_symbol(symbol)
        sym_dir = self._assert_inside_root(self._ohlcv_root / f"symbol={symbol}")
        if not sym_dir.exists():
            return None

        def _partition_key(path: Path) -> tuple[int, int, str]:
            year = month = 0
            for part in path.parts:
                try:
                    if part.startswith("year="):
                        year = int(part[5:])
                    elif part.startswith("month="):
                        month = int(part[6:])
                except ValueError:
                    pass  # a malformed segment sorts first, as read() would scan it
            return year, month, str(path)

        partitions = sorted(
            (self._assert_inside_root(p) for p in sym_dir.rglob("month=*") if p.is_dir()),
            key=_partition_key,
        )
        if not partitions:
            return None

        def _matching_stamps(partition_dir: Path) -> pd.Series | None:
            table = self._read_partition(partition_dir)
            if table is None or table.num_rows == 0:
                return None
            df = table.to_pandas()
            stamps = pd.to_datetime(df["timestamp"])
            if getattr(stamps.dt, "tz", None) is not None:
                stamps = stamps.dt.tz_convert(IST_ZONE).dt.tz_localize(None)
            if timeframe is not None:
                stamps = stamps[df["timeframe"] == timeframe]
            stamps = stamps[market_session_mask(stamps)]
            return stamps if not stamps.empty else None

        first_stamps: pd.Series | None = None
        lo = None
        first_idx = len(partitions) - 1
        for idx, partition_dir in enumerate(partitions):
            first_stamps = _matching_stamps(partition_dir)
            if first_stamps is not None:
                lo = first_stamps.min()
                first_idx = idx
                break
        if lo is None or first_stamps is None:
            return None

        hi = None
        for idx in range(len(partitions) - 1, first_idx - 1, -1):
            if idx == first_idx:
                hi = first_stamps.max()
                break
            stamps = _matching_stamps(partitions[idx])
            if stamps is not None:
                hi = stamps.max()
                break
        if hi is None:  # pragma: no cover - first partition already matched
            return None
        return lo, hi

    def clear(self) -> None:
        """Wipe all stored data."""
        with lake_lock(self._ohlcv_root.parent):
            if self._ohlcv_root.exists():
                shutil.rmtree(self._ohlcv_root)
            self._ohlcv_root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------- DuckDB integration

    def duckdb_scan(self, con, *, start=None, end=None) -> str:
        """Register a DuckDB view over the parquet store.

        Usage::

            import duckdb
            store = ParquetStorage("data/")
            con = duckdb.connect()
            store.duckdb_scan(con)
            con.execute("SELECT * FROM ohlcv WHERE symbol='RELIANCE'").fetchdf()
        """
        path_pattern = str(self._ohlcv_root / "**" / "data.parquet")
        if start is None and end is None:
            now = pd.Timestamp.now()
            start = now - pd.Timedelta(minutes=1)
            end = now
        where = ""
        if start is not None or end is not None:
            parts = []
            if start is not None:
                ts_val = pd.Timestamp(start)
                if ts_val.tzinfo is not None:
                    ts_val = ts_val.tz_convert(IST_ZONE).tz_localize(None)
                parts.append(f"timestamp >= TIMESTAMP '{ts_val.strftime('%Y-%m-%d %H:%M:%S')}'")
            if end is not None:
                ts_val = pd.Timestamp(end)
                if ts_val.tzinfo is not None:
                    ts_val = ts_val.tz_convert(IST_ZONE).tz_localize(None)
                parts.append(f"timestamp <= TIMESTAMP '{ts_val.strftime('%Y-%m-%d %H:%M:%S')}'")
            where = " WHERE " + " AND ".join(parts)
        con.execute(
            f"CREATE OR REPLACE VIEW ohlcv AS "
            f"SELECT *, CAST(timestamp AS TIMESTAMP) AS ts "
            f"FROM parquet_scan('{path_pattern}', hive_partitioning=True){where}"
        )
        return "ohlcv"


__all__ = [
    "CONFLICT_REJECT",
    "CONFLICT_REPLACE",
    "REASON_CONFLICT",
    "REASON_NON_FINITE",
    "REASON_OHLC_INVARIANT",
    "REASON_UNORDERED",
    "REASON_VOLUME_INVALID",
    "REASON_VOLUME_MISSING",
    "ConflictingObservationError",
    "IngestReport",
    "IngestionError",
    "ParquetStorage",
]
