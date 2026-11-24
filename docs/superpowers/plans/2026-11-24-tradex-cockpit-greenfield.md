# TradeX Cockpit Greenfield Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a standalone local-first Next.js research & backtest cockpit that uses a single read-only copilot agent connected to TradeX v4 over MCP.

**Architecture:** New standalone repo (`/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/tradex-cockpit`) with Next.js App Router + TypeScript. Server-side agent/MCP modules call TradeX read-only MCP tools; SQLite+Drizzle persists sessions/tool traces/runs/reports; rich UI renders chat, tool cards, charts, and reports. TradeX remains external source of truth.

**Tech Stack:** Next.js, React, TypeScript, pnpm, Tailwind CSS, shadcn/ui, Zod, Drizzle ORM, better-sqlite3, Vercel AI SDK, MCP stdio client, Lightweight Charts, Recharts, Vitest, React Testing Library, Playwright.

**Spec:** `docs/superpowers/specs/2026-11-24-tradex-cockpit-greenfield-design.md`

## Global Constraints

- **Read-only only:** no order placement/modification/cancellation tools, no broker credential/live toggle controls, no shell/code-execution tool for agent.
- **Boundary:** no imports from TradeX Python packages; no direct TradeX DB/file access. Integration only via configured external TradeX MCP command.
- **Evidence-first:** agent claims about data/backtests must be grounded in tool traces; tool failures surfaced explicitly, never faked.
- **Local single-user v1:** no auth/RBAC/cloud deployment; SQLite local persistence.
- **Typed contracts:** Zod validates env, tool args, tool results, and API payloads; UI consumes normalized types.
- **Tests required:** unit + integration(mock MCP) + UI states + Playwright smoke + allowlist safety test.
- **Repo:** standalone greenfield repo at `/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/tradex-cockpit`.

## Review Focus

- **Malformed/oversized MCP result** — app shows typed tool error card and persists error; agent does not claim success.
- **TradeX MCP unavailable/timeout** — connection/status shows unavailable, tool call becomes retryable error, UI remains usable.
- **Disallowed tool request/injection** — only `backtest`, `list_strategies`, `market_history` are callable; unknown/order-like tools rejected.
- **Partial data shape drift from TradeX** — Zod normalizer rejects/flags invalid payload instead of crashing UI.
- **Saved report references missing run** — report view renders explicit missing-artifact state, no silent empty charts.

## File Structure

- `package.json`, `pnpm-lock.yaml`, `tsconfig.json`, `next.config.ts`, `tailwind.config.ts`, `vitest.config.ts`, `playwright.config.ts`, `.env.example`, `.gitignore`, `README.md`
- `app/layout.tsx`, `app/page.tsx`, `app/globals.css` — app shell.
- `app/api/chat/route.ts` — streaming agent endpoint.
- `app/api/tradex/status/route.ts` — MCP connection status.
- `app/api/reports/route.ts` — save/list reports.
- `components/cockpit/*` — shell, sidebar, chat, tool cards, backtest panels, charts.
- `lib/config/env.ts` — Zod env config.
- `lib/db/schema.ts`, `lib/db/client.ts`, `lib/db/migrate.ts`, `lib/db/repo.ts` — persistence.
- `lib/mcp/client.ts`, `lib/mcp/types.ts` — MCP stdio manager.
- `lib/tradex/schemas.ts`, `lib/tradex/normalize.ts`, `lib/tradex/tools.ts` — allowlist + adapters.
- `lib/agent/prompt.ts`, `lib/agent/runner.ts`, `lib/agent/types.ts` — copilot.
- `lib/reports/build.ts` — report summaries.
- `tests/unit/*`, `tests/integration/*`, `tests/e2e/*` — tests.

---

### Task 1: Scaffold standalone repo

**Files:**
- Create: `/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/tradex-cockpit/**` (Next.js app)
- Test: `tests/unit/smoke.test.ts`

**Interfaces:**
- Produces: runnable Next.js TS app, pnpm scripts (`dev`, `build`, `test`, `test:e2e`, `db:migrate`, `lint`).

