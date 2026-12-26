# Top-Down Remediation (Findings 1–20) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 20 verified findings from the 2026-12-18 top-down audit — live fail-closed risk defaults, Dhan timezone bounds, lake data-integrity, loopback trust boundary, fill-door consistency, and live/sim parity — with the smallest diff that fully closes each one.

**Architecture:** No new subsystems. Each task is a single-finding, test-first fix inside the existing package that owns the bug, reusing helpers already in the tree (`to_ist_naive`, `allowed_ui_origins`, `keys_match`, the decoder registry, cap+1 fetching). Tasks run sequentially under subagent-driven development: one fresh implementer per task, one fresh reviewer per task, because all tasks share one checkout with an editable venv (git worktrees are silently wrong here — CLAUDE.md standing lesson 1). Read-only verification agents may run in parallel; implementers never do.

**Tech Stack:** Python 3.13, pytest, DuckDB, pandas/PyArrow, FastAPI — all existing workspace packages. No new dependencies.

**Spec:** The 2026-12-18 top-down audit (this session): findings 1–20 as reproduced in "Findings addressed" below. Source evidence was verified line-by-line during the audit; line numbers below are as of the dirty tree at plan time and may drift ±20 lines — trust the quoted code shape over the number.

## Global Constraints

- **Ponytail (full) discipline, every task:** smallest complete diff; reuse an existing helper before writing one; stdlib/platform before a dependency; never add a dependency, configuration file, abstraction, or wrapper for a few lines; deletion beats addition. Grep every caller of a function before changing its contract, then fix the root cause once in the shared code. New non-trivial logic (money, security, parsers, concurrency) ships with one small failing-first test. A deliberate shortcut gets a one-line `shortcut:` comment naming its limit and upgrade trigger.
- **Work in place on a branch in the main checkout. No git worktrees.** The shared `.venv` editable installs point at the main checkout, so a worktree's mutations are silently never imported (false PASS). `using-git-worktrees` is overridden by this repo rule.
- **No real broker/network calls, no real-lake writes in tests.** Tests use `tmp_path`, in-memory stores, stubbed brokers. Never run `tradex lake`, `tradex sync`, reconcile `--apply`, or a live server against `data/ohlcv` during this plan.
- **Do not investigate broker TOTP/token-minting internals** (project rule). Use `build_broker_from_env` in any test that needs a broker shape.
- **Invariants that must not move:** lake timestamps stay IST tz-naive; money stays `Decimal` in the domain; import-linter contracts stay 15 KEPT / 0 broken; frozen-dataclass domain objects stay frozen.
- **Test command shape:** `.venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider <files>`, `PYTHONDONTWRITEBYTECODE=1` when importing app code. Full gate at the end: `bash scripts/predeploy_gate.sh`.
- **Commits:** one commit per task (SDD default). Task 0 creates the branch and clean BASE first; never commit on top of the current dirty tree without Task 0.

## Team Process (multi-agent execution)

Controller = this session. Per task: dispatch one implementer subagent with a task brief file (`scripts/task-brief`), implementer writes a report file and returns only status/test summary, controller generates a diff package (`scripts/review-package BASE HEAD`), one fresh reviewer checks spec compliance + code quality, fix loop until clean, ledger line appended to `.superpowers/sdd/progress.md`. Model tiers: single-file mechanical fixes → cheapest tier; multi-file integration (Tasks 4, 6, 11, 20) → standard; final whole-branch review → most capable. Never dispatch two implementers concurrently; read-only explorers (test-suite runs, greps) may run alongside.

## Review Focus

1. Aware-UTC timestamps arriving where naive IST is assumed (tasks 2, 6→8) — expect IST-wall-clock semantics, never raw `.time()`/strftime.
2. Concurrent fills/confirms interleaving with submit (tasks 4, 5, 15) — expect exactly-once booking and 409, never 500 or double orders.
3. Malformed/short broker payloads (task 9) — expect loud failure or counted skip, never fabricated bars.
4. Empty lake indistinguishable from broker outage (task 13) — expect the failure surfaced, not an empty chart.
5. Legacy pickle rows in existing event logs (task 20) — expect old rows still replay; new writes never pickle.

---

## Findings addressed

