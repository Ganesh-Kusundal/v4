# Spec 0007 P4 Agent Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One confirm implementation for chat and Intraday Edge proposals, confined upload reads, and LLM usage counters persisted with settings.

**Architecture:** `orderProposals.ts` is the single proposal store (file-backed, idempotency key minted at registration, uncertain outcomes retained). The chat `propose_order` tool already registers there; P4 deletes its parallel in-memory pending map and reads pending state back from the shared store. Upload reads resolve through a realpath confinement check in `uploadStore.ts`. Usage counters live in `state.ts`, aggregate at `llm_usage` emission points, and persist as a `settings/usage` entity via the P3 queue.

**Spec:** `docs/specs/0007-vibe-trading-full-app-blueprint/index.md` AC-5/P4, `testing.md` P4 exit gate. Depends on P3 (settings entities, queue) — landed.

## Global Constraints

- Main checkout, `feat/intraday-edge-rebuild`; no services/brokers/orders exercised.
- Tool safety unchanged: `propose_order` never submits; only confirm does, exactly once per token.
- Existing tool result shapes preserved.
- Evidence discipline: counts date-stamped with tree scope at the boundary.

---

### Task 1: Unify chat proposals into the shared store

**Files:**
- Modify: `vibe-trading/backend/services/toolRegistry.ts` (delete `pendingOrderProposals` map; `getPendingOrderProposal` reads shared store), `vibe-trading/backend/services/orderProposals.ts` (`findStoredOrderProposal` by token or proposalId)
- Test: `vibe-trading/backend/__tests__/agentConfirm.test.ts` (new)

- [ ] **Step 1: Failing test**: propose via `executeAgentTool`, `getPendingOrderProposal` by token and by proposal_id; confirm via shared confirm; pending lookup then returns null; reused token refused without a second core call.
- [ ] **Step 2: Run** — Expected: FAIL (local map still returns the consumed proposal).
- [ ] **Step 3: Implement**: shared lookup + mapping to the tool record shape; remove local map writes.
- [ ] **Step 4: Re-run** new suite + `agent.orchestrator`, `orderConfirm`, `uncertainSubmission`, `intradayOrders` suites.
- [ ] **Step 5: Commit** `refactor(vibe): one proposal store for chat and intraday confirms`.

### Task 2: Upload read confinement incl. symlinks

**Files:**
- Modify: `vibe-trading/backend/services/uploadStore.ts` (`resolveUploadDiskPath` realpath check)
- Test: `vibe-trading/backend/__tests__/agentHardening.test.ts` (new)

- [ ] **Step 1: Failing test**: symlink inside the upload dir pointing outside must not be readable; absolute and backslash traversal refused; legitimate saved file still reads.
- [ ] **Step 2: Run** — Expected: FAIL (symlink escape reads outside content).
- [ ] **Step 3: Implement** realpath confinement for exact and suffix-resolved candidates.
- [ ] **Step 4: Re-run** + existing upload test in `agent.orchestrator.test.ts`.
- [ ] **Step 5: Commit** `fix(vibe): confine upload reads to the upload dir by realpath`.

### Task 3: Persist LLM usage counters with settings

**Files:**
- Modify: `vibe-trading/backend/services/state.ts` (`llmUsageState`, record helpers), `vibe-trading/backend/services/settingsPersistence.ts` (`usage` family), `vibe-trading/backend/services/geminiAgent.ts` (record at usage sites, persist at turn end)
- Test: `vibe-trading/backend/__tests__/agentHardening.test.ts` (usage section)

- [ ] **Step 1: Failing test**: record usage, persist, reset counters, hydrate, assert restored totals.
- [ ] **Step 2: Run** — Expected: FAIL.
- [ ] **Step 3: Implement** counters + persistence + hydration.
- [ ] **Step 4: Re-run** + tsc.
- [ ] **Step 5: Commit** `feat(vibe): persist LLM usage counters with settings`.

### Task 4: Exit battery + evidence

- [ ] **Step 1:** Backend TS full suite, `npm run lint`, Python agent/duckdb guard suites (SQL guardrail), lint-imports.
- [ ] **Step 2:** Record evidence in this plan's status header + `docs/architecture-review/2026-12-08-p4-exit-evidence.md`.
- [ ] **Step 3: Commit** `docs(spec0007): P4 exit evidence`.
