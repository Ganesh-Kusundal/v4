# Live Sync Correctness Fixes 1–6 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make sampled live bars provisional instead of canonical history, pin every ingestion dataset to one standard broker source, trust source timestamps and volume completeness, hand off catch-up from verified coverage, and acknowledge/retry writes without losing or misreporting bars.

**Architecture:** Keep the existing standard broker adapters, `QuoteService`/`MarketDataRouter` pinning, `SyncService`, `ParallelHistoryFetcher`, `ParquetStorage`, and `GapDetector`. Live quote bars gain explicit provisional/source metadata; authoritative history promotes provisional rows under the existing `CONFLICT_REJECT` path, while `GapDetector` ignores provisional rows. Quote and benchmark ingestion are pinned per source, sample timestamps come from the quote payload, volume unknownness is preserved, catch-up runs alongside live polling and retries on incomplete coverage, and the flush path owns bounded retry and ingestion-report accounting.

**Tech Stack:** Python 3.13, pandas, PyArrow, pytest, existing `tradex_domain`/`tradex_market_data`/`tradex_brokers`/`tradex_interfaces` modules.

**Spec:** No separate spec. The source is the 2026-12-17 principal-engineer review of `market_data/src/tradex_market_data/live_sync.py` and connected sync/storage/auth code, findings 1–6 reproduced below.

## Global Constraints

- **Do not commit or stage anything.** The user explicitly requested no commits for this work. Leave every edit unstaged.
- **No real-lake writes and no real broker/network calls.** Every test uses `tmp_path`, in-memory stores, or mocked/stubbed broker and quote-service boundaries. Never run `tradex lake`, `tradex sync`, `reconcile`, the app server, or a live sync against `data/ohlcv`.
- **Keep the standard interfaces.** Use `QuoteService.quotes(..., broker=<name>, pin=True)`, `SyncService.converge`, `ParallelHistoryFetcher`, `ParquetStorage.upsert`, and existing broker adapters. Do not add ad-hoc HTTP clients, token-manager changes, or new broker classes.
- **Preserve storage safety.** All lake writes stay inside the existing `ParquetStorage.upsert`/`lake_lock` path. `CONFLICT_REJECT` remains the ingestion policy; only the explicit provisional-to-authoritative promotion rule in Task 1 may replace a stored row without `CONFLICT_REPLACE`, and authoritative rows are never overwritten by provisional rows.
- **Keep canonical values.** `kind` stays `"equity"` for equities/ETFs and `"index"` for indices; timestamps stored in the lake remain naive IST as produced by existing helpers.
- **Preserve missing-volume semantics.** A missing or invalid volume is not zero. Storage already refuses `NaN` volume with `volume_missing`; live aggregation must not turn unknown into reported zero.
- **Ponytail discipline.** Reuse existing modules and helpers; no new module, CLI command, configuration file, or abstraction layer. New tests go into the existing related test files where possible.
- **Test command shape:** `.venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider <files>` with `PYTHONDONTWRITEBYTECODE=1 TRADEX_LIVE_SYNC_ENABLED=0` when importing app code.

---

## Findings addressed

1. Sampled live prices were stored as ordinary historical candles and never upgraded or marked provisional.
2. Live quote ingestion used the shared unpinned failover router and ignored provider identity, allowing cross-provider cumulative-volume subtraction.
3. Quote timestamps and delayed responses were ignored; a stale quote could be relabeled to the current minute.
4. Catch-up cutoff used completion wall time while live polling waited for catch-up, leaving an uncovered elapsed gap; failed catch-up marked the day attempted and did not retry.
5. Missing volume became zero in adapters/aggregator; first samples, counter resets, and quote gaps were attributed as exact minute volume.
6. Failed flushes were discarded, partial successful writes from `ConflictingObservationError.report` were ignored, and unrelated quote polls cleared write/catch-up errors.

---

### Task 1: Add provisional-row promotion and authoritative gap detection

**Files:**
- Modify: `market_data/src/tradex_market_data/parquet_storage.py` (`_merge_partition` around 885–1003; helper near `_signatures` around 838)
- Modify: `market_data/src/tradex_market_data/gap_detector.py` (`GapDetector.scan` around 245–257)
- Test: `trading/tests/datalake/test_ingestion_contract.py`
- Test: `trading/tests/datalake/test_gap_detector.py`

**Interfaces:**
- Consumes: existing `ParquetStorage.upsert`, `_merge_partition`, `GapDetector.scan`.
- Produces: stored rows may carry an optional `provisional` boolean column. An incoming authoritative row (`provisional` absent, `None`, or `False`) promotes a stored provisional row at the same key even under `CONFLICT_REJECT`, including when OHLCV values are identical. An incoming provisional row never replaces an authoritative row. `GapDetector.scan` ignores rows with truthy `provisional`.

- [ ] **Step 1: Write the failing storage promotion tests**

Add to `trading/tests/datalake/test_ingestion_contract.py`:

```python
def test_provisional_row_is_promoted_by_authoritative_under_conflict_reject(tmp_path):
    store = ParquetStorage(tmp_path)
    sampled = pd.DataFrame([_row("2026-07-01 09:15:00", close=100.0)])
    sampled["provisional"] = True
    assert store.upsert(sampled, conflict=CONFLICT_REJECT) == 1

    authoritative = pd.DataFrame([_row("2026-07-01 09:15:00", close=105.0)])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1

    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 105.0
    assert not bool(stored.iloc[0].get("provisional", False))


def test_provisional_row_never_overwrites_authoritative_row(tmp_path):
    store = ParquetStorage(tmp_path)
    authoritative = pd.DataFrame([_row("2026-07-01 09:15:00", close=105.0)])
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
```

- [ ] **Step 2: Run the failing tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  trading/tests/datalake/test_ingestion_contract.py -k provisional
```

Expected: the promotion tests fail with `ConflictingObservationError` / stored close remains `100.0` because the current merge has no concept of provisional rows.

- [ ] **Step 3: Implement provisional handling in `_merge_partition`**

Add the helper beside `_signatures` in `parquet_storage.py`:

```python
    @staticmethod
    def _provisional_flags(df: pd.DataFrame) -> list[bool]:
        """Rows explicitly marked as sampled/provisional (absent column = authoritative)."""
        if "provisional" not in df.columns:
            return [False] * len(df)
        return [False if pd.isna(value) else bool(value) for value in df["provisional"]]
