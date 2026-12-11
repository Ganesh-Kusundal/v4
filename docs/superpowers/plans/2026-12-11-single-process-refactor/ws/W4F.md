# W4F — Deletions (wave 4c)

Consolidated from: master plan §2, §4, §5 (W4F); `corrections.md` Part 1 (row "W4F auth removal", INT row, D2) and Part 2 (shim rule, R6, D9, D10); `review.md` A–D; `verify/routes-node.md`, `verify/node-backend.md`, `verify/data-gateway.md`, `verify/interfaces.md`, `verify/domain-support.md`, `verify/tests.md`; `file-manifest.csv`. Later source wins. `BE/` = `vibe-trading/backend/`, `G/` = `gateway/src/tradex_gateway/`, `I/` = `interfaces/src/tradex_interfaces/`.

## 1. Goal and wave

Delete the Node backend, the gateway service shell (with the gateway's own auth) and the `/v1/*` compatibility router, and make the core serve the built UI with an SPA fallback. After this wave one Python process is the whole product.

**Core auth is not deleted (D10).** `I/auth/**` and `httputil/**` stay untouched. No auth dependency is stripped from any core route. The loopback assert in every mode is INT's wave-0 task and must still hold.

- **Wave:** 4c, alone. **Depends on:** W4E (the UI reads nothing from Node), and the 4a ports it proved (W4B, W4C, W4D, W4A), W3B (gateway services moved out of the shell).
- **Merges after** 4b. **Merges before** wave 5 (W5B, W5A, W5D).
- **Live trading (R6):** Node desk paper-only until the 4c gate passes; after it the desk is Python and live is allowed.

## 2. Files

278 manifest rows name W4F: 134 delete, 101 modify, 43 move.

| Directory | Rows | Owners |
|---|---|---|
| `BE/` | 110 delete (`app.ts`, 8 routes, 29 services, 1 util, 71 tests) | W1C (wave 1) then W4F |
| `vibe-trading/` top level | 1 delete, 13 modify | W4F |
| `G/` | 20 delete | W4F; `app.py` is W3B (3a) then W4F |
| `gateway/` root | 2 delete | W4F |
| `gateway/tests/` | 1 delete, 43 move | `test_auth.py` W4F; the 43 are W3B (3a) then W4F |
| `I/` | 2 modify | `fastapi_app.py` INT, W3D, W4F; `routes/stream.py` W3D, W4F |
| `observability/tests/` | 1 modify | `test_deploy_artifacts.py` W4F then W5A |
| `trading/tests/interface/` | 85 modify | W1E, W4A, then W4F |

**Delete, listed:**
- `vibe-trading/server.ts`.
- `BE/app.ts`; `BE/utils/http.ts`.
- `BE/routes/`: `alphaRoutes.ts`, `backtestRoutes.ts`, `intradayRoutes.ts`, `marketRoutes.ts`, `optionsRoutes.ts`, `portfolioRoutes.ts`, `sessionRoutes.ts`, `workspaceRoutes.ts`.
- `BE/services/`: `alphaZoo`, `backtestData`, `config`, `coreClient`, `duckdbService`, `entityPersistence`, `gateway`, `geminiAgent`, `geminiModels`, `intradayAnalytics`, `intradayEdge`, `intradayFees`, `intradayIndicators`, `marketData`, `marketNews`, `openrouter`, `optionsMath`, `orderProposals`, `paperPersistence`, `pixelPersistence`, `portfolio`, `portfolioPersistence`, `researchPersistence`, `settingsPersistence`, `state`, `toolRegistry`, `uploadStore`, `version`, `wsTickRelay` (all `.ts`).
- `BE/__tests__/*.test.ts` (71): agent.orchestrator, agentConfirm, agentHardening, alphaHonesty, autoOpenUiBlock, backtestData.honesty, backtestProvenance, backtestRoutes.core, backtestRoutes.preview, backtestSeeding, bffAuth, captureParityFixtures, channels.honesty, connections.honesty, coreClient.workspace, coreRejectedReceipt, customProviders, dataSources.honesty, demoSeeding, duckdbService, entityPersistence, gateway.batch, gateway.symbols, gateway, geminiModels, intradayAnalytics, intradayEdge.liquidity.book, intradayEdge.measuredGates, intradayEdge.upgrade, intradayFees, intradayFeesSingleSource, intradayIndicators, intradayJournalAnalytics, intradayOrders, intradayRestrictions, intradayWorkspace, intradayWorkspaceCore, lakeQuery.core, liveRuntime.honesty, marketCandles.route, marketData.beta, marketData.changepct.gateway, marketData.depth.gateway, marketData.fundamentals.gateway, marketData.heatmap.gateway, marketData.intradaybars, marketData.newsFreshness, marketData.quotes.gateway, marketData.screener, marketData.screenerBeta, marketData.series.gateway, marketNews.gateway, marketProvenance, openrouter.tools, optionsMath.gateway, orderConfirm, paperPersistence, pixelPersistence, portfolio, portfolioPersistence, portfolioRoutes, researchStatePersistence, researchSurfaceHonesty, sectorPanel, sessionPersistence, sessionSse, settingsPersistence, shannonRoutes, swarmPersistence, uncertainSubmission, workspace.health, wsTickRelay.
- `G/`: `__init__.py`, `__main__.py`, `app.py`, `auth.py`, `cli.py`, `models.py`; `G/routes/`: `__init__.py`, `chains.py`, `deps.py`, `depth.py`, `expired.py`, `fundamentals.py`, `health.py`, `history.py`, `instruments.py`, `metrics.py`, `news.py`, `portfolio.py`, `quotes.py`, `stream.py`.
- `gateway/README.md`, `gateway/pyproject.toml`, `gateway/tests/test_auth.py`.

**Move (W3B does the move in 3a to `market_data/tests/feed/`; W4F is last owner):** `conftest.py`, `gateway_support.py`, `load_harness.py`, and `test_` files `api`, `breaker_dwell`, `brokers`, `cache`, `chain_greeks_failover`, `config`, `connection_budget`, `connector_workers`, `directory`, `freshness_semantics`, `freshness_tracker`, `fundamentals_config_errors`, `fundamentals_route`, `fundamentals_service`, `g1_feed_fixes`, `generation_fencing`, `health`, `history`, `live`, `live_actor`, `live_backlog_inc3`, `live_failover`, `live_fsm`, `live_soak`, `live_stability`, `load_chaos`, `market`, `news`, `portfolio`, `readiness`, `real_server`, `router`, `snapshots`, `stream_connection_cap`, `stream_greeks_bars`, `stream_timeout`, `stream_writer_inc3`, `teardown_keeps_other_holds`, `timing_coherence`, `yahoo`.

**Modify, top level `vibe-trading/`:** `.env.example`, `.gitignore`, `LICENSE`, `README.md`, `index.html`, `metadata.json`, `package-lock.json`, `package.json`, `postcss.config.js`, `tailwind.config.ts`, `tsconfig.json`, `vite.config.ts`, `vitest.config.ts`.

New directories: none.

Not W4F's: `I/auth/**` (8, untouched), `httputil/**` (4, untouched), `deploy/Dockerfile`, `deploy/Dockerfile.vibe`, `scripts/predeploy_gate.sh`, `scripts/coverage_floors.py`, `scripts/dev_stack.sh`, `pyproject.toml`, `.github/**`, root `tests/**` (all INT), `scripts/mypy_ratchet.py` (W5B), `deploy/compose.yml` (untouched), `interfaces/pyproject.toml` (W1E, W4A).

## 3. Consumes / Produces

**Consumes**
- W4E: a UI whose every call is on the generated client and the core stream.
- W4B, W4C, W4D, W4A, W3B T10, W3A T8: the Python home of every ported route (table in section 4).
- W3B: `_wire` (`G/app.py:239`) and `_Metrics` (`:51`) re-homed; the `/v1/*` compatibility router mounted in the core since 3a.
- W0 and INT: parity fixtures committed, so `BE/__tests__/captureParityFixtures.test.ts` can go.
- INT: `test_loopback_assert_in_every_mode`.

**Produces**
- The core serves `dist/` (built assets at `dist/frontend/assets`) and returns `index.html` for client routes.
- `npm run dev` is `vite` with a proxy to the core, including the stream socket.
- No `vibe-trading/backend/`, no `server.ts`, no `tradex_gateway` package, no `/v1/*` router.
- A list for INT of every wiring file that still names the deleted packages.

## 4. Tasks

1. **The core serves the built UI with SPA fallback.** Static mount for `dist/` and a fallback to `index.html` for the client routes (`/runs/:id`, `/options`, `/correlation`, `/settings`, `/alpha-zoo` and the rest of `frontend/router.tsx`). `server.ts:50-53` does this today; the core has no static mount. API and stream paths must win over the fallback. Files: `I/fastapi_app.py`. Test: none named in the sources; proof is the built UI loading from the core alone and a deep link returning `index.html`. [plan W4F T1; node-backend gap 9; `verify/routes-node.md` "Non-route mounts"]
2. **Dev loop and top-level files.** `vite.config.ts`: add `server.proxy` to the core with `ws: true` for the stream; fix the comment that names `server.ts`; keep the `closeBundle` copy. `package.json`: `dev` becomes `vite`, remove `start` and `test:backend`, remove `express`, `multer`, `@types/multer`, `dotenv`, `ws`, `@google/genai`, `@types/express`, `@types/ws`, `tsx`; keep `zod` if the UI still uses it. `tsconfig.json`: drop `backend` and `server.ts` from `include`, add `shared`. `metadata.json`: drop the server-side Gemini capability. `.gitignore`: drop `.data/`, `.uploads/`. Regenerate `package-lock.json`. Check `.env.example` and `README.md` by hand. Test: `frontend/__tests__/viteProxy.test.ts` (W4E's file) and the frontend test and lint scripts still run. [`verify/node-backend.md` "Top-level files"; gap 9]
3. **Delete the Node backend.** All 110 `BE/` files and `server.ts`, only when every router's precondition in the table below is met. Remove the untracked `BE/.data/` by hand. Test: none named; proof is the 4c gate. [plan W4F T2]
4. **Delete the gateway shell and its auth.** The 20 `G/` files, `gateway/README.md`, `gateway/pyproject.toml`, `gateway/tests/test_auth.py`. `G/app.py` goes only after `_wire` and `_Metrics` are re-homed; keep the separate history executor rule from `G/routes/deps.py:32` wherever W3B put it. Test: none named; proof is no import of `tradex_gateway` in any `src/` tree. [plan W4F T2; `verify/data-gateway.md`]
5. **Delete the `/v1/*` compatibility router.** Its only caller was the Node backend. Test: none named; add the paths to the removed-surfaces list (task 9). [R6] See open question 1 for the file's owner.
6. **Gateway tests of the shell.** Of the 43 moved files, those that test the HTTP shell cannot survive it: `test_api`, `test_chain_greeks_failover`, `test_fundamentals_route`, `test_readiness`, `test_real_server`, `test_stream_connection_cap`, `test_stream_greeks_bars`, `test_stream_timeout`, `test_stream_writer_inc3`, `load_harness.py`, and parts of `test_portfolio`, `test_yahoo`, `test_history`, `test_config`. Delete each one that still imports `tradex_gateway.app`, `.auth` or `.routes` and was not rewritten against core routes by W3B. Test: collection of `market_data/tests/feed` has no import error. [`verify/data-gateway.md` "Exceptions / Tests"; D9]
7. **Interface tests that name deleted code.** Delete `trading/tests/interface/capture_correlation_goldens.ts`, `capture_portfolio_goldens.ts`, `capture_simulate_goldens.ts` (each imports `vibe-trading/backend/services/`). Remove the `tradex_gateway.models` import at `trading/tests/interface/test_t13_bounds.py:204`. The 16 auth tests stay (D10). Test: `trading/tests/interface` collects and passes. [`verify/interfaces.md` E1; `verify/tests.md` "Tests of deleted modules"; D9; D10]
8. **Deploy-artifact test.** `observability/tests/test_deploy_artifacts.py` asserts the gateway service exists (`:1718-1755`) and imports `tradex_gateway.cli` (`:1816`, `:1851`). Edit only those assertions, in step with INT's deploy edits. Keep the `httputil` assertions. Test: `test_deploy_artifacts`. [corr INT row; D2; manifest W4F then W5A; `verify/domain-support.md` E20]
9. **List for INT, applied at the 4c merge.** `pyproject.toml` (gateway path and test paths, import contracts, tool config), `uv.lock`, `.github/workflows/quality-gate.yml` (`:84-95` coverage flag for `tradex_gateway`, `:116-128` Node backend jobs), `.github/workflows/parity.yml`, `tests/test_removed_surfaces.py` (add Node backend, `server.ts`, gateway package, `/v1/*`), `tests/test_import_boundaries.py`, `tests/test_coverage_floors.py`, `tests/test_guardrails.py`, `deploy/Dockerfile:61-62` (stop copying `gateway/`, keep `httputil/`), `scripts/predeploy_gate.sh:39-40` (the gateway entry only), `scripts/coverage_floors.py:151-155`, `scripts/dev_stack.sh`. Test: `tests/test_removed_surfaces.py` and `lint-imports`. [plan W4F T2, T3; corr INT row; D2]
10. **Cut-over checks.** No order proposal pending in `BE/.data/order-proposals.json`; the Node desk is paper-only so nothing live is in flight; the intraday journal decision (open question 3) is recorded; the 4a fixtures are committed. Test: none; these are checklist items for the 4c tag. [`verify/node-backend.md` "Node-side state", "Exceptions"; R6]

### What must exist before each Node router is deleted

Route numbers are from `verify/routes-node.md`; the per-route fate and the UI change are in `ws/W4E.md` section 4. Totals: dropped 62, core route already exists 16, ported 46, Node auth 1.

| Router (routes) | Dropped | UI on an existing core route | Ported: needed before deletion |
|---|---|---|---|
| `workspaceRoutes.ts` (27) | 2, 4–5, 12–15, 20–26 | 1, 27 | 3 → `desk.confirm` (W4B T3, W4A T7); 6–11 → research artifacts (W4A T8); 16–19 → agent settings (W4D task 4) |
| `marketRoutes.ts` (14) | 33, 40–41 | 29, 30, 32, 35, 37–39 | 28 → overview (W4A T8); 31 → heatmap (W4B T4); 34 → news (W3B T10, W4A T8); 36 → resolve (W3B T10) |
| `backtestRoutes.ts` (9) | 46–50 | 42 | 43–45 → experiment store and results by run (W3A T8, W4A T5) |
| `intradayRoutes.ts` (16) | 51, 52, 57, 58 | 59 | 53–56, 60–66 → desk (W4B T1–T5, routes W4A T7) |
| `sessionRoutes.ts` (24) | 68–69, 79–90 | — | 70–78 → agent sessions (W4D task 5); 67 is the Node ticket route and goes with the file |
| `optionsRoutes.ts` (9) | — | 95, 96 | 91–94 → options (W4C, W4A T7); 97–99 → expired contracts (W3B T10) |
| `alphaRoutes.ts` (3) | 100–102 | — | — |
| `portfolioRoutes.ts` (23) | 105, 107–112, 114–125 | 103, 104, 106 | 113 → CSV export (W4A T8) |
| `wsTickRelay.ts` (WS) | — | core stream (W3D, W4E task 1) | — |
| `app.ts`, `server.ts` mounts | body parser, Node auth middleware, error handler, 7 hydrate calls | — | static and SPA fallback (task 1); dev proxy (task 2) |

A router whose "needed" cell is not met at 4c is not deleted; report it.

## 5. Shims and hand-off notes

- W4F leaves no shim. INT deletes every remaining re-export at the 4c merge at the latest (shim rule): `fastapi_app.py:362,376`, `routes/stream.py:115,904,1102`, `interfaces/_helpers.py:59-77`, and the `BacktestEngine(` callers at `routes/chart.py:269`, `agent/tools.py:130`. W4F reports any that still have a user.
- Files of other owners that break at 4c and that W4F reports, not edits:
  - `scripts/mypy_ratchet.py:36` names `gateway/src/tradex_gateway` (W5B, wave 5). Line `:38` (`httputil`) stays valid under D10.
  - `tests/test_import_boundaries.py`, `tests/test_coverage_floors.py:46-77`, `tests/test_guardrails.py:507-513`, `tests/test_no_foreign_private_writes.py` (INT) name `tradex_gateway`.
  - `scripts/bootstrap_vibe_trading.sh:20`, `deploy/compose.yml:145-154` (untouched rows) describe the Node service.
  - `tests/regression/test_http_auth_data_routes.py` (INT) stays as is: core auth stays.
- `benchmarks/` and golden generator scripts are untouched rows; report any that import the gateway.
- Hand to W5A: `test_deploy_artifacts.py` after task 8. Hand to W5D: the list of deleted surfaces for the docs.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review B data-gateway: `/v1/brokers`, per-capability health, the history executor and `_Metrics` have no home | W3B T10 (3a); task 4 checks they are re-homed before `app.py` goes |
| Review B data-gateway: about 12 gateway tests exercise the shell but the manifest moves them | task 6 |
| Review B data-gateway: `scripts/mypy_ratchet.py:36,38` names moved packages, owned by W5B | INT at merge, then W5B task 4; reported in section 5 |
| Review B interfaces E1: 16 auth-only tests, manifest action wrong | dropped: D10 keeps core auth, so the tests stay |
| Review B interfaces: `audit_identity` (`orders.py:369`) must be rewritten, not unwired | dropped: D10, no auth removal |
| Review B domain-support E19: delete `tests/regression/test_http_auth_data_routes.py` | dropped: D10 |
| Review B domain-support E25/E26/E28: generator scripts, `bootstrap_vibe_trading.sh`, `benchmarks/bench_order_path.py` have no owner | OPEN (question 4) |
| Review B node gap 9: no dev proxy, no static mount, no SPA fallback | tasks 1 and 2 |
| Review B node: cut-over with no pending proposals | task 10 |
| Review B node: intraday journal entries need an import or a drop | OPEN (question 3) |
| Review B node: 71 backend tests are the only executable spec; no Python counterparts named | W4B/W4C/W4D ports against fixtures; W4F deletes only after the 4a gate (task 3). Which tests get a Python counterpart is not decided in the sources: OPEN (question 7) |
| Review C2: dead manifest rule for `test_deploy_artifacts.py` | fixed in the manifest (W4F then W5A); task 8 |
| Review C3: W0 T4 loopback assert in files W0 did not own | INT wave-0 task; a precondition here |
| Review C11: "nothing under `deploy/` changes" vs D2 | INT at merge (task 9 list); `compose.yml` is open question 2 |
| Review D2: the Node desk loses its data source from 3a to 4c | fixed by R6 (compatibility router, paper-only); task 5 removes the router |
| Review D7: auth stripped before the loopback assert is guaranteed | dropped: D10; assert still required at the gate |
| Review F: auth deletion costs effort for nothing | dropped per D10 |
| `verify/node-backend.md`: `BE/services/marketData.ts`, `marketNews.ts` items 14–18, 20 had no home | decided by D1: overview, heatmap, news ported; sentiment and macro-volatility dropped (table above) |
| `verify/node-backend.md`: fixtures must be captured before W4F | INT end of wave 1 (C11); checked in task 10 |
| `verify/node-backend.md`: `pyproject.toml:81` calls `vibe-trading` a third-party clone | INT at merge |
| `verify/interfaces.md`: `interfaces/pyproject.toml:13` declares `tradex-http` | dropped: `httputil` stays (D10) |
| `verify/interfaces.md` C12: W4F needs six route files, `stream.py`, `models.py` and 16 tests | dropped: D10 removes that work |
| `verify/tests.md`: `test_t13_bounds.py:204` imports `tradex_gateway.models` | task 7 |
| `verify/tests.md`: `pyproject.toml:34-52` paths and CI coverage flags | task 9 (INT), gateway only; `httputil` entries stay |

## 7. Out of scope / moved elsewhere

- Deleting `I/auth/**`, the 16 auth tests and `httputil/**`: dropped by D10. Part 1's "W4A strips auth dependencies, W4F deletes the package" is overridden.
- Moving the gateway's feed, history and router code: W3B (3a).
- Core routes for what the gateway served: W3B T10, registered by INT.
- All UI source changes: W4E. Agent port: W4D. Desk port: W4B.
- Deploy and CI edits: INT (D2), from the task 9 list.
- Fixing `scripts/mypy_ratchet.py`: W5B.

## 8. Gate to hand off

- 4c gate: suite green with the Node backend and gateway shell removed; core auth untouched; loopback assert holds in every mode.
- The built UI loads from the core and deep links work; `npm run dev` reaches the core through the proxy.
- `check_ownership.py W4F <base>` passes; `lint-imports` 0 violations after INT removes the gateway contracts; ratchets not raised.
- `tests/test_removed_surfaces.py` holds the deletions; `manifest.py --check` is clean after INT regenerates.
- Hand-off lists: files of other owners that broke, shims still in use, routers not deleted and why, each open question still open.

## 9. Open questions

1. **Owner of the compatibility router file.** R6 says it is deleted in 4c but names no one. W3B creates it in the routes directory, which W4F does not own. Either INT deletes it or the manifest adds W4F.
2. **`deploy/compose.yml:145-154`.** It defines the Node and gateway services and mounts `vibe-trading/.data`. The row is untouched and D2's list does not name it. Add it to INT's minimal edits, or leave it stale on record?
3. **Intraday journal entries.** They live in the Node file and in the core workspace blob. Import them into the Python desk projection, or drop them at cut-over?
4. **Unowned scripts.** `scripts/bootstrap_vibe_trading.sh` and `scripts/dev_stack.sh` (INT row) start the Node service; the first has no owner.
5. **`W4F` on 85 interface-test rows and on `routes/stream.py`.** Under D10 the only W4F work there is task 7 (four files). Confirm no other edit is expected, or narrow the manifest rule.
6. **`test_deploy_artifacts.py` editor at 4c.** Corrections Part 1 give the edit to INT; the manifest gives the file to W4F. Task 8 follows the manifest.
7. **Backend tests as specification.** The 71 `BE/__tests__` files are deleted here. The sources name five fixtures and no Python counterpart for the rest (uncertain submission, restrictions, measured gates, honesty rules). Which of them must have a Python test before deletion?