Must: 1 risk gates default off · 2 Dhan UTC-as-IST · 3 migration rollback deletes only copy · 4 CONFLICT_REJECT partial commit · 5 bind/Origin bypass · 6 compose `--api-key` broken · 7 SquareOff TZ · 8 parser fabrication/truncation · 9 live/sim parity (BarRollup + synthetic ticks).
Should: 10 HeldClampSizer ceiling · 11 OMS/book fill divergence · 12 broker latch race · 13 retries bypass limiter · 14 unbounded/mutable state (`_cid_for_order`, accrual, `_as_of_cache`) · 15 desk event-loop block + double-confirm 500 · 16 heatmap GET lost update · 17 silent broker fallback · 18 DuckDB autoload + count re-run · 19 pickle event log · 20 float protective fills + duplicated bracket rule.

---

### Task 0: Freeze a clean BASE on a branch

**Files:** none (git only)
**Interfaces:** Produces: branch `fix/topdown-remediation`, a recorded BASE commit, and the full-suite result for the dirty tree.

- [ ] **Step 1:** Confirm the outstanding full-suite run finished; record pass/fail counts. If failures are pre-existing on the dirty tree, record them — they are the baseline, not this plan's regressions.
- [ ] **Step 2:** With the user's explicit go: `git checkout -b fix/topdown-remediation`, commit or stash the current dirty tree (39 files) as BASE. Scratch (`node_modules/`, `recent-changes.diff`, `pytest-of-apple/`) goes to `.gitignore`, not into BASE.
- [ ] **Step 3:** Verify imports resolve to this checkout: `.venv/bin/python -c "import tradex_domain as m; print(m.__file__)"` must print a path inside this tree.
- [ ] **Step 4:** Baseline: `.venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider --collect-only` (expect 10,134) and `.venv/bin/lint-imports` (15 KEPT).

### Task 1: Force fail-closed risk gates in live/paper boot (Finding 1)

**Files:**
- Modify: `runtime/src/tradex_runtime/startup.py:1556,1576` (beside existing `fail_closed_cash=cfg.mode in (Mode.PAPER, Mode.LIVE)`)
- Modify: `application/src/tradex_application/pipeline.py:714` only if a default change is cleaner there — prefer startup.
- Test: `runtime/tests/test_boot_cash_wiring.py` (extend) or new `runtime/tests/test_boot_risk_gates.py`

**Interfaces:** Produces: in PAPER/LIVE, `RiskManager` is constructed with `reject_unknown_market_value=True` and fresh-marks required, regardless of `cfg.risk` values.

- [ ] **Step 1: Failing test** — boot a PAPER session with default `RiskConfig`; assert the pipeline's risk manager refuses an unpriced MARKET order / stale-mark increase (`check()` False), where today it passes.
- [ ] **Step 2: Run it, confirm FAIL** (gate off by default).
- [ ] **Step 3: Implement** — in `startup.py` next to `fail_closed_cash`, pass `reject_unknown_market_value=True` when `cfg.mode in (Mode.PAPER, Mode.LIVE)`; fresh-marks: set `require_fresh_marks=True` on the limits for PAPER/LIVE (there is no env var today — boot owns it). Backtest/replay paths unchanged.
- [ ] **Step 4: Run** the new test + `execution/tests/test_risk_cash_unpriced.py` + `config/tests` — PASS.
- [ ] **Step 5: Commit** `fix(risk): force fail-closed gates in paper/live boot`.

### Task 2: SquareOff timezone normalization (Finding 7)

**Files:**
- Modify: `strategy/src/tradex_strategy/core/square_off.py:161-163`
- Test: existing square-off tests under `strategy/tests/` (extend)

**Interfaces:** Consumes: `to_ist_naive` (already used by `rule_gate.py:142`). Produces: `SquareOff.on_bar` interprets candle timestamps as IST wall clock for day roll and trigger comparison.

- [ ] **Step 1: Failing test** — aware-UTC candle at 09:35Z (=15:05 IST) with trigger 14:59 and an open position: expect a reduce-only exit signal; today the inner entry passes and no exit fires.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — `ts = to_ist_naive(candle.timestamp)`; use `ts.date()`/`ts.time()` below. One import, three lines.
- [ ] **Step 4: Run** square-off suite — PASS (naive-IST cases unchanged).
- [ ] **Step 5: Commit** `fix(strategy): square-off trigger uses IST wall clock`.

### Task 3: HeldClampSizer must respect the order ceiling (Finding 10)

