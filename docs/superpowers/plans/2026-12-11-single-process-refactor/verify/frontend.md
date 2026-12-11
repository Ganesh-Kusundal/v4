# Verify: frontend (`vibe-trading/frontend/**`) against the W4E / W4A plan

Scope: 157 source files (`.ts`/`.tsx`, incl. 3 ambient `.d.ts`), 102 test files + 2 test helpers, 12 locale JSON, `index.css`.
Method: static read + grep of the working tree on 2026-12-11. Nothing was run. Paths below are relative to `vibe-trading/frontend/` unless prefixed.
Note: there is no `src/` directory; `@/` aliases to `vibe-trading/frontend` (`vibe-trading/vite.config.ts:27`).

## File classes

Tags: **R** render-only / pure UI helper · **F** fetches (endpoints in "API surface") · **M** trading math in browser · **S** holds state that should be server state · **W** hand-declared wire types · **D** dead. A file can carry several tags; the first is the primary.

Counts by primary tag (hand-tallied from the tables, so ±2): R 94 · F 48 · M 8 · S 3 · W 3 · D 1 (=157). Any-tag: M 17 · S 10. Hand wire types: ~45 files declare 3 or more wire-shaped interfaces (top: `lib/api.ts` 152, `lib/intradayEdge.ts` 35, `lib/options.ts` 26).

### root, types, stores, hooks, i18n

| file | class | detail |
|---|---|---|
| main.tsx, router.tsx | R | router.tsx uses `sessionStorage` `vt-chunk-reload-path` (:7,:27-52) — chunk-reload guard, keep |
| desktop.d.ts, i18next.d.ts, vite-env.d.ts | R | ambient types |
| types/agent.ts | W | 6 agent stream/message types by hand |
| stores/agent.ts | S, W | zustand, in-memory: messages, tool calls, activity, swarmRuns, per-session message cache (:62-104). This is a hand-rolled reducer over the SSE stream — the W4E T2 reducer replaces it |
| stores/sessions.ts | F, S | `api.listSessions/renameSession/deleteSession` (:45,:73,:81); session list cached in zustand |
| hooks/useAnalysisState.ts | S | `sessionStorage` `vibe-analysis-v1:<key>` (:10,:19,:40); callers store server results, see "Browser storage" |
| hooks/useLiveQuotes.ts | F, W | the only `new WebSocket` (:155) → `/ws/ticks` (:146); sends `{op:"subscribe"/"unsubscribe", instruments, mode:"quote"}` (:134,:138) |
| hooks/useSSE.ts | F | the only `new EventSource` (:74) |
| hooks/useDarkMode.ts | R | `localStorage` `qa-theme` (:7) — theme, keep |
| hooks/useChartLifecycle.ts, useSmartPolling.ts | R | resize observer; polling timer |
| hooks/useLlmUsageCounter.ts | R | sums LLM token usage (not price/qty) |
| i18n/index.ts | R | `localStorage` `i18nextLng` (:40,:159-161) — language preference, keep (see note in "Browser storage") |

### lib

| file | class | detail |
|---|---|---|
| lib/api.ts | F, W | the shared client: `performRequest` (:27, one `fetch` at :43), `request` (:463), `requestValidated` (:496, zod schemas from `shared/schemas.ts`). 97 call expressions, 152 exported interfaces/types by hand |
| lib/apiAuth.ts | F, S | raw `fetch("/auth/sse-ticket")` (:51); API key in `localStorage` `vibe_trading_api_auth_key` (:3,:18-26). Global Constraints say no authentication → whole file goes with W4F auth deletion |
| lib/intradayEdge.ts | F, W, S | **no trading math**. 14 raw `fetch` sites (:351-551), 35 hand wire types (:1-328), `localStorage` workspace copy (:329,:581,:593), plus `formatInr`/`formatSignedInr`/`formatIndianNumber`/`getTodayIso` (:332-348) |
| lib/indicators.ts | M | `calcMA/EMA/BOLL/MACD/RSI/KDJ` (:3-91) |
| lib/tearsheet.ts | M, W | `normalizeEquitySeries`, `computeMonthlyReturns` (:106), `computeAnnualReturns` (:147), `computeTopDrawdowns` (:189), `toDrawdownZones` (:240); 5 exported types used by 4 chart components |
| lib/options.ts | W, M | 26 hand wire types; request builders; `bidAskSpreadPct` (:640-645, (ask-bid)/mid), `niceStrikeStep`/`roundToNiceStrike` (:474-483), `nearestStrikeIndex` (:648), `pctToFraction` (:404) |
| lib/positions.ts | M | `latestHoldingDate` gross exposure sum (:127), `aggregateWeights` (:174-194), `withCashSlice` (:212) — weight aggregation from a run's positions CSV |
| lib/liveIndices.ts | M | `overlayLiveIndex`: change% = (ltp - prevClose)/prevClose*100 (:46-52) |
| lib/surfaceDiagnostics.ts | W | 6 hand request/response types + request builder |
| lib/optionsExport.ts | R | CSV/JSON export of a server payoff response |
| lib/swarmStatus.ts | R (S) | client reducer over swarm SSE events (539 lines); becomes a stream reducer |
| lib/formatters.ts, pnl-colors.ts | R | number/percent formatting (x100 for display at formatters), sign→colour |
| lib/storage.ts | R | `safeGet/safeSet/safeRemove` localStorage wrappers (:7-25) |
| lib/attachments.ts, cadence.ts, chart-theme.ts, chatPrompt.ts, echarts.ts, escapeHtml.ts, markdown.ts, reasoningEffort.ts, runCards.ts, runReports.ts, swarmI18n.ts, theme-store.ts, tools.ts, utils.ts | R | UI helpers; `cadence.ts` does cron arithmetic, not trading |
| lib/openui/parseHybridMessage.ts, primitives.tsx, tradexLibrary.ts | R | agent-message widget registry |
| lib/openui/widgets/CandlestickWidget.tsx | F | raw `fetch("/api/market/candles?...")` (:140) |
| lib/openui/widgets/VolSurfaceWidget.tsx | F, M | `api.computeVolatilitySurface` (:171), `api.getOptionsChain` (:191); averages IV per strike/expiry (:44-89) |
| lib/openui/widgets/optionsPayoffCache.ts | F, S | `api.analyzeOptionsPayoff` (:199); module-level `Map` cache of payoff responses (:60-61) |
| lib/openui/widgets/BacktestSummaryWidget, GreeksWidget, OptionsChainWidget, OptionsPayoffWidget, WidgetShell (.tsx) | R | format only |

