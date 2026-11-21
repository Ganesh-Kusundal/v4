# Platform Hardening & Event-Driven Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make TradeX v4 a deterministic, event-driven, typed, traceable trading platform that can safely support real-money hardening and external read-only agent/strategy/scanner integrations.

**Architecture:** Keep the existing workspace/layer boundaries; harden them instead of rewriting. Stabilize quality gates, make external contracts typed/versioned, unify backtest/paper/live semantics through injected ports (Clock, Feed, FillSource, EventStore, Sizer policy), and expose narrow read-only MCP/API tools for agents. Vibe-Trading remains an external reference consumer, never a workspace dependency.

**Tech Stack:** Python 3.12, uv, pytest, mypy, ruff, import-linter, FastAPI/Pydantic, RxPY, SQLite event store, Parquet datalake, MCP stdio JSON-RPC.

**Spec:** `docs/superpowers/specs/2026-11-21-platform-hardening-event-driven-design.md`

**Prior art / do not duplicate:** `docs/audit/2026-11-21-top-down-module-analysis.md`, `docs/audit/2026-11-21-principal-review-delta.md`, `docs/superpowers/plans/2026-11-21-top-down-remediation.md`. Recent commits already fixed EOD 15:30 flush (`SessionCloseFlush`), late-tick `BarRevised` delivery/feed-integrity guard, durable bus SQLEventLog deletion, and fill-fingerprint agreement guard. Re-verify these with tests; only extend if gaps remain.

## Global Constraints

- No `tradex_trading` resurrection; no Vibe-Trading code imported into workspace packages.
- No order-capable MCP/agent tool in Phase 1-2; read-only only.
- No `datetime.now()` in deterministic domain/execution/replay paths; inject `Clock`.
- `Decimal` for money/qty/price in domain; no float money.
- Do not weaken guardrails, import-linter contracts, ratchets, or coverage floors; improve them.
- Use standard interfaces per CLAUDE.md (`build_broker_from_env`, `load_env_file`, `ParquetStorage`, `ParallelHistoryFetcher`, `load_universe`).
- Every external contract change must be typed, tested, and documented.

## Review Focus

- **Silent mode divergence:** any backtest/paper/live difference in indicators, fill timestamps, costs, pending expiry, cash gating, sizing, or traded-bar freeze behavior must be explicit config or removed. EOD 15:30 flush and BarRevised delivery are recently fixed - keep them guarded, do not regress.
- **Dict contract leakage:** routes/MCP tools returning ad-hoc dicts that drift from typed schemas cause agent/UI breakage and hide errors.
- **Traceability gaps:** commands/fills/events/projections without `correlation_id`/`as_of`/source make real-money audit impossible.
- **Unsafe agent expansion:** an "easy" generic tool registry can accidentally expose order/live controls.
- **Fake green:** passing tests that rely on editable-venv/worktree confusion or stale docs; verify in place and run actual gates.

---

## File Structure (primary touchpoints)

| File/group | Responsibility |
|---|---|
| `pyproject.toml`, `scripts/mypy_ratchet.py`, `scripts/ruff_ratchet.py` | Gates/baselines; do not weaken. |
| `interfaces/src/tradex_interfaces/models.py`, `contracts.py`, `routes/*.py` | Typed HTTP/WS contracts. |
| `interfaces/src/tradex_interfaces/agent/schemas.py`, `tools.py`, `server.py` | Read-only MCP tool schemas/allowlist/dispatch. |
| `interfaces/tests/test_agent_*.py`, `interfaces/tests/routes/*` | Contract/safety tests. |
| `runtime/src/tradex_runtime/startup.py`, `session_impl.py`, `bar_aggregator.py`, `live_fill_bridge.py` | Composition and parity-sensitive wiring. |
| `execution/src/tradex_execution/engine.py`, `idempotency.py`, `sqlite_event_store.py`, `reconciliation.py` | OMS invariants, event sourcing, dedup, drift. |
| `replay/src/tradex_replay/backtest.py` | Deterministic backtest semantics. |
| `analytics/src/tradex_analytics/*` | Incremental indicator parity. |
| `strategy/src/tradex_strategy/core/*`, `registry.py`, `runtime.py` | Strategy/scanner SDK/runtime contracts. |
| `domain/src/tradex_domain/events.py`, `correlation_id.py`, `clocks.py`, `serialization.py` | Canonical event/trace/time contracts. |
| `docs/superpowers/specs/*`, `docs/runbooks/*` | Specs/runbooks. |

