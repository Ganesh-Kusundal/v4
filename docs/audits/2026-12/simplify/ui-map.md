# TradeX v4 product UI map (`vibe-trading/`)

Read-only study for the simplification plan. Nothing was run (no tests, build, or server). Imports and links were traced by grep and a small import-graph script. Paths are relative to `vibe-trading/frontend/` unless they start with `vibe-trading/`.

Size of hand-written source (`.ts`, `.tsx`, `.css`, without tests and generated code): about 35,300 lines. Tests: about 18,100 lines. Also `shared/generated/api.ts` (9,457) and 11 locale files (2,371 lines each).

## `vibe-trading/backend/` (untracked)

One file: `vibe-trading/backend/services/marketData.ts`, 68,210 bytes.

- No frontend or `shared/` code references it.
- References elsewhere are comments and old parity capture scripts that name `vibe-trading/backend/services/{marketData,optionsMath,intradayAnalytics,intradayEdge}.ts`: `analytics/tests/data/capture_options_ts_parity.mjs`, `application/tests/data/capture_candidate_ts.mjs`, `capture_desk_ts.mjs`, `desk_ts_parity.json`, and a comment in `application/src/tradex_application/market_overview.py`. The other three files are gone, so those capture scripts cannot run as written (not executed).
- It looks like a leftover of the deleted Node backend.

## 1. Route table (`router.tsx`)

Every page is lazy (`lazyWithRetry`), under `components/layout/Layout.tsx` with `RouteErrorBoundary`. Nav items live in `components/layout/navigation.ts` and are drawn by `SidebarNavigation.tsx`.

| Path | Page | Nav (group: id) | Other entry points | Page lines |
|---|---|---|---|---|
| `/`, `/dashboard` | Dashboard | research: dashboard ("Market Overview") | | 1232 |
| `/workspace` | Workspace | research: workspace | | 315 |
| `/agent` | Agent | research: agent | Home, Dashboard | 1539 |
| `/reports` | Reports | research: reports | Dashboard | 319 |
| `/research-artifacts` | ResearchArtifacts | research: researchArtifacts | | 428 |
| `/portfolio` | Portfolio | research: portfolio | Dashboard | 390 |
| `/intraday-edge` | IntradayEdge | analysis: intradayEdge | Dashboard | 794 |
| `/backtesting-lab` | BacktestingLab | analysis: backtestingLab | Dashboard | 435 |
| `/brain-lab` | BrainLab | analysis: brainLab | | 247 |
| `/options` | OptionsLab | analysis: optionsLab | Dashboard | 485 |
| `/correlation` | Correlation | analysis: correlation | Dashboard | 198 |
| `/runtime` | Runtime | automation: runtime | WorkspaceTopBar | 150 |
| `/settings` | Settings | automation: settings | | 500 |
| `/runs/:runId` | RunDetail | none | Dashboard, Reports, chat RunCompleteCard | 1076 |
| `/compare` | Compare | none | Reports only | 462 |
| `/about` | Home | none | Layout footer | 68 |
| `/research-journey` | ResearchJourney | none | **none found** (URL typing only) | 303 |

No nav item sets `experimental: true`, so the `isExperimentalTabsEnabled` / `VITE_ENABLE_EXPERIMENTAL_TABS` filter does nothing today. `PageHelp.tsx` shows help for nav items except workspace, agent, dashboard, backtestingLab and intradayEdge.

## 2. Pages by product feature

"Own lines" is the page plus components, hooks and libs that only it uses.

### Chat agent (keep), about 6,650 own lines

**Agent** (`pages/Agent.tsx` 1539, `agentToolTimeline.ts` 81). Chat sessions with streamed turns, tool timeline, model picker bar, welcome screen, run-complete cards.

- Components: `components/chat/*` (about 2,640), `charts/MiniEquityChart`.
- Stores, hooks, libs: `stores/{agent,sessions}`, `hooks/{useSSE,useLlmUsageCounter}`, `lib/{attachments,chatPrompt,markdown,tools,runCards}`, `lib/openui/**` (about 1,860).
- API: `GET/POST /api/agent/sessions`; `DELETE/PATCH /api/agent/sessions/{sid}`; `GET/POST .../messages` (POST streams); `POST .../cancel`; `.../events` stream; `GET/PUT /api/agent/settings/llm`; `GET .../llm/models`; `POST .../llm/test`; `GET /api/research/runs/{id}` and `/preview`; `POST /api/desk/proposals/{id}/confirm`. Chat widgets also call chart history, option chain, payoff and volatility surface routes.
- Tests: about 14 files in `components/chat/__tests__`, 5 `pages/__tests__/Agent*.tsx`, `agentToolTimeline`, store, hook and lib tests. The OpenUI widgets have no tests (only `parseHybridMessage`).

