# TradeX v4 Remediation (Audit Findings) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix every confirmed finding from the 2026-12-05 full-code + architecture + infra review (code findings 1–20, infra findings F1–F15, architecture gaps A–E, and the 15 left-out items) without breaking the 7,339-test suite, the layering contracts, or live/paper/backtest parity.

**Architecture:** Wave-based multi-agent execution. Wave 1 fixes the money-path blockers (auth, duplicate orders, lost fills, traversal, dead infra chain) in parallel across disjoint file sets. Wave 2 fixes strategy/execution/feed correctness. Wave 3 fixes broker fidelity, async/unbounded scale risks, and infra hardening. Wave 4 closes architecture gaps and lean deletions. Wave 5 is a controller-run integration gate. One file, one owner at a time: `execution/engine.py` and `runtime/startup.py` are serialized lanes; everything else parallelises by package.

**Tech Stack:** Python 3.12 target, `uv` workspace (15+ packages), RxPY bus, FastAPI/uvicorn, SQLite event store, parquet datalake, pytest (7,339 tests), ruff/mypy ratchets, import-linter contracts, Docker Compose + Prometheus/Alertmanager.

**Spec:** 2026-12-05 full review (this session): code findings 1–20, infra findings F1–F15, architecture gaps A–E, left-out list. Diagrams: `docs/architecture-review/tradex-architecture.html` (delivered), `docs/architecture-review/tradex-infra.json` (candidate written, validation pending — Task 0.3).

## Global Constraints

- Python **3.12+**; ruff/mypy target `py312` (`pyproject.toml`); local `.venv` may be 3.13 — CI is the 3.12 evidence, results must not depend on 3.13-only behaviour.
- Installs only via `uv sync --frozen`; run tools via `uv run --no-sync`. Never `pip install` the workspace.
- **Worktree venv trap (CLAUDE.md lesson 1):** the shared `.venv` editable installs point at the main checkout, so a worktree using the shared venv silently tests main-checkout code. Every worktree MUST run its own `uv sync --frozen` and verify: `.venv/bin/python -c "import tradex_domain as m; print(m.__file__)"` prints a path inside the worktree. If it prints the main checkout path, STOP. Never trust a worktree test run without this check.
- Money is `Decimal` end-to-end; no `float` on prices/quantities/fees/P&L decisions.
- `ExecutionEngine.submit()` remains the only order door (AC-22); strategies/bus never place orders directly.
- Datalake timestamps are IST tz-naive wall clock; tz-aware input is **converted**, never relabelled.
- Layering contracts must stay green: `lint-imports` (16 contracts) and `tests/test_import_boundaries.py` (23 tests). No new upward imports.
- Ruff/mypy are ratchets (`.ruff_baseline`, `.mypy_baseline`): counts may fall, never grow. Never `--set-baseline` to pass a task.
- No live broker calls in tests. Broker behaviour is tested through fakes/transports already in the tree. No credentials in code, logs, or fixtures.
- Every fix lands test-first (superpowers:test-driven-development): a failing test that reproduces the finding, then the smallest fix, then targeted tests, then the package suite.
- File-ownership serialization: `execution/src/tradex_execution/engine.py` — single lane (Tasks 3, 8a–8d, 18 in that order). `runtime/src/tradex_runtime/startup.py` — single lane (Tasks 10, 18). All other tasks own disjoint files and may run in parallel.
- Model tiers (subagent-driven-development): cheap = mechanical config/text sweeps with complete spec; standard = multi-file fixes; capable = engine accounting (Task 8), boot/gateway restructure (Task 18), final review (Task 21).

## Review Focus

- **Unauthenticated or wrongly-credentialed caller** (no key, wrong key, session-cookie-only, WS vs HTTP): money mutations, workspace writes, and backtest/scanner CPU must refuse; valid-key behaviour unchanged. Pinned in Task 1.
- **Venue accepted, client doesn't know** (timeout/5xx after send, re-delivered fill, duplicate `OrderFilled`): never place twice, never book twice, never charge fees twice. Pinned in Tasks 2, 3, 8d.
- **Tz-aware timestamps from every source** (Dhan UTC-aware, Upstox epoch/`+05:30`, datalake naive IST): identical wall-clock result on every path. Pinned in Task 9.
- **Many strategies / many instruments per candle** (live boot registers one handler per instrument): `next_open` deferral must count per-instrument bars, not handler invocations. Pinned in Task 6.
- **Restart with a refused-but-logged fill, and adoption after a round-trip close**: recovery must reproduce the live book exactly; flat local rows must not read as a partial venue read. Pinned in Tasks 8b, 8d.

---

## Wave 0 — Baselines and isolation (controller, sequential)

### Task 0.1: Worktree + venv verification harness

**Files:**
- Create: `docs/superpowers/plans/2026-12-05-remediation-multiagent-plan.md` (this plan)
- Create: `.superpowers/sdd/progress.md` (ledger, git-ignored scratch)

**Interfaces:**
- Consumes: superpowers:using-git-worktrees at execution time.
- Produces: one branch + worktree per wave (never per task), each with a verified `.venv`.