**Files:**
- Modify: `strategy/src/tradex_strategy/core/sizing.py:362-372`
- Test: existing sizer tests under `strategy/tests/` (extend)

- [ ] **Step 1: Failing test** — held qty whose notional exceeds `max_order_value`; reduce-only signal sized smaller than held: expect quantity clamped to the ceiling (not scaled up to full position), so repeated bars can walk it down.
- [ ] **Step 2: Run, confirm FAIL** (today quantity = full held).
- [ ] **Step 3: Implement** — cap the scaled quantity at the inner decision's ceiling/notional limit before `replace(...)`. Reuse the existing ceiling already applied to the inner decision; do not invent a new limit source.
- [ ] **Step 4: Run** sizer + risk suites — PASS.
- [ ] **Step 5: Commit** `fix(strategy): held-clamp exit respects order ceiling`.

### Task 4: Fill-door consistency — inbound-before-ACK and overfill (Finding 11)

**Files:**
- Modify: `execution/src/tradex_execution/engine.py:1917-1939` (inbound fill door), `execution/src/tradex_execution/order_manager.py:23-26,38-45`
- Test: `execution/tests/` (extend fill-bridge/order-manager tests)

- [ ] **Step 1: Failing tests** — (a) venue fill lands during submit before the ACK order is cached: after submit completes, OMS order must show filled_quantity from the fill, not 0/ACK-overwritten. (b) Order qty 10, fill 8, second fill 10 (distinct id): booked position/cash and OMS filled_quantity must agree (single clamp point, excess surfaced not silently split).
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — one clamp/merge at the fill door under `order_lock`: when caching the submit result, merge with any existing order (preserve filled_quantity, FILLED > ACK precedence) instead of unconditional overwrite; clamp fill quantity to remaining before booking position/cash, logging the excess. No new classes.
- [ ] **Step 4: Run** execution fill/order tests — PASS.
- [ ] **Step 5: Commit** `fix(execution): merge inbound fills and clamp overfill once at the door`.

### Task 5: Broker latch becomes per-attempt (Finding 12)

**Files:**
- Modify: `execution/src/tradex_execution/fill_sources.py:513-576`
- Test: `execution/tests/` fill-source tests (extend)

- [ ] **Step 1: Failing test** — two interleaved submits (thread A unknown-outcome, thread B definitive rejection): A's failure must read unknown regardless of B's latch writes.
- [ ] **Step 2: Run, confirm FAIL** under the shared instance bool.
- [ ] **Step 3: Implement** — smallest correct form: serialize `BrokerFillSource.submit` with the existing-style lock, or thread-local latch. Prefer the lock if submit is already effectively serialized by callers (check callers first per Ponytail rule); typed `OrderSubmissionUnknownError` remains authoritative.
- [ ] **Step 4: Run** fill-source + engine tests — PASS.
- [ ] **Step 5: Commit** `fix(execution): submission latch is per-attempt`.

### Task 6: Protective fills in Decimal; bracket validity moves to domain (Finding 20)

**Files:**
- Modify: `execution/src/tradex_execution/fill_sources.py:701,711-735,805,835-872,1187`
- Modify: `domain/src/tradex_domain/` (add `is_valid_bracket` beside existing bracket types)
- Modify: `strategy/src/tradex_strategy/core/brackets.py` (re-export/delegate to domain; keep public name)
- Test: `replay/tests/` bracket tests + `execution/tests/` fill-source tests

**Interfaces:** Produces: `is_valid_bracket(side, entry, stop, target) -> bool` in domain (Decimal prices); `ProtectiveExitModel` legs stored as `Decimal`, `protective_fill_price` returns `Decimal`.

- [ ] **Step 1: Failing tests** — (a) domain `is_valid_bracket` imported from domain and used by both packages (single definition: grep finds one body). (b) A slipped stop price equals the exact Decimal computation, no float artifacts.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — move the 3-line validity check to domain, delete the copy in `fill_sources.py:865-872` and the strategy original becomes a re-export; convert leg storage/math to `Decimal` (`Decimal(str(...))` only at the existing boundaries).
- [ ] **Step 4: Run** replay bracket + execution suites — PASS. Import-linter: execution→domain and strategy→domain both allowed.
- [ ] **Step 5: Commit** `refactor(domain): single bracket validity rule; protective fills in Decimal`.