### Intraday Edge (keep), about 4,500 lines

**IntradayEdge** (794). Live desk, watchlist and position sizer, process journal, chart sidecar.

- Components: `intraday/{LiveDeskView 856, ProcessJournalTab 733, WatchlistSizerTab 553, IntradayChartSidecar 383}`; shared `charts/CandlestickChart`, `dashboard/GlobalMarketNewsSection`.
- Hooks, libs: `useLiveQuotes`, `useSmartPolling`, `lib/{intradayEdge 959, reducers, stream}`.
- API: `GET/PUT /api/desk/state`; `POST /api/desk/candidates/import` and `/refresh`; `/api/desk/workspace/heatmap`; `/api/desk/propose`; `/api/desk/proposals/{id}/confirm`; `/api/desk/orders/{id}/cancel`; `GET /api/market/heatmap`; `POST /api/lake/breadth`, `/api/lake/intraday-screener`; `POST /api/market/quotes/batch`; `GET /api/market/history/{id}`; `GET /api/market/news`; `WS /api/stream`.
- Tests: `ProcessJournalTab`, `WatchlistSizerTab`, `intradayEdge.workspace`. **No page test, no LiveDeskView or sidecar test.**

### Workspace and charts (keep), about 2,200 lines

**Workspace** (315). Stock list, price chart with indicators and drawings, saved layouts.

- Components: `workspace/{PriceChart 436, WorkspaceTopBar 294, StockList 211, IndicatorPicker, StockHeader, SavedNotice}`; hooks `useStockFacts`, `useWorkspaceQuotes`; `lib/workspace/*`. Uses `openalgo-charts`.
- API: `GET/PUT /api/charts/workspace/{layoutId}`; `GET /api/market/instruments`, `/universe/{name}`, `/overview`, `/history/{id}`; `GET /api/analytics/indicators`; `POST /api/analytics/indicators/compute`; `POST /api/lake/intraday-screener`; `POST /api/market/quotes/batch`; `GET /api/portfolio`; `GET /api/safety`.
- Tests: good. PriceChart (601), WorkspaceTopBar, page (352), lib and hook tests.

### Portfolio (keep), 390 lines

**Portfolio**. Holdings table and CSV export. `lib/api`, `shared/format`. `GET /api/portfolio`, `/export.csv`. Test 202 lines.

### Dashboard (keep), about 1,900 lines plus shared news (411)

**Dashboard** (1232). Market overview, indices and sector charts, news, portfolio snapshot, recent runs, quick links.

- Components: `dashboard/*` (all echarts except the news section); `useLiveQuotes`, `lib/liveIndices`, `lib/intradayEdge` (`formatInr` only).
- API: `GET /api/market/overview`, `/quotes/{id}`, `/news`; `GET /api/portfolio`; `GET /api/research/runs`; `WS /api/stream`.
- Tests: one page test (87 lines).

### Safety and runtime (keep safety), about 280 lines

**Runtime** (150). System status and halt control. `safety/HaltControl`. `GET /api/system/status`, `/api/safety`; `POST /api/safety/kill-switch`, `/live-orders`. Tests for both.

### Settings (keep), about 650 lines

**Settings** (500). LLM provider, model, key and reasoning settings. `settings/ModelPicker`, `lib/reasoningEffort`. `/api/agent/settings/llm*`. Three test files.

### Backtesting, runs, reports, compare

| Page | What it does | Own lines | Components and libs | API | Tests |
|---|---|---|---|---|---|
| BacktestingLab (435) | Set up and run a backtest, performance summary, bar replay | about 1,470 | `backtest/{BacktestPerformanceSummary, ReplayPanel, SetupBar}`, `run/TradesTab`, `lib/backtestStyles`; shares CandlestickChart, EquityChart, RiskDrawdownPanel, `chat/MetricsCard` | `POST /api/research/runs`, `GET .../{id}`, `GET /api/analytics/strategies`, `/indicators`, `POST .../indicators/compute`, history, stream | strong |
| RunDetail (1076) | One run: trades, positions, Monte Carlo, walk-forward, validation | about 2,980 | `charts/{AnnualReturns, Distribution, MonteCarloPaths, MonthlyReturnsHeatmap, StrategyResearchDashboard, TopDrawdowns, Validation, WalkForward}`, `run/{PositionsTab, RunCard, LlmUsagePanel}`, `lib/{positions, runReports}` | `GET /api/research/runs/{id}` | good |
| Reports (319) | List of saved runs, links to detail and compare | 319 | `lib/formatters` | `GET /api/research/runs` | yes |
| Compare (462) | Compare runs side by side | 462 | `common/Skeleton` | `GET /api/research/runs`, `/{id}` | yes |

