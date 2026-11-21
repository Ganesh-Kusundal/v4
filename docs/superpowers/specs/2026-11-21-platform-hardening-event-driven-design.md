# Platform Hardening & Event-Driven Architecture Design (TradeX v4)

## Status

Draft - 2026-11-21, branch `analysis/top-down-review-2026-11-21` (HEAD `5ca86327`). Requires human review before implementation.

## Context

TradeX v4 is a uv-workspace Python trading platform for Indian markets with strong primitives: frozen domain dataclasses, Decimal money, RxPY bus, ExecutionEngine single order path, SQLite hash-chained event store, broker adapters, backtest/replay, strategy/scanner runtime, FastAPI/WS interfaces, and MCP agent surface. 

Current review findings (2026-11-21, refreshed after recent commits):
- Guardrails/boundary/packaging tests pass (27 passed earlier; guardrails 17 passed per delta audit).
- Ruff ratchet passes at baseline (131).
- **Mypy ratchet fails 46 -> 114** (31 files) - current quality blocker (re-confirm before execution).
- API boundaries have DTO/dict/type drift (`interfaces/routes/chart.py`, `stream.py`, `orders.py`).
- **Recently fixed (verify, don’t redo):** 15:30 session close flush (`737c48f3`, `runtime/src/tradex_runtime/session_close.py`); late-tick bar revisions delivered as `BarRevised` without feed-integrity false OUT_OF_ORDER (`5446bba3`); unused durable bus mode/SQLEventLog deleted (`6ad4b689`); LRU/durable fill fingerprint rule pinned (`9408e14a`).
- **Still open / re-verify:** traded-bar freeze (`mark_filled` unwired), analytics wiring parity across modes, wall-clock/timestamp leaks, pending-expiry/cash/sizing/cost mode differences, bracket-leg parity, corporate-action adoption in live, typed frontend/consumer contract, mypy ratchet regression.
- Vibe-Trading clone exists as external reference (`vibe-trading/`, ignored locally); integration must be contract-based, read-only first.
- Prior art: `docs/audit/2026-11-21-top-down-module-analysis.md`, `docs/audit/2026-11-21-principal-review-delta.md`, `docs/superpowers/plans/2026-11-21-top-down-remediation.md`.

## Goals

1. **Real-money safety baseline:** green gates, deterministic behavior, no silent mode divergence.
2. **Event-driven consistency:** canonical event envelope, correlation/trace propagation, event-sourced auditability across command->engine->fill->projection.
3. **Typed contracts:** all external HTTP/WS/MCP interfaces use versioned typed schemas; no `dict`-as-contract at boundaries.
4. **Extensible pipelines:** stable Strategy/Scanner/Screener pipeline contracts; same core in backtest/paper/live.
5. **Traceability/observability:** correlation IDs, structured logs, metrics, reconciliation/drift visibility.
6. **Safe agent integration:** narrow read-only MCP/API for external agents (including Vibe-Trading) before any write capability.

## Non-Goals

- Embedding Vibe-Trading into workspace/core packages.
- Enabling live order-capable agent tools in this phase.
- Rewriting the whole system at once.
- Supporting every Vibe-Trading feature.
- Changing broker wire behavior except where required for correctness/typing.

## Design Decisions

### D1. Single deterministic trading core
Backtest, replay-trading, paper, and live use the same domain types, indicator engine, risk/OMS, accounting, and event schemas. Differences only via injected ports: `Clock`, `Feed`, `FillSource`, `BrokerAdapter`, `EventStore`, `Sizer equity source` (explicit).

### D2. Event envelope + traceability
All domain events carry `event_id`, `event_type`, `timestamp` (UTC-aware), `correlation_id`, `causation_id` where applicable, `source`, `schema_version`. Commands carry `command_id`/idempotency key and `correlation_id`. Projections include `as_of` and `correlation_id`.

### D3. Typed edge contracts
FastAPI routes, WS messages, and MCP tools use Pydantic/dataclass DTOs with explicit schema versions. No `body: dict`/`-> dict` for external contracts. CI checks schema snapshots/OpenAPI diff where practical.

### D4. Read-only agent surface first
MCP/HTTP agent tools are allowlisted read-only: `strategies.list`, `backtest.run`, `market.history`, later `scanner.run`, `account.snapshot` (paper/read-only). No order placement/modification/cancel/live toggle.

### D5. Pipeline SDK contract
Define stable contracts for:
- `Strategy`: consumes MarketEvent/Context, emits Signal/Intent.
- `Scanner/Screener`: consumes Universe+DataWindow+Features, emits ranked candidates.
- `IndicatorEngine`: incremental `push(bar)->update`, same math as batch/golden.
- `ExecutionIntent`: passes through RiskManager -> OMS only.

## Real-Money Readiness Gates

Before any live/real-money claim:
- Mypy/ruff/guardrails/import-linter/packaging green.
- Parity tests green for backtest/paper/live on same scenarios.
- No `datetime.now()` in deterministic paths; injected Clock.
- Fill timestamps deterministic; cost defaults explicit and parity-tested.
- Final-bar flush **(fixed 2026-11-21, keep guarded)**, revision delivery **(fixed 2026-11-21, keep guarded)**, traded-bar freeze (`mark_filled`), pending expiry, cash gating, sizer equity source explicitly tested/documented.
- Correlation/trace IDs end-to-end.
- Reconciliation drift killswitch tested.
- Broker outage/reconnect/restart recovery drills pass.

## Open Questions

1. Gateway: productize as supported service or isolate/merge shared layer?
2. DuckDB analytics: keep separate read-only service or fold selected queries into interfaces?
3. Application layer: grow into owner of all use cases, or keep thin seam?
4. Live account snapshot in MCP: paper-only first (recommended) or read-only live with explicit opt-in?
5. Event schema versioning: Pydantic/OpenAPI/JSON Schema artifacts in-repo?

## Acceptance Criteria

- Quality gates green on CI-equivalent local checks.
- Typed API/MCP contracts with tests.
- Deterministic parity suite covers identified divergence classes.
- Strategy/scanner contracts documented and tested.
- External agent can run read-only backtest/history/list tools safely.
- No live order-capable agent tool exposed.