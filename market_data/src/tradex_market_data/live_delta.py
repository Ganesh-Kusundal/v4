"""Write-once live minute Parquet delta layer (``ohlcv_live``) + EOD compaction.

Layout: ``<data_root>/ohlcv_live/date=YYYY-MM-DD/minute=HHMM.parquet``

During market hours, each closed 1-minute bar flush writes one immutable
Parquet file containing all symbols for that minute (1 ``fsync``/min instead
of rewriting ~500 monthly Hive partition files every minute). Readers union
``ohlcv_live`` transparently with cold ``ohlcv`` monthly Parquet files, and
EOD compaction moves uncompacted days into :class:`ParquetStorage` before
removing the compacted delta files.

This module uses ``pyarrow`` + ``pandas`` only (never ``duckdb``), matching
:mod:`tradex_market_data.parquet_storage`.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from tradex_domain.timezones import IST_ZONE

from tradex_market_data.paths import lake_lock, store_lake_root

if TYPE_CHECKING:  # pragma: no cover — import cycle avoidance only
    from tradex_market_data.parquet_storage import ParquetStorage

log = logging.getLogger(__name__)

_BASE_COLUMNS = [
    "symbol", "exchange", "kind", "timeframe", "timestamp",
    "open", "high", "low", "close", "volume",
]
_KEY_COLUMNS = ["symbol", "timeframe", "timestamp"]
_NUMERIC_COLUMNS = ("open", "high", "low", "close", "volume")
_CORRUPT_FILE_ERRORS: tuple[type[BaseException], ...] = (
    pa.ArrowInvalid,
    pa.ArrowNotImplementedError,
    pa.ArrowTypeError,
    pa.ArrowSerializationError,
)


def _to_ist_naive_series(series: pd.Series) -> pd.Series:
    ts = pd.to_datetime(series)
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_convert(IST_ZONE).dt.tz_localize(None)
    return ts


def _to_ist_naive_timestamp(value: datetime | date | str) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert(IST_ZONE).tz_localize(None)
    return ts


def _to_date(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _to_ist_naive_timestamp(value).date()
    if isinstance(value, date):
        return value
    return _to_ist_naive_timestamp(value).date()


def _normalize_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in _BASE_COLUMNS:
        if col not in out.columns:
            out[col] = None
    ordered = _BASE_COLUMNS + [c for c in out.columns if c not in _BASE_COLUMNS]
    out = out[ordered].copy()
    out["timestamp"] = _to_ist_naive_series(out["timestamp"])
    for col in _NUMERIC_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    vol = out["volume"]
    if not vol.empty and vol.notna().all() and ((vol.abs() != float("inf")).all()):
        if ((vol % 1) == 0).all() and (vol >= 0).all() and (vol < 2**63).all():
            out["volume"] = vol.astype("int64")
    return out


def _write_atomic(table: pa.Table, path: Path) -> None:
    """Write *table* atomically via tmp + fsync + replace + parent dir fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{path.name}.{os.getpid()}.{threading.get_ident()}"
    try:
        pq.write_table(table, str(tmp), use_dictionary=False)
        fd = os.open(tmp, os.O_RDWR)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    except OSError:  # some filesystems refuse directory fsync
        pass
    finally:
        os.close(dir_fd)


def _read_parquet_safe(path: Path) -> pa.Table | None:
    """Read one delta file via a single open handle; skip vanished files."""
    try:
        with pa.OSFile(str(path)) as source:
            return pq.ParquetFile(source).read()
    except FileNotFoundError:
        return None
    except _CORRUPT_FILE_ERRORS as exc:
        log.warning("live_delta: skipping corrupt delta file %s (%s)", path, exc)
        return None


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns


