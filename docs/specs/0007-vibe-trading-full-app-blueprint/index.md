# 0007. Vibe Trading full app blueprint from backend infra to frontend

**Date**: 2026-12-06
**Status**: Proposed (P1 lake door and P2 quant relocation implemented 2026-12-08; P3 to P6 open)

## Summary

Vibe Trading today is a working shell around the TradeX stack with uneven depth inside. The gateway client, market shaping, news aggregation, chat sessions with tools, and the intraday producer math are real, while persistence is almost entirely in process memory, the backtester is a second TypeScript engine, lake access runs through a spawned Python script beside the core HTTP API, and no order confirmation path reaches the core. This spec is the full app blueprint under spec 0004: it keeps the three plane decision, assigns every subsystem one home and one source of truth, and sequences the work so each phase ships working software. Spec 0006 remains the detailed build contract for the Intraday Edge page inside this blueprint.

## Requirements

**User stories**:
- As a trader opening any of the nineteen pages, I want every number to come from a named TradeX source with its session day and source label, so the page never shows invented prices and I can tell a lake value from a live broker value at a glance.
- As a trader using chat, I want the agent to answer from verified tools (quotes, history, lake SQL, fundamentals, portfolio, backtests on the core engine), to stream its work over SSE, and to never place an order without my confirmation through the same path every other order uses.
- As an operator, I want one command to boot gateway, core, and this app with a health check that proves each plane, and I want my sessions, runs, settings, watchlists, and journal to survive a restart of any one process.
- As a maintainer, I want one place for each kind of logic: feeds in the gateway client, lake and quant and execution in the core, shaping and proposals in the Node layer, and presentation in the browser, with tests wired to one command per side.

**Acceptance criteria** (the contract, each criterion is IDed and independently checkable):
- **AC-1**: Boot and health. One stack script starts gateway (8100), core (8000), and this app (3090) and waits for `GET /api/health` to report gateway ready, core ready, and bff ok. With any plane down, affected values degrade to unavailable with a visible marker, and no live path emits synthetic prices (the seeded demo runs stay possible only as labelled demo content).
- **AC-2**: One data path per concern. Live feeds, quotes, depth, news, fundamentals, and option chains reach the browser only through the BFF gateway client functions. Lake history, indicator compute, scanner runs, backtests, and guarded SQL run on the core. The spawned DuckDB bridge is retired once the core lake query route reaches parity, or kept only as a documented fallback behind the same BFF functions.
- **AC-3**: Quant single truth. Backtesting Lab, the agent `run_backtest` tool, correlation, and screening momentum or breadth math run on core engines (`BacktestEngine`, scanner definitions, analytics profiles). The TypeScript simulation engine is deleted after parity checks pass. Options payoff and Greeks stay as presentation math in the Node layer fed by gateway chain marks, with parity tests against gateway supplied Greeks where present.
- **AC-4**: Durable state. Agent sessions and goals, swarm runs, backtest runs, research artifacts and lab jobs, scheduled runs, LLM and data source settings, intraday workspace (spec 0006), and portfolio connection settings persist in core SQLite stores. Restarting the Node layer loses at most in flight streams. Two browser tabs writing the same entity get a conflict response, never a silent overwrite.
- **AC-5**: Agent plane. One orchestrator runs the bounded tool loop (max 6 steps, swarm max 4) over one tool registry: read tools only plus `propose_order` at proposal safety. Both providers (OpenRouter primary, Gemini direct) share the same tool list, system prompt builder, usage counting, and SSE event shape. Uploads stay on disk with size caps and path safe reads. A confirmed proposal (from chat or Intraday Edge) reaches core `POST /orders/bracket` with an idempotency key through one shared confirm implementation, and a refusal surfaces verbatim.
- **AC-6**: Frontend shape. The 2839 line API client splits by domain behind one facade so pages do not change imports. Cross boundary types live once in `shared/` (format, market view, OpenUI spec today; intraday, options, and run shapes migrate there as they are touched). Zustand stores hold ephemeral UI state only (agent streaming, sessions list cache). Chart library choice (amended 2026-12-24 for the trading workspace): OpenAlgo Charts draws price charts, ECharts stays for statistics, and Recharts goes once `ProcessJournalTab.tsx` and `BacktestCharts.tsx` have moved. No other chart dependency.
- **AC-7**: Live updates. A `/ws/ticks` relay on 3090 ref counts browser subscriptions and multiplexes one upstream connection to gateway `/v1/stream`. Pages that show live prices (Dashboard, Intraday Edge, Options Lab) consume it through one hook. SSE remains only for agent and swarm run events. Rest polling with stale markers stays as the fallback when the relay is absent (spec 0006 flow F6 pattern).
- **AC-8**: Test wiring. `npm run test:backend` runs the Node test suites, `npm run test:frontend` runs the Vitest suites, and `npm run lint` stays green. Parity fixtures pin any math that moves between TypeScript and Python (backtest metrics on a fixture symbol, breadth counts, fee vectors from spec 0006 Task 8).
- **AC-9**: Honest surface. Demo and catalog content is labelled as such: seeded runs say demo, the alpha catalog shows no IC or IR numbers until they are computed from the lake, dead connector profiles (Alpaca, Binance) are removed from settings or marked unavailable with no credential prompts, and Pixel Office stays behind the experimental gate (the only gated surface today).
- **AC-10**: One version and one config story. The app version comes from `package.json` everywhere (the health route currently hardcodes 0.1.19). `.env.example` documents every variable the server reads, including `PORT`, and defaults match the three plane ports (gateway 8100, core 8000, app 3090).

