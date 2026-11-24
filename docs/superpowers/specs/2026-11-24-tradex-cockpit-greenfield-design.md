# TradeX Cockpit — Greenfield Design

**Date:** 2026-11-24  
**Status:** Approved in chat (user directed: proceed with defaults, build and test)  
**Scope:** v1 local-first research & backtest cockpit

## Summary

Build a new standalone greenfield web app, **TradeX Cockpit**, as a separate repository. It provides a rich local-first UI for market research and backtesting, powered by a single evidence-first copilot agent. The app integrates with TradeX v4 only through read-only MCP/contract boundaries. No order placement, modification, cancellation, or live-trading controls in v1.

## Confirmed Decisions

| Decision | Choice |
|---|---|
| Project placement | New standalone repo/app (separate from `v4` workspace) |
| First workflow | Research & backtest cockpit |
| Agent model | Single copilot with tool use |
| UI form factor | Web app, local-first |
| Stack | Recommended TypeScript-first stack (selected below) |
| Persistence/auth | Local single-user, lightweight SQLite persistence |
| TradeX integration | External process, read-only MCP stdio; no TradeX package imports |
| Repo location (default) | Sibling path: `/Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/tradex-cockpit` |

## Goals

- Provide a rich, fast local cockpit for researching symbols, inspecting strategies, running backtests, and reviewing results.
- Make the agent useful and trustworthy by grounding claims in TradeX tool traces.
- Keep a clean safety boundary: TradeX remains deterministic source of truth; Cockpit stores only derived UI/report artifacts.
- Ship a greenfield codebase that is easy to extend to multi-agent/workflows later without reworking safety boundaries.

## Non-goals (v1)

- No order placement/modification/cancellation, no broker credential management, no live trading toggles.
- No multi-user auth, RBAC, or cloud deployment.
- No autonomous/background trading agents.
- No direct imports from TradeX Python packages or direct reads/writes to TradeX DB/files.
- No Vibe-Trading code vendored into TradeX core; Vibe-Trading remains reference only.

## Architecture

```text
[Browser UI]
    <-> [Next.js App Router / Route Handlers]
            <-> [Agent Orchestrator + MCP Client]
                    <-> stdio MCP <-> [TradeX v4 agent server (external)]
            <-> [SQLite (Drizzle) local persistence]
```

### Boundaries

- **TradeX v4**: external process and source of truth for strategies, history, and backtest execution.
- **Cockpit**: UI, agent orchestration, MCP adapter, local session/report persistence.
- **Contract**: read-only MCP tools only. Initial allowlist maps to current TradeX MCP tools: `backtest`, `list_strategies`, `market_history` (see `interfaces/src/tradex_interfaces/agent/tools.py` in TradeX v4).
- **Safety**: no dynamic arbitrary tool registration exposed to model; no shell/code-execution tool; no write-capable TradeX tools.

## Recommended Stack

- **App:** Next.js 15+ (App Router), React, TypeScript, pnpm
- **UI:** Tailwind CSS, shadcn/ui, Radix primitives, Lucide icons
- **Charts:** TradingView Lightweight Charts for candles/equity; Recharts for simple metrics where appropriate
- **Agent:** Vercel AI SDK tool-calling loop with provider-agnostic model config (OpenAI/Anthropic/OpenAI-compatible)
- **MCP:** Node MCP client over stdio, managed child process lifecycle
- **Validation:** Zod for env, tool args, tool results, API payloads
- **DB:** SQLite + Drizzle ORM + migrations
- **Tests:** Vitest + React Testing Library + Playwright; mock MCP server for integration/e2e

## Components

```text
tradex-cockpit/
  app/                    # routes, layouts, API route handlers
  components/             # UI: chat, tool cards, charts, tables, reports
  lib/
    agent/                # copilot runner, prompts, tool loop, streaming
    mcp/                  # stdio client manager, spawn/health/timeout/restart
    tradex/               # TradeX MCP tool adapters, schemas, normalizers
    db/                   # Drizzle schema, client, migrations, repositories
    reports/              # report builders/summaries
    config/               # env/schema/config
  tests/
    unit/
    integration/
    e2e/
```

### Component Responsibilities

- **UI shell**: cockpit layout, session nav, connection status, theme, responsive panels.
- **Chat workspace**: streaming assistant messages, tool-call cards, prompt composer, save-report action.
- **Backtest workspace**: metrics, equity/drawdown charts, trade table, parameter/data window, raw artifact.
- **MCP manager**: starts TradeX MCP command, initializes, invokes tools with timeout, maps transport failures, restarts once on broken transport.
- **TradeX adapters**: validate args, call MCP, parse/normalize results into stable UI types.
- **Agent runner**: evidence-first system prompt, allowlisted tools, max tool-call budget, streams events to UI, persists traces.
- **Persistence/repos**: sessions/messages/tool calls/runs/reports CRUD.

