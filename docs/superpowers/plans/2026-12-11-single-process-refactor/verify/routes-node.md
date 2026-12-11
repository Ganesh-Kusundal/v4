# Node backend route table (verification of the single-process plan)

Read from the working tree on 2026-12-11. Planning only; no code changed.
Source of the list: every `router.<verb>(` / `app.<verb>(` in `vibe-trading/backend/routes/*.ts`, `backend/app.ts`, `server.ts` (139 call sites: 125 HTTP routes, 11 `app.use` in `app.ts`, 3 in `server.ts`) plus the WS upgrade in `backend/services/wsTickRelay.ts`.

**Abbreviations.** `BE/` = `vibe-trading/backend/`. `FE/` = `vibe-trading/frontend/`. `I/` = `interfaces/src/tradex_interfaces/routes/`. `G/` = `gateway/src/tradex_gateway/routes/` (all of `G/` is `delete` in the manifest, W4F).

**Kind.** proxy-core · proxy-gw · computes (logic in Node) · state (reads/writes Node-side state) · auth · agent · stub (returns constants).

**Fate codes.**
- **D** drop (no port).
- **C** UI calls an existing core route.
- **P** port to Python first (module + workstream named).
- **A** deleted with auth.
- **N** the plan names no fate: either still needed with no home, or an owner decision is missing. Each N is repeated in `node-backend.md` → Gaps.

## Count by fate

| Fate | Routes |
|---|---|
| D drop | 39 |
| C UI → existing core route | 16 |
| P port to Python | 32 |
| A delete with auth | 1 |
| N no fate in the plan | 37 |
| **Total HTTP** | **125** |

Plus 1 WS relay (C) and the static/SPA serving in `server.ts` (W4F T1).

## Non-route mounts

| What | file:line | Does | Fate |
|---|---|---|---|
| `express.json({limit:"10mb"})` | BE/app.ts:73 | body parser | D |
| `bffAuthMiddleware` | BE/app.ts:74 (def :39) | Bearer / `x-bff-token`, SSE `?ticket=`, loopback check | A. Loopback bind assertion moves to core (W0 T4) |
| 8 routers | BE/app.ts:77-84 | mount | D |
| JSON error handler `{detail}` | BE/app.ts:87 | error shape | D; core shape is W4A T4 (`code`,`message`,`correlation_id`). UI reads `detail` today |
| `express.static(dist)` + `GET *` → `index.html` | server.ts:50-53 | serve built UI, SPA fallback | W4F T1 (core must also do the SPA fallback: FE uses client routes `/runs/:id`, `/options`, `/correlation`, `/settings`, `/alpha-zoo`, FE/router.tsx:172-180) |
| Vite middleware (dev) | server.ts:55-59 | HMR in the same process | W4F: `npm run dev` becomes `vite` + a `server.proxy` to core (none exists today, vite.config.ts:30-44) |
| 7 `hydrate*FromCore()` at boot | server.ts:33-46 | fill Node memory caches from core entity store | D (state already lives in core) |
| **WS `/ws/ticks`** | BE/services/wsTickRelay.ts:59, upgrade :347, connection :253 | ref-counted fan-in of browser subscriptions onto one gateway `/v1/stream` socket; ticket/loopback auth | **C** → core `/ws/stream` (interfaces/src/tradex_interfaces/fastapi_app.py:467); W3D + W4E T1. Caller: FE/hooks/useLiveQuotes.ts:146, FE/lib/apiAuth.ts:68 |

## workspaceRoutes.ts (27)

