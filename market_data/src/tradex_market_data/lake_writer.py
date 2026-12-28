"""LakeWriter — the single lake-writing policy surface (W1B).

One writer, one conflict policy. Every lake write that is not a documented
repair goes through here (or through ``SyncService``, which applies the same
rule): the cross-process ``lake_lock`` is held, and same-key observations
that disagree with what is stored are refused under ``CONFLICT_REJECT`` —
never silently replaced. A store that cannot express the conflict policy is
refused loudly (``TypeError``) before any write, closing the old
duck-typed fallback in ``SyncService._upsert`` that warned and replaced.

The one exception is ``reconcile``: it carries an explicit
``repair_authority`` parameter (I3) — the documented opt-in under which
stored days may be replaced with ``CONFLICT_REPLACE``. Everything else
that takes bars from outside is reject-only ingestion. ``rescale`` takes none:
it moves the stored bars themselves to a new price level.

T3 ops live here beside the T8 sync ops: ``clean_phantom``,
``rename_symbol``, ``reconcile``, ``backfill`` and the read-only ``stats``.
They replace the deleted ``trading/scripts/{clean_datalake,rename_symbol,
reconcile_bars,backfill_parquet,datalake_stats}.py``; ``cli_lake`` exposes
them (and the audit, which needs broker adapters market_data may not
import) as CLI subcommands.
"""

from __future__ import annotations

import inspect
import logging
import math
import shutil
import tempfile
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from tradex_domain.value_objects import InstrumentId, validate_path_symbol

from tradex_market_data import paths as _paths
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.parquet_storage import (
    CONFLICT_REJECT,
    ParquetStorage,
    market_session_mask,
)
from tradex_market_data.paths import lake_lock

log = logging.getLogger(__name__)


@dataclass
class CleanReport:
    """What one phantom-clean pass did (counts over every scanned file)."""

    files: int = 0
    bars_before: int = 0
    bars_after: int = 0

    @property
    def removed(self) -> int:
        return self.bars_before - self.bars_after


@dataclass
class RenameReport:
    """What one symbol rename did."""

    old: str = ""
    new: str = ""
    files_moved: int = 0
    rows_moved: int = 0
    dry_run: bool = False


@dataclass
class RescaleReport:
    """What one rescale did, or would do when ``backup`` is None."""

    symbol: str
    files: int
    rows: int
    days: int
    close_before: float
    open_after: float
    backup: Path | None = None


def _require_conflict_policy(store: Any) -> Any:
    """Return ``store.upsert`` if it can take ``conflict=``, else raise.

    The refusal happens *before* the store is called: falling back to a
    bare ``upsert(df)`` would silently replace stored observations, which
    is exactly the defect the ingestion contract exists to close.
    """
    upsert = store.upsert
    try:
        params = inspect.signature(upsert).parameters
    except (TypeError, ValueError):  # pragma: no cover — exotic callables
        params = {}
    accepts = "conflict" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if not accepts:
        raise TypeError(
            f"store {type(store).__name__} does not accept a conflict= "
            "parameter; refusing to fall back to silent REPLACE — "
            "CONFLICT_REJECT is the only ingestion policy"
        )
    return upsert


