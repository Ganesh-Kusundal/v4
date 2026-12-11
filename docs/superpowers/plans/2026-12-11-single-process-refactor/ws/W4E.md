# W4E — UI as a projection (wave 4b)

Consolidated from: master plan §0.3, §0.4, §0.5, §2, §4, §5 (W4E); `corrections.md` Part 1 (C7, rows W4E T4/T5/T6/T9, D1) and Part 2 (R5, R6, D8, D10, D11); `review.md` A–D; `verify/frontend.md`, `verify/routes-node.md`, `verify/node-backend.md`, `verify/tests.md`; `file-manifest.csv`. Later source wins. Paths without a prefix are under `vibe-trading/frontend/`. `BE/` = `vibe-trading/backend/`.

## 1. Goal and wave

The UI renders server state and sends commands; it computes no trading value and keeps no trading state. Every call goes through the client generated from the core schema, every live update through one event stream, and the pages whose routes decision D1 drops are removed.

- **Wave:** 4b, alone. **Depends on:** W4A (schema, generated client, routes), W4B (desk), W4C (options), W4D (agent), W3D (envelope and stream), W1E T10 (`/safety`).
- **Merges after** the whole of 4a (order W4C, W4B, W4D, W4A). **Merges before** W4F (4c), which deletes what the UI still reads until this lands.
- **Live trading (R6):** core live orders allowed at a tag; the Node desk stays paper-only until the 4c gate.

## 2. Files

280 manifest rows name W4E: 277 modify, 3 delete.

| Directory | Rows | Owners |
|---|---|---|
| `vibe-trading/frontend/` root | 6 modify | W4E |
| `__tests__/` | 1 modify | W4E |
| `components/` | 127 modify, 1 delete | W4E |
| `hooks/` | 11 modify | W4E |
| `i18n/` | 14 modify | W4E |
| `lib/` | 61 modify, 2 delete, 1 shared | W4E; `lib/api.ts` is W1C then W4E |
| `pages/` | 40 modify, 1 shared | W4E; `pages/IntradayEdge.tsx` is W1C then W4E |
| `stores/` | 6 modify | W4E |
| `tests/`, `types/` | 2, 1 modify | W4E |
| `vibe-trading/shared/` | 6 modify | W4A (4a) then W4E (4b), all six |

Listed individually:

- **delete (manifest):** `components/common/ConfirmDialog.tsx`, `lib/indicators.ts`, `lib/tearsheet.ts`.
- **shared, W1C then W4E:** `lib/api.ts` (C9 confirm path fixed in wave 1), `pages/IntradayEdge.tsx` (C8 server-copy-wins fixed in wave 1).
- **shared, W4A then W4E:** `shared/format.ts`, `shared/marketView.ts`, `shared/openuiSpec.ts`, `shared/provenance.ts`, `shared/schemas.ts`, `shared/symbols.ts`.
- **modify, not delete (C7):** `lib/intradayEdge.ts`.

New directories: none granted in `check_ownership.py`. New files (replay/run UI, halt control, reducers, lint config) go inside directories W4E already owns. `shared/generated/` is created by W4A.

### File classes and the action each needs (from `verify/frontend.md`)

R = render only, F = fetches, M = trading math, S = holds server state, W = hand wire types, D = dead.