| # | Method | Path | BE/routes/workspaceRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 1 | GET | /api/health | :43 | gateway + core readiness + persistence-degraded flag | proxy-core + proxy-gw | I/health.py:16,26; G/health.py:17 | C → `/health/ready` | FE/lib/api.ts:929 |
| 2 | GET | /api/system/update | :68 | static version payload | stub | none | D | FE/lib/api.ts:625 |
| 3 | POST | /api/orders/confirm | :78 | confirm an agent proposal → core `POST /orders` or `/orders/bracket` | state + proxy-core | submit only: I/orders.py:403,410 | P → `tradex_application/desk` `confirm` (W4B T3) | **FE/lib/api.ts:972 posts to `/orders/confirm` (no `/api`) — no Node route matches**; FE/components/chat/OrderProposalCard.tsx:37 |
| 4 | GET | /api/pixel-office | :100 | read board | state | generic entity: I/agent.py:202 | N | FE/lib/api.ts:668 |
| 5 | POST | /api/pixel-office/actions | :104 | mutate board (logic :104-141) | state + computes | I/agent.py:220 (store only) | N | FE/lib/api.ts:670 |
| 6 | GET | /api/research-artifacts | :146 | list revisions | state | I/agent.py:202 (store only) | N | FE/lib/api.ts:678 |
| 7 | POST | /api/research-artifacts | :158 | create revision | state | I/agent.py:220 | N | FE/lib/api.ts:695 |
| 8 | GET | /api/research-artifacts/revision/:revisionId | :195 | one revision | state | I/agent.py:208 | N | FE/lib/api.ts:687 |
| 9 | GET | /api/research-artifacts/:artifactId/compare | :340 | LCS diff of two revisions (:200-338) | computes | none | N | FE/lib/api.ts:682 |
| 10 | GET | /api/research-artifacts/:artifactId/export | :350 | export md/json | computes | none (`/api/agent/reports` I/agent.py:385,410 is a different thing) | N | FE/lib/api.ts:689,692 |
| 11 | GET | /api/research-artifacts/:artifactId | :395 | latest + revisions | state | I/agent.py:202 | N | FE/lib/api.ts:685 |
| 12 | GET | /scheduled-runs | :552 | list | state | I/agent.py:202 | N (recommend D: no code ever fires a scheduled run — no timer in BE/services) | FE/lib/api.ts:789 |
| 13 | POST | /scheduled-runs | :556 | create + next-fire time (:410-550) | state + computes | none | N | FE/lib/api.ts:791 |
| 14 | PATCH | /scheduled-runs/:id | :596 | edit | state | none | N | FE/lib/api.ts:793 |
| 15 | DELETE | /scheduled-runs/:id | :611 | delete | state | I/agent.py:248 | N | FE/lib/api.ts:798 |
| 16 | GET | /settings/llm | :633 | LLM provider/model snapshot | state | partial: I/agent.py:152 `/api/agent/models` | P → interfaces agent (W4D T4) | FE/lib/api.ts:846 |
| 17 | PUT | /settings/llm | :637 | set provider, model, API key | state (secrets) | none | P → W4D T4 (key storage not named, see Gaps) | FE/lib/api.ts:848 |
| 18 | POST | /settings/llm/models | :705 | fetch model list from provider | computes (outbound) | I/agent.py:152 | P → W4D T4 | FE/lib/api.ts:853 |
| 19 | POST | /settings/llm/test | :786 | test completion | agent | none | P → W4D T4 | FE/lib/api.ts:858 |
| 20 | GET | /settings/custom-providers | :886 | list | state | none | N (depends on W4D T4 "one model port") | FE/lib/api.ts:863 |
| 21 | POST | /settings/custom-providers/test | :894 | probe a base URL | computes (outbound) | none | N | FE/lib/api.ts:865 |
| 22 | POST | /settings/custom-providers | :976 | save provider + key | state (secrets) | none | N | FE/lib/api.ts:870 |
| 23 | POST | /settings/custom-providers/:id/activate | :1012 | switch active | state | none | N | FE/lib/api.ts:876 |
| 24 | GET | /channels/status | :1052 | config-only, no live adapter (:1049) | stub + state | none | D | FE/lib/api.ts:881 |
| 25 | GET | /channels/config | :1092 | same | stub + state | none | D | FE/lib/api.ts:885 |
| 26 | PUT | /channels/config/:name | :1106 | store `enabled` flag | state | none | D | FE/lib/api.ts:887 |
| 27 | GET | /live/status | :1136 | broker runtime status built from gateway health | proxy-gw + computes | G/health.py:17,56; I/chart.py:1000 `/api/charts/safety` | C (needs the gateway health payload served by core after W3B) | FE/lib/api.ts:970 |

## marketRoutes.ts (14)

