# Node backend: what is lost if it is deleted today (verification of the single-process plan)

Read from the working tree on 2026-12-11. Planning only; no code changed. Route table: `routes-node.md` (same folder).
The plan file grew from 558 to 664 lines while this was being written (§0.4 and §0.5 were added); both were read, later edits were not.

**Abbreviations.** `BE/` = `vibe-trading/backend/`, `S/` = `vibe-trading/backend/services/`, `T/` = `vibe-trading/backend/__tests__/`, `FE/` = `vibe-trading/frontend/`, `I/` = `interfaces/src/tradex_interfaces/`, `G/` = `gateway/src/tradex_gateway/`.
Line counts are file sizes or function spans from `wc -l` / export line numbers, not measured logic.

## Port inventory

Everything in the Node backend that computes a value. 24 items. "Home" is the plan's target; **none** means the plan names no home.

### A. Intraday desk (plan home: W4B, `application/src/tradex_application/desk/`)

| # | File | Main exports (line) | Size | Tests | Python today | Fate |
|---|---|---|---|---|---|---|
| 1 | S/intradayFees.ts | `priceIntradayLeg` :52, `priceRoundTrip` :102, `roundHalfUp2` :131 | 133 | T/intradayFees.test.ts, T/intradayFeesSingleSource.test.ts | `execution/src/tradex_execution/fees.py` (`FeeSchedule` :124, `FeeCalculator` :245) | Not ported; replaced by `fees.py` (W4B T1). Parity fixture `fees.json` (W0 T3). Fee schedule evidence T13 is blocked, so W4B fee parity waits (plan §0) |
| 2 | S/intradayAnalytics.ts | `calculateNseIntradayCharges` :377 (second fee model), `roundToTick` :429 | ~60 of 432 | T/intradayAnalytics.test.ts | `fees.py` | Same as #1. `calculatePositionPlan` calls both models today (S/intradayEdge.ts:378, :388 vs :396); W1C T5 removes one |
| 3 | S/intradayEdge.ts | `calculatePositionPlan` :344 | ~130 | T/intradayEdge.upgrade.test.ts, T/intradayOrders.test.ts | none | P → `desk.plan_position` (W4B T1), fixture `sizing.json` |
| 4 | S/intradayEdge.ts | `evaluateCandidateFilters` :474, `classifyMacroSentiment` :313, `computeNoTradeDayVerdict` :1110 | ~200 | T/intradayEdge.measuredGates.test.ts, T/intradayEdge.liquidity.book.test.ts, T/intradayRestrictions.test.ts | restrictions only: I/routes/restrictions.py:73 | P → `desk.evaluate_gates` (W4B T1), fixture `gates.json` |
| 5 | S/intradayEdge.ts | `proposeOrder` :1948, `confirmOrder` :2018, `cancelOrder` :2078, `buildBracketDto` :1895 | ~240 | T/intradayOrders.test.ts, T/uncertainSubmission.test.ts, T/coreRejectedReceipt.test.ts | submit: `application/src/tradex_application/orders.py:254`; route I/routes/orders.py:410 | P → `desk.propose` / `desk.confirm` (W4B T2, T3). **`cancel` is not in W4B "Produces"** |
| 6 | S/orderProposals.ts | `registerOrderProposal` :119, `consumeOrderProposal` :188, `markOrderProposalUncertain` :193, `confirmOrderProposal` :227 | 249 | T/orderConfirm.test.ts, T/agentConfirm.test.ts | none | P → W4B T2 (proposals as journal events with expiry). The uncertain state (lost response) must survive the port |
| 7 | S/intradayEdge.ts | `hydrateIntradayWorkspace` :1304, `computeWatchlistGuardrails` :1118, `computeJournalAnalytics` :1194, `buildBlankFreshDay` :1259 | ~350 | T/intradayWorkspace.test.ts, T/intradayJournalAnalytics.test.ts | none | **No home.** W4B "Produces" lists four functions; the workspace projection, guardrails, journal analytics and day roll are not among them |
| 8 | S/intradayEdge.ts + S/marketData.ts | `createIndianCandidateInWorkspace` :1765, `refreshIndianCandidate(s)InWorkspace` :1811/:1841, `syncServerHeatmapFromIndianMarket` :1532; `buildIndianCandidateFromMarket` marketData.ts:2358 | ~500 | T/marketData.intradaybars.test.ts, T/marketData.depth.gateway.test.ts, T/marketData.newsFreshness.test.ts | none | **No home.** This builds the `Candidate` and `MarketView` that W4B's signatures take as inputs |
| 9 | S/intradayIndicators.ts | `sessionVwap` :35, `openingRange` :63, `wilderAtr` :93, `volumePace` :119, `olsBeta` :165 | 193 | T/intradayIndicators.test.ts | `vwap_session` analytics/src/tradex_analytics/indicators.py:859; `atr` :474; no opening range, volume pace or beta found by name | Fixture `indicators.json` (W0 T3 lists `sessionVwap`, `wilderAtr`, `olsBeta` only). **`openingRange` and `volumePace` have no fixture and no named home** (W2B is "incremental indicators", unnamed) |
| 10 | S/intradayAnalytics.ts | `computeSessionVwapAndOrb` :106, `computeOlsBeta` :312, second `wilderAtr` :84 | ~300 | T/intradayAnalytics.test.ts, T/marketData.beta.test.ts | as #9 | Duplicate of #9, still called (S/marketData.ts:2187, :2501, :2514, :2571). Port one; the fixture should say which |