## Phase 0 - Baseline & Triage

### Task 1: Capture reproducible baseline

**Files:**
- Modify: `docs/superpowers/specs/2026-11-21-platform-hardening-event-driven-design.md`
- Test: command outputs recorded in PR/notes

- [ ] **Step 1: Run baseline gates**
Run:
```bash
uv run --no-sync python -m pytest tests/test_guardrails.py tests/test_packaging_authority.py tests/test_import_boundaries.py tests/test_removed_surfaces.py -q
uv run --no-sync python scripts/ruff_ratchet.py
uv run --no-sync python scripts/mypy_ratchet.py
```
Expected: guardrails/boundaries pass; ruff at baseline; mypy currently fails (record exact count).

- [ ] **Step 2: Triage mypy errors by package/file**
Run: `uv run --no-sync python scripts/mypy_ratchet.py > /tmp/mypy.txt || true`
Group errors into: interfaces DTO drift, runtime wiring/types, broker adapter typing, execution/store typing, replay/strategy typing.

- [ ] **Step 3: Record baseline in spec**
Add "Baseline (2026-11-21)" with command results and top error clusters.

- [ ] **Step 4: Commit**
```bash
git add docs/superpowers/specs/2026-11-21-platform-hardening-event-driven-design.md
git commit -m "docs: record platform hardening baseline"
```

### Task 2: Mypy ratchet recovery (boundary-first)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/chart.py`
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py`
- Modify: `interfaces/src/tradex_interfaces/routes/orders.py`
- Modify: any directly implicated DTO/model files
- Test: existing interface tests + mypy ratchet

- [ ] **Step 1: Write/adjust failing type-level expectations where practical**
Add or update tests for route response models/request parsing if missing; at minimum identify concrete failing mypy cases.

- [ ] **Step 2: Fix interface DTO/request mismatches**
Make route handlers accept/return typed models consistently. Avoid `body: dict` for new work; normalize parsing at edge.

- [ ] **Step 3: Run focused checks**
Run:
```bash
uv run --no-sync python -m pytest interfaces/tests -q
uv run --no-sync python scripts/mypy_ratchet.py
```
Expected: interface tests pass; mypy error count decreases materially.

- [ ] **Step 4: Commit**
```bash
git add interfaces/src/tradex_interfaces interfaces/tests
git commit -m "fix(interfaces): reduce mypy drift in route contracts"
```

## Phase 1 - Typed Read-Only Agent/MCP Contract

### Task 3: MCP tool schema & allowlist hardening

**Files:**
- Create: `interfaces/src/tradex_interfaces/agent/schemas.py`
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py`
- Modify: `interfaces/src/tradex_interfaces/agent/server.py`
- Test: `interfaces/tests/test_agent_tools.py`, `interfaces/tests/test_agent_server.py`, create `interfaces/tests/test_agent_safety.py`

- [ ] **Step 1: Write failing tests**
Cases: invalid symbol/exchange/interval/date; unknown tool; deny order-capable names (`place`, `modify`, `cancel`, `kill`, `live_toggle`); tool list is allowlisted.

- [ ] **Step 2: Run tests to verify red**
Run: `uv run --no-sync python -m pytest interfaces/tests/test_agent_tools.py interfaces/tests/test_agent_server.py interfaces/tests/test_agent_safety.py -q`
Expected: FAIL on missing validation/guards.

- [ ] **Step 3: Implement minimal schema validation + allowlist**
Add pure normalization/validation helpers. Server dispatch uses explicit allowlist map; `tools/list` sourced from same registry.

- [ ] **Step 4: Run tests green**
Same pytest command. Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add interfaces/src/tradex_interfaces/agent interfaces/tests/test_agent_tools.py interfaces/tests/test_agent_server.py interfaces/tests/test_agent_safety.py
git commit -m "feat(agent): harden read-only MCP schemas and allowlist"
```

### Task 4: Add read-only market history MCP tool

**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py`
- Modify: `interfaces/src/tradex_interfaces/agent/server.py`
- Test: `interfaces/tests/test_agent_tools.py`, `interfaces/tests/test_agent_server.py`