### Research

- **ResearchArtifacts** (428). Browse, create, compare and export research artifacts. `GET/POST /api/research/artifacts`, `GET .../{id}`, `/compare`, `/export`. Tests 280 and 29 lines.
- **ResearchJourney** (303). Guided run flow. `POST /api/research/runs`, `GET .../{id}`. Unreachable from the UI. Test 34 lines.

### Options and correlation

- **OptionsLab** (485). Option chain, strategy builder, payoff, volatility surface. `components/options/*`, `charts/OptionsScenarioMatrix`, `lib/optionsExport`; shares `charts/OptionsPayoffChart`, `options/GreeksCards`, `lib/options` with chat. `POST /api/options/{payoff, strategy-compare, volatility-surface, volatility-surface/diagnostics}`, `GET /api/market/option-chain/{ticker}`. Strong tests. About 1,880 own lines.
- **Correlation** (198). Correlation matrix and regime timeline. `charts/{CorrelationMatrix, RegimeTimeline}`, `hooks/useAnalysisState`. `POST /api/lake/correlation`. Tests yes. About 470 lines.

### Brain (remove)

**BrainLab** (247). Strategy brain ledger: runs, cycles, proposals, decision graph, replay, job start. `components/brain/*` (about 770), `lib/brain.ts` 284. `GET /api/brain/runs`, `/{id}`, `/{id}/cycles`, `/{id}/tried`, `/{id}/jobs`, `/menu`, `/jobs/{id}`; `POST /api/brain/jobs`, `/proposals/{id}/discard`; history. Good tests.

### Home (`/about`)

68-line static intro page.

## 3. Shared UI

- **Shell.** `components/layout/Layout.tsx` (538): sidebar, chat session list, language switcher, ThemeToggle, ConnectionBanner, footer link to `/about`. It depends on `stores/sessions` and `stores/agent`, so the shell is coupled to chat.
- **Design tokens.** Tailwind 3.4 through `postcss.config.js`. `index.css` (228) defines HSL variables for light and dark (surfaces, primary, success/danger/warning/info, chart grid and axis). `tailwind.config.ts` is at `vibe-trading/` and maps them. Fonts are self-hosted in `public/fonts`.
- **`components/common`** holds BrandMark, ErrorBoundary, RouteErrorBoundary, Skeleton. There is no shared button, table, input or card set; only `lib/utils` (`clsx` plus `tailwind-merge`).

| Chart library | Used by | Verdict |
|---|---|---|
| echarts (via `lib/echarts.ts`) | dashboard charts, equity, mini equity (chat), correlation, regime, options payoff and scenario, run analytics, PositionsTab | stays |
| lightweight-charts | only `charts/CandlestickChart.tsx` (Intraday sidecar, BacktestingLab, RunDetail, chat) | stays |
| openalgo-charts | only Workspace (`PriceChart`, `lib/workspace/*`) | stays |
| recharts | orphan `backtest/BacktestCharts.tsx` and `intraday/ProcessJournalTab.tsx` | stays unless the journal chart is rewritten |

- **i18n.** 11 languages (en, zh-CN, ja, ko, ar and fa with RTL, es, de, pt-BR, id, tr). `en` is bundled, the rest load on demand. About 2,100 keys. 68 of 109 `.tsx` files use translation. Not translated include Dashboard, IntradayEdge and all `intraday/*`, Portfolio, Runtime, ResearchJourney, all `dashboard/*`, and the OpenUI widgets. So the screens the owner keeps are partly English only.
- **Namespaces with no literal `ns.` reference** in non-test code: `gildata` 13, `runtime` 95, `thinking` 4, `runnerStatus` 43, `mandate` 37, `runnerBudget` 20, `shannon` 56, `researchLab` 62, `history` 40 (about 370 keys, times 11 files). Keys built dynamically would not be seen, so check before deleting.
- **`lint-ui.mjs`.** A custom gate (the repo has no ESLint): no `fetch`/WebSocket outside `lib/client.ts` and `lib/stream.ts`, no `.detail` reads, no arithmetic on wire number fields, no hand-declared wire types, and literal API paths must exist in `interfaces/contracts/schema.json`. `lint-ui.config.json` names files by path, so deleting a listed file means deleting its entry.