| # | Method | Path | BE/routes/marketRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 28 | GET | /api/market/overview | :75 | index/sector/mover board (`getMarketOverview`, BE/services/marketData.ts:951-1257) | computes | none | N | FE/lib/api.ts:632 |
| 29 | GET | /api/market/quote | :84 | quote + fundamentals + depth summary (marketData.ts:1258-1504) | computes | parts: I/market_data.py:27; G/quotes.py:14, G/fundamentals.py:42, G/depth.py:14 | C for the quote; fundamentals/depth have no core route once `G/` is deleted (Gaps) | FE/lib/api.ts:637 |
| 30 | GET | /api/market/candles | :97 | gateway history merged with lake candles | computes (merge) | I/chart.py:478 (lake first, broker fallback) | C | FE/components/intraday/IntradayChartSidecar.tsx:99; FE/lib/openui/widgets/CandlestickWidget.tsx:140 |
| 31 | GET | /api/market/indian-heatmap | :190 | sector heatmap (marketData.ts:1674-1948) | computes | none | N (desk input: feeds #60) | FE/lib/intradayEdge.ts:450 |
| 32 | GET | /api/market/indian-screener | :197 | Nifty 500 intraday screener with VWAP/pace/beta (marketData.ts:1996-2357) | computes | I/lake_query.py:2114,2126 | C → `/api/lake/intraday-screener` then `ScannerEngine` (W2C T4, W1E T8); Node-only columns need a ruling | FE/lib/intradayEdge.ts:474 |
| 33 | GET | /api/market/sentiment | :204 | headline scoring (BE/services/marketNews.ts:206, :530) + direct vendor fetches (:313, :370) | computes (outbound) | raw news only: G/news.py:12 | N | FE/lib/api.ts:649 |
| 34 | GET | /api/market/global-news | :214 | RSS aggregation (marketNews.ts:675-705, :801) | computes (outbound) | none | N | FE/lib/api.ts:660 |
| 35 | GET | /api/instruments/search | :224 | gateway search + Nifty 500 fallback merge | proxy-gw + computes | I/market_data.py:89; G/instruments.py:14 | C → `/search` | FE/lib/api.ts:933 |
| 36 | GET | /api/instruments/resolve | :317 | resolve a symbol | proxy-gw | G/instruments.py:29 only | N (only home is a route W4F deletes) | FE/lib/api.ts:938 |
| 37 | GET | /correlation/analysis | :341 | matrix + regime; core first, per-symbol gateway fallback (marketData.ts:770-950) | proxy-core + computes | I/lake_simulator.py:464 | C → `POST /api/lake/correlation` | FE/lib/api.ts:697 |
| 38 | GET | /correlation/regime | :353 | regime slice of #37 | same | same | C | FE/lib/api.ts:704 |
| 39 | GET | /correlation | :363 | matrix slice of #37 | same | same | C | FE/lib/api.ts:700 |
| 40 | GET | /api/datalake/sync-status | :375 | in-memory auto gap-sync status | state | I/lake_query.py:2193 | D | none |
| 41 | POST | /api/datalake/sync | :382 | start gap sync | proxy-core | I/lake_query.py:2151 | D | none |

## backtestRoutes.ts (9)

| # | Method | Path | BE/routes/backtestRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 42 | POST | /api/backtest/simulate | :29 | sanitize params, forward | proxy-core | I/lake_simulator.py:222 | C today; route body is replaced by W4A T5/T6 (driver, 202 + run id) | FE/lib/api.ts:663 |
| 43 | GET | /runs | :63 | list in-memory runs | state (memory) | I/agent.py:354; `execution/src/tradex_execution/research_run_store.py` | P → experiment store (W3A T8) + results-by-run route (W4A T5) | FE/lib/api.ts:764 |
| 44 | GET | /runs/:id | :71 | run payload | state | I/agent.py:371 | P (same) | FE/lib/api.ts:772 |
| 45 | GET | /runs/:id/preview | :81 | metrics + equity + `report_worthy` rule (:13-24) | state + computes | none | P (same; `report_worthy` rule moves with it) | FE/lib/api.ts:775 |
| 46 | GET | /runs/:id/code | :96 | generated `strategy.py` text (BE/services/backtestData.ts:283) | state | none | D (plan §0.5: no generated code) | FE/lib/api.ts:776 |
| 47 | GET | /runs/:id/factor | :105 | constant `{exists:false}` (backtestData.ts:285) | stub | none | D | FE/lib/api.ts:777 |
| 48 | GET | /runs/:id/attribution | :114 | constant `{exists:false}` (:286) | stub | none | D | FE/lib/api.ts:778 |
| 49 | GET | /runs/:id/pine | :123 | generated Pine text (:207) | state | none | D | FE/lib/api.ts:779 |
| 50 | GET | /runs/:id/positions/sectors | :132 | sector map (:181) | state | none | D | FE/lib/api.ts:1689 |

## intradayRoutes.ts (16)

| # | Method | Path | BE/routes/intradayRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 51 | GET | /api/intraday/macro-volatility | :34 | India VIX series + stats (marketData.ts:1505-1673) | computes | none | N | FE/lib/intradayEdge.ts:351 |
| 52 | GET | /api/intraday/demos | :42 | two demo workspaces | stub | none | D (W1C T4) | none |
| 53 | GET | /api/intraday/state | :49 | desk workspace | state | blob: I/chart.py:1341 | P → desk projection (W4B T2) | FE/lib/intradayEdge.ts:357 |
| 54 | PUT | /api/intraday/state | :53 | replace workspace (client-supplied computed fields today) | state | blob: I/chart.py:1349 | P → desk intents (W1C T2 → W4B) | FE/lib/intradayEdge.ts:365 |
| 55 | POST | /api/intraday/demo | :62 | load demo, or `fresh` = start a new day keeping the journal | state | none | P for `fresh` (W4B; day roll is W3C); demo modes D | FE/lib/intradayEdge.ts:379 |
| 56 | POST | /api/intraday/evaluate | :81 | gates + position plan for one candidate | computes | none | P → `desk.evaluate_gates`, `desk.plan_position` (W4B T1) | none |
| 57 | POST | /api/intraday/macro-sentiment | :107 | classify macro bias | computes | none | D as a route (function still ported, see port inventory) | none |
| 58 | GET | /api/intraday/heatmap | :118 | duplicate of #31 | computes | none | D | none |
| 59 | GET | /api/intraday/breadth | :125 | advance/decline from the lake | proxy-core | I/lake_query.py:2089 | C → `POST /api/lake/breadth` | FE/lib/intradayEdge.ts:468 |
| 60 | POST | /api/intraday/sync-heatmap | :132 | write heatmap into the workspace | computes + state | none | P → W4B (depends on #31, which has no home) | FE/lib/intradayEdge.ts:459 |
| 61 | POST | /api/intraday/candidates/from-symbol | :139 | build a candidate from market data (VWAP, ORB, pace, beta, tick, news) | computes + state | restrictions only: I/restrictions.py:73 | P → W4B (not in W4B "Produces", see Gaps) | FE/lib/intradayEdge.ts:491 |
| 62 | POST | /api/intraday/candidates/refresh | :166 | re-measure all candidates | computes + state | none | P → W4B (same) | FE/lib/intradayEdge.ts:523 |
| 63 | POST | /api/intraday/candidates/:id/refresh | :178 | re-measure one | computes + state | none | P → W4B (same) | FE/lib/intradayEdge.ts:508 |
| 64 | POST | /api/intraday/orders/propose | :193 | bracket proposal with token + 5 min expiry | computes + state | none | P → `desk.propose` (W4B T2) | FE/lib/intradayEdge.ts:564 |
| 65 | POST | /api/intraday/orders/confirm | :208 | confirm → core `POST /orders/bracket`; uncertain = 202 | state + proxy-core | I/orders.py:410 | P → `desk.confirm` (W4B T3) | FE/lib/intradayEdge.ts:572 |
| 66 | POST | /api/intraday/orders/cancel | :225 | cancel the active trade's order, update workspace | state + proxy-core | I/orders.py:424 | P → W4B (no `cancel` in W4B "Produces") | FE/lib/intradayEdge.ts:576 |

## sessionRoutes.ts (24)

| # | Method | Path | BE/routes/sessionRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 67 | POST | /auth/sse-ticket | :39 | mint single-use SSE/WS ticket | auth | none | A | FE/lib/apiAuth.ts:51 |
| 68 | POST | /upload | :43 | save a file (multer, 1 file) to `.uploads/` | state (disk) | none | N | FE/lib/api.ts:521; FE/components/chat/Composer.tsx:176 |
| 69 | GET | /uploads | :58 | list uploads | state | none | N | none |
| 70 | GET | /sessions | :64 | list chats | agent/state | I/agent.py:174 | P → W4D (exists) | FE/lib/api.ts:780 |
| 71 | POST | /sessions | :68 | create | agent/state | I/agent.py:163 | P → W4D (exists) | FE/lib/api.ts:781 |
| 72 | DELETE | /sessions/:sid | :73 | delete | agent/state | none | P → W4D (missing) | FE/lib/api.ts:782 |
| 73 | PATCH | /sessions/:sid | :78 | rename | agent/state | none | P → W4D (missing) | FE/lib/api.ts:783 |
| 74 | POST | /sessions/:sid/title/auto | :84 | model-written title | agent | none | P → W4D (missing) | FE/lib/api.ts:786 |
| 75 | GET | /sessions/:sid/messages | :92 | history | agent/state | I/agent.py:179 | P → W4D (exists) | FE/lib/api.ts:799 |
| 76 | POST | /sessions/:sid/messages | :97 | send, start a run | agent | I/agent.py:261 | P → W4D (exists) | FE/lib/api.ts:801 |
| 77 | POST | /sessions/:sid/cancel | :103 | cancel the run | agent | none | P → W4D (missing) | FE/lib/api.ts:800 |
| 78 | GET | /sessions/:sid/events | :108 | SSE stream | agent | I/agent.py:327 | P → W4D (exists; W4E T1 wants one stream) | FE/lib/api.ts:827 |
| 79 | GET | /sessions/:sid/goal | :118 | read goal | state | none | N (superseded by the §0.5 `PlanSpec` draft?) | FE/lib/api.ts:803 |
| 80 | POST | /sessions/:sid/goal | :124 | set goal | state | none | N | FE/lib/api.ts:807 |
| 81 | PATCH | /sessions/:sid/goal | :167 | edit | state | none | N | FE/lib/api.ts:809 |
| 82 | POST | /sessions/:sid/goal/evidence | :178 | add evidence | state | none | N | FE/lib/api.ts:814 |
| 83 | PATCH | /sessions/:sid/goal/status | :203 | set status | state | none | N | FE/lib/api.ts:819 |
| 84 | GET | /swarm/presets | :216 | constants (BE/services/state.ts:438) | stub | none | D (§0.5 "Not adding": no swarm runtime) | FE/lib/api.ts:833 |
| 85 | GET | /swarm/runs | :220 | list | agent/state | none | D | FE/lib/api.ts:835 |
| 86 | POST | /swarm/runs | :224 | start | agent | none | D | FE/lib/api.ts:839 |
| 87 | GET | /swarm/runs/:id | :230 | one run | agent/state | none | D | FE/lib/api.ts:840 |
| 88 | GET | /swarm/runs/:id/events | :236 | SSE | agent | none | D | FE/lib/api.ts:841 |
| 89 | POST | /swarm/runs/:id/cancel | :240 | cancel | agent | none | D | FE/lib/api.ts:843 |
| 90 | POST | /swarm/runs/:id/retry | :245 | retry/resume | agent | none | D | FE/lib/api.ts:845 |

## optionsRoutes.ts (9)

| # | Method | Path | BE/routes/optionsRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 91 | POST | /options/payoff | :21 | payoff curve, breakevens, Greeks | computes | none | P → `tradex_analytics/options` (W4C T1) | FE/lib/api.ts:906 |
| 92 | POST | /options/strategy-compare | :25 | compare structures | computes | none | P → W4C (not named in T1) | FE/lib/api.ts:912 |
| 93 | POST | /options/volatility-surface | :29 | IV surface | computes | none | P → W4C (not named in T1) | FE/lib/api.ts:918 |
| 94 | POST | /options/volatility-surface/diagnostics | :33 | no-arbitrage checks | computes | none | P → W4C (not named in T1) | FE/lib/api.ts:924 |
| 95 | GET | /options/chain | :37 | gateway chain + computed Greeks (default ticker `AAPL`) | proxy-gw + computes | I/market_data.py:165; G/chains.py:12 | C → `/option-chain/{underlying}`; Greeks from W4C | FE/lib/api.ts:945 |
| 96 | GET | /options/futures | :47 | futures chain | proxy-gw | I/market_data.py:216; G/chains.py:29 | C → `/future-chain/{underlying}` | FE/lib/api.ts:950 |
| 97 | GET | /options/expired/options | :71 | expired option contracts | proxy-gw | G/expired.py:24 only | N | FE/lib/api.ts:955 |
| 98 | GET | /options/expired/futures | :96 | expired futures | proxy-gw | G/expired.py:36 only | N | FE/lib/api.ts:960 |
| 99 | GET | /options/expired/candles | :121 | expired-contract candles | proxy-gw | G/expired.py:48 only | N | FE/lib/api.ts:965 |

## alphaRoutes.ts (3)

| # | Method | Path | BE/routes/alphaRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 100 | GET | /alpha/readiness | :7 | static | stub | none | N (recommend D, or ship the catalog as a UI asset) | FE/lib/api.ts:892 |
| 101 | GET | /alpha/list | :11 | filter a hardcoded catalog (BE/services/alphaZoo.ts:18) | stub | none | N | FE/lib/api.ts:900 |
| 102 | GET | /alpha/:alphaId | :34 | one catalog entry + source text | stub | none | N | FE/lib/api.ts:903 |

`BE/app.ts:21` still lists `/alpha/(bench|compare)/:id/stream` as an SSE path; no such route exists (alphaRoutes.ts:30-32).

## portfolioRoutes.ts (23)

| # | Method | Path | BE/routes/portfolioRoutes.ts | Does | Kind | Python today | Fate | Frontend callers |
|---|---|---|---|---|---|---|---|---|
| 103 | GET | /api/portfolio | :22 | multi-broker snapshot built from gateway `/v1/portfolio` (BE/services/portfolio.ts:346) | proxy-gw + computes | I/portfolio.py:21,60; I/account.py:16; G/portfolio.py:12 | C → `/positions`, `/holdings`, `/account` (totals must come from core, see Gaps) | FE/lib/api.ts:708; FE/pages/Portfolio.tsx:80 |
| 104 | POST | /api/portfolio/refresh | :30 | same, bypass cache | same | same | C | FE/lib/api.ts:713 |
| 105 | GET | /api/portfolio/refresh-status | :38 | constant | stub | none | D | FE/lib/api.ts:714 |
| 106 | GET | /api/portfolio/analysis-context | :42 | snapshot reshaped for the chat | computes | same as #103 | C | FE/lib/api.ts:712 |
| 107 | POST | /api/portfolio/sources/:id/reconnect | :56 | constant | stub | none | D | FE/lib/api.ts:716 |
| 108 | GET | /api/portfolio/reconnect-status | :70 | constant | stub | none | D | FE/lib/api.ts:718 |
| 109 | GET | /api/portfolio/settings | :84 | sources / display settings | state | none | D (goes with connections) | FE/lib/api.ts:719 |
| 110 | PUT | /api/portfolio/settings | :113 | same | state | none | D | FE/lib/api.ts:721 |
| 111 | GET | /api/portfolio/history | :126 | constant `[]` | stub | none | D | FE/lib/api.ts:758 |
| 112 | POST | /api/portfolio/rebalance | :130 | target-weight trade list (:133-153) | computes | none | N | FE/lib/api.ts:756 |
| 113 | GET | /api/portfolio/export.csv | :166 | CSV of the snapshot | computes | none | N | FE/lib/api.ts:760 |
| 114 | GET | /api/connections | :188 | list broker "connections" | state | G/health.py:56 `/v1/brokers` | D (brokers come from env in one process) | FE/lib/api.ts:725 |
| 115 | POST | /api/connections | :197 | add | state | none | D | FE/lib/api.ts:727 |
| 116 | PUT | /api/connections/:id/endpoint | :237 | edit | state | none | D | FE/lib/api.ts:733 |
| 117 | POST | /api/connections/:id/check | :258 | gateway health as a check | proxy-gw | G/health.py:17 | D | FE/lib/api.ts:738 |
| 118 | GET | /api/connections/:id/accounts | :295 | list | state | none | D | FE/lib/api.ts:743 |
| 119 | PUT | /api/connections/:id/account | :306 | select | state | none | D | FE/lib/api.ts:747 |
| 120 | DELETE | /api/connections/:id | :317 | delete | state | none | D | FE/lib/api.ts:752 |
| 121 | GET | /api/paper-accounts | :328 | list Node paper accounts | state | none | D (paper is a pipeline driver, W3A) | FE/lib/api.ts:2128 |
| 122 | POST | /api/paper-accounts | :332 | create | state | none | D | FE/lib/api.ts:2130 |
| 123 | POST | /api/paper-accounts/:id/advance | :354 | Node fill simulation, flat 5 bps fee (BE/services/state.ts:80-150) | computes + state | none | D (a second economics implementation; plan Q4 removes these) | FE/lib/api.ts:2132 |
| 124 | GET | /api/paper-accounts/:id/history | :365 | history | state | none | D | FE/lib/api.ts:2133 |
| 125 | GET | /api/shannon/status | :376 | constant | stub | none | D | none |

## Frontend calls with no backend route at all (found while tracing callers)

| Call | Where | Fact |
|---|---|---|
| `POST /orders/confirm` | FE/lib/api.ts:972 (used by OrderProposalCard.tsx:37) | Node route is `/api/orders/confirm` (workspaceRoutes.ts:79). `BASE = ""` (FE/lib/api.ts:20, fetch at :43). The chat "Confirm" button has no matching route in this tree. Not run; read only. |
| `GET /api/reports/:id` | FE/lib/api.ts:63 (used by FE/components/chat/MessageBubble.tsx:41) | No Node route; Python has `/api/agent/reports` (I/agent.py:385,410), not this path. |