- [ ] **Step 1: Write failing tests**
`market_history` returns JSON-safe `{symbol,exchange,interval,start,end,source,count,bars:[...]}`; unknown interval/symbol errors clear; MCP dispatch works.

- [ ] **Step 2: Run red**
Run: `uv run --no-sync python -m pytest interfaces/tests/test_agent_tools.py interfaces/tests/test_agent_server.py -q`

- [ ] **Step 3: Implement minimal tool**
Reuse `MarketWindowLoader`/existing candle loader; no broker auth side effects. Add `source` and `as_of` metadata.

- [ ] **Step 4: Run green**
Same command. Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add interfaces/src/tradex_interfaces/agent/tools.py interfaces/src/tradex_interfaces/agent/server.py interfaces/tests/test_agent_tools.py interfaces/tests/test_agent_server.py
git commit -m "feat(agent): add read-only market history tool"
```

## Phase 2 - Determinism & Parity Hardening

### Task 5: Verify fixed parity guards + characterize remaining risks

**Files:**
- Test/verify: `trading/tests/parity/test_eod_flush.py`, `trading/tests/parity/test_sba_late_tick_parity.py`, `trading/tests/runtime/test_session_close.py`, `execution/tests/test_fill_fingerprints_agree.py`
- Create: `trading/tests/parity/test_mode_clock_and_timestamps.py` (name as appropriate)
- Modify: parity fixtures/helpers only if needed

- [ ] **Step 1: Re-verify recently fixed guards**
Run:
```bash
uv run --no-sync python -m pytest trading/tests/parity/test_eod_flush.py trading/tests/parity/test_sba_late_tick_parity.py trading/tests/runtime/test_session_close.py execution/tests/test_fill_fingerprints_agree.py -q
```
Expected: PASS. If failing, treat as regression before new work.

- [ ] **Step 2: Write failing/characterization tests for remaining risks**
Cover: no `datetime.now()` fallback in deterministic fill path; traded-bar freeze (`mark_filled`) gap; analytics path parity across backtest/paper/live; pending expiry/cost/sizing config explicitness. Do **not** duplicate EOD flush or BarRevised delivery tests already present. Mark `xfail` only with issue link/comment if deferred; prefer red->green in same task series.

- [ ] **Step 3: Run targeted parity tests**
Run: `uv run --no-sync python -m pytest trading/tests/parity/test_mode_clock_and_timestamps.py -q`
Expected: FAIL/xfail as characterized for remaining risks.

- [ ] **Step 4: Commit characterization**
```bash
git add trading/tests/parity/test_mode_clock_and_timestamps.py
git commit -m "test(parity): characterize remaining clock and parity risks"
```

### Task 6: Inject clock / remove deterministic now() fallbacks

**Files:**
- Modify: `runtime/src/tradex_runtime/startup.py`
- Modify: `runtime/src/tradex_runtime/live_fill_bridge.py`
- Modify: `execution/src/tradex_execution/fill_model.py` (or actual fill timestamp owner)
- Modify: relevant paper/live adapters where needed
- Test: targeted runtime/execution/parity tests

- [ ] **Step 1: Write failing tests**
Fill timestamp comes from event/reference clock, not `datetime.now()` fallback in deterministic mode.

- [ ] **Step 2: Implement clock injection**
Add/propagate clock port; fail loud or use injected clock for missing timestamps.

- [ ] **Step 3: Run focused tests**
Run targeted runtime + execution + new parity tests.

- [ ] **Step 4: Commit**
```bash
git add runtime/src/tradex_runtime execution/src/tradex_execution replay/src/tradex_replay trading/tests/parity
git commit -m "fix: inject clocks into deterministic fill paths"
```

## Phase 3 - Traceability & Event Contract

### Task 7: Correlation/trace propagation contract

**Files:**
- Modify: `domain/src/tradex_domain/events.py`
- Modify: `domain/src/tradex_domain/correlation_id.py`
- Modify: `execution/src/tradex_execution/engine.py`
- Modify: `interfaces/src/tradex_interfaces/agent/tools.py`
- Test: domain/execution/interfaces tests

- [ ] **Step 1: Write failing tests**
Command/event/fill/projection/tool response carries correlation_id (and as_of/source where applicable).

- [ ] **Step 2: Implement propagation**
Add correlation_id to command entry points; ensure emitted events and read responses include it.

- [ ] **Step 3: Run tests**
Run targeted domain/execution/interfaces suites.

- [ ] **Step 4: Commit**
```bash
git add domain/src/tradex_domain execution/src/tradex_execution interfaces/src/tradex_interfaces interfaces/tests
git commit -m "feat: propagate correlation IDs across commands and events"
```

## Phase 4 - Strategy/Scanner/Screener Pipeline SDK

### Task 8: Define stable pipeline contracts

**Files:**
- Modify: `strategy/src/tradex_strategy/core/protocols.py`
- Modify: `strategy/src/tradex_strategy/core/spec_validator.py`
- Modify: `strategy/src/tradex_strategy/core/scanner.py`
- Create: `docs/runbooks/strategy-scanner-pipeline.md`
- Test: `strategy/tests/*` and `trading/tests/strategy/*`

- [ ] **Step 1: Write failing contract tests**
Strategy/scanner spec validation rejects invalid params; scanner result schema stable; no execution side effects.

- [ ] **Step 2: Implement/adjust contracts**
Document and enforce: input universe/window, indicators/features, signal/rank output, metadata (`as_of`, `source`, `correlation_id`), mode.

- [ ] **Step 3: Run tests**
Run strategy and scanner tests.

- [ ] **Step 4: Commit**
```bash
git add strategy/src/tradex_strategy strategy/tests trading/tests/strategy docs/runbooks/strategy-scanner-pipeline.md
git commit -m "feat(strategy): formalize strategy and scanner pipeline contracts"
```

## Phase 5 - Safe Vibe-Trading Integration (depends on Phase 1)

### Task 9: Reproducible external reference + read-only smoke

**Files:**
- Create: `scripts/bootstrap_vibe_trading.sh`
- Create: `docs/runbooks/vibe-trading-integration.md`
- Modify: `docs/superpowers/specs/2026-11-21-vibe-trading-integration-design.md`
- Test: shell smoke + MCP agent tests

- [ ] **Step 1: Implement bootstrap script**
Pinned clone/checkout, no workspace coupling, no destructive reset by default.

- [ ] **Step 2: Document MCP smoke**
Show `initialize`, `tools/list`, `backtest.run`, `market.history`; explicitly state no order tools.

- [ ] **Step 3: Run smoke**
Run agent tests and stdio smoke command.

- [ ] **Step 4: Commit**
```bash
git add scripts/bootstrap_vibe_trading.sh docs/runbooks/vibe-trading-integration.md docs/superpowers/specs/2026-11-21-vibe-trading-integration-design.md
git commit -m "docs: bootstrap vibe-trading reference and MCP smoke runbook"
```

## Final Verification

- [ ] **Focused gates**
```bash
uv run --no-sync python -m pytest tests/test_guardrails.py tests/test_packaging_authority.py tests/test_import_boundaries.py tests/test_removed_surfaces.py -q
uv run --no-sync python -m pytest interfaces/tests/test_agent_tools.py interfaces/tests/test_agent_server.py interfaces/tests/test_agent_safety.py -q
uv run --no-sync python scripts/ruff_ratchet.py
uv run --no-sync python scripts/mypy_ratchet.py
```
Expected: all pass, or mypy shows documented reduction with owner/issues for remaining debt.

- [ ] **Recently fixed guards (regression check)**
```bash
uv run --no-sync python -m pytest trading/tests/parity/test_eod_flush.py trading/tests/parity/test_sba_late_tick_parity.py trading/tests/runtime/test_session_close.py execution/tests/test_fill_fingerprints_agree.py -q
```
Expected: PASS.

- [ ] **Parity/contracts (as applicable)**
```bash
uv run --no-sync python -m pytest trading/tests/parity trading/tests/contracts -q
```
Expected: pass, or failures explicitly triaged as pre-existing with evidence.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-11-21-platform-hardening-event-driven.md`. Please review the plan. Which execution approach would you prefer?

- **Subagent-driven** - fresh subagent per task + two-stage review; best for careful hardening.
- **Native** - I execute tasks sequentially in this session, then final review; faster.

For this plan I recommend **Subagent-driven**, because it spans safety-critical boundaries (execution/runtime/interfaces/parity) where independent review per task reduces regression risk. Does the plan capture what you want, and which approach should we use?