### pages

| file | class | detail |
|---|---|---|
| Agent.tsx | F, S | 12 api methods (sessions, goal, swarm, run preview, LLM settings) + SSE `api.sseUrl(sid,{replay:"active"})` (:743) |
| AlphaZoo.tsx | F | `api.listAlphas` (:132), alpha detail (:404); draft in `useAnalysisState("alpha-browse")` (:121, filters only) |
| BacktestingLab.tsx | F | `api.runBacktestSimulation` (:175); date-span validation arithmetic only (:165) |
| Compare.tsx | F, M | `listRuns` (:252), `getRun` (:272); metric deltas between two runs (:55) |
| Correlation.tsx | F, S | `getCorrelationAnalysis` (:57); server result kept in sessionStorage (:16-20) |
| Dashboard.tsx | F, M | `getMarketOverview` (:178), `listRuns` (:179), `getYahooQuote` (:270), `useLiveQuotes` (:146); holding weight% (:294), sum of unrealized PnL (:303) |
| Home.tsx, agentToolTimeline.ts | R | |
| IntradayEdge.tsx | F, S | 12 calls from `lib/intradayEdge` (:69-459); **browser copy wins on load**: local state is PUT to the server before the server copy is read (:86-96); day-roll archive built in the browser (:102-110) |
| OptionsLab.tsx | F, S | `analyzeOptionsPayoff` (:110); params, legs and server result in sessionStorage (:66-72) |
| PaperTrading.tsx | F | `paperApi.create` (:80), `.advance` (:103), `.list` (:118); builds `account_state`/`orders` in the form |
| PixelOffice.tsx, Reports.tsx, ResearchArtifacts.tsx, Runtime.tsx, Scheduled.tsx, Settings.tsx | F | see API surface; Runtime polls `getLiveStatus` (:51,:71); Reports sorts by return/sharpe (:291-294, ordering only) |
| Portfolio.tsx | F, M | 7 portfolio methods (:104-171); sum of unrealized PnL (:316), weight% (:429) |
| RunDetail.tsx | F, M | `getRun` (:199), `getRunCode` (:200), `getRunFactor` (:764); tearsheet computed in browser (:710-719); total trade PnL (:1029) |

### components

