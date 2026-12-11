# Single-User Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the non-auth issues found in the full code/architecture review while leaving the single-user, no-auth order API intact.

**Architecture:** Keep `ExecutionEngine.submit()` as the only order-creating door; preserve no-auth single-user mode; make cancellation semantics explicit; fix market-data integrity at the `ParallelHistoryFetcher` and `ParquetStorage` seams; make test/lint infrastructure deterministic; update stale docs. No new abstractions.

**Tech Stack:** Python 3.12+, `uv`, pytest, FastAPI, `tradex_reactive`, `tradex_execution`, `tradex_market_data`, `tradex_analytics`, `tradex_interfaces`, SQLite event store, parquet.

**Spec:** No separate spec requested. Single-user constraint: no auth, no CSRF, no API-key requirement, no live-order access control added. Scope is limited to findings 2-7 from the review, excluding the auth finding.

## Global Constraints

- Single-user system; do not add authentication, CSRF, API keys, session checks, or rate-limit-as-auth.
- `ExecutionEngine.submit()` remains the only order-creating door; do not reintroduce `PlaceOrderCommand` order intake.
- `cancel` / `modify` must not accidentally become second order-creation paths.
- Datalake timestamps remain tz-naive IST; broker UTC timestamps are converted to IST before storage; do not store UTC.
- `OrderFilled` is appended before book mutation; `PositionAccountant` + `CashLedger.apply_fill` remains atomic.
- Protective legs remain paired `stop_loss_price` + `target_price`; invalid pairs degrade loudly to unprotected; lone legs are dropped.
- Risk limits remain required for paper/live; `UNBOUNDED` is explicit opt-out.
- `SimulatedFillSource` deterministic mode still requires `OrderRequest.reference_timestamp` or injected clock; do not re-add wall-clock fallback.
- Python `Decimal`, not float, for money.
- No dependency additions.
- Full non-live suite command: `.venv/bin/python -m pytest -c pyproject.toml -q -p no:cacheprovider -m "not live"`.
- Lint: `.venv/bin/python scripts/ruff_ratchet.py`.
- Type check: `.venv/bin/python scripts/mypy_ratchet.py`.
- Import boundaries: `.venv/bin/lint-imports`.
- `ruff`, `mypy`, and import-linter results must not regress; lint baseline may only shrink.
- No code changes are part of this plan; implementation requires separate approval.

## Review Focus

- `live_orders_enabled=false`: choose and test exact `submit`/`modify`/`cancel` semantics; do not leave docs saying “all orders” if cancellation is allowed.
- Cancel-without-CSRF/auth is intentionally allowed because this is single-user; cancellation still must not create orders.
- `ParallelHistoryFetcher` when `rate_limiter.acquire(...)` returns false after 30s: return per-symbol error, do not call provider.
- `ParallelHistoryFetcher` chunked windows: dedupe/stitch correctly; empty window does not necessarily empty whole series; no provider call after local deadline.
- `ParquetStorage` timezone-aware input in UTC or IST: convert to Asia/Kolkata then drop tz; UTC `09:15Z` is IST `14:45`, not session `09:15`.
- `ParquetStorage` invalid OHLC/session bars: drop; do not silently store UTC or off-session bars.
- Ruff baseline: exactly one committed number; no test expects a different number; no growth.
- Repo-wide test scans: skip `.venv`, `__pycache__`, generated, vendored `vibe-trading`, `openalgo-charts`, `.kilo`, `trading/.venv`.
- `SimulatedFillSource` without `reference_timestamp` and without injected clock: return REJECTED with clear message, not FILLED; idempotency replay only for a request that actually reached a recorded terminal result.
- FastAPI schema/docs drift: no `dict` route bodies in `interfaces/routes/agent.py`; `PlaceOrderCommand` not shown as current order intake; `OrderModified`/`OrderFilled`, not `OrderUpdated`.
- `test_no_dict_route_bodies`: `@router.post` and `add_api_route` handlers; no bare `dict` params/returns; exclusions remain explicit.
- Agent store path: `default_db_path()` uses configured `TRADEX_AGENT_DB`, else `TRADEX_RUNTIME_DIR`/`default_runtime_dir()`, parent name `runtime`, not a pytest temp root unless runtime root is explicitly set.
- Chart symbols: response includes `schema_version` if that is current contract; test should not assert absence; `schema_version` value exact.

