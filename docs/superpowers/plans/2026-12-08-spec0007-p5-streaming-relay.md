# Spec 0007 P5 Streaming Relay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish the streaming relay migration: Dashboard headline indices overlay live gateway quotes with REST polling as fallback, relay cache/idle behaviour pinned by tests.

**Architecture:** The ref-counted `/ws/ticks` relay and `useLiveQuotes` hook already exist (Inc5/Intraday). P5 maps Dashboard Yahoo index symbols to gateway `IDX:` ids, overlays live LTP/%d on headline cards when the socket is live, and polls the REST overview every 30s whenever it is not. Options Lab is a manual payoff analyzer with no underlying instrument identity to subscribe to; its live-chain table is on-demand Yahoo REST — recorded as a documented deferral, not a fake migration.

**Spec:** `docs/specs/0007-vibe-trading-full-app-blueprint/` P5 (index.md line 115, flows.md ticks relay), replan (c) P5.

## Global Constraints

- Main checkout, `feat/intraday-edge-rebuild`; no services/brokers started.
- Live overlay never fabricates: synthetic overview rows keep their UNAVAILABLE treatment; overlay only replaces last/change_1d from a real quote frame.
- Fallback polling only while socket status is not `live` (IN scope); GLOBAL scope keeps manual refresh.

---

### Task 1: Relay cache + idle-close regression coverage

**Files:**
- Test: `vibe-trading/backend/__tests__/wsTickRelay.test.ts` (append)

- [ ] **Step 1:** Add test: late subscriber receives the cached last quote immediately; after last client leaves and idle grace passes, upstream closes (`getStats().upstreamConnected === false`).
- [ ] **Step 2: Run** — Expected: PASS on current relay or fix only real gaps.
- [ ] **Step 3: Commit** `test(vibe): pin relay cached-quote and idle-close behaviour`.

### Task 2: Dashboard live headline overlay + fallback polling

**Files:**
- Create: `vibe-trading/frontend/lib/liveIndices.ts` (symbol mapping, overlay, poll decision)
- Create: `vibe-trading/frontend/lib/__tests__/liveIndices.test.ts`
- Modify: `vibe-trading/frontend/pages/Dashboard.tsx`

- [ ] **Step 1: Failing tests** for mapping (^NSEI→IDX:NIFTY etc.), overlay (explicit changePct wins; computed from prev_close otherwise; no-quote passthrough), poll decision (live→null, else 30000).
- [ ] **Step 2: Run** — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** helper + Dashboard wiring (IN scope only, synthetic rows untouched, LIVE badge).
- [ ] **Step 4: Re-run** helper tests + frontend vitest for Dashboard-adjacent suites + tsc via `npm run lint` at repo root of vibe-trading.
- [ ] **Step 5: Commit** `feat(ui): dashboard headline indices overlay live gateway quotes`.

### Task 3: Exit battery + evidence

- [ ] **Step 1:** Backend TS suite, frontend vitest, tsc.
- [ ] **Step 2:** Record evidence doc incl. Options Lab deferral rationale; update replan P5 bullet.
- [ ] **Step 3: Commit** `docs(spec0007): P5 exit evidence`.