| file | class | detail |
|---|---|---|
| backtest/BacktestCharts.tsx | R | renders server curve/monthly returns |
| charts/CandlestickChart.tsx | M | calls all six `calc*` indicators (import :6); change/pct in tooltip (:229-230) |
| charts/FactorResearchPanel.tsx | M | `movingAverage` of IC series (:55-62) |
| charts/VolatilityTrendChart.tsx | F | `fetchMacroVolatility` (:62) |
| charts/AttributionTab.tsx | F | `api.getRunAttribution` (:188) |
| charts/AnnualReturnsChart, EquityChart, MonthlyReturnsHeatmap, TopDrawdownsPanel | R | import **types only** from `lib/tearsheet` |
| charts/ (other 13: AttributionCumulative, AttributionWaterfall, CorrelationMatrix, Distribution, MiniEquity, MonteCarloPaths, OptionsPayoff, OptionsScenarioMatrix, RegimeTimeline, RiskDrawdownPanel, RollingBetaAlpha, StrategyResearchDashboard, ValidationPanel, WalkForward) | R | x100 percent formatting and axis clamps only |
| chat/ (20 files) | R / F | F: Composer (`uploadFile` :176), GoalPanel (:82,:105), MessageBubble (`downloadGeneratedReport` :41), ModelRuntimeBar (:102,:196,:222), OrderProposalCard (`confirmOrderProposal` :37), RunCompleteCard (:40,:60), SwarmStatusCard (:200,:218,:295; also `localStorage` :186,:219). Other 13 are R |
| common/ConfirmDialog.tsx | D | no production importer: `grep -rn ConfirmDialog vibe-trading/frontend --include='*.ts*' \| grep -v __tests__` → only its own definition (:4,:25,:36); 1 test imports it |
| common/BrandMark, ErrorBoundary, RouteErrorBoundary, Skeleton | R | |
| dashboard/GlobalMarketNewsSection.tsx | F | `api.getGlobalMarketNews` (:157) |
| dashboard/MarketSentimentSidebar.tsx | F | `api.getMarketSentiment` (:99) |
| dashboard/IndexSparkline, IndicesPerformanceChart, SectorPerformanceChart, VolatilityRegimeChart | R | |
| intraday/LiveDeskView.tsx | M | **selection gates, score, direction, stop and target computed in the browser** (:170-202): liquidity/volatility/move/volume thresholds, `atrStep = max(0.5, atr14 \|\| lastPrice*0.015)`, stop = last ∓ atrStep, target = last ± 2·atrStep |
| intraday/WatchlistSizerTab.tsx | M | "2x SL" quantity: `floor(maxRiskAmount / (riskPerShare*2))` (:206-208); input clamps (:346-398) |
| intraday/IntradayChartSidecar.tsx | F, M | raw `fetch("/api/market/candles")` (:99); **aggregates ticks into the forming candle** (:161-185) |
| intraday/ProcessJournalTab.tsx | S, M | journal entries entered and signed in the browser (:72-100), stats; stored via the workspace blob/localStorage |
| layout/Layout.tsx | R | `localStorage` `qa-sidebar` (:36,:65,:71) — layout, keep |
| layout/ConnectionBanner, PageHelp, SidebarNavigation, ThemeToggle, navigation.ts | R | |
| options/OptionsChainTable.tsx | F, S | `api.getOptionsChain` (:156); chain data cached in sessionStorage (:141) |
| options/StrategyScenarioComparison, VolatilitySurfaceDiagnostics, VolatilitySurfaceGrid | F | `compareOptionsStrategies` (:72), `diagnoseVolatilitySurface` (:65), `computeVolatilitySurface` (:80) |
| options/GreeksCards, PayoffComparisons, StrategyBuilder | R | |
| portfolio/ConnectionCenter.tsx | F | 7 `/api/connections*` methods (:35-274) |
| portfolio/RebalanceProposal.tsx | F | `proposePortfolioRebalance` (:27) |
| portfolio/PortfolioCompatibilityBadge, PortfolioSourceEditor | R | |
| run/PositionsTab.tsx | F, M | `fetchRunSectorMap` (:231); uses `lib/positions` weight aggregation (:154) |
| run/LlmUsagePanel, RunCard | R | |
| settings/ChannelConfigPanel, ChannelSettings, CustomProviderManager, SoftwareUpdateSettings | F | channels (:428, :35), custom providers (:33-105), update check (:20) |
| settings/ModelPicker | R | |

## Exceptions

### "modify" in the manifest that should be delete, split, or re-scoped

| file | manifest | should be | why |
|---|---|---|---|
| components/common/ConfirmDialog.tsx (+ its test) | modify | delete | dead, see grep above |
| lib/apiAuth.ts (+ test) | modify | delete | API key in localStorage + SSE ticket; Global Constraints: no authentication; W4F deletes the server half |
| lib/liveIndices.ts | modify | delete or reduce to an id map | change% computed from ltp/prevClose (:46-52) |
| lib/positions.ts | modify | math out (weights, gross, cash slice) | :127, :174-212 |
| lib/options.ts | modify | types → generated; `bidAskSpreadPct` etc. → server (W4C) | :640-645 |
| components/intraday/LiveDeskView.tsx | modify | gate/score/stop/target block removed | :170-202 — this is exactly the "forbidden in frontend" list (gates, sizing) and is not named in W4E T3 |
| components/intraday/IntradayChartSidecar.tsx | modify | tick→candle merge removed | :161-185 ("aggregating ticks into candles" is forbidden by the design) |
| components/intraday/WatchlistSizerTab.tsx | modify | 2x-SL quantity removed | :206-208 |
| components/charts/CandlestickChart.tsx | modify | must change in the same commit as `lib/indicators.ts` deletion | sole production importer (:6) |
| lib/api.ts | modify | effectively delete: replaced by the generated client (W4E T1, T5) | 152 hand types, 97 calls |
| stores/agent.ts, lib/swarmStatus.ts | modify | replaced by per-stream reducers (T2) | hand-rolled reducers today |
| 19 unused `api.*` methods | — | delete | defined in `lib/api.ts`, no caller outside it: `getResearchRevision`:686, `getCorrelation`:698, `getCorrelationRegime`:702, `getPortfolioRefreshStatus`:714, `reconnectPortfolioSource`:715, `getPortfolioReconnectStatus`:717, `addGoalEvidence`:813, `listSwarmPresets`:833, `createSwarmRun`:834, `listSwarmRuns`:839, `swarmSseUrl`:841, `getAlphaReadiness`:892, `getHealth`:929, `searchInstruments`:930, `resolveInstrument`:935, `getFuturesChain`:947, `getExpiredOptions`:952, `getExpiredFutures`:957, `getExpiredCandles`:962 (tests not checked as callers) |