| Directory / file | Class | Action |
|---|---|---|
| **root** `main.tsx`, `router.tsx`, 3 `.d.ts` | R | keep; `router.tsx` session key `vt-chunk-reload-path` stays; remove routes of dropped pages (task 10) |
| **types** `types/agent.ts` | W | replace by generated types (task 1) |
| **stores** `stores/agent.ts` | S, W | replace by the agent stream reducer (task 3) |
| `stores/sessions.ts` | F, S | calls move to the generated client (task 2) |
| **hooks** `useLiveQuotes.ts` | F, W | the only socket; move from `/ws/ticks` to the core stream and its envelope (tasks 1, 3) |
| `useSSE.ts` | F | the only `EventSource`; fate follows open question 1 |
| `useAnalysisState.ts` | S | keep for view state only; callers stop storing server results (task 5) |
| `useDarkMode.ts`, `useChartLifecycle.ts`, `useSmartPolling.ts`, `useLlmUsageCounter.ts` | R | keep; `qa-theme` stays |
| **i18n** `i18n/index.ts` + locales | R | keep; `i18nextLng` stays; drop strings of removed pages |
| **lib** `api.ts` | F, W | 152 hand types and 97 calls replaced by the generated client; delete 19 unused methods (tasks 1, 2, 11) |
| `apiAuth.ts` | F, S | remove the ticket flow and the stored API key (tasks 1, 5); manifest says modify, verify says delete: open question 3 |
| `intradayEdge.ts` | F, W, S | modify: 14 fetch sites to the generated client, 35 types to generated, `formatInr*` to `lib/formatters.ts`, drop the local workspace copy (tasks 1, 2, 5) |
| `indicators.ts` | M | delete with its only importer change, `components/charts/CandlestickChart.tsx:6` (task 4) |
| `tearsheet.ts` | M, W | delete after the run payload carries monthly/annual returns and drawdown episodes (task 4; open question 2) |
| `options.ts` | W, M | types to generated; `bidAskSpreadPct`, strike rounding, pct helpers to server values (task 4) |
| `positions.ts`, `liveIndices.ts` | M | math out; server sends weights, gross, change % (task 4) |
| `surfaceDiagnostics.ts` | W | types to generated |
| `swarmStatus.ts` | R (S) | delete with the swarm screens (task 10) |
| `optionsExport.ts`, `formatters.ts`, `pnl-colors.ts`, `storage.ts`, 14 UI helpers | R | keep; `formatters.ts` becomes the display-formatting module the lint allows (task 6) |
| `openui/parseHybridMessage.ts`, `primitives.tsx`, `tradexLibrary.ts`, 5 render widgets | R | keep |
| `openui/widgets/CandlestickWidget.tsx` | F | raw fetch at `:140` to the generated client (task 1) |
| `openui/widgets/VolSurfaceWidget.tsx` | F, M | IV averaging `:44-89` to server (task 4) |
| `openui/widgets/optionsPayoffCache.ts` | F, S | drop the module cache (task 5) |
| **pages** `Agent.tsx` | F, S | generated client; goal and swarm panels removed (tasks 2, 10) |
| `IntradayEdge.tsx` | F, S | desk calls to W4B routes; browser day-roll archive `:102-110` removed (tasks 2, 5) |
| `Dashboard.tsx`, `Portfolio.tsx`, `Compare.tsx`, `RunDetail.tsx` | F, M | rewire; sums, weights, deltas, tearsheet come from the server (tasks 2, 4) |
| `Correlation.tsx`, `OptionsLab.tsx` | F, S | rewire; stop caching server results (tasks 2, 5) |
| `BacktestingLab.tsx` | F | rewire to the 202 + run id contract (tasks 2, 7) |
| `Reports.tsx`, `ResearchArtifacts.tsx`, `Runtime.tsx`, `Settings.tsx` | F | rewire (task 2) |
| `AlphaZoo.tsx`, `PixelOffice.tsx`, `Scheduled.tsx`, `PaperTrading.tsx` | F | remove: routes dropped (task 10) |
| `Home.tsx`, `agentToolTimeline.ts` | R | keep |
| **components** `backtest/BacktestCharts.tsx` | R | keep |
| `charts/CandlestickChart.tsx` | M | render server indicators; tooltip change/% from server (task 4) |
| `charts/FactorResearchPanel.tsx` | M | moving average `:55-62` out (task 4) |
| `charts/VolatilityTrendChart.tsx` | F | remove: macro-volatility route dropped (task 10) |
| `charts/AttributionTab.tsx` | F | remove: `/runs/:id/attribution` dropped (task 10) |
| `charts/AnnualReturnsChart`, `EquityChart`, `MonthlyReturnsHeatmap`, `TopDrawdownsPanel` | R | re-home the tearsheet types to generated (task 4) |
| `charts/` other 13 | R | keep |
| `chat/` 13 render files | R | keep |
| `chat/Composer.tsx` | F | remove upload (task 10) |
| `chat/GoalPanel.tsx`, `chat/SwarmStatusCard.tsx` | F | remove (task 10); drops the `swarm-continuation:*` key |
| `chat/MessageBubble.tsx` | F | fix the dead `GET /api/reports/:id` call (task 2) |
| `chat/ModelRuntimeBar.tsx`, `OrderProposalCard.tsx`, `RunCompleteCard.tsx` | F | rewire; `/pine` preview link removed (tasks 2, 10) |
| `common/ConfirmDialog.tsx` + test | D | delete (task 11) |
| `common/` other 4 | R | keep |
| `dashboard/GlobalMarketNewsSection.tsx` | F | rewire to the ported news route (task 2) |
| `dashboard/MarketSentimentSidebar.tsx` | F | remove: sentiment dropped (task 10) |
| `dashboard/` other 4 | R | keep |
| `intraday/LiveDeskView.tsx` | M | remove gates, score, stop, target `:170-202`; render desk values (task 4) |
| `intraday/WatchlistSizerTab.tsx` | M | remove 2x-SL size `:206-208` (task 4) |
| `intraday/IntradayChartSidecar.tsx` | F, M | raw fetch `:99` to generated; forming candle `:161-185` from the stream (tasks 1, 3, 4) |
| `intraday/ProcessJournalTab.tsx` | S, M | entries and stats come from the desk projection (tasks 2, 5) |
| `layout/Layout.tsx` + 5 | R | keep; `qa-sidebar` stays; navigation loses dropped pages |
| `options/OptionsChainTable.tsx` | F, S | rewire; stop caching the chain (tasks 2, 5) |
| `options/StrategyScenarioComparison`, `VolatilitySurfaceDiagnostics`, `VolatilitySurfaceGrid` | F | rewire to W4A T7 options routes (task 2) |
| `options/` other 3 | R | keep |
| `portfolio/ConnectionCenter.tsx`, `RebalanceProposal.tsx` | F | remove (task 10) |
| `portfolio/` other 2 | R | keep, unless only used by removed screens |
| `run/PositionsTab.tsx` | F, M | sector map route dropped; weights from server (tasks 4, 10) |
| `run/LlmUsagePanel`, `RunCard` | R | keep |
| `settings/ChannelConfigPanel`, `ChannelSettings`, `CustomProviderManager`, `SoftwareUpdateSettings` | F | remove (task 10) |
| `settings/ModelPicker` | R | keep |
| **shared** `schemas.ts` | W | replaced by the generated client (W4A T3); zod runtime checks: open question 5 |
| `provenance.ts` | W | type from generated; mapping function dies with the backend |
| `format.ts`, `symbols.ts` | R | keep; source-label strings should come from the schema |
| `marketView.ts` | M | `rankSectorExtremes` becomes a server value (task 4) |
| `openuiSpec.ts` | — | no frontend importer; agent prompt text: open question 6 |

