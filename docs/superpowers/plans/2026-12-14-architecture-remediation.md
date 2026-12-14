# Architecture Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore the deploy gate to green, route all lake SQL through the guardrailed DuckDB service, close the backtest/paper/live parity ledger, extract the agent from `interfaces`, decompose the four god functions, and consolidate test ownership — without changing any public API shape.

**Architecture:** Wave 0 makes the ratchet gates trustworthy again (they are the safety net every later wave leans on). Wave 1 funnels the 9 raw `duckdb.connect()` sites in `interfaces` through the existing `duck_analytics.QueryService` (parser-based read-only check, row caps, 60s interrupt timeout, 4GB memory cap), keeping response contracts byte-identical under the existing lake parity tests. Wave 2 pins each of the 11 `docs/DIVERGENCE.md` rows to a named owner plus either a fix or a strict xfail. Waves 3–5 are structural: extract `tradex_agent`, split god functions behind their current signatures, then move per-package tests out of `trading/`.

**Tech Stack:** Python ≥3.12, uv workspace (15 members), DuckDB via `duck_analytics`, FastAPI/uvicorn, pytest, ruff/mypy ratchets, import-linter.

**Spec:** Architecture re-review of 2026-12-14 (findings F1–F9 in session record) + `docs/DIVERGENCE.md` (parity ledger to be drained by Task 5) + `CLAUDE.md` standing lessons.

## Global Constraints

- Python `>=3.12`; ruff `line-length = 100`, `target-version = "py312"` (root `pyproject.toml`).
- Ratchet baselines may only shrink: `.ruff_baseline` = **110**, `.mypy_baseline` = **101**, `scripts/broad_handler_baseline.json` `interfaces/src/tradex_interfaces` = **96** at plan start. Lower deliberately with the ratchet's `--set-baseline` only after the count genuinely falls; never raise.
- Complexity ceilings `max-complexity=300`, `max-branches=300`, `max-statements=850` must not rise (`tests/test_complexity_gate.py::EXPECTED_THRESHOLDS`); they may be lowered in Task 7 with a note in `docs/specs/`.
- Import-linter: 14 contracts, 0 broken, must stay 0 broken after every task (`lint-imports`).
- Money stays `Decimal` in `execution`/`domain`; the desk sizing fee path is migrated to `Decimal` in Task 5, not the reverse.
- No public HTTP/WS response shape changes: lake routes keep `ok/error/columns/rows/row_count/truncated/point_in_time_safe`; `/ws/stream` message types unchanged.
- Coverage floor 85 aggregate + per-package branch floors (`scripts/coverage_floors.py`) must not regress.
- One production `ExecutionEngine(` construction site (`application/pipeline.py:734`) and one venue door (`ExecutionEngine.submit()`) — no new construction sites in any task.
- Commit per task (small, reviewable). Never commit `.run-logs/`, `data/`, `.env.local`, `node_modules/`.

## Review Focus

1. **Torn parquet during concurrent upsert** — `QueryService.execute` retries once on `duckdb.IOException`; a naive migration that bypasses it reintroduces spurious 500s while `tradex sync` rewrites partitions. Every migrated call site must inherit the retry (Task 2 test).
2. **Scoped catalog over zero partitions** — `_make_query_service(symbols=..., months=...)` raises `FileNotFoundError` when scope is empty; routes must map that to their existing `{"ok": false, ...}` payload, never a bare 500 (Task 2).
3. **LIMIT wrapping changes truncation semantics** — `QueryService._apply_limit` wraps SQL in `SELECT * FROM (...) LIMIT cap` and re-runs a `count(*)` when truncated; screener aggregations must pass an explicit high limit or their row counts change silently (Tasks 2–3).
4. **Silent backtest value changes from parity fixes** — wiring `analytics` into paper/live or unifying fees will move golden values; each change must be recaptured deliberately with the diff reviewed, never absorbed silently (Task 5).
5. **Agent extraction import cycle** — `tradex_agent` tools currently import `tradex_interfaces.routes.lake_query` and `contracts.BacktestConfig`; a straight move creates `interfaces → agent → interfaces`. The port/adapter split in Task 4 is load-bearing, and the `tradex-agent` MCP entrypoint must still import without optional SDKs.

---

### Task 1: Restore the ratchets to green (Wave 0)