class LiveDeltaStore:
    """Write-once per-minute Parquet store under ``<data_root>/ohlcv_live``."""

    _file_locks: dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, data_root: Path | str) -> None:
        self.data_root = Path(data_root)
        self._live_root = self.data_root / "ohlcv_live"

    @classmethod
    def _get_lock(cls, key: str) -> threading.Lock:
        with cls._locks_guard:
            lock = cls._file_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._file_locks[key] = lock
            return lock

    def append_minute(self, df: pd.DataFrame) -> int:
        """Write incoming bars grouped by ``(date, minute)`` atomically.

        If a minute file already exists, merges existing and incoming rows with
        dedupe on ``(symbol, timeframe, timestamp)`` keeping the latest row and
        replaces the file atomically.
        """
        if df is None or df.empty:
            return 0
        norm = _normalize_frame(df)
        day_keys = norm["timestamp"].dt.strftime("%Y-%m-%d")
        min_keys = norm["timestamp"].dt.strftime("%H%M")
        written = 0

        for (day_str, hhmm_str), grp in norm.groupby(
            [day_keys, min_keys], sort=True
        ):
            target = (
                self._live_root
                / f"date={day_str}"
                / f"minute={hhmm_str}.parquet"
            )
            lock_key = str(target.resolve(strict=False))
            with self._get_lock(lock_key):
                merged = grp
                if target.exists():
                    existing_table = _read_parquet_safe(target)
                    if existing_table is not None and existing_table.num_rows > 0:
                        existing_df = _normalize_frame(existing_table.to_pandas())
                        combined = pd.concat([existing_df, grp], ignore_index=True)
                        combined = combined.drop_duplicates(
                            subset=_KEY_COLUMNS, keep="last"
                        )
                        merged = combined
                merged = merged.sort_values(["symbol", "timeframe", "timestamp"]).reset_index(
                    drop=True
                )
                merged = _normalize_frame(merged)
                table = pa.Table.from_pandas(merged, preserve_index=False)
                _write_atomic(table, target)
            written += len(grp)
        return written

    def delta_files(
        self,
        start: date | None = None,
        end: date | None = None,
    ) -> list[Path]:
        """Return sorted minute Parquet files whose date overlaps ``[start, end]``."""
        if not self._live_root.is_dir():
            return []
        start_d = _to_date(start)
        end_d = _to_date(end)
        files: list[Path] = []
        for entry in sorted(self._live_root.glob("date=*")):
            if not entry.is_dir():
                continue
            try:
                day = date.fromisoformat(entry.name.split("=", 1)[1])
            except ValueError:
                continue
            if start_d is not None and day < start_d:
                continue
            if end_d is not None and day > end_d:
                continue
            files.extend(
                sorted(p for p in entry.glob("minute=*.parquet") if p.is_file())
            )
        return sorted(files)

    def uncompacted_days(self) -> list[date]:
        """Return sorted dates that still have at least one minute delta file."""
        if not self._live_root.is_dir():
            return []
        days: list[date] = []
        for entry in sorted(self._live_root.glob("date=*")):
            if not entry.is_dir():
                continue
            try:
                day = date.fromisoformat(entry.name.split("=", 1)[1])
            except ValueError:
                continue
            if any(p.is_file() for p in entry.glob("minute=*.parquet")):
                days.append(day)
        return sorted(days)

    def read(
        self,
        symbols: Sequence[str] | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        timeframe: str | None = None,
    ) -> pd.DataFrame:
        """Read and dedupe live delta rows matching the requested filters."""
        if symbols is not None and len(symbols) == 0:
            return pd.DataFrame(columns=_BASE_COLUMNS)
        start_ts = _to_ist_naive_timestamp(start) if start is not None else None
        end_ts = _to_ist_naive_timestamp(end) if end is not None else None
        files = self.delta_files(
            start_ts.date() if start_ts is not None else None,
            end_ts.date() if end_ts is not None else None,
        )
        if not files:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        frames: list[pd.DataFrame] = []
        for path in files:
            table = _read_parquet_safe(path)
            if table is not None and table.num_rows > 0:
                frames.append(table.to_pandas())
        if not frames:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        df = _normalize_frame(pd.concat(frames, ignore_index=True))
        if symbols is not None:
            symbol_set = set(symbols)
            df = df[df["symbol"].isin(symbol_set)]
        if start_ts is not None:
            df = df[df["timestamp"] >= start_ts]
        if end_ts is not None:
            df = df[df["timestamp"] <= end_ts]
        if timeframe is not None:
            df = df[df["timeframe"] == timeframe]
        if df.empty:
            return pd.DataFrame(columns=_BASE_COLUMNS)

        df = df.drop_duplicates(subset=_KEY_COLUMNS, keep="last")
        return df.sort_values(["symbol", "timestamp"]).reset_index(drop=True)

    @staticmethod
    def _drop_shadowed_provisional(
        df: pd.DataFrame, storage: ParquetStorage
    ) -> pd.DataFrame:
        """Do not overwrite authoritative cold bars with provisional live bars."""
        if "provisional" not in df.columns or not df["provisional"].eq(True).any():
            return df
        cold_reader = getattr(storage, "_read_cold", None)
        if cold_reader is None:
            return df
        cold = cold_reader(
            symbols=sorted(set(df["symbol"].astype(str))),
            start=df["timestamp"].min(),
            end=df["timestamp"].max(),
            strip_post_market=False,
        )
        if cold.empty:
            return df
        if "provisional" in cold.columns:
            auth = cold[cold["provisional"].ne(True)]
        else:
            auth = cold
        if auth.empty:
            return df
        auth_keys = set(
            zip(
                auth["symbol"],
                auth["timeframe"],
                _to_ist_naive_series(auth["timestamp"]),
                strict=True,
            )
        )
        df_keys = zip(
            df["symbol"],
            df["timeframe"],
            _to_ist_naive_series(df["timestamp"]),
            strict=True,
        )
        drop_mask = [
            bool(is_prov) and key in auth_keys
            for is_prov, key in zip(df["provisional"].eq(True), df_keys, strict=True)
        ]
        return df[~pd.Series(drop_mask, index=df.index)].reset_index(drop=True)

    def compact_day(self, storage: ParquetStorage, day: date) -> int:
        """Upsert *day*'s delta files into cold *storage* and delete compacted files."""
        day_dir = self._live_root / f"date={day.isoformat()}"
        if not day_dir.is_dir():
            return 0
        files = sorted(p for p in day_dir.glob("minute=*.parquet") if p.is_file())
        if not files:
            try:
                day_dir.rmdir()
            except OSError:
                pass
            return 0

        snapshots: list[tuple[Path, tuple[int, int] | None]] = []
        frames: list[pd.DataFrame] = []
        for path in files:
            stamp = _file_stamp(path)
            table = _read_parquet_safe(path)
            snapshots.append((path, stamp))
            if table is not None and table.num_rows > 0:
                frames.append(table.to_pandas())

        written = 0
        if frames:
            combined = _normalize_frame(pd.concat(frames, ignore_index=True))
            combined = combined.drop_duplicates(subset=_KEY_COLUMNS, keep="last")
            # ParquetStorage._validate_frame enforces ordered timestamps per (symbol, timeframe).
            combined = combined.sort_values(
                ["symbol", "timeframe", "timestamp"]
            ).reset_index(drop=True)
            lock_root = store_lake_root(storage)
            lock_ctx = lake_lock(lock_root) if lock_root is not None else nullcontext()
            with lock_ctx:
                to_upsert = self._drop_shadowed_provisional(combined, storage)
                if not to_upsert.empty:
                    written = int(storage.upsert(to_upsert))

        for path, old_stamp in snapshots:
            lock_key = str(path.resolve(strict=False))
            with self._get_lock(lock_key):
                if old_stamp is not None and _file_stamp(path) != old_stamp:
                    continue  # concurrently updated after our read; keep for next compaction
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(
                        "live_delta: could not remove compacted file %s: %s",
                        path,
                        exc,
                    )

        try:
            day_dir.rmdir()
        except OSError:
            pass
        return written


__all__ = ["LiveDeltaStore"]
