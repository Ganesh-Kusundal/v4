# 0007 rationale: full vibe trading audit

Snapshot time: 2026-12-06 evening IST. The tree was being edited during the audit (parallel work landed the same day), so line numbers are a snapshot. Two facts frame everything below: the whole `vibe-trading/` tree is excluded from git (`.git/info/exclude` line 51), and the running server on 3090 was older code than the disk for part of the audit (heatmap fix present on disk, live server still returned the Sunday zero until a restart).

## App map as found

| Area | Inventory |
|---|---|
| Processes | One Node process (`server.ts`, tsx dev or dist prod) serving API plus Vite middleware. Gateway expected on 8100, core on 8000, health aggregated at `GET /api/health` (workspaceRoutes.ts:35). Stack script exists untracked at `scripts/dev_stack.sh`. |
| Backend routes (8 files) | workspace (health, pixel office, lab jobs, settings surface), market (overview, candles, correlation, heatmap, screener, news, sentiment), backtest (simulate, runs), intraday (state, demo, evaluate, heatmap, candidates, macro volatility), session (uploads, sessions, goals, swarm runs, SSE ticket and events), options (payoff, chain shaping), alpha (catalog, bench, compare), portfolio (connections, live snapshot) |
| Backend services (17 modules) | gateway (849 lines), coreClient (172), marketData (2257 after today's edits), intradayEdge (1351), intradayAnalytics (406, untracked, producer half of spec 0006), marketNews (840), duckdbService (336, spawns bridge), optionsMath (793, BSM presentation math), portfolio (365), backtestEngine (666, local simulation), backtestData (637, local runs store), alphaZoo (412, catalog constants), uploadStore (200, disk files), state (762, in memory stores), geminiAgent (902, sessions and swarm and orchestrator), openrouter (634, catalog and streaming), toolRegistry (1050, 17 tools), config (41) |
| Frontend | 19 lazy pages in `router.tsx` (Dashboard, Agent, Reports, ResearchArtifacts, PaperTrading, Portfolio, IntradayEdge, BacktestingLab, AlphaZoo, ResearchLab, OptionsLab, Correlation, PixelOffice gated, Scheduled, Runtime, Settings, HistoryStorage, RunDetail, Compare, Home/About). Zustand stores: agent, sessions (2). Hooks: useSSE, useAnalysisState, useChartLifecycle, useDarkMode, useLlmUsageCounter, useAlphaJob. Components: chat 24 files, charts 23, options 7, portfolio 5, intraday 4, layout 6, dashboard 6, settings 7, run 3, common 5, backtest 1. Lib: `api.ts` 2839 lines plus domain helpers (options, intradayEdge, swarmStatus, tearsheet, positions). i18n locales under `frontend/i18n`. OpenUI widgets under `frontend/lib/openui` (spec 0005). Shared types: `shared/format.ts`, `marketView.ts`, `openuiSpec.ts` only. |
| Tests | Backend: 23 files under `backend/__tests__` (node:test via tsx, verified passing on the liquidity suite). Frontend: about 100 Vitest style files (testing-library, vi.mock) with no test script and no vitest dependency declared in package.json, so they cannot run via npm today. Python core suites live outside this tree under `trading/tests`. |
| Live status at audit | `GET /api/health` ok three planes, gateway ready. Dhan live feed stale on a Sunday (3729 consecutive failures, last error StaleFeed) while REST quotes and history answer. Heatmap live still showed the pre fix behaviour (server process older than disk). |

## Per subsystem verdicts

Verdict key: **Real** = reads named TradeX sources and honest unknowns. **Hybrid** = real core with guessed or duplicated parts. **Memory** = works until restart. **Duplicate** = second implementation of core logic. **Mock** = fabricated content. Most subsystems carry two verdicts (data real, state in memory).

| Subsystem | Verdict | Evidence |
|---|---|---|
| Gateway client (`gateway.ts`) | Real | Batch quotes with fallback, history with timeframe, depth, news with family rules, resolve, fundamentals batch, option chain, futures, portfolio. Caches elevations with TTLs per call class. The model every other client should copy. |
| Core client (`coreClient.ts`) | Real but thin | Health and history fallback only. History reader collapses bars to one per day (lines 141 to 160), unusable for intraday. No workspace, scanner, backtest, or order calls despite core routes existing. Spec 0006 Task 2 and this blueprint P1 grow it. |
| Market shaping (`marketData.ts`) | Hybrid | Provenance discipline is strong (source labels, budgets, unavailable states, session day rules after today's fix). Duplication remains: correlation and overview aggregates compute in TypeScript, synthetic series generator still exists behind opt in (only seeded backtest data opts in, marketRoutes passes false). Screener is now hybrid too: 18 curated daily rows plus top lake rows enriched live, cached 5 minutes. |
| Intraday producer (`intradayAnalytics.ts` + marketData wiring) | Real, unwired consumer | `computeSessionVwapAndOrb` does session VWAP with bands, 15m and 30m ranges, volume multiple against median bar volume, 5m to 15m bucket aggregation for ATR. `buildIndianCandidateFromMarket` now returns intradayMetrics, real news freshness within 72 hours, OLS beta with the old 1.2 as last fallback, tick size from resolve. But `createIndianCandidateInWorkspace` still derives VWAP status, ORB flag, and freshness from daily percent (intradayEdge.ts:1312 to 1331) and ignores the new fields. Half landed. |
| News (`marketNews.ts`) | Real | Gateway news first, RSS and Yahoo and optional Finnhub behind it, sentiment aggregation, caching. Powers both dashboard wires and the Daily Routine news section. The cleanest multi source service in the app. |
| DuckDB bridge (`duckdbService.ts` + `scripts/duckdb_bridge.py`) | Real, wrong transport | Node spawns `.venv` Python per call (60 to 90 second timeouts). Bridge commands: screen momentum, intraday screener, market breadth, guarded SQL, gap sync, candles, plus run and backtest variants of the intraday screener, over the guardrailed query service and `SyncService` concepts. Auto sync trigger with 15 minute cooldown lives in the Node layer. Works, but it is a second lake door beside core HTTP, with process spawn latency and env coupling (`.env.local` loading inside the bridge). |
| Backtest (`backtestEngine.ts`, `backtestData.ts`, routes) | Duplicate + Memory | SMA crossover, RSI mean reversion, Bollinger strategies simulated in TypeScript. Runs in a Map, seeded demo runs regenerated at every boot (`ensureSeededRuns` in server.ts:16). Agent `run_backtest` tool uses the same local engine. Core `BacktestEngine` with fees, slippage, splits, and protective exits is unused by this app. This is the largest quant duplication in the tree. |
| Agent sessions and swarm (`geminiAgent.ts`, `sessionRoutes.ts`) | Real, Memory | Session records and swarm runs in Maps, SSE attach per session with ticket auth, cancel, goals with evidence posts, swarm presets. Orchestrator bounded at 6 steps (swarm 4) with the tool registry. Gemini direct calls remain for titles and swarm steps alongside OpenRouter. Restart loses sessions, goals, and swarm history. LLM settings also in memory (`llmSettingsState`), so provider choice resets on restart. |
| Tool registry (`toolRegistry.ts`) | Real, one missing leg | 17 tools with safety classes: 16 read (search, quote, history, fundamentals, options chain, futures, overview, news, portfolio, health, backtest, uploads, momentum screen, breadth, SQL, gap sync) plus `propose_order`. Backtest tool delegates to the local engine (see above). Lake tools delegate to the bridge. Proposal tokens are minted in memory with a pending lookup, but no confirm route and no core bracket call exist anywhere in the app (grep for orders confirm and bracket: no matches). The safety design is right; the execution leg is absent. |
| OpenRouter client (`openrouter.ts`) | Real | Model catalog with free model fallbacks, streaming completion with tool call delta parsing (the phase 2 item from spec 0004), usage surfaces in the frontend. |
| Options (`optionsMath.ts`, `optionsRoutes.ts`, OptionsLab) | Real presentation math | BSM pricing and Greeks in TypeScript over gateway chain marks, payoff grids for the UI. Duplication risk is bounded: Greeks from the gateway chain (broker computed) are the reference where present, BSM fills scenario math. Keep with parity tests (blueprint AC-3). |
| Portfolio (routes, `portfolio.ts`, `state.ts`) | Real snapshot, Memory settings, Dead profiles | Snapshot reads live from gateway portfolio. Connection settings, profiles, and credential metadata sit in memory objects with two dead connector profiles (Alpaca paper, Binance readonly) carrying credential field prompts for connectors that do not exist in this deployment. Spec 0004 phase 5 said remove these stubs; they persist as metadata. |
| AlphaZoo (`alphaZoo.ts`, routes, page) | Mock stats on a real catalog shape | WorldQuant style alpha definitions with formula, Python source strings, and constant base IC and IR numbers that are not computed from the Nifty lake. Bench and compare surfaces present these as if measured. Either compute from the lake via core or strip the stats (AC-9). |
| Research lab, artifacts, scheduled, pixel office (`state.ts`, `workspaceRoutes.ts`) | Memory | Lab jobs Map, research artifacts, scheduled runs, pixel office state all in process memory. Pixel Office is correctly experimental gated in router and navigation. The rest have no persistence story and no core backing. |
| Uploads (`uploadStore.ts`, `.uploads/`) | Real | Files on disk with listing and agent read tool. The one persistence pattern that already survives restart, and the model for path confined reads. |
| Frontend data layer (`lib/api.ts`) | Real, oversized | 2839 lines covering market, agent, runs, options, portfolio, alpha, settings. Works, but every page change risks the whole client, and types duplicate backend shapes per feature (intradayEdge types exist in both tiers, options types likewise). `shared/` holds only format, market view, and OpenUI spec. |
| Frontend state and charts | Real | Zustand used sparingly (agent, sessions). Five hooks. ECharts and Recharts coexist (trading charts versus simple bars). Chat components (24) include swarm dashboard and mandate proposal cards, which is where the missing confirm leg becomes visible to users. |
| Tests and ops | Hybrid | Backend suites run via tsx with no npm script. Frontend Vitest suites (~100 files) have no declared runner. Lint is tsc only. No CI config inside this tree was found in the audit list. `dev_stack.sh` exists untracked. Version string duplicated (package.json 0.1.19 and hardcoded in workspaceRoutes health). |

## Spec 0004 phase status as found

| Spec 0004 phase | Status now | Evidence |
|---|---|---|
| 0 Config, health, gating, stack script | Done, script untracked | Health aggregate live (workspaceRoutes.ts:35), PixelOffice gated in router and navigation, config module with three plane URLs, `scripts/dev_stack.sh` present untracked |
| 1 Gateway client, core history fallback, provenance | Done | Batch clients with fallbacks, `coreHistoryById`, synthetic opt in narrowed to seeded runs, provenance tests present |
| 2 Tool loop and uploads | Done | Orchestrator with bounded steps, tool call delta parsing in openrouter.ts, upload store plus read tool |
| 3 WebSocket ticks relay | Not found | No `/ws/ticks` in backend. Pages poll or use SSE for agent events only |
| 4 Quant and lake unification | Diverged | Backtest still local TypeScript. Lake access went through the spawned DuckDB bridge instead of core HTTP, except history fallback. Same guardrailed query service underneath, wrong transport |
| 5 Persistence and guarded orders | Partial | Proposal tokens minted (toolRegistry), pending lookup, mandate cards in frontend. No confirm route, no core bracket call, sessions and runs still in memory, settings in memory, dead Alpaca and Binance profiles still present |

## Parallel work landed during this audit (2026-12-06)

Recorded so P0 rebaselining is explicit:

- `marketData.ts` grew by about 345 lines: `resolveQuoteSessionDay` (weekend and close match snap, used by heatmap, screener benchmarks, quote summary, candidate assembly), intraday metrics wiring with 5m history, real news freshness (72 hour window, no mention filter), OLS beta with the 1.2 fallback retained at the end of the chain, tick size from resolve.
- New untracked `intradayAnalytics.ts` with the VWAP, ORB, and ATR15 producer.
- Screener became hybrid lake plus curated with a five minute lake cache and a breadth snapshot endpoint.
- The running server on 3090 did not pick these changes up (no backend reload), which is why live probes still showed the old heatmap behaviour at audit time.

Spec 0006 and its implementation plan predate part of this landing. The blueprint P0 step reissues that plan against current disk state: reuse `intradayAnalytics.ts` instead of creating a second indicator module, keep the stricter freshness rule (mention plus after prior close) over the landed 72 hour any item rule, and drop beta fallback constants in the consumer.

## Options considered

### Option 1: Status quo patchwork, fix per page

Keep bridge spawn, local backtest, memory stores, and patch each page as complaints arrive, as happened with the intraday producer landing today.

**Pros**:

- No migration risk. Each landing is small and reviewable.

**Cons**:

- Half landed states multiply (producer without consumer today). Every restart loses user work. Three answers persist for backtest, breadth, and screening depending on surface.

### Option 2: Port core logic into Node

Rewrite lake reads, backtest, screening, and stores in TypeScript so only gateway plus Node run.

**Pros**:

- One less process for the web tier.

**Cons**:

- Spec 0004 already rejected this: it duplicates tested Python engines, needs native parquet bindings, and breaks number parity with core reports. Today's bridge duplication is a small preview of exactly this cost.

### Option 3: Replace the Node layer with FastAPI serving the React build

**Pros**:

- One less process at runtime, routes next to stores and engines.

**Cons**:

- Spec 0004 rejected this too: it discards the tested TypeScript news aggregation, options presentation math, SSE handling, and OpenRouter streaming work, and couples UI iteration to Python releases.

### Option 4: Complete spec 0004 Option 3 (chosen)

Keep the three planes. Finish the lake door consolidation, quant relocation, persistence plane, shared confirm path, and ticks relay that 0004 phases 3 to 5 promised, and freeze frontend contracts while doing it.

**Pros**:

- Matches the recorded decision and the direction parallel work is already moving (gateway client completion, provenance discipline, bounded tools).
- Each phase removes a duplication or a memory store without breaking page shapes.

**Cons**:

- Requires running three processes and respecting core boot discipline (file backed workspace DB, bound session for orders).
- The bridge retirement touches the busiest agent tools, so it needs parity tests and a fallback window.

## References

**Project sources** (verifiable, in this repo):

- Spec 0004 (three plane decision, phases 0 to 5) and spec 0005 (OpenUI widgets), specs 0006 (Intraday Edge contract and flows)
- `vibe-trading/server.ts`, `backend/app.ts`, `backend/routes/*`, `backend/services/*` as inventoried above
- `vibe-trading/frontend/router.tsx`, `frontend/lib/api.ts`, `frontend/stores/`, `frontend/hooks/`
- `scripts/duckdb_bridge.py` and `services/duckdb-analytics/` (the guardrailed query service both transports share)
- `interfaces/src/tradex_interfaces/agent/store.py` (`AgentStore`), `workspace_store.py` (`WorkspaceStore`), `routes/orders.py` (bracket and cancel), `fastapi_app.py` (workspace DB default, line 320)
- Live probes 2026-12-06: `:3090/api/health` (three plane status, Dhan live StaleFeed counters), `:3090/api/intraday/heatmap` (pre restart server behaviour), `:8100/v1/history/NSE:TCS?timeframe=15m`, `:8100/v1/news`, `:8100/v1/instruments/resolve`, `:8100/v1/depth/NSE:TCS`
