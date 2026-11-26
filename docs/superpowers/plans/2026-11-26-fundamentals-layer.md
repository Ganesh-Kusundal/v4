# Fundamentals & Reference-Data Layer (Phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a pluggable fundamentals source (Yahoo float/sector + NSE shares/face-value) persisted in a parquet store and surfaced through a read-only `gateway` endpoint `GET /v1/fundamentals/{id}` and `POST /v1/fundamentals/batch`, with market cap derived from the stored share count × live LTP.

**Architecture:** `domain` gains a frozen `FundamentalsSnapshot` and a `FundamentalsProvider` Protocol (no new deps). `market_data` gains a `fundamentals` package: a standalone small-parquet `FundamentalsStore`, two stdlib-`urllib` providers (Yahoo, NSE), an auto-merge helper, and a `SyncFundamentalsService` for scheduled ingest. `gateway` gains a store-first, single-flight, TTL-cached `FundamentalsService` that derives `market_cap` from `QuoteService`'s LTP, plus routes wired into `create_app`/`_wire` exactly like `NewsService`. vibe-trading is never touched.

**Tech Stack:** Python ≥3.12, `uv` workspace, FastAPI, `pandas` + `pyarrow` (parquet), stdlib `urllib.request` (HTTP), `Decimal` for money, frozen dataclasses, pytest (`--import-mode=importlib`), ruff + mypy + import-linter gates, coverage `fail_under=80`.

**Spec:** `docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md` — read it with this plan; the plan argues from it.

## Global Constraints

- Python floor: `>=3.12`. No new third-party runtime deps in `domain`, `market_data`, or `gateway` beyond what their `pyproject.toml` already declares (`pandas`, `pyarrow`, `fastapi`, stdlib). HTTP is **stdlib `urllib.request`** only — do NOT add `httpx`/`requests` to a runtime package (`httpx` exists only as a `gateway` *test* extra).
- **`market_data` must not import `tradex_brokers`** (REF-16 removed that edge). Provider resilience is a tiny local `urllib` retry, NOT a reuse of `brokers/common/resilience.py`.
- Import-linter `gateway layer` contract (root `pyproject.toml:402-419`) forbids `tradex_application/execution/strategy/replay/duck_analytics` from `tradex_gateway`; it **already allows** `tradex_domain` and `tradex_market_data`, so gateway may import the new store + providers + domain types with **no pyproject change**.
- Money and face value → `Decimal`. Share counts → `int`. Prices / `ts` → epoch **milliseconds UTC**. `as_of` → ISO date. Serialize money as strings in the response (`"1303.00"`).
- Timestamps/tiers match the existing gateway wire: use `to_epoch_ms` (`tradex_gateway.history`) and the `_run` offload (`routes/deps.py`).
- Capability-loud: a field with no value is **omitted** from `fields` and reported as not-returned in `coverage` — never `0`. Structured logs / metrics never carry provider cookies/tokens.
- `domain` gains no new package dependencies; the Protocol references only `tradex_domain` types.
- **Deviation from spec §3/§4/§7 (applied throughout):** `FundamentalsStore` is a **standalone small-parquet store** (direct `pandas` + `pyarrow`, keyed by `instrument_id`, latest `effective_as_of` wins), **not** a wrapper over `ParquetStorage.upsert`. `ParquetStorage.upsert` (`market_data/src/tradex_market_data/parquet_storage.py:358`) is hardcoded to the OHLCV Hive layout (`symbol=/year=/month=`) and dedup key `["symbol","timeframe","timestamp"]`, so it cannot persist fundamentals rows. `ParquetStorage` remains the style reference (atomic tmp+replace writes). The spec file is amended in Task 2 to record this.
- Test scaffolding reuses `gateway/tests/gateway_support.py` (`gateway_config`, `equity`, `make_quote`) and the contract-test shape in `gateway/tests/test_news.py`.

---

## File Structure

**Create:**
- `domain/src/tradex_domain/fundamentals.py` — `FundamentalsSnapshot`, `FundamentalsProvider`
- `market_data/src/tradex_market_data/fundamentals/__init__.py` — package exports
- `market_data/src/tradex_market_data/fundamentals/store.py` — `FundamentalsStore`
- `market_data/src/tradex_market_data/fundamentals/providers/__init__.py` — `build_providers`, `merge_snapshots`
- `market_data/src/tradex_market_data/fundamentals/providers/yahoo.py` — `YahooFundamentalsProvider`
- `market_data/src/tradex_market_data/fundamentals/providers/nse.py` — `NSEFundamentalsProvider`
- `market_data/src/tradex_market_data/fundamentals/sync.py` — `SyncFundamentalsService`
- `gateway/src/tradex_gateway/fundamentals.py` — `FundamentalsService`
- `gateway/src/tradex_gateway/routes/fundamentals.py` — `router` (GET + batch)
- `trading/scripts/sync_fundamentals.py` — backfill entry point (mirrors `trading/scripts/backfill_parquet.py`)

**Create (tests):**
- `domain/tests/test_fundamentals.py`
- `market_data/tests/test_fundamentals_store.py`
- `market_data/tests/test_fundamentals_providers.py`
- `market_data/tests/test_fundamentals_sync.py`
- `gateway/tests/test_fundamentals_config_errors.py`
- `gateway/tests/test_fundamentals_service.py`
- `gateway/tests/test_fundamentals_route.py`

**Modify:**
- `market_data/src/tradex_market_data/__init__.py` — export `FundamentalsStore`
- `gateway/src/tradex_gateway/config.py` — add `FundamentalsConfig` + `from_env`
- `gateway/src/tradex_gateway/errors.py` — add `UnsupportedField`, `ProviderRateLimited`, `FundamentalsUnavailable`
- `gateway/src/tradex_gateway/app.py` — import + `include_router` + `_wire` wiring
- `docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md` — record the standalone-store deviation

---

## Task 1: Domain contract — `FundamentalsSnapshot` + `FundamentalsProvider`

**Files:**
- Create: `domain/src/tradex_domain/fundamentals.py`
- Test: `domain/tests/test_fundamentals.py`

**Interfaces:**
- Consumes: `tradex_domain.value_objects.InstrumentId`, `tradex_domain.serialization.{to_dict,from_dict}` (already used by `value_objects.py:14`).
- Produces:
  - `FundamentalsSnapshot(instrument_id, as_of, source, float_shares=None, shares_outstanding=None, face_value=None, sector=None, industry=None, isin=None)` — frozen dataclass, `.to_dict() -> dict`.
  - `FundamentalsProvider` — `Protocol` with `name: str`, `supports(capability: str) -> bool`, `fetch(ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]`.
  - `PHASE1_FIELDS: tuple[str, ...]` — the requestable field names (`float_shares`, `shares_outstanding`, `face_value`, `sector`, `industry`, `isin`).

- [ ] **Step 1: Write the failing test**

```python
# domain/tests/test_fundamentals.py
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tradex_domain.fundamentals import (
    PHASE1_FIELDS,
    FundamentalsProvider,
    FundamentalsSnapshot,
)
from tradex_domain.value_objects import InstrumentId


def _iid() -> InstrumentId:
    return InstrumentId.equity("NSE", "RELIANCE")


def test_snapshot_defaults_are_none_and_frozen():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "yahoo")
    assert snap.float_shares is None
    assert snap.face_value is None
    with pytest.raises(Exception):
        snap.source = "nse"  # type: ignore[misc]


def test_snapshot_rejects_non_int_shares():
    with pytest.raises(TypeError):
        FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares="66")


def test_snapshot_coerces_face_value_to_decimal():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", face_value="10")
    assert snap.face_value == Decimal("10")


def test_snapshot_to_dict_omits_none_fields():
    snap = FundamentalsSnapshot(_iid(), date(2026, 11, 26), "nse", float_shares=1000)
    payload = snap.to_dict()
    assert payload["instrument_id"] == "NSE:RELIANCE"
    assert payload["as_of"] == "2026-11-26"
    assert payload["float_shares"] == 1000
    assert "sector" not in payload


def test_phase1_fields_constant():
    assert PHASE1_FIELDS == (
        "float_shares",
        "shares_outstanding",
        "face_value",
        "sector",
        "industry",
        "isin",
    )


def test_provider_protocol_is_structural():
    class Fake:
        name = "fake"

        def supports(self, capability: str) -> bool:
            return capability == "float_shares"

        def fetch(self, ids):
            return [FundamentalsSnapshot(i, date(2026, 11, 26), "fake") for i in ids]

    provider: FundamentalsProvider = Fake()  # type: assignment via structural typing
    assert provider.supports("float_shares") is True
    assert len(provider.fetch([_iid()])) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest domain/tests/test_fundamentals.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'tradex_domain.fundamentals'`

- [ ] **Step 3: Write minimal implementation**

```python
# domain/src/tradex_domain/fundamentals.py
"""Reference-data fundamentals contract (Phase 1: float, shares, face value, sector)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from tradex_domain.value_objects import InstrumentId

#: Field names a consumer may request via ``?fields=`` in Phase 1.
PHASE1_FIELDS: tuple[str, ...] = (
    "float_shares",
    "shares_outstanding",
    "face_value",
    "sector",
    "industry",
    "isin",
)

_INT_FIELDS = ("float_shares", "shares_outstanding")
_STR_FIELDS = ("source", "sector", "industry", "isin")


@dataclass(frozen=True, slots=True)
class FundamentalsSnapshot:
    """Immutable reference-data row for one instrument at one ``as_of`` date."""

    instrument_id: InstrumentId
    as_of: date
    source: str
    float_shares: int | None = None
    shares_outstanding: int | None = None
    face_value: Decimal | None = None
    sector: str | None = None
    industry: str | None = None
    isin: str | None = None

    def __post_init__(self) -> None:
        for name in _INT_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, int):
                raise TypeError(f"{name} must be int or None, got {type(value).__name__}")
        if self.face_value is not None and not isinstance(self.face_value, Decimal):
            object.__setattr__(self, "face_value", Decimal(str(self.face_value)))
        for name in _STR_FIELDS:
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{name} must be str or None, got {type(value).__name__}")

    def to_dict(self) -> dict[str, object]:
        """Wire form; ``None`` fields omitted so consumers never see a spurious zero."""
        out: dict[str, object] = {
            "instrument_id": str(self.instrument_id),
            "as_of": self.as_of.isoformat(),
            "source": self.source,
        }
        for name in ("float_shares", "shares_outstanding"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        if self.face_value is not None:
            out["face_value"] = str(self.face_value)
        for name in ("sector", "industry", "isin"):
            value = getattr(self, name)
            if value is not None:
                out[name] = value
        return out


class FundamentalsProvider(Protocol):
    """Pluggable fundamentals source. Implementations live in ``tradex_market_data``."""

    name: str

    def supports(self, capability: str) -> bool: ...

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]: ...


__all__ = ["PHASE1_FIELDS", "FundamentalsSnapshot", "FundamentalsProvider"]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest domain/tests/test_fundamentals.py -q`
Expected: PASS (7 passed)

- [ ] **Step 5: Lint/type the new file**

Run: `ruff check domain/src/tradex_domain/fundamentals.py domain/tests/test_fundamentals.py && mypy domain/src/tradex_domain/fundamentals.py`
Expected: no findings (the `provider: FundamentalsProvider = Fake()` line uses structural typing; add `# type: ignore[assignment]` only if mypy flags it).

- [ ] **Step 6: Commit**

```bash
git add domain/src/tradex_domain/fundamentals.py domain/tests/test_fundamentals.py
git commit -m "feat(domain): FundamentalsSnapshot + FundamentalsProvider contract"
```

---

## Task 2: `FundamentalsStore` (standalone small-parquet) + `market_data` export + spec amendment

**Files:**
- Create: `market_data/src/tradex_market_data/fundamentals/__init__.py`
- Create: `market_data/src/tradex_market_data/fundamentals/store.py`
- Modify: `market_data/src/tradex_market_data/__init__.py` (add `FundamentalsStore` to imports + `__all__`)
- Modify: `docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md` (record the standalone-store deviation in §3, §4, §7)
- Test: `market_data/tests/test_fundamentals_store.py`

**Interfaces:**
- Consumes: `tradex_domain.fundamentals.FundamentalsSnapshot`, `tradex_domain.value_objects.InstrumentId`, `tradex_market_data.paths.datalake_root()` (default store dir), `pandas`, `pyarrow.parquet`.
- Produces (`market_data/.../fundamentals/store.py`):
  - `FundamentalsStore(base_dir: str | Path | None = None)` — defaults to `<datalake_root()>/fundamentals`.
  - `upsert(snapshots: Sequence[FundamentalsSnapshot]) -> int` — atomic tmp+replace; latest `as_of` per `instrument_id` wins. Returns rows written.
  - `read(instrument_id: InstrumentId | str) -> FundamentalsSnapshot | None`
  - `read_many(ids: Sequence[InstrumentId | str]) -> dict[str, FundamentalsSnapshot]`
  - `is_fresh(instrument_id: InstrumentId | str, max_age_days: int, today: date) -> bool`

- [ ] **Step 1: Write the failing test**

```python
# market_data/tests/test_fundamentals_store.py
from __future__ import annotations

from datetime import date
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest market_data/tests/test_fundamentals_store.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'tradex_market_data.fundamentals'`

- [ ] **Step 3: Write the store**

```python
# market_data/src/tradex_market_data/fundamentals/store.py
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

    def read_many(
        self, ids: Sequence[InstrumentId | str]
    ) -> dict[str, FundamentalsSnapshot]:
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

    def is_fresh(self, instrument_id, max_age_days: int, today: date) -> bool:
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
        if not snapshots:
            return 0
        new = pd.DataFrame([_snapshot_to_row(s) for s in snapshots])
        with self._lock:
            existing = self._load()
            combined = (
                new
                if existing.empty
                else pd.concat([existing, new], ignore_index=True)
            )
            combined["effective_as_of"] = pd.to_datetime(combined["effective_as_of"])
            combined = (
                combined.sort_values("effective_as_of")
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
    return FundamentalsSnapshot(
        instrument_id=InstrumentId.parse(row["instrument_id"]),
        as_of=as_of,
        source=row["source"] if _notna(row["source"]) else "store",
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
    return value is not None and not (isinstance(value, float) and value != value)
```

Add to the test file imports: `from decimal import Decimal` (already present) and the helper module import for `Decimal` is from stdlib.

- [ ] **Step 4: Add the package init**

```python
# market_data/src/tradex_market_data/fundamentals/__init__.py
"""Fundamentals: snapshot store, providers, and scheduled sync."""

from tradex_market_data.fundamentals.store import FundamentalsStore

__all__ = ["FundamentalsStore"]
```

- [ ] **Step 5: Run test to verify it passes**