- [ ] **Step 1:** Create the Wave 1 worktree/branch from current HEAD using using-git-worktrees; record base SHA in the ledger.
- [ ] **Step 2:** In the worktree run `uv sync --frozen`, then the import-path check from Global Constraints. Expected: path inside the worktree; otherwise STOP and fix the venv before any task runs.
- [ ] **Step 3:** Baseline, recorded in the ledger: full suite `pytest -q -p no:cacheprovider -m "not live"` (expect 7,339 collected; note any pre-existing failures by name), `scripts/ruff_ratchet.py`, `scripts/mypy_ratchet.py`, `lint-imports`, `tests/test_import_boundaries.py`.
- [ ] **Step 4:** Commit nothing; the ledger is scratch. Report baseline numbers before Wave 1 dispatch.

### Task 0.2: Finish the infra topology diagram

**Files:**
- Modify: `docs/architecture-review/tradex-infra.json` (candidate already written, unvalidated)
- Produce: `docs/architecture-review/tradex-infra.html`

- [ ] **Step 1:** Validate: `node bin/archify.mjs validate architecture docs/architecture-review/tradex-infra.json --quality showcase --json` from the archify skill dir. Fix only diagnosed subjects; two non-improving rounds = stop and report.
- [ ] **Step 2:** Deliver: `node bin/archify.mjs deliver architecture <json> docs/architecture-review/tradex-infra.html --quality showcase --json`, then `visual-check`. A passing validation freezes the candidate — no edits after.
- [ ] **Step 3:** Commit both files: `docs: add TradeX infra topology diagram (as-shipped, broken chain marked)`.

### Task 0.3: Dispatch mechanics

- [ ] **Step 1:** For each task below, generate its brief (`scripts/task-brief` from the subagent-driven-development skill dir) and dispatch with brief path + report path (`task-N-report.md`); implementers return DONE / DONE_WITH_CONCERNS / NEEDS_CONTEXT / BLOCKED only.
- [ ] **Step 2:** After each task: `scripts/review-package BASE HEAD` → task reviewer (spec compliance + code quality, both verdicts required). Critical/Important → one fix dispatch → re-review. Append `Task N: complete (commits <base7>..<head7>, review clean)` to the ledger.
- [ ] **Step 3:** Parallel dispatch ONLY within a wave's disjoint file sets (dispatching-parallel-agents). Engine/startup lane tasks run sequentially regardless of wave.

---

## Wave 1 — Money-path blockers (parallel, disjoint files)

### Task 1: Authenticate money mutations (finding 1; infra F6)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/orders.py:385-393` (`_mut_deps`), `fastapi_app.py:294-297`, `routes/chart.py` write routes (890, 1006, 1133, 1150), `routes/agent.py:156-162`, `auth/deps.py:93-156`
- Test: `trading/tests/interface/test_csrf_enforcement.py` (extend), new `trading/tests/interface/test_money_auth.py`

**Interfaces:**
- Consumes: existing `require_auth`, `require_csrf_if_session` in `auth/deps.py` (unwired on these routers today).
- Produces: every POST/PUT/DELETE requires a valid API key when one is configured; anonymous-with-key-configured → 401/403. No-key local paper dev path unchanged.

- [ ] **Step 1:** Write failing tests: (a) no `X-API-Key` with key configured → POST `/orders` refused; (b) wrong key → refused; (c) anonymous PUT `/api/charts/workspace/{id}` → refused; (d) valid key → not 403 (keep existing assertion).
- [ ] **Step 2:** Run: `pytest trading/tests/interface/test_money_auth.py -v` — Expected: FAIL (requests succeed today).
- [ ] **Step 3:** Implement: add `Depends(require_auth)` and `Depends(require_csrf_if_session)` to `_mut_deps` and chart write routes; add CSRF dep to `POST /api/agent/sessions`.
- [ ] **Step 4:** Run targeted + `trading/tests/interface/` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(auth): require API key on money mutations (orders, chart writes, agent sessions)`.

### Task 2: Duplicate-order guard + no-retry mutations (finding 2)

**Files:**
- Modify: `runtime/src/tradex_runtime/live.py:133,173-174`, `brokers/src/tradex_brokers/common/provider_client.py:317-336`, `common/resilience.py:582-628`, `dhan/_orders.py:146,211,276`, `upstox/_orders.py:127`
- Test: `tests/regression/test_broker_timeout_unknown.py` (extend with real fetch chain), `brokers/tests/common/test_resilience.py`

**Interfaces:**
- Consumes: `submit_mutation` uncertain-submission guard (exists, defeated by exception wrapping).
- Produces: transport failures keep their type (`TimeoutError`/`ConnectionError`) through `live.py`; post-send failures yield `OrderSubmissionUnknownError` + unresolved key; all order-creating POSTs (super/forever/slicing/GTT/plain) go through `submit_mutation`; mutations never retry in either client branch.

- [ ] **Step 1:** Write failing tests: (a) real `live.py` fetch → `RetryableHttpClient` chain raising timeout after send → `is_unresolved(key) is True` and second submit refused; (b) default-constructed `RetryableHttpClient` POST returning 500 attempted exactly once; (c) super-order POST timeout → unknown, not `ValueError`.
- [ ] **Step 2:** Run the three tests — Expected: FAIL (key freed; 3 attempts; `ValueError`).
- [ ] **Step 3:** Implement type-preserving re-raise in `live.py`; route the four creating POSTs through `submit_mutation`; apply the non-retryable guard to the urllib branch.
- [ ] **Step 4:** Run targeted + `brokers/tests/` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(brokers): preserve uncertain-submission guard in production wiring; never retry mutations`.