```

In `_merge_partition`, after `signatures = self._signatures(incoming)` add:

```python
        incoming_provisional = self._provisional_flags(incoming)
        stored_provisional: dict[tuple, bool] = {}
        if existing is not None and not existing.empty:
            for key, provisional in zip(
                self._keys(existing), self._provisional_flags(existing)
            ):
                stored_provisional.setdefault(key, provisional)
```

In the `for pos in keep:` loop, replace the `known is None` / `known == signatures[pos]` / conflict block with:

```python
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
                    symbol,
                    key,
                )
            else:
                refused.append(pos)
                log.error(
                    "ParquetStorage: symbol=%s %s already stored with a different "
                    "observation; the incoming row was refused",
                    symbol,
                    key,
                )
```

This keeps authoritative-vs-authoritative and provisional-vs-provisional conflicts unchanged, never lets provisional overwrite authoritative, and promotes even when OHLCV values match so the flag is cleared. `_prepare_frame` already preserves extra columns, and `_VALUE_COLUMNS` stays OHLCV-only.

- [ ] **Step 4: Make gap detection ignore provisional rows**

Add a failing test to `trading/tests/datalake/test_gap_detector.py`:

```python
    def test_provisional_rows_do_not_close_a_gap(self, tmp_path):
        store = ParquetStorage(tmp_path)
        inst = _FakeInst("RELIANCE")
        sampled = _frame([
            dict(timestamp="2026-07-01 10:00:00", open=100, high=101, low=99, close=100),
            dict(timestamp="2026-07-01 10:01:00", open=100, high=101, low=99, close=100),
        ])
        sampled["provisional"] = True
        store.upsert(sampled)
        detector = GapDetector(store)

        scan = detector.scan(
            [inst], start=datetime(2026, 7, 1, 10, 0),
            end=datetime(2026, 7, 1, 10, 1), timeframe="1m",
            bar_freq="60s", last_1m=dtime(15, 29),
        )
        assert scan.gaps == [(inst, [(datetime(2026, 7, 1, 10, 0),
                                      datetime(2026, 7, 1, 10, 1))])]

        authoritative = _frame([
            dict(timestamp="2026-07-01 10:00:00", open=100, high=105, low=99, close=104),
            dict(timestamp="2026-07-01 10:01:00", open=100, high=101, low=99, close=100),
        ])
        store.upsert(authoritative)
        complete = detector.scan(
            [inst], start=datetime(2026, 7, 1, 10, 0),
            end=datetime(2026, 7, 1, 10, 1), timeframe="1m",
            bar_freq="60s", last_1m=dtime(15, 29),
        )
        assert complete.gaps == []
```

Run it with the targeted test command and confirm it fails because the provisional timestamps are counted as present.

In `GapDetector.scan`, immediately after `existing = self._store.read(...)` (around line 245) add:

```python
            if "provisional" in existing.columns:
                existing = existing[
                    ~existing["provisional"].fillna(False).astype(bool)
                ]
```

- [ ] **Step 5: Run the storage and gap tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  trading/tests/datalake/test_ingestion_contract.py \
  trading/tests/datalake/test_gap_detector.py \
  trading/tests/datalake/test_parquet_storage.py
```

Expected: all pass; existing authoritative conflict, idempotency, and volume-validation tests remain green.

---

### Task 2: Emit provisional metadata from the live sampler

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_OHLCV_COLUMNS` 54–65; `MinuteBarAggregator._finalize` 126–140)
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: Task 1's provisional-aware `ParquetStorage` and `GapDetector`.
- Produces: `MinuteBarAggregator._finalize()` / `rows_to_frame()` include `provisional=True`. Live rows remain distinguishable from authoritative history and can be promoted by Task 1 when history arrives.

- [ ] **Step 1: Write the failing producer test**

In `market_data/tests/test_live_sync.py`, update `test_minute_bar_aggregator_ohlc_and_delta_volume` to assert the new column and flag:

```python
    assert bar["kind"] == "equity"
    assert bar["provisional"] is True
```

and after `frame = rows_to_frame(closed + flushed)` update the expected columns:

```python
    assert list(frame.columns) == [
        "symbol", "exchange", "kind", "timeframe", "timestamp",
        "open", "high", "low", "close", "volume", "provisional",
    ]
    assert frame["provisional"].all()
```

Add a temporary-store integration test to the same file:

```python
def test_live_bar_is_provisional_until_authoritative_history_promotes_it(tmp_path, monkeypatch):
    import pandas as pd
    from tradex_market_data.parquet_storage import CONFLICT_REJECT, ParquetStorage
    from tradex_market_data.live_sync import rows_to_frame

    store = ParquetStorage(tmp_path)
    sampled = rows_to_frame([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 9, 20),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 50, "provisional": True,
    }])
    assert store.upsert(sampled, conflict=CONFLICT_REJECT) == 1

    authoritative = pd.DataFrame([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": "2026-12-16 09:20:00",
        "open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0,
        "volume": 70,
    }])
    assert store.upsert(authoritative, conflict=CONFLICT_REJECT) == 1
    stored = store.read(symbols=["RELIANCE"])
    assert len(stored) == 1
    assert float(stored.iloc[0]["close"]) == 102.0
    assert float(stored.iloc[0]["volume"]) == 70.0
    assert not bool(stored.iloc[0].get("provisional", False))
```

- [ ] **Step 2: Run to see the producer tests fail**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py -k "ohlc_and_delta or provisional"
```

Expected: key or column errors because emitted rows lack `provisional` and `rows_to_frame` drops it.

- [ ] **Step 3: Implement the provisional output**

In `live_sync.py`:

```python
_OHLCV_COLUMNS = [
    "symbol", "exchange", "kind", "timeframe", "timestamp",
    "open", "high", "low", "close", "volume", "provisional",
]
```

In `MinuteBarAggregator._finalize`, add `"provisional": True` to the returned dict. Update any test fixtures that compare exact frame columns.