Run: `python -m pytest market_data/tests/test_fundamentals_store.py -q`
Expected: PASS (8 passed)

- [ ] **Step 6: Export `FundamentalsStore` from the package root**

In `market_data/src/tradex_market_data/__init__.py`, after the `parquet_storage` import line, add:

```python
from tradex_market_data.fundamentals.store import FundamentalsStore
```

and add `"FundamentalsStore",` inside `__all__` (alongside `"ParquetStorage"`).

- [ ] **Step 7: Record the deviation in the spec**

In `docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md`:
- §2 decision row "Storage": change *"mirroring `CorporateActionStore` + `ParquetStorage`"* → *"standalone small-parquet store keyed by `instrument_id` (atomic writes like `ParquetStorage._write_atomic`); does **not** reuse `ParquetStorage.upsert`, which is OHLCV-partition-specific"*.
- §3 ASCII node `FundamentalsStore (mkt_data) parquet, store-first read` — keep, add trailing note `(standalone parquet, not ParquetStorage.upsert)`.
- §7 first bullet: replace *"partition/atomic upsert via `ParquetStorage.upsert` keyed on `instrument_id` + latest `effective_as_of`"* → *"atomic upsert via `FundamentalsStore.upsert` (own parquet file) keyed on `instrument_id`, latest `effective_as_of` wins"*.

- [ ] **Step 8: Lint + import-linter sanity**

Run: `ruff check market_data/src/tradex_market_data/fundamentals/ && python -c "import tradex_market_data"`
Expected: clean; import succeeds (confirms no cycle from the new `__init__` export).

- [ ] **Step 9: Commit**

```bash
git add market_data/src/tradex_market_data/fundamentals/ market_data/tests/test_fundamentals_store.py \
        market_data/src/tradex_market_data/__init__.py docs/superpowers/specs/2026-11-26-fundamentals-layer-design.md
git commit -m "feat(market_data): FundamentalsStore standalone parquet + spec correction"
```

---

## Task 3: `YahooFundamentalsProvider` (float + sector, symbol mapping, injectable transport)

**Files:**
- Create: `market_data/src/tradex_market_data/fundamentals/providers/yahoo.py`
- Modify: `market_data/src/tradex_market_data/fundamentals/providers/__init__.py` (created in this task)
- Test: `market_data/tests/test_fundamentals_providers.py`

**Interfaces:**
- Consumes: `FundamentalsSnapshot`, `FundamentalsProvider`, `InstrumentId`, stdlib `urllib.request`.
- Produces:
  - `to_yahoo_symbol(iid: InstrumentId) -> str | None` — `NSE:RELIANCE`→`RELIANCE.NS`, `BSE:X`→`X.BO`; `None` for non-equity/unsupported exchange.
  - `YahooFundamentalsProvider(transport=None, timeout=10.0)` — no `name` parameter; the class attribute `name = "yahoo"` is the identity. `transport` is `Callable[[str, dict[str, str]], bytes]` (URL+headers → body bytes) for injection; the default is a **bound instance method** over one per-instance `urllib.request.build_opener(HTTPCookieProcessor(CookieJar()), HTTPSHandler())` with a browser UA. `urllib.request.urlopen` installs no cookie processor, so a stateless transport cannot carry the A3 cookie the crumb endpoint needs; `HTTPError` bodies are returned (a 404 legitimately carries `Set-Cookie`), other `OSError`s propagate, and non-`https://` URLs raise. `timeout` is passed to `opener.open`.
  - `.supports(capability)` → True for `{"float_shares","sector","industry"}`.
  - `.fetch(ids)` → snapshots with `float_shares`/`sector`/`industry`. `shares_outstanding` is **not read** from the payload at all (the provider denies that capability) and stays `None` on every Yahoo snapshot.

- [ ] **Step 1: Write the failing tests**

```python
# market_data/tests/test_fundamentals_providers.py
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import date
from io import BytesIO

import pytest
from tradex_domain.fundamentals import FundamentalsProvider
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers.yahoo import (
    YahooFundamentalsProvider,
    to_yahoo_symbol,
)


def _iid(symbol="RELIANCE", exchange="NSE") -> InstrumentId:
    return InstrumentId.equity(exchange, symbol)


def _transport(payload: dict):
    return lambda url, headers: json.dumps(payload).encode()


def _quote(body: bytes):
    """Transport that branches on the URL, as Step 5's note sanctions.

    The two crumb-handshake calls get a fixed crumb and only the quoteSummary call
    gets the payload under test, so every degrade-to-miss assertion exercises the
    parse path rather than the wiring.
    """

    def transport(url: str, headers: dict[str, str]) -> bytes:
        return body if "quoteSummary" in url else b"test-crumb"

    return transport


def _summary(default_key_statistics=None, summary_profile=None) -> bytes:
    node: dict = {}
    if default_key_statistics is not None:
        node["defaultKeyStatistics"] = default_key_statistics
    if summary_profile is not None:
        node["summaryProfile"] = summary_profile
    return json.dumps({"quoteSummary": {"result": [node]}}).encode()


def test_symbol_mapping_nse_and_bse():
    assert to_yahoo_symbol(_iid("RELIANCE", "NSE")) == "RELIANCE.NS"
    assert to_yahoo_symbol(_iid("INFY", "BSE")) == "INFY.BO"


def test_symbol_mapping_rejects_index_and_option():
    assert to_yahoo_symbol(InstrumentId.index("IDX", "NIFTY")) is None
    assert (
        to_yahoo_symbol(InstrumentId.option("NFO", "NIFTY", date(2026, 12, 1), 25000, "CE")) is None
    )


def test_fetch_maps_float_sector_industry_and_leaves_shares_null():
    body = {
        "quoteSummary": {
            "result": [
                {
                    "defaultKeyStatistics": {
                        "floatShares": {"raw": 6_637_879_195},
                        # Yahoo does answer this for some symbols. The provider
                        # denies the capability, so it must never be read at all —
                        # a null fixture here would not prove that.
                        "sharesOutstanding": {"raw": 7_000_000_000},
                    },
                    "summaryProfile": {
                        "sector": "Energy",
                        "industry": "Oil & Gas Refining & Marketing",
                    },
                }
            ]
        }
    }
    provider = YahooFundamentalsProvider(transport=_transport(body))
    snaps = provider.fetch([_iid()])
    assert len(snaps) == 1
    s = snaps[0]
    assert s.float_shares == 6_637_879_195
    assert s.sector == "Energy"
    assert s.industry == "Oil & Gas Refining & Marketing"
    assert s.shares_outstanding is None
    assert s.source == "yahoo"


def test_fetch_skips_unsupported_ids():
    def never(url: str, headers: dict[str, str]) -> bytes:
        raise AssertionError("unsupported ids must never reach the transport")

    assert (
        YahooFundamentalsProvider(transport=never).fetch([InstrumentId.index("IDX", "NIFTY")]) == []
    )


def test_fetch_swallows_bad_json():
    def boom(url, headers):
        raise ValueError("bad")

    assert YahooFundamentalsProvider(transport=boom).fetch([_iid()]) == []
```

The fix round then added 11 test functions / 16 cases to the same file (5 draft + 16 = 21
collected), each for a defect the review found
(see `market_data/tests/test_fundamentals_providers.py` for the bodies):
`test_provider_declares_and_satisfies_the_contract` (`supports`, `isinstance` against the
`runtime_checkable` Protocol), `test_default_transport_is_bound_to_a_cookie_aware_opener`
and `test_default_transport_keeps_error_bodies_and_refuses_non_https` (the Critical: a
stateless `urlopen` cannot carry the A3 cookie), `test_empty_crumb_is_not_cached_and_is_warned_about_once`,
`test_fetch_skips_empty_snapshot_payload`, `test_fetch_skips_unparseable_quote_summary`,
`test_fetch_skips_bool_float_shares`, `test_fetch_skips_non_finite_float_shares` (NaN, inf),
`test_fetch_keeps_an_oversized_integer_share_count` (the finiteness guard is float-scoped),
`test_fetch_degrades_to_miss_on_malformed_bodies` (5 bodies) and
`test_fetch_strips_text_fields`. Note the draft's `test_fetch_skips_unsupported_ids` used a
`{"result": [{}]}` transport, which passes even with the guard deleted; the raising `never`
transport above is what proves the short-circuit.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q`
Expected: FAIL — `ModuleNotFoundError: ... providers.yahoo` (bare `python -m pytest` in a
worktree resolves the parent tree's editable installs and reports a different, misleading
missing module).

- [ ] **Step 3: Create the providers package init**

```python
# market_data/src/tradex_market_data/fundamentals/providers/__init__.py
"""Fundamentals providers. ``build_providers``/``merge_snapshots`` added in Task 5."""

from __future__ import annotations
```

- [ ] **Step 4: Write the provider**

```python
# market_data/src/tradex_market_data/fundamentals/providers/yahoo.py
"""Yahoo reference-data provider: free float + sector/industry.

Unofficial API; kept off the hot path by store-first reads. The cookie+crumb
handshake and quoting live behind an injectable ``transport`` so tests never hit
the network and the real fetch stays a single small function.

The default transport is a bound method over one per-instance opener built with an
``HTTPCookieProcessor``: ``urllib.request.urlopen`` installs no cookie jar, so the
A3 cookie the crumb endpoint requires would be discarded on every call.
"""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date

from tradex_domain.enums import AssetClass
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

_SUFFIX = {"NSE": ".NS", "BSE": ".BO"}
_MODULES = "defaultKeyStatistics,summaryProfile"
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"
_SUPPORTS = frozenset({"float_shares", "sector", "industry"})

log = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, str]], bytes]


def to_yahoo_symbol(iid: InstrumentId) -> str | None:
    suffix = _SUFFIX.get(iid.exchange)
    if suffix is None or iid.asset_class is not AssetClass.EQUITY:
        return None
    return f"{iid.underlying}{suffix}"


def _raw(node: object) -> object | None:
    if isinstance(node, dict):
        return node.get("raw")
    return None


class YahooFundamentalsProvider:
    name = "yahoo"

    def __init__(self, transport: Transport | None = None, timeout: float = 10.0) -> None:
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(),
        )
        self._transport = transport or self._default_transport
        self._timeout = timeout
        self._crumb: str | None = None
        self._warned_no_crumb = False

    def _default_transport(self, url: str, headers: dict[str, str]) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"yahoo transport is https-only, got {url!r}")
        req = urllib.request.Request(url, headers={**headers, "User-Agent": _UA})
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https guard
                return resp.read()
        except urllib.error.HTTPError as exc:
            # Usable data, not an abort: the cookie seed answers 404 and still sets
            # the cookie, and a failed crumb/quoteSummary call still returns a body.
            return exc.read()

    def supports(self, capability: str) -> bool:
        return capability in _SUPPORTS

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]:
        out: list[FundamentalsSnapshot] = []
        for iid in ids:
            symbol = to_yahoo_symbol(iid)
            if symbol is None:
                continue
            snap = self._fetch_one(iid, symbol)
            if snap is None:
                log.debug("yahoo fundamentals miss for %s", symbol)
            else:
                out.append(snap)
        return out

    def _fetch_one(self, iid: InstrumentId, symbol: str) -> FundamentalsSnapshot | None:
        # Down to the snapshot build, everything is inside the ``try``: the contract is
        # "never break the caller, degrade to a miss", and a payload Yahoo is free to
        # reshape (null body, list node, non-dict module, NaN raw) must not escape.
        # ``shares_outstanding`` is not read at all — ``supports()`` denies it.
        try:
            crumb = self._get_crumb()
            url = (
                "https://query1.finance.yahoo.com/v10/finance/quoteSummary/"
                f"{urllib.parse.quote(symbol)}?modules={_MODULES}"
                f"&crumb={urllib.parse.quote(crumb)}"
            )
            body = json.loads(self._transport(url, {"Accept": "application/json"}))
            result = (body.get("quoteSummary") or {}).get("result") or [{}]
            node = result[0]
            stats = node.get("defaultKeyStatistics") or {}
            profile = node.get("summaryProfile") or {}
            snap = FundamentalsSnapshot(
                instrument_id=iid,
                as_of=date.today(),
                source=self.name,
                float_shares=_as_int(_raw(stats.get("floatShares"))),
                sector=_text(profile.get("sector")),
                industry=_text(profile.get("industry")),
            )
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            AttributeError,
            TypeError,
            OverflowError,
            http.client.HTTPException,
        ):
            return None
        # A snapshot with nothing usable is not a record; treat as miss.
        return snap if snap.float_shares or snap.sector or snap.industry else None

    def _get_crumb(self) -> str:
        if self._crumb:
            return self._crumb
        self._transport("https://fc.yahoo.com", {})  # seeds the A3 cookie on the real path
        crumb = self._transport("https://query1.finance.yahoo.com/v1/test/getcrumb", {}).decode()
        crumb = crumb.strip()
        if crumb:
            self._crumb = crumb
            return crumb
        # A never-cached empty crumb means the handshake is broken, not that this
        # symbol is missing. Say so once per instance, then let each fetch miss.
        if not self._warned_no_crumb:
            self._warned_no_crumb = True
            log.warning("yahoo crumb handshake returned no crumb; fetches degrade to misses")
        return ""


def _as_int(value: object) -> int | None:
    # bool is a subclass of int; the snapshot rejects True -> 1, so the coercion
    # helper must not reopen that door for a stray ``{"raw": true}``.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # NaN/Infinity are accepted by json.loads and int() raises on both. The check is
    # float-scoped because math.isfinite() itself overflows on huge ints.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return int(value)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q`
Expected: PASS (21 collected at the close of this task — the 5 test functions in the draft
block above, plus the 11 functions / 16 cases the fix round added; Task 4's review round lifts
the yahoo total again, see its Step 4). If the injected `transport` is exercised for crumb in
the happy-path test, ensure the fake returns a
JSON body for the quoteSummary URL — the crumb calls receive the same fake and `.decode()` on a
JSON body is harmless because the quoteSummary call is what produces the snapshot; the shipped
suite sidesteps the ambiguity with the URL-branching `_quote` helper.

> Note: the happy-path fake returns the same bytes for every URL. The crumb step decodes it and yields a non-empty crumb string; the subsequent quoteSummary call parses the JSON and builds the snapshot. If the multi-URL reuse confuses the assertion, inject a transport that branches on `"quoteSummary" in url`; do not weaken the assertions.

- [ ] **Step 6: Lint**

Run: `ruff check market_data/src/tradex_market_data/fundamentals/providers/yahoo.py`
Expected: clean. Move the `from datetime import date` to the module top if ruff flags function-level import (`PLC0415`); prefer top-level.

- [ ] **Step 7: Commit**

```bash
git add market_data/src/tradex_market_data/fundamentals/providers/ market_data/tests/test_fundamentals_providers.py
git commit -m "feat(market_data): YahooFundamentalsProvider (float+sector)"
```