## 3. Consumes / Produces

**Consumes**
- `contracts/schema.json` and `vibe-trading/shared/generated/api.ts` (W4A T2, T3). Error body `code`, `message`, `correlation_id` (W4A T4, registered by INT); the UI reads `{detail}` today.
- `Envelope(v, stream, seq, type, ts_event, ts_emit, source, payload)`; socket `/stream?stream=<id>&from_seq=<n>`; `GET /snapshot?stream=<id>`; `POST /runs`, `POST /runs/{id}/clock`; day-state and job-status queries and the replay stop command (W3D).
- `GET /safety`, `POST /safety/kill-switch` (trip, reset), `POST /safety/live-orders` (arm, disarm) (W1E T10).
- Desk routes written by W4A T7 over `plan_position`, `evaluate_gates`, `propose(candidate_id) -> Proposal`, `confirm(proposal_id) -> OrderReceipt`, `cancel`, workspace projection, guardrails, journal analytics, day roll (W4B T1–T5).
- `/options/*` routes (W4A T7 over W4C); D1 ports (W4A T8, W3B T10); research routes returning 202 + run id and taking a `PlanSpec` (W4A T5); agent routes and response models (W4D).

**Produces**
- One generated client, one stream connection, `reduce(state, envelope)` per stream.
- Pages that render server values only; browser storage holding theme, layout and language only.
- A halt control, a replay/run UI, the research journey screens.
- A lint rule and its config with a reason per exception.

## 4. Tasks