### The three "delete" files — every importer

Line numbers are the `from "..."` line (multi-line imports report the closing line).

**lib/indicators.ts** — safe once CandlestickChart renders server indicators.
- components/charts/CandlestickChart.tsx:6 — `calcMA, calcBOLL, calcMACD, calcRSI, calcKDJ, calcEMA`
- lib/__tests__/indicators.test.ts:1

**lib/tearsheet.ts** — needs server-provided monthly/annual returns and drawdown episodes on the run payload first; four components need the types re-homed (generated).
- pages/RunDetail.tsx:41 — the five functions (called at :710-719)
- components/charts/AnnualReturnsChart.tsx:3 — type `AnnualReturn`
- components/charts/TopDrawdownsPanel.tsx:2 — type `DrawdownEpisode`
- components/charts/EquityChart.tsx:8 — type `DrawdownZone`
- components/charts/MonthlyReturnsHeatmap.tsx:3 — types `AnnualReturn, MonthlyReturn`
- lib/__tests__/tearsheet.test.ts:8

**lib/intradayEdge.ts** — **not safe as a plain delete, and mislabelled.** The plan's T3 says "delete ... `lib/intradayEdge.ts` math"; this file has none (the math module of that name is `vibe-trading/backend/services/intradayEdge.ts`). The frontend file is the intraday API client, 35 wire types, the localStorage copy and INR formatters. 9 importers:
- pages/IntradayEdge.tsx:42 — all fetch/save/propose/confirm functions + types
- pages/Dashboard.tsx:40 — `formatInr` only
- components/intraday/LiveDeskView.tsx:25
- components/intraday/WatchlistSizerTab.tsx:22
- components/intraday/ProcessJournalTab.tsx:31
- components/intraday/IntradayChartSidecar.tsx:7 — `formatInr` only
- components/charts/VolatilityTrendChart.tsx:18 — `fetchMacroVolatility` + types
- components/intraday/__tests__/ProcessJournalTab.test.tsx:13
- components/intraday/__tests__/WatchlistSizerTab.test.tsx:14

Before deletion: move `formatInr*` to `lib/formatters.ts` (it already wraps `formatInrCurrency`), types to the generated client, fetches to the generated client, and drop the localStorage copy.

## API surface

### Raw vs shared client, and stream sites

- Shared client: `lib/api.ts` — one `fetch` at :43 inside `performRequest`; all `api.*`/`paperApi.*` go through it.
- Raw `fetch(` outside it: 17 sites — `lib/intradayEdge.ts` :351, :357, :365, :379, :450, :459, :468, :474, :491, :508, :523, :551 (the last serves 3 order endpoints); `lib/apiAuth.ts`:51; `components/intraday/IntradayChartSidecar.tsx`:99; `lib/openui/widgets/CandlestickWidget.tsx`:140. No axios, no XHR. The intraday raw fetches send **no auth header** (compare `authHeaders()` in api.ts).
- WebSocket: one open site, `hooks/useLiveQuotes.ts`:155 → `/ws/ticks` (:146). Consumers: `pages/Dashboard.tsx`:146, `pages/IntradayEdge.tsx`:406, `components/intraday/IntradayChartSidecar.tsx`:154.
- EventSource: one open site, `hooks/useSSE.ts`:74. Only caller: `pages/Agent.tsx`:267/:743 → `GET /sessions/{sid}/events?replay=active` (`lib/api.ts`:826-828). `swarmSseUrl` (`lib/api.ts`:841 → `/swarm/runs/{id}/events`) is defined but unused.
- So today: 2 stream transports + polling (`useSmartPolling` in IntradayEdge.tsx:413,:426 and IntradayChartSidecar.tsx:134; `setInterval` in Dashboard.tsx:156, Runtime.tsx:71, Scheduled.tsx:151). None carries the `{v, stream, seq, ...}` envelope.