- [ ] **Step 4: Run the live tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py
```

Expected: all pass, including the promotion integration test.

---

### Task 3: Pin each ingestion dataset to its designated broker source

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_ActiveMinuteBar` 70–81; `MinuteBarAggregator.__init__/reset/ingest` 111–224; `LiveMarketSyncer.__init__` 251–306; `_poll_once` 536–550; `_run_benchmark_catchup` 371–420)
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (`_wire_live_syncer` 280–339)
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: `QuoteService.quotes(instrument_ids, broker=<source>, pin=True)` and `quote_payload`'s existing `"broker"` field; `ParquetStorage` from Task 1.
- Produces: `LiveMarketSyncer` accepts optional `benchmark_broker_name: str | None = None`; each quote call is pinned to the historical broker for ordinary instruments and the benchmark broker for benchmark IDs; emitted rows include `"source"`; provider changes never subtract cumulative volumes across providers.

- [ ] **Step 1: Write failing pinning and provider-mix tests**

Add tests to `market_data/tests/test_live_sync.py` using a recording fake quote service:

```python
class _RecordingQuotes:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def quotes(self, ids, broker=None, *, pin=False, health_key=None, max_age_seconds=0.0):
        self.calls.append((list(ids), broker, pin))
        return {
            "quotes": {
                iid: self.payload(iid, broker) for iid in ids
            },
            "errors": {},
        }
```

Test `_poll_once` with `instruments=[Equity.of("NSE", "RELIANCE")]`, `benchmark_symbols={"NIFTY": ("IDX", "NIFTY")}`, `broker_name="upstox"`, `benchmark_broker_name="dhan"`, and assert the two calls are pinned:

```python
    assert sorted((broker, pin) for _, broker, pin in quotes.calls) == [
        ("dhan", True), ("upstox", True),
    ]
```

Also add an aggregator test where an active bar has `broker="upstox"` with cumulative volume 1,000 and the next minute's quote has `broker="dhan"` with cumulative volume 5,000. Assert the first emitted bar is not assigned a cross-provider delta and the second bar's volume is not 4,000 (after Task 5 it is `None`/incomplete; before Task 5 it starts from a new baseline and never subtracts the prior provider's counter).

- [ ] **Step 2: Run to confirm failure**

Run the new tests with the `test_live_sync.py` command; they fail because `LiveMarketSyncer` calls `quotes(self._instrument_ids)` unpinned and `MinuteBarAggregator` ignores `payload["broker"]`.

- [ ] **Step 3: Pin quote groups and record source on rows**

In `MinuteBarAggregator`:
- Add `source: str = ""` to `_ActiveMinuteBar`.
- Track `self._last_source: dict[str, str] = {}`; clear it in `reset()`.
- In `ingest`, extract `source = str(payload.get("broker") or "").strip().lower()`. If empty, count a rejection and skip the quote. If an active bar exists for the same minute with a different source, skip the mismatched quote (do not mix providers). When opening a new bar, use the previous closed cumulative volume only when the previous source matches; otherwise start at the current cumulative volume. Set `self._last_source[sym] = source` when finalizing/opening.
- Add `"source": bar.source` to the finalized row, and append `"source"` to `_OHLCV_COLUMNS` after `"provisional"` (update exact-column assertions in tests).

In `LiveMarketSyncer.__init__`:

```python
        benchmark_broker_name: str | None = None,
```
```python
        self._benchmark_broker_name = benchmark_broker_name or broker_name
        self._benchmark_ids = {
            f"{exch}:{name}" for exch, name in self._benchmark_symbols.values()
        }
        groups: dict[str, list[str]] = {}
        for iid in self._instrument_ids:
            source = (
                self._benchmark_broker_name
                if iid in self._benchmark_ids
                else self._broker_name
            )
            groups.setdefault(source, []).append(iid)
        self._quote_groups = list(groups.items())
```

Add a `_collect_quotes` helper on `LiveMarketSyncer` that replaces the single unpinned call with one call per group:

```python
    def _collect_quotes(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        quotes: dict[str, dict[str, Any]] = {}
        errors: dict[str, dict[str, Any]] = {}
        for source, ids in self._quote_groups:
            try:
                res = self._quote_service.quotes(ids, broker=source, pin=True)
            except Exception as exc:  # noqa: BLE001 — keep other source healthy
                errors[ids[0]] = {"code": "quote_call_failed", "message": str(exc)}
                continue
            group_quotes = res.get("quotes") if isinstance(res, dict) else {}
            if not isinstance(group_quotes, dict):
                group_quotes = {}
            group_errors = res.get("errors") if isinstance(res, dict) else {}
            if isinstance(group_errors, dict):
                errors.update(group_errors)
            for iid, payload in group_quotes.items():
                actual = str(payload.get("broker") or "").strip().lower()
                if actual and actual != source:
                    errors[iid] = {
                        "code": "provider_mismatch",
                        "message": f"expected {source}, got {actual}",
                    }
                    continue
                quotes[iid] = payload
        return quotes, errors
```

`_poll_once` calls `quotes, errors = self._collect_quotes()` instead of the single unpinned call.

In `_run_benchmark_catchup`, use `self._benchmark_broker_name` instead of the class-name heuristic, and pass it to `ParallelHistoryFetcher({self._benchmark_broker_name: self._benchmark_broker}, ...)`. For its upsert, use `CONFLICT_REJECT` (Task 1 promotes provisional benchmark rows); catch `ConflictingObservationError`, log the report conflict count, and return `report.rows_written` rather than silently replacing stored observations.

In `interfaces/src/tradex_interfaces/fastapi_app.py`, when `benchmark_broker` is selected from the Dhan runtime, pass `benchmark_broker_name="dhan"`; otherwise pass `broker_name`. Construct `LiveMarketSyncer(..., benchmark_broker_name=...)`.

- [ ] **Step 4: Update existing test fixtures**

Every live-sync test payload must include `"broker"` (for example `"broker": "upstox"`), and the existing `test_live_market_syncer_catchup_and_incremental_flush` quote service must accept `broker=`/`pin=` keyword arguments or be a callable stub with that signature. Update `test_minute_bar_aggregator_supports_benchmark_symbols` payloads with `"broker": "dhan"` and update `rows_to_frame` column assertions to include `"source"`.

- [ ] **Step 5: Run tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py \
  interfaces/tests/test_market_data_routes.py
```

Expected: all pass; pinned source calls and provider-mismatch rejection are verified.

---

### Task 4: Use quote source timestamps and receipt time for freshness/bucketing

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`ingest` 142–224; `_poll_once` 536–550; `_run_loop` 552–578)
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: existing `quote_payload` `"ts"` epoch-ms field and `to_ist_naive`/`IST` helpers.
- Produces: `MinuteBarAggregator.ingest(quotes, received_at)` accepts only quotes whose source timestamp `ts` lies in the same IST minute as `received_at` and no more than `5s` in the future; stale, missing, or cross-minute-delayed quotes are dropped and counted, never relabeled. `LiveMarketSyncer._poll_once()` captures receipt time after the quote request returns.

- [ ] **Step 1: Write the failing timestamp tests**

Add a helper to `market_data/tests/test_live_sync.py`:

```python
def _epoch_ms(day: str, clock: str) -> int:
    return int(datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST).timestamp() * 1000)