## Approaches Considered

### Approach A — Minimal remediation (recommended)

Fix concrete bugs and test infrastructure; adjust docs; do not restructure packages or change order architecture. 

**Trade-offs:** fastest, lowest risk, leaves known `engine.py`/`stream.py` size and ruff debt. Good for a single-user system.

### Approach B — Green-first remediation

First make full test/lint/type/import gates green, then fix data/order issues.

**Trade-offs:** safer baseline, but delays market-data and order-gate fixes; `test_the_only_writer...` currently fails on vendored `.venv`, so test infrastructure must be fixed anyway.

### Approach C — Structural cleanup

Split `ExecutionEngine`, `ws_stream`, `agent.py`, `ChainService`, analytics indicators; remove ruff debt; regenerate diagrams.

**Trade-offs:** cleaner long-term, but violates YAGNI and scope; higher regression risk.

**Recommendation:** Approach A. Fix concrete behavior first; only clean ruff count; do not split modules.

---

## Task 1: Align `live_orders_enabled` semantics

**Files:**
- Modify: `execution/src/tradex_execution/risk.py`
- Modify: `execution/src/tradex_execution/engine.py`
- Modify: `runtime/src/tradex_runtime/session_impl.py`
- Modify: `interfaces/src/tradex_interfaces/routes/orders.py`
- Modify: `docs/diagrams/target-order-flow.sequence.json`
- Test: `trading/tests/execution/test_live_order_gate.py`
- Test: `trading/tests/interface/test_orders_dto_contract.py`

**Interfaces:**
- Consumes: `RiskManager(live_orders_enabled: bool = True)`, `RiskManager.check(request) -> bool`, `ExecutionEngine.cancel(order_id, correlation_id=None)`, `ExecutionEngine.modify(order_id, request)`, `app.state.live_orders_enabled`.
- Produces: explicit documented semantics. Recommended minimal semantics: `live_orders_enabled=false` blocks `submit` and `modify`; `cancel` remains allowed to reduce risk; `KillSwitch` separately halts new submissions and cancels open orders. No new public method.

- [ ] **Step 1: Write failing tests**

```python
def test_live_orders_disabled_blocks_submit(engine_with_disabled_risk):
    with pytest.raises(OrderRejectedError):
        engine_with_disabled_risk.submit(_request())

def test_live_orders_disabled_blocks_modify(engine_with_disabled_risk):
    _seed_ack(engine_with_disabled_risk, "o1")
    with pytest.raises(OrderRejectedError):
        engine_with_disabled_risk.modify(OrderId(value="o1"), _request())

def test_live_orders_disabled_allows_cancel(engine_with_disabled_risk):
    _seed_ack(engine_with_disabled_risk, "o1")
    cancelled = engine_with_disabled_risk.cancel(OrderId(value="o1"))
    assert cancelled.status is OrderStatus.CANCELLED
```

If recommended semantics are not accepted, replace step 3 with `ExecutionEngine.cancel` checking `_risk.live_orders_enabled` and route check `_live_orders_enabled`, and tests assert `OrderRejectedError`/HTTP 503 instead.

- [ ] **Step 2: Run tests to verify current behavior**

Run: `.venv/bin/python -m pytest trading/tests/execution/test_live_order_gate.py trading/tests/interface/test_orders_dto_contract.py -q`

Expected: new `test_live_orders_disabled_allows_cancel` passes only after docs match; currently `RiskManager` doc says all orders rejected while cancel succeeds. If choosing stop-all, new test fails until implemented.

- [ ] **Step 3: Implement minimal semantics**