## 4. Coupling

### Chat agent (stays)

| From chat | To | Belongs to |
|---|---|---|
| `lib/openui/widgets/BacktestSummaryWidget` | `charts/EquityChart`, `api.getRun` | backtesting |
| `chat/RunCompleteCard` | `charts/MiniEquityChart`, link `/runs/{id}?view=dashboard` | RunDetail |
| `pages/Agent.tsx` | `lib/runCards`, `api.getRunPreview` | backtesting/runs |
| `OptionsPayoffWidget`, `GreeksWidget` | `charts/OptionsPayoffChart`, `options/GreeksCards` | options |
| `OptionsChainWidget`, `VolSurfaceWidget`, `optionsPayoffCache` | `lib/options`, option routes | options |
| `chat/OrderProposalCard` | `POST /api/desk/proposals/{id}/confirm` | Intraday desk |
| `lib/tools.ts`, `stores/agent.ts`, `WelcomeScreen` | tool labels and example prompts for backtest, options, research | labels and i18n only |
| reverse: BacktestingLab, BrainLab ReviewPanel, RunDetail | `chat/MetricsCard` | keep it |

**Brain:** no reference to brain anywhere in the chat page, chat components, OpenUI or stores. Removing BrainLab does not touch chat.

Three things found while tracing, worth deciding on:

1. **Backend UI frames are dropped.** `agent/src/tradex_agent/loop.py` emits `ui.frame` (`Candles`, `Coverage`, `Stack`, run metrics from `ui.py`). `lib/reducers.ts` maps it to `ui_frame`, and nothing handles that event. The component names are also not in `lib/openui/tradexLibrary.ts`. `run.saved` is mapped and likewise unhandled.
2. **`OrderProposalCard` has no producer.** `git grep` over `*.py` finds no `order.proposal` or `confirmation_token`. The `propose_order` tool returns a proposal dict but emits no such event.
3. **The OpenUI widgets are likely rarely or never shown.** They render only if the model writes an OpenUI block in its text, and `prompt.py` does not ask for one (`ui.py` says the model is deliberately not asked to). Not verified against a live chat or stored messages.

### Intraday Edge (stays)

- `dashboard/GlobalMarketNewsSection` (used by `intraday/LiveDeskView`).
- `charts/CandlestickChart` (used by the sidecar; shared with backtesting and chat).
- Dashboard imports `formatInr` from `lib/intradayEdge`.
- It does not use workspace components or openalgo-charts.

### Other

- `lib/api.ts` imports types from `lib/brain`, `lib/options`, `lib/surfaceDiagnostics`.
- `backtest/ReplayPanel` imports the type `LabTabProps` from `pages/BacktestingLab`.
- `pages/Dashboard.tsx` `WORKSPACE_LINKS` lists `/backtesting-lab`, `/options`, `/correlation`; the page also links `/reports` and `/runs/{id}`.

## 5. Removal notes

Line counts are tracked lines, source plus tests. Every page removal also needs `router.tsx`, `components/layout/navigation.ts`, its i18n namespace and `layout.*` / `navigation.*` keys in all 11 locales (the i18n test likely enforces parity), and any mention in `Layout` or `Navigation` tests.

