"""Standalone small-parquet store for fundamentals snapshots.

Not built on ``ParquetStorage``: that class is hardcoded to the OHLCV Hive layout
(``symbol=/year=/month=``) and the ``["symbol","timeframe","timestamp"]`` dedup key,
neither of which fits one-row-per-instrument reference data. It borrows the
atomic tmp+replace write discipline from ``ParquetStorage._write_atomic``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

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


def _to_id(value: InstrumentId | str) -> InstrumentId:
    return value if isinstance(value, InstrumentId) else InstrumentId.parse(value)


class FundamentalsStore:
    """One parquet file of latest-per-instrument reference data.

    Args:
        base_dir: directory holding ``fundamentals.parquet``; defaults to
            ``<datalake_root()>/fundamentals``. Tests pass ``tmp_path`` so they
            never touch the real lake.
    """

    def __init__(self, base_dir: str | Path | None = None) -> None:
        if base_dir is None:
            from tradex_market_data.paths import datalake_root

            base_dir = Path(datalake_root()) / "fundamentals"
        self._root = Path(base_dir)
        self._file = self._root / "fundamentals.parquet"
        self._lock = threading.Lock()
        self._root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ read

    def _load(self) -> pd.DataFrame:
        if not self._file.exists():
            return pd.DataFrame(columns=_COLUMNS)
        frame = pq.read_table(str(self._file)).to_pandas()
        for column in _COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame[_COLUMNS]

    def read(self, instrument_id: InstrumentId | str) -> FundamentalsSnapshot | None:
        key = str(_to_id(instrument_id))
        row = self._latest(key)
        return None if row is None else _row_to_snapshot(row)

    def read_many(self, ids: Sequence[InstrumentId | str]) -> dict[str, FundamentalsSnapshot]:
        wanted = {str(_to_id(iid)) for iid in ids}
        frame = self._load()
        out: dict[str, FundamentalsSnapshot] = {}
        if frame.empty:
            return out
        latest = frame.sort_values("effective_as_of").groupby("instrument_id").tail(1)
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
        return rows.sort_values("effective_as_of").tail(1).iloc[0]

    # ----------------------------------------------------------------- write

    def upsert(self, snapshots: Sequence[FundamentalsSnapshot]) -> int:
        """Persist *snapshots*; latest ``effective_as_of`` per instrument wins.

        Returns the number of incoming rows processed (0 for an empty call,
        which writes nothing).
        """
        if not snapshots:
            return 0
        new = pd.DataFrame([_snapshot_to_row(s) for s in snapshots])
        with self._lock:
            existing = self._load().dropna(axis="columns", how="all")
            combined = new if existing.empty else pd.concat([existing, new], ignore_index=True)
            combined["effective_as_of"] = pd.to_datetime(combined["effective_as_of"])
            # Stable sort over [existing, new] means an equal as_of resolves in
            # favour of the incoming row — a re-run of sync replaces rather than
            # revives the older capture.
            combined = (
                combined.sort_values("effective_as_of", kind="stable")
                .groupby("instrument_id", as_index=False)
                .tail(1)
                .reset_index(drop=True)
            )
            combined["effective_as_of"] = combined["effective_as_of"].dt.date
            self._write_atomic(combined[_COLUMNS])
        return len(new)

    def _write_atomic(self, frame: pd.DataFrame) -> None:
        table = pa.Table.from_pandas(frame, preserve_index=False)
        tmp = self._file.parent / f".tmp-{self._file.name}.{os.getpid()}.{threading.get_ident()}"
        pq.write_table(table, str(tmp), use_dictionary=False)
        tmp.replace(self._file)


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


__all__ = ["FundamentalsStore"]