```

Add tests:

```python
def test_previous_day_quote_is_not_relabelled_to_today():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-15", "15:29:00"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg.rejection_counts().get("stale_or_future_timestamp") == 1


def test_delayed_response_using_source_timestamp_buckets_by_receipt_minute():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "09:59:58"),
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 9, 59, 55, tzinfo=IST),
    )
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:03"),
            "ltp": 2501.0, "volume": 1100,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert [(row["timestamp"], row["close"]) for row in closed] == [
        (datetime(2026, 12, 16, 9, 59), 2500.0),
    ]
    assert agg._active["RELIANCE"].minute_start == datetime(2026, 12, 16, 10, 0)


def test_quote_without_timestamp_is_rejected():
    agg = MinuteBarAggregator()
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ltp": 2500.0, "volume": 1000,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    assert closed == []
    assert agg.rejection_counts().get("missing_timestamp") == 1
```

Also add a syncer test where the quote service advances the injected clock across a minute boundary: `_poll_once` must label the resulting bar with the receipt minute, not the pre-request minute.

- [ ] **Step 2: Run and observe failures**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py -k "timestamp or previous_day or delayed"
```

Expected: stale quotes currently create bars, `rejection_counts` does not exist, and quotes without `ts` are accepted.

- [ ] **Step 3: Implement source-time validation and rejection counts**

Add to `live_sync.py` near `_nonneg_int`:

```python
_QUOTE_FUTURE_SKEW = timedelta(seconds=5)


def _quote_timestamp(payload: dict[str, Any]) -> datetime | None:
    raw = payload.get("ts")
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return to_ist_naive(datetime.fromtimestamp(value / 1000.0, IST))
```

Add `self._rejections: dict[str, int] = {}` to `MinuteBarAggregator.__init__`, clear it in `reset()`, and add:

```python
    def _reject(self, reason: str) -> None:
        self._rejections[reason] = self._rejections.get(reason, 0) + 1

    def rejection_counts(self) -> dict[str, int]:
        return dict(self._rejections)
```

In `ingest`, after resolving `inst`/`sym`/`ltp`/`kind`, validate the source timestamp before mutating active state:

```python
                source_ts = _quote_timestamp(payload)
                if source_ts is None:
                    self._reject("missing_timestamp")
                    continue
                if source_ts.replace(second=0, microsecond=0) != cur_min:
                    self._reject("stale_or_future_timestamp")
                    continue
                if source_ts > cur_ist + _QUOTE_FUTURE_SKEW:
                    self._reject("future_timestamp")
                    continue
```

Because `cur_min` comes from the receipt time, all accepted quotes belong to the current minute and `bar.minute_start` is that minute.

Change `LiveMarketSyncer._poll_once` to take no pre-request timestamp parameter and capture receipt time after quotes:

```python
    def _poll_once(self) -> None:
        quotes, errors = self._collect_quotes()
        received_at = to_ist_naive(self._clock())
        with self._lock:
            self._last_quote_poll_at = received_at.isoformat()
            self._last_quote_count = len(quotes)
            self._last_quote_error_count = len(errors)
        if received_at.time() < MARKET_CLOSE:
            completed = self._aggregator.ingest(quotes, received_at)
        else:
            completed = self._aggregator.flush_due(received_at, force_all=True)
        if completed:
            self._submit_flush(completed)
```

`_collect_quotes` is the per-group pinned quote collection from Task 3 (merged quotes plus errors). Update `_run_loop` to call `self._poll_once()` without a pre-captured time; bar minute/freshness uses `received_at`, the time observed after the quote request returned.

- [ ] **Step 4: Update existing fixtures with `ts`**

Add `"ts": _epoch_ms(day, time)` to every live-sync quote payload; align the fixed clock with those timestamps. Update existing test clock iterators so the clock value used as receipt time matches the quote timestamps. Ensure `_poll_once` calls are updated to no-argument calls in tests.

- [ ] **Step 5: Run tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py
```

Expected: all pass; stale/missing/future timestamps are rejected and delayed responses bucket correctly.

---

### Task 5: Preserve unknown volume and mark incomplete volume bars

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/client.py` (`_quote_from_row` around 391)
- Modify: `brokers/src/tradex_brokers/upstox/client.py` (`_quote_from_row` around 318)
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_nonneg_int` 96–105; `_ActiveMinuteBar` 70–81; `_finalize` 126–140; `ingest` 142–224; `_submit_flush` 499–512)
- Test: `brokers/tests/test_dhan_client.py`, `brokers/tests/test_upstox_client.py`, `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: `Quote.volume` already permits `Quantity | None` (`domain/src/tradex_domain/market.py:133`); storage already refuses missing volume (`REASON_VOLUME_MISSING`); `quote_payload` already serializes `None` as `None`.
- Produces: missing vendor volume stays `None` in `Quote`/quote payload; `MinuteBarAggregator` emits `volume=None` with `quality_flags=("volume_incomplete",)` for first-baseline, missing-sample, counter-reset, or skipped-minute bars; `LiveMarketSyncer._submit_flush` never writes `volume=None` rows and counts them as skipped.