## Decision

**Chosen option**: Option 3 from spec 0004, completed: bounded three plane architecture with the Node layer as thin shaping, proposal, and streaming plane, the gateway as the only feed plane, and the core as the only lake, quant, persistence, and execution plane. Spec 0006 is the page level contract for Intraday Edge inside this blueprint. No new runtime is introduced. The DuckDB bridge script is treated as transitional scaffolding: the same guardrailed query service moves behind a core HTTP route, and the BFF lake functions keep their names so callers do not change.

**Implementation skills**: `codebase-design` (`local`, `/Users/apple/.gemini/config/skills/codebase-design/SKILL.md`)

## Feature design

**Layer map** (each layer names its files today and its home after the build):

- **L0 Processes and config.** `server.ts` (Vite middleware in dev, static dist in prod, `ensureSeededRuns` at boot), `backend/app.ts` (eight routers), `backend/services/config.ts` (env), `scripts/dev_stack.sh` (untracked, currently the boot path). Target: same files, version from package.json, stack script tracked in git, health aggregate is the readiness gate (workspaceRoutes.ts:35 pattern kept).
- **L1 Gateway client.** `backend/services/gateway.ts` (849 lines: quotes, batch quotes, history, batch history, depth, news, fundamentals, search, resolve, option chain, futures, portfolio). Target: the only module that speaks broker and Yahoo proxy HTTP. Add nothing except gaps found by tasks (resolve wrapper landed during the parallel work audited in rationale.md).
- **L2 Core client and lake access.** `coreClient.ts` today (health plus day collapsed history). Target: raw intraday history, indicator compute, scanner run, backtest run, workspace blob, lake query route (new, wrapping the existing guardrailed `QueryService` from `services/duckdb-analytics`), restrictions (spec 0006), orders. The DuckDB bridge (`scripts/duckdb_bridge.py`, 1414 lines, spawned per call by `duckdbService.ts`) retires into the core route; BFF lake functions (`screenUniverseMomentum`, `getMarketBreadth`, `queryDatalakeSql`, `getIntradayScreenerLake`, `syncDatalakeGaps`) keep signatures and switch transport.
- **L3 BFF domain services.** `marketData.ts` (shaping, provenance, budgets, session day rules; producer math for intraday landed there during the audit period), `marketNews.ts` (multi source news shaping), `optionsMath.ts` (BSM payoff and Greeks as presentation math over gateway marks), `portfolio.ts` (live gateway snapshot shaping). Target: no new quant judgement here. Correlation analysis moves to a core profile or compute call (Task in build plan phase 3); until then it stays with a parity note.
- **L4 Quant relocation.** `backtestEngine.ts` and `backtestData.ts` (TypeScript dual MA, RSI, Bollinger simulation, in memory run store, seeded demo runs) retire after core parity. `alphaZoo.ts` (hardcoded catalog with constant IC and IR stats) becomes catalog only rendering of formula and source code until a lake computed evaluation exists. Screening momentum and breadth already compute over the lake through the bridge; they move with L2 to the core route unchanged in math.
- **L5 Agent plane.** `geminiAgent.ts` (sessions Map, swarm runs, SSE attach per session, OpenRouter orchestrator at line 347, Gemini direct calls for titles and swarm steps, bounded steps 6 and 4), `openrouter.ts` (model catalog, completion, streaming with tool call parsing), `toolRegistry.ts` (17 tools: 16 read plus `propose_order`, proposal tokens in memory), `sessionRoutes.ts` (sessions, messages, goal plus evidence, swarm presets and runs, uploads, SSE ticket). Target: sessions, goals, swarm runs, and settings persist per AC-4. One confirm implementation serves chat proposals and Intraday Edge (spec 0006 Task 9). The OpenUI widget library from spec 0005 stays data bound through BFF reads only.
- **L6 Persistence plane.** Core SQLite stores: `WorkspaceStore` (blobs with revision, used by spec 0006), `AgentStore` (`interfaces/src/tradex_interfaces/agent/store.py`), plus a runs store added beside them for backtest run records. Node in memory state (`state.ts`: portfolio settings, pixel office, lab jobs, research artifacts, scheduled runs, LLM settings, channel state, live runtime) becomes cache only. Uploads stay as files under the uploads directory with metadata in the agent store.
- **L7 Frontend plane.** `frontend/router.tsx` (19 lazy pages, chunk reload guard, experimental gate for Pixel Office), `frontend/lib/api.ts` (2839 lines, split by domain behind one facade), `frontend/lib/intradayEdge.ts` plus `options.ts` (types duplicated with backend today, migrate to `shared/` as touched), `frontend/stores/` (zustand: agent, sessions), `frontend/hooks/` (useSSE, useAnalysisState, useChartLifecycle, useDarkMode, useLlmUsageCounter, useAlphaJob), `frontend/components/` (chat 24 files, charts 23, options, portfolio, intraday, layout, dashboard, settings, run, common), `frontend/i18n/` locales kept, `frontend/lib/openui/` widgets from spec 0005 kept data bound.
- **L8 Cross cutting.** Auth: SSE tickets (`/auth/sse-ticket`), core service token and gateway key server side only. Errors: `{detail}` shape from the app level handler, validation errors typed where they exist (backtest). Observability today is console logging plus the health aggregate; target adds per route source labels already present in market payloads and keeps that as the provenance surface. Testing per AC-8.