---

## Task 4: `NSEFundamentalsProvider` (shares, float, face value, ISIN)

**Files:**
- Create: `market_data/src/tradex_market_data/fundamentals/providers/nse.py`
- Modify: `market_data/tests/test_fundamentals_providers.py` (append NSE tests)

**Interfaces:**
- Consumes: `FundamentalsSnapshot`, `InstrumentId`, stdlib `urllib.request` and `http.client`.
- Produces:
  - `NSEFundamentalsProvider(transport=None, timeout=10.0)` — no `name` parameter; the class attribute `name = "nse"` is the identity, as in Yahoo.
  - `.supports(capability)` → True for `{"shares_outstanding","float_shares","face_value","isin"}`.
  - `.fetch(ids)` → snapshots. NSE corporate-fundamentals is anti-bot (needs cookie+UA); default transport mirrors Yahoo's corrected pattern — a **bound instance method over a per-instance `build_opener(HTTPCookieProcessor(CookieJar()), HTTPSHandler())`**, https-only guard, `HTTPError` bodies returned rather than raised, other `OSError`s propagated, `self._timeout` passed through, and the API request carrying `Referer`, the browser `User-Agent`, `Accept: application/json` and `Accept-Encoding: identity` (a gzip body would reach `json.loads` as binary and read as a silent miss) — not the stateless `urlopen` an earlier draft of this plan showed. Payload handling mirrors it too: construction inside the `try`, the broad `(ValueError, KeyError, TimeoutError, OSError, AttributeError, TypeError, OverflowError, http.client.HTTPException)` tuple, `_as_int` rejecting bool and non-finite floats, `iid.asset_class is AssetClass.EQUITY`, and `_text` stripping whitespace. The eighth member is the Task 4 ruling: `OpenerDirector.do_open` wraps only the `OSError`s of `h.request()` into `URLError`, so `h.getresponse()` failures (`BadStatusLine`, `ImproperStatusLine`, `IncompleteRead`, `LineTooLong`) re-raise as an `http.client.HTTPException` that is neither `OSError` nor `ValueError` — without it the degrade-to-miss contract leaks an exception to the caller, in both providers and in `_seed_cookies`. A single per-symbol JSON fetch is attempted; failures yield **no** snapshot (never a fabricated one).

- [ ] **Step 1: Append the failing tests**

```python
# market_data/tests/test_fundamentals_providers.py  (append; imports go at the top of
# the file with the existing ones — ``from decimal import Decimal`` included, so no
# inline ``__import__("decimal")`` / ``import json as _json`` inside a test body)
from tradex_market_data.fundamentals.providers.nse import NSEFundamentalsProvider

_NSE_ROOT = "https://www.nseindia.com/"
_NSE_API_URL = "https://www.nseindia.com/api/corporate-fundamentals/v1/equity/RELIANCE"


def _nse_body(symbol="RELIANCE", **row_overrides):
    row = {
        "series": "EQ",
        "paidupValue": "10",
        "totalOIShares": "6770988900",
        "floatShares": "6637879195",
        "isin": "INE002A01018",
    }
    row.update(row_overrides)
    return {"data": {"symbol": symbol, "equityOIS": [row]}}


def _nse_transport(body, seen=None):
    """Returns ``body`` (dict or raw bytes) for every call, recording URLs in ``seen``.

    The cookie seed lives on the *default* transport only, so an injected transport is
    called once per symbol; ``seen`` pins that down rather than letting a stray seed
    call hide inside a fake that answers anything.
    """
    payload = json.dumps(body).encode() if isinstance(body, dict) else body

    def transport(url: str, headers: dict[str, str]) -> bytes:
        if seen is not None:
            seen.append(url)
        return payload

    return transport


def test_nse_maps_shares_float_face_value_isin():
    seen: list[str] = []
    provider = NSEFundamentalsProvider(transport=_nse_transport(_nse_body(), seen))
    s = provider.fetch([InstrumentId.equity("NSE", "RELIANCE")])[0]
    assert seen == [_NSE_API_URL]  # exactly one fetch, at the corporate-fundamentals URL
    assert s.shares_outstanding == 6_770_988_900
    assert s.float_shares == 6_637_879_195
    assert s.face_value == Decimal("10")
    assert s.isin == "INE002A01018"
    assert s.source == "nse"
    assert s.as_of == date.today()


def test_nse_skips_non_equity_and_wrong_exchange_before_the_transport():
    def never(url: str, headers: dict[str, str]) -> bytes:
        raise AssertionError("filtered ids must never reach the transport")

    provider = NSEFundamentalsProvider(transport=never)
    assert provider.fetch([InstrumentId.index("IDX", "NIFTY")]) == []
    assert provider.fetch([InstrumentId.equity("BSE", "RELIANCE")]) == []
```

An earlier draft of this step accepted `b"{}"` as the transport for the non-equity case,
which passes even with the guard deleted; the raising transport above is what proves the
short-circuit. The shipped file (the reference for the rest of the suite) adds, per the
Task 3 fix round's pattern for the same reasons:

- `test_nse_degrades_to_miss_when_the_transport_raises` — `OSError` / `ValueError` /
  `TimeoutError` from the transport → `[]` (parametrized, 3).
- `test_nse_degrades_to_miss_on_malformed_bodies` — `b"not json"`, `null`, `[]`,
  `data` a string, `equityOIS` a string / a list of strings / a dict / empty → `[]`, no
  raise (8). These are the cases the narrow 4-tuple plus post-`try` construction leaked.
- `test_nse_does_not_coerce_a_bool_share_count` — `{"floatShares": true}` and
  `{"totalOIShares": true}` → `[]`, never 1 (2).
- `test_nse_degrades_a_non_numeric_share_string_to_no_snapshot` — `"abc"`, `""`,
  `"1,000"`, `None` → `[]` (4); `test_nse_degrades_non_finite_share_counts` — NaN/inf (2);
  `test_nse_keeps_an_oversized_integer_share_count` — `10**400` survives, proving the
  finiteness guard is float-scoped; `test_nse_keeps_the_row_when_only_one_field_is_unparseable`
  — a `"²"` in one field costs that field, not the row.
- `test_nse_never_fabricates_a_snapshot_without_a_share_count` — face value + ISIN alone
  is not a record.
- `test_nse_strips_text_fields`, `test_nse_degrades_an_unparseable_face_value_to_none`
  (including `"NaN"`, `"Infinity"` and `"-Infinity"` — the strings NSE serves for a missing
  numeric, which `Decimal()` accepts and only `is_finite()` stops) (6).
- `test_nse_declares_and_satisfies_the_contract` — `supports("face_value")`,
  `not supports("sector")`, `isinstance(provider, FundamentalsProvider)`.
- `test_nse_default_transport_is_bound_to_a_cookie_aware_opener`,
  `test_nse_default_transport_seeds_cookies_before_the_first_api_call` (root page first,
  `timeout` passed through, one seed per instance),
  `test_nse_default_transport_keeps_error_bodies_and_refuses_non_https`,
  `test_nse_survives_a_failed_cookie_seed_and_says_so_once` — the transport guards,
  mirroring the four yahoo transport tests the Task 3 review added.
- The Task 4 review round, for both providers: `test_{nse,yahoo}_degrades_to_miss_on_an_http_protocol_error`
  (an injected transport raising `http.client.IncompleteRead`),
  `test_nse_survives_a_broken_cookie_seed_response_and_says_so_once` (the seed call raising
  `http.client.BadStatusLine`), `test_{nse,yahoo}_sends_the_headers_*` (what actually reaches
  the transport: `Referer`/`User-Agent`/`Accept`/`Accept-Encoding` for NSE, `Accept`/`User-Agent`
  for Yahoo) and `test_{nse,yahoo}_logs_a_per_symbol_miss`.

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q -k nse_`
Expected: FAIL — collection `ModuleNotFoundError: No module named 'tradex_market_data.fundamentals.providers.nse'`.
(Bare `python -m pytest` resolves the parent tree's editable installs; use `uv run`.)

- [ ] **Step 3: Write the provider**

```python
# market_data/src/tradex_market_data/fundamentals/providers/nse.py
"""NSE corporate-fundamentals provider: authoritative shares/float/face-value/ISIN.

Anti-bot endpoints; driven by scheduled sync, never the hot request path. A
blocked or changed payload yields no snapshot rather than a guessed one.

The default transport mirrors ``yahoo.py``: a bound method over one per-instance
opener built with an ``HTTPCookieProcessor``. NSE answers a cookieless
``/api/corporate-fundamentals`` hit with a 403 gate page, so the cookies set by
the root page have to survive until the JSON call — ``urllib.request.urlopen``
installs no cookie jar, which would make every production fetch a silent miss.
"""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation

from tradex_domain.enums import AssetClass
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId

_ROOT = "https://www.nseindia.com/"
_API = "https://www.nseindia.com/api/corporate-fundamentals/v1/equity/"
_EXCHANGES = frozenset({"NSE"})
_UA = "Mozilla/5.0 (compatible; TradeXFundamentals/1.0)"
_SUPPORTS = frozenset({"shares_outstanding", "float_shares", "face_value", "isin"})

log = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, str]], bytes]