- [ ] **Step 1: Create repo and scaffold Next.js app**
  Run: `pnpm create next-app tradex-cockpit --ts --tailwind --eslint --app --src-dir false --import-alias "@/*" --use-pnpm` in sibling directory (or equivalent non-interactive scaffold). Ensure repo is git-initialized.
- [ ] **Step 2: Install dependencies**
  Run: `pnpm add zod drizzle-orm better-sqlite3 @ai-sdk/openai @ai-sdk/anthropic ai @modelcontextprotocol/sdk lightweight-charts recharts lucide-react class-variance-authority clsx tailwind-merge` and dev deps `vitest @testing-library/react @testing-library/jest-dom @testing-library/user-event jsdom @types/better-sqlite3 drizzle-kit playwright @playwright/test`.
- [ ] **Step 3: Add baseline config/scripts**
  Add `vitest.config.ts`, `playwright.config.ts`, `.env.example`, update `package.json` scripts, add `tests/unit/smoke.test.ts` asserting `true===true` and app config exports.
- [ ] **Step 4: Run tests/build smoke**
  Run: `pnpm test --run` and `pnpm build`
  Expected: PASS/build succeeds.
- [ ] **Step 5: Commit**
  ```bash
  git add -A
  git commit -m "chore: scaffold tradex cockpit app"
  ```

### Task 2: Env config and DB schema

**Files:**
- Create: `lib/config/env.ts`, `lib/db/schema.ts`, `lib/db/client.ts`, `lib/db/migrate.ts`, `drizzle.config.ts`
- Test: `tests/unit/env.test.ts`, `tests/unit/db.test.ts`

**Interfaces:**
- Produces: `getEnv(): Env`, `getDb()`, Drizzle schema/migrations for sessions/messages/tool_calls/backtest_runs/reports.

- [ ] **Step 1: Write failing tests**
  `env.test.ts`: missing required env throws clear error; defaults applied for optional. `db.test.ts`: can insert session/message/tool_call/run/report and query by session.
- [ ] **Step 2: Run tests to verify fail**
  Run: `pnpm test --run tests/unit/env.test.ts tests/unit/db.test.ts`
- [ ] **Step 3: Implement env schema + DB**
  `Env` Zod schema includes `TRADEX_MCP_COMMAND`, `TRADEX_MCP_ARGS`, `TRADEX_MCP_CWD`, `AGENT_PROVIDER`, `AGENT_MODEL`, provider keys optional by provider, `DATABASE_PATH`. Schema uses SQLite tables from spec. `migrate.ts` runs Drizzle migrations programmatically.
- [ ] **Step 4: Run tests/migration**
  Run: `pnpm test --run tests/unit/env.test.ts tests/unit/db.test.ts && pnpm db:migrate`
- [ ] **Step 5: Commit**
  `git add ... && git commit -m "feat: add env config and sqlite schema"`

### Task 3: MCP stdio manager

**Files:**
- Create: `lib/mcp/types.ts`, `lib/mcp/client.ts`
- Test: `tests/integration/mcp-client.test.ts`, `tests/unit/mcp-errors.test.ts`

**Interfaces:**
- Produces: `TradexMcpClient` with `status()`, `connect()`, `listTools()`, `callTool(name,args,opts)`, `close()`. Typed errors: `TradexUnavailable`, `ToolTimeout`, `ToolFailed`, `InvalidToolResult`.

- [ ] **Step 1: Write failing integration tests using mock MCP stdio server**
  Cover: successful `initialize` + `tools/list`; `tools/call` success; timeout; malformed JSON result; transport drop then one restart.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/integration/mcp-client.test.ts`
- [ ] **Step 3: Implement MCP manager**
  Use `@modelcontextprotocol/sdk` stdio client/transport. Spawn command from env; startup timeout; per-call timeout; one restart on transport failure; no unbounded retries. Normalize errors to typed objects.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/integration/mcp-client.test.ts tests/unit/mcp-errors.test.ts`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add tradex mcp stdio manager"`

### Task 4: TradeX read-only tool adapters

**Files:**
- Create: `lib/tradex/schemas.ts`, `lib/tradex/normalize.ts`, `lib/tradex/tools.ts`
- Test: `tests/unit/tradex-tools.test.ts`, `tests/unit/tradex-normalize.test.ts`

