# 0004. Unify vibe trading BFF with TradeX gateway and core runtime

**Date**: 2026-12-06
**Status**: In Progress

## Summary

This architecture decision unifies the `vibe-trading` web interface with the existing `tradex_gateway` broker data hub, the Python `tradex_interfaces` execution and analytics service, and the local Parquet datalake under `v4/data/`. The Express backend in `vibe-trading` becomes a thin backend for frontend layer and agent orchestrator instead of duplicating market feeds, backtesting engines, and in memory stubs. Every market number shown in the browser or cited by AI chat comes either from a verified upstream source or carries an explicit `unavailable` state.

## Context

The repository already holds a three part Python trading stack. First, `tradex_gateway` on port `8100` pools `dhan`, `upstox`, and `yahoo` feeds behind uniform HTTP and WebSocket endpoints with cooldown and rate budget protection. Second, `tradex_interfaces` on port `8000` exposes deterministic simulation via `BacktestEngine`, the `ScreeningPipeline`, SQLite persistence in `AgentStore` and `WorkspaceStore`, and guarded order placement backed by `ReplayGuard` and idempotency keys. Third, `v4/data/` stores daily OHLCV history and fundamentals in Parquet files across 500 NSE symbols.

Alongside that stack sits `v4/vibe-trading/`, a cloned React and Express workspace running on port `3090`. While earlier work connected parts of `vibe-trading` to `tradex_gateway`, major subsystems still run separately in volatile memory: a duplicate JavaScript backtester, serial HTTP polling instead of batch or WebSocket streaming, synthetic `local_sim` series generated silently when upstream feeds miss, a chat runner that lacks OpenRouter function calling, and unbacked mock endpoints across research labs, paper accounts, and experimental tabs.

Leaving two disconnected backends in place causes number drift between Node and Python, hides real feed outages behind fabricated numbers, loses user sessions on restart, and prevents AI chat from querying brokers, derivatives chains, fundamentals, portfolio exposure, or datalake backtests safely.

## Requirements

**User stories**:
- As a trader using AI chat, I want the assistant to inspect live quotes, symbol search results, option chains, futures, news, fundamentals, uploaded files, portfolio holdings, and datalake backtests through verified tools so answers cite real figures.
- As a trader viewing market dashboards, I want fast batch and streaming prices with clear provenance so missing feeds appear as unavailable rather than invented random prices.
- As a quant researcher, I want web UI backtests, factor screens, research jobs, and paper trading to run against the Python `BacktestEngine` and `v4/data/` Parquet lake so web results match core reports with zero discrepancy.
- As a risk conscious operator, I want chat order proposals to require explicit human confirmation and server side idempotency checks before reaching any broker execution endpoint.

**Acceptance criteria**:
- **AC-1**: `GET /api/health` in `vibe-trading` aggregates live readiness from `tradex_gateway` (`GATEWAY_URL`) and `tradex_interfaces` (`CORE_API_URL`), and a shared startup script launches all three services cleanly.
- **AC-2**: Experimental mock routes such as `pixelOffice` stay hidden from primary navigation unless `VITE_ENABLE_EXPERIMENTAL_TABS` is enabled.
- **AC-3**: The gateway client in `vibe-trading` exposes batch quotes (`POST /v1/quotes`), batch history (`POST /v1/history/batch`), batch fundamentals (`POST /v1/fundamentals/batch`), instrument search and resolve (`GET /v1/instruments/search`, `GET /v1/instruments/resolve`), futures (`GET /v1/futures/{underlying}`), and expired derivatives (`GET /v1/expired/*`), falling back cleanly to single calls when talking to an older gateway stub.
- **AC-4**: Live market routes (`loadMarketSeries`, `getMarketOverview`, `getGatewayQuoteSummary`, `getIndianSectorHeatmap`, `getIndianIntradayScreener`, `getMacroVolatilitySeries`, `computeCorrelationAnalysis`, `buildIndianCandidateFromMarket`) check `tradex_gateway` first, check the `tradex_interfaces` Parquet history endpoint second, and return `source: "unavailable"` with blanked UI figures when neither answers, rather than emitting silent `local_sim` numbers unless synthetic fallback is explicitly requested.
- **AC-5**: OpenRouter streaming in `openrouter.ts` parses streamed tool calls, and `AgentOrchestrator` runs a bounded multi turn tool loop (`MAX_STEPS = 6`) with Zod validated schemas, dynamic instrument resolution, parsed file uploads, and read only Swarm tool execution.
- **AC-6**: A WebSocket relay (`/ws/ticks`) on port `3090` ref counts browser subscriptions and multiplexes one upstream connection to `tradex_gateway` `/v1/stream`.
- **AC-7**: `BacktestingLab`, `ResearchLab`, `AlphaZoo`, and `HistoryStorageSettings` run on `tradex_interfaces` engines and `v4/data/` Parquet storage, removing duplicate JavaScript backtest simulation.
- **AC-8**: Sessions, goals, research artifacts, scheduled runs, and paper trading persist in SQLite via `tradex_interfaces`, and order actions from chat or `IntradayEdge` pass through an explicit confirmation token and `Idempotency-Key` check before calling `POST /orders`.