class LakeWriter:
    """Write surface for the datalake: OHLCV upserts and the T8 sync ops."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        store: Any | None = None,
        broker: Any | None = None,
        fundamentals_store: FundamentalsStore | None = None,
    ) -> None:
        # Attribute lookup (not a bound import) so a patched
        # ``paths.datalake_root`` — tests, call-time env — is honoured.
        self._root = Path(root) if root is not None else Path(_paths.datalake_root())
        self._store = store
        self._broker = broker
        self._fundamentals_store = fundamentals_store

    @property
    def root(self) -> Path:
        return self._root

    @property
    def store(self) -> ParquetStorage:
        if self._store is None:
            self._store = ParquetStorage(self._root)
        return self._store

    @property
    def fundamentals_store(self) -> FundamentalsStore:
        if self._fundamentals_store is None:
            self._fundamentals_store = FundamentalsStore(self._root / "fundamentals")
        return self._fundamentals_store

    def upsert(self, df: pd.DataFrame) -> int:
        """Ingest *df* under CONFLICT_REJECT, under the lake lock.

        A same-key observation that disagrees with the stored one is
        refused and ``ConflictingObservationError`` propagates; the stored
        observation stands.
        """
        upsert = _require_conflict_policy(self.store)
        with lake_lock(self._root):
            return upsert(df, conflict=CONFLICT_REJECT)

    def rewrite_parquet(self, path: Path, df: pd.DataFrame) -> None:
        """Atomically rewrite one partition file (tmp+replace+fsync).

        The write-site discipline lives in ``ParquetStorage._write_atomic``;
        this is the routed path for the universe-sync migration rewrite,
        which used to call ``df.to_parquet`` itself (W1B T8).
        """
        store = self.store
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with lake_lock(self._root):
            store._write_atomic(df, path)  # noqa: SLF001 — same package

    # --------------------------------------------------------------- T8 ops

    def sync_universe(
        self,
        universe_name: str = "nifty500",
        *,
        broker: Any | None = None,
        csv_dir: Path | None = None,
        skip_rename: bool = False,
        skip_retry: bool = False,
        dry_run: bool = False,
        start: Any = None,
        end: Any = None,
    ):
        """Universe alignment as a LakeWriter op (was ``sync_universe.py``).

        ``dry_run=True`` is pure: it returns the diff and writes nothing —
        no archive, no metadata (the old script's dry-run moved files).
        """
        from tradex_market_data.universe_sync import UniverseSyncManager

        manager = UniverseSyncManager(
            broker if broker is not None else self._broker,
            self.store,
            csv_dir=csv_dir,
            datalake_root=self._root,
        )
        if dry_run:
            return manager.diff_universe(universe_name)
        return manager.sync_all(
            universe_name,
            skip_rename=skip_rename,
            skip_retry=skip_retry,
            start=start,
            end=end,
        )

    def sync_fundamentals(
        self,
        ids: Sequence[InstrumentId],
        *,
        providers: Sequence[Any] | None = None,
        dry_run: bool = False,
    ) -> int:
        """Fundamentals backfill as a LakeWriter op (was ``sync_fundamentals.py``).

        Returns rows written; ``0`` with a non-empty id list is the
        total-outage signature a CLI maps to a failing exit. ``dry_run``
        fetches and writes nothing and returns ``0``.
        """
        from tradex_market_data.fundamentals.sync import SyncFundamentalsService

        if dry_run:
            return 0
        if providers is None:
            from tradex_market_data.fundamentals.providers import build_providers

            providers = build_providers()
        # No outer lake_lock, as in ``backfill``: the store locks per upsert.
        return SyncFundamentalsService(self.fundamentals_store, providers).sync(ids)

    # --------------------------------------------------------------- T3 ops

    def clean_phantom(
        self,
        symbols: Sequence[str] | None = None,
        *,
        dry_run: bool = False,
    ) -> CleanReport:
        """Strip phantom (non-session) bars from partitions (was clean_datalake.py).

        Rewrites go through ``rewrite_parquet`` (writer lock + atomic
        tmp+replace) — the script wrote ``pq.write_table`` in place.
        ``dry_run`` counts only.
        """
        report = CleanReport()
        ohlcv = self._root if self._root.name == "ohlcv" else self._root / "ohlcv"
        if symbols:
            for sym in symbols:
                validate_path_symbol(sym)
            files = [
                p for sym in symbols
                for p in sorted((ohlcv / f"symbol={sym}").rglob("data.parquet"))
            ]
        else:
            files = sorted(ohlcv.rglob("data.parquet"))
        report.files = len(files)
        with lake_lock(self._root):
            for path in files:
                df = pd.read_parquet(path)
                before = len(df)
                report.bars_before += before
                if df.empty or "timestamp" not in df.columns:
                    report.bars_after += before
                    continue
                df["timestamp"] = pd.to_datetime(df["timestamp"])
                cleaned = df[market_session_mask(df["timestamp"])]
                report.bars_after += len(cleaned)
                if not dry_run and len(cleaned) != before:
                    self.rewrite_parquet(path, cleaned)
        return report

    def rename_symbol(
        self, old: str, new: str, *, dry_run: bool = False
    ) -> RenameReport:
        """Rename a symbol's Hive partition, relabelling rows (was rename_symbol.py).

        Both names are validated before any path is built (the pass ends in
        ``rmtree`` of the source). Refuses an existing target — never merges.
        """
        src, dst = old.strip().upper(), new.strip().upper()
        validate_path_symbol(src)
        validate_path_symbol(dst)
        report = RenameReport(old=src, new=dst, dry_run=dry_run)
        if src == dst:
            return report
        ohlcv = self._root / "ohlcv"
        src_dir = ohlcv / f"symbol={src}"
        dst_dir = ohlcv / f"symbol={dst}"
        if not src_dir.exists():
            raise FileNotFoundError(f"missing {src_dir}")
        if dst_dir.exists():
            raise FileExistsError(
                f"target exists {dst_dir} — refuse to merge; move or delete first"
            )
        files = sorted(src_dir.rglob("*.parquet"))
        report.files_moved = len(files)
        if dry_run:
            report.rows_moved = sum(len(pd.read_parquet(fp)) for fp in files)
            return report
        with lake_lock(self._root):
            for fp in files:
                rel = fp.relative_to(src_dir)
                out = dst_dir / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                df = pd.read_parquet(fp)
                if "symbol" in df.columns:
                    df["symbol"] = dst
                report.rows_moved += len(df)
                self.rewrite_parquet(out, df)
            shutil.rmtree(src_dir)
        return report

    def rescale(
        self, symbol: str, *, before: date, ratio: float, apply: bool = False
    ) -> RescaleReport:
        """Move bars before *before* to the price level a split or bonus set.

        *ratio* is old price / new price, 20 for a 20-for-1 split: prices are
        divided by it and volumes multiplied. Refused unless the stored prices
        step by about *ratio* at *before*, which also refuses a second run.
        """
        sym = symbol.strip().upper()
        validate_path_symbol(sym)
        if not math.isfinite(ratio) or ratio <= 0 or ratio == 1:
            raise ValueError(f"ratio must be a positive number other than 1, got {ratio}")
        src_dir = self._root / "ohlcv" / f"symbol={sym}"
        if not src_dir.exists():
            raise FileNotFoundError(f"missing {src_dir}")
        cutoff = pd.Timestamp(before)
        # One lock from read to swap, or a bar stored in between would be lost.
        with lake_lock(self._root) if apply else nullcontext():
            frames = {p: pd.read_parquet(p) for p in sorted(src_dir.rglob("*.parquet"))}
            bars = pd.concat(
                [df[["timestamp", "open", "close"]] for df in frames.values()]
            ).sort_values("timestamp")
            old = bars[bars["timestamp"] < cutoff]
            new = bars[bars["timestamp"] >= cutoff]
            if old.empty or new.empty:
                raise ValueError(f"{sym} needs stored bars on both sides of {before}")
            touched = [p for p, df in frames.items() if (df["timestamp"] < cutoff).any()]
            report = RescaleReport(
                symbol=sym, files=len(touched), rows=len(old),
                days=old["timestamp"].dt.normalize().nunique(),
                close_before=float(old["close"].iloc[-1]),
                open_after=float(new["open"].iloc[0]),
            )
            step = report.close_before / report.open_after
            # 0.8..1.25 is a real overnight move at NSE's widest (20%) band on top
            # of the split; "nearer ratio than 1" is what refuses a small one twice.
            if not (
                0.8 <= step / ratio <= 1.25
                and abs(math.log(step / ratio)) < abs(math.log(step))
            ):
                raise ValueError(
                    f"{sym} closed at {report.close_before:g} before {before} and opened at "
                    f"{report.open_after:g}: a step of {step:.4g} does not look like {ratio:g}. "
                    "Wrong date or ratio, or already rescaled"
                )
            if not apply:
                return report

            # Outside ohlcv/, where every reader would count it as history.
            backups = self._root / "rescale_backup"
            backup = backups / f"symbol={sym}.before-{before}"
            if backup.exists():
                raise FileExistsError(f"backup exists {backup}: move it away first")
            backups.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=backups) as tmp:
                staged = Path(tmp) / src_dir.name
                shutil.copytree(src_dir, staged)
                for path in touched:
                    df = frames[path]
                    rows = df["timestamp"] < cutoff
                    df.loc[rows, ["open", "high", "low", "close"]] /= ratio
                    df.loc[rows, "volume"] = (
                        (df.loc[rows, "volume"] * ratio).round().astype(df["volume"].dtype)
                    )
                    self.rewrite_parquet(staged / path.relative_to(src_dir), df)
                src_dir.rename(backup)
                try:
                    staged.rename(src_dir)
                except OSError:
                    backup.rename(src_dir)
                    raise
            report.backup = backup
        return report

    def reconcile(
        self,
        symbols: Sequence[str],
        *,
        apply: bool = False,
        broker: Any | None = None,
        repair_authority: bool = False,
        start: Any = None,
        end: Any = None,
        tol: float | None = None,
        min_coverage: float | None = None,
        min_bars: int | None = None,
        window_days: int | None = None,
    ):
        """Reconcile stored days against the broker (was reconcile_bars.py).

        ``apply=True`` requires ``repair_authority=True`` (I3) — see
        ``tradex_market_data.reconcile.reconcile_symbol``.
        """
        from tradex_market_data import reconcile as reconcile_mod

        broker = broker if broker is not None else self._broker
        if broker is None:
            raise ValueError("reconcile needs a broker (current or explicit)")
        reports = []
        for symbol in symbols:
            span = reconcile_mod.lake_span(self.store, symbol)
            if span is None:
                reports.append(reconcile_mod.SymbolReport(symbol=symbol))
                continue
            reports.append(reconcile_mod.reconcile_symbol(
                self.store, broker, symbol,
                start=start or span[0], end=end or span[1],
                tol=reconcile_mod.DEFAULT_TOL if tol is None else tol,
                min_coverage=(
                    reconcile_mod.DEFAULT_MIN_COVERAGE
                    if min_coverage is None else min_coverage
                ),
                min_bars=reconcile_mod.DEFAULT_MIN_BARS if min_bars is None else min_bars,
                window_days=(
                    reconcile_mod.DEFAULT_WINDOW_DAYS
                    if window_days is None else window_days
                ),
                apply=apply, repair_authority=repair_authority,
            ))
        return reconcile_mod.ReconcileReport(reports=reports)

    def backfill(
        self,
        *,
        brokers: dict[str, Any],
        instruments: Sequence[Any],
        start: Any,
        end: Any,
        timeframe: str = "1m",
        batch_size: int = 20,
        max_workers: int = 4,
        skip_existing: bool = False,
        min_gap_stamps: int = 15,
    ):
        """Backfill history from ``brokers`` (was backfill_parquet.py)."""
        from tradex_market_data.backfill import run_backfill

        # No outer lake_lock: ``store.upsert`` takes it per write. Holding it
        # across the network fetches made the live per-minute flush wait for
        # the whole backfill and drop bars once its queue filled.
        return run_backfill(
            self.store, brokers, list(instruments),
            start=start, end=end, timeframe=timeframe,
            batch_size=batch_size, max_workers=max_workers,
            skip_existing=skip_existing, min_gap_stamps=min_gap_stamps,
        )

    def stats(self) -> dict[str, Any]:
        """Read-only coverage report over this lake (was datalake_stats.py)."""
        from tradex_market_data.lake_stats import measure

        return measure(self._root)


__all__ = ["CleanReport", "LakeWriter", "RenameReport", "RescaleReport"]
