# Spec 0007 P3 Persistence Plane Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

> **Status update 2026-12-08:** P3 code complete (Tasks 0-6, commits b8e409e9..Task6). Battery at the Task 6 boundary: backend TS 296/296, frontend vitest 1059/1059, P3 Python suites 84/84, lint-imports 16/16, tsc clean. Evidence: `docs/architecture-review/2026-12-08-p3-exit-evidence.md`. Browser two-tab, clean-clone compose, booted crash drill, and Python 3.12 CI runs remain operator-gated. No live/broker exercise authorized.

**Goal:** Move the Vibe BFF's in-memory entities (sessions, goals, swarm runs, settings, research artifacts, lab jobs, scheduled runs) into core stores so they survive a Node-layer restart, with the Node layer as a cache, revision-conflict handling, a degraded save queue, and SSE reconnect proven by tests.

**Architecture:** The core (Python) owns durable state: `AgentStore` (SQLite, `interfaces/src/tradex_interfaces/agent/store.py`) gains a generic revision-checked JSON entity table plus typed accessors; `WorkspaceStore` keeps spec 0006 blobs. Core HTTP routes under `/api/agent` expose entity CRUD. The BFF (`vibe-trading/backend`) keeps its current Maps as caches: hydrate at boot, write-through per mutation, fall back to cache with a visible degraded flag when core is unavailable (`CORE_STATE_FALLBACK`, default on in dev, off when core is required).

**Tech Stack:** Python 3.13 local / 3.12 CI (`uv run pytest -c pyproject.toml`, never bare pytest), FastAPI + sqlite3, TypeScript + Express (`cd vibe-trading && npm run lint`, `./node_modules/.bin/tsx --test`), `.venv/bin/lint-imports`, `.venv/bin/ruff`.

**Spec:** `docs/specs/0007-vibe-trading-full-app-blueprint/` (index.md L6/line 113, flows.md A2/A3/A5, testing.md AC-4 rows). Reference assessment: `docs/architecture-review/2026-12-07-platform-modernization-assessment-2.md`; remainder audit `docs/architecture-review/2026-12-08-inc7-remainder-audit.md`.

## Global Constraints

- Work in the main checkout on `feat/intraday-edge-rebuild` (editable venv `.pth` files point at the main checkout; no worktree for Python tasks).
- No service started/restarted, no broker contacted, no order sent. Paper/browser evidence runs need explicit approval and are out of scope here.
- One entity per task; every task lands its failing test first (red), then the fix (green), then commits.
- Node layer is cache only: a mutation is durable when core accepted it. Cache fallback must be explicit (`degraded: true` surfaced), never silent.
- Existing BFF route shapes and response bodies stay byte-compatible except where a test pins an intentional change.
- Money paths untouched: no execution/risk/order code changes in P3.
- Evidence discipline: every count quoted in a commit message is date-stamped with tree scope and re-run at that boundary.

## Review Focus

- **Core restart, same SQLite file:** a second `AgentStore`/app instance must read back everything written through the real route (entity, messages, goal snapshot, revision) with no in-memory help.
- **Two writers, same entity:** stale revision must be refused (409) and must not clobber the newer payload; the retry with fresh revision must succeed.
- **Node restart with core up:** BFF cache rehydrates from core; nothing user-visible is lost; SSE ticket + `events?after=` reconnect delivers missed events.
- **Core down mid-session:** mutations queue (bounded) and surface degraded state; a later flush must preserve order and idempotency; nothing is silently dropped.
- **Entity shape round-trip:** nested goal/evidence/swarm structures survive JSON round-trip without field loss or reordering that breaks the UI.

---

### Task 0: Dedicated intraday workspace suite (owed decision: amend vs test)

**Files:**
- Create: `vibe-trading/backend/__tests__/intradayWorkspace.test.ts`
- Read: `vibe-trading/backend/services/intradayEdge.ts` (`syncToCore`, `syncIntradayStateFromCore`), `vibe-trading/backend/services/coreClient.ts` (`coreWorkspaceGet/Put`)

**Interfaces:**
- Consumes: `coreWorkspaceGet(layoutId)`, `coreWorkspacePut(layoutId, data, revision, force)` (existing).
- Produces: a suite pinning revision propagation, conflict (409-style) handling, and local-fallback behaviour of the workspace sync.