### Endpoints (method path — defining site; P = Python route of the same purpose found, N = none found)

"Found" means a FastAPI decorator under `interfaces/src` or `gateway/src` with the same purpose; none of the P rows has the same path, so every call site changes either way.

| endpoint | site | Py | Python counterpart (if any) |
|---|---|---|---|
| GET, POST `/sessions` | api.ts:780-781 | P | `/api/agent/sessions` (routes/agent.py:163,174) |
| DELETE `/sessions/{id}` | api.ts:782 | P | agent.py:248 |
| PATCH `/sessions/{id}` (rename) | api.ts:783 | N | |
| POST `/sessions/{id}/title/auto` | api.ts:786 | N | |
| GET, POST `/sessions/{id}/messages` | api.ts:801, :799 | P | agent.py:179, :261 |
| POST `/sessions/{id}/cancel` | api.ts:800 | N | |
| GET `/sessions/{id}/events` (SSE) | api.ts:827 | P | agent.py:327 |
| GET, POST, PATCH `/sessions/{id}/goal`; POST `.../goal/evidence`; PATCH `.../goal/status` | api.ts:803-819 | N | 5 endpoints |
| GET `/swarm/presets`; GET, POST `/swarm/runs`; GET `/swarm/runs/{id}`; SSE `.../events`; POST `.../cancel`; POST `.../retry` | api.ts:833-845 | N | 7 endpoints |
| POST `/upload` | api.ts:521 | N | |
| POST `/auth/sse-ticket` | apiAuth.ts:51 | N | python `/auth` has login/logout/session only; all removed by W4F |
| GET `/runs` | api.ts:764 | N | only per-session `/api/agent/sessions/{id}/runs` (agent.py:354) |
| GET `/runs/{id}` | api.ts:772 | P | `/api/agent/runs/{run_id}` |
| GET `/runs/{id}/preview`, `/code`, `/factor`, `/attribution`, `/pine`, `/positions/sectors` | api.ts:775-779, :1689 | N | 6 endpoints |
| GET `/api/reports/{id}` | api.ts:63 | N | `/api/agent/reports` is list/create only |
| GET, POST `/scheduled-runs`; PATCH, DELETE `/scheduled-runs/{id}` | api.ts:789-798 | N | 4 endpoints |
| GET, PUT `/settings/llm`; POST `/settings/llm/models`, `/settings/llm/test` | api.ts:846-858 | N | `/api/agent/models` (GET) is the nearest |
| GET, POST `/settings/custom-providers`; POST `.../test`; POST `.../{id}/activate` | api.ts:863-876 | N | 4 endpoints |
| GET `/channels/status`, `/channels/config`; PUT `/channels/config/{name}` | api.ts:881-887 | N | 3 endpoints |
| GET `/alpha/readiness`, `/alpha/list`, `/alpha/{id}` | api.ts:892-903 | N | 3 endpoints |
| POST `/options/payoff`, `/options/strategy-compare`, `/options/volatility-surface`, `/options/volatility-surface/diagnostics` | api.ts:906-924 | N | W4C creates the math; no route is planned in W4C's block |
| GET `/options/chain` | api.ts:945 | P | `/option-chain/{underlying}` (routes/market_data.py:165), gateway `/v1/option-chain/{underlying}` |
| GET `/options/futures`, `/options/expired/options`, `/expired/futures`, `/expired/candles` | api.ts:950-965 | P | gateway `/v1/futures/...`, `/v1/expired/*` (unused by UI) |
| GET `/api/system/update` | api.ts:625 | N | |
| GET `/api/pixel-office`; POST `/api/pixel-office/actions` | api.ts:668-670 | N | |
| GET `/api/market/overview` | api.ts:632 | N | |
| GET `/api/market/quote` | api.ts:637 | P | gateway `/v1/quote/{id}`, `/quotes/{exchange}:{symbol}` |
| GET `/api/market/sentiment` | api.ts:649 | N | |
| GET `/api/market/global-news` | api.ts:660 | P | gateway `/v1/news` (shape not compared) |
| GET `/api/market/candles` | IntradayChartSidecar.tsx:99; CandlestickWidget.tsx:140 | P | `/api/charts/history/{exchange}:{symbol}` (chart.py:478), `POST /api/lake/candles` |
| GET `/api/market/indian-heatmap` | intradayEdge.ts:450 | N | |
| GET `/api/market/indian-screener` | intradayEdge.ts:474 | P | `POST /api/lake/intraday-screener`, `POST /api/charts/scanner/run` |
| POST `/api/backtest/simulate` | api.ts:663 | P | `POST /api/charts/backtest` (chart.py:1020), `POST /api/lake/simulate` (to be deleted by W4A T6) |
| GET, POST `/api/research-artifacts`; GET `.../{id}`, `.../revision/{id}`, `.../{id}/compare`, `.../{id}/export` (2 forms) | api.ts:678-695 | N | 6 endpoints |
| GET `/correlation/analysis` | api.ts:697 | P | `POST /api/lake/correlation` (lake_simulator.py; regime part not found) |
| GET `/correlation`, `/correlation/regime` | api.ts:700-704 | P/N | unused by UI |
| GET `/api/portfolio` | api.ts:708 | P | gateway `/v1/portfolio`, `/positions`, `/holdings` |
| GET `/api/portfolio/analysis-context`, `/refresh-status`, `/reconnect-status`, `/history`, `/export.csv`; POST `/refresh`, `/sources/{id}/reconnect`, `/rebalance`; GET, PUT `/settings` | api.ts:712-760 | N | 10 endpoints |
| GET, POST `/api/connections`; PUT `.../{id}/endpoint`; POST `.../{id}/check`; GET `.../{id}/accounts`; PUT `.../{id}/account`; DELETE `.../{id}` | api.ts:725-752 | N | 7 endpoints |
| GET, POST `/api/paper-accounts`; POST `.../{id}/advance`; GET `.../{id}/history` | api.ts:2128-2133 | N | 4 endpoints |
| GET `/api/health` | api.ts:929 | P | `/health` (unused by UI) |
| GET `/api/instruments/search`, `/resolve` | api.ts:933-938 | P | gateway `/v1/instruments/*` (unused by UI) |
| GET `/live/status` | api.ts:970 | N | nearest: `/v1/brokers`, `/health/ready`, `/api/charts/safety` |
| POST `/orders/confirm` | api.ts:972 | N | Python has `POST /orders`, `/orders/bracket` (orders.py:403,:410); W4B `desk.confirm` is the planned home |
| GET, PUT `/api/intraday/state`; POST `/api/intraday/demo` | intradayEdge.ts:357-379 | N | workspace blob store exists server-side, no route of this shape |
| GET `/api/intraday/macro-volatility`; POST `/api/intraday/sync-heatmap` | intradayEdge.ts:351, :459 | N | |
| GET `/api/intraday/breadth` | intradayEdge.ts:468 | P | `POST /api/lake/breadth` |
| POST `/api/intraday/candidates/from-symbol`, `/candidates/{id}/refresh`, `/candidates/refresh` | intradayEdge.ts:491-523 | N | 3 endpoints |
| POST `/api/intraday/orders/propose`, `/confirm`, `/cancel` | intradayEdge.ts:564-576 | N | W4B `propose`/`confirm`; no cancel in W4B's "Produces" |
| WS `/ws/ticks` | useLiveQuotes.ts:146 | P | gateway `/v1/stream`, interfaces `/ws/stream` |