- [ ] **Step 1: Write failing adapter and aggregator tests**

Add to `brokers/tests/test_dhan_client.py`:

```python
    def test_get_quote_missing_volume_stays_none_and_zero_stays_zero(self):
        client, _, _ = _make_client([
            {"data": {"NSE_EQ": {"2885": {"last_price": 2500.0}}}},
            {"data": {"NSE_EQ": {"2885": {"last_price": 2500.0, "volume": 0}}}},
        ])
        missing = client.get_quote(_equity())
        zero = client.get_quote(_equity())
        assert missing.volume is None
        assert zero.volume is not None and zero.volume.value == 0
```

Add the equivalent Upstox test using `_V3_QUOTE_ROW` with `volume` removed and with `volume: 0`.

Add live-sync tests:

```python
def test_missing_volume_is_none_not_zero_in_live_bar():
    agg = MinuteBarAggregator()
    agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:00:05"),
            "ltp": 2500.0, "volume": None,
        }},
        datetime(2026, 12, 16, 10, 0, 5, tzinfo=IST),
    )
    closed = agg.ingest(
        {"NSE:RELIANCE": {
            "instrument": "NSE:RELIANCE", "broker": "upstox",
            "ts": _epoch_ms("2026-12-16", "10:01:05"),
            "ltp": 2501.0, "volume": 1200,
        }},
        datetime(2026, 12, 16, 10, 1, 5, tzinfo=IST),
    )
    assert closed[0]["volume"] is None
    assert closed[0]["quality_flags"] == ("volume_incomplete",)
```

Add a skipped-minute test where a baseline exists at 10:00:55 (`volume=1000`), 10:01 is missing, and the next quote at 10:03:05 has `volume=1600`; assert the returning 10:03 bar has `volume is None` and `quality_flags == ("volume_incomplete",)`, not `600`. Add a counter-reset test where cumulative volume falls from 1000 to 500; assert the reset bar volume is `None`, not `0` or negative.

Update `test_minute_bar_aggregator_ohlc_and_delta_volume`: the first 09:20 bar (first-ever baseline) now has `volume is None` and `quality_flags == ("volume_incomplete",)`; the 09:21 flushed bar remains `70`. Update `test_live_market_syncer_catchup_and_incremental_flush` so the first incomplete bar is not expected to be written as 150; prime a prior baseline (seed an earlier quote/poll) for the case that asserts a complete-volume flush.

- [ ] **Step 2: Run and observe failures**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  brokers/tests/test_dhan_client.py brokers/tests/test_upstox_client.py \
  market_data/tests/test_live_sync.py -k "volume or delta or catchup"
```

Expected: adapters return `Quantity(0)` for missing volume, aggregator returns `0`/numeric deltas for incomplete bars, and new `quality_flags` assertions fail.

- [ ] **Step 3: Fix adapter normalization**

In both `dhan/client.py` and `upstox/client.py` `_quote_from_row`, replace `Quantity(Decimal(str(row.get("volume", 0) or 0)))` with:

```python
        raw_volume = row.get("volume")
        volume = (
            Quantity(Decimal(str(raw_volume)))
            if raw_volume not in (None, "")
            else None
        )
        return Quote(
            ...
            volume=volume,
            ...
        )
```

No change is needed to `quote_payload`: `_qty(None)` already returns `None`.

- [ ] **Step 4: Implement volume completeness in `MinuteBarAggregator`**

Add `_optional_volume` beside `_nonneg_int` (or replace `_nonneg_int` if no other callers):

```python
def _optional_volume(value: Any) -> int | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return int(num)
```

Extend aggregator state:
- `_ActiveMinuteBar`: `start_cum_vol: int | None`, `end_cum_vol: int | None`, `volume_complete: bool = False`, `source: str = ""` (source from Task 3).
- `MinuteBarAggregator.__init__`: `self._prev_closed_cum_vol: dict[str, int] = {}`, `self._last_closed_minute: dict[str, datetime] = {}`; clear both in `reset()`.

Add a helper to open a bar with baseline rules:

```python
    def _open_bar(self, sym, minute, ltp, cum_vol, exchange, kind, source):
        prev_cum = self._prev_closed_cum_vol.get(sym)
        prev_minute = self._last_closed_minute.get(sym)
        consecutive = (
            prev_minute is not None
            and prev_minute + timedelta(minutes=1) == minute
        )
        compatible = self._last_source.get(sym) == source
        if (
            kind != "index"
            and compatible
            and consecutive
            and prev_cum is not None
            and cum_vol is not None
            and cum_vol >= prev_cum
        ):
            start_vol = prev_cum
            complete = True
        else:
            start_vol = cum_vol
            complete = kind == "index"
        self._last_source[sym] = source
        return _ActiveMinuteBar(
            symbol=sym,
            minute_start=minute,
            open=ltp, high=ltp, low=ltp, close=ltp,
            start_cum_vol=start_vol,
            end_cum_vol=cum_vol,
            volume_complete=complete,
            exchange=exchange,
            kind=kind,
            source=source,
        )
```

In `_finalize`:
- index: `volume = 0`, `complete = True`;
- otherwise: `volume = None`, `complete = False` unless `bar.volume_complete` and both cumulative endpoints are not None; when complete use `max(0, end - start)`.
- update `_prev_closed_cum_vol` only when `end_cum_vol is not None` (otherwise pop the old baseline), set `_last_closed_minute[bar.symbol] = bar.minute_start`, and include `"volume": volume`, `"quality_flags": () if complete else ("volume_incomplete",)`.
- In `ingest`, use `cum_vol = 0 if kind == "index" else _optional_volume(payload.get("volume"))`; if any sample in the active bar has `cum_vol is None`, set `bar.volume_complete = False`; update `end_cum_vol` only when `cum_vol` is not None and larger. On minute rollover and for a new symbol, call `_open_bar`. If cumulative volume falls below the previous closed cumulative, `_open_bar` starts a new baseline with `complete=False`; never emit a negative or cross-reset delta.

In `_submit_flush` / `_write_rows`, skip rows whose `volume` is `None`:

```python
        incomplete = [r for r in rows if r.get("volume") is None]
        if incomplete:
            with self._lock:
                self._bars_skipped_incomplete += len(incomplete)
        rows = [r for r in rows if r.get("volume") is not None]
        if not rows:
            return