### Task 3: Bus must not swallow fill failures (finding 3) — engine lane, first

**Files:**
- Modify: `reactive/src/tradex_reactive/bus.py:295-348,462-473`, `execution/src/tradex_execution/engine.py:346` (subscription only)
- Test: `trading/tests/reactive/test_bus_error_isolation.py` (extend), `execution/tests/test_inbound_fill_cash_atomicity.py`

**Interfaces:**
- Consumes: `_apply_fill` contract at `engine.py:1204` (refused fill raises by design).
- Produces: `subscribe(of_type(..., isolate=False))` (name per implementer's minimal API choice, recorded in report) or an `on_subscriber_error` hook; engine fill bridge uses it; `_isolate` logs with traceback (`log.exception`).

- [ ] **Step 1:** Write failing test: subscriber raises inside `on_next` with isolation opted out → error reaches `on_error`/hook and `publish` does not report clean success; default isolation unchanged for ordinary subscribers.
- [ ] **Step 2:** Run — Expected: FAIL today.
- [ ] **Step 3:** Implement the opt-out minimally; wire the engine fill subscription; switch isolate logging to exception form.
- [ ] **Step 4:** Run targeted + `reactive/tests trading/tests/reactive` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(reactive): let money-path subscribers opt out of error isolation`.

### Task 4: Symbol traversal choke point (finding 4)

**Files:**
- Modify: `domain/src/tradex_domain/value_objects.py:24-65`, `instruments.py:45-62`, `market_data/src/tradex_market_data/parquet_storage.py:377,646,654`, `catalog.py:16-18,63,98`, `universe_sync.py:171,287,305-318`
- Test: `tests/domain/test_ohlcv.py` (extend), `market_data/tests/test_parquet_storage.py` (extend)

**Interfaces:**
- Produces: one validator rejecting `/`, `\`, NUL, `.`/`..` in symbol/underlying, enforced at `InstrumentId.__post_init__` AND dataframe upsert; partition paths asserted under the lake root. No valid NSE symbol changes meaning.

- [ ] **Step 1:** Write failing tests: `Equity.of("NSE","../../tmp/evil")` raises; dataframe upsert with traversal symbol raises; `migrate_symbol_lake` refuses traversal names before any `rmtree`.
- [ ] **Step 2:** Run — Expected: FAIL (accepted today, verified in audit).
- [ ] **Step 3:** Implement the single validator; route `catalog.py` through it (replace `_safe_symbol` bypass); assert `is_relative_to(ohlcv_root)` in partition resolution.
- [ ] **Step 4:** Run targeted + `domain/tests market_data/tests trading/tests/datalake` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(domain): reject path-traversal symbols at the instrument choke point`.

### Task 5: Infra blockers — alert chain, scrape, gateway profile (F1–F4)

**Files:**
- Modify: `deploy/compose.yml` (alertmanager flags :196-200, gateway env/volumes/healthcheck :105-128, api command :57-63), `deploy/alertmanager.yml:87,102`, `deploy/prometheus.yml:65-81`, `deploy/prometheus-rules.yml` (add `up{job="tradex"}` alert), `gateway/src/tradex_gateway/cli.py:26,53` (host resolution before `validate()`)
- Test: `observability/tests/test_deploy_artifacts.py` (update flag/DNS assertions)

**Interfaces:**
- Produces: `docker compose up` yields a starting Alertmanager with resolvable webhook URLs (`http://alertmanager-webhook:8080/...` short names); Prometheus scrapes succeed with a mounted credentials file or documented exempt path; gateway profile boots brokers (risk env + credentials env_file + runtime volume + healthcheck override to `:8100/v1/health`).

- [ ] **Step 1:** Write failing assertions: no `--webhook.*` flags in rendered compose config; receiver URLs use short service names; gateway service carries `TRADEX_RISK_*`, runtime volume, healthcheck override; an `up == 0` rule exists.
- [ ] **Step 2:** Validate current state: `docker compose -f deploy/compose.yml config` (client-side) + grep — Expected: assertions fail today.
- [ ] **Step 3:** Implement per finding F1–F4 fixes (delete flags, `--cluster.listen-address=`, short DNS names, `${TRADEX_API_KEY:?}` fail-fast + `credentials_file`, loopback-or-key publish for gateway, `cli.py` ordering fix). NOTE: `TRADEX_SERVE_API_KEY` env is read only by the multi-worker factory (`fastapi_app.py:472,530`); the single-process path needs the CLI arg — wire compose accordingly, do not assume env works.
- [ ] **Step 4:** Verify: `docker compose config` renders; if a Docker daemon is available, `compose up` smoke + `promtool check config`/`amtool check-config` if binaries present — record which ran in the report (daemon absence is not a pass).
- [ ] **Step 5:** Commit: `fix(infra): unbreak alertmanager/scrape/gateway compose wiring`.

**Wave 1 gate:** controller runs full suite in the wave worktree (own venv), ratchets, `lint-imports`; any red blocks Wave 2 merges. Merge wave branch → record in ledger.

---

## Wave 2 — Strategy / execution / feed correctness

### Task 6: `next_open` per-instrument bookkeeping (finding 6)

**Files:**
- Modify: `strategy/src/tradex_strategy/core/engine.py:291-331,394-437,601-631,757-762`
- Test: `strategy/tests/` + `trading/tests/parity/` (new multi-strategy case)

- [ ] **Step 1:** Write failing test: 3 strategies, `fill_delay_bars=1`, signal on bar 0 → `submit` must NOT happen during bar 0; fills at bar-1 open. (Audit-reproduced shape.)
- [ ] **Step 2:** Run — Expected: FAIL (submits during bar 0 today).
- [ ] **Step 3:** Implement: engine-level single subscription for counter/flush, or first-sight-of-candle (instrument+timestamp) guard; `release_at_bar` in per-instrument bars.
- [ ] **Step 4:** Run targeted + parity — Expected: PASS, backtest↔live parity test green.
- [ ] **Step 5:** Commit: `fix(strategy): count next_open deferral per instrument, not per handler`.

### Task 7: Sizer lot rounding + bracket validity (finding 12)

**Files:**
- Modify: `strategy/src/tradex_strategy/core/sizing.py:565-609,639-668`, `brackets.py:146-170` (read-only consume of `is_valid_bracket`)
- Test: `strategy/tests/` (sizing), `trading/tests/parity/test_bracket_backtest_parity.py`

- [ ] **Step 1:** Write failing tests: lot=50 budget ₹9,999 → quantity is a whole number of lots (≤399, multiple of 50); lone-stop signal sized by fallback, order carries no legs and size matches no-stop math.
- [ ] **Step 2:** Run — Expected: FAIL (399 today; stop-distance sizing today).
- [ ] **Step 3:** Implement: `units = lots.to_integral_value(FLOOR) * lot` in `_from_risk` and lot-round in `_cap`; sizer uses stop distance only when `is_valid_bracket(side, price, stop, target)` holds.
- [ ] **Step 4:** Run targeted + parity — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(strategy): whole-lot risk sizing; lone stops don't size as protected`.

### Task 8: Execution accounting lane (findings 7, 8, 9, 16, 17) — capable model, sequential 8a→8d

**Files:**
- Modify: `execution/src/tradex_execution/risk.py:552-556`, `engine.py:564-570,681-693,925,1036-1051,1204-1330,1590-1730`, `application/src/tradex_application/orders.py:158-171`, `reconciliation.py:568-591,828-921`, `cash_manager.py:84-89`, `fee_processor.py:44-50`, `kill_switch.py:120-152`
- Test: `execution/tests/` (new), `application/tests/test_order_shaping.py`, `trading/tests/interface/test_safety_adoption.py`

**Interfaces:**
- Produces: resulting-book position-cap check; sync door proves affordability before append (mirrors inbound door); modify shaping defaults from existing order and gates appends + kill switch like submit; realized P&L preserved on adoption-clear; fresh-ledger restore keeps `total_fees`; fee quote/commit split around dedup; adoption ignores qty-0 local rows.

- [ ] **Step 1 (8a):** Failing tests: at-cap SELL trim allowed (₹10,000 cap, long ₹10,000, SELL ₹4,000 → allowed); over-cap book can flatten. Run → FAIL. Fix via `_resulting_exposures()` gross. Run → PASS.
- [ ] **Step 2 (8b):** Failing test: sync BUY ₹1,000 + fee on ₹1,000 cash with event store → submit raises AND log contains no fill AND recovery leaves book empty/cash intact. Run → FAIL (recovery resurrects today). Fix: hold ledger transaction across proof→append→book; `_require_cash_for_fill` before `_append`. Run → PASS.
- [ ] **Step 3 (8c):** Failing tests: route-shaped `model_dump()` modify payload (Nones) succeeds with existing-order defaults; sparse MARKET modify keeps type/trigger; failing-append cancel raises before venue dispatch; modify under tripped kill switch refused. Run → FAIL. Fix shaping (mirror bracket branch `None` checks), gate appends, add kill-switch check; make `KillSwitch.active` setter trip risk consistently with boot usage. Run → PASS.
- [ ] **Step 4 (8d):** Failing tests: adoption-clear preserves realized −500; fresh `restore(500, 123)` reports fees 123; duplicate fill delivery does not advance accrual (second genuine partial charged full headroom); adoption with qty-0 local instrument + venue omitting it → not partial-refused. Run → FAIL. Fix the four sites. Run → PASS.
- [ ] **Step 5:** Run `execution/tests trading/tests/execution trading/tests/application application/tests` — Expected: PASS.
- [ ] **Step 6:** Commits per sub-task: `fix(risk): resulting-book position cap allows reductions`, `fix(engine): prove affordability before durable append on sync door`, `fix(orders): sane modify shaping + durable gating + kill-switch`, `fix(accounting): preserve fees/P&L on restore/adoption; quote-commit fees`.

### Task 9: Timezone conversion sweep (finding 10) — cheap model, mechanical

**Files:**
- Modify: `market_data/src/tradex_market_data/parquet_storage.py:391,451,481,551,581,714`, `market_provider.py:196-203`, `interfaces/src/tradex_interfaces/routes/chart.py:277-279` (consume `domain/market_calendar.py:31` `to_ist_naive`)
- Test: `market_data/tests/test_parquet_storage.py`, `trading/tests/interface/test_chart_history.py`

- [ ] **Step 1:** Write failing tests: UTC-aware `2026-01-05 04:00Z` upsert/read round-trips as naive `09:30`; tz-aware broker-fallback candle serializes to the same epoch as the naive-IST path.
- [ ] **Step 2:** Run — Expected: FAIL (04:00 today, verified in audit).
- [ ] **Step 3:** Implement `tz_convert(IST).tz_localize(None)` / `astimezone` at all seven sites; grep for remaining `tz_localize(None)` on aware input in `*/src` — must be zero.
- [ ] **Step 4:** Run targeted + `market_data/tests trading/tests/datalake` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(time): convert tz-aware stamps to IST, never relabel`.

### Task 10: Feed recovery delivers bars; late-tick bucket safety (findings 11, 13) — startup lane

**Files:**
- Modify: `runtime/src/tradex_runtime/startup.py:195-215,1272-1289`, `feed_recovery.py:182-357`, `bar_aggregator.py:160-187,443-446,531-584`
- Test: `trading/tests/runtime/test_feed_recovery*.py`, `test_bar_aggregator*.py`

- [ ] **Step 1:** Write failing tests: (a) empty-history recovery with last event 3h old → not READY (tail gap counted); (b) recovered bars reach the session aggregator/strategies before READY; (c) late tick for skipped minute does not destroy the forming later bucket; (d) early-bar late print does not rewrite close.
- [ ] **Step 2:** Run — Expected: FAIL (READY today; bucket lost today, audit-verified).
- [ ] **Step 3:** Implement: wire `on_history` + `record_closed_bar`/`on_bar_frame` in production composition; add tail term `(end-last_epoch)//step`; `_revise_closed` never touches the live bucket; track last-tick ts in `_Bucket`.
- [ ] **Step 4:** Run targeted + `runtime/tests trading/tests/runtime` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(feed): deliver recovered bars before READY; count tail gaps`, `fix(bars): late ticks never destroy the forming bucket`.

### Task 11: DuckDB guard + date handling (finding 5)

**Files:**
- Modify: `services/duckdb-analytics/src/duck_analytics/query.py:121,159-242`, `scanners.py:215`, `rs_score.py:55`, `resample.py:26-72`, `mcp/server.py:91-211`
- Test: `services/duckdb-analytics/tests/` (new guard tests)

- [ ] **Step 1:** Write failing tests: `FROM '/abs/path.parquet'` rejected; subquery-wrapped foreign table rejected; quote-bearing `as_of` rejected/reformatted safely; truncated-result count does not re-run unbounded SQL (timer armed or count dropped).
- [ ] **Step 2:** Run — Expected: FAIL (pass today).
- [ ] **Step 3:** Implement: explicit quoted-token rejection, recursive allowlist into subqueries, `datetime.fromisoformat` parsing, count path bounded by the same interrupt timer.
- [ ] **Step 4:** Run `services/duckdb-analytics/tests` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(duckdb): close allowlist bypasses; parse dates, never interpolate`.

**Wave 2 gate:** same controller gate as Wave 1. Engine-lane tasks (8a–8d) merge in order; no parallel engine edits.

---

## Wave 3 — Broker fidelity, async scale, infra hardening

### Task 12: Broker fidelity — refresh token, paper partials, history window (findings 14, 19)

**Files:**
- Modify: `brokers/src/tradex_brokers/common/auth_flow.py:102-135`, `runtime/src/tradex_runtime/live.py:369-395`, `brokers/paper/adapter.py:561-596,794-893`, `brokers/upstox/_marketdata.py:282-325`, `brokers/upstox/adapter.py:173-181`
- Test: `brokers/tests/common/test_token_lifecycle.py`, `test_paper_order_book.py`, `test_upstox_adapter.py`

- [ ] **Step 1:** Write failing tests: (a) second in-process Upstox mint sends the rotated token (persisted `rt-2`, not boot `rt-1`); (b) paper partial 20/50 completes when 100 more depth arrives; (c) Upstox same-day history 09:15–10:00 returns nothing after 10:00; (d) expired-token chain failure raises, not stale master chain.
- [ ] **Step 2:** Run — Expected: FAIL (all reproduced in audit).
- [ ] **Step 3:** Implement: mint-time token resolution from persisted state; include `PARTIALLY_FILLED` in retry filters + cumulative completion test; clip history to `[start,end]` after normalize; mirror Dhan's chain exception tuple.
- [ ] **Step 4:** Run `brokers/tests` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(brokers): mint-time refresh token; completable paper partials; clipped Upstox history`.

### Task 13: Event-loop offload + bounded inputs (findings 15, 18)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py:385,441,517-545,760,1072-1086`, `routes/market_data.py`, `routes/stream_indicators.py:340-385,591,792-796`, `contracts.py:176,484-489`, `routes/stream.py:178,875-939,985`, `auth/session_store.py:82-124`, `auth/rate_limit.py:65-90`, `fastapi_app.py:215`
- Test: `trading/tests/interface/` (new bounds tests), existing ws tests

- [ ] **Step 1:** Write failing tests: oversized `bars` body → 413/refused pre-compute; `subscribe_bars` beyond cap refused; expired session evicted on lookup and not counted active; drained rate bucket deleted; handler smoke proving lake/broker calls run off-loop (thread assertion or timing-safe fake).
- [ ] **Step 2:** Run — Expected: FAIL.
- [ ] **Step 3:** Implement: `asyncio.to_thread` wrappers (pattern at `chart.py:942`), non-blocking `ensure_loaded` (stale/empty tail + async publish), `Field(max_length=…)`, content-length 413 middleware, `Queue(maxsize=CONTROL_QUEUE_MAX)`, eviction in session store + rate limiter.
- [ ] **Step 4:** Run `trading/tests/interface` — Expected: PASS.
- [ ] **Step 5:** Commit: `fix(interfaces): offload sync work from event loop; bound bodies/queues/registries`.

### Task 14: Metrics thread-safety (finding 20) — cheap model

**Files:**
- Modify: `observability/src/tradex_observability/metrics.py:211,415,428-514`
- Test: `observability/tests/test_metrics_labels_buckets.py` (extend with race test)

- [ ] **Step 1:** Write failing test: 10 threads racing `counter("x").inc()` (small switch interval) → single `_Counter`, all increments kept; concurrent `snapshot()` during creation never raises.
- [ ] **Step 2:** Run — Expected: FAIL intermittently today (audit: 12/500 trials lost increments). Run the new test 20× to confirm red/green stability.
- [ ] **Step 3:** Implement: one `threading.Lock` guarding the three family dicts; snapshot items under lock, render outside.
- [ ] **Step 4:** Run targeted 20× + package tests — Expected: PASS every time.
- [ ] **Step 5:** Commit: `fix(observability): lock metric family dicts; scrape can't race creation`.

### Task 15: Quadratic hot paths (left-out sweep A)

**Files:**
- Modify: `analytics/src/tradex_analytics/cache.py:25-44`, `views.py:165-172`, `_round_trips.py:130`, `replay/src/tradex_replay/backtest.py:997-1017,1208-1215,1506-1510,166-203`, `runtime/src/tradex_runtime/replay_controller.py:604-636`, `market_data/src/tradex_market_data/parquet_storage.py:676-683`
- Test: `replay/tests/`, `analytics/tests/`, `runtime/tests/`, benchmarks in `benchmarks/` for before/after numbers

- [ ] **Step 1:** Write failing/perf tests: `BarStore` appends in place (no full copy — assert identity/growth bound); MTM uses bisect pointer (same results, instrumented scan count bounded); `date_range` reads extreme partitions only (spy on read calls).
- [ ] **Step 2:** Run — Expected: FAIL/perf-regressed today.
- [ ] **Step 3:** Implement per finding: in-place append + max-lookback cap; advancing pointer/`bisect` for MTM/volume/ADV; signals cursor; `epoch→position` dict in ReplayController; cached excursion times per symbol; partition-statistics `date_range`.
- [ ] **Step 4:** Run targeted parity tests (results must be byte-identical) + benchmarks — Expected: PASS, numbers recorded in report.
- [ ] **Step 5:** Commit: `perf: kill quadratic rescans in backtest/replay/cache/date_range`.

### Task 16: Infra hardening (F5–F15) — cheap/standard mix, config-dominant

**Files:**
- Modify: `deploy/compose.yml` (user mapping, api/gateway publish :78-84,124-125, logging blocks, stop grace), `deploy/Dockerfile:47-94` (httputil COPY, comment fix), `deploy/webhook-receiver.py:41-119`, `.github/workflows/quality-gate.yml:28,62,79-93,109,119-135`, `parity.yml:36,46-62`, `scripts/coverage_floors.py:93-131`, `scripts/mypy_ratchet.py:22-38,67`, `scripts/predeploy_gate.sh:24-40,53`, `.pre-commit-config.yaml:21`, `.dockerignore`, per-package `pyproject.toml` (reactive `rx`, duckdb extras, interfaces `tradex-brokers`/`pydantic`), root `pyproject.toml` testpaths + `--cov=tradex_http`, `cli.py:90-99` workers guard, `services/duckdb-analytics/.../config.py:22-62` (`TRADEX_DATALAKE_ROOT`), `scripts/backup.sh` (new, runbook-grade rsync/restic note)
- Test: `observability/tests/test_deploy_artifacts.py`, `httputil/tests/` (now collected), a dependency-coverage test asserting declared deps ⊇ top-level imports per package

- [ ] **Step 1:** Write failing checks: `httputil/tests` collected by root run (`--collect-only` count includes `test_keys`); coverage JSON with branch keys produced by the exact CI flags and floors script exits 0 on the repo and fails when a package is dropped from `--cov`; pre-commit literals hook exits non-zero on a planted literal; dependency-coverage test fails on current drifts (rx, duckdb extras, interfaces→brokers).
- [ ] **Step 2:** Run — Expected: FAILs as audited (F7 reproduced `KeyError: 'missing_branches'`; F8 8 tests uncollected).
- [ ] **Step 3:** Implement F5–F15 smallest fixes: `user:` uid mapping (or documented chown — code the mapping), loopback-or-key publishes, `--cov-branch` + fail-on-missing floors, httputil in testpaths/cov/mypy/import-lists/Dockerfile COPY, declared-dep fixes, webhook path check + length validation + `ThreadingHTTPServer` + non-root user, pin uv/actions by SHA/digest and drop `--with import-linter` (already locked), remove `|| true`, sync pre-commit ruff rev with lock, compose `logging:` caps, `.dockerignore` state dirs, DuckDB env root, paper `--workers>1` refusal-or-warning, backup script + restart-state-loss comment in compose header.
- [ ] **Step 4:** Verify: collect-only includes httputil; floors script green on CI-flag-shaped JSON and red on mutilated JSON; `docker compose config` renders; ratchets still green.
- [ ] **Step 5:** Commits per sub-block (config / webhook / deps / gates); final: `chore(infra): pin supply chain, un-vacuum gates, bound logs, ship backup runbook`.

**Wave 3 gate:** controller gate as before + `docker compose config` render check recorded.

---

## Wave 4 — Architecture gaps + lean (sequential where startup/engine-owned)

### Task 17: Boundary enforcers see everything (arch gap A)

**Files:**
- Modify: `tests/test_import_boundaries.py:14-128,254-266` (`_INTERNAL`/`_SRC`/`_ALLOWED`/`self_name` += `tradex_http`, `duck_analytics`), `pyproject.toml:144-192` (domain-purity list += gateway; fix reactive zero-import comment), stale `_ALLOWED` ceilings (`market_data→{replay,runtime}`, `strategy→market_data`, `runtime→tradex_trading`)
- Test: the boundary test itself is the test — it must fail on a planted violation before the fix

- [ ] **Step 1:** Plant a probe violation in a scratch copy (e.g. domain importing gateway) → demonstrate both enforcers pass it today. Record; remove probe.
- [ ] **Step 2:** Implement: generate/verify `_ALLOWED` against the actual import graph (fail on new AND stale edges); add http/duck scanning; fix comments/lists.
- [ ] **Step 3:** Run `lint-imports` + boundary tests — Expected: 16 contracts kept, 23+ passed, probe now caught.
- [ ] **Step 4:** Commit: `test(arch): boundary enforcers cover http/duck; fail on stale allowlist edges`.

### Task 18: Durable-before-publish + gateway `data_only` boot (arch gaps B, C) — startup lane, capable model

**Files:**
- Modify: `execution/src/tradex_execution/engine.py:664-674,877-902` (append before publish), `runtime/src/tradex_runtime/startup.py:469-473,533-562,692-765` (`boot(data_only=True)` path), `gateway/src/tradex_gateway/brokers.py:220-262`, `pyproject.toml:411-425` (drop `allow_indirect_imports` after)
- Test: `trading/tests/runtime/test_data_only_boot.py`, `execution/tests/` (append-failure publishes nothing)

- [ ] **Step 1:** Write failing tests: (a) event-store append failure on placement → nothing published to bus subscribers; (b) `boot(data_only=True)` constructs broker+feed with NO engine/risk/event-store/writer-lock (assert files absent, lock not taken); (c) gateway boot with data_only still serves quote/history via fakes.
- [ ] **Step 2:** Run — Expected: FAIL today.
- [ ] **Step 3:** Implement append→publish ordering; add `boot(data_only=...)` composing broker+feed directly (reuse `_compose_live_feed` pattern); switch gateway; remove `allow_indirect_imports` and tighten the contract.
- [ ] **Step 4:** Run targeted + `gateway/tests trading/tests/runtime` + `lint-imports` — Expected: PASS.
- [ ] **Step 5:** Commit: `refactor(boot): durable-before-publish; gateway boots data-only, no trading stack`.

### Task 19: Lean deletions + god-module extractions (arch gaps D, E; ponytail)

**Files:**
- Delete: `brokers/src/tradex_brokers/common/transport.py:95-185` (`HttpTransport.request/get/post/put/delete` — keep header/token holder or inline), urllib branch in `resilience.py`
- Delete: `interfaces/src/tradex_interfaces/contracts.py:604-857` (unused DTO suite), shadowed `_replay_error` (`routes/stream.py:999-1006`)
- Extract (no behaviour change): `routes/stream.py` `_load_replay_candles` + seed-parsing to module helpers; `startup.py` composer pattern extended (`_compose_strategies`, `_compose_durability`)
- Test: full interface + runtime suites must pass byte-identical; grep-zero callers before each deletion

- [ ] **Step 1:** For each deletion, record grep evidence (src+tests+config+docs) of zero production callers in the task report.
- [ ] **Step 2:** Delete dead stacks/DTOs; extract helpers; keep contracts green.
- [ ] **Step 3:** Run `trading/tests/interface trading/tests/runtime brokers/tests` + ratchets — Expected: PASS, lint count falls (ratchet baseline lowered only via the ratchet's own `--set-baseline` flow in a separate chore commit, with the diff reviewed).
- [ ] **Step 4:** Commit: `refactor: delete dead HTTP stack + DTO suite; extract stream/startup seams (−~400 lines)`.

### Task 20: Left-out sweep (remaining audit items)

**Files:**
- Modify: `replay/src/tradex_replay/backtest.py:745-759,832-841,1067-1078` (FIFO lots), `runtime/src/tradex_runtime/session_impl.py:253-363,356` + `writer_lock.py:110-177` (release-last, inode check), `runtime/startup.py` + `session_impl.py` (close stores/tape in teardown + stop), `market_data/universe_sync.py:305-331` + `parquet_storage.py:154,420-430` (atomic migrate, `fsync`, sync_lock), `reactive/bus.py:222` (publish-time cap), `config/env.py:32-34` + `domain/universe.py:50-75` (strict bool, utf-8-sig, header checks), `analytics/profiles.py:30-44` + `indicators.py:72-87` + `_math.py:437-456` (tick>0, flat RSI, rolling recovery), `corporate_actions.py:74-139` (ex-date-aware Decimal adjust or delete), `brokers/dhan/ws_streams.py:621-644` (chunked depth subscribe), `.gitignore:72` → `data/*` + `!data/.sync_blacklist.json`
- Test: per-item tests in the owning package suites (names in each report)

- [ ] **Step 1:** For each item write the failing test first (audit reproductions are the seed cases: two-lot bracket overwrite; lock dual-holder simulation; truncated migrate target; `tick_size<=0` hang with timeout guard; flat RSI; post-gap rolling sum; bool typo `flase`).
- [ ] **Step 2:** Implement item-by-item smallest fixes; commit per item (`fix(backtest): FIFO bracket lots`, `fix(runtime): writer lock released last + inode-verified takeover`, `fix(runtime): close stores/tape on rollback and stop`, `fix(lake): atomic rename migration with fsync`, `fix(bus): enforce nested cap at publish`, `fix(config): strict bools + utf-8-sig universe`, `fix(analytics): hang/edge guards`, `fix(corp-actions): ex-date-aware Decimal adjust`, `fix(dhan): chunk depth subscribe`, `chore(git): data/* ignore pattern`).
- [ ] **Step 3:** Run owning suites per item. `adjust_series`: if grep confirms zero production callers at execution time, DELETE instead of fixing (record evidence).
- [ ] **Step 4:** Final commit per item as above.

---

## Wave 5 — Integration gate (controller)

### Task 21: Whole-branch verification (verification-before-completion + requesting-code-review)

**Files:**
- No production edits except review-driven fix wave (one fixer dispatch with the complete list)

- [ ] **Step 1:** Merge waves in order 1→4 into the integration branch (worktree venv verified per merge). Resolve conflicts only in the serialized lanes by the lane owner.
- [ ] **Step 2:** Run: full suite (`-m "not live"`), ruff/mypy ratchets, `lint-imports`, boundary tests, `scripts/predeploy_gate.sh` (docker build + container paper boot; if daemon unavailable record it and run every non-docker step). Expected: all green; coverage ≥85 floor (`--cov-fail-under=85` with Task 16's branch fix).
- [ ] **Step 3:** Infra smoke with real binaries where available: `docker compose up -d` (or record daemon absence), `promtool check rules`, `amtool check-config`, curl `/health/live`, `/health/ready`, `/metrics` (auth), gateway `/v1/health`. Record actual outputs — a skipped smoke is reported as skipped, never as pass.
- [ ] **Step 4:** Dispatch whole-branch reviewer (most capable model) with `review-package MERGE_BASE HEAD`; fix Critical/Important via ONE fixer dispatch; re-review.
- [ ] **Step 5:** finishing-a-development-branch: present merge/PR options. Ledger closed with final SHAs.

---

## Appendix: Spec coverage (audit finding → task)

| Finding | Task | Finding | Task |
|---|---|---|---|
| 1 Unauth money mutations | 1 | 13 Late tick bucket | 10 |
| 2 Duplicate-order guard | 2 | 14 Upstox refresh replay | 12 |
| 3 Bus swallows fills | 3 | 15 Event-loop blocking | 13 |
| 4 Symbol traversal | 4 | 16 Adoption after close | 8d |
| 5 DuckDB guard | 11 | 17 Fees/P&L accounting | 8d |
| 6 next_open lookahead | 6 | 18 Unbounded inputs | 13 |
| 7 Position cap traps exits | 8a | 19 Broker fidelity | 12 |
| 8 Sync fills resurrect | 8b | 20 Metrics race | 14 |
| 9 Modify path ×3 | 8c | F1 Alertmanager flags | 5 |
| 10 TZ relabel | 9 | F2 Scrape 403 | 5 |
| 11 Feed recovery no bars | 10 | F3 Gateway crash-loop | 5 |
| 12 Sizer lots/stop | 7 | F4 Gateway state/env | 5 |
| F5 uid vs mounts | 16 | F10 Webhook receiver | 16 |
| F6 LAN paper publish | 1, 16 | F11 Pinning | 16 |
| F7 Coverage floors crash | 16 | F12 Can-fail gates | 16 |
| F8 httputil excluded | 16, 17 | F13 Backup/logs | 16 |
| F9 Dep drift | 16 | F14 DuckDB env | 16 |
| Arch A Enforcer blind spots | 17 | F15 Paper workers | 16 |
| Arch B Publish-before-append | 18 | Left-out: brackets/lock/leaks/atomic/cap/loader/analytics/corp-actions/depth/gitignore | 20 |
| Arch C Gateway flag isolation | 18 | Left-out: quadratics | 15 |
| Arch D God modules | 19 | Diagrams | 0.2 |
| Arch E Dual ownership | 19 (partial: stream aggregators documented; full reroute deferred as follow-up) | | |