## Data Flow

1. User sends a prompt in a session.
2. Server persists user message and starts agent run.
3. Agent calls LLM with conversation + allowlisted tool specs.
4. LLM requests tool call; adapter validates args with Zod.
5. MCP manager invokes TradeX tool; timeout/retry rules applied.
6. Result/error normalized, persisted as tool trace, streamed to UI as a tool card.
7. Agent produces grounded summary; assistant message persisted.
8. User may save a report; report links session/run/artifacts.

## UI / UX

- **Aesthetic:** professional research terminal, dense but readable, dark-capable, minimal decorative clutter.
- **Layout:** left rail (sessions/reports), center chat/workspace, contextual right/bottom detail panel; drawers on small screens.
- **Key screens:** Cockpit home, Chat session, Backtest detail, Strategy/data explorer.
- **UX rules:** show TradeX connection state; render tool running/success/error/empty states; never fabricate data; tie claims to tool traces; keyboard-friendly composer.

## Agent / Tooling / Safety

- **Allowlisted tools:** `tradex.list_strategies`, `tradex.market_history`, `tradex.backtest`.
- **Evidence-first prompt:** agent must cite tool results/parameters; if tool fails or data missing, say so.
- **No execution:** no order/place/modify/cancel tools; no shell/code execution; no write-capable TradeX tools.
- **Validation/budgets:** Zod arg validation, per-tool timeout, max tool calls/turn, max payload size with stored raw artifact.
- **Audit trail:** persist tool name, args, normalized result/error, status, timing, correlation metadata.
- **Model config:** env-configured provider/model/key; clear startup/runtime error if missing.

## Persistence Model

SQLite (local, configurable path), Drizzle migrations.

- `sessions`: id, title, created_at, updated_at, status, metadata_json
- `messages`: id, session_id, role, content_json/text, created_at, metadata_json
- `tool_calls`: id, session_id, message_id, tool_name, args_json, result_json, error_json, status, started_at, ended_at, duration_ms
- `backtest_runs`: id, session_id, tool_call_id, strategy_id, instrument, timeframe, start_at, end_at, params_json, metrics_json, raw_result_json, created_at
- `reports`: id, session_id, title, summary_md, run_ids_json, created_at

## Error Handling

- Normalize MCP/transport/validation failures to `{code,message,details,retryable}`.
- UI displays actionable errors and safe retry for idempotent read-only tools.
- Agent receives structured tool errors and must not hallucinate a successful result.
- Partial failures are rendered partially with explicit warning.

## Testing Strategy

- **Unit:** Zod schemas, normalizers, MCP error mapping, report builders, agent policy (no disallowed tools).
- **Integration:** mock MCP stdio server covering success, timeout, malformed response, restart-after-transport-failure.
- **UI/component:** tool cards, charts/tables empty/error/loading states, session/report rendering.
- **E2E smoke (Playwright):** app boots against mock TradeX MCP; user asks for backtest; tool card + metrics/chart + saved report visible.
- **Safety tests:** registry contains only allowlisted read-only tools; no order-capable names exposed; agent prompt/policy includes no-execution rule.

## Local Dev / Env

```bash
pnpm install
cp .env.example .env.local
pnpm db:migrate
pnpm dev
```

Example env keys:
- `TRADEX_MCP_COMMAND` (e.g. `uv`)
- `TRADEX_MCP_ARGS` (e.g. `run --no-sync python -m tradex_interfaces.agent`)
- `TRADEX_MCP_CWD` (path to TradeX v4 repo)
- `AGENT_PROVIDER`, `AGENT_MODEL`, `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`
- `DATABASE_PATH`

## Acceptance Criteria (v1)

- Standalone repo boots locally with documented setup.
- App can connect to TradeX MCP and show connection status.
- Copilot can list strategies, fetch history, and run backtests through allowlisted tools only.
- Tool calls/results/errors are visible in UI and persisted locally.
- Backtest results render as rich metrics/charts/tables and can be saved as reports.
- Tests cover normalizers, MCP integration mock, UI states, e2e smoke, and tool allowlist safety.
- No order-capable tool or execution path exists.

## Risks

- **MCP lifecycle flakiness:** mitigate with manager, timeout, one restart, explicit UI state.
- **Schema drift with TradeX:** mitigate with Zod adapters and contract fixtures.
- **LLM hallucination:** mitigate with evidence-first prompt and tool-trace UI.
- **Scope creep into execution:** mitigate with hard allowlist, safety tests, and follow-up design gate.

## Follow-up (post-v1, separate specs)

- Multi-agent research team / workflow graph with checkpoints.
- Paper-trading workflow (explicit design + approvals + audit gates).
- Read-only live snapshots behind existing TradeX live gates.
- Auth/multi-user/cloud deployment if needed.