```

Add `self._bars_skipped_incomplete = 0` in `__init__` and expose it in `status()` (Task 7 finalizes status surface). Never replace `None` with `0` for equity rows.

- [ ] **Step 5: Run tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 TRADEX_LIVE_SYNC_ENABLED=0 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  brokers/tests/test_dhan_client.py \
  brokers/tests/test_upstox_client.py \
  market_data/tests/test_live_sync.py
```

Expected: all pass; missing volume tests see `None`, complete bars still carry exact deltas, incomplete bars are skipped rather than persisted as zero.

---

### Task 6: Hand off catch-up from verified coverage and retry without blocking live polling

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`LiveMarketSyncer.__init__` 251–306; `start`/`stop` 308–339; `_run_catchup` 422–497; `_run_loop` 552–578)
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: existing `SyncService.converge(..., converged=...)`, `last_closed`, `SyncLocked`, and the error/status fields added in Task 7.
- Produces: catch-up runs in a daemon thread while live polling starts immediately; `_catchup_cutoff_ist` advances only to `last_closed(catchup_end, holidays, svc.last_1m)` when `report.converged` is true; incomplete/failed attempts leave the cutoff unchanged and schedule a retry on the same day; live provisional sampling continues during catch-up and during retries.

- [ ] **Step 1: Write failing cutoff, retry, and concurrency tests**

Add to `market_data/tests/test_live_sync.py`:

```python
def test_catchup_cutoff_uses_verified_end_not_completion_clock(monkeypatch):
    import pandas as pd
    from tradex_market_data.sync_service import SyncReport, SyncService

    times = iter([
        datetime(2026, 12, 16, 9, 25, 12, tzinfo=IST),
    ])

    def fake_converge(self, instruments, start, end, *, holidays=None):
        return SyncReport(requested=len(instruments), fetched=1, written=375, converged=True)

    monkeypatch.setattr(SyncService, "converge", fake_converge)
    store = MagicMock()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: next(times),
    )
    syncer._run_catchup(datetime(2026, 12, 16, 9, 20, 10, tzinfo=IST))
    assert syncer.status()["catchup_cutoff_ist"] == "2026-12-16T09:19:00"
    assert syncer.status()["catchup_retry_at"] is None
```

Add a retry test where `converge` first raises `RuntimeError("boom")` (or returns `converged=False`) and assert:
- `status()["catchup_cutoff_ist"]` remains `None` (or previous verified cutoff),
- `status()["catchup_retry_at"]` is set,
- after clock passes retry time, calling the retry hook invokes `converge` again,
- a later successful attempt sets the verified cutoff.

Add a concurrency test using `threading.Event`:
- fake `converge` blocks on `release` event;
- start the syncer (or `_start_catchup`) and wait until the catch-up thread is inside `converge`;
- call `_poll_once()` with a fake pinned quote service; assert a provisional row is accepted/written while catch-up is still blocked;
- release catch-up, join, and assert the final cutoff is the verified pre-catchup end (not completion wall time) and the live provisional minute is not lost.

- [ ] **Step 2: Run and observe failures**

Run the new tests with the `test_live_sync.py` command. Expected: cutoff jumps to completion time, failed catch-up does not schedule a retry, and `_run_catchup` blocks polling.

- [ ] **Step 3: Implement asynchronous catch-up and verified cutoff**

In `LiveMarketSyncer.__init__` add:

```python
        catchup_retry_s: float = 30.0,
```
```python
        self._catchup_retry_s = max(1.0, float(catchup_retry_s))
        self._catchup_thread: threading.Thread | None = None
        self._catchup_in_progress = False
        self._catchup_retry_at: datetime | None = None
        self._last_catchup_success_date: date | None = None
```

Add:

```python
    def _start_catchup(self, now_ist: datetime) -> None:
        with self._lock:
            if self._catchup_in_progress:
                return
            self._catchup_in_progress = True
        thread = threading.Thread(
            target=self._catchup_worker,
            args=(now_ist,),
            name="live-catchup",
            daemon=True,
        )
        self._catchup_thread = thread
        thread.start()

    def _catchup_worker(self, now_ist: datetime) -> None:
        try:
            self._run_catchup(now_ist)
        finally:
            with self._lock:
                self._catchup_in_progress = False

    def _maybe_retry_catchup(self, now_ist: datetime) -> None:
        with self._lock:
            retry_at = self._catchup_retry_at
            in_progress = self._catchup_in_progress
        if retry_at is not None and not in_progress and now_ist >= retry_at:
            self._start_catchup(now_ist)
```

In `_run_catchup`, keep `catchup_end = now_ist` frozen for the historical request and benchmark catch-up:
- call `svc.converge(active_instruments, start_ist, catchup_end, holidays=holidays)`;
- call `_run_benchmark_catchup(catchup_end)`;
- compute `cutoff = last_closed(catchup_end, holidays, svc.last_1m)` only from the frozen request end;
- if `not report.converged`, set the catch-up error (Task 7 field), set `_catchup_retry_at = to_ist_naive(self._clock()) + timedelta(seconds=self._catchup_retry_s)`, store the summary for status, do **not** change `_catchup_cutoff_ist`, and return;
- on success, set `_catchup_cutoff_ist = cutoff`, `_last_catchup_success_date = catchup_end.date()`, `_catchup_retry_at = None`, clear the catch-up error, and only then trigger cache invalidation if rows/benchmarks were written;
- in both `SyncLocked` and generic exception handlers, do not advance `_catchup_cutoff_ist`, do not mark success date, and set `_catchup_retry_at` to the retry deadline.

In `_run_loop`:

```python
    def _run_loop(self) -> None:
        self._start_catchup(to_ist_naive(self._clock()))
        while not self._stop_event.is_set():
            now_ist = to_ist_naive(self._clock())
            if self._is_live_session(now_ist):
                if (
                    self._last_catchup_success_date is not None
                    and now_ist.date() != self._last_catchup_success_date
                ):
                    self._aggregator.reset()
                    self._start_catchup(now_ist)
                self._maybe_retry_catchup(now_ist)
                with self._lock:
                    self._state = "live"
                started = datetime.now()
                try:
                    self._poll_once()
                except Exception as exc:  # noqa: BLE001
                    with self._lock:
                        self._quote_error = f"quote_poll_failed: {exc}"
                    log.warning("live_sync: 5s quote poll failed: %s", exc)
                elapsed = (datetime.now() - started).total_seconds()
                self._stop_event.wait(max(0.2, self._poll_interval_s - elapsed))
            else:
                due = self._aggregator.flush_due(now_ist, force_all=True)
                if due:
                    self._submit_flush(due)
                with self._lock:
                    self._state = "waiting_market"
                self._stop_event.wait(15.0)
```

In `stop()`, join `self._catchup_thread` with the existing timeout after joining the coordinator, without raising. Add `catchup_retry_at` (ISO or `None`) and `catchup_in_progress` to `status()` so the retry behaviour is observable; add matching optional defaults to `LiveSyncStatusResponse`.

- [ ] **Step 4: Update existing tests**

Update `test_live_market_syncer_catchup_and_incremental_flush` and other direct `_run_catchup` tests to supply `converged=True` and account for the async helper where used. Ensure `SyncReport` stubs include `failed`, `skipped`, `elapsed_s`, `converged` as needed for summary.

- [ ] **Step 5: Run tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py
```

Expected: all pass; cutoff is verified end, failures schedule retries, and live polling proceeds during catch-up.

---

### Task 7: Retain/retry flushes, honor ingestion reports, and keep error state truthful

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`__init__` 251–306; `status` 341–362; `_submit_flush` 499–512; `_write_rows` 514–534; `_poll_once` 536–550)
- Modify: `interfaces/src/tradex_interfaces/routes/surface.py` (`LiveSyncStatusResponse` 70–89)
- Test: `market_data/tests/test_live_sync.py`, `interfaces/tests/test_market_data_routes.py`

**Interfaces:**
- Consumes: existing `IngestReport`/`ConflictingObservationError.report` from `parquet_storage.py:231–286`; Task 3/4/6 quote/error/catch-up state.
- Produces: finalized live batches are queued in bounded memory and retried on transient store errors; `ConflictingObservationError` with `report.rows_written > 0` updates counters and cache invalidation; non-retryable conflicts/validation refusals are reported; quote-service per-ID errors and write/catch-up failures remain visible in status and are not cleared by unrelated successful quote polls.

- [ ] **Step 1: Write failing write-path and status tests**

Add to `market_data/tests/test_live_sync.py`:

```python
def test_transient_flush_failure_is_retained_and_retried(monkeypatch):
    from unittest.mock import MagicMock

    class FlakyStore:
        def __init__(self):
            self.calls = 0
            self.rows = []

        def upsert(self, df, *, conflict):
            self.calls += 1
            if self.calls == 1:
                raise OSError("disk busy")
            self.rows.append(df)
            return len(df)

    now = [datetime(2026, 12, 16, 10, 0, tzinfo=IST)]
    store = FlakyStore()
    syncer = LiveMarketSyncer(
        broker=MagicMock(), broker_name="upstox", quote_service=MagicMock(),
        store=store, instruments=[Equity.of("NSE", "RELIANCE")],
        clock=lambda: now[0],
    )
    syncer._submit_flush([{
        "symbol": "RELIANCE", "exchange": "NSE", "kind": "equity",
        "timeframe": "1m", "timestamp": datetime(2026, 12, 16, 10, 0),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 100, "provisional": True, "source": "upstox",
    }])
    assert store.calls == 1
    assert syncer.status()["bars_pending"] == 1
    now[0] = now[0] + timedelta(seconds=6)
    syncer._kick_flush()
    assert store.calls == 2
    assert len(store.rows) == 1
    assert syncer.status()["bars_pending"] == 0
```

This works synchronously because no `start()` was called, so `_flush_executor` is `None`; the second `_kick_flush` observes the backoff deadline has passed and drains the retained batch.

Add a conflict-report test using `ConflictingObservationError(..., IngestReport(rows_in=2, rows_written=1, conflicts=1, conflict_symbols=("X",)))`; assert `bars_written_total == 1`, `bars_rejected`/error reflects the refusal, and `on_bars_written` was called once.

Add a status test:

```python
def test_quote_poll_errors_do_not_clear_write_error():
    # after a write failure sets write_error,
    # a successful poll returning {"quotes": {}, "errors": {"NSE:X": {...}}}
    # must keep the write error and report quote_errors
```

Also add a test for `QuoteService.quotes` returning partial `errors` while some quotes are valid: valid rows are aggregated, error count is recorded, and status does not pretend the poll was clean.

Add to `interfaces/tests/test_market_data_routes.py` a status serialization check that new optional fields are accepted and default correctly when absent.

- [ ] **Step 2: Run and observe failures**

Run the new tests with `test_live_sync.py` and `interfaces/tests/test_market_data_routes.py`. Expected: failed flush is not retried, conflict report counters stay zero, and a later poll clears `last_error`.

- [ ] **Step 3: Implement bounded flush queue and report accounting**

Add constants/fields in `live_sync.py` near `_CLOSE_FLUSH_GRACE`:

```python
_MAX_FLUSH_ATTEMPTS = 5
_MAX_PENDING_BATCHES = 120
```

In `LiveMarketSyncer.__init__` add:
```python
        self._pending_flushes: list[tuple[pd.DataFrame, int, datetime | None]] = []
        self._flush_scheduled = False
        self._bars_pending = 0
        self._bars_skipped_incomplete = 0
        self._bars_rejected = 0
        self._last_quote_error_count = 0
        self._write_error: str | None = None
        self._quote_error: str | None = None
        self._catchup_error: str | None = None