**Interfaces:**
- Produces: allowlisted tool defs `TRADEX_TOOLS`, `callTradexTool(name,args,client)`, normalized types `StrategySummary[]`, `MarketHistoryResult`, `BacktestResult`.
- Consumes: `TradexMcpClient`.

- [ ] **Step 1: Write failing tests**
  Include allowlist safety: rejects `place_order`/unknown tool. Schema drift: invalid backtest payload returns typed parse error. Normalizes happy-path MCP payloads.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/tradex-tools.test.ts tests/unit/tradex-normalize.test.ts`
- [ ] **Step 3: Implement adapters**
  Hardcode allowlist to `backtest`, `list_strategies`, `market_history`. Zod arg schemas; result normalizers tolerant of minor extra fields but strict on required fields. Map to UI-stable shape.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/unit/tradex-tools.test.ts tests/unit/tradex-normalize.test.ts`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add read-only tradex tool adapters"`

### Task 5: Agent runner and chat API

**Files:**
- Create: `lib/agent/prompt.ts`, `lib/agent/types.ts`, `lib/agent/runner.ts`, `app/api/chat/route.ts`
- Test: `tests/unit/agent-policy.test.ts`, `tests/integration/chat-route.test.ts`

**Interfaces:**
- Produces: `runCockpitAgent({sessionId,messages})` streaming response/events; POST `/api/chat` SSE/stream.
- Consumes: DB repo, TradeX adapters, env model config.

- [ ] **Step 1: Write failing tests**
  Policy test: tool registry exposes only allowlisted read-only tools. Chat integration test with mocked LLM+mock MCP: tool call persisted, assistant response streamed, tool error surfaced.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/agent-policy.test.ts tests/integration/chat-route.test.ts`
- [ ] **Step 3: Implement runner**
  System prompt enforces evidence-first/no execution. Use Vercel AI SDK streaming with tool calls. Persist user/assistant/tool messages and tool_calls rows. Cap tool calls per turn. Convert tool errors to structured assistant-visible result.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/unit/agent-policy.test.ts tests/integration/chat-route.test.ts`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add read-only cockpit agent runner"`

### Task 6: Persistence repositories and reports

**Files:**
- Create: `lib/db/repo.ts`, `lib/reports/build.ts`, `app/api/reports/route.ts`
- Test: `tests/unit/repo.test.ts`, `tests/unit/reports.test.ts`

**Interfaces:**
- Produces: repo functions for sessions/messages/tool calls/runs/reports; report builder from backtest runs.
- Consumes: DB schema/client.

- [ ] **Step 1: Write failing tests**
  Repo: create/list session, append messages/tool calls, save backtest run, save report. Report: missing run produces explicit missing-artifact marker.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/repo.test.ts tests/unit/reports.test.ts`
- [ ] **Step 3: Implement repos/reports**
  Keep SQL/Drizzle queries small and typed. Report summary includes params, key metrics, caveats, and run ids.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/unit/repo.test.ts tests/unit/reports.test.ts`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add persistence repos and reports"`

### Task 7: Cockpit UI shell and connection status

**Files:**
- Create: `app/page.tsx`, `app/layout.tsx`, `components/cockpit/shell.tsx`, `components/cockpit/sidebar.tsx`, `components/cockpit/status-card.tsx`, `app/api/tradex/status/route.ts`
- Test: `tests/unit/status-card.test.tsx`

**Interfaces:**
- Produces: rich shell layout, TradeX connection status card, session/report navigation.
- Consumes: `/api/tradex/status`.

- [ ] **Step 1: Write failing UI test**
  Status card renders connected/unavailable/error states with actionable text.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/status-card.test.tsx`
- [ ] **Step 3: Implement UI shell/status route**
  Status route uses MCP manager `status()`/light probe; no secrets exposed. Shell has left rail, center workspace, contextual panel.
- [ ] **Step 4: Run tests/build**
  Run: `pnpm test --run tests/unit/status-card.test.tsx && pnpm build`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add cockpit shell and tradex status"`

### Task 8: Chat UI and tool cards