**Files:**
- Modify: `pyproject.toml` (`[tool.ruff] extend-exclude`, add `.run-logs`)
- Modify: `.ruff_baseline`, `scripts/broad_handler_baseline.json` (via `--set-baseline` only)
- Modify: files carrying the net lint/broad-handler debt — concentrated in `interfaces/src/tradex_interfaces/routes/stream.py` (23 broad handlers), `routes/lake_query.py` (5), `routes/agent.py` (2 lint), and the E501/I001/F401 sites ruff reports
- Modify: `interfaces/src/tradex_interfaces/routes/artifacts.py` (duplicate OpenAPI operation ID)
- Test: `scripts/tests/test_broad_handler_ratchet.py` (existing), `tests/test_complexity_gate.py` (existing)

**Interfaces:**
- Consumes: nothing; this is the first task.
- Produces: green `scripts/ruff_ratchet.py`, `scripts/broad_handler_ratchet.py --check`, `scripts/mypy_ratchet.py` on a pristine checkout — the precondition every later task's verification relies on.

**Measured starting point (pristine `git archive HEAD` export):** ruff 111 vs baseline 110; broad handlers interfaces 98 vs 96; mypy 101 vs 101 (at ceiling — must not regress). Note the local count reads 118 because `ruff check` with no path argument sweeps untracked `.run-logs/*.py` (7 errors) — that hermeticity hole is part of this task.

- [ ] **Step 1: Make the ruff ratchet hermetic**

Add `".run-logs"` to `extend-exclude` in root `pyproject.toml` `[tool.ruff]` (next to the existing `graphify-out`/`vibe-trading` entries, with a one-line comment). Verify `.run-logs` is also in `.gitignore`; add if absent.

- [ ] **Step 2: Reproduce the true counts**

Run: `ruff check --output-format=concise` at repo root → record count (expect 111). Run all three ratchets and record: ruff FAIL 111>110, broad FAIL interfaces 98>96, mypy OK 101=101.

- [ ] **Step 3: Clear the auto-fixable lint debt on tracked files only**

Run: `ruff check --fix` scoped to tracked paths (`git ls-files '*.py' | xargs ruff check --fix` is wrong — it bypasses `extend-exclude`; instead run plain `ruff check --fix` at root now that `.run-logs` is excluded). This clears the I001/F401 classes (53 fixable). Re-run and record the new count; do not use `--unsafe-fixes`.

- [ ] **Step 4: Fix remaining errors by hand until count ≤ 110**

Remaining classes are E501 (line-too-long) and F841 (unused variable). Rewrap lines; delete or underscore-prefix genuinely unused locals. Stop when `ruff check` reports ≤110, then run `scripts/ruff_ratchet.py --set-baseline` to record the lower number and commit `.ruff_baseline` with the code fixes in the same commit.