### Task 7: Execution state hygiene — `_cid_for_order` pop and accrued encapsulation (Finding 14, execution part)

**Files:**
- Modify: `execution/src/tradex_execution/engine.py:1419-1420,1490-1493` (pop in `_settle_submission`/`_apply_fill_to_book` completion paths)
- Modify: `execution/src/tradex_execution/fee_processor.py:38-44,86` (`accrued` returns a copy; prune on terminal order)
- Test: `execution/tests/` (extend)

- [ ] **Step 1: Failing tests** — (a) after a filled order settles, `engine._cid_for_order` has no entry for it. (b) Mutating the dict returned by `engine.accrued` does not change the processor's accrual; accrual entry pruned at terminal status.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — pop alongside the existing cancel-path pops (`:2303,2314` pattern); `return dict(self._brokerage_accrued)`; prune in the terminal-status hook the processor already observes — if none exists, prune lazily in `commit_fee` callers' settle path, no new registry.
- [ ] **Step 4: Run** execution suites — PASS.
- [ ] **Step 5: Commit** `fix(execution): pop settled correlation ids; encapsulate fee accrual`.

### Task 8: Dhan history bounds converted to IST (Finding 2)

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/_marketdata.py:189-232`
- Test: `brokers/tests/test_dhan_client.py` (extend)

- [ ] **Step 1: Failing test** — `history(..., start=04:00Z, end=10:15Z)` (09:30–15:45 IST): captured request params must read `09:30`/`15:45` wall time, today they read `04:00`/`10:15`.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — at function entry: `start = to_ist_naive(start) if start.tzinfo else start` (same for `end`), using the existing domain helper. Naive inputs untouched.
- [ ] **Step 4: Run** Dhan client tests — PASS (naive-path cases unchanged).
- [ ] **Step 5: Commit** `fix(dhan): history bounds converted to IST before formatting`.

### Task 9: Parser integrity — no fabricated timestamps, zeros, or silent truncation (Finding 8)

**Files:**
- Modify: `brokers/src/tradex_brokers/dhan/_marketdata.py:257-274` (raise `SDKError` on array-length mismatch instead of `min`)
- Modify: `brokers/src/tradex_brokers/common/client_shared.py:39-50` (`parse_timestamp_fallback` — raise after both parses fail; keep name/signature, callers already handle `SDKError`)
- Modify: `brokers/src/tradex_brokers/upstox/_marketdata.py:81-86` (skip-and-count rows with `len < 6` or unparseable ts; never zero-fill)
- Test: `brokers/tests/` Dhan/Upstox marketdata tests (extend; fix the test that codifies truncation)

- [ ] **Step 1: Failing tests** — (a) Dhan response with `volume` one short → `SDKError`, no candles. (b) Unparseable timestamp → raises, no fallback stamp. (c) Short Upstox row → skipped/counted, no zero candle.
- [ ] **Step 2: Run, confirm FAIL** (truncation/fallback/zeros today).
- [ ] **Step 3: Implement** — three minimal edits above. Grep all `parse_timestamp_fallback` callers first; each must already tolerate `SDKError` or gain the existing error path — no new error types.
- [ ] **Step 4: Run** brokers marketdata suites — PASS.
- [ ] **Step 5: Commit** `fix(brokers): fail loud on malformed history payloads`.

### Task 10: Migration rollback cannot delete the only copy (Finding 3)

**Files:**
- Modify: `market_data/src/tradex_market_data/universe_sync.py:386-404`
- Test: `market_data/tests/` universe-sync tests (extend)

- [ ] **Step 1: Failing test** — force `_log_rename` to raise after copy: expect `old_dir` intact and result `success=False` with the data still readable at the old symbol.
- [ ] **Step 2: Run, confirm FAIL** (both trees gone today).
- [ ] **Step 3: Implement** — `_log_rename` before `rmtree(old_dir)`; rollback deletes `new_dir` only while `old_dir.exists()`. Two-line reorder + one guard.
- [ ] **Step 4: Run** universe-sync tests — PASS.
- [ ] **Step 5: Commit** `fix(lake): migration rollback preserves the surviving copy`.

### Task 11: CONFLICT_REJECT is two-phase (Finding 4)

**Files:**
- Modify: `market_data/src/tradex_market_data/parquet_storage.py:700-751`
- Test: `trading/tests/datalake/test_ingestion_contract.py` (extend)

- [ ] **Step 1: Failing test** — multi-partition batch (two months, conflict in the second): expect `ConflictingObservationError` and **zero** partitions written (read back both months unchanged).
- [ ] **Step 2: Run, confirm FAIL** (first month already written today).
- [ ] **Step 3: Implement** — collect `(parquet_file, merged)` outcomes first; if `conflicts and conflict == CONFLICT_REJECT`, raise before any `_write_atomic`; otherwise write all. Keep quarantine behaviour.
- [ ] **Step 4: Run** ingestion-contract suite — PASS.
- [ ] **Step 5: Commit** `fix(lake): conflict-rejected batches write nothing`.

### Task 12: Rate limiter charged per transport attempt (Finding 13)

**Files:**
- Modify: `brokers/src/tradex_brokers/common/resilience.py:576-624,745-776`
- Test: `brokers/tests/` resilience tests (extend)

- [ ] **Step 1: Failing test** — a GET that 5xx-retries 3 times consumes 3 limiter tokens (assert acquire count / bucket state).
- [ ] **Step 2: Run, confirm FAIL** (1 token today).
- [ ] **Step 3: Implement** — move the acquire into the retry loop (per attempt) in `RetryableHttpClient` or its caller; keep breaker/cooldown logic untouched.
- [ ] **Step 4: Run** resilience suites — PASS.
- [ ] **Step 5: Commit** `fix(brokers): charge rate limiter per attempt`.

### Task 13: Window-loader cache bound + loud broker fallback (Finding 17 + 14 cache part)

**Files:**
- Modify: `market_data/src/tradex_market_data/window_loader.py:248,280-283,389-415`
- Test: `market_data/tests/` window-loader tests (extend)

- [ ] **Step 1: Failing tests** — (a) `_as_of_cache` never exceeds the bound after N distinct `history_as_of` calls. (b) `broker_history` raising `RateLimitError` is logged (caplog) and visible on the result, not a silent `source=NONE`.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — `functools.lru_cache`-style bounded dict (128 entries, stdlib `OrderedDict` pop-oldest — no new dependency); `log.exception(...)` in the except branch and surface the error on `MarketWindow` via its existing fields.
- [ ] **Step 4: Run** window-loader suites — PASS.
- [ ] **Step 5: Commit** `fix(market-data): bound decision cache; surface broker fallback failures`.

### Task 14: Bind fail-closed + Origin check on HTTP mutations (Finding 5)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py:1042-1059,605-630` (factory guard + middleware)
- Modify: `interfaces/src/tradex_interfaces/routes/desk.py:253-259` (no route change expected — middleware covers it)
- Test: `interfaces/tests/test_fastapi_app.py` / security tests (extend)