- [x] **Step 1: Write the failing suite** covering: put then get round-trip; revision carried from get into put; conflict response surfaces without overwriting local state; core-unavailable falls back to local file and marks degraded.
- [x] **Step 2: Run it** (`cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayWorkspace.test.ts`) — Expected: FAIL where behaviour is missing, PASS where already correct; record exactly which.
- [x] **Step 3: Fix only real gaps** in `intradayEdge.ts` (no refactor).
- [x] **Step 4: Re-run the suite** — Expected: PASS.
- [x] **Step 5: Commit** `test(vibe): dedicated intraday workspace sync suite`.

---

### Task 1: Core entity store + session/goal routes + restart/conflict tests

**Files:**
- Modify: `interfaces/src/tradex_interfaces/agent/store.py` (entities table + CAS methods), `interfaces/src/tradex_interfaces/routes/agent.py` (session create/patch/delete, goal CRUD)
- Test: `interfaces/tests/agent/test_store.py`, `trading/tests/interface/` (agent route tests, mirror existing)

**Interfaces:**
- Produces on `AgentStore`: `put_entity(kind: str, entity_id: str, payload: dict, revision: int | None) -> int` (CAS; raises `EntityConflict` on stale), `get_entity(kind, entity_id) -> dict | None`, `list_entities(kind) -> list[dict]`, `delete_entity(kind, entity_id) -> bool`. Payload includes `revision`, `updated_at`.
- Produces routes: `POST /api/agent/sessions`, `PATCH/DELETE /api/agent/sessions/{id}`, `GET/POST/PATCH /api/agent/sessions/{id}/goal`, `POST /api/agent/sessions/{id}/goal/evidence`, `PATCH /api/agent/sessions/{id}/goal/status`. Session list/get keep existing shapes plus goal snapshot.

- [x] **Step 1: Failing tests first** in `interfaces/tests/agent/test_store.py`: entity CAS (create rev 1, update with rev 1 → 2, stale rev 1 → conflict, delete), full goal snapshot round-trip (nested claims/criteria/evidence preserved).
- [x] **Step 2: Run** `uv run pytest -c pyproject.toml interfaces/tests/agent/test_store.py -q` — Expected: FAIL (`put_entity` missing).
- [x] **Step 3: Implement** the entities table in `AgentStore._init_schema` and the four CAS methods; wire the routes in `agent.py` calling them, with `require_auth`/CSRF consistent with the router's existing deps.
- [x] **Step 4: Restart-survival route test** (new): build app with a tmp SQLite path, create session + goal over `TestClient`, dispose, build a fresh app on the same path, read both back and assert field-level equality.
- [x] **Step 5: Conflict route test**: PATCH with stale revision → 409 and stored payload unchanged.
- [x] **Step 6: Run** the agent interface suite + `lint-imports` + ruff on touched files — Expected: PASS.
- [x] **Step 7: Commit** `feat(agent): core entity store with revision CAS; session/goal routes`.

---

### Task 2: BFF sessions/goals cache-over-core + SSE reconnect after restart

**Files:**
- Modify: `vibe-trading/backend/services/coreClient.ts` (session/goal client fns), `vibe-trading/backend/services/geminiAgent.ts` (sessions Map → cache), `vibe-trading/backend/routes/sessionRoutes.ts` (SSE ticket + attach), `vibe-trading/backend/config.ts` (`CORE_STATE_FALLBACK`)
- Test: new `vibe-trading/backend/__tests__/sessionPersistence.test.ts`

**Interfaces:**
- Consumes: Task 1 routes.
- Produces: `listSessions/getSession/createSession/renameSession/deleteSession/setGoal/...` keep their TS signatures; internals hydrate from core at boot and write through.

- [x] **Step 1: Failing tests** with a fake core client (or real Python route via child process if cheap): create session/goal through routes; simulate Node restart by re-hydrating a fresh module state from the same core double; assert identical records and goal snapshot; SSE attach after restart with `after=<last event id>` replays missed events.
- [x] **Step 2: Run** `tsx --test backend/__tests__/sessionPersistence.test.ts` — Expected: FAIL.
- [x] **Step 3: Implement** hydration + write-through + cache fallback with `degraded` flag; keep seeded demo sessions only as fallback when core is unavailable.
- [x] **Step 4: Re-run** the new suite + existing session/agent backend suites + `npm run lint` (tsc) — Expected: PASS.
- [x] **Step 5: Commit** `feat(vibe): sessions and goals persist in core with BFF cache`.

---

### Task 3: Settings persistence (LLM settings, provider keys, data source, channels)