```
Keep `_last_error` only as a compatibility property if needed; expose composed `last_error` in `status()`.

Replace `_submit_flush`/`_write_rows` with a queue-draining path:
- `_submit_flush` filters cutoff and incomplete-volume rows, converts `df = rows_to_frame(rows)`, appends `(df, 0, None)` under lock, increments `_bars_pending`, enforces `_MAX_PENDING_BATCHES` (if full, drop/record error; bounded retry), and calls `_kick_flush()`.
- `_kick_flush` submits `_drain_pending` to the single-worker executor only once (`_flush_scheduled`), or calls `_drain_pending` synchronously when no executor exists.
- `_drain_pending` processes the head batch under lock:
  - if `next_attempt` is in the future, return;
  - call `_write_rows(df)` which returns `True` when the batch is finished (success or non-retryable refusal) and `False` for a transient error;
  - on success/refusal pop batch, decrement `_bars_pending`;
  - on transient failure increment attempts; if attempts `< _MAX_FLUSH_ATTEMPTS`, store `(df, attempts, now + timedelta(seconds=min(60, 5 * 2 ** (attempts - 1))))` and leave it at the head (preserves minute ordering); if exhausted, record `_write_error`, increment failed/rejected metrics, and remove;
  - clear `_flush_scheduled` in `finally`.
- In `_run_loop`, call `self._kick_flush()` each iteration so due retries are submitted; in `stop()`, after joining futures, optionally make one synchronous drain attempt for due batches without network operations.

Update `_write_rows`:
- normal `upsert(df, conflict=CONFLICT_REJECT)` returns `written`; update `_bars_written_total += int(written)`, `_last_bar_minute` from successfully handled rows, clear `_write_error` only if no pending errors, call `_on_bars_written` when `written > 0`.
- `except ConflictingObservationError as exc`: use `report = exc.report`; `accepted = int(report.rows_written)`; if `accepted > 0`, update `_bars_written_total`, set `_last_bar_minute` conservatively from the frame, and call `_on_bars_written()`; increment `_bars_rejected += report.conflicts + report.rejected`; set `_write_error = f"conflict: {exc}"`; return `True` (do not retry the refused batch).
- `except Exception as exc`: set `_write_error = f"bar_flush_failed: {exc}"`; return `False` for retry.

Update `_poll_once`/`_collect_quotes` to consume `res["errors"]`:
- maintain `_last_quote_error_count = len(errors)`;
- set `_quote_error = None if not errors else f"quote_errors: {len(errors)}"` only after a completed poll (do not clear `_write_error` or `_catchup_error`);
- preserve valid quotes from partial results;
- if `quotes` is empty and errors are present, do not clear error state; log status.
- When a group call raises, record a quote error and continue other groups.

Update `status()` to return:
```python
                "last_error": self._write_error or self._quote_error or self._catchup_error,
                "write_error": self._write_error,
                "quote_error": self._quote_error,
                "catchup_error": self._catchup_error,
                "catchup_retry_at": (
                    self._catchup_retry_at.isoformat()
                    if self._catchup_retry_at is not None else None
                ),
                "catchup_in_progress": self._catchup_in_progress,
                "bars_pending": self._bars_pending,
                "bars_skipped_incomplete": self._bars_skipped_incomplete,
                "bars_rejected": self._bars_rejected,
                "last_quote_error_count": self._last_quote_error_count,
```
Add matching optional fields with defaults to `LiveSyncStatusResponse` in `surface.py`.

- [ ] **Step 4: Run tests**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 TRADEX_LIVE_SYNC_ENABLED=0 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py \
  interfaces/tests/test_market_data_routes.py
```

Expected: retries recover transient writes, conflict reports account accepted rows and invalidate caches, and status errors are not cleared by unrelated quote polls.

---

### Task 8: Cross-finding regression sweep and verification

**Files:**
- No production files; run the targeted test suites and inspect diffs only.
- Review coverage: every finding 1–6 has a test that fails before its task and passes after.

- [ ] **Step 1: Run the focused regression suite**

```bash
PYTHONDONTWRITEBYTECODE=1 TRADEX_LIVE_SYNC_ENABLED=0 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider \
  market_data/tests/test_live_sync.py \
  market_data/tests/test_quotes.py \
  brokers/tests/test_dhan_client.py \
  brokers/tests/test_upstox_client.py \
  trading/tests/datalake/test_ingestion_contract.py \
  trading/tests/datalake/test_gap_detector.py \
  trading/tests/datalake/test_parquet_storage.py \
  trading/tests/datalake/test_sync_service.py \
  interfaces/tests/test_market_data_routes.py
```

Expected: pass with no network/broker access and no writes under `data/`.

- [ ] **Step 2: Check the working tree**

```bash
git diff --check -- \
  market_data/src/tradex_market_data/live_sync.py \
  market_data/src/tradex_market_data/parquet_storage.py \
  market_data/src/tradex_market_data/gap_detector.py \
  brokers/src/tradex_brokers/dhan/client.py \
  brokers/src/tradex_brokers/upstox/client.py \
  interfaces/src/tradex_interfaces/fastapi_app.py \
  interfaces/src/tradex_interfaces/routes/surface.py
```

Expected: no whitespace errors. Confirm no command wrote `data/ohlcv` or changed credentials. Do not stage or commit.

---

## Self-review coverage map

- Finding 1 (provisional sampled bars never upgraded): Tasks 1–2; storage promotion + gap-detector exclusion + live producer metadata + temporary-store integration test.
- Finding 2 (unpinned failover/provider mixing): Task 3; pinned `QuoteService.quotes`, source provenance, provider-change reset, benchmark source name.
- Finding 3 (stale/delayed timestamps): Task 4; source `ts` bucketing, receipt-time capture, rejection counts.
- Finding 4 (catch-up handoff gap/retry): Task 6; verified cutoff, background catch-up, live polling during catch-up, retry schedule.
- Finding 5 (missing/gapped volume): Task 5; adapter `None` volume, baseline/gap/reset completeness, skip incomplete rows.
- Finding 6 (failed flush/partial ack/status): Task 7; bounded retry queue, `IngestReport` accounting, separated sticky errors.

No placeholders, no new production modules, no commits, and no real-lake access are part of the plan.