Update `RiskManager` doc to say `live_orders_enabled=false` rejects `submit`/`modify`, not cancellation. Keep `RiskManager.check` master gate. Keep `ExecutionEngine.cancel` allowed. Keep `KillSwitch` behavior. Update `TradingSession`/`_make_order_gate` docs to say order creation/modification gate, not cancellation. Update `cancel_order` docs. No auth changes.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest trading/tests/execution/test_live_order_gate.py trading/tests/interface/test_orders_dto_contract.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add execution/src/tradex_execution/risk.py execution/src/tradex_execution/engine.py runtime/src/tradex_runtime/session_impl.py interfaces/src/tradex_interfaces/routes/orders.py docs/diagrams/target-order-flow.sequence.json trading/tests/execution/test_live_order_gate.py trading/tests/interface/test_orders_dto_contract.py
git commit -m "docs: clarify live order gate cancellation semantics"
```

---

## Task 2: Stop `ParallelHistoryFetcher` calling provider after rate-limit timeout

**Files:**
- Modify: `market_data/src/tradex_market_data/parallel_fetcher.py`
- Test: `market_data/tests/test_parallel_fetcher.py`

**Interfaces:**
- Consumes: `MultiBucketRateLimiter.acquire("historical", timeout=ACQUIRE_TIMEOUT_S) -> bool`, `ParallelHistoryFetcher.fetch(...) -> tuple[dict[str, HistoricalSeries], list[str]]`, `fetch_with_backoff(...)`.
- Produces: `_maybe_acquire(inst_id: str) -> bool` or raises `RateLimitTimeoutError`; provider `history` is not called when acquisition fails. `fetch` records per-symbol error string; `fetch_with_backoff` treats it as transient.

- [ ] **Step 1: Write failing test**

```python
def test_no_provider_call_when_rate_limit_acquire_times_out():
    limiter = _FailingLimiter()
    broker = _RecordingBroker()
    fetcher = ParallelHistoryFetcher({"dhan": broker}, rate_limiter=limiter)

    results, errors = fetcher.fetch([_inst("NSE:RELIANCE")], Timeframe.M1, _start(), _end())

    assert results == {}
    assert errors and "rate" in errors[0].lower()
    assert broker.history_calls == []
```

Also test `_stitch_windows` chunked path does not call provider for a window after acquire fails.

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest market_data/tests/test_parallel_fetcher.py::test_no_provider_call_when_rate_limit_acquire_times_out -q`

Expected: FAIL; currently provider is called anyway.

- [ ] **Step 3: Implement**

Change `_maybe_acquire` to return `bool` / raise. In `_fetch_one`, skip `broker.history` and append error. In `_stitch_windows`, skip that window and continue; if no stitched data, return `None`. Do not call provider after local deadline. Keep `ACQUIRE_TIMEOUT_S = 30.0`. `fetch_with_backoff` should retry transient rate-limit errors; permanent markers unchanged.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest market_data/tests/test_parallel_fetcher.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add market_data/src/tradex_market_data/parallel_fetcher.py market_data/tests/test_parallel_fetcher.py
git commit -m "fix(market_data): do not call provider after rate-limit timeout"
```

---

## Task 3: Convert timezone-aware timestamps to IST in `ParquetStorage`

**Files:**
- Modify: `market_data/src/tradex_market_data/parquet_storage.py`
- Test: `market_data/tests/test_parquet_storage.py`
- Test: `market_data/tests/test_parquet_pushdown.py`

**Interfaces:**
- Consumes: `ParquetStorage.upsert(df)`, `ParquetStorage.read(..., start=..., end=...)`.
- Produces: storage invariant `tz-naive IST`; `_prepare_frame` converts timezone-aware timestamps with `dt.tz_convert(IST).dt.tz_localize(None)`. Read bounds likewise convert to IST naive, not merely strip tz. No public signature change.

- [ ] **Step 1: Write failing tests**

```python
def test_utc_timestamp_is_converted_to_ist_before_session_filter(tmp_path):
    store = ParquetStorage(tmp_path)
    df = _one_bar(timestamp=pd.Timestamp("2026-01-01 09:15:00", tz="UTC"))
    store.upsert(df)
    out = store.read(symbols=["X"], start="2026-01-01", end="2026-01-02", timeframe="1m")
    assert out.empty  # UTC 09:15 == IST 14:45, not a stored 09:15 session bar

def test_ist_offset_timestamp_is_converted_not_stripped(tmp_path):
    store = ParquetStorage(tmp_path)
    df = _one_bar(timestamp=pd.Timestamp("2026-01-01 09:15:00+05:30"))
    store.upsert(df)
    out = store.read(symbols=["X"], timeframe="1m")
    assert out["timestamp"].iloc[0] == pd.Timestamp("2026-01-01 09:15:00")