Totals: about 122 distinct method+path pairs; **about 97 have no Python counterpart found (N)**, about 25 have a same-purpose Python route under a different path. Of the N set, the largest groups are agent workspace features (goal, swarm, scheduled runs, channels, settings, research artifacts, alpha, pixel office: ~45) and portfolio/connections/paper accounts (~21). W4D T2 ("port the Node tools that have no core equivalent") and W4B cover a small part of this; no workstream block names the rest.

## Browser storage

| site | store / key | content | verdict |
|---|---|---|---|
| hooks/useDarkMode.ts:7,:19,:74,:92,:94 (also boot script in `vibe-trading/index.html`) | localStorage `qa-theme` | theme | keep |
| components/layout/Layout.tsx:36,:65,:71 | localStorage `qa-sidebar` | sidebar collapsed | keep (layout) |
| i18n/index.ts:40,:127,:131,:159-161 | localStorage `i18nextLng` | language | keep — but T4 says "theme and layout only"; the rule needs to name language or the lint will flag it |
| router.tsx:7,:27,:42,:51-52 | sessionStorage `vt-chunk-reload-path` | reload-loop guard | keep — same wording problem |
| lib/apiAuth.ts:3,:18,:24,:26 | localStorage `vibe_trading_api_auth_key` | API key (secret) | delete with auth |
| lib/intradayEdge.ts:329,:581,:593; written at pages/IntradayEdge.tsx:96,:114,:124,:255 | localStorage `vibe-trading:intraday-edge:v2` | full `IntradayEdgeState`: trading day, candidates with position plans, journal entries, archived days | **move to server**; today the browser copy overwrites the server on load (IntradayEdge.tsx:90-93) |
| components/chat/SwarmStatusCard.tsx:183,:186,:219 | localStorage `swarm-continuation:<runId>` | id of the retry run | move to server (run linkage) |
| hooks/useAnalysisState.ts:10,:19,:40 | sessionStorage `vibe-analysis-v1:<key>` | per caller, below | |
| ↳ pages/Correlation.tsx:16 | key `correlation` | inputs + full `CorrelationAnalysisResponse` | inputs keep-ish (layout); result is server data → drop |
| ↳ pages/OptionsLab.tsx:66 | key `options` | params, legs, payoff response, alternatives | result → drop; legs are user intent |
| ↳ components/options/OptionsChainTable.tsx:141 | key `options-chain` | ticker + whole option chain + fetchedAt | market data → drop |
| ↳ pages/AlphaZoo.tsx:121 | key `alpha-browse` | filters, selection | keep (view state) |
| lib/storage.ts:7-25 | wrapper | — | keep |