**API surface** (groups, not every route; existing paths are kept):

| Surface | Examples today | After build |
|---|---|---|
| Health and system | `GET /api/health`, `GET /api/system/update` | unchanged, version from package.json |
| Market | candles, overview, quote summary, heatmap, screener, correlation, macro volatility | unchanged paths, quant moved behind them |
| Intraday | state, demo, evaluate, candidates, heatmap sync, macro volatility | plus refresh, orders propose and confirm (spec 0006) |
| Agent | sessions CRUD, messages, cancel, events SSE, goal and evidence, swarm presets and runs, uploads, auth SSE ticket | same paths, persisted backing |
| Backtest and runs | `POST /api/backtest/simulate`, `/runs...` | same paths, core engine behind them, runs persisted |
| Options | payoff, chain shaping routes | same paths |
| Portfolio | connection settings, live snapshot | same paths, dead connector profiles removed |
| Alpha | catalog, bench, compare | catalog only until computed stats exist |
| Streaming | agent SSE today | plus `/ws/ticks` relay for live quotes and depth |

**Value sourcing**:

| Surface | Value shown | Source after build |
|---|---|---|
| Dashboard and market tiles | index levels, changes, breadth | Gateway batch quotes and history, lake breadth via core (AC-1, AC-2) |
| Screener rows | day change, pace, buckets | Batch quotes plus lake screener rows enriched live (spec 0006 Task 5 pattern, bridge retired by L2) |
| Backtest reports | Sharpe, drawdown, trades, curve | Core `BacktestEngine` over lake bars |
| Agent answers | quotes, history, SQL rows, backtest metrics | Tool registry reads listed in L5, each tool naming its plane |
| Agent orders | confirmation token, receipt | Proposal store in BFF, execution in core orders |
| Portfolio snapshot | holdings, positions | Gateway `/v1/portfolio` live read |
| Options payoff and Greeks | prices, Greeks | BSM presentation math over gateway chain marks |

**Key invariants**:

- No synthetic price on a live path. Synthetic series exist only behind the explicit opt in used by seeded demo runs, and demo content is labelled.
- The browser never holds gateway keys, core tokens, or broker credentials. Settings screens edit server side config records, never browser secrets. (Credential fields in today's connection profiles are metadata only and stay that way.)
- Tools are read or proposal. No tool submits an order. Confirmation tokens are single use, expire quickly, and confirm through one shared implementation.
- Stored state on the server is the truth. Browser drafts and Node caches recover from it after restart; a conflict surfaces and asks, it never silently wins.
- Lake access has one guardrailed door. Whether the transport is the core route or (transitionally) the bridge script, queries run through the duckdb analytics service limits, never ad hoc SQL execution from the Node layer.

**Security model**:

As spec 0004: keys and tokens server side only. New attention points from this audit: the SSE ticket endpoint exists and stays; swarm and session events carry tool output that can include account adjacent data (portfolio tool), so session reads stay behind the same server session cookie model the app already uses, and no new unauthenticated route is added by this build. Upload reads must stay path confined to the uploads directory (tool `read_uploaded_file`).

**Configuration required**:

- Existing: `PORT` (server.ts:9, default 3000, set 3090 in the running deployment; document it), `GATEWAY_URL`, `GATEWAY_API_KEY`, `CORE_API_URL`, `CORE_SERVICE_TOKEN`, `OPENROUTER_API_KEY`, `OPENROUTER_BASE_URL`, `GEMINI_API_KEY`, `FINNHUB_API_KEY`, `NEWS_API_KEY`, `VITE_ENABLE_EXPERIMENTAL_TABS`.
- Core side: `TRADEX_WORKSPACE_DB` optional override (file backed default verified, fastapi_app.py:320).
- New test wiring only: vitest as a dev dependency plus `test:frontend` script; no new runtime variable.

**Critical test scenarios**:

- Cold boot: stack script up, health green three planes, heatmap and screener answer with sources, verifies **AC-1**, **AC-2**
- Restart survival: create a session goal, a backtest run, and an intraday watchlist, restart Node only, all three read back, verifies **AC-4**
- Agent order: chat proposes an order, confirm submits once through core with idempotency key, reused token refused, verifies **AC-5**
- Backtest parity: fixture symbol metrics from the lab match core engine output for the same window, verifies **AC-3**, **AC-8**
- Lake query: agent SQL tool returns rows through the core route with guardrail limits after bridge retirement, verifies **AC-2**

## Testing and completeness gates

[testing.md](testing.md) holds the test authoring rule (failing test first for every task), the test layers, the AC traceability matrix, per phase exit gates, and the honest list of what automated tests will not prove. The Intraday Edge implementation plan already follows this rule task by task. Phases P1 to P6 must be decomposed into task plans with the same red, green, commit rhythm before coding starts on each phase. Baseline at blueprint time: backend suites pass 162 of 162 via tsx, frontend suites exist but have no declared runner yet (P0 wires them).

## Build plan

Phases extend spec 0004 phases 0 to 5 with the audit findings. Each phase ships working software and keeps the pages reachable.

1. **P0 Rebaseline.** Restart the running stack so disk code is what serves (the heatmap fix and intraday producer landed on disk during the audit while the live server still served old code). Commit the parallel work in the tree (intraday analytics producer wiring, lake screener hybrid, bridge script) as its own reviewed commits, then adjust spec 0006 plan Tasks 1, 3, 4, and 5 to consume `intradayAnalytics.ts` and the hybrid screener instead of recreating them. Wire `test:backend` and add vitest plus `test:frontend`. Satisfies **AC-8**, **AC-10**.
2. **P1 Lake door consolidation.** Core lake query route wrapping the existing guardrailed query service, BFF `duckdbService` functions switched to it behind their current signatures, bridge script kept as fallback for one release with a removal note. Gap sync moves to the same door (it already calls `SyncService` concepts in the bridge). Satisfies **AC-2**.
3. **P2 Quant relocation.** Backtest routes and the agent backtest tool switch to core `BacktestEngine` with a parity fixture, then `backtestEngine.ts` and the in memory run store are deleted and runs persist (P3 store lands first or blobs carry runs meanwhile). Correlation moves to a core compute or profile call. Options math stays with parity tests against gateway Greeks. Satisfies **AC-3**.
4. **P3 Persistence plane.** Sessions, goals, swarm runs, settings, research artifacts, lab jobs, and scheduled runs move to core stores (`AgentStore`, workspace blobs, runs store) with the Node layer as cache. Intraday workspace per spec 0006 Task 7. Restart survival test becomes a suite case. Satisfies **AC-4**.
5. **P4 Agent hardening.** One confirm implementation for chat and Intraday Edge proposals (spec 0006 Task 9 shape), provider settings persisted, upload read confinement tests, usage counters persisted with settings. This phase closes the current gap where proposal tokens exist but no confirm route reaches the core. Satisfies **AC-5**.
6. **P5 Streaming relay.** `/ws/ticks` with ref counting to gateway `/v1/stream`, `useLiveQuotes` hook, Dashboard and Options Lab migrated, Intraday Edge refresh loop remains as fallback. Satisfies **AC-7**.
7. **P6 Frontend and surface cleanup.** Domain split of `api.ts` behind the facade, shared type migration for intraday, options, and run shapes, AlphaZoo stats removed or computed, dead connector profiles removed, version single sourced, Pixel Office stays gated. Satisfies **AC-6**, **AC-9**, **AC-10**.

## Migration plan

**Strategy**: strangler by phase. Spec 0004 phases are reordered only where the audit showed the ground moved (lake door before quant relocation, because tools and screener already depend on the bridge). Every phase keeps route paths and page structure.

**Phases**:

1. P0 rebaseline, including reissuing the spec 0006 implementation plan against current disk state.
2. P1 lake door, P2 quant, P3 persistence (the spec 0004 backbone), then P4 agent confirm, P5 streaming, P6 frontend cleanup.

**Rollback**: each phase is behind the route paths that exist today. The bridge fallback keeps lake tools working if the core route misbehaves. Persistence phases write new stores beside the in memory ones and flip reads per entity, so a bad phase reverts to the cache path by config. The TypeScript backtest engine deletes only after parity and one release of core-backed labs.

**Risks**: the tree is being edited by parallel work today (audit snapshot 2026-12-06 evening IST), so P0 must land before other phases trust line numbers. The bridge spawns a Python process per query today; moving it behind core HTTP changes latency and failure modes and needs the parity checks in P1. Session persistence touches SSE attach semantics, so P3 must test reconnect after restart, not only storage.

## Consequences

**Positive**:

- Every page and every tool answer traces to one plane and one source, which ends the current split where the same question (backtest, breadth, screener) has three answers depending on the surface.
- Restart stops being an event. Sessions, runs, settings, and workspaces survive, which removes the seeded demo regeneration that currently papers over data loss at boot.
- The agent becomes safe to deepen: read tools are already bounded and typed, and one confirm path makes chat orders and Intraday Edge orders share the same guards.

**Negative / tradeoffs**:

- Three processes and a core boot discipline become required for full function. P0 and the health aggregate make that visible instead of silent, but a laptop that only runs the Node layer gets degraded pages by design.
- The lake data plane consolidation touches the busiest query paths (tools, screener, breadth). It needs parity tests and a fallback window, so it is sequenced before quant relocation rather than after.
- Deleting the TypeScript backtest engine removes the only backtester that works with core down. Demo seeded runs cover the offline case, labelled as demo.

**Neutral**:

- The browser draft patterns (localStorage for intraday, zustand for agent UI) remain as caches. The change is that the server copy becomes authoritative, which users will notice as resync prompts in rare conflicts.
- ECharts and Recharts both stay. Freezing the split by chart type avoids a chart migration nobody asked for.

## Follow up

- [ ] Streaming indicator push from core `/ws/stream` into chart pages after the ticks relay proves out.
- [ ] Footprint and orderflow tools for the agent once a tick tape reaches the Node layer (same gap as spec 0006).
- [ ] Seeding the corporate action store from a maintained source (spec 0006 Task 6 follow up).
- [ ] BSE symbols and fee tables when the core prices them.
- [ ] i18n coverage audit for new surfaces (locale files exist; coverage per page was not audited in this pass).

## Flows

[flows.md](flows.md) holds the request level flows: page data load pattern, agent chat turn with tool loop and SSE, swarm run, backtest run today and after relocation, lake query through bridge and core, order proposal confirm shared by chat and Intraday Edge, boot sequence, and the ticks relay target.

## Rationale

See [rationale.md](rationale.md) for the full audit inventory, per subsystem verdicts with file evidence, spec 0004 phase status, and the options record.