### B. Options (plan home: W4C, `analytics/src/tradex_analytics/options/`, does not exist yet)

| # | File | Main exports (line) | Size | Tests | Python today | Fate |
|---|---|---|---|---|---|---|
| 11 | S/optionsMath.ts | `bsmPriceAndGreeks` :27, `analyzeOptionsPayoff` :93 | ~270 | T/optionsMath.gateway.test.ts | none | P → W4C T1, fixture `options.json` |
| 12 | S/optionsMath.ts | `compareOptionsStrategies` :301, `computeVolatilitySurface` :362, `diagnoseVolatilitySurface` :463 | ~420 | same | none | **Not named in W4C T1** ("price, Greeks and payoff"). Three live routes and UI pages use them (routes #92-94) |
| 13 | S/optionsMath.ts | `generateOptionsChain` :721 | ~70 | same | chain: I/routes/market_data.py:165 | C + W4C Greeks. No workstream owns the route that joins them (W4C files are `analytics/` only) |

### C. Market views (plan home: none named)

| # | File | Main exports (line) | Size | Tests | Python today | Fate |
|---|---|---|---|---|---|---|
| 14 | S/marketData.ts | `getMarketOverview` :951 | ~300 | T/marketData.quotes.gateway.test.ts, T/marketData.changepct.gateway.test.ts | none | **No home** |
| 15 | S/marketData.ts | `getGatewayQuoteSummary` :1258 | ~250 | T/marketData.fundamentals.gateway.test.ts, T/marketData.depth.gateway.test.ts | quote: I/routes/market_data.py:27 | C for price; summary fields **no home** |
| 16 | S/marketData.ts | `getIndianSectorHeatmap` :1674, `getIntradayMarketBreadth` :1949 | ~320 | T/marketData.heatmap.gateway.test.ts, T/sectorPanel.test.ts | breadth: I/routes/lake_query.py:2089; `analytics/.../breadth.py` | Heatmap **no home**; breadth C |
| 17 | S/marketData.ts | `getIndianIntradayScreener` :1996 | ~360 | T/marketData.screener.test.ts, T/marketData.screenerBeta.test.ts | I/routes/lake_query.py:2114 | C → core screener (W2C T4, W1E T8). Node adds elapsed-window pace and beta columns: fix or rule |
| 18 | S/marketData.ts | `getMacroVolatilitySeries` :1505 | ~170 | none found by name | none | **No home** |
| 19 | S/marketData.ts | `computeCorrelationAnalysis` :770, `computeCorr` :749 | ~200 | T/marketData.series.gateway.test.ts (series only) | I/routes/lake_simulator.py:464 | C. Node's per-symbol gateway fallback is dropped |
| 20 | S/marketNews.ts | `getMarketSentiment` :530 (keyword scoring :206), `getGlobalMarketNews` :801 (RSS list :675-705; vendor calls :313, :370) | 892 | T/marketNews.gateway.test.ts | raw news: G/news.py:30 (moves to `market_data/feed/news.py` in W3B) | **No home.** It also makes outbound calls to news vendors from the Node process |
| 21 | S/portfolio.ts | `getBrokerPortfolio` :346 (multi-broker merge, totals) | 365 | T/portfolio.test.ts, T/portfolioRoutes.test.ts | I/routes/portfolio.py:21,60; I/routes/account.py:16 | C. Totals/weights must be server values (W4E T5 forbids UI arithmetic); no task says who adds them |

### D. Backtest and runs

| # | File | Main exports (line) | Size | Tests | Python today | Fate |
|---|---|---|---|---|---|---|
| 22 | S/backtestData.ts | `runDynamicBacktest` :118 (calls core `simulate-portfolio`, then derives Sharpe :328, generates `strategy.py` and Pine text), `registerScreenerBacktestRun` :611, `listStoredRuns` :587 | 735 | T/backtestData.honesty.test.ts, T/backtestProvenance.test.ts, T/backtestRoutes.*.test.ts | `analytics/.../reports.py:83,129,174`; `execution/.../research_run_store.py`; I/routes/agent.py:371 | D for the math and generated text (W4A T6, §0.5). Run store → W3A T8 + W4A T5. The `report_worthy` rule (BE/routes/backtestRoutes.ts:13) has no named home |
| 23 | S/state.ts | `advancePaperAccount` :80 (fills at last close, flat 5 bps) | ~70 | T/paperPersistence.test.ts | paper driver (W3A) | D. It is a fourth economics implementation; plan Q4 counts three |

### E. Agent (plan home: W4D, `interfaces/.../agent/`)

| # | File | Main exports (line) | Size | Tests | Python today | Fate |
|---|---|---|---|---|---|---|
| 24 | S/toolRegistry.ts, S/geminiAgent.ts, S/openrouter.ts, S/uploadStore.ts | 19 tools (below); `runOpenRouterOrchestrator` geminiAgent.ts:493; swarm :884-1151; `streamOpenRouterCompletion` openrouter.ts:474; `readUploadedFile` uploadStore.ts:171 | 1,154 + 1,160 + 634 + 213 | T/agent.orchestrator.test.ts, T/agentHardening.test.ts, T/openrouter.tools.test.ts, T/sessionPersistence.test.ts, T/sessionSse.test.ts, T/swarmPersistence.test.ts | 4 tools: `backtest`, `list_strategies`, `market_history`, `data_coverage` (I/agent/schemas.py:285-363); loop I/agent/loop.py | W4D T2 ports "tools with no core equivalent"; swarm is dropped (§0.5) |

Node tool → Python equivalent (S/toolRegistry.ts line):

| Tool | Line | Python tool today | Note |
|---|---|---|---|
| search_instruments | :347 | none | needs a core service after `G/routes` is deleted |
| get_quote | :391 | none | |
| get_history | :434 | `market_history` | |
| get_fundamentals | :495 | none | only source is the gateway route |
| get_options_chain | :518 | none | |
| get_futures_contracts | :556 | none | |
| get_market_overview | :579 | none | depends on item 14 (no home) |
| get_market_news | :620 | none | depends on item 20 (no home) |
| get_portfolio | :666 | none | |
| get_system_health | :692 | none | |
| run_backtest | :702 | `backtest` | Node version is item 22 |
| read_uploaded_file | :745 | none | depends on uploads (no home) |
| screen_universe_momentum | :765 | none | core route I/routes/lake_query.py:2100 |
| get_market_breadth | :812 | none | core route :2089 |
| query_datalake_sql | :840 | none | core route :2080; W4D T3 |
| run_intraday_screener | :866 | none | core route :2126 |
| backtest_intraday_screener | :892 | none | core route :2135; T29 retires SQL backtest CTEs |
| sync_datalake_gaps | :927 | none | a write action; §0.5 tool list has no lake-write tool |
| propose_order | :967 | none | W4D T2: calls `desk.propose`, cannot confirm |

So 17 of 19 tools have no Python tool today. The §0.5 list (W4D T5) is a different set (`draft_plan`, `run_screen`, …); only `data_coverage`, `run_backtest` overlap by name.

## Node-side state

| Store | Where | Holds | Durable? | Python home |
|---|---|---|---|---|
| Order proposals | file `<cwd>/.data/order-proposals.json`, atomic rename (S/orderProposals.ts:56-67); map :44 | token, DTO, expiry, uncertain flag | yes (disk) | Journal events (W4B T2). In-flight proposals at cut-over are lost unless expired first: do the cut-over with none pending |
| Intraday workspace | file `<cwd>/.data/intraday-edge-state.json` (S/intradayEdge.ts:1400, write :1494-1497) **and** core workspace blob (`coreWorkspacePut` :1438, layout id from `intradayCoreLayoutId()`) | candidates, plans, journal entries, archived days, active trade | yes (both) | Core blob already holds a copy (I/workspace_store.py:74). W4B turns it into a projection; the journal entries need a one-off import or are dropped (not in the plan) |
| Uploads | dir `vibe-trading/.uploads/` (S/uploadStore.ts:15, write :39); map :16 | chat attachments | files yes, index no | **none** |
| Chat sessions | map S/geminiAgent.ts:69 → core entity kind `chat_session` (:80) | messages, events, goal | via core | `agent_entities` table (I/agent/store.py:87). Python's own sessions use different tables/routes (I/routes/agent.py:163); the two are not the same records |
| Swarm runs | map S/geminiAgent.ts:70 → kind `swarm_run` (:913) | runs, events | via core | dropped (§0.5) |
| Settings | S/state.ts:234 (`llmSettingsState`), :194 (key overrides), :327 (custom providers), :329 (channels) → kind `settings` (S/settingsPersistence.ts:19) | model choice **and provider API keys** (`persistProviderKeys` :105) | via core | **none named.** Secrets sit in the generic entity store today; W4D T4 picks one model port but says nothing about key storage |
| Research artifacts, scheduled runs | S/state.ts:165, :190 → kinds `research_artifact`, `scheduled_run` (S/researchPersistence.ts:28, :45) | revisions; schedules nothing executes | via core | **none** |
| Paper accounts | S/state.ts:77 → kind `paper_account` (S/paperPersistence.ts:21) | cash, positions, history | via core | dropped; paper driver |
| Portfolio state | S/state.ts:15 → kind `portfolio_state` (S/portfolioPersistence.ts:43) | connections, sources, settings | via core | dropped |
| Pixel office | S/state.ts:154 → kind `pixel_office` (S/pixelPersistence.ts:37) | board | via core | **none** |
| Backtest runs | map S/backtestData.ts:24 | run payloads | **no (memory only; lost on every restart today)** | experiment store (W3A T8) |
| SSE tickets | map S/config.ts:135 | single-use tickets | no | deleted with auth |
| Caches | S/gateway.ts:156, S/marketData.ts:217, S/marketNews.ts:170/:718, S/portfolio.ts:103, auto gap-sync status S/duckdbService.ts:101 | TTL caches | no | not ported |
| WS relay | S/wsTickRelay.ts:55 | client ↔ instrument ref-counts | no | core `/ws/stream` |

The entity write path is a queued write-behind with a "degraded" flag (S/entityPersistence.ts, surfaced at `/api/health`, BE/routes/workspaceRoutes.ts:57). After W4F that failure mode disappears; nothing replaces the flag and nothing needs to.

`deploy/compose.yml:154` mounts `../vibe-trading/.data` into the Node container. The plan marks `deploy/` untouched.

## Shared types (`vibe-trading/shared/`, 6 files, 538 lines)

| File | Holds | Importers (non-test backend / backend tests / frontend files) | Generated from the Python schema? |
|---|---|---|---|
| format.ts (73) | `formatInrCurrency`; source labels `SYNTHETIC_SOURCE`, `UNAVAILABLE_SOURCE`, `DATALAKE_SOURCE`; `isSyntheticMarketRow`, `provenanceLabel` | 3 / 1 / 10 | No. Display helpers and string constants. Stays hand-written. The source-label strings are a wire enum and should come from the schema |
| schemas.ts (96) | zod schemas: `simulatePortfolioResultSchema`, `gatewayHealthSchema`, `runListSchema`, `runPreviewSchema`, `runDataSchema`, `portfolioSnapshotEnvelopeSchema` | 2 / 1 / 1 | **Yes, replace** (W4A T3). Note the generator in the plan emits types; these are runtime validators (`requestValidated`, FE/lib/api.ts:496). Decide: generate zod too, or drop runtime checks |
| provenance.ts (47) | `Provenance`, `ProvenanceSource`, `provenanceFromSourceLabel` | 1 / 1 / 0 | Type yes; the mapping function is backend-only and dies with it |
| marketView.ts (45) | `rankSectorExtremes` (sorting/ranking) | 1 / 1 / 2 | No. It is logic, not a type. Under W4E T5 the ranking should be a server value |
| symbols.ts (67) | `DISPLAY_INDEX_MAP`, `toDisplaySymbol`, `isIndianDisplaySymbol` | 3 / 0 / 3 | No. Display mapping; stays, or the server sends a display name |
| openuiSpec.ts (210) | OpenUI component names, `buildOpenUiPromptAddendum`, `buildAutoOpenUiBlockFromTools` | 1 / 2 / 0 | No. Agent prompt text used only by the Node agent. Moves to W4D (Python prompt) or is deleted; the component-name list must stay in step with FE/lib/openui |

Result: "generated from the Python schema" replaces one file fully (`schemas.ts`) and one type (`Provenance`). Three files are helpers that stay; `openuiSpec.ts` is agent prompt content with no frontend importer. The manifest gives all six to W4A then W4E as `modify`; `openuiSpec.ts` and `provenance.ts` belong to W4D/W4F in practice.

## Exceptions (manifest and top-level files)

**Backend files that are not a plain "delete".**

| File | Why | Needed action |
|---|---|---|
| T/captureParityFixtures.test.ts (to be created, W0) | It imports the functions W4B/W4C port against | Fixtures must be captured and committed before W4F; the plan orders this correctly. The capture must run after W1C lands (W1C T5 changes `calculatePositionPlan` output), or `sizing.json` records the pre-fix values |
| S/intradayEdge.ts, S/intradayFees.ts, S/intradayIndicators.ts, S/intradayAnalytics.ts, S/optionsMath.ts | Source of truth for the ports | Delete only after the 4a gate ("outputs equal the W0 fixtures") |
| S/marketData.ts, S/marketNews.ts | Items 14-18, 20 have no home | Decide port or drop before W4F; today the manifest deletes them silently |
| S/toolRegistry.ts | 17 tools without a Python equivalent | W4D T2 needs the list above as its checklist |
| 71 files under T/ | Manifest: delete | They are the only executable spec for the ported behaviour (uncertain submission, restrictions, measured gates, honesty rules). The plan ports functions against 5 fixtures; it does not say which of these tests get a Python counterpart |
| `BE/.data/order-proposals.json` | Untracked run artefact inside the backend folder (39 lines) | Not in git; remove by hand at W4F |

**Frontend files the manifest marks wrongly for the backend's removal.**

| File | Manifest | Fact |
|---|---|---|
| FE/lib/intradayEdge.ts (597 lines) | W4E `delete` | Plan W4E T3 says delete its *math*. Lines 351-576 are the desk API client (13 endpoints: state, demo, heatmap, breadth, screener, candidates, propose/confirm/cancel) and it also uses browser storage. Should be `modify`, or the calls must first move to the generated client |
| FE/lib/api.ts | W4E `modify` | Carries about 100 call sites to Node paths (lines 521-972, 1689, 2128-2133), incl. the two dead paths in `routes-node.md` |
| FE/lib/apiAuth.ts | W4E `modify` | Whole file is the BFF token + SSE/WS ticket flow (`/auth/sse-ticket` :51, `/ws/ticks` :68). It should be `delete` with auth |
| FE/hooks/useLiveQuotes.ts | W4E `modify` | Builds `ws://<host>/ws/ticks` (:146); must move to `/ws/stream` and its message shape |

**Top-level `vibe-trading/` files W4F/W4E must change (exact keys/lines).**

| File | Key / line | Change |
|---|---|---|
| package.json | `scripts.dev` :12, `scripts.start` :13 = `tsx server.ts` | `dev` → `vite`; `start` removed (core serves `dist/`) |
| package.json | `scripts.test:backend` :18 | remove (also called by `.github/workflows/quality-gate.yml:124`, INT-owned, and by plan step L0.2) |
| package.json | `scripts.lint` :17 = `tsc --noEmit` | keeps working only after tsconfig `include` is fixed |
| package.json | deps `express` :34, `multer` :41, `@types/multer` :29, `dotenv` :32, `ws` :57, `@google/genai` :24; devDeps `@types/express` :66, `@types/ws` :70, `tsx` :75 | remove (check `zod` :58 stays: used by FE through shared/schemas.ts; `vite`/`@vitejs/plugin-react` are in `dependencies` and should move to dev) |
| package-lock.json | — | regenerate |
| tsconfig.json | `include` :23 = `["frontend","backend","server.ts"]`; `types` :18 includes `node` | drop `backend`, `server.ts`; add `shared` (it is only type-checked today because other files import it) |
| vite.config.ts | `server` :30-44: port 3000, **no `proxy`** | add `server.proxy` for core paths and `ws: true` for `/ws/stream`, or the dev UI cannot reach core. The comment at :31-35 names `server.ts` |
| vite.config.ts | `closeBundle` copy to `dist/frontend/assets` :11-23 | keep; core's static mount must serve this path |
| vitest.config.ts | `include` :13 frontend only | no change |
| metadata.json | `majorCapabilities` :5 `MAJOR_CAPABILITY_SERVER_SIDE_GEMINI_API` | stale once the Node agent is gone |
| .env.example | not read (rule) | BFF/gateway/core URL keys presumably go; check by hand |
| .gitignore | `.data/` :9, `.uploads/` :10 | drop once the stores are gone |
| README.md, index.html | not read | — |

**Files outside `vibe-trading/` that start or test the Node backend but are `untouched` in the manifest.**

| File | Line | Fact |
|---|---|---|
| scripts/dev_stack.sh | :93-97, :136, :141 | `cd vibe-trading && npm run dev` on :3090 |
| scripts/bootstrap_vibe_trading.sh | :20 | targets `vibe-trading/` |
| deploy/compose.yml | :145-154 | Node service, `BFF_TOKEN`, `.data` mount. Global Constraints say `deploy/` does not change, so the compose file will describe a service that no longer exists |
| .github/workflows/quality-gate.yml | :116-128 | `npm ci`, `lint`, `test:backend`, `test:frontend` (INT owns it; listed in W4F T2) |
| pyproject.toml | :81 | excludes `vibe-trading` from Python tooling with the comment "third-party reference clone … not our code", which contradicts the plan treating it as the product UI |

## Gaps: needed but no home in the plan

Ordered by consequence. Route numbers refer to `routes-node.md`.

1. **The gateway's HTTP routes are deleted with nothing replacing them.** The manifest deletes all of `G/routes/*` in W4F; W3B moves the services underneath (`news.py`, `fundamentals.py`, `portfolio.py`, …) into `market_data/feed/`. No task adds core routes for what only the gateway serves today: instruments resolve (G/routes/instruments.py:29), depth (depth.py:14), fundamentals (fundamentals.py:42,61), news (news.py:12), expired contracts (expired.py:24,36,48), batch quotes/history (quotes.py:26, history.py:41), brokers (health.py:56). Node routes #27, 29, 33, 36, 97-99 and agent tools `get_fundamentals`, `get_market_news`, `search_instruments` depend on them. W4A owns `interfaces/**` routes but has no such task.
2. **W4B's inputs have no producer.** `plan_position(candidate, …)` and `evaluate_gates(candidate, market)` take a `Candidate` and a `MarketView`. The code that builds them (port items 8, 9, 10: candidate import from bars, VWAP/ORB/pace/beta/tick/news evidence, heatmap sync) is ~1,000 lines with 6 test files and is in no workstream. Also missing from W4B "Produces": `cancel` (#66), the workspace projection, guardrails, journal analytics and day roll (item 7, routes #53-55).
3. **37 routes have no stated fate** (the N rows): research artifacts (6), scheduled runs (4), custom providers (4), pixel office (2), session goals (5), uploads (2), alpha catalog (3), market overview / heatmap / sentiment / global news / macro volatility (5), instruments resolve (1), expired contracts (3), rebalance and CSV export (2). All but `/uploads` have frontend callers. Each needs one word from the owner: port (where) or drop (then W4E removes the page).
4. **Options scope is wider than W4C T1.** Strategy compare, volatility surface and surface diagnostics (item 12, ~420 lines, routes #92-94) are not in the task or in `options.json`. And no workstream creates the `/options/*` routes in core: W4C owns `analytics/` only.
5. **Provider API keys.** Stored via the generic entity store under kind `settings` (S/settingsPersistence.ts:105). After W4F the only writer is gone; W4D T4 names no settings route or key store (routes #16-23).
6. **Agent tool parity.** 17 of 19 Node tools have no Python tool. W4D T2 ("port the Node tools that have no core equivalent") and W4D T5 (a different, plan-centred tool set) do not reconcile: say which of the 17 survive. `sync_datalake_gaps` is a write tool and §0.5 allows only `propose_*`.
7. **Agent sessions are two different stores.** Node chats live as `chat_session` entities; Python sessions are separate tables. Missing on the Python side: delete, rename, auto-title, cancel (#72-74, 77). No migration or "start empty" decision is recorded.
8. **Run history.** Node runs are memory-only and the UI lists them (#43-45). The experiment store (W3A T8) replaces it, but the run pages also read `/code`, `/pine`, `/factor`, `/attribution`, `/positions/sectors` (#46-50), which become 404: W4E has no task to remove those tabs.
9. **Dev and serve wiring.** No `server.proxy` exists in vite.config.ts and core has no static mount today (no `StaticFiles` in I/fastapi_app.py). W4F T1 covers serving `dist/`; nothing covers the dev loop or the SPA fallback for client routes.
10. **Error shape and SSE.** UI reads `{detail}` (BE/app.ts:102); core moves to `code/message/correlation_id` (W4A T4). Chat uses SSE per session (#78) while W4E T1 wants one stream connection: say whether agent events ride the WS envelope.
11. **Two frontend calls already point at nothing** (`/orders/confirm`, `/api/reports/:id`; see `routes-node.md`). The first is the agent order-confirm button. W1C T3 ("one confirm path") should include the client path.
12. **Fixture timing.** W0 T3 captures TypeScript outputs in wave 0; W1C T5/T6 then change `calculatePositionPlan` and the circuit mapping in wave 1. The 4a gate compares Python to the wave-0 values unless the fixtures are re-captured after W1C.

## Not checked

- No code was run: no `npm`, no tests, no server. The two dead frontend paths were found by reading, not by a request.
- `.env.example` and any `.env*` file (rule). README.md, index.html, LICENSE, postcss/tailwind configs not read.
- Route handler bodies were read in full for alpha, backtest, intraday and options; for market, portfolio, session and workspace only route lines, service calls and responses were read. Validation and status-code details there are unverified.
- Service internals (`marketData.ts`, `marketNews.ts`, `intradayEdge.ts`, `geminiAgent.ts`) were read by export list and call graph, not line by line. "Size" columns are spans, not logic counts.
- Python equivalents were matched by route path and function name. Behavioural equality (for example core breadth vs Node breadth, core screener vs Node screener) was not compared.
- Whether `analytics` has opening-range, volume-pace or beta under another name (searched `def (vwap|opening_range|beta|ols_beta)…` only).
- Test files under `T/` were mapped by filename, not opened.
- Frontend callers were found by string search for path literals in non-test `.ts`/`.tsx`; a path built from pieces would be missed.
- The design HTML (`docs/architecture-review/2026-12-11-refactor-design.html`) was not opened; the plan was the reference.
- The manifest was checked only for `vibe-trading/` rows, `gateway/src/tradex_gateway/routes/`, and the five outside files listed above.