1. **One generated client and one stream connection.** Replace `lib/api.ts` `performRequest` and the 17 raw `fetch(` sites (`lib/intradayEdge.ts` ×12, `lib/apiAuth.ts:51`, `components/intraday/IntradayChartSidecar.tsx:99`, `lib/openui/widgets/CandlestickWidget.tsx:140`) with the generated client. Replace `/ws/ticks` in `hooks/useLiveQuotes.ts` with the core stream. Read the new error shape. Files: `lib/**`, `hooks/**`, `types/agent.ts`, `shared/schemas.ts`. Test: none named in the sources; proof is no `fetch(`, `WebSocket` or `EventSource` outside the client and stream modules, and `lib/__tests__/api*.test.ts` rewritten against the generated client. [plan W4E T1; corr W4E T9]
2. **Rewire every endpoint.** Apply the route table below to each caller: about 97 of 122 endpoints exist only in the Node backend, about 25 have a core route under another path. Includes the dead `GET /api/reports/:id` call (`lib/api.ts:63`, `chat/MessageBubble.tsx:41`). Files: `lib/api.ts`, `lib/intradayEdge.ts`, `stores/sessions.ts`, all F-class pages and components. Test: none named; proof is that every remaining call resolves to a path in `contracts/schema.json`. [corr W4E T9; D1; `verify/routes-node.md`]
3. **Reducers on the event stream.** `reduce(state, envelope)` per stream, replacing `stores/agent.ts` and the socket handling in `useLiveQuotes.ts`; the forming candle comes from stream events. Files: `stores/**`, `hooks/**`, `intraday/IntradayChartSidecar.tsx`. Test: reducer tests replay a recorded stream (this is half of the 4b gate). [plan W4E T2]
4. **Remove browser math (C7).** `intraday/LiveDeskView.tsx:170-202`, `intraday/IntradayChartSidecar.tsx:161-185`, `intraday/WatchlistSizerTab.tsx:206-208`, `lib/indicators.ts` (delete, with `charts/CandlestickChart.tsx`), `lib/tearsheet.ts` (delete, see open question 2), `lib/positions.ts:127,174-212`, `lib/liveIndices.ts:46-52`, `lib/options.ts:640-645,474-483,404-409`, `openui/widgets/VolSurfaceWidget.tsx:44-89`, `charts/FactorResearchPanel.tsx:55-62`, `pages/RunDetail.tsx:710-719,1029`, `pages/Dashboard.tsx:294,303`, `pages/Portfolio.tsx:316,429`, `pages/Compare.tsx:55`, `run/PositionsTab.tsx:154`, `shared/marketView.ts`. Delete `lib/__tests__/indicators.test.ts` and `tearsheet.test.ts` with their files; rewrite `pages/__tests__/RunDetailDrawdowns.test.tsx` against server values. Test: none named; proof is the task 6 lint. [plan W4E T3; corr C7; 0009 A6]
5. **Server state out of browser storage.** Storage holds presentation preferences only: `qa-theme`, `qa-sidebar`, `i18nextLng`, `vt-chunk-reload-path`, and view filters such as `alpha-browse` if its page survives. Remove `vibe_trading_api_auth_key`, `vibe-trading:intraday-edge:v2`, `swarm-continuation:*`, the server results under `vibe-analysis-v1:*` (`correlation`, `options`, `options-chain`), and the `optionsPayoffCache` map. Test: none named; proof is a grep of storage calls against that key list. [plan W4E T4; corr W4E T4]
6. **Lint.** No arithmetic outside the display-formatting module; no hand-declared wire types. Exceptions are listed in the lint config with a reason each. The rule keys on the numeric fields of generated wire types, not on identifier names. Files: lint config under `vibe-trading/frontend/` (see open question 7 for a root-level config). Test: the lint run itself (the other half of the 4b gate). [plan W4E T5; corr W4E T5]
7. **Replay and run UI (new build).** No replay UI exists today. Controls send `POST /runs` and `POST /runs/{id}/clock` with a run id, use W3D's stop command, and render through the same reducer as live. `BacktestingLab.tsx` moves from one synchronous call to 202 + run id. Test: none named; proof is a recorded replay stream rendered by the task 3 reducer tests. [plan W4E T6; corr W4E T6]
8. **Research journey.** Build a plan stage by stage: screen, backtest, walk-forward, result. It takes a `PlanSpec`; all values come from the server; results show the path (`screened` or `backtested`) and the fill model. It does not wait for wave 6. Test: reducer tests on a recorded stream. [plan §0.3 W4E T7; §0.4 T7 extended; 0008 T25; D8]
9. **Halt control.** Render kill-switch and live-arm state from `GET /safety`; trip, reset, arm and disarm send the two `POST /safety/*` commands. Replaces the Node `global_halted`. No local halt state. Test: none named; proof is the component rendering recorded `GET /safety` payloads. [R5; review D8]
10. **Drop the screens whose routes are dropped.** Pages: `AlphaZoo`, `PixelOffice`, `Scheduled`, `PaperTrading`. Components: `chat/GoalPanel`, `chat/SwarmStatusCard` (+ `lib/swarmStatus.ts`, `lib/swarmI18n.ts`), upload in `chat/Composer`, `settings/CustomProviderManager`, `ChannelConfigPanel`, `ChannelSettings`, `SoftwareUpdateSettings`, `portfolio/ConnectionCenter`, `portfolio/RebalanceProposal`, `dashboard/MarketSentimentSidebar`, `charts/VolatilityTrendChart`. Run-page tabs for `/code`, `/pine`, `/factor`, `/attribution`, `/positions/sectors`. Remove their routes, navigation entries, locale strings and tests. Test: none named; proof is that no caller of a dropped path remains. [D1; plan §0.5 "Not adding"; `verify/routes-node.md`; node-backend gap 8]
11. **Dead code.** Delete `components/common/ConfirmDialog.tsx` and its test, and the 19 unused `api.*` methods listed in `verify/frontend.md`, after a fresh grep. [corr "Dead code confirmed"; `verify/frontend.md`]