```

Add a read-bound test: `read(start=pd.Timestamp("2026-01-01 03:45:00", tz="UTC"), ...)` equals IST `2026-01-01 09:15` bound, not naive `03:45`.

- [ ] **Step 2: Run tests to verify failure**

Run targeted tests. Expected: FAIL; current code `tz_localize(None)`.

- [ ] **Step 3: Implement**

Use `tradex_domain.timezones.IST_ZONE` / `tradex_domain.market_calendar.IST`. For `_prepare_frame`, `pd.to_datetime(...)`, if `dt.tz` not None: `dt.tz_convert(IST).dt.tz_localize(None)`. For read `start_ts`/`end_ts`, `tz_convert(IST).tz_localize(None)`. Keep `market_session_mask`. Keep `read` behavior `schema_version` unchanged. Do not change sync service.

- [ ] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest market_data/tests/test_parquet_storage.py market_data/tests/test_parquet_pushdown.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add market_data/src/tradex_market_data/parquet_storage.py market_data/tests/test_parquet_storage.py market_data/tests/test_parquet_pushdown.py
git commit -m "fix(market_data): convert tz-aware timestamps to IST before parquet storage"
```

---

## Task 4: Make ruff ratchet consistent and green

**Files:**
- Modify: `.ruff_baseline`
- Modify: `tests/test_complexity_gate.py`
- Modify: source files with the 5 current new errors (one `I001` in `brokers/src/tradex_brokers/upstox/adapter.py`, plus any others reported by `scripts/ruff_ratchet.py`)
- Run: `scripts/ruff_ratchet.py`

**Interfaces:**
- Consumes: `.ruff_baseline` text integer; `scripts/ruff_ratchet.py` measured count; `tests/test_complexity_gate.py::test_ruff_baseline_matches_the_measured_count`.
- Produces: one baseline `N`, `test_ruff_baseline_matches_the_measured_count` asserts `.ruff_baseline == str(N)`, ratchet count `N`. No baseline increase.

- [ ] **Step 1: Run current checks**

```bash
.venv/bin/python scripts/ruff_ratchet.py
.venv/bin/python -m pytest tests/test_complexity_gate.py::test_ruff_baseline_matches_the_measured_count -q
```

Expected current: ratchet `118 > 113`; test `.ruff_baseline is 113, not 146`.

- [ ] **Step 2: Write failing test**

Change test to read baseline and assert equality with measured count, not hardcoded `"146"`. Prefer not hardcoding `"113"`.

- [ ] **Step 3: Clean current errors**

Fix `I001` import order in `brokers/src/tradex_brokers/upstox/adapter.py` (`tradex_brokers.common.*` before `tradex_brokers.upstox.*`; `upstox_capabilities` after `endpoints`, before `client`). Fix any additional `F401/E501/E402/F841` reported. Do not raise thresholds. Do not `--fix` blindly without re-running tests.

- [ ] **Step 4: Set baseline to actual lower count**

Set `.ruff_baseline` to the new measured count. Make `test_ruff_baseline_matches_the_measured_count` assert `.ruff_baseline == str(measured_count)`. No `TBD`.

- [ ] **Step 5: Verify**

```bash
.venv/bin/python scripts/ruff_ratchet.py
.venv/bin/python -m pytest tests/test_complexity_gate.py -q
```

Expected: ratchet PASS; complexity gate PASS.

- [ ] **Step 6: Commit**

```bash
git add .ruff_baseline tests/test_complexity_gate.py brokers/src/tradex_brokers/upstox/adapter.py
git commit -m "chore(lint): make ruff ratchet consistent and green"
```

---

## Task 5: Restore full non-live test suite green

**Files:**
- Modify: `trading/tests/application/test_orders.py`
- Modify: `trading/tests/interface/test_account_route_projection.py`
- Modify: `trading/tests/interface/test_chart_symbols.py`
- Modify: `trading/tests/replay/test_validation_entry_point.py`
- Modify: `trading/tests/sdk/test_session_lifecycle.py`
- Modify: `interfaces/src/tradex_interfaces/routes/agent.py`
- Modify: `interfaces/src/tradex_interfaces/agent/store.py`
- Modify: `interfaces/tests/agent/test_store.py`
- Modify: `tests/test_guardrails.py`
- Modify production code only if a test proves a real bug, not to please the test.

**Interfaces:**
- Consumes current `submit_order`, `submit_bracket_order`, `SimulatedFillSource(require_reference_timestamp=True)`, `OrderReceipt`, `OrderPlaced`, `execution_projection`, `_DatalakeStore`, `_constructs_a_report`, `default_db_path`.
- Produces no new public API.