**Interfaces:** Consumes: `allowed_ui_origins(state)` (`auth/origin.py:105`). Produces: mutating requests whose `Origin` header is present and not allowed → 403; `serve_app` refuses when `_SERVE_ENV_HOST` is unset.

- [ ] **Step 1: Failing tests** — (a) `serve_app()` with `TRADEX_SERVE_HOST` unset raises/refuses instead of defaulting. (b) POST `/api/desk/proposals/x/confirm` with `Origin: https://evil.example` → 403; with the UI origin → proceeds (mocked desk).
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — in `serve_app`, require the env host to be set by `start_fastapi_server` (fail closed, docstring already admits the gap); add a small middleware beside CORS reusing `allowed_ui_origins`, applied to non-GET/HEAD/OPTIONS. Non-browser clients (no Origin) unaffected — same rule MCP uses.
- [ ] **Step 4: Run** interfaces app/security suites — PASS.
- [ ] **Step 5: Commit** `fix(api): fail-closed factory bind; Origin gate on mutations`.

### Task 15: Desk confirm off the event loop, serialized per proposal (Finding 15)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/desk.py:253-289`
- Modify: desk proposal fold site found by grep (`application/src/tradex_application/desk/proposals.py` around `:182,214`) — lock only, no state-machine change
- Test: `interfaces/tests/` desk route tests (extend)