**Files:**
- Create: `components/cockpit/chat.tsx`, `components/cockpit/message-list.tsx`, `components/cockpit/tool-card.tsx`, `components/cockpit/composer.tsx`
- Modify: `app/page.tsx`
- Test: `tests/unit/tool-card.test.tsx`, `tests/unit/chat.test.tsx`

**Interfaces:**
- Produces: streaming chat UI rendering user/assistant/tool states.
- Consumes: `/api/chat` stream events.

- [ ] **Step 1: Write failing UI tests**
  Tool card renders loading/success/error; chat renders assistant stream and persisted messages.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/tool-card.test.tsx tests/unit/chat.test.tsx`
- [ ] **Step 3: Implement chat/tool UI**
  Use streaming UI pattern; tool cards show name, args summary, timing, status, normalized output/raw toggle. Errors clearly labeled.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/unit/tool-card.test.tsx tests/unit/chat.test.tsx`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add chat workspace and tool cards"`

### Task 9: Backtest charts, tables, and report view

**Files:**
- Create: `components/cockpit/backtest-panel.tsx`, `components/cockpit/equity-chart.tsx`, `components/cockpit/metrics-table.tsx`, `components/cockpit/report-view.tsx`
- Test: `tests/unit/backtest-panel.test.tsx`, `tests/unit/report-view.test.tsx`

**Interfaces:**
- Produces: rich backtest visualization and saved report view.
- Consumes: normalized `BacktestResult`, report artifacts.

- [ ] **Step 1: Write failing tests**
  Backtest panel renders metrics/chart/table for valid result; missing fields show explicit unavailable state; report view handles missing run.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test --run tests/unit/backtest-panel.test.tsx tests/unit/report-view.test.tsx`
- [ ] **Step 3: Implement visual components**
  Use Lightweight Charts/Recharts. No fake values; format numbers/dates clearly. Save-report action calls `/api/reports`.
- [ ] **Step 4: Run tests**
  Run: `pnpm test --run tests/unit/backtest-panel.test.tsx tests/unit/report-view.test.tsx`
- [ ] **Step 5: Commit**
  `git commit -m "feat: add backtest visualization and reports"`

### Task 10: Mock MCP, E2E smoke, safety checks, docs

**Files:**
- Create: `tests/integration/mock-tradex-mcp.ts`, `tests/e2e/cockpit.spec.ts`, `README.md`, `.env.example` (finalize)
- Test: `tests/e2e/cockpit.spec.ts`, all unit/integration tests

**Interfaces:**
- Produces: reproducible local smoke path and safety checks.
- Consumes: whole app.

- [ ] **Step 1: Write failing E2E smoke test**
  Flow: app starts with mock MCP; user sends "backtest..." prompt; tool card appears; metrics/chart/report save visible.
- [ ] **Step 2: Run to verify fail**
  Run: `pnpm test:e2e`
- [ ] **Step 3: Implement mock MCP and docs**
  Mock MCP supports `list_strategies`, `market_history`, `backtest`. README documents setup, env, TradeX MCP command, safety boundaries, and test commands.
- [ ] **Step 4: Run full verification**
  Run: `pnpm test --run && pnpm build && pnpm test:e2e`
  Expected: PASS.
- [ ] **Step 5: Commit**
  `git commit -m "feat: add mock mcp e2e smoke and docs"`

## Self-Review

- **Spec coverage:** architecture, components, data flow, UI, agent/safety, persistence, errors, tests, dev setup, acceptance criteria all mapped to Tasks 1-10. Follow-up items left out of v1 by design.
- **Step scan:** each step has an action and verifiable command/result. No "TBD" or "add appropriate validation".
- **Type consistency:** `TradexMcpClient`, allowlist tool names, normalized result types, repo function intent consistent across tasks.
- **Review focus:** all five listed risks have corresponding tests/tasks (parse/drift, unavailable, allowlist, schema drift, missing report run).
- **Proportion:** plan is detailed but code-light; signatures/names/commands specified, bodies left to implementer.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-11-24-tradex-cockpit-greenfield.md`. User explicitly requested immediate implementation ("go ahead start working stop asking questions and start building and testing"); proceed with **Subagent-driven** where useful, otherwise execute directly in this session while keeping tests green and committing logical chunks in the new repo.
