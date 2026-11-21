# Platform Hardening & Event-Driven Architecture Design (TradeX v4)

## Status

Draft - 2026-11-21, branch `analysis/top-down-review-2026-11-21` (HEAD moves; baseline anchors recorded in Baseline section). Requires human review before implementation.

## Context

TradeX v4 is a uv-workspace Python trading platform for Indian markets with strong primitives: frozen domain dataclasses, Decimal money, RxPY bus, ExecutionEngine single order path, SQLite hash-chained event store, broker adapters, backtest/replay, strategy/scanner runtime, FastAPI/WS interfaces, and MCP agent surface. 

Current review findings (2026-11-21, refreshed after recent commits):
- Guardrails/boundary/packaging tests pass (27 passed earlier; guardrails 17 passed per delta audit).
- Ruff ratchet passes at baseline (128).
- **Mypy ratchet fails 46 -> 114** (31 files) - current quality blocker (re-confirm before execution).
- API boundaries have DTO/dict/type drift (`interfaces/routes/chart.py`, `stream.py`, `orders.py`).
- **Recently fixed (verify, don’t redo):** 15:30 session close flush (`737c48f3`, `runtime/src/tradex_runtime/session_close.py`); late-tick bar revisions delivered as `BarRevised` without feed-integrity false OUT_OF_ORDER (`5446bba3`); unused durable bus mode/SQLEventLog deleted (`6ad4b689`); LRU/durable fill fingerprint rule pinned (`9408e14a`).
- **Still open / re-verify:** traded-bar freeze (`mark_filled` unwired), analytics wiring parity across modes, wall-clock/timestamp leaks, pending-expiry/cash/sizing/cost mode differences, bracket-leg parity, corporate-action adoption in live, typed frontend/consumer contract, mypy ratchet regression.
- Vibe-Trading clone exists as external reference (`vibe-trading/`, ignored locally); integration must be contract-based, read-only first.
- Prior art: `docs/audit/2026-11-21-top-down-module-analysis.md`, `docs/audit/2026-11-21-principal-review-delta.md`, `docs/superpowers/plans/2026-11-21-top-down-remediation.md`.

## Baseline (2026-11-21)

Recorded on branch `analysis/top-down-review-2026-11-21` (baseline captured at `47692931`, the commit before baseline-doc commit `46ed718c`).

### Gate commands

```bash
uv run --no-sync python -m pytest tests/test_guardrails.py tests/test_packaging_authority.py tests/test_import_boundaries.py tests/test_removed_surfaces.py -q
uv run --no-sync python scripts/ruff_ratchet.py
uv run --no-sync python scripts/mypy_ratchet.py
```

### Results

| Gate | Result | Detail |
|------|--------|--------|
| Guardrails/boundaries/packaging/removed-surfaces | **PASS** | `44 passed in 7.53s` |
| Ruff ratchet | **PASS** | `ruff ratchet: OK — 128 errors, at baseline.` |
| Mypy ratchet | **FAIL** | `Found 114 errors in 31 files (checked 339 source files)`; ratchet reports `mypy errors grew: 46 -> 114. Fix the new errors; do not raise the baseline.` |

### Mypy error clusters (114 errors, 31 files)

| Cluster | Errors | Files (top) |
|---------|-------:|-------------|
| interfaces DTO drift | 58 | `interfaces/routes/chart.py` (34), `routes/stream.py` (15), `routes/orders.py` (5), `safety.py` (1), `queueing.py` (1), `routes/deps.py` (1), `cli.py` (1) |
| broker adapter typing | 18 | `brokers/upstox/_marketdata.py` (10), `brokers/dhan/_marketdata.py` (3), `brokers/paper/adapter.py` (2), `brokers/upstox/adapter.py` (1), `brokers/common/auth_flow.py` (1), `brokers/dhan/adapter.py` (1) |
| runtime wiring/types | 17 | `runtime/bar_aggregator.py` (7), `runtime/startup.py` (6), `runtime/session_impl.py` (2), `runtime/feed_recovery.py` (1), `runtime/market_feed.py` (1) |
| other | 10 | `analytics/cache.py` (2), `domain/timeframe.py` (1), `analytics/views.py` (1), `reactive/bus.py` (1), `config/env.py` (1), `services/duckdb-analytics/src/duck_analytics/patterns.py` (1), `market_data/universe_sync.py` (1), `gateway/brokers.py` (1), `gateway/app.py` (1) |
| execution/store typing | 7 | `execution/sqlite_event_store.py` (5), `execution/engine.py` (2) |
| replay/strategy typing | 4 | `strategy/core/scanner_limits.py` (2), `replay/backtest.py` (2) |

Raw capture: `/tmp/mypy.txt` (local triage artifact; reproduce with `uv run --no-sync python scripts/mypy_ratchet.py`).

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