- [ ] **Step 1: Re-run failing tests to capture exact current failure**

```bash
.venv/bin/python -m pytest -q \
  trading/tests/application/test_orders.py \
  trading/tests/interface/test_account_route_projection.py::test_account_route_matches_the_canonical_values \
  trading/tests/interface/test_chart_symbols.py::test_datalake_symbol_search_preserves_recorded_exchanges \
  trading/tests/replay/test_validation_entry_point.py::test_the_only_writer_of_a_report_is_this_entry_point \
  trading/tests/sdk/test_session_lifecycle.py::TestExecutionEngineWithoutRisk::test_submit_reaches_fill_source \
  interfaces/tests/agent/test_store.py::test_the_default_path_is_the_runtime_root \
  tests/test_guardrails.py::test_no_dict_route_bodies
```

- [ ] **Step 2: Fix application tests vs real bug**

`test_submit_order_returns_receipt_on_success`: either supply `reference_timestamp` / injected `FakeClock` in `_submit_request`, or change engine behavior only if product requires wall-clock. Current `FillModel` says no silent wall-clock fallback. Prefer fixing test request. `test_submit_order_idempotency_replay...`: ensure first call records result; supply `reference_timestamp`; do not assert replay after a REJECTED first call. `test_submit_bracket...`: supply `reference_timestamp`; `BracketOrderRequest` supports it. `test_submit_bracket_order_engine_receives_bracket_request`: assert `OrderPlaced` only if order not rejected. 

- [ ] **Step 3: Fix interface tests**

`test_account_route_matches_the_canonical_values`: if `_engine_with_position` uses `SimulatedFillSource` without `reference_timestamp`, seed position directly or inject clock; assert `schema_version` current; don’t expect position when order rejected. `test_datalake_symbol_search_preserves_recorded_exchanges`: include current `schema_version` in expected JSON; keep `symbols` exact. `test_the_default_path_is_the_runtime_root`: clear `TRADEX_AGENT_DB`; set `TRADEX_RUNTIME_DIR` to tmp `runtime`; assert parent name `runtime`. 

- [ ] **Step 4: Fix `test_the_only_writer_of_a_report_is_this_entry_point`**

Replace `path.rglob("*.py")` scan with git-tracked files or skip `.venv`, `__pycache__`, `.git`, `vibe-trading`, `openalgo-charts`, `.kilo`, `node_modules`, `trading/.venv`, `.mypy_cache`, `.ruff_cache`. Parse `source.encode('utf-8').decode('utf-8-sig')` or `path.read_text(encoding='utf-8-sig')` to tolerate BOM. Keep scanning production code; skip tests as currently. 

- [ ] **Step 5: Fix `test_no_dict_route_bodies`**

In `interfaces/src/tradex_interfaces/routes/agent.py`, replace bare `dict[str, Any]` returns/params with existing Pydantic models or `list[...]` typed responses. `POST /sessions`, `GET /sessions`, messages, runs, reports. No auth changes. Update `tests/test_guardrails.py` only if exclusions are wrong. 

- [ ] **Step 6: Re-run full suite**

```bash
.venv/bin/python -m pytest -c pyproject.toml -q -p no:cacheprovider -m "not live"
```

Expected: `0 failed`. 

- [ ] **Step 7: Commit**

```bash
git add trading/tests interfaces tests interfaces/src
git commit -m "test: restore full non-live suite green"
```

---

## Task 6: Fix stale docs and reduce false architecture signals

**Files:**
- Modify: `README.md`
- Modify: `docs/diagrams/target-order-flow.sequence.json`
- Modify: `docs/diagrams/architecture.json`
- Modify: `docs/diagrams/tradex-architecture.html`
- Modify: `docs/diagrams/target-order-flow.html`
- Modify: `application/src/tradex_application/orders.py`
- Modify generated diagrams via project generator if present; otherwise edit source JSON and regenerate.

**Interfaces:**
- No runtime code change.

- [ ] **Step 1: Verify current facts**

```bash
python3 - <<'PY'
import tomllib
from pathlib import Path
data=tomllib.loads(Path('pyproject.toml').read_text())
print(len(data['tool']['uv']['workspace']['members']), data['tool']['uv']['workspace']['members'])
PY
git grep -n "PlaceOrderCommand" -- README.md docs/diagrams
```