No IndexedDB, no cookies, no zustand `persist`. In-memory state that mirrors the server: `stores/agent.ts`, `stores/sessions.ts`, `lib/openui/widgets/optionsPayoffCache.ts`:60-61.

## Browser math

Grep heuristic (script, not committed): a non-comment line containing a field word (`price|qty|quantity|pnl|ltp|close|open|high|low|fee|entry|stop|target|strike|premium|equity|capital|drawdown|return|volume|spot|iv|weight|risk|...`) and an arithmetic form (`a * b`, `a / b`, ` + `, ` - `, `Math.*`, `.reduce(`, `+=`). 68 files match at least once; most hits are `x * 100` percent formatting, sort comparators and layout clamps. Hit count per file, with the lines that are real trading math:

| hits | file | real math (samples) |
|---|---|---|
| 16 | lib/options.ts | :640-645 spread % of mid; :474-483 strike rounding; :404-409 pct↔fraction |
| 14 | components/intraday/LiveDeskView.tsx | :170-202 gates, score, ATR stop/target |
| 13 | pages/Runtime.tsx | none (time deltas :586-603) |
| 11 | components/run/PositionsTab.tsx | :154 slice size = \|weight\| |
| 9 | components/intraday/WatchlistSizerTab.tsx | :206-208 2x-SL distance and quantity |
| 8 | lib/positions.ts | :127 gross exposure; :182-194 weight aggregation |
| 7 | lib/openui/widgets/VolSurfaceWidget.tsx | :44-89 mean IV per cell; :97 nearest strikes to spot |
| 6 | components/charts/FactorResearchPanel.tsx | :55-62 moving average |
| 6 | pages/RunDetail.tsx | :710-719 tearsheet; :1029 sum of trade PnL |
| 5 | components/charts/CandlestickChart.tsx | :229-230 bar change and %; indicator calls |
| 5 | lib/tearsheet.ts | :135 monthly return = end/base − 1; :170 annual; :189-240 drawdowns |
| 5 | components/options/OptionsChainTable.tsx | :47 rows nearest ATM |
| 4 | lib/indicators.ts | whole file |
| 4 | pages/Dashboard.tsx | :294 weight %; :303 Σ unrealized PnL |
| 4 | pages/Portfolio.tsx | :316 Σ unrealized PnL; :429 weight % |
| 3 | components/intraday/IntradayChartSidecar.tsx | :177-179 high/low/close from ltp |
| 3 | components/intraday/ProcessJournalTab.tsx | :78-83 sign of entered PnL |
| 2 | lib/liveIndices.ts | :49-51 change % |
| 2 | pages/Compare.tsx | :55 delta between runs |
| 14 | lib/api.ts | none (false positives: query strings) |
| ≤5 each | 48 other files | formatting / layout only on the lines sampled |

Lint-rule consequences (T5): (a) a naive "no arithmetic on price/qty identifiers" rule flags percent formatting (`value * 100`), `Math.abs` for sign display, and sort comparators (`a.strike - b.strike`) in ~40 render files — the rule needs an allowlist (a formatter module, comparators) or those must move server-side as preformatted values; (b) the heavy math sits behind names the rule would not match on field names alone (`atrStep`, `gross`, `ivSum`), so the rule should key on the generated wire types' numeric fields, not on identifier spelling.

## Replay UI