- [ ] **Step 5: Narrow at least 2 broad handlers in `interfaces` (target: as many of `stream.py`'s 23 as fall out naturally)**

For each targeted `except Exception:` in `routes/stream.py`/`stream_connection.py`, replace with the specific exception the body actually handles (`ConnectionError`, `TimeoutError`, `asyncio.CancelledError` is `BaseException` — leave those), keeping log-and-continue behavior identical. Verify with `scripts/broad_handler_ratchet.py` (no `--check`) that `interfaces/src/tradex_interfaces` dropped by the number narrowed; then `--check` must pass at ≤96, and `--set-baseline` equivalent is editing `scripts/broad_handler_baseline.json` down to the new count.

- [ ] **Step 6: Fix the duplicate OpenAPI operation ID**

**Corrected during execution (Task 1, commit `6707af59`):** the collision was not artifacts-specific. `tradex_interfaces.export_schema.build_schema()` called `create_app()` — which already registers all five W4A routers (desk/options/research/market_overview/artifacts) — and then included the same five routers a second time via `_extra_routers()`, duplicating every operation ID. Explicit `operation_id=` cannot fix double inclusion. Fix applied in `export_schema.py`: skip extra routers whose (path, method) pairs are already in the app's OpenAPI document (schema-neutral). Verify: `build_schema()` under `-W error::UserWarning` produces zero duplicate-operation warnings and zero duplicate operationIds; `test_schema_snapshot_matches` passes.

- [ ] **Step 7: Verify all three ratchets + boundary tests**

Run: `scripts/ruff_ratchet.py`, `scripts/broad_handler_ratchet.py --check scripts/broad_handler_baseline.json`, `scripts/mypy_ratchet.py`, `pytest tests/test_complexity_gate.py tests/test_import_boundaries.py -q` → all PASS. Mypy must report ≤101.

- [ ] **Step 8: Commit**

`git add pyproject.toml .ruff_baseline scripts/broad_handler_baseline.json interfaces/src/tradex_interfaces/routes/stream.py interfaces/src/tradex_interfaces/routes/stream_connection.py interfaces/src/tradex_interfaces/routes/artifacts.py` (plus any files Steps 3–5 touched) → `fix(gates): restore ruff and broad-handler ratchets to green`.

---

### Task 2: Route `lake_query.py` through `QueryService` (Wave 1)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py` (remove all 6 `duckdb.connect()` sites: lines ~516 `_run_breadth`, ~789 `_run_intraday_screener`, ~1179 `_run_run_intraday_screener`, ~1413 `_run_backtest_intraday_screener`, ~1746/~1817 `_run_candles`), delete `import duckdb` (line 23) if no other use remains, fix stale `:224` docstring citing retired `scripts/duckdb_bridge.py`
- Test: `trading/tests/interface/test_lake_query_parity.py`, `test_lake_breadth_parity.py`, `test_lake_momentum_parity.py`, `test_lake_intraday_parity.py`, `test_lake_candles_parity.py` (all existing, must pass unmodified)
- Test (create): `tests/test_no_raw_duckdb_in_interfaces.py` — AST scan asserting no `duckdb.connect` call exists under `interfaces/src/tradex_interfaces/routes/lake_query.py`

**Interfaces:**
- Consumes: `duck_analytics.query.QueryService.execute(sql: str, params=None, *, limit=None, require_complete=False) -> QueryResult` with fields `columns, rows, row_count, total_row_count, truncated, elapsed_ms`; `AnalyticsConfig(base_path, symbols=tuple, months=tuple)`; local helper `_make_query_service(symbols, months) -> tuple[DuckDBCatalog, QueryService]` (`lake_query.py:429`).
- Produces: `_run_breadth`, `_run_intraday_screener`, `_run_run_intraday_screener`, `_run_backtest_intraday_screener`, `_run_candles`, `_run_momentum`, `_run_query` all executing via `QueryService` with scoped catalogs; zero raw connects in the module. Task 3's guard test extends to the remaining two files.

- [ ] **Step 1: Write the failing guard test**

Create `tests/test_no_raw_duckdb_in_interfaces.py` modeled on `tests/test_single_lake_writer.py` (AST walk, no text matching): assert no `Call` to attribute `connect` on name `duckdb` in `interfaces/src/tradex_interfaces/routes/lake_query.py`. Run → FAIL (6 sites).

- [ ] **Step 2: Migrate `_run_breadth` and `_run_momentum` first (smallest SQL)**

Replace each `con = duckdb.connect()` block: build scope from the existing `_recent_parquet_files(...)` result → symbols tuple + months tuple; `_, svc = _make_query_service(symbols=..., months=...)`; `result = svc.execute(sql, params, limit=50_000)`. Map `result.rows`/`result.columns` into the existing payload dict unchanged. Catch `FileNotFoundError` from `_make_query_service` and return the function's existing empty-scope payload. Run `test_lake_breadth_parity.py` + `test_lake_momentum_parity.py` → PASS (payloads byte-identical).

- [ ] **Step 3: Migrate the three screener runners**

Same pattern for `_run_intraday_screener`, `_run_run_intraday_screener`, `_run_backtest_intraday_screener`. Pass `limit=` equal to the request's result limit where one exists (screener `limit` field), else `50_000` (the service hard cap) — never the 1,000 default, which would truncate and silently change rankings. Preserve the `_cached_lake_call` wrapper behavior. Run the three intraday parity suites → PASS.

- [ ] **Step 4: Migrate `_run_candles` (both connect sites)**

Scope by the single normalized symbol + month window already computed in the function. `limit=` = the candles payload's own cap. Run `test_lake_candles_parity.py` → PASS.

- [ ] **Step 5: Remove now-dead code**

`import duckdb` removed; `_ohlcv_base_path()` glob strings replaced only where the scoped `AnalyticsConfig` now owns path construction. Fix the `:224` stale-bridge docstring to describe the guardrailed-service path. Guard test → PASS.

- [ ] **Step 6: Verify + commit**

Run: the six lake parity suites, guard test, `lint-imports` → all PASS, 0 broken. Commit: `refactor(lake): run lake_query SQL through guardrailed QueryService`.

---

### Task 3: Migrate `cli_lake.py` + `lake_simulator.py`; fix package declarations (Wave 1)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/cli_lake.py` (2 connect sites: ~171 aggregation, ~273 audit cross-check)
- Modify: `interfaces/src/tradex_interfaces/routes/lake_simulator.py` (~91)
- Modify: `interfaces/pyproject.toml` (add core dep `tradex-duckdb>=0.1.0,<0.2`; remove direct `duckdb` dep if Task 2+3 leave no direct import)
- Modify: `services/duckdb-analytics/pyproject.toml` (move `tradex-domain>=0.1.0,<0.2` from `[project.optional-dependencies] mcp` into core `dependencies` — `screener.py` imports `tradex_domain.paths` at top level)
- Modify: `strategy/pyproject.toml` (drop unused `tradex-market-data`), `replay/pyproject.toml` + `interfaces/pyproject.toml` (drop unused `tradex-reactive` if still unimported after both tasks)
- Test: extend `tests/test_no_raw_duckdb_in_interfaces.py` to cover `cli_lake.py` + `lake_simulator.py`; `trading/tests/interface/test_lake_simulate_route.py`, `test_datalake_root.py` (existing)

**Interfaces:**
- Consumes: Task 2's migrated pattern and guard test.
- Produces: zero `duckdb.connect` under all of `interfaces/src`; honest declarations — every workspace import declared in core deps, no declared-but-unimported workspace deps. `tests/test_dependency_coverage.py` must pass.

- [ ] **Step 1: Extend the guard test** to the two additional files → FAIL (3 sites).
- [ ] **Step 2: Migrate `lake_simulator.py`** via `_make_query_service`-equivalent scoped construction (module is under `routes/`, reuse `lake_query._make_query_service` import or inline the `AnalyticsConfig` construction — prefer import from `lake_query` to keep one construction site). Run `test_lake_simulate_route.py` → PASS.
- [ ] **Step 3: Migrate `cli_lake.py`** both sites the same way (CLI is sync; `QueryService.execute` is sync — no adapter needed). Lazy `import duckdb` statements deleted.
- [ ] **Step 4: Fix declarations.** interfaces: add `tradex-duckdb` core dep, remove `duckdb` direct dep only if a repo-wide grep shows no remaining `import duckdb` in `interfaces/src`. duckdb-analytics: move `tradex-domain` to core deps. strategy/replay/interfaces: remove the unused declarations listed above. Run `uv sync --frozen` (lockfile will change — commit `uv.lock`), `tests/test_dependency_coverage.py`, `tests/test_packaging_authority.py` → PASS.
- [ ] **Step 5: Verify + commit.** Guard test PASS; `lint-imports` 0 broken (note: new `interfaces → duck_analytics` core edge is already sanctioned by the existing contract). Commit: `refactor(lake): finish QueryService migration, honest workspace deps`.

---

### Task 4: Extract `tradex_agent` package (Wave 3)

**Files:**
- Create: `agent/pyproject.toml` (name `tradex-agent`, module `tradex_agent`, hatch wheel `src/tradex_agent`)
- Create (move): `agent/src/tradex_agent/{__init__,events,llm,llm_anthropic,llm_openai,loop,prompt,responses,ui}.py` from `interfaces/src/tradex_interfaces/agent/`
- Create (move): `agent/src/tradex_agent/{schemas,server,services,store,tools,reports}.py` — after the dependency inversions in Steps 2–3
- Modify: root `pyproject.toml` (`[tool.uv.workspace] members` += `"agent"`, `[tool.uv.sources]` += `tradex-agent = {workspace = true}`, import-linter `root_packages` += `tradex_agent` + new `agent layer` forbidden contract forbidding `tradex_interfaces`/`tradex_runtime`)
- Modify: `interfaces/pyproject.toml` (`tradex-agent` core dep; console script becomes `tradex-agent = "tradex_agent.server:main"`)
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (~623, ~653: import router from `tradex_agent` tools/services instead of `tradex_interfaces.agent`)
- Modify: `interfaces/src/tradex_interfaces/routes/agent.py` (imports of agent internals → `tradex_agent`)
- Test (move): `interfaces/tests/agent/` → `agent/tests/`; keep a thin `tradex_interfaces.agent` re-export shim for one release only if external importers exist (grep first)

**Interfaces:**
- Consumes: Tasks 2–3 (agent tools' lake access now goes through `QueryService`-backed functions with stable signatures).
- Produces: `tradex_agent.services.LakeTools` protocol with methods `query_sql(sql: str, symbols: tuple[str,...], start: Any, end: Any) -> dict`, `breadth(...)`, `momentum(...)`, `candles(...)` mirroring today's `lake_query._run_*` payload dicts; `tradex_agent.schemas.BacktestConfigView` (agent-local pydantic model mirroring `contracts.BacktestConfig` fields); `tradex_agent.server:main` MCP entrypoint unchanged for operators.

- [ ] **Step 1: Move leaf modules and rewrite intra-package imports.** `events, llm, llm_anthropic, llm_openai, prompt, responses, ui` have no `tradex_interfaces` imports outside the moved set. `git mv`, replace `tradex_interfaces.agent.` → `tradex_agent.` inside them, add workspace member wiring, `uv sync`, `lint-imports` (add the new contract forbidding `tradex_interfaces` for `tradex_agent` — it will fail until Steps 2–3 land; land this step only together with them, in one commit series).
- [ ] **Step 2: Invert the lake dependency.** In `tradex_agent/services.py` define `LakeTools` protocol (signatures above, copied from current `routes/lake_query.py` `_run_query/_run_breadth/_run_momentum/_run_candles` argument lists). In `tradex_interfaces/agent_bridge.py` (new) implement it by delegating to those functions. `tradex_agent/tools.py` calls `services.require(LakeTools)` instead of `from tradex_interfaces.routes import lake_query`. `fastapi_app.create_app` registers the bridge implementation on `app.state` next to the existing agent store wiring (~576 comment site).
- [ ] **Step 3: Break the `contracts` dependency.** `tradex_agent/schemas.py` drops `from tradex_interfaces.contracts import BacktestConfig`; define `BacktestConfigView` locally with identical field names/defaults. Add a parity test in `agent/tests/test_schemas.py` asserting `set(BacktestConfigView.model_fields) == set(BacktestConfig.model_fields)` (importing `contracts` in the *test* is fine — tests aren't linted for layering the same way; if `test_import_boundaries` flags it, guard with importorskip). `agent_bridge` converts `BacktestConfig` → `BacktestConfigView` at the boundary.
- [ ] **Step 4: Move `loop, server, store, tools, reports, schemas`** with import rewrites; delete `interfaces/src/tradex_interfaces/agent/`; move `interfaces/tests/agent/` → `agent/tests/` (`git mv` preserves history). Update `interfaces/pyproject.toml` script entry to `tradex_agent.server:main`; keep a one-line shim module `tradex_interfaces/agent/__init__.py` re-exporting `tradex_agent` ONLY if `git grep "tradex_interfaces.agent"` shows importers outside the moved tree.
- [ ] **Step 5: Verify.** `uv sync --frozen`; `lint-imports` (new agent contract KEPT, 15 contracts); `pytest agent/tests interfaces/tests trading/tests/interface -q`; manual: `tradex-agent --help` starts (MCP stdio server imports without `openai`/`anthropic` installed extras — the `[agent]` optional deps move to the new package's pyproject). Commit: `refactor(agent): extract tradex_agent workspace package`.

---

### Task 5: Drain the parity ledger — `docs/DIVERGENCE.md` (Wave 2, runs before Task 4 if staffing allows; independent of Tasks 2–3)

**Files:**
- Modify: `docs/DIVERGENCE.md` (owner per row; row deleted when its test pins the contract, per the file's own rule)
- Modify: `trading/tests/parity/test_mode_clock_and_timestamps.py` (existing xfail harness at lines ~186, ~293, ~343, ~377)
- Modify (per row, below): `runtime/src/tradex_runtime/startup.py` (`analytics=None` boot wiring, sizer equity), `execution/src/tradex_execution/engine.py` + `fill_sources.py` (cash gating, pending expiry, fee activation), `application/src/tradex_application/desk/sizing.py` (float `round_trip_fees` → `Decimal` via `FeeCalculator`), `runtime/src/tradex_runtime/bar_aggregator.py`/`session_close.py` (`mark_filled()` production caller), `replay/src/tradex_replay/synthetic_ticks.py` + `runtime/replay_controller.py` (negative invariant)

**Interfaces:**
- Consumes: `build_pipeline` shared construction (already the single path); `FeeCalculator.calculate_capped` in `execution/fees.py` as the one fee model.
- Produces: each divergence row either (a) fixed and row removed, or (b) pinned by a strict-xfail test naming the owner and expiry. No row keeps owner `TBD (user)` after this task.

**Prerequisite decision (ask user before starting):** name the per-row owner to replace `TBD (user)`. If no name is forthcoming, record owner as the project maintainer and set expiry to the next quarterly review — do not leave blanks.

- [ ] **Step 1 — Clock/timestamp group (3 rows).** Rows: wall-clock leaks (`PaperBroker._default_clock`, `PaperBookFillSource clock=None`, `TradingSession.paper()`), timezone mixing (live tz-aware IST vs backtest UTC/naive), fill timestamps (`FillModel.fill_timestamp` fallback `now()`, `LiveFillBridge` stamps `datetime.now(UTC)`). Fix: thread the pipeline's `CallableClock` into all three sites; make missing reference timestamp/clock raise (contract already asserted at `test_mode_clock_and_timestamps.py:79-161` — extend to the boot paths those tests miss). Flip the strict xfails at ~186/~377 to passing; delete resolved rows from `DIVERGENCE.md`. Verify: `pytest trading/tests/parity/test_mode_clock_and_timestamps.py -q`.
- [ ] **Step 2 — Cash/pending/cost group (3 rows + sizer).** Rows: cash gating asymmetry, pending expiry (backtest `0` vs paper/live `3`), costs (`fees_enabled` vs caller-passed `FeeCalculator`), sizer equity source. Fix: make `ExecutionConfig` carry `pending_max_age_bars`, `fees_enabled`, and cash-gating mode explicitly per mode with one defaulting function in `application/pipeline.py` used by both `runtime.boot` and `BacktestEngine`; convert `desk/sizing.round_trip_fees(...) -> float` to `-> Decimal` delegating to `FeeCalculator`, updating callers (`sizing.py:58,110,118` and `candidate.py` usage) — add a parity assert vs `execution/fees.py` in `trading/tests/parity/test_execution_cost_parity.py`. Verify: parity suite + `pytest trading/tests/parity -q`.
- [ ] **Step 3 — Indicator fork (1 row).** Wire analytics into paper/live boot: `startup.py` passes a real `tradex_analytics` registry instead of `analytics=None` (strategies' hand-rolled `_closes` fallback in `strategy/` becomes dead — delete it). Flip xfail `test_live_mode_analytics_wiring_matches_paper` (~293) and `test_paper_and_backtest_sma_signals_match_on_identical_bars` (~262) to passing. **Expect golden movement**: recapture affected goldens via `scripts/regenerate-goldens.sh`, commit the golden diff separately with a message naming the values that moved.
- [ ] **Step 4 — Traded-bar freeze (1 row).** Give `SessionBarAggregator.mark_filled()` its production caller: engine fill application path in `runtime/...` (fill bridge) marks the bar filled so late revisions arrive only as `BarRevised`. Flip xfail `test_filled_bar_is_frozen_in_runtime_wiring` (~199) to passing.
- [ ] **Step 5 — Replay negative invariant (1 row).** Add contract test: driving `ReplayController` with a full tape produces zero `ExecutionEngine.submit` calls (spy on the engine) and zero orders in cache. Row removed when pinned.
- [ ] **Step 6 — Session-state row.** Paper's 09:15–15:30 IST fill gate vs backtest's ungated historical fills: pin as contract — backtest fills are exempt *by construction* because bars are historical; encode as an explicit `FillGate` protocol with `SessionWindowGate` (paper/live) and `AlwaysOpenGate` (replay/backtest) injected via `build_pipeline`, replacing the implicit branch. Test each gate directly.
- [ ] **Step 7: Ledger sweep.** Every row owner'd; fixed rows deleted; remaining rows have strict-xfail tests. `docs/DIVERGENCE.md` header counts updated. Commit per step-group (5 commits).

---

### Task 6: Decompose the four god functions (Wave 4, after Tasks 2–4 shrink `interfaces`)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py` (`ws_stream`, 1,216 lines, :226)
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py` (`create_chart_router`, 983 lines, :448)
- Modify: `runtime/src/tradex_runtime/startup.py` (`_boot_tail` 753 lines :970, `boot` 338 lines :454)
- Modify: `execution/src/tradex_execution/engine.py` (`_run_pipeline_body` 518 lines :913)
- Modify: `tests/test_complexity_gate.py` + root `pyproject.toml` ceilings (lower only, with `docs/specs/` note)
- Test: `trading/tests/runtime/` (80 files), `trading/tests/execution/` (111 files), `trading/tests/interface/` (64 files) — all must pass unmodified throughout

**Interfaces:**
- Consumes: Tasks 2–4 (smaller `interfaces` surface to split).
- Produces: `ws_stream(app, ws, session, registry, outbound_max, normalize_depth) -> None` signature unchanged, body delegating to a new `_WsClientSession` class in `routes/stream_connection.py` (already exists — extend it) with methods `handle_subscribe`, `handle_unsubscribe`, `handle_replay`, `pump_outbound`; `create_chart_router(session, workspace_db_path=":memory:") -> APIRouter` signature unchanged, nested handlers extracted to module-level functions in `routes/chart.py` taking explicit `(store, session)` params; `boot(...)` signature unchanged (`startup.py:454`), `_boot_tail` split into `_wire_pipeline`, `_register_day_tasks`, `_start_feed_supervision` helpers in the same module; `_run_pipeline_body` split into `_validate_and_reserve`, `_submit_to_fill_source`, `_apply_outcome` methods on `ExecutionEngine`.

- [ ] **Step 1: Extract `_WsClientSession`.** Move per-connection state (`_track_drop` counter, subscription bookkeeping, replay state) out of `ws_stream` into `stream_connection.py`. `ws_stream` becomes: guard `session is None` → construct session object → `await client.run()`. No message-type or close-code changes. Verify: `pytest trading/tests/interface -q -k stream` + full interface suite.
- [ ] **Step 2: Extract chart handlers.** Lift nested functions (`_list_symbols_sync` et al.) to module level with explicit params; `create_chart_router` keeps only router construction + route registration. Verify: chart parity + interface suites pass unmodified.
- [ ] **Step 3: Split `_boot_tail`.** Extract the pipeline-wiring block into `_wire_pipeline(...)` returning the bundle `boot` already destructures (~1142: engine/mark_to_market/strategy_engine/scanner_engine); day-task registration into `_register_day_tasks(session, handles)`. Public `boot()` signature and fail-closed errors (`MissingRiskLimitError`, live-strategy consent) unchanged. Verify: `pytest runtime/tests trading/tests/runtime -q`.
- [ ] **Step 4: Split `_run_pipeline_body`.** Three sequential phases as named methods; keep the `try`/rollback structure (`_release_reservation`, `_reject_intake`) in the caller so failure semantics don't move. Verify: `pytest trading/tests/execution trading/tests/parity -q`.
- [ ] **Step 5: Lower ceilings to measured worsts.** Add `docs/specs/2026-12-14-complexity-ceilings.md` recording new worsts; set `EXPECTED_THRESHOLDS` and `pyproject.toml` values to (new worst complexity, branches, statements) each, never above current code. Run `tests/test_complexity_gate.py` → PASS. Commit each step separately.

---

### Task 7: Consolidate test ownership (Wave 5, last — churn-heavy)

**Files:**
- Move (`git mv`): `trading/tests/runtime/` → `runtime/tests/`, `trading/tests/execution/` → `execution/tests/`, `trading/tests/strategy/` → `strategy/tests/`, `trading/tests/analytics/` → `analytics/tests/`, `trading/tests/application/` → `application/tests/`, `trading/tests/replay/` → `replay/tests/`, `trading/tests/reactive/` → `reactive/tests/`, `trading/tests/sdk/` → `runtime/tests/`
- Keep in place: `trading/tests/parity/`, `trading/tests/integration/`, `trading/tests/contracts/`, `trading/tests/datalake/`, `trading/tests/interface/` (cross-package by definition) — rename intent in `trading/tests/README.md` (create): "integration & parity suite; per-package suites live with their packages"
- Modify: root `pyproject.toml` `testpaths` (dedupe; keep `trading/tests` for the retained dirs)
- Modify: any `conftest.py`/`sys.path` assumptions in moved files (grep for `trading/tests` path references, fixture loaders using relative `fixtures/` paths — `trading/tests/fixtures/` stays shared, reference by absolute path from repo root)

**Interfaces:**
- Consumes: all prior tasks (moving tests mid-refactor churns reviews).
- Produces: `pytest runtime/tests -q` runs the full runtime suite; collection count before/after identical (prove it).

- [ ] **Step 1: Record baseline.** `pytest --collect-only -q` counts per directory; save to the commit message.
- [ ] **Step 2: Move one suite at a time** (`runtime` first — smallest reader pain), run that package's suite + root collection after each move. Fix path references in the same commit.
- [ ] **Step 3: Update `testpaths`** and create `trading/tests/README.md` stating what remains and why.
- [ ] **Step 4: Verify.** Root `--collect-only` count == baseline; `pytest -q -m "not live"` (or the Task 1 ratchets + affected suites if full run is too long — say which in the commit). Commit per suite.

---

### Task 8: Documentation & stale-reference hygiene (sprinkled; final sweep)

**Files:**
- Modify: `pyproject.toml:79` ruff `extend-exclude` comment (`vibe-trading` is the tracked operator UI since Increment 1, not a reference clone — correct the comment; keep exclusion only if ruff would otherwise lint generated TS-adjacent trees, with the real reason stated)
- Modify: `docs/ARCHITECTURE.md` header — add "Snapshot 2026-09-29; for current tree run `git ls-files`" prominence (the disclaimer exists at §2; surface it at the top) — or regenerate §2 from `git ls-files` if time allows
- Modify: `CLAUDE.md` only if a referenced path changed in Tasks 4/7 (grep for `tradex_interfaces.agent`, `trading/tests/runtime` etc.)
- Modify: `docs/DIVERGENCE.md` (done in Task 5)

- [ ] **Step 1:** `git grep -n "duckdb_bridge\|third-party reference clone\|tradex_interfaces.agent\|trading/tests/runtime" -- '*.py' '*.md' '*.toml'` → fix every hit in shipped code/docs (the `lake_query.py:224` hit is fixed in Task 2).
- [ ] **Step 2:** Verify no doc references a deleted path: `scripts/predeploy_gate.sh`'s import-every-package step includes `tradex_agent` after Task 4 (update the inline package list in the script and in `.github/workflows/quality-gate.yml` clean-install job).
- [ ] **Step 3: Final gate.** `bash scripts/predeploy_gate.sh` end-to-end (includes Docker build) → PASS. Commit: `docs: sweep stale references after remediation`.

---

## Execution order & wave gates

| Wave | Tasks | Gate to exit the wave |
|---|---|---|
| 0 | 1 | All 3 ratchets green on pristine checkout |
| 1 | 2, 3 | Zero raw `duckdb.connect` in `interfaces/src`; lake parity suites pass unmodified |
| 2 | 5 | `DIVERGENCE.md` has no `TBD (user)` owner; parity suite green |
| 3 | 4 | 15 import-linter contracts KEPT; agent suites pass from `agent/tests` |
| 4 | 6 | Ceilings lowered in `test_complexity_gate.py` + `pyproject.toml` together |
| 5 | 7, 8 | Collection count unchanged; `predeploy_gate.sh` green end-to-end |

Waves 1 and 2 are independent of each other and may run in parallel (separate branches); Wave 3 depends on 1; Wave 4 depends on 1+3; Wave 5 depends on all. Task 1's uncommitted `parquet_storage.py` performance edit and `vibe-trading/vite.config.ts` proxy edit already in the working tree should be reviewed and committed (or discarded) before Wave 0 starts — they are not part of any task above.

## Self-review notes

- **Spec coverage:** every re-review finding maps to a task — F1 gates → Task 1; F2 parity → Task 5; F3 interfaces size/raw-DuckDB → Tasks 2, 3, 4, 6; F4 god functions → Task 6; F5 test split → Task 7; F6 runtime mixing → partially Task 6 Step 3 (`_boot_tail` split; feed-supervision extraction deliberately deferred as separate follow-up since `startup.py` is the composition root); F7 metadata drift → Task 3 Step 4; F8 stale refs → Tasks 2, 8; F9 single-process ops → accepted constraint, documented in Global Constraints, no task.
- **Fee duplication** (found this pass, `desk/sizing.py` float fees) is folded into Task 5 Step 2 rather than a separate task.
- **Duplicate OpenAPI operation ID** is folded into Task 1 (it surfaces during gate verification).
- No task changes a public signature except additive ones (`LakeTools` protocol, `BacktestConfigView`); all existing signatures called out as unchanged.