## Options considered

### Option 1: Port Python core logic into Node.js

Rewrite Parquet readers, `BacktestEngine`, `ScreeningPipeline`, technical indicators, and order risk guards inside `vibe-trading/backend/` in TypeScript so only one backend process runs besides the gateway.

**Pros**:
- One backend process serves HTTP, WebSocket, and React assets on port `3090`.
- Zero inter process HTTP overhead for backtests and indicators.

**Cons**:
- Duplicates tens of thousands of lines of tested Python quant, replay, and order safety logic.
- Breaks the repository zero discrepancy invariant by introducing numeric and calendar drift between JavaScript and Python.
- Requires heavy native Parquet and math bindings in Node.

### Option 2: Replace vibe trading backend with FastAPI directly

Delete the Express layer inside `vibe-trading/backend/` and serve React directly from `tradex_interfaces`, porting OpenRouter streaming, market heatmaps, and options payoff endpoints into Python.

**Pros**:
- Eliminates Node at runtime cleanly.
- Places UI routes next to SQLite and `BacktestEngine`.

**Cons**:
- Discards existing tested TypeScript market analytics, options payoff grids, SSE formatting, and OpenRouter model catalog features.
- Slows iterative UI changes by coupling frontend delivery cycles to Python API releases.

### Option 3: Bounded three plane architecture (Gateway, Python Core, Thin BFF)

Keep `tradex_gateway` (`:8100`) as the broker and live feed plane, keep `tradex_interfaces` (`:8000`) as the datalake, deterministic quant, persistence, and execution plane, and refactor `vibe-trading` (`:3090`) into a thin backend for frontend plus OpenRouter tool orchestrator.

**Pros**:
- Preserves the Python zero discrepancy core, Parquet lake, and order safety guards with zero ported quant code.
- Reuses and simplifies existing TypeScript BFF routes, options math UI shapers, and React components.
- Establishes clean, testable adapters (`GatewayClient`, `CoreEngineClient`, `WsTickRelay`, `ToolRegistry`) with clear ownership per plane.

**Cons**:
- Runs three coordinated local processes in development and requires a shared health endpoint and startup script.

## Decision

**Chosen option**: Option 3: Bounded three plane architecture (Gateway, Python Core, Thin BFF)

All three runtimes operate in a strict layered division where `tradex_gateway` owns broker feeds, `tradex_interfaces` owns Parquet history, deterministic quant engines, SQLite state, and order execution, and `vibe-trading` owns the React experience, UI route shaping, WebSocket multiplexing, and OpenRouter tool orchestration.

**Implementation skills**: `codebase-design` (`local`, `/Users/apple/.gemini/config/skills/codebase-design/SKILL.md`)

## Rationale

Option 3 honours both the existing Python zero discrepancy investment and the polished React workspace in `vibe-trading` without rewriting complex numerical engines or order safety guards. By confining `vibe-trading` to BFF orchestration, WebSocket fanning, and LLM tool dispatch, each module becomes deeper and smaller while every domain calculation keeps a single source of truth.

## Feature design

**Data model sketch**:
- `MarketSeriesResult`: `{ bars: OhlcvBar[]; source: "gateway" | "yahoo" | "datalake" | "unavailable" | "local_sim"; fallback_reason?: string }`.
- `HealthAggregate`: `{ status: "ok" | "degraded"; version: string; bff: ComponentStatus; gateway: GatewayHealthStatus; core: CoreHealthStatus }`.
- `ToolDefinition`: `{ name: string; description: string; safety: "read" | "proposal"; parameters: ZodSchema; execute: (args, ctx) => Promise<unknown> }`.
- `OrderProposal`: `{ proposal_id: string; confirmation_token: string; expires_at: string; instrument: string; side: "BUY" | "SELL"; quantity: number; order_type: string; product: "MIS" | "CNC" | "NRML" }`.

**API surface**:
| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `/api/health` | GET | none | aggregated gateway, core, bff status | none | 200 degraded flag |
| `/api/instruments/search` | GET | `q`, `asset_class`, `limit` | array of matching instruments | none | 400, 503 |
| `/api/instruments/resolve` | GET | `q`, `asset_class` | canonical id plus per broker map | none | 400, 404, 503 |
| `/options/futures` | GET | `ticker`, `broker` | futures contracts for underlying | none | 400, 503 |
| `/options/expired/options` | GET | `ticker`, `expiry` | expired option chain list | none | 400, 503 |
| `/options/expired/futures` | GET | `ticker`, `expiry` | expired future contract list | none | 400, 503 |
| `/options/expired/candles` | GET | `key`, `interval`, `from`, `to` | expired derivative bars | none | 400, 503 |
| `/ws/ticks` | WS | subscribe `instruments[]`, `mode` | multiplexed live quote and depth frames | optional key | 1008, 1013 |
| `/api/orders/confirm` | POST | `confirmation_token`, `Idempotency-Key` | Core `OrderReceipt` | session + token | 403, 409, 422 |