- [ ] **Step 1: Failing tests** — (a) handler does not block the loop (confirm runs via `asyncio.to_thread`; assert with a slow stub + concurrent health request). (b) Two concurrent confirms on one proposal → second is 409, never 500.
- [ ] **Step 2: Run, confirm FAIL** (inline call; uncaught inflight → 500 today).
- [ ] **Step 3: Implement** — wrap `_desk().confirm(...)` in `asyncio.to_thread`; per-proposal lock in `Desk.confirm`; map `IdempotencyInflight` → 409 alongside existing mappings.
- [ ] **Step 4: Run** desk suites — PASS.
- [ ] **Step 5: Commit** `fix(api): desk confirm off-loop and serialized`.

### Task 16: Heatmap GET never writes unlocked (Finding 16)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/market_overview.py:175-185`
- Test: `interfaces/tests/test_market_data_routes.py` (extend)

- [ ] **Step 1: Failing test** — concurrent heatmap GET + desk PUT: final state equals the PUT's revision/content (no stale overwrite); today the GET can win with an unchanged revision.
- [ ] **Step 2: Run, confirm FAIL** (race — if flaky to trigger, assert the lock is taken by construction via a blocking sink stub).
- [ ] **Step 3: Implement** — take the existing `binding.lock` (`desk_store.py:61`) around provider→sync→sink. No new lock type.
- [ ] **Step 4: Run** market-data route suites — PASS.
- [ ] **Step 5: Commit** `fix(api): heatmap sync holds the desk binding lock`.

