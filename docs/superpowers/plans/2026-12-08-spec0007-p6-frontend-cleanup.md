# Spec 0007 P6 Frontend and Surface Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Status update 2026-12-08:** Scoped P6 slice complete (version single-source, AlphaZoo honesty markers). Facade split, dead connector profiles, and live smoke per touched page remain open — see Deferred below and `docs/architecture-review/2026-12-08-p6-exit-evidence.md`.

**Goal:** Honest, single-sourced surfaces: one version string, no fabricated AlphaZoo coverage claims, and a recorded decision on the remaining cleanup.

**Spec:** `docs/specs/0007-vibe-trading-full-app-blueprint/` P6 (index.md line 116), replan (c) P6.

## Global Constraints

- Main checkout, `feat/intraday-edge-rebuild`; no services/brokers started.
- No visual redesign. Behaviour changes only where a test pins the correction.
- Live smoke sign-off per touched page is operator-gated (needs a booted stack) and is not claimed here.

---

### Task 1: Single-source the app version (backend)

**Files:**
- Create: `vibe-trading/backend/services/version.ts` (reads `package.json`)
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts`, `vibe-trading/backend/services/backtestData.ts`
- Test: `vibe-trading/backend/__tests__/workspace.health.test.ts` (version equals package.json)

- [x] **Step 1:** Add `APP_VERSION` from package.json; replace hardcoded `0.1.19` in health, system update, and engine reproducibility stamps.
- [x] **Step 2:** Assert health version equals package.json in the health test. Run + tsc.
- [x] **Step 3: Commit** with the AlphaZoo slice below.

### Task 2: AlphaZoo honesty markers

**Files:**
- Modify: `vibe-trading/backend/services/alphaZoo.ts` (bench/compare meta `degraded: true`, `fetched_instruments: 0`, rows/result `source: "catalog_base"`)
- Test: `vibe-trading/backend/__tests__/agentHardening.test.ts`

- [x] **Step 1:** Bench job test asserts degraded meta + catalogue source tags.
- [x] **Step 2:** Run + tsc.

### Task 3: Exit battery + evidence

- [x] **Step 1:** Backend TS full suite + tsc.
- [x] **Step 2:** Record evidence incl. deferred items below.
- [x] **Step 3: Commit** docs.

---

## Deferred (recorded, not silently dropped)

- **`api.ts` facade split** (2,861 lines, ~208 exports): mechanical move of
  endpoint groups behind domain modules re-exported by `api.ts`. No
  behaviour gain; high churn against 1,065 frontend tests. Do it as its own
  refactor increment when a touching feature justifies it.
- **Dead connector profiles** (`alpaca_paper`, `binance_readonly` seeded in
  `state.ts`): the live portfolio path is gateway-only, but the profiles
  are rendered by the settings UI and referenced by the live-runner
  default. Removal is a product decision, not a code-only cleanup.
- **Pixel Office**: stays gated (dates in `state.ts` tasks are seeded demo
  content behind the existing surface; no change).
- **Live smoke per touched page**: operator-gated (needs booted stack).
- **Frontend locale version strings** (`v0.1.19` in 11 locale files): display
  copy; single-sourcing i18n strings needs a build-time injection decision.