- [ ] **Step 2: Update README**

Say 17 workspace members; list `gateway`, `httputil`; `tradex_trading` removed; `frontend` removed; single-user no-auth assumption remains explicit if desired. Do not re-add auth. 

- [ ] **Step 3: Update order-flow diagrams**

Remove `PlaceOrderCommand -> bus -> engine`; show `Strategy -> Signal -> PositionSizer/protective_request -> ExecutionEngine.submit`. Show `OrderFilled`, `OrderModified`, `OrderCancelled`, `OrderRejected`, `BrokerOrderRequested`, `BrokerOrderAcknowledged`, `UnknownSubmission`; not `OrderUpdated`. `PlaceOrderCommand` read-compat only. 

- [ ] **Step 4: Fix application docstring**

`submit_order` and `submit_bracket_order` return `OrderReceipt`; idempotency replay returns recorded `OrderReceipt`, not `OrderId`. 

- [ ] **Step 5: Verify no stale current-flow strings in non-archived docs**

```bash
git grep -n "PlaceOrderCommand" -- README.md docs/diagrams
git grep -n "15-member\|15 workspace" -- README.md
```

Expected: no current-flow `PlaceOrderCommand`; no `15-member`. Archived audits may remain. 

- [ ] **Step 6: Commit**

```bash
git add README.md docs/diagrams application/src/tradex_application/orders.py
git commit -m "docs: align architecture diagrams with AC-22 order spine"
```

---

## Task 7: Full verification gate

**Files:** none beyond prior tasks.

- [ ] **Step 1: Run full checks**

```bash
.venv/bin/python -m pytest -c pyproject.toml -q -p no:cacheprovider -m "not live"
.venv/bin/python scripts/ruff_ratchet.py
.venv/bin/python scripts/mypy_ratchet.py
.venv/bin/lint-imports
```

- [ ] **Step 2: Confirm no regressions**

Expected: `0 failed`; ruff ratchet PASS; mypy `Success`; import-linter `0 broken`. No `TBD`. No auth changes. No money-path behavior change beyond `live_orders_enabled` semantics chosen in Task 1.

- [ ] **Step 3: Review diff**

```bash
git diff --stat
git diff --check
```

- [ ] **Step 4: Commit**

```bash
git commit -m "chore: verify single-user remediation"
```

---

## Self-Review

1. **Spec coverage:** No-auth single-user scope explicit. Findings 2-7 covered: test suite red, `live_orders_enabled`, `ParallelHistoryFetcher`, `ParquetStorage`, ruff, docs. Auth finding excluded. 
2. **Step scan:** Each step has a command/test/artifact; no `TBD`, no vague "add validation"; no code body beyond test assertions. 
3. **Type consistency:** `OrderReceipt`, `OrderId`, `OrderStatus`, `OrderRejectedError`, `Timeframe.M1`, `ParallelHistoryFetcher.fetch`, `_maybe_acquire`, `ParquetStorage.upsert/read`, `RiskManager.live_orders_enabled`. 
4. **Review Focus:** covered cancel semantics, rate-limit timeout, chunked windows, timezone conversion, session filtering, baseline, repo scans, rejected simulated fills, schema version, FastAPI schema, agent DB path. 
5. **Proportion:** concrete remediation, no structural rewrite. 

**What still needs fixing besides removing auth from scope:**

1. `live_orders_enabled=false` semantics mismatch: currently submit/modify blocked, cancel still works; docs say all orders. Choose stop-all or allow-cancel-for-safety; recommended allow cancellation, fix docs.
2. Full non-live suite red: 11 failures, including `SimulatedFillSource` no `reference_timestamp`, `test_no_dict_route_bodies`, `.ruff_baseline`, `U+FEFF`, agent store path, schema-version, projection.
3. `ParallelHistoryFetcher._maybe_acquire` proceeds after 30s rate-limit timeout.
4. `ParquetStorage._prepare_frame` strips timezone instead of converting UTC to IST.
5. Ruff gate inconsistent: `.ruff_baseline=113`, measured `118`, test expects `146`.
6. Stale architecture docs: `PlaceOrderCommand`, `OrderUpdated`, 15 vs 17 packages, `OrderId` vs `OrderReceipt`.