**Value sourcing**:
| Action | Value produced or displayed | Source |
|---|---|---|
| Render aggregated health | gateway, broker, and core readiness | Live HTTP probes to `GATEWAY_URL/v1/health` and `CORE_API_URL/health/ready` |
| Price overview and heatmap tiles | `last`, `change_1d_pct`, `source` | Gateway `POST /v1/quotes` and `POST /v1/history/batch`, else Core Parquet lake, else `unavailable` |
| Resolve chat or screener ticker | canonical `NSE:`, `IDX:`, `NFO:`, `MCX:`, `YH:` id | Gateway `GET /v1/instruments/resolve` and `gatewaySeriesIds` |
| Run AI backtest tool | Sharpe, drawdown, trades, equity curve | `tradex_interfaces` `BacktestEngine` via `POST /api/charts/backtest` |
| Render unavailable cell | `"—"` and `"unavailable"` tag | Shared helpers `isSyntheticMarketRow` and `liveText` in `vibe-trading/shared/format.ts` |

**Key invariants**:
- No live market endpoint emits synthetic random prices (`local_sim`) unless synthetic fallback is explicitly requested for testing or simulation.
- Chat tools never execute live or paper broker orders directly; write capable tools emit confirmation tokens only.
- `ParquetMarketProvider` and `BacktestEngine` in Python remain the single truth for historical backtesting and datalake coverage.
- Dates normalized to IST session days match broker candle stamps.

**Security model**:
- `GATEWAY_API_KEY`, `CORE_SERVICE_TOKEN`, and `OPENROUTER_API_KEY` remain server side inside `vibe-trading` and Python processes and never serialize to browser bundles.
- `OrderProposal` tokens expire after short TTL and require user confirmation plus `Idempotency-Key` forwarded to `tradex_interfaces` `/orders`.

**Configuration required**:
- `GATEWAY_URL`: base URL for `tradex_gateway` (default `http://127.0.0.1:8100`).
- `CORE_API_URL`: base URL for `tradex_interfaces` (default `http://127.0.0.1:8000`).
- `CORE_SERVICE_TOKEN`: optional bearer token when calling protected `tradex_interfaces` routes.
- `VITE_ENABLE_EXPERIMENTAL_TABS`: boolean string enabling quarantined experimental UI routes (default `false`).

## Build plan

- **Phase 0: Config, health aggregation, navigation gating, and stack script**: Add typed service configuration (`config.ts`), aggregate `/api/health` across gateway and core, gate `pixelOffice` behind `VITE_ENABLE_EXPERIMENTAL_TABS`, and create `v4/scripts/dev_stack.sh`. Satisfies AC-1 and AC-2.
- **Phase 1: Complete gateway client, core parquet history fallback, derivatives routes, and honest provenance**: Extend `gateway.ts` with batch quotes, batch history, batch fundamentals, instrument search and resolve, futures, and expired derivatives; add `coreClient.ts` parquet history fallback; remove silent `local_sim` fallback on live paths in `marketData.ts`; expose search, futures, and expired endpoints in `marketRoutes.ts` and `optionsRoutes.ts`. Satisfies AC-3 and AC-4.
- **Phase 2: Multi turn OpenRouter tool loop and uploaded file grounding**: Extend `openrouter.ts` chunk parser for incremental `delta.tool_calls`, build Zod validated `ToolRegistry` and `AgentOrchestrator`, replace regex routing in `geminiAgent.ts`, persist `/upload` attachments for inspection, and enable tool use inside Swarm agents. Satisfies AC-5.
- **Phase 3: Live WebSocket tick relay**: Add `ws` server on `/ws/ticks` inside `server.ts`, ref count subscriptions against gateway `/v1/stream`, and add `useLiveQuotes` React hook for Dashboard, Intraday Edge, and Options Lab. Satisfies AC-6.
- **Phase 4: Core quant and Parquet datalake unification**: Connect `BacktestingLab`, `ResearchLab`, `AlphaZoo`, and `HistoryStorageSettings` to `tradex_interfaces` endpoints over `v4/data/`, retiring `backtestEngine.ts` and synthetic `alphaZoo.ts`. Satisfies AC-7.
- **Phase 5: Persistent workspace, Paper Trading, guarded order execution, and stub cleanup**: Move sessions, goals, artifacts, and scheduled runs to Core SQLite; replace synthetic `paperAccounts` with a Core `Paper` session; wire `OrderProposal` confirmation flow to Core `POST /orders`; remove dead connection and `ALPACA` stubs. Satisfies AC-8.

## Consequences

This unification eliminates duplicate pricing and simulation code while giving every screen in `vibe-trading` an honest data trail. The main operational tradeoff is running both Python services alongside `vibe-trading`, which Phase 0 mitigates through a single health aggregator and unified launcher script.

## Follow up

- Intraday Edge rebuild tracked in `docs/specs/0006-intraday-edge-rebuild/` (landed 2026-12-08).
- Vibe Trading full-app blueprint tracked in `docs/specs/0007-vibe-trading-full-app-blueprint/`.