### Task 17: Compose `--api-key` made real on /metrics only (Finding 6)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/cli.py:76-123` (accept `--api-key` on `serve`)
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py:867-868` (`/metrics` gate uses the key when provided)
- Modify: `httputil/src/tradex_http/keys.py` — **consume as-is** via `keys_match`; do not edit unless a caller needs a str/bytes shim (adapt at call site)
- Test: `observability/tests/test_deploy_artifacts.py:1628-1650` (extend: parse the compose command through the real CLI parser)

**Interfaces:** Produces: `tradex serve --api-key K` starts; `/metrics` requires `keys_match(header, K)` when K is set; all other routes unchanged (loopback-anon design preserved). This revives `tradex_http` with a real importer — do not delete the package.

- [ ] **Step 1: Failing test** — parse the exact compose argv with the CLI parser (today: SystemExit unrecognized); `/metrics` without/with wrong key → 403, with key → 200.
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — one optional argument threaded to the app factory/`app.state`; gate only `/metrics` (Prometheus is the documented consumer). Compose file unchanged.
- [ ] **Step 4: Run** deploy-artifact + interfaces suites — PASS.
- [ ] **Step 5: Commit** `fix(deploy): --api-key accepted and enforced on /metrics`.

### Task 18: DuckDB service — autoload off, no count re-run (Finding 18)

**Files:**
- Modify: `services/duckdb-analytics/src/duck_analytics/catalog.py:73-74` (`SET autoload_known_extensions=false; SET autoinstall=false` beside existing SETs)
- Modify: `services/duckdb-analytics/src/duck_analytics/query.py:116-129` (fetch cap+1 rows; drop count re-execution, report total as unknown/`None`)
- Test: `services/duckdb-analytics/tests/test_query_guards.py` (extend)

- [ ] **Step 1: Failing tests** — (a) `SELECT st_point(1,2)` rejected or extension-free connection settings present (`current_setting('autoload_known_extensions')` = false). (b) Truncated query executes the caller SQL exactly once (count executions via stub/connection spy).
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — two SETs on the catalog connection; cap+1 fetch pattern in `query.py`. Keep the parser guard as-is (denylist stays; autoload-off is the boundary).
- [ ] **Step 4: Run** duckdb-analytics suites — PASS.
- [ ] **Step 5: Commit** `fix(duckdb): disable extension autoload; single-pass truncation`.

### Task 19: Live/sim parity guards (Finding 9)

**Files:**
- Modify: `runtime/src/tradex_runtime/bar_rollup.py:61-72` (count+log late/revised drops; existing shortcut comment becomes the metric's reason)
- Modify: `replay/src/tradex_replay/synthetic_ticks.py:175-237` (causal generation: no anchoring to close/high/low before those prints exist; or gate behind an explicit display-only flag defaulting off for strategy replay)
- Test: `runtime/tests/` bar-rollup tests + `replay/tests/` synthetic-tick tests (extend)

- [ ] **Step 1: Failing tests** — (a) Rule-set validation/promotion path warns or refuses when the validated window includes minutes the live grid cannot serve (15:15–15:29 for 1m Dhan). (b) A tick-reactive replay strategy cannot observe the bar's high/low/close before the bar's final tick (assert no tick equals close before last tick in `anchored` mode, or mode rejected for replay).
- [ ] **Step 2: Run, confirm FAIL.**
- [ ] **Step 3: Implement** — smallest forms: expose dropped-late count on the rollup (counter beside existing metrics); in synthetic ticks, remove close-anchoring for strategy replay (display path keeps current behaviour behind its existing flag). No new framework.
- [ ] **Step 4: Run** runtime rollup + replay suites — PASS.
- [ ] **Step 5: Commit** `fix(parity): guard unservable windows; causal synthetic ticks`.

### Task 20: Event log JSON v3 codec (Finding 19)

**Files:**
- Modify: `execution/src/tradex_execution/sqlite_event_store.py:541-552,762-804` (register schema v3 decoder; `_encode` writes JSON for new rows)
- Test: `execution/tests/` event-store tests (extend): round-trip all current event types under v3; v1/v2 pickle fixtures still replay.

**Interfaces:** Produces: `SCHEMA_VERSION = 3`; rows written after this task are JSON payloads decoded by the registry; `_DECODERS[1]`, `_DECODERS[2]` unchanged (pickle, allowlisted) for history.

- [ ] **Step 1: Failing tests** — write each live event type via the store, read back equal; a stored v2 pickle fixture replays identically; tampered JSON fails hash verification.
- [ ] **Step 2: Run, confirm FAIL** (no v3 decoder today).
- [ ] **Step 3: Implement** — typed JSON encode/decode for the domain event/value objects already enumerated in `ALLOWED_PICKLE_CLASSES` (reuse that list as the field inventory — it is the spec of what events carry). Hash input format unchanged; only payload encoding changes. Keep the allowlist unpickler for v1/v2.
- [ ] **Step 4: Run** event-store + recovery suites — PASS.
- [ ] **Step 5: Commit** `feat(execution): JSON v3 event payloads, pickle read-only for history`.

### Task 21: Whole-branch review + predeploy gate

- [ ] **Step 1:** Dispatch final reviewer (most capable model) with `scripts/review-package <merge-base> HEAD`: must-fix list, any Minor roll-up from task reviews, 11 pre-existing ruff errors (fix only if touched files — do not sweep).
- [ ] **Step 2:** `bash scripts/predeploy_gate.sh` green (install, lint, types, imports, tests, image).
- [ ] **Step 3:** Re-run the audit's concrete cases as a checklist (each Must finding's reproducer) and record pass/fail in the ledger.
- [ ] **Step 4:** `superpowers:finishing-a-development-branch`.

---

## Self-Review (writing-plans checklist, run by author)

1. **Spec coverage:** Findings 1–20 map to Tasks 1–20 (14 cache part → Task 13; 9 split → Task 19 both halves; 6 → Task 17). No finding lacks a task; no task lacks a finding.
2. **Step scan:** Every step names one action with a checkable result; bodies appear only where the signature/test leave the algorithm open (won't-fix items in Tasks 4, 6, 20 describe the approach in one line, deliberately).
3. **Type consistency:** `is_valid_bracket` (Task 6) is the only new cross-package name and is defined before its consumers in the same task; `SCHEMA_VERSION = 3` (Task 20) is the only schema change; `keys_match` consumed unchanged (Task 17).
4. **Review Focus:** all five lines map to tasks 2/8 (TZ), 4/5/15 (concurrency), 9 (malformed payloads), 13 (outage ≠ empty), 20 (legacy rows).
5. **Proportion:** plan is long because the audit has 20 independent findings; each task stays a single test cycle. No god-module splits (deliberately deferred — noted in the audit's left-out list, not smuggled into fixes).

## Execution notes for the controller

- **Order:** Task 0 → Lane A (1–3) → Lane B (4–7, sequential in `engine.py`/`fill_sources.py`) → Lane C (8–13) → Lane D (14–18) → Lane E (19–20) → Task 21. Lanes are file-disjoint except Task 6 (domain) which must land before any later bracket work — none is scheduled after it depends on it.
- **Ledger:** `.superpowers/sdd/progress.md`, one line per reviewed task; after any compaction, trust ledger + `git log` over memory.
- **Dirty-tree caveat:** if Task 0's BASE commit is declined, every task's diff review must be scoped to its own files (`git diff -- <files>`) and the reviewer told the tree was dirty at BASE.