### Node route fates after D1 (all 125 routes)

Final counts: dropped 62, UI calls an existing core route 16, ported 46, deleted with the Node auth 1. Core paths are taken from `contracts/schema.json` at 4b; the paths below are today's nearest routes. Callers are in `lib/api.ts` unless stated.

| # | Node route | Final fate | UI change |
|---|---|---|---|
| 1 | GET /api/health | core `/health/ready` | `:929` is unused: delete |
| 2 | GET /api/system/update | dropped | delete `:625`, `SoftwareUpdateSettings` |
| 3 | POST /api/orders/confirm | ported: `desk.confirm`, W4B T3, route W4A T7 | `:972`, `chat/OrderProposalCard.tsx:37` |
| 4–5 | /api/pixel-office, /actions | dropped (D1) | delete `:668,670`, `pages/PixelOffice.tsx` |
| 6–11 | /api/research-artifacts (list, create, revision, compare, export, one) | ported (D1): route W4A T8; compare and export service owner is open (question 4) | `:678-695`, `pages/ResearchArtifacts.tsx` |
| 12–15 | /scheduled-runs (4) | dropped (D1) | delete `:789-798`, `pages/Scheduled.tsx` |
| 16–19 | /settings/llm (get, put, models, test) | ported: W4D task 4 | `:846-858`, `pages/Settings.tsx`, `chat/ModelRuntimeBar.tsx` |
| 20–23 | /settings/custom-providers (4) | dropped (D1) | delete `:863-876`, `CustomProviderManager` |
| 24–26 | /channels/status, /config, /config/:name | dropped | delete `:881-887`, channel panels |
| 27 | GET /live/status | core health and broker status route from W3B T10 | `:970`, `pages/Runtime.tsx` |
| 28 | GET /api/market/overview | ported (D1): route W4A T8; service owner open (question 4) | `:632`, `pages/Dashboard.tsx` |
| 29 | GET /api/market/quote | core `/quotes/{exchange}:{symbol}`; fundamentals and depth from W3B T10 routes | `:637` |
| 30 | GET /api/market/candles | core `/api/charts/history/{exchange}:{symbol}` | `IntradayChartSidecar.tsx:99`, `CandlestickWidget.tsx:140` |
| 31 | GET /api/market/indian-heatmap | ported (D1): W4B T4, route W4A T8 | `lib/intradayEdge.ts:450` |
| 32 | GET /api/market/indian-screener | core screener (`/api/lake/intraday-screener`, then `ScannerEngine`); Node-only pace and beta columns need a ruling (question 8) | `lib/intradayEdge.ts:474` |
| 33 | GET /api/market/sentiment | dropped (D1) | delete `:649`, `MarketSentimentSidebar` |
| 34 | GET /api/market/global-news | ported (D1): news route W3B T10 / W4A T8 | `:660`, `GlobalMarketNewsSection` |
| 35 | GET /api/instruments/search | core `/search` | `:933` unused: delete |
| 36 | GET /api/instruments/resolve | ported: core route W3B T10 | `:938` unused: delete |
| 37–39 | /correlation/analysis, /regime, /correlation | core `POST /api/lake/correlation` | `:697`; `:700,704` unused: delete |
| 40–41 | /api/datalake/sync-status, /sync | dropped | none |
| 42 | POST /api/backtest/simulate | core research route, 202 + run id (W4A T5, T6) | `:663`, `pages/BacktestingLab.tsx` |
| 43–45 | GET /runs, /runs/:id, /runs/:id/preview | ported: experiment store W3A T8, results-by-run route W4A T5 | `:764-775`, `Reports`, `RunDetail`, `Compare`, `RunCompleteCard` |
| 46–50 | /runs/:id/code, /factor, /attribution, /pine, /positions/sectors | dropped | delete `:776-779,1689` and the tabs (task 10) |
| 51 | GET /api/intraday/macro-volatility | dropped (D1) | delete `lib/intradayEdge.ts:351`, `VolatilityTrendChart` |
| 52 | GET /api/intraday/demos | dropped | none |
| 53–54 | GET, PUT /api/intraday/state | ported: desk projection and intents, W4B T2/T5, route W4A T7 | `lib/intradayEdge.ts:357,365` |
| 55 | POST /api/intraday/demo | `fresh` ported (W4B T5; day roll W3C); demo modes dropped | `lib/intradayEdge.ts:379` |
| 56 | POST /api/intraday/evaluate | ported: W4B T1 | none |
| 57–58 | /api/intraday/macro-sentiment, /heatmap | dropped as routes | none |
| 59 | GET /api/intraday/breadth | core `POST /api/lake/breadth` | `lib/intradayEdge.ts:468` |
| 60 | POST /api/intraday/sync-heatmap | ported: W4B T4 | `lib/intradayEdge.ts:459` |
| 61–63 | /api/intraday/candidates/from-symbol, /refresh, /:id/refresh | ported: W4B T4 | `lib/intradayEdge.ts:491,523,508` |
| 64–66 | /api/intraday/orders/propose, /confirm, /cancel | ported: `desk.propose`, `desk.confirm`, `desk.cancel` (W4B T2, T3, T5) | `lib/intradayEdge.ts:564,572,576` |
| 67 | POST /auth/sse-ticket | deleted with the Node auth | delete `lib/apiAuth.ts:51` flow |
| 68–69 | POST /upload, GET /uploads | dropped (D1) | delete `:521`, upload in `chat/Composer.tsx:176` |
| 70, 71, 75, 76 | /sessions list, create, messages get/post | ported, exist in core (`/api/agent/sessions…`) | `:780,781,799,801` |
| 72–74, 77 | /sessions delete, rename, title/auto, cancel | ported: W4D task 5 | `:782,783,786,800` |
| 78 | GET /sessions/:sid/events (SSE) | ported, exists; transport is open (question 1) | `:827`, `hooks/useSSE.ts`, `pages/Agent.tsx` |
| 79–83 | /sessions/:sid/goal (5) | dropped (D1) | delete `:803-819`, `chat/GoalPanel` |
| 84–90 | /swarm/* (7) | dropped | delete `:833-845`, `SwarmStatusCard` |
| 91–94 | /options/payoff, /strategy-compare, /volatility-surface, /diagnostics | ported: W4C T1/T2, routes W4A T7 | `:906-924` |
| 95 | GET /options/chain | core `/option-chain/{underlying}` with W4C Greeks | `:945` |
| 96 | GET /options/futures | core `/future-chain/{underlying}` | `:950` unused: delete |
| 97–99 | /options/expired/options, /futures, /candles | ported (D1): core routes W3B T10 | `:955-965` unused today: delete or regenerate |
| 100–102 | /alpha/readiness, /list, /:id | dropped (D1) | delete `:892-903`, `pages/AlphaZoo.tsx` |
| 103, 104, 106 | /api/portfolio, /refresh, /analysis-context | core `/positions`, `/holdings`, `/account`; totals and weights must be server values (question 8) | `:708,713,712`, `pages/Portfolio.tsx` |
| 105, 107–111 | /api/portfolio refresh-status, reconnect, reconnect-status, settings (2), history | dropped | delete `:714-721,758` |
| 112 | POST /api/portfolio/rebalance | dropped (D1) | delete `:756`, `RebalanceProposal` |
| 113 | GET /api/portfolio/export.csv | ported (D1): W4A T8 | `:760` |
| 114–120 | /api/connections (7) | dropped | delete `:725-752`, `ConnectionCenter` |
| 121–124 | /api/paper-accounts (4) | dropped | delete `:2128-2133`, `pages/PaperTrading.tsx` |
| 125 | GET /api/shannon/status | dropped | none |
| WS | /ws/ticks relay | core stream | `hooks/useLiveQuotes.ts:146`, `lib/apiAuth.ts:68` |

## 5. Shims and hand-off notes

- W4E leaves no shim. `lib/api.ts` and `lib/intradayEdge.ts` keep their exports only until their last caller moves, inside this workstream.
- If a core route in the table is missing at the 4b merge, W4E reports it. It does not keep or proxy a Node endpoint.
- Frontend tests W4E must rewrite or delete (all W4E-owned, from `verify/frontend.md`): `lib/__tests__/api.test.ts`, `api.contract.test.ts`, `apiAuth.test.ts`, `surfaceDiagnosticsApi.test.ts`, `researchArtifactExport.test.ts`, `liveIndices.test.ts`, `positions.test.ts`, `options.test.ts`, `volatilitySurfaceCoverage.test.ts`, `swarmStatus*.test.ts`; `hooks/__tests__/useSSE.test.ts`; `__tests__/viteProxy.test.ts`; 4 `stores/__tests__/*`; 5 `pages/__tests__/Agent*.test.tsx`; `RunDetail*.test.tsx`; `components/intraday/__tests__/ProcessJournalTab.test.tsx`, `WatchlistSizerTab.test.tsx`; `run/__tests__/PositionsTab.test.tsx`; `charts/__tests__/FactorResearchPanel.test.tsx`; every test that mocks `@/lib/api`.
- No Python test of another owner is expected to break: W4E changes no Python file.
- Report to W4F: after 4b the backend tests under `BE/__tests__/` and `npm run test:backend` have no UI consumer; `__tests__/viteProxy.test.ts` depends on the proxy W4F adds.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review A: design §7 versioning, two versions served | dropped: UI and backend ship together (Part 2) |
| Review A: day-state and job-status queries, replay stop have no task | W3D (R10); rendered by task 7 |
| Review A issues 2, 5, 12 (demo default, trade demoted on reload, defaults shown as data) | W4B port (D11); the UI renders null with its reason, tasks 2 and 4 |
| Review B frontend: `lib/tearsheet.ts` needs server monthly/annual returns and drawdown episodes; no backend task | OPEN (question 2) |
| Review B frontend: the files with the most math and the only socket have no tests | tasks 3 and 6 (recorded-stream tests and lint are the gate); no per-file test is named in the sources |
| Review B frontend: `ConfirmDialog.tsx`, `lib/apiAuth.ts` delete in text, modify in manifest | `ConfirmDialog.tsx` is delete now: task 11. `apiAuth.ts`: OPEN (question 3) |
| Review B node gap 8: run-page tabs become 404 | task 10 |
| Review B node gap 9: no dev proxy, no static mount or SPA fallback | W4F tasks 1 and 2 |
| Review B node gap 10: UI reads `{detail}` | task 1 |
| Review B node gap 10 and interfaces conflict 7: agent SSE is a second stream | OPEN (question 1) |
| Review B interfaces conflict 4: how a client selects instruments on `/stream`, per-client `seq` | W3D contract; task 3 consumes it; INT at merge if still undefined |
| Review B interfaces conflict 5, 6: two version fields, two meanings of "run" | INT at merge (W4A/W3D contract); task 1 takes whatever the schema says |
| Review B node: uncertain proposal state must survive the port | W4B T2; task 2 renders the 202 state |
| Review B node: 71 backend tests are the only spec of desk behaviour | W4B; not a UI task |
| Review B routes-node: `GET /api/reports/:id` has no route | task 2 (repoint or delete; W4D owns `routes/agent.py` if a route is wanted) |
| Review C3: C8, C9 assigned to files W1C did not own | fixed in the manifest (W1C then W4E); done in wave 1 |
| Review C9: "3 math files deleted", manifest deletes 2 | the manifest's 3 deletes are `ConfirmDialog.tsx`, `indicators.ts`, `tearsheet.ts`; `intradayEdge.ts` is modify |
| Review D2: error shape and 202 change while Node still classifies replies | INT at the 4a merge; not W4E |
| Review D8: no halt control in the UI | task 9 |
| Review F: W4E T8 (chat and workbench share a `PlanSpec` draft) | wave 6 (D8) |
| Review F: drop all D1 ports | dropped: the owner kept D1; task 2 and task 10 follow it |
| `verify/frontend.md`: `LiveDeskView`, `IntradayChartSidecar`, `WatchlistSizerTab` math not named in plan T3 | task 4 |
| `verify/frontend.md`: T4 wording would flag language and the reload guard | task 5 (reworded) |
| `verify/frontend.md`: naive lint flags percent formatting and comparators in about 40 files | task 6 (allowlist, keyed on wire types) |
| `verify/frontend.md`: no "create" rows for the replay UI | task 7; new files in owned directories |
| `verify/frontend.md`: intraday raw fetches send no auth header | task 1 (they go through the client); moot without a key |
| `verify/node-backend.md` shared types: `schemas.ts` are runtime validators, the generator emits types | OPEN (question 5) |
| `verify/node-backend.md` shared types: `openuiSpec.ts` belongs to the agent | OPEN (question 6) |
| `verify/node-backend.md` item 21 and route #103: portfolio totals and weights have no server task | OPEN (question 8) |
| `verify/routes-node.md` #32: Node-only screener columns | OPEN (question 8) |
| `verify/routes-node.md` #29: quote summary fields have no home | INT at merge: the UI shows only what the W3B T10 routes return |
| `verify/node-backend.md`: intraday journal entries need an import or a drop | owner decision, tracked in W4B and W4F; the UI renders the projection either way |

## 7. Out of scope / moved elsewhere

- C8 (server workspace copy wins) and C9 (confirm path): done by W1C in wave 1.
- Chat and workbench editing one `PlanSpec` draft (plan §0.5 W4E T8): wave 6.
- Fixing Node desk sizing and mappings: dropped (D11); done once in W4B.
- Serving the built UI, SPA fallback, Vite dev proxy, `package.json`, `tsconfig.json`: W4F.
- Any route, service or server-side value: W4A, W4B, W4C, W4D, W3B.
- Core auth: untouched (D10).

## 8. Gate to hand off

- 4b gate: the UI runs against a recorded stream with no backend; the lint finds no arithmetic on price or quantity; the halt control is present.
- `check_ownership.py W4E <base>` passes; `lint-imports` unchanged; ratchets not raised.
- Frontend tests pass; no call to a path absent from `contracts/schema.json`; no storage key outside the task 5 list.
- Hand-off lists: missing core routes, every screen removed, every open question still open.

## 9. Open questions

1. **Agent events: one stream or SSE.** Plan T1 says one stream connection; the agent uses SSE per session (`routes/agent.py:327`) and no source moves it onto the envelope. Decides the fate of `hooks/useSSE.ts`.
2. **Tearsheet values.** Deleting `lib/tearsheet.ts` needs monthly and annual returns and drawdown episodes on the run payload. No workstream has that task.
3. **`lib/apiAuth.ts`.** Manifest: modify. `verify/frontend.md`: delete with auth. D10 keeps core auth but unconfigured, and corrections forbid an API key in browser storage. Delete the file, or keep a header path for a configured key?
4. **Service owners for two D1 ports.** Market overview (#28) and research-artifact compare/export (#9, #10) have a route owner (W4A T8) but no named service owner.
5. **Runtime validation.** `shared/schemas.ts` holds zod validators used by `requestValidated`; the generator emits types. Generate validators too, or drop runtime checks?
6. **`shared/openuiSpec.ts`.** Owned by W4A then W4E, used only by the Node agent. Move its content to W4D's prompt, or delete it?
7. **Files outside W4E's ownership.** A lint config at `vibe-trading/` root, `vibe-trading/package.json` (lint script, dependencies) and `vibe-trading/index.html` (theme boot script) are W4F's. Screens removed in task 10 are `modify` in the manifest, not `delete`; INT must regenerate the manifest.
8. **Server values with no task.** Portfolio totals and weights (#103), the Node-only screener columns (#32), sector ranking (`shared/marketView.ts`), spread % and strike rounding (`lib/options.ts`): task 4 removes the browser math, but no workstream is named to produce these values.