| Candidate | Delete whole | Edit | Lines | Deps freed | Advice |
|---|---|---|---|---|---|
| Brain Lab | `pages/BrainLab.tsx`, `components/brain/`, `lib/brain.ts`, their tests (`pages/__tests__/BrainLab*`, `lib/__tests__/brain*`) | router, navigation, `lib/api.ts` (type import and about 20 lines at the end), `Navigation.test.tsx`, `brainLab` i18n (134 keys x 11) | about 2,200 (1,300 source) plus about 1,500 locale lines | none | remove |
| Orphans | `backtest/BacktestCharts.tsx` (426), `portfolio/PortfolioCompatibilityBadge.tsx` (29), `lib/cadence.ts` (82) and its test | none expected | about 600 | none | remove |
| ResearchJourney | page and test | router, its i18n | about 340 | none | remove (unreachable) |
| Home `/about` | page | router, `Layout` footer link, `home` i18n | 68 | none | remove |
| ResearchArtifacts | page, its tests, `researchArtifactExport` test | router, navigation, `lib/api.ts`, i18n | about 1,070 | none | owner decides |
| Correlation | page, `charts/{CorrelationMatrix,RegimeTimeline}`, tests | router, navigation, Dashboard links, `lib/api.ts`, i18n; keep `useAnalysisState` while OptionsLab stays | about 560 | none | owner decides |
| Options Lab page | page, `components/options/*` except `GreeksCards`, `OptionsScenarioMatrix`, `lib/optionsExport`, tests | router, navigation, Dashboard links, i18n. Keep `lib/options`, `OptionsPayoffChart`, `GreeksCards` for chat | about 3,200 | none | owner decides; chat keeps its option widgets |
| Compare and Reports | both pages and tests | router, navigation, Dashboard link, i18n | about 1,030 | none | owner decides; then `/runs/{id}` is reached only from Dashboard and chat |
| Backtesting Lab | page, `backtest/{ReplayPanel,SetupBar,BacktestPerformanceSummary}`, `run/TradesTab`, `lib/backtestStyles`, tests | router, navigation, Dashboard links, i18n. `BrainReplay` also uses ReplayPanel parts, so remove brain first | about 2,800 | none | owner said keep internal features; low priority |
| RunDetail | page, its charts, `run/*`, libs | `RunCompleteCard` and Dashboard/Reports links | about 4,300 | none | **keep**: chat links to it |
| OrderProposalCard | component and test | `Agent.tsx`, `lib/api.ts` | about 200 plus handler | none | ask: unwired feature or future work |

Packages in `vibe-trading/package.json` with no import found, independent of any feature removal:

- `motion`: no import. Likely removable.
- `@tailwindcss/vite` (v4): no import; the build uses Tailwind 3 through postcss. Likely removable.
- `@fontsource/inter`, `@fontsource/jetbrains-mono`: no import; font files are copied into `public/fonts` (the LICENSE there names them). Likely removable.
- `@openuidev/lang-core`, `react-is`, `esbuild`: no direct import, probably peer requirements. Verify before touching.

No single feature removal above frees a runtime dependency (`recharts` stays for the journal, `echarts` for dashboard and chat, `katex` and `highlight.js` for chat).

Backend routes and agent tools behind removed screens are separate work. The owner asked to keep internal features, so this map covers the UI only. If brain routes are removed from the backend, `shared/generated/api.ts` does not need a change for brain (the routes are not in it).

## 6. Dead or orphan UI

- No non-test importer: `components/backtest/BacktestCharts.tsx`, `components/portfolio/PortfolioCompatibilityBadge.tsx`, `lib/cadence.ts`.
- Unreachable page: `pages/ResearchJourney.tsx`.
- Imported but never fed: `chat/OrderProposalCard` (no backend event), the `ui_frame` and `run_saved` mappings in `lib/reducers.ts`.
- Dead switch: the experimental-tabs filter in navigation.
- Every `lib/api.ts` facade method has at least one user.

## 7. UI quality signals (from code only)

- **Consistency.** Colors are tokenized and dark mode is covered, which is good. There are no shared form, table or button components, so each page styles its own. Copy is half translated: the keep-list screens (Dashboard, Intraday Edge, Portfolio, Runtime) are mostly hard-coded English while 11 locales are carried.
- **Largest files.** `lib/api.ts` 1590, `pages/Agent.tsx` 1539, `pages/Dashboard.tsx` 1232, `pages/RunDetail.tsx` 1076, `charts/CandlestickChart.tsx` 1006, `lib/intradayEdge.ts` 959, `intraday/LiveDeskView.tsx` 856. `Agent.tsx` is the riskiest to edit.
- **Test coverage by file presence** (tests not run, no coverage report): strong for chat, backtesting, options, workspace; fair for brain, settings, safety, portfolio; thin for Dashboard (87 lines) and Intraday Edge (no page or live-desk test), which are both on the keep list.

## Not verified

- No test, build, lint or running UI. Removal safety must be proven by `tsc`, vitest and `lint-ui.mjs` after each step.
- Whether the model ever writes OpenUI blocks in real chats.
- Peer dependency status of packages with no direct import.
- Backend usage of the routes listed (only the UI side was traced).
- `.env*` files were not read.