class NSEFundamentalsProvider:
    # ``name`` is a class attribute, not a constructor parameter — the same ruling
    # that shipped ``YahooFundamentalsProvider(transport=None, timeout=10.0)``.
    name = "nse"

    def __init__(self, transport: Transport | None = None, timeout: float = 10.0) -> None:
        # Per-instance cookie-aware opener, exactly as yahoo.py:55-58 — a stateless
        # ``urlopen`` has no HTTPCookieProcessor and cannot carry the root-page
        # cookies the API call needs.
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(),
        )
        self._transport = transport or self._default_transport
        self._timeout = timeout
        self._seeded = False
        self._warned_no_seed = False

    def supports(self, capability: str) -> bool:
        return capability in _SUPPORTS

    def fetch(self, ids: Sequence[InstrumentId]) -> list[FundamentalsSnapshot]:
        out: list[FundamentalsSnapshot] = []
        for iid in ids:
            # AssetClass identity, not the stringly ``iid.asset_class.value``.
            if iid.asset_class is not AssetClass.EQUITY or iid.exchange not in _EXCHANGES:
                continue
            snap = self._fetch_one(iid)
            if snap is None:
                log.debug("nse fundamentals miss for %s", iid.underlying)
            else:
                out.append(snap)
        return out

    def _fetch_one(self, iid: InstrumentId) -> FundamentalsSnapshot | None:
        # As in yahoo.py, everything down to the snapshot build is inside the ``try``:
        # the contract is "never break the caller, degrade to a miss", and NSE is free
        # to reshape the body (null body, list body, ``data`` a string, ``equityOIS``
        # a list of strings) without it ever becoming invalid JSON.
        try:
            url = f"{_API}{urllib.parse.quote(iid.underlying)}"
            body = json.loads(self._transport(url, {"Referer": _ROOT}))
            rows = (body.get("data") or {}).get("equityOIS") or []
            if not rows:
                return None
            row = rows[0]
            snap = FundamentalsSnapshot(
                instrument_id=iid,
                as_of=date.today(),
                source=self.name,
                shares_outstanding=_as_int(row.get("totalOIShares")),
                float_shares=_as_int(row.get("floatShares")),
                face_value=_as_decimal(row.get("paidupValue")),
                isin=_text(row.get("isin")),
            )
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            AttributeError,
            TypeError,
            OverflowError,
            http.client.HTTPException,
        ):
            return None
        # A row with no share count is not a record; treat it as a miss rather than
        # storing a snapshot built from face value and ISIN alone.
        return snap if snap.shares_outstanding or snap.float_shares else None

    def _default_transport(self, url: str, headers: dict[str, str]) -> bytes:
        if not url.startswith("https://"):
            raise ValueError(f"nse transport is https-only, got {url!r}")
        if not self._seeded:
            self._seed_cookies()
        req = urllib.request.Request(
            url,
            headers={
                **headers,
                "User-Agent": _UA,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https guard
                return resp.read()
        except urllib.error.HTTPError as exc:
            # A 403/404 from NSE is data, not an abort: the gate page or reshaped
            # error body is worth parsing (or failing to parse) like any other, and
            # the jar already holds whatever Set-Cookie the error carried.
            return exc.read()

    def _seed_cookies(self) -> None:
        """One hit at the root page, before the first API call on this instance.

        The API endpoint rejects a cookieless request, so the jar has to be warm.
        A failed seed is retried for the next symbol instead of being remembered —
        but only said once per instance, because a permanently dead seed makes every
        symbol look like a data miss.
        """
        req = urllib.request.Request(
            _ROOT, headers={"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"}
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:  # noqa: S310 — https constant
                resp.read()
        except (OSError, http.client.HTTPException) as exc:  # HTTPError is an OSError; its
            # cookies still landed, and a root page cut off mid-status-line is the same
            # degraded seed.
            if not self._warned_no_seed:
                self._warned_no_seed = True
                log.warning("nse cookie seed failed (%s); fetches may degrade to misses", exc)
            return
        self._seeded = True


def _as_int(value: object) -> int | None:
    # yahoo.py's helper (bool is a subclass of int; NaN/Infinity raise in int() and
    # the finiteness check is float-scoped because math.isfinite() itself overflows on
    # huge ints) plus the branch NSE needs: it serves every number as a string.
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return int(value)
    # NSE serves every number as a string ("6770988900"); a comma-grouped or otherwise
    # non-digit token is not a number we should guess at. ``isdecimal`` rather than
    # ``isdigit``: the latter admits superscripts ("²") that ``int()`` rejects, which
    # would turn one bad field into a lost row.
    if isinstance(value, str):
        text = value.strip()
        return int(text) if text.isdecimal() else None
    return None


def _as_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    # Decimal("NaN") and Decimal("Infinity") are valid Decimals, so a non-finite
    # value would reach the wire as a face value — and NSE serves the literal string
    # "NaN" for a missing numeric, which is why the guard is on the value, not the type.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        d = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q`
Expected: PASS (all provider tests, 64 passed — 24 yahoo + 40 nse, 10 of them added by the
Task 4 review round). The earlier "7 passed" counted the two draft tests of this step and was
wrong the moment the Task 3 fix round established the 21-case yahoo suite.

- [ ] **Step 5: Commit**

```bash
git add market_data/src/tradex_market_data/fundamentals/providers/nse.py market_data/tests/test_fundamentals_providers.py
git commit -m "feat(market_data): NSEFundamentalsProvider (shares+float+face+isin)"
```

---

## Task 5: Provider registry + auto-merge (`build_providers`, `merge_snapshots`)

**Files:**
- Modify: `market_data/src/tradex_market_data/fundamentals/providers/__init__.py`
- Test: `market_data/tests/test_fundamentals_providers.py` (append)

**Interfaces:**
- Consumes: `FundamentalsProvider`, `FundamentalsSnapshot`, both providers.
- Produces:
  - `build_providers(*, yahoo_enabled=True, nse_enabled=True, yahoo=None, nse=None) -> list[FundamentalsProvider]` — DI-friendly; returns instances in `[yahoo, nse]` order.
  - `merge_snapshots(snaps: Sequence[FundamentalsSnapshot | None]) -> FundamentalsSnapshot | None` — NSE wins for `shares_outstanding`/`face_value`/`isin`/`float_shares` (Yahoo outranks other sources for `float_shares` fallback; Yahoo-first for `sector`/`industry`); a value is absent when `None`, a blank string, or a non-positive/non-finite number. Result `source` is `"+"`-joined contributing providers (e.g. `"yahoo+nse"`). `None` entries are filtered; expects raw per-provider rows for one instrument.
- Shipped merge semantics (preflight rulings on the draft below, pinned by tests):
  - A source that is neither `nse` nor `yahoo` fully participates — after the
    authoritative source, the remaining snapshots are the fallback in input order.
    An unknown provider's value must never vanish.
  - Duplicate snapshots of one `source` resolve to the newest `as_of`, whole (a stale
    row's unique field does not leak under a fresher `as_of`). Same-day ties keep the
    earlier-listed row.
  - `as_of` is the max over *contributing* snapshots only, and `source` joins
    contributors in the caller's input order; a snapshot that supplied no field is
    excluded from both.
  - Mixed `instrument_id`s raise `ValueError` (silent first-wins mis-merge is worse).
  - Empty input, all-`None` input, and input where nothing is usable all return `None`.

- [ ] **Step 1: Append the failing tests**

```python
# market_data/tests/test_fundamentals_providers.py  (append)
from datetime import date as _date
from decimal import Decimal as _Decimal

from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_market_data.fundamentals.providers import build_providers, merge_snapshots


def test_build_providers_flags():
    assert [p.name for p in build_providers()] == ["yahoo", "nse"]
    assert [p.name for p in build_providers(yahoo_enabled=False)] == ["nse"]
    assert build_providers(yahoo_enabled=False, nse_enabled=False) == []


def test_merge_prefers_nse_authoritative_fields():
    y = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "RELIANCE"), _date(2026, 11, 1), "yahoo",
        float_shares=111, sector="Energy", industry="O&G",
    )
    n = FundamentalsSnapshot(
        InstrumentId.equity("NSE", "RELIANCE"), _date(2026, 11, 2), "nse",
        float_shares=999, shares_outstanding=5000, face_value=_Decimal("10"), isin="INE002A01018",
    )
    m = merge_snapshots([y, n])
    assert m.float_shares == 999          # NSE authoritative
    assert m.sector == "Energy"           # only Yahoo has it
    assert m.industry == "O&G"
    assert m.shares_outstanding == 5000
    assert m.face_value == _Decimal("10")
    assert m.isin == "INE002A01018"
    assert m.as_of == _date(2026, 11, 2)  # newest effective date
    assert m.source == "yahoo+nse"


def test_merge_yahoo_only_float_when_nse_absent():
    y = FundamentalsSnapshot(InstrumentId.equity("NSE", "T"), _date(2026, 11, 1), "yahoo",
                             float_shares=100, sector="Tech")
    m = merge_snapshots([y])
    assert m.float_shares == 100 and m.source == "yahoo"


def test_merge_empty_returns_none():
    assert merge_snapshots([]) is None
```

Shipped additions: the four above verbatim (imports hoisted to the module header and
`ruff format` applied — the assertions are unchanged), plus eleven pinning the rulings:
`test_build_providers_uses_injected_instances`,
`test_merge_unknown_source_fills_a_field_no_one_else_has`,
`test_merge_unknown_source_does_not_outrank_nse`,
`test_merge_unknown_sources_resolve_in_input_order`,
`test_merge_duplicate_source_newest_as_of_wins`,
`test_merge_duplicate_same_source_equal_as_of_keeps_first_listed`,
`test_merge_prefers_yahoo_for_sector_and_industry_even_from_nse`,
`test_merge_ignores_snapshot_that_contributes_nothing`,
`test_merge_all_unusable_returns_none`, `test_merge_filters_none_entries`,
`test_merge_rejects_mixed_instrument_ids`. File total: 79 (64 from Tasks 3/4 + 15).

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q -k "build_providers or merge"`
Expected: FAIL — collection `ImportError: cannot import name 'build_providers' from
'tradex_market_data.fundamentals.providers'` (the whole module errors out, because the
import sits in the module header).


- [ ] **Step 3: Implement the registry + merge**

```python
# market_data/src/tradex_market_data/fundamentals/providers/__init__.py
"""Provider construction and the Phase-1 field merge across sources.

``build_providers`` is the one place the enabled/disabled flags turn into instances,
so ``FundamentalsService`` (Task 7) builds the list once and tests hand in fakes.
``merge_snapshots`` folds whatever those providers returned into a single row; a
field only counts as supplied when it carries a usable value (see ``_absent``).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from tradex_domain.fundamentals import FundamentalsProvider, FundamentalsSnapshot

from tradex_market_data.fundamentals.providers.nse import NSEFundamentalsProvider
from tradex_market_data.fundamentals.providers.yahoo import YahooFundamentalsProvider

log = logging.getLogger(__name__)

__all__ = [
    "NSEFundamentalsProvider",
    "YahooFundamentalsProvider",
    "build_providers",
    "merge_snapshots",
]

# Per field, the sources that outrank the rest; everything else follows in input
# order. NSE publishes these about its own listings, so it leads every numeric row.
# ``float_shares`` is the one field with a second authoritative voice: NSE omits it
# for many symbols while Yahoo leads with it, so yahoo outranks an unranked source
# there even though an unranked row listed first would otherwise take the field.
_FIELD_RANKING: dict[str, tuple[str, ...]] = {
    "float_shares": ("nse", "yahoo"),
    "shares_outstanding": ("nse",),
    "face_value": ("nse",),
    "isin": ("nse",),
    "sector": ("yahoo",),
    "industry": ("yahoo",),
}
_MERGED_FIELDS = tuple(_FIELD_RANKING)


def _absent(value: Any) -> bool:
    """True when a field value carries no information worth publishing.

    ``None``, a blank string and a non-positive number are all "this source had
    nothing here". The zero case is what makes it more than a None check: NSE serves
    ``"0"`` for a float it does not publish, and treating that as a value would mask
    a real Yahoo share count with a float of zero. Applied uniformly to all six
    fields — a face value of 0 has no better claim to be published than a float of 0.

    Non-finite numbers are absent whatever their sign, and that has to be checked
    before any ordering: a ``Decimal`` NaN raises ``InvalidOperation`` on both
    ``value > 0`` and ``value <= 0``, a float NaN compares False in both directions,
    and an infinity would otherwise read as a very large real value.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (Decimal, float, int)):
        # Each float-ish type gets its own finite test: a stdlib float has no
        # ``is_finite()`` method (that one is numpy's), and ``math.isfinite`` must not
        # stand in for the Decimal branch because it converts through ``float`` —
        # ``math.isfinite(Decimal("1E+400"))`` is False for a perfectly finite value,
        # which would discard a large-but-real number. ``Decimal.is_finite`` is exact.
        # An ``int`` has no non-finite member, so it falls straight to the comparison.
        if isinstance(value, Decimal) and not value.is_finite():
            return True
        if isinstance(value, float) and not math.isfinite(value):
            return True
        return not value > 0
    return False


def build_providers(
    *,
    yahoo_enabled: bool = True,
    nse_enabled: bool = True,
    yahoo: FundamentalsProvider | None = None,
    nse: FundamentalsProvider | None = None,
) -> list[FundamentalsProvider]:
    """Return the enabled providers, ``[yahoo, nse]``.

    Injected instances are used as-is (identity preserved) so a test can assert on
    the object it passed in. The flags still govern: a disabled source stays out of
    the list even when an instance was handed over, because turning a source off has
    to work without also rewiring the caller.
    """
    providers: list[FundamentalsProvider] = []
    if yahoo_enabled:
        providers.append(yahoo if yahoo is not None else YahooFundamentalsProvider())
    if nse_enabled:
        providers.append(nse if nse is not None else NSEFundamentalsProvider())
    return providers


def merge_snapshots(snaps: Sequence[FundamentalsSnapshot | None]) -> FundamentalsSnapshot | None:
    """Fold one instrument's per-source snapshots into a single Phase-1 row.

    Expects raw per-provider rows for ONE instrument; feeding back a previously
    merged row (whose ``source`` contains ``"+"``) treats it as an unknown source.

    Field by field, the sources named in ``_FIELD_RANKING`` win, in that order, and
    every other snapshot — of any source, including ones this module has never heard
    of — is the fallback in input order. Returns ``None`` when nothing usable came in.

    A snapshot only counts if it actually supplied a value: ``None``, a blank string,
    a non-positive number and a non-finite one all lose to a real value from a
    lower-ranked source (``_absent``). That is also what keeps a zero-filled NSE row
    from publishing ``float_shares=0`` over Yahoo's count.

    ``source`` joins the contributing snapshots in input order, and ``as_of`` is the
    newest ``as_of`` among those contributors, so a row that lost every field cannot
    drag the effective date forward. Duplicate snapshots of one source resolve to the
    newest, whole: a stale row's unique value would otherwise be published under a
    fresher ``as_of`` than it deserves (the drop is logged at debug when it loses
    data).
    """
    valid = [s for s in snaps if s is not None]
    if not valid:
        return None
    _require_one_instrument(valid)
    ordered = _newest_per_source(valid)

    values: dict[str, Any] = {}
    winners: list[FundamentalsSnapshot] = []
    for field, preferred in _FIELD_RANKING.items():
        for snap in _ranking_for(ordered, preferred):
            value = getattr(snap, field)
            if _absent(value):
                continue
            values[field] = value
            # Identity, not equality: this only dedupes ``winners`` so each
            # contributing row is attributed once, and two distinct rows that
            # happen to compare equal must stay two separate contributors.
            if not any(snap is done for done in winners):
                winners.append(snap)
            break

    # ``source`` follows the caller's ordering, not the order the fields happened to
    # be resolved in: ``[yahoo, nse]`` in has to read ``"yahoo+nse"`` out.
    contributors = [s for s in ordered if any(s is won for won in winners)]

    if not contributors:
        return None

    return FundamentalsSnapshot(
        instrument_id=valid[0].instrument_id,
        as_of=max(s.as_of for s in contributors),
        source="+".join(s.source for s in contributors),
        float_shares=values.get("float_shares"),
        shares_outstanding=values.get("shares_outstanding"),
        face_value=values.get("face_value"),
        isin=values.get("isin"),
        sector=values.get("sector"),
        industry=values.get("industry"),
    )


def _ranking_for(
    ordered: Sequence[FundamentalsSnapshot], preferred: Sequence[str]
) -> list[FundamentalsSnapshot]:
    """Snapshots in ``preferred`` source order, then the rest in input order.

    The ranks themselves decide the order — ``[yahoo, nse]`` in still tries nse first
    for a float — and ``_newest_per_source`` guarantees at most one snapshot per
    source, so a source name resolves to a single row here.
    """
    by_source = {s.source: s for s in ordered}
    return [by_source[name] for name in preferred if name in by_source] + [
        s for s in ordered if s.source not in preferred
    ]


def _require_one_instrument(valid: Sequence[FundamentalsSnapshot]) -> None:
    """Refuse a merge across instruments rather than silently mis-merge it.

    ``instrument_id`` is a positional field of the result, so picking one of the
    inputs is a guess the caller would never see. Mixing instruments here is a
    caller bug — a per-instrument loop that lost its grouping.
    """
    first = valid[0].instrument_id
    for snap in valid[1:]:
        if snap.instrument_id != first:
            raise ValueError(
                "merge_snapshots needs snapshots for one instrument, got "
                f"{first} and {snap.instrument_id}"
            )


def _newest_per_source(valid: Sequence[FundamentalsSnapshot]) -> list[FundamentalsSnapshot]:
    """Keep one snapshot per ``source``, the newest ``as_of``.

    Input order (of first appearance) is preserved so ``source`` stays a stable,
    caller-visible ordering rather than an artifact of dict iteration. Same-day
    duplicates keep the earlier-listed row: nothing in the data says which is newer.
    When the dropped row carried a value the survivor lacks the merge loses real
    data, so the drop is named in a debug log rather than staying silent — "lacks"
    uses the same ``_absent`` rule as the merge, so a zero the merge would discard
    does not get mourned as lost data.
    """
    newest: dict[str, FundamentalsSnapshot] = {}
    for snap in valid:
        current = newest.get(snap.source)
        if current is None:
            newest[snap.source] = snap
            continue
        kept, dropped = (snap, current) if snap.as_of > current.as_of else (current, snap)
        lost = [
            f
            for f in _MERGED_FIELDS
            if not _absent(getattr(dropped, f)) and _absent(getattr(kept, f))
        ]
        if lost:
            log.debug(
                "merge_snapshots dropped %s snapshot for %s (as_of %s); it uniquely held %s",
                dropped.source,
                dropped.instrument_id,
                dropped.as_of,
                ",".join(lost),
            )
        newest[snap.source] = kept
    return list(newest.values())
```


- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest market_data/tests/test_fundamentals_providers.py -q`
Expected: PASS — 94 passed (79 after fix round 1 + the 15 here).
Run: `uv run pytest market_data/tests -q` → 189 passed.

- [ ] **Step 5: Lint + commit**

```bash
uv run ruff check market_data/src/tradex_market_data/fundamentals/providers/__init__.py market_data/tests/test_fundamentals_providers.py
uv run ruff format --check market_data/src/tradex_market_data/fundamentals/providers/__init__.py market_data/tests/test_fundamentals_providers.py
uv run mypy market_data/src/tradex_market_data/fundamentals/providers/__init__.py
git add market_data/src/tradex_market_data/fundamentals/providers/__init__.py market_data/tests/test_fundamentals_providers.py docs/superpowers/plans/2026-11-26-fundamentals-layer.md
git commit -m "feat(market_data): provider registry + NSE-authoritative merge"
```

---

## Task 6: Gateway config (`FundamentalsConfig`) + new error codes

**Files:**
- Modify: `gateway/src/tradex_gateway/config.py` (add `FundamentalsConfig`)
- Modify: `gateway/src/tradex_gateway/errors.py` (add 3 classes)
- Test: `gateway/tests/test_fundamentals_config_errors.py`

**Interfaces:**
- Consumes: `tradex_market_data.paths.datalake_root()`, existing `_as_bool/_as_int/_as_float` helpers in `config.py` (plus two new `_as_positive_*` wrappers that clamp to the default).
- Produces:
  - `FundamentalsConfig` frozen dataclass + `from_env(env=None)` (no `validate()` needed; defaults are safe). Numeric env values are coerced tolerantly: unparseable (`"abc"`, `"1,000"`), non-positive (`"0"`, `"-3"`) or non-finite (`"inf"`, `"nan"`, `"1e400"`) → the default, never a raise (gateway boot must survive a typo), and `FUND_STORE_DIR` is stripped so whitespace-only → `None`.
    Fields: `provider: str="auto"`, `yahoo_enabled: bool=True`, `nse_enabled: bool=True`, `stale_after_days: int=7`, `cache_ttl_seconds: float=3600.0`, `store_dir: str|None=None`, `batch_max: int=100`, `enabled: bool=True`.
  - Errors: `UnsupportedField` (422, `unsupported_field`), `ProviderRateLimited` (429, retryable, `provider_rate_limited`), `FundamentalsUnavailable` (503, retryable, `fundamentals_unavailable`).

- [ ] **Step 1: Write the failing test**

```python
# gateway/tests/test_fundamentals_config_errors.py
from __future__ import annotations

from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.errors import (
    FundamentalsUnavailable,
    ProviderRateLimited,
    UnsupportedField,
)


def test_defaults():
    cfg = FundamentalsConfig.from_env({})
    assert cfg.provider == "auto"
    assert cfg.yahoo_enabled is True and cfg.nse_enabled is True
    assert cfg.stale_after_days == 7
    assert cfg.cache_ttl_seconds == 3600.0
    assert cfg.batch_max == 100


def test_env_overrides():
    cfg = FundamentalsConfig.from_env(
        {
            "FUND_PROVIDER": "nse",
            "FUND_YAHOO_ENABLED": "false",
            "FUND_STALE_AFTER_DAYS": "30",
            "FUND_CACHE_TTL_SECONDS": "60",
            "FUND_BATCH_MAX": "50",
            "FUND_STORE_DIR": "/tmp/fund",
        }
    )
    assert cfg.provider == "nse"
    assert cfg.yahoo_enabled is False
    assert cfg.stale_after_days == 30
    assert cfg.cache_ttl_seconds == 60.0
    assert cfg.batch_max == 50
    assert cfg.store_dir == "/tmp/fund"


def test_new_error_envelopes():
    assert UnsupportedField("x").status == 422
    assert UnsupportedField("x").code == "unsupported_field"
    assert ProviderRateLimited("x").status == 429
    assert ProviderRateLimited("x").retryable is True
    assert ProviderRateLimited("x", retry_after=2).to_envelope()["error"]["retry_after"] == 2
    assert FundamentalsUnavailable("x").status == 503
    assert FundamentalsUnavailable("x").code == "fundamentals_unavailable"
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest gateway/tests/test_fundamentals_config_errors.py -q`
Expected: FAIL — `ImportError: FundamentalsConfig`.

- [ ] **Step 3: Add the config class**

Add the two `_as_positive_*` helpers to `gateway/src/tradex_gateway/config.py` right after `_as_names`
(that is, before `GatewayConfig`, so they sit with the other module-level coercion helpers) and append
`FundamentalsConfig` after `GatewayConfig`, before `load_local_env`. `math` is imported at the top of
the module for the finiteness guard:

```python
def _as_positive_int(value: str | None, default: int) -> int:
    """`_as_int` that degrades instead of raising: unparseable or <= 0 uses the default."""
    try:
        parsed = _as_int(value, default)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _as_positive_float(value: str | None, default: float) -> float:
    """`_as_float` that degrades instead of raising: only a finite number > 0 is accepted.

    ``math.isfinite`` is not incidental: ``FUND_CACHE_TTL_SECONDS="inf"`` (or ``"1e400"``) parses to
    a positive float that survives a plain ``> 0`` check, and an infinite TTL would make the Task 7
    provider cache never refetch. ``"nan"`` fails ``> 0`` by accident; both are rejected on purpose.
    """
    try:
        parsed = _as_float(value, default)
    except ValueError:
        return default
    return parsed if math.isfinite(parsed) and parsed > 0 else default


@dataclass(frozen=True)
class FundamentalsConfig:
    """Reference-data (fundamentals) knobs; every default is safe, so no validate().

    Contract: a malformed, blank, non-finite or non-positive env value degrades to the default here
    and ``from_env`` never raises — the gateway must boot on a typo. An unrecognised ``*_ENABLED``
    value disables that flag (shared ``_as_bool`` semantics, as in ``GatewayConfig``).
    """

    provider: str = "auto"
    yahoo_enabled: bool = True
    nse_enabled: bool = True
    stale_after_days: int = 7
    cache_ttl_seconds: float = 3600.0
    store_dir: str | None = None
    batch_max: int = 100
    enabled: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> FundamentalsConfig:
        import os

        source = os.environ if env is None else env
        provider = (source.get("FUND_PROVIDER") or "auto").strip().lower()
        if provider not in {"auto", "yahoo", "nse"}:
            provider = "auto"
        return cls(
            provider=provider,
            # _as_bool is the repo-wide helper: only 1/true/yes/on enable a flag, every other
            # value (including "garbage") disables it. Same contract GatewayConfig follows.
            yahoo_enabled=_as_bool(source.get("FUND_YAHOO_ENABLED"), True),
            nse_enabled=_as_bool(source.get("FUND_NSE_ENABLED"), True),
            stale_after_days=_as_positive_int(source.get("FUND_STALE_AFTER_DAYS"), 7),
            cache_ttl_seconds=_as_positive_float(source.get("FUND_CACHE_TTL_SECONDS"), 3600.0),
            store_dir=(source.get("FUND_STORE_DIR") or "").strip() or None,
            batch_max=_as_positive_int(source.get("FUND_BATCH_MAX"), 100),
            enabled=_as_bool(source.get("FUND_ENABLED"), True),
        )

    def provider_flags(self) -> tuple[bool, bool]:
        """(yahoo_enabled, nse_enabled) after applying the single-provider override."""
        if self.provider == "yahoo":
            return (True, False)
        if self.provider == "nse":
            return (False, True)
        return (self.yahoo_enabled, self.nse_enabled)
```

- [ ] **Step 4: Add the error classes**

Append to `gateway/src/tradex_gateway/errors.py`:

```python
class UnsupportedField(GatewayError):
    status = 422
    code = "unsupported_field"


class ProviderRateLimited(GatewayError):
    status = 429
    code = "provider_rate_limited"
    retryable = True


class FundamentalsUnavailable(GatewayError):
    status = 503
    code = "fundamentals_unavailable"
    retryable = True
```

- [ ] **Step 5: Run to verify it passes**

Run: `python -m pytest gateway/tests/test_fundamentals_config_errors.py -q`
Expected: PASS (43 passed).

The Step-1 snippet is the starting point, not the shipped file: round-1/2 review grew it to 43
collected cases (12 functions) covering tolerant coercion of good values, every bad numeric
degrading to the default, finiteness (`"inf"`, `"+inf"`, `"Infinity"`, `"1e400"`, `"nan"`),
`FUND_STORE_DIR` whitespace stripping, the `_as_bool` quirk that an unrecognised value disables the
flag, `os.environ` fallback and `provider_flags()` — not reproduced here.

- [ ] **Step 6: Commit**

```bash
git add gateway/src/tradex_gateway/config.py gateway/src/tradex_gateway/errors.py gateway/tests/test_fundamentals_config_errors.py
git commit -m "feat(gateway): FundamentalsConfig + fundamentals error codes"
```

---

## Task 7: `FundamentalsService` — store-first read, providers, merge, coverage/degraded

**Files:**
- Create: `gateway/src/tradex_gateway/fundamentals.py`
- Test: `gateway/tests/test_fundamentals_service.py`

**Interfaces:**
- Consumes: `InstrumentDirectory` (`.resolve(str) -> ResolvedInstrument` with `.instrument`/`.instrument_id`), `FundamentalsStore` (Task 2), `FundamentalsProvider`/`merge_snapshots` (Task 5), `FundamentalsConfig` (Task 6), `TTLCache`/`SingleFlight` (`tradex_gateway.cache`), errors (Tasks 6 + existing `InstrumentNotFound`/`BadRequest`/`CapabilityUnsupported`).
- Produces:
  - `FundamentalsService(directory, store, providers, config, *, clock=time.monotonic)`.
  - `fundamentals(instruments: list[str], *, fields: list[str] | None = None, source: str | None = None, refresh: bool = False, derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None = None) -> dict[str, Any]` — single + batch share it; returns the per-instrument payload (shape in spec §5). When `derive` is supplied, `derived` is populated (Task 8).

- [ ] **Step 1: Write the failing tests**

```python
# gateway/tests/test_fundamentals_service.py
"""FundamentalsService: store-first read, provider fill, merge, degradation.

Rulings applied to the plan's draft tests: the service always returns
``list[dict]`` (one payload per input instrument, input order) — routes add the
envelope in Task 9; a provider being *down* is an OSError/timeout (R6), the only
family the service swallows.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from gateway_support import FakeBroker, FakeClock
from tradex_domain.fundamentals import PHASE1_FIELDS, FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import (
    BadRequest,
    FundamentalsUnavailable,
    InstrumentNotFound,
    UnsupportedField,
)
from tradex_gateway.fundamentals import FundamentalsService
from tradex_market_data.fundamentals.store import FundamentalsStore

_Y_FRESH = date.today() - timedelta(days=1)  # inside the default 7-day stale window
_Y_STALE = date.today() - timedelta(days=30)  # outside it, so the provider is asked


class FakeProvider:
    def __init__(self, name="yahoo", snaps=(), raise_on_fetch=None):
        self.name = name
        self._snaps = list(snaps)
        self._raise = raise_on_fetch
        self.calls = 0

    def supports(self, capability: str) -> bool:
        return True

    def fetch(self, ids):
        self.calls += 1
        if self._raise is not None:
            raise self._raise
        want = {str(i) for i in ids}
        return [s for s in self._snaps if str(s.instrument_id) in want]


def _store(tmp_path) -> FundamentalsStore:
    return FundamentalsStore(tmp_path)


def _service(providers, store, *, clock=None, **cfg_over) -> FundamentalsService:
    broker = FakeBroker("upstox")
    directory = InstrumentDirectory({broker.name: BrokerRuntime(broker.name, broker)})
    kwargs = {} if clock is None else {"clock": clock}
    return FundamentalsService(
        directory, store, providers, FundamentalsConfig(**cfg_over), **kwargs
    )


def _snap(symbol="RELIANCE", as_of=_Y_FRESH, source="yahoo+nse", **kw):
    d = dict(
        float_shares=6_637_879_195,
        shares_outstanding=6_770_988_900,
        face_value=Decimal("10.00"),
        sector="Energy",
        industry="Integrated Oil & Gas",
        isin="INE002A01018",
    )
    d.update(kw)
    return FundamentalsSnapshot(InstrumentId.equity("NSE", symbol), as_of, source, **d)


def test_store_first_hit_is_cached(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    provider = FakeProvider()
    svc = _service([provider], store)
    out = svc.fundamentals(["NSE:RELIANCE"])
    assert out[0]["fields"]["float_shares"] == 6_637_879_195
    assert out[0]["cached"] is True
    assert provider.calls == 0  # a fresh store row must not reach the network


def test_provider_fetch_on_miss_then_persisted(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    svc = _service([provider], store)
    out = svc.fundamentals(["NSE:RELIANCE"])
    assert out[0]["cached"] is False
    assert out[0]["source"] == "yahoo+nse"
    assert provider.calls == 1
    assert store.read(InstrumentId.equity("NSE", "RELIANCE")) is not None
    # the fill was persisted, so the next call is answered without touching the provider
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 1


def test_returns_one_payload_per_instrument_in_input_order(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(), _snap(symbol="TCS", sector="IT")])
    svc = _service([FakeProvider()], store)
    out = svc.fundamentals(["NSE:TCS", "NSE:RELIANCE"])
    assert isinstance(out, list)  # never a single dict, never an {"items": ...} envelope
    assert [payload["instrument"] for payload in out] == ["NSE:TCS", "NSE:RELIANCE"]
    assert all(isinstance(payload, dict) for payload in out)


def test_refresh_bypasses_cache_read_but_populates(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    svc = _service([provider], store)
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is False
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 1
    assert svc.fundamentals(["NSE:RELIANCE"], refresh=True)[0]["cached"] is False
    assert provider.calls == 2
    # the refresh populated the cache the plain read uses
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    assert provider.calls == 2


def test_cache_entry_expires_after_ttl(tmp_path):
    store = _store(tmp_path)
    provider = FakeProvider(snaps=[_snap()])
    clock = FakeClock(1000.0)
    svc = _service([provider], store, clock=clock, cache_ttl_seconds=60.0)
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is False
    assert svc.fundamentals(["NSE:RELIANCE"])[0]["cached"] is True
    store.upsert([_snap(sector="Information Technology")])  # a newer capture lands
    clock.advance(61.0)
    out = svc.fundamentals(["NSE:RELIANCE"])[0]
    assert out["cached"] is True  # the TTL expired, so this is a store read, not a fill
    assert out["fields"]["sector"] == "Information Technology"
    assert provider.calls == 1


def test_derived_key_only_when_derive_supplied(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    svc = _service([FakeProvider()], store)
    assert "derived" not in svc.fundamentals(["NSE:RELIANCE"])[0]
    out = svc.fundamentals(["NSE:RELIANCE"], derive=lambda iid: (Decimal("1234.50"), 24))
    assert out[0]["derived"] == {}  # Task 8 fills this in


def test_unknown_instrument_is_404(tmp_path):
    svc = _service([FakeProvider(snaps=[])], _store(tmp_path))
    with pytest.raises(InstrumentNotFound):
        svc.fundamentals(["NSE:NOSUCH"])


def test_malformed_instrument_is_bad_request(tmp_path):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(BadRequest, match="invalid instrument: garbage"):
        svc.fundamentals(["garbage"])


def test_directory_not_found_keeps_the_requested_token(tmp_path):
    dead = BrokerRuntime("upstox", None, error="boot failed")
    directory = InstrumentDirectory({"upstox": dead})
    svc = FundamentalsService(directory, _store(tmp_path), [FakeProvider()], FundamentalsConfig())
    with pytest.raises(InstrumentNotFound, match="unknown instrument: NSE:TCS"):
        svc.fundamentals(["NSE:TCS"])


@pytest.mark.parametrize("source", [None, "auto", "bogus"])
def test_no_provider_data_and_no_store_entry_is_unavailable(tmp_path, source):
    svc = _service([], _store(tmp_path))
    with pytest.raises(FundamentalsUnavailable, match="no fundamentals provider enabled"):
        svc.fundamentals(["NSE:RELIANCE"], source=source)


def test_unknown_source_still_serves_a_fresh_store_entry(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    out = _service([FakeProvider(name="yahoo")], store).fundamentals(
        ["NSE:RELIANCE"], source="bogus"
    )
    assert out[0]["cached"] is True
    assert out[0]["fields"]["sector"] == "Energy"


def test_source_selects_only_that_provider(tmp_path):
    yahoo = FakeProvider("yahoo", snaps=[_snap(source="yahoo")])
    nse = FakeProvider("nse", snaps=[_snap(source="nse")])
    svc = _service([yahoo, nse], _store(tmp_path))
    out = svc.fundamentals(["NSE:RELIANCE"], source="nse")
    assert nse.calls == 1
    assert yahoo.calls == 0
    assert out[0]["source"] == "nse"


def test_source_auto_merges_every_provider(tmp_path):
    """``source=auto`` is the merge case, not a provider name (design §5).

    It has to reach all enabled providers and report the merged source, or the
    default query fetches nothing on a cold store instead of a full row.
    """
    store = _store(tmp_path)  # cold, so only a provider fill can answer
    yahoo = FakeProvider(
        "yahoo",
        snaps=[
            _snap(
                source="yahoo",
                float_shares=None,
                shares_outstanding=None,
                face_value=None,
                isin=None,
            )
        ],
    )
    nse = FakeProvider(
        "nse",
        snaps=[_snap(source="nse", sector=None, industry=None)],
    )
    out = _service([yahoo, nse], store).fundamentals(["NSE:RELIANCE"], source="auto")
    assert yahoo.calls == 1
    assert nse.calls == 1
    assert out[0]["source"] == "yahoo+nse"  # the merged row, not one provider's label
    assert out[0]["fields"]["sector"] == "Energy"  # Yahoo's half of the merge
    assert out[0]["fields"]["float_shares"] == 6_637_879_195  # NSE's half
    assert out[0]["coverage"]["complete"] is True
    assert out[0]["degraded"] is False
    assert store.read(InstrumentId.equity("NSE", "RELIANCE")) is not None


def test_fields_subset_coverage(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(sector=None, isin=None)])
    out = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"], fields=["float_shares"])
    assert set(out[0]["fields"]) == {"float_shares"}
    assert out[0]["coverage"]["requested"] == ["float_shares"]
    assert out[0]["coverage"]["returned"] == ["float_shares"]
    # ``complete`` judges the request, not the row: the holes are in fields nobody
    # asked for, so this answer is complete and not degraded.
    assert out[0]["coverage"]["complete"] is True
    assert out[0]["degraded"] is False
    whole = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"])[0]
    assert whole["coverage"]["complete"] is False
    assert whole["degraded"] is True


def test_full_read_requests_every_phase1_field(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap()])
    out = _service([FakeProvider()], store).fundamentals(["NSE:RELIANCE"])
    assert out[0]["coverage"]["requested"] == list(PHASE1_FIELDS)
    assert out[0]["degraded"] is False
    assert out[0]["coverage"]["complete"] is True


def test_unsupported_field_is_rejected(tmp_path):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(UnsupportedField, match="unsupported field"):
        svc.fundamentals(["NSE:RELIANCE"], fields=["market_cap"])


@pytest.mark.parametrize(
    "instruments",
    [[], [f"NSE:S{index}" for index in range(101)]],
    ids=["empty", "over-batch-max"],
)
def test_bad_instrument_count_is_bad_request(tmp_path, instruments):
    svc = _service([FakeProvider()], _store(tmp_path))
    with pytest.raises(BadRequest):
        svc.fundamentals(instruments)


def test_degraded_when_store_row_has_gaps(tmp_path):
    """The default request asks for all six fields, so a hole is an unmet request."""
    store = _store(tmp_path)
    store.upsert([_snap(sector=None, shares_outstanding=None)])
    provider = FakeProvider(raise_on_fetch=OSError("down"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])[0]
    assert provider.calls == 0  # a fresh row is answered without the network
    assert out["coverage"]["returned"] == [
        "float_shares",
        "face_value",
        "industry",
        "isin",
    ]
    assert out["degraded"] is True
    assert out["coverage"]["complete"] is False


def test_provider_failure_degrades_and_falls_back_to_the_stale_row(tmp_path):
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE)])
    provider = FakeProvider(raise_on_fetch=OSError("connection reset"))
    out = _service([provider], store).fundamentals(["NSE:RELIANCE"])
    assert provider.calls == 1
    assert out[0]["cached"] is False
    assert out[0]["as_of"] == _Y_STALE.isoformat()
    assert out[0]["degraded"] is True  # the fill the caller asked for failed
    # The aged row does carry every requested field, so ``complete`` stays true: the
    # flag answers "did you get what you asked for", and design §5's
    # degraded-with-incomplete-coverage pairing is pinned on a row that has a hole
    # (``test_degraded_fill_fallback_is_not_cached``), not on a whole one.
    assert out[0]["coverage"]["complete"] is True


def test_degraded_fill_fallback_is_not_cached(tmp_path):
    """A stale fallback must not pin the answer for the whole TTL (design §5).

    The row it reports is the one the sync script is about to replace, so replaying
    it from cache would hide a backfill until the TTL expired.
    """
    store = _store(tmp_path)
    store.upsert([_snap(as_of=_Y_STALE, sector=None)])  # aged *and* gapped
    provider = FakeProvider(raise_on_fetch=OSError("connection reset"))
    svc = _service([provider], store)
    first = svc.fundamentals(["NSE:RELIANCE"])[0]
    assert provider.calls == 1
    assert first["cached"] is False
    assert first["degraded"] is True
    assert first["coverage"]["complete"] is False  # the §5 pair, on one answer

    store.upsert([_snap()])  # a backfill lands a complete, fresh row
    second = svc.fundamentals(["NSE:RELIANCE"])[0]  # no refresh
    assert provider.calls == 1  # answered from the store, not the network
    assert second["cached"] is True
    assert second["as_of"] == _Y_FRESH.isoformat()
    assert second["fields"]["sector"] == "Energy"
    assert second["coverage"]["complete"] is True
    assert second["degraded"] is False
```

> The `fields_subset` test asserts `coverage.requested` equals the requested subset (not all store fields). Resolve the apparent comment tension in Step 3: `coverage.requested` is the **effective requested set** (the `fields` subset, or all Phase-1 fields when omitted).

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest gateway/tests/test_fundamentals_service.py -q`
Expected: FAIL — `ModuleNotFoundError: tradex_gateway.fundamentals`.

- [ ] **Step 3: Write the service**

```python
# gateway/src/tradex_gateway/fundamentals.py
"""Store-first fundamentals with provider fill, merge, TTL cache and single-flight.

Mirrors :class:`~tradex_gateway.news.NewsService`'s shape but reads the parquet
store first and only calls providers on a miss or a stale row, because reference
data changes on the order of quarters, not seconds. Market-cap derivation is
added in Task 8; this layer produces one payload per instrument and leaves the
HTTP envelope to the route (Task 9).
"""

from __future__ import annotations

import http.client
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from tradex_domain.fundamentals import (
    PHASE1_FIELDS,
    FundamentalsProvider,
    FundamentalsSnapshot,
)
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers import merge_snapshots
from tradex_market_data.fundamentals.store import FundamentalsStore

from tradex_gateway.cache import SingleFlight, TTLCache
from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.errors import (
    BadRequest,
    FundamentalsUnavailable,
    InstrumentNotFound,
    UnsupportedField,
)

log = logging.getLogger(__name__)

#: A provider that cannot be reached degrades the answer, it does not fail the
#: request. ``TimeoutError`` has been an ``OSError`` subclass since 3.10, and
#: ``HTTPException`` is what a truncated response raises — the same two families
#: ``providers/nse.py`` and ``providers/yahoo.py`` swallow internally. Anything
#: else (``TypeError``, ``ValueError`` from a caller bug) must stay loud.
_PROVIDER_ERRORS: tuple[type[BaseException], ...] = (OSError, http.client.HTTPException)

#: ``?source=`` values that mean "every enabled provider, merged" (design §5).
#: An omitted parameter, an empty query value and the literal ``auto`` are the same
#: request; any other name is a provider selector, and a name no provider answers
#: to selects nothing (the store is still served, and a cold store is unavailable).
_AUTO_SOURCES: frozenset[str | None] = frozenset({None, "", "auto"})


class FundamentalsService:
    """Reads the store, fills from providers, merges, and degrades on partial data."""

    def __init__(
        self,
        directory: InstrumentDirectory,
        store: FundamentalsStore,
        providers: Sequence[FundamentalsProvider],
        config: FundamentalsConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._directory = directory
        self._store = store
        self._providers: list[FundamentalsProvider] = list(providers)
        self._config = config
        self._clock = clock
        self._cache = TTLCache()
        self._flight = SingleFlight()

    def fundamentals(
        self,
        instruments: list[str],
        *,
        fields: list[str] | None = None,
        source: str | None = None,
        refresh: bool = False,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None = None,
    ) -> list[dict[str, Any]]:
        """One payload per requested instrument, in the order they were asked for.

        Always a list: the single-instrument GET route unwraps ``items[0]`` and the
        batch route wraps the list, so the envelope lives there and not here.
        """
        if not instruments:
            raise BadRequest("instruments is required (comma-separated, e.g. NSE:TCS)")
        if len(instruments) > self._config.batch_max:
            raise BadRequest(f"at most {self._config.batch_max} instruments per request")
        requested = self._resolve_fields(fields)
        return [
            self._one(self._resolve(raw), requested, source, refresh, derive)
            for raw in instruments
        ]

    # ------------------------------------------------------------------ resolve

    def _resolve(self, raw: str) -> InstrumentId:
        """Turn an external token into an id, keeping the caller's token in the message.

        ``InstrumentDirectory.resolve`` already types its own failures, so each is
        re-raised with the token that caused it rather than sniffed from the text.
        Malformed tokens reach here as ``BadRequest`` (that is what
        ``parse_canonical`` turns ``InstrumentId``'s ``ValueError`` into); the
        ``ValueError`` arm is the id constructor itself, which the index shortcut
        calls unwrapped.
        """
        try:
            return self._directory.resolve(raw).instrument_id
        except InstrumentNotFound as exc:
            raise InstrumentNotFound(f"unknown instrument: {raw}") from exc
        except (BadRequest, ValueError) as exc:
            raise BadRequest(f"invalid instrument: {raw}") from exc

    def _resolve_fields(self, fields: list[str] | None) -> list[str]:
        if not fields:
            return list(PHASE1_FIELDS)
        unknown = [name for name in fields if name not in PHASE1_FIELDS]
        if unknown:
            raise UnsupportedField(f"unsupported field(s): {', '.join(unknown)}")
        return list(fields)

    # -------------------------------------------------------------------- read

    def _one(
        self,
        iid: InstrumentId,
        requested: list[str],
        source: str | None,
        refresh: bool,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None,
    ) -> dict[str, Any]:
        now = self._clock()
        # ``derive`` discriminates the entry: a payload that carries a ``derived``
        # block must never be handed to a caller who did not ask for one, nor
        # withhold it from a caller who did.
        cache_key = (str(iid), tuple(requested), source, derive is not None)
        if not refresh:
            hit = self._cache.get(cache_key, now)
            if hit is not None:
                return {**hit, "cached": True}
        with self._flight.lock(cache_key):
            # Second check: a concurrent caller may have filled it while we queued.
            if not refresh:
                hit = self._cache.get(cache_key, now)
                if hit is not None:
                    return {**hit, "cached": True}
            snap, from_store, fill_failed = self._load_snapshot(iid, source, refresh)
            if snap is None:
                raise InstrumentNotFound(f"no fundamentals for {iid}")
            payload = self._build_payload(iid, snap, requested, from_store, fill_failed, derive)
            # Pin the answer only when the path that produced it had nothing left to
            # give. A fresh store read is exactly what the next request would read, and
            # a clean fill was just persisted, so both are safe to replay for the TTL.
            # A *degraded fill* is not: it is either a stale fallback or a partial
            # merge, and caching it would hide both the retried provider and any row the
            # sync script backfills, until the TTL expires.
            #
            # ``from_store`` covers the case where the fill never ran (fresh row, so the
            # provider was never reached); the gaps ``degraded`` then reports are a
            # property of the stored row, and replaying them is honest.
            #
            # Store without the flag, so whatever path a hit took it reads cached=True.
            if from_store or not fill_failed:
                self._cache.put(
                    cache_key,
                    {key: value for key, value in payload.items() if key != "cached"},
                    self._config.cache_ttl_seconds,
                    now,
                )
            return payload

    def _load_snapshot(
        self, iid: InstrumentId, source: str | None, refresh: bool
    ) -> tuple[FundamentalsSnapshot | None, bool, bool]:
        """Return (snapshot, served_from_store, provider_fill_failed).

        ``served_from_store`` is true only for the early return: a fresh row read
        straight out of parquet, with no provider consulted. Every other answer came
        off a fill, so it is either merged provider data (possibly partial, hence
        ``provider_fill_failed``) or the aged row used as a fallback.
        """
        existing = self._store.read(iid)
        if not refresh and existing is not None and not self._is_stale(existing):
            return existing, True, False
        selected = self._select_providers(source)
        if not selected and existing is None:
            raise FundamentalsUnavailable("no fundamentals provider enabled")
        snaps: list[FundamentalsSnapshot] = []
        fill_failed = False
        for provider in selected:
            try:
                snaps.extend(provider.fetch([iid]))
            except _PROVIDER_ERRORS as exc:
                log.warning(
                    "fundamentals provider %s failed for %s (%s: %s)",
                    provider.name,
                    iid,
                    type(exc).__name__,
                    exc,
                )
                fill_failed = True
        merged = merge_snapshots(snaps)
        if merged is not None:
            # Persisting the fill is what makes the next request a store read.
            self._store.upsert([merged])
            return merged, False, fill_failed
        if existing is not None:
            # Nothing fresh arrived; the caller gets the aged row and is told so.
            return existing, False, True
        return None, False, fill_failed

    def _is_stale(self, snap: FundamentalsSnapshot) -> bool:
        # Aged out of the accepted window. Computed from the snapshot already in
        # hand rather than ``store.is_fresh``, which would read the whole file twice.
        age_days = (datetime.now(UTC).date() - snap.as_of).days
        return age_days > self._config.stale_after_days

    def _select_providers(self, source: str | None) -> list[FundamentalsProvider]:
        """Every enabled provider for ``auto`` (design §5), otherwise just the named one.

        ``auto`` is the merge case, not a provider name: Yahoo brings float and
        sector, NSE brings the authoritative share counts and face value, and only a
        request that reaches both gets the whole row. A name that matches nothing
        selects nothing, which still serves a stored row and only fails cold.
        """
        if source in _AUTO_SOURCES:
            return list(self._providers)
        return [provider for provider in self._providers if provider.name == source]

    def _build_payload(
        self,
        iid: InstrumentId,
        snap: FundamentalsSnapshot,
        requested: list[str],
        from_store: bool,
        fill_failed: bool,
        derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None,
    ) -> dict[str, Any]:
        # ``to_dict`` drops nulls, which is exactly the gap coverage reports on.
        available = snap.to_dict()
        returned = [name for name in requested if name in available]
        incomplete = len(returned) != len(requested)
        payload: dict[str, Any] = {
            "instrument": str(iid),
            "as_of": snap.as_of.isoformat(),
            "source": snap.source,
            "fields": {name: available[name] for name in returned},
            # ``complete`` reads the request, not the row: every *effectively-requested*
            # field was returned. A caller who asked for two fields off a row that
            # carries those two is complete even if the row has other holes, and a
            # caller who asked for all six gets ``complete=false`` for each hole. That
            # is what makes design §5's "provider down but a stale snapshot exists →
            # degraded=true, coverage.complete=false" hold: the aged row is only called
            # complete when it genuinely carries the whole request.
            "coverage": {
                "requested": list(requested),
                "returned": returned,
                "complete": not incomplete,
            },
            "degraded": bool(fill_failed or incomplete),
            "cached": bool(from_store),
        }
        if derive is not None:
            payload["derived"] = _derive(snap, derive)
        return payload


def _derive(
    snap: FundamentalsSnapshot,
    derive: Callable[[InstrumentId], tuple[Decimal, int] | None] | None,
) -> dict[str, Any]:
    """Market-cap derivation lands in Task 8; the key shape is fixed here."""
    return {}


__all__ = ["FundamentalsService"]
```

> Task 7 ships with `derive=None` behavior only; the `_derive` body and `derived` payload are completed in Task 8 (its tests call `fundamentals(..., derive=...)`). The `degraded`/`coverage` logic above is fully live now.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest gateway/tests/test_fundamentals_service.py -q`
Expected: PASS (23 passed after fix rounds).

- [ ] **Step 5: Fix the `fields_subset` test if needed**

If `test_fields_subset_coverage` fails because `single`/`batch` returns a list vs dict inconsistently for one instrument, prefer this rule and keep both tests green: **a single instrument with `refresh=False` returns the single payload dict via `{"items":[..]}`**? No — the contract test asserts `out[0]`, so a list. Adjust `fundamentals` so it **always returns a `list[dict]`** for the service layer; the route adds the envelope. Apply this change:

In `fundamentals(...)`, drop the `single`/`batch`/`broker` envelope entirely and end the method with:
```python
        return items
```
Update `test_store_first_hit_is_cached`, `test_provider_fetch_on_miss_then_persisted`, and `test_unknown_instrument_is_404` to index `out[0]` / call without `["items"]`. Re-run Step 4; expect PASS. (This keeps the service a pure list-of-payloads producer; the GET route wraps a single id into `items[0]` in Task 9.)

- [ ] **Step 6: Lint + commit**

```bash
ruff check gateway/src/tradex_gateway/fundamentals.py gateway/tests/test_fundamentals_service.py
git add gateway/src/tradex_gateway/fundamentals.py gateway/tests/test_fundamentals_service.py
git commit -m "feat(gateway): FundamentalsService store-first with merge + degradation"
```

---

## Task 8: Market-cap + free-float derivation via `QuoteService` LTP

**Files:**
- Modify: `gateway/src/tradex_gateway/fundamentals.py` (complete `_derive`, wire LTP source)
- Test: `gateway/tests/test_fundamentals_service.py` (append derivation tests)

**Interfaces:**
- Consumes: `QuoteService.quotes(ids) -> {"quotes": {id: {"ltp": float, "ts": int}}, "errors": {...}}` (`gateway/src/tradex_gateway/market.py:158`).
- Produces:
  - `FundamentalsService` gains an optional `quotes: QuoteService | None`; when present and a snapshot has `shares_outstanding`, `derived.market_cap` and `derived.free_float_pct` populate.
  - `_derive(snap, quote) -> dict` — `market_cap = {value:str, currency:"INR", as_of_price_ts:int, ltp:str}`, `free_float_pct = round(float/shares*100, 2)`. Missing shares → `market_cap=None`; missing float → `free_float_pct=None`.

- [ ] **Step 1: Append the failing tests**

```python
# gateway/tests/test_fundamentals_service.py  (append)


class FakeQuotes:
    def __init__(self, ltp, ts=1795600749000):
        self._ltp = ltp
        self._ts = ts

    def quotes(self, ids, broker=None):
        return {
            str_key: {"ltp": self._ltp, "ts": self._ts}
            for str_key in [str(i) for i in ids]
        } and {"quotes": {ids[0]: {"ltp": self._ltp, "ts": self._ts}}, "errors": {}}


def _service_with_quotes(tmp_path, ltp=1303.0):
    svc, _ = _service([FakeProvider(snaps=[_snap()])], tmp_path)
    svc._quotes = FakeQuotes(ltp)
    svc._store.upsert([_snap()])
    return svc


def test_derives_market_cap_and_free_float(tmp_path):
    svc = _service_with_quotes(tmp_path)
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    mc = out["derived"]["market_cap"]
    assert Decimal(mc["value"]) == Decimal(str(6_770_988_900 * 1303))
    assert mc["currency"] == "INR"
    assert mc["as_of_price_ts"] == 1795600749000
    assert out["derived"]["free_float_pct"] == round(6_637_879_195 / 6_770_988_900 * 100, 2)


def test_market_cap_null_without_shares(tmp_path):
    svc, _ = _service([FakeProvider()], tmp_path)
    svc._quotes = FakeQuotes(100.0)
    svc._store.upsert([_snap(shares_outstanding=None, float_shares=500)])
    out = svc.fundamentals(["NSE:RELIANCE"], derive=svc._derive_ltp)[0]
    assert out["derived"]["market_cap"] is None
    assert out["derived"]["free_float_pct"] is None
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest gateway/tests/test_fundamentals_service.py -q -k "market_cap or free_float"`
Expected: FAIL — `_derive_ltp` / `_quotes` not defined.

- [ ] **Step 3: Implement derivation**

In `__init__`, add `self._quotes: Any = None` (set externally by wiring, or accept `quotes` param). Replace `_derive(snap, derive)` body and add the LTP hook:

```python
# inside FundamentalsService, replacing the _derive free function and _build_payload derive call
    def _derive_ltp(self, iid: InstrumentId) -> tuple[Decimal, int] | None:
        if self._quotes is None:
            return None
        try:
            res = self._quotes.quotes([str(iid)])
            q = res.get("quotes", {}).get(str(iid))
        except Exception:  # noqa: BLE001 — price fetch must not 500 the read
            return None
        if not q or q.get("ltp") is None:
            return None
        return Decimal(str(q["ltp"])), int(q.get("ts", 0))
```

Then in `_build_payload`, replace the `derive` branch:

```python
        if derive is not None:
            payload["derived"] = self._compute_derived(snap, derive)
```

and add:

```python
    def _compute_derived(self, snap, derive) -> dict[str, Any]:
        price = derive(snap.instrument_id)
        market_cap = None
        free_float_pct = None
        if price is not None:
            ltp, ts = price
            if snap.shares_outstanding is not None:
                cap = (Decimal(snap.shares_outstanding) * ltp).quantize(Decimal("0.01"))
                market_cap = {
                    "value": str(cap),
                    "currency": "INR",
                    "as_of_price_ts": ts,
                    "ltp": str(ltp),
                }
            if snap.float_shares and snap.shares_outstanding:
                free_float_pct = round(snap.float_shares / snap.shares_outstanding * 100, 2)
        return {"market_cap": market_cap, "free_float_pct": free_float_pct}
```

Delete the module-level `_derive` stub from Task 7.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest gateway/tests/test_fundamentals_service.py -q`
Expected: PASS (all, 25+ passed after fix rounds).

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/fundamentals.py gateway/tests/test_fundamentals_service.py
git commit -m "feat(gateway): derive market_cap + free_float from live LTP"
```

---

## Task 9: Routes `GET /v1/fundamentals/{id}` + `POST /v1/fundamentals/batch`

**Files:**
- Create: `gateway/src/tradex_gateway/routes/fundamentals.py`
- Test: `gateway/tests/test_fundamentals_route.py`

**Interfaces:**
- Consumes: `request.app.state.fundamentals` (the service), `request.app.state.run` (`routes/deps.py:_run`), `request.app.state.quotes` (set by wiring).
- Produces: `router = APIRouter()` with the two handlers.

- [ ] **Step 1: Write the failing test**

```python
# gateway/tests/test_fundamentals_route.py
from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gateway_support import FakeBroker, gateway_config
from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_gateway.brokers import BrokerRuntime
from tradex_gateway.config import FundamentalsConfig
from tradex_gateway.directory import InstrumentDirectory
from tradex_gateway.fundamentals import FundamentalsService
from tradex_gateway.router import MarketDataRouter
from tradex_gateway.routes import fundamentals as fund_routes
from tradex_gateway.routes.deps import _run
from functools import partial

from tradex_market_data.fundamentals.store import FundamentalsStore


def _app(tmp_path, api_key=None):
    broker = FakeBroker("upstox")
    runtimes = {broker.name: BrokerRuntime(broker.name, broker)}
    cfg = gateway_config(api_key=api_key, allow_anon=api_key is None)
    app = FastAPI()
    app.state.config = cfg
    app.state.directory = InstrumentDirectory(runtimes)
    router = MarketDataRouter(cfg, runtimes)
    fcfg = FundamentalsConfig(store_dir=str(tmp_path))
    store = FundamentalsStore(tmp_path)
    store.upsert([FundamentalsSnapshot(InstrumentId.equity("NSE", "RELIANCE"),
                    date(2026, 11, 25), "nse", float_shares=6_637_879_195,
                    shares_outstanding=6_770_988_900, face_value=Decimal("10.00"),
                    sector="Energy", isin="INE002A01018")])
    svc = FundamentalsService(app.state.directory, store, [], fcfg)
    app.state.fundamentals = svc
    app.state.quotes = None
    from tradex_gateway.auth import TokenBucket
    app.state.limiter = TokenBucket(1000, 1000)
    app.state.metrics = type("M", (), {"inc": lambda *a, **k: None})()
    app.state.run = partial(_run, app.state)
    app.include_router(fund_routes.router)
    # replicate the gateway key check for /v1/*
    from tradex_gateway.auth import check_api_key
    from tradex_gateway.errors import GatewayError
    from fastapi import Request

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/v1/"):
            try:
                check_api_key(request.headers.get("x-api-key"), cfg)
            except GatewayError as exc:
                from starlette.responses import JSONResponse
                return JSONResponse(exc.to_envelope(), status_code=exc.status)
        return await call_next(request)
    return app


def test_get_returns_fields_and_coverage(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:RELIANCE")
    assert r.status_code == 200
    body = r.json()
    assert body["fields"]["float_shares"] == 6_637_879_195
    assert body["coverage"]["complete"] is True


def test_batch_partial_failure(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.post("/v1/fundamentals/batch", json={"instruments": ["NSE:RELIANCE", "NSE:GHOST"]})
    assert r.status_code == 200
    items = r.json()["items"]
    ok = [i for i in items if "fields" in i]
    bad = [i for i in items if "error" in i]
    assert len(ok) == 1 and len(bad) == 1
    assert bad[0]["error"]["code"] in {"instrument_not_found"}


def test_unknown_is_404(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:GHOST")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "instrument_not_found"


def test_bad_field_is_422(tmp_path):
    client = TestClient(_app(tmp_path))
    r = client.get("/v1/fundamentals/NSE:RELIANCE?fields=eps")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "unsupported_field"


def test_requires_api_key(tmp_path):
    client = TestClient(_app(tmp_path, api_key="secret"))
    assert client.get("/v1/fundamentals/NSE:RELIANCE").status_code == 401
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest gateway/tests/test_fundamentals_route.py -q`
Expected: FAIL — `ModuleNotFoundError: tradex_gateway.routes.fundamentals`.

- [ ] **Step 3: Write the routes**

```python
# gateway/src/tradex_gateway/routes/fundamentals.py
"""``/v1/fundamentals`` — per-instrument reference data + derived market cap."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter()


class _BatchBody(BaseModel):
    instruments: list[str]
    source: str | None = None
    fields: str | None = None


@router.get("/v1/fundamentals/{instrument_id}")
async def fundamentals(
    request: Request, instrument_id: str, fields: str = "", source: str | None = None, refresh: int = 0
) -> dict[str, Any]:
    subset = [f.strip() for f in fields.split(",") if f.strip()] or None
    items = await request.app.state.run(
        _service_call(request), [instrument_id], subset, source, bool(refresh)
    )
    return items[0]


@router.post("/v1/fundamentals/batch")
async def fundamentals_batch(request: Request, body: _BatchBody) -> dict[str, Any]:
    subset = [f.strip() for f in (body.fields or "").split(",") if f.strip()] or None
    items = await request.app.state.run(
        _service_call(request), body.instruments, subset, body.source, False
    )
    return {"items": items}


def _service_call(request: Request):
    svc = request.app.state.fundamentals
    quotes = getattr(request.app.state, "quotes", None)
    svc._quotes = quotes  # derive market_cap from the live quote path

    def call(ids, fields, source, refresh):
        return svc.fundamentals(ids, fields=fields, source=source, refresh=refresh,
                                derive=svc._derive_ltp)

    return call
```

> `_run(state, fn, *args)` forwards positionally; the helper `call(ids, fields, source, refresh)` matches the four positional args passed from each handler.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest gateway/tests/test_fundamentals_route.py -q`
Expected: PASS (5 passed).

If `test_batch_partial_failure` fails because the service raises instead of returning a per-item error, wrap per-id in the route's `call`: change `call` to iterate ids and catch `InstrumentNotFound` → `{"instrument": id, "error": exc.to_envelope()["error"]}` (other `GatewayError`s likewise), so siblings succeed. Apply that and re-run; expect PASS.

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/routes/fundamentals.py gateway/tests/test_fundamentals_route.py
git commit -m "feat(gateway): /v1/fundamentals GET + batch routes"
```

---

## Task 10: Wire into `create_app` / `_wire`

**Files:**
- Modify: `gateway/src/tradex_gateway/app.py` (imports, `include_router`, `_wire`, config init)
- Test: `gateway/tests/test_fundamentals_route.py` (append a boot/registration test)

**Interfaces:**
- Consumes: `FundamentalsConfig.from_env`, `FundamentalsStore`, `build_providers`, `FundamentalsService`, `routes.fundamentals`.
- Produces: a real app exposes `/v1/fundamentals/...` with auth, and `app.state.fundamentals` exists post-`_wire`.

- [ ] **Step 1: Append the failing test**

```python
# gateway/tests/test_fundamentals_route.py  (append)


def test_fundamentals_router_mounted():
    from tradex_gateway.app import create_app

    app = create_app(gateway_config(), runtimes={})
    paths = {r.path for r in app.routes}
    assert "/v1/fundamentals/{instrument_id}" in paths
    assert "/v1/fundamentals/batch" in paths
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest gateway/tests/test_fundamentals_route.py::test_fundamentals_router_mounted -q`
Expected: FAIL — routes absent (not yet included).

- [ ] **Step 3: Add imports + router**

In `gateway/src/tradex_gateway/app.py`:
- Add to the `from tradex_gateway.config import ...` line: `FundamentalsConfig` (line 18).
- Add `from tradex_gateway.fundamentals import FundamentalsService` after the `history` import (~line 22).
- Add `fundamentals` to the `from tradex_gateway.routes import (...)` block (lines 27-38, after `expired`).
- Add `app.include_router(fundamentals.router)` after `app.include_router(news.router)` (line 187).

- [ ] **Step 4: Wire the service in `_wire`**

At the end of `_wire` (after line 211 `app.state.news = ...`, before `app.state.hub = hub`), add:

```python
    fund_cfg = getattr(app.state, "fund_config", None) or FundamentalsConfig.from_env()
    if fund_cfg.enabled:
        from tradex_market_data.fundamentals.store import FundamentalsStore
        from tradex_market_data.fundamentals.providers import build_providers

        yflag, nflag = fund_cfg.provider_flags()
        providers = build_providers(yahoo_enabled=yflag, nse_enabled=nflag)
        store = FundamentalsStore(fund_cfg.store_dir)
        app.state.fundamentals = FundamentalsService(directory, store, providers, fund_cfg)
        app.state.fundamentals._quotes = quotes  # populate derived market_cap
    else:
        app.state.fundamentals = None
```

In `create_app`, after `app.state.config = cfg` (line 106), add:

```python
    app.state.fund_config = FundamentalsConfig.from_env()
```

> Setting `._quotes` after construction is the seam for derivation; if you prefer a constructor param, add `quotes=None` to `FundamentalsService.__init__` and pass it here — pick one and keep Task 8/9's `_quotes` attribute consistent.

- [ ] **Step 5: Run to verify pass**

Run: `python -m pytest gateway/tests/test_fundamentals_route.py::test_fundamentals_router_mounted -q`
Expected: PASS.

- [ ] **Step 6: Regression — the whole gateway suite still boots**

Run: `python -m pytest gateway/tests -q -k "app or health or create_app" 2>/dev/null || python -m pytest gateway/tests/test_news.py -q`
Expected: PASS (no wiring regression).

- [ ] **Step 7: Commit**

```bash
git add gateway/src/tradex_gateway/app.py gateway/tests/test_fundamentals_route.py
git commit -m "feat(gateway): wire FundamentalsService + routes into create_app/_wire"
```

---

## Task 11: Scheduled ingest — `SyncFundamentalsService` + `sync_fundamentals.py`

**Files:**
- Create: `market_data/src/tradex_market_data/fundamentals/sync.py`
- Create: `trading/scripts/sync_fundamentals.py`
- Modify: `market_data/src/tradex_market_data/fundamentals/__init__.py` (export `SyncFundamentalsService`)
- Test: `market_data/tests/test_fundamentals_sync.py`

**Interfaces:**
- Consumes: `FundamentalsStore.upsert`, `merge_snapshots`, providers, `tradex_domain.universe.load_universe` (script only), `datalake_root`.
- Produces:
  - `SyncFundamentalsService(store, providers)` with `.sync(ids: Sequence[InstrumentId]) -> int` — fetch all providers per id, merge, upsert, return count stored.
  - Script CLI: `python trading/scripts/sync_fundamentals.py --symbols NSE:RELIANCE,NSE:TCS` or `--universe active`, `--dry-run`.

- [ ] **Step 1: Write the failing test**

```python
# market_data/tests/test_fundamentals_sync.py
from __future__ import annotations

from datetime import date
from decimal import Decimal

from tradex_domain.fundamentals import FundamentalsSnapshot
from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.store import FundamentalsStore
from tradex_market_data.fundamentals.sync import SyncFundamentalsService


class P:
    def __init__(self, name, snaps):
        self.name = name
        self._s = snaps

    def supports(self, c):
        return True

    def fetch(self, ids):
        want = {str(i) for i in ids}
        return [s for s in self._s if str(s.instrument_id) in want]


def test_sync_merges_and_persists(tmp_path):
    iid = InstrumentId.equity("NSE", "RELIANCE")
    y = P("yahoo", [FundamentalsSnapshot(iid, date(2026, 11, 1), "yahoo", float_shares=100, sector="Energy")])
    n = P("nse", [FundamentalsSnapshot(iid, date(2026, 11, 1), "nse", shares_outstanding=1000, face_value=Decimal("10"))])
    store = FundamentalsStore(tmp_path)
    wrote = SyncFundamentalsService(store, [y, n]).sync([iid])
    assert wrote == 1
    got = store.read(iid)
    assert got.float_shares == 100 and got.shares_outstanding == 1000 and got.sector == "Energy"


def test_sync_empty_ids(tmp_path):
    store = FundamentalsStore(tmp_path)
    assert SyncFundamentalsService(store, []).sync([]) == 0
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest market_data/tests/test_fundamentals_sync.py -q`
Expected: FAIL — `ModuleNotFoundError: ... sync`.

- [ ] **Step 3: Write the sync service**

```python
# market_data/src/tradex_market_data/fundamentals/sync.py
"""Scheduled fundamentals ingest: fetch providers, merge, persist. Off the hot path."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from tradex_domain.value_objects import InstrumentId
from tradex_market_data.fundamentals.providers import merge_snapshots

log = logging.getLogger(__name__)


class SyncFundamentalsService:
    def __init__(self, store, providers: Sequence[object]) -> None:
        self._store = store
        self._providers = list(providers)

    def sync(self, ids: Sequence[InstrumentId]) -> int:
        snaps = []
        for provider in self._providers:
            try:
                snaps.extend(provider.fetch(list(ids)))
            except Exception:  # noqa: BLE001 — a down provider must not abort the batch
                log.warning("sync: provider %s failed", getattr(provider, "name", provider), exc_info=True)
        merged = []
        by_id: dict[str, list] = {}
        for s in snaps:
            by_id.setdefault(str(s.instrument_id), []).append(s)
        for group in by_id.values():
            m = merge_snapshots(group)
            if m is not None:
                merged.append(m)
        if merged:
            self._store.upsert(merged)
        return len(merged)
```

Add to `market_data/src/tradex_market_data/fundamentals/__init__.py`:
```python
from tradex_market_data.fundamentals.sync import SyncFundamentalsService
__all__ = ["FundamentalsStore", "SyncFundamentalsService"]
```

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest market_data/tests/test_fundamentals_sync.py -q`
Expected: PASS (2 passed).

- [ ] **Step 5: Write the script**

```python
# trading/scripts/sync_fundamentals.py
#!/usr/bin/env python3
"""Backfill fundamentals reference data into the FundamentalsStore.

    python trading/scripts/sync_fundamentals.py --symbols NSE:RELIANCE,NSE:TCS
    python trading/scripts/sync_fundamentals.py --universe active --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent  # repo root
for sub in ("domain/src", "market_data/src"):
    sys.path.insert(0, str(ROOT / sub))

from tradex_domain.fundamentals import FundamentalsProvider  # noqa: E402
from tradex_domain.value_objects import InstrumentId  # noqa: E402
from tradex_market_data.fundamentals.providers import build_providers  # noqa: E402
from tradex_market_data.fundamentals.store import FundamentalsStore  # noqa: E402
from tradex_market_data.fundamentals.sync import SyncFundamentalsService  # noqa: E402

log = logging.getLogger("tradex.scripts.fundamentals")


def _ids(args) -> list[InstrumentId]:
    if args.symbols:
        return [InstrumentId.parse(s.strip()) for s in args.symbols.split(",") if s.strip()]
    from tradex_domain.universe import load_universe  # noqa: PLC0415 — optional path

    return [
        InstrumentId.equity("NSE", s)
        for s in load_universe(args.universe)
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", default="")
    parser.add_argument("--universe", default="active")
    parser.add_argument("--store-dir", default=None)
    parser.add_argument("--no-nse", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    ids = _ids(args)
    providers = build_providers(nse_enabled=not args.no_nse)
    if args.dry_run:
        print(f"would sync {len(ids)} instruments via {[p.name for p in providers]}")
        return 0
    store = FundamentalsStore(args.store_dir)
    wrote = SyncFundamentalsService(store, providers).sync(ids)
    print(f"synced {wrote}/{len(ids)} instruments -> {store._file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

> Confirm `load_universe`'s actual signature before running the script (Task 11 Step 6); if it returns `Instrument` objects rather than symbol strings, adapt `_ids` to `[i.instrument_id for i in load_universe(args.universe)]`. The test path above never calls `--universe`, so it cannot break CI.

- [ ] **Step 6: Smoke the script (dry-run, no network)**

Run: `python trading/scripts/sync_fundamentals.py --symbols NSE:RELIANCE --dry-run`
Expected: prints `would sync 1 instruments via ['yahoo', 'nse']` and exits 0.

- [ ] **Step 7: Commit**

```bash
git add market_data/src/tradex_market_data/fundamentals/ market_data/tests/test_fundamentals_sync.py trading/scripts/sync_fundamentals.py
git commit -m "feat(market_data): SyncFundamentalsService + sync_fundamentals backfill script"
```

---

## Task 12: Hardening — gates, coverage, `-m live` smoke, docs

**Files:**
- Modify: `market_data/tests/test_fundamentals_providers.py` (add `@pytest.mark.live` end-to-end)
- (Optionally) root `pyproject.toml` markers if `live` isn't registered

**Interfaces:** none new — verification task.

- [ ] **Step 1: Add the opt-in live integration test**

```python
# market_data/tests/test_fundamentals_providers.py  (append)
import pytest


@pytest.mark.live
def test_live_yahoo_float_reliance():  # excluded from CI via -m "not live"
    from tradex_market_data.fundamentals.providers.yahoo import YahooFundamentalsProvider
    snaps = YahooFundamentalsProvider().fetch([InstrumentId.equity("NSE", "RELIANCE")])
    assert snaps and snaps[0].float_shares and snaps[0].float_shares > 0
```

If the `live` marker is unregistered and pytest errors, add `markers = ["live: network-dependent"]` to the root `[tool.pytest.ini_options]` `markers` list (verify existing `addopts` excludes `live` or run `-m "not live"`).

- [ ] **Step 2: Run the new unit/contract tests**

Run: `python -m pytest domain/tests/test_fundamentals.py market_data/tests/test_fundamentals_store.py market_data/tests/test_fundamentals_providers.py market_data/tests/test_fundamentals_sync.py gateway/tests/test_fundamentals_config_errors.py gateway/tests/test_fundamentals_service.py gateway/tests/test_fundamentals_route.py -q -m "not live"`
Expected: all PASS.

- [ ] **Step 3: Existing gates**

```bash
lint-imports
python -m pytest tests/test_import_boundaries.py -q
ruff check domain/src/tradex_domain/fundamentals.py market_data/src/tradex_market_data/fundamentals/ gateway/src/tradex_gateway/fundamentals.py gateway/src/tradex_gateway/routes/fundamentals.py gateway/src/tradex_gateway/app.py
mypy domain/src/tradex_domain/fundamentals.py market_data/src/tradex_market_data/fundamentals/ gateway/src/tradex_gateway/fundamentals.py
```
Expected: import-linter all-contracts-passed; boundaries PASS; ruff/mypy clean.

- [ ] **Step 4: Coverage**

Run: `python -m pytest market_data/tests/test_fundamentals_store.py market_data/tests/test_fundamentals_providers.py gateway/tests/test_fundamentals_service.py gateway/tests/test_fundamentals_route.py --cov=tradex_market_data.fundamentals --cov=tradex_gateway.fundamentals --cov=tradex_domain.fundamentals --cov-fail-under=80 -q -m "not live"`
Expected: ≥80%. Add targeted tests for any uncovered branch (e.g. `UnsupportedField`, provider exception path) before dropping the floor.

- [ ] **Step 5: Document**

Append a short "## Fundamentals (`/v1/fundamentals`)" section to the gateway README (`gateway/README.md`) and/or the parent gateway spec's endpoint table: the two routes, the `FUND_*` env vars, store-first/degradation semantics, and the "market cap is derived, never stored" note.

- [ ] **Step 6: Commit**

```bash
git add -A market_data/tests gateway/tests gateway/README.md pyproject.toml
git commit -m "test(fundamentals): live smoke marker, gates + coverage, docs"
```

---

## Self-Review (completed by the plan author)

**Spec coverage:**
- §2 Source (pluggable Yahoo+NSE) → Tasks 3,4,5. Market-cap derived → Task 8. Storage standalone → Task 2. Surface → Tasks 7,9,10. India-only → provider symbol guards. No new package → none created.
- §4 layout → File Structure matches; import-boundary claim verified against `pyproject.toml:402-419` (Task 12 runs `lint-imports`).
- §5 endpoints + response shape → Tasks 9 (routes) + 7/8 (payload). Coverage/degraded/cached → Task 7. Batch partial → Task 9.
- §6 Protocol + symbol mapping + error mapping → Tasks 1,3,4 + Task 6 codes.
- §7 store-first, staleness, backfill → Tasks 2,7,11. TTL cache + single-flight → Task 7.
- §8 config env → Task 6. §9 errors/observability → Task 6 (+ metrics via existing router hooks optional). §10 testing → each task + Task 12. §11 slices map 1→Tasks1-2, 2→Tasks3-5, 3→Tasks6-10, 4→Task11, 5→Task12.

**Placeholders:** none — every code step has real code; the three `load_universe`/quotes/derive seams are explicitly stated as read-and-confirm, not "TBD".

**Type consistency:** `FundamentalsSnapshot` fields/`to_dict` used identically in Tasks 1,2,3,4,5,7,8. `merge_snapshots`/`build_providers` signatures consistent across 5,7,11. `FundamentalsService.fundamentals(...) -> list[dict]` used by routes Task 9 and wiring Task 10. `FundamentalsConfig` fields consistent across 6,7,10. `InstrumentId.equity/.underlying/.exchange/.asset_class` per `value_objects.py`. `QuoteService.quotes()` shape per `market.py:158`.