- **There is no replay UI in the frontend.** `grep -i replay` over non-test source hits only the agent SSE resume flag: `lib/api.ts`:826-828 (`?replay=active`), `pages/Agent.tsx`:743 and comments, `hooks/useLlmUsageCounter.ts`:8. No component sends `replay_start/pause/resume/speed/stop`, opens `/ws/stream`, or holds a run-clock. W4E T6 ("replay controls send clock commands with a run id") is a new build, not a modification, and the manifest has no "create" rows for it.
- Backtest: `pages/BacktestingLab.tsx`:175 → `api.runBacktestSimulation` → `POST /api/backtest/simulate` (`lib/api.ts`:662-667). Body = `BacktestSimulationParams` (`lib/api.ts`:2327-2345): symbol, strategy id, lookback_days or start/end date, initial_capital, fast/slow period, RSI bounds, bollinger_std, position_size_pct, stop_loss_pct, take_profit_pct, commission_bps, slippage_bps, risk_free_rate_pct. Synchronous: the response carries params, curve, metrics, monthly returns; rendered by `components/backtest/BacktestCharts.tsx`. No run id, no 202 (W4A T5 changes this contract).
- Agent-produced runs: `pages/RunDetail.tsx` (`GET /runs/{id}`, `/code`, `/factor`, `/attribution`, `/positions/sectors`), `pages/Compare.tsx`, `pages/Reports.tsx` (`GET /runs`), `components/chat/RunCompleteCard.tsx` (`/runs/{id}/preview`, `/pine`). Metrics come from the server; monthly/annual/drawdown tables are recomputed in the browser from the equity curve.
- Paper "advance" is the nearest thing to a clock command: `pages/PaperTrading.tsx`:103 → `POST /api/paper-accounts/{id}/advance` with `{expected_revision, to_date, strategy_path | orders}`; create at :80 with `{label, market, start, account_state:{cash, positions}}`.
- Order flow: intraday `propose → confirm → cancel` by `candidateId`/`token` (`lib/intradayEdge.ts`:563-577, `pages/IntradayEdge.tsx`:291-315); agent proposal confirm by token (`components/chat/OrderProposalCard.tsx`:37 → `POST /orders/confirm`). The browser never builds an order request directly.

## Tests

102 test files (vitest, `.test.ts(x)`), helpers `tests/setup.ts`, `tests/helpers/factories.ts`. By area: chat 19, pages 21, lib 24 (+1 openui), charts 6, options 6, settings 4, hooks 4, stores 4, common 3, layout 3, intraday 2, portfolio 1, run 1, i18n 1, root 1 (`__tests__/viteProxy.test.ts`).

Break when the three files are deleted:
- `lib/__tests__/indicators.test.ts` — delete with the file.
- `lib/__tests__/tearsheet.test.ts` — delete with the file.
- `pages/__tests__/RunDetailDrawdowns.test.tsx`, `RunDetail.test.tsx`, `RunDetail.usage.test.tsx` — render RunDetail, which imports tearsheet (:41); the drawdowns test asserts browser-computed episodes and must be rewritten against server values.
- `components/intraday/__tests__/ProcessJournalTab.test.tsx`:13 and `WatchlistSizerTab.test.tsx`:14 — import types/helpers from `lib/intradayEdge`.

Break when the client is replaced (T1) or auth goes: `lib/__tests__/api.test.ts`, `api.contract.test.ts`, `apiAuth.test.ts`, `surfaceDiagnosticsApi.test.ts`, `researchArtifactExport.test.ts`, `hooks/__tests__/useSSE.test.ts`, `__tests__/viteProxy.test.ts`, and every page/component test that mocks `@/lib/api` (most of pages/ and settings/, portfolio/, options/).
Break when other math moves: `lib/__tests__/liveIndices.test.ts`, `positions.test.ts`, `options.test.ts`, `volatilitySurfaceCoverage.test.ts`, `components/run/__tests__/PositionsTab.test.tsx`, `components/charts/__tests__/FactorResearchPanel.test.tsx`.
Break when stores become reducers (T2): the 4 `stores/__tests__/*`, 5 `pages/__tests__/Agent*.test.tsx`, `lib/__tests__/swarmStatus*.test.ts`.
No test covers: `hooks/useLiveQuotes.ts`, `pages/IntradayEdge.tsx`, `pages/BacktestingLab.tsx`, `pages/Dashboard.tsx`, `components/intraday/LiveDeskView.tsx`, `IntradayChartSidecar.tsx`, `components/charts/CandlestickChart.tsx` (importer scan found no test importing them) — the files with the most browser math and the only socket are the untested ones.

## Not checked

- Nothing was executed: no `npm`, no vitest, no type-check, no build. Test counts are file counts, not test-function counts.
- Python counterparts were matched by route decorator grep and purpose, not by comparing request/response shapes; a "P" row is not a claim of contract parity. The Node side was only sampled to confirm routes exist; which Node routes proxy to Python was not traced. Compare with `verify/routes-python.md`.
- Call-site lines for chained multi-line calls (`api\n.method(`) are the method line, found by regex; the "unused api methods" list ignores test callers and string-built access.
- The math list is a regex heuristic over single lines; multi-line expressions and math hidden in helpers with neutral names can be missed. Files below 6 hits were sampled, not read in full.
- "Render-only" for the ~94 R files rests on grep (no fetch, no storage, no flagged math) plus spot reads, not a full read of each file.
- `vibe-trading/shared/**` (6 files, W4A/W4E) was only used for import resolution; `shared/schemas.ts` zod schemas and `shared/format.ts` were not classified.
- `vibe-trading/index.html` boot script, `public/`, `dist/`, locale JSON content, `index.css`, `.env*` were not read.
- The design HTML was only grepped for the frontend lines; the full frontend section was not read end to end.
- Manifest row count for this directory is 274 (271 modify, 3 delete); the per-file match between the manifest and the tree was not diffed.