**Files:**
- Modify: `vibe-trading/backend/services/state.ts`, settings routes that read/write those states (`vibe-trading/backend/routes/`), `coreClient.ts`, `interfaces/src/tradex_interfaces/routes/agent.py` (settings entity endpoints or generic entity route)
- Test: `vibe-trading/backend/__tests__/settingsPersistence.test.ts`, Python entity test extension

**Interfaces:**
- Produces: settings entities `kind="settings"` with one document per settings family; provider API keys never logged and never returned in clear text (masked read).

- [x] **Step 1: Failing test**: set LLM settings + provider key + data source/channel via routes, restart Node state, read back; masked key read; invalid payload refused.
- [x] **Step 2: Run** → Expected: FAIL.
- [x] **Step 3: Implement** write-through + hydration; keep defaults as fallback.
- [x] **Step 4: Re-run** new + existing settings suites + tsc.
- [x] **Step 5: Commit** `feat(vibe): persist settings and provider configuration in core`.

---

### Task 4: Research artifacts, lab jobs, scheduled runs

**Files:**
- Modify: `vibe-trading/backend/services/state.ts`, `vibe-trading/backend/routes/` consumers, `coreClient.ts`
- Test: `vibe-trading/backend/__tests__/researchStatePersistence.test.ts`

- [x] **Step 1: Failing test**: create artifact/lab job/scheduled run, rehydrate, read back in order; job status transitions persisted.
- [x] **Step 2: Run** → Expected: FAIL.
- [x] **Step 3: Implement** via generic entities (kind per family); in-memory arrays become cache.
- [x] **Step 4: Re-run** + tsc.
- [x] **Step 5: Commit** `feat(vibe): persist research artifacts, lab jobs and scheduled runs`.

---

### Task 5: Swarm runs persistence + retry resume from stored stage state

**Files:**
- Modify: `vibe-trading/backend/services/geminiAgent.ts` (swarmRuns Map → cache), `sessionRoutes.ts`, `coreClient.ts`
- Test: `vibe-trading/backend/__tests__/swarmPersistence.test.ts`

- [x] **Step 1: Failing test**: create run, stream steps, restart, list/get returns tasks+events; retry after restart resumes from stored stage instead of re-running completed stages.
- [x] **Step 2: Run** → Expected: FAIL.
- [x] **Step 3: Implement** write-through on stage transitions; retry reads stored state.
- [x] **Step 4: Re-run** + tsc.
- [x] **Step 5: Commit** `feat(vibe): swarm runs persist and retry resumes from stored stage`.

---

### Task 6: Degraded save queue, two-tab conflict evidence, exit-gate battery

**Files:**
- Modify: `vibe-trading/backend/services/` (bounded write queue with idempotency), tests
- Create: `docs/architecture-review/2026-12-08-p3-exit-evidence.md`

- [x] **Step 1: Failing test**: core unavailable → mutations queue (bounded, FIFO, deduped by entity+revision); core returns → flush in order; overflow drops oldest with counter and degraded flag; no duplicate application (idempotency key per mutation).
- [x] **Step 2: Run** → Expected: FAIL.
- [x] **Step 3: Implement** the queue + flush; expose degraded state on settings/health.
- [x] **Step 4: Conflict case**: two writers, same entity, sequential stale writes → second refused with 409 surfaced to UI state; fresh retry succeeds.
- [x] **Step 5: Full battery**: backend TS suite, frontend vitest, P3 Python suites, `lint-imports`, ruff/tsc/git diff --check. Record date-stamped counts in the evidence doc. Two-tab manual check stays a browser-only note (operator-gated).
- [x] **Step 6: Commit** `feat(vibe): bounded degraded save queue; P3 exit evidence`.

---

## Out of Scope

- P4 agent confirm unification, P5 streaming relay, P6 frontend cleanup.
- Browser golden-path runs and clean-clone compose boot (operator-gated; need stack approval).
- Any live/broker exercise, service restart, or deployment change.
- Execution/risk/order-path changes.

## Verification Defaults (every task)

```bash
uv run pytest -c pyproject.toml <paths> -q -p no:cacheprovider -m 'not live' --timeout=30
.venv/bin/lint-imports --no-cache
.venv/bin/ruff check --no-cache <changed python files>
(cd vibe-trading && npm run lint)
(cd vibe-trading && ./node_modules/.bin/tsx --test <suites>)
git diff --check
```
