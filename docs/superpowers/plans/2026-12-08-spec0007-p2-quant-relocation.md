# Spec 0007 P2: Quant Relocation Implementation Plan

**Goal:** Move the Backtesting Lab simulator and the agent `run_backtest` tool onto the core. The TypeScript `backtestEngine.ts` simulator (daily bars, four strategies) is reimplemented as a pure core function with exact metric parity, the BFF routes and agent tool call it over core HTTP, correlation moves behind a core compute route, and the TS engine deletes only after parity plus one green release window.

**Architecture:** New pure module in `interfaces` (`lake_simulator.py` beside `lake_query.py`) implementing the TS `simulateBacktest` semantics over daily bars loaded from the lake (same guardrailed read path as candles). New authenticated routes `POST /api/lake/simulate` (lab contract, same response shape as `BacktestSimulationResponse`) and `POST /api/lake/correlation` (compute endpoint returning the correlation matrix the BFF currently computes in TS). BFF `backtestRoutes.ts` `/api/backtest/simulate` and the `run_backtest` agent tool switch transport to core behind the existing signatures; core failure returns the typed `lake_unavailable` shape. `backtestEngine.ts` and the in-memory run store delete in a separate final commit after parity and one green window.

**Spec:** `docs/specs/0007-vibe-trading-full-app-blueprint/index.md` (AC-3), `flows.md` A4.

## Global Constraints

- Red-first: every task starts with a failing test. No em dashes in code or comments.
- Parity is exact on the fixture symbol across all four strategies and the metric set the Lab page renders. Divergences found during porting are flagged in the commit body, never silently fixed.
- The core simulator is pure over bars: no broker, no wall clock inside the risk math, no writes to the lake. Bar loading reuses the candles door (`_run_candles` daily path) so provenance stays one door.
- Route paths and page contracts do not change. `/api/backtest/simulate` request/response fields are preserved; only the transport changes.
- Secrets by variable name only. No live/broker exercise.

## Task 1: Core simulator parity core (pure function)

**Files:**
- Create: `interfaces/src/tradex_interfaces/routes/lake_simulator.py`
- Create: `trading/tests/interface/test_lake_simulate_parity.py`
- Golden: `trading/tests/interface/golden/simulate.json` (captured from TS `simulateBacktest` via a node script over the same fixture bars the Python test seeds)

Steps:
1. Failing test: seed a deterministic daily-bar fixture (RELIANCE-like series with uptrend, drawdown, gap bars), run TS `simulateBacktest` through a capture script for all four strategies with default and non-default params, write `golden/simulate.json`. Python test asserts `simulate()` output equals the golden exactly (metrics, equity curve, trades, monthly returns).
2. Implement `simulate(bars, params)` mirroring TS semantics verbatim: prior-bar signal executes at today's open, intrabar stop-before-target with gap-through fills at the open, same-bar entry-day protection, final-bar close at close, fee on entry budget and exit proceeds, benchmark buy-and-hold from first close, rolling 20-day Sharpe clamp, monthly aggregation, profit factor null without losers.
3. Implement `sanitize_simulate_params` parity (clamps, defaults per strategy, date validation errors mapped to the TS messages) so the route returns the same 400 details.
4. Green: parity suite passes for `sma_crossover`, `rsi_mean_reversion`, `breakout_channel`, `bollinger_reversion`.

## Task 2: Core simulate route + BFF switch

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py` (mount) or `lake_simulator.py` (router)
- Modify: `vibe-trading/backend/services/coreClient.ts` (`coreLakeSimulate`)
- Modify: `vibe-trading/backend/routes/backtestRoutes.ts` (transport switch behind `/api/backtest/simulate`)
- Test: `vibe-trading/backend/__tests__/backtestRoutes.core.test.ts`, `trading/tests/interface/test_lake_simulate_route.py`

Steps:
1. Failing tests: route returns golden-equal payload on the seeded lake window; BFF core success carries `via:"core"` and never runs the TS engine; core failure returns typed `lake_unavailable` with no fallback simulation; validation errors pass through as 400 `{detail}`.
2. Implement `POST /api/lake/simulate` behind `require_auth`, loading daily bars through the candles door, warmup handling matching TS (`slow/fast/30 + 10` bars before window start).
3. BFF: `runBacktestSimulation` moves to `coreClient`; keep `sanitizeBacktestParams` in TS for the 400 surface until the route owns it, then thin it.
4. Green: route test + BFF tests pass; Lab page smoke via existing frontend suites.

## Task 3: Agent `run_backtest` tool switches to core

**Files:**
- Modify: `vibe-trading/backend/services/toolRegistry.ts`, `vibe-trading/backend/services/backtestData.ts` (`runDynamicBacktest`)
- Test: `vibe-trading/backend/__tests__/toolRegistry.backtest.test.ts`

Steps:
1. Failing test: `run_backtest` tool executes through the core simulate route (mock fetch), registers the run, and returns the same tool payload shape; core failure surfaces `lake_unavailable` in the tool result instead of a simulated number.
2. Switch `runDynamicBacktest` transport; multi-symbol dynamic runs map to per-symbol core simulate calls.
3. Green.

## Task 4: Correlation compute route

**Files:**
- Create or extend: `interfaces/src/tradex_interfaces/routes/lake_query.py` (`POST /api/lake/correlation`)
- Modify: `vibe-trading/backend/services/marketData.ts` (`computeCorrelationAnalysis`)
- Test: `trading/tests/interface/test_lake_correlation.py`, BFF correlation test

Steps:
1. Failing test: pearson/spearman matrices on the seeded fixture equal the TS output exactly (pairwise-complete windows, min-periods rule copied from TS).
2. Implement the compute route over lake daily closes; BFF switches transport, keeps shaping/provenance.
3. Green.

## Task 5: Delete the TS engine (separate commit, after one green window)

**Files:**
- Delete: `vibe-trading/backend/services/backtestEngine.ts`
- Modify: `vibe-trading/backend/__tests__/backtestEngine.chronology.test.ts` (moves to golden assertions against core), run-store reads stay on `backtestData` until P3 persistence.

Steps:
1. Confirm zero production imports of `backtestEngine.ts`.
2. Delete the engine; chronology suite becomes golden-backed.
3. Full battery green at the deletion commit.

## Exit gate

Parity fixtures green (Task 1), BFF and agent tool on core (Tasks 2-3), correlation on core (Task 4), TS engine deleted in its own commit (Task 5). Satisfies AC-3.
