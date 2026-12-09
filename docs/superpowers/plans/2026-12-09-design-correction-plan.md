# Design Correction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate every remaining fabricated number, seeded-as-real state, and unvalidated contract in vibe-trading, so every quantitative value reaching the UI is computed from data actually read and carries machine-readable provenance — then restore the removed capabilities (scheduler, channel delivery, alpha bench) as real engines in follow-up plans.

**Architecture:** Python core/gateway stays the compute plane for lake data (backtests, future alpha IC); the TS BFF becomes a validating aggregator that attaches provenance and fails closed to typed `unavailable`; the frontend renders loading/empty/unavailable/demo states from shared schema types and never invents defaults. This plan (Part A) covers labeling, contract/provenance boundary, and seeded-state removal. Scheduler, channel adapters, and real alpha computation are independent subsystems and get their own plans (Part B/C/D, §8) before execution, per the scope check.

**Tech Stack:** TypeScript/Express BFF (`tsx --test`), React/Vite (`vitest`), zod (already a dependency, currently unused — no new dependencies), Python core (`pytest`) for follow-up compute plans.

**Spec:** Evidence table in §Evidence below (verified in-tree 2026-12-09); precedent decisions in `docs/superpowers/plans/2026-12-09-app-honesty-persistence.md` (remove/hide stubs, honesty-test pattern, entity-store persistence).

## Global Constraints

- Provenance or null: every quantitative field carries `source`, `as_of`, and `reason` when unavailable; a number without provenance is a failing test.
- Compute or 404: no constants, jitter, or estimates presented as measurements; removing a surface means route absent (404) + UI removed, matching the Shannon/Research-Lab precedent.
- TDD: every behavior change gets a failing test first; backend `npm run test:backend` (`tsx --test`), frontend `npm run test:frontend` (`vitest run`), types `npm run lint` (`tsc --noEmit`), bundle `npm run build`.
- No new dependencies. Reuse `entityPersistence`, existing honesty-test patterns (`backend/__tests__/*.honesty.test.ts`), and `shared/format.ts` provenance labels.
- Epoch **milliseconds** for instants at API boundaries; ISO-8601 strings only for domain dates (`data_as_of`).
- Demo/seeded state is either not seeded, or carries `demo: true` end-to-end and renders a badge.
- Every phase touching frontend code ends with `npm run build` and a dist grep for the removed strings.

## Review Focus

- Restart mid-queue double-fires a scheduled run — claim-via-CAS before execute (tested in Part B plan, pinned here as a constraint on Task 8's interface).
- A cron wall-time that DST skips must yield the next valid fire time, never a shifted wrong-time fire (Task 6 tests).
- A legacy persisted row (seconds-unit `next_run_at`, seeded run ids) hydrated after migration must not resurrect fabricated values (Task 5/6 tests).
- Core/gateway schema drift returning `undefined` metrics must surface as typed `unavailable`, never `NaN` in JSON (Task 6 contract tests).
- A provider/connection secret must never appear in any GET response, log, or persisted read model (Tasks 6–7 tests assert absence).

## Evidence (spec baseline, 2026-12-09)

| ID | Finding | Anchor |
|----|---------|--------|
| G1 | Alpha bench = `base_ic + deterministicJitter`, `fetched_instruments: 0`; readiness `ready:true` for non-lake universes | `backend/services/alphaZoo.ts` `startAlphaBenchJob`, `getAlphaReadiness` |
| G2 | No scheduler exists; scheduled records never fire | no timer scans due runs in `backend/` |
| G3 | No channel adapters; Feishu guide step5 claims hot-apply | `en.json:1107` (all locales) |
| G4 | Seeded state as user state: `ensureSeededRuns()` 3 runs, `paper_us_core`, Pixel agents/tasks, `loadIntradayDemoWorkspace()` | `backtestData.ts:542`, `state.ts:79`, `frontend/lib/intradayEdge.ts:372` |
| G5 | `elapsed_seconds: 3.4`, artifact sizes `length*42`/`*64`, truncated fake sha | `backtestData.ts:375,383-398` |
| G6 | Hardcoded Gemini model names as catalogue + default | `workspaceRoutes.ts:739-751`, `state.ts:307,343-346` |
| G7 | `/live/halt` + `/live/resume` dead endpoints | `workspaceRoutes.ts:1166,1180` |
| G8 | 5 modified Python files uncommitted/untested | `git status` (brokers/gateway/interfaces) |

## File Structure

- Create: `vibe-trading/shared/provenance.ts` — Provenance type + helpers (single source for backend and frontend).
- Create: `vibe-trading/shared/schemas.ts` — zod schemas for backtest-run and portfolio payloads (migrated domains only; expand task by task).
- Create: `vibe-trading/backend/services/geminiModels.ts` — `fetchGeminiModelIds(apiKey)` (isolates the Google models call for stubbing).
- Modify: `vibe-trading/backend/services/alphaZoo.ts` — readiness from coverage; bench/compare execution deleted (Part A), compute lands in Part D.
- Modify: `vibe-trading/backend/routes/alphaRoutes.ts` — bench/compare routes removed in Part A.
- Modify: `vibe-trading/frontend/pages/AlphaZoo.tsx`, `frontend/hooks/useAlphaJob.ts`, `frontend/lib/api.ts` — bench/compare UI + client removed in Part A.
- Modify: `vibe-trading/backend/services/backtestData.ts` — real elapsed/size/sha; seeding gated (Task 5).
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts` — halt/resume deleted; gemini branch delegates to `geminiModels.ts`.
- Modify: `vibe-trading/frontend/i18n/locales/*.json` — Feishu step5 truth copy (all 11 locales).
- Modify: `vibe-trading/frontend/lib/api.ts` — migrated-domain types imported from `shared/` (Task 8).
- Tests: `backend/__tests__/{alphaHonesty,researchSurfaceHonesty,backtestProvenance,geminiModels}.test.ts`, `frontend/pages/__tests__/AlphaZoo.test.tsx` (bench assertions removed).

Tasks 1–8 are Part A and ship independently. Part B (scheduler), Part C (channel adapters), Part D (alpha compute) each get their own plan file under `docs/superpowers/plans/` before execution (§8 lists the interfaces they must produce).

---

### Task 1: Feishu guide truth copy

**Files:**
- Modify: `vibe-trading/frontend/i18n/locales/{en,de,es,ar,fa,id,ja,ko,pt-BR,tr,zh-CN}.json` (`settings.channels.guides.feishu.step5` only)
- Test: `vibe-trading/frontend/components/settings/__tests__/ChannelSettings.test.tsx`

**Interfaces:**
- Consumes: nothing.
- Produces: guide text containing no apply/hot-swap claim; en step5 exactly: `"Create a version and publish the app (admin approval if your tenant requires it), then save the enabled setting here — no delivery adapter is implemented in this build, so enabling stores configuration only. For international Lark tenants, set domain to \"lark\"."`

- [ ] **Step 1: Write the failing test**

```tsx
// in ChannelSettings.test.tsx Feishu guide test, after the existing step assertions:
expect(screen.queryByText(/hot-applies/)).not.toBeInTheDocument();
expect(screen.getByText(/no delivery adapter is implemented/)).toBeInTheDocument();
```

- [ ] **Step 2: Run test to verify it fails**

Run: `npx vitest run frontend/components/settings/__tests__/ChannelSettings.test.tsx`
Expected: FAIL — "hot-applies" text found.

- [ ] **Step 3: Implement the copy change**

Replace `feishu.step5` in all 11 locales with translations of the exact en string above (same meaning, no hot-apply claim). Edit locale files by targeted string replacement; do not reformat JSON.

- [ ] **Step 4: Run test to verify it passes**

Run: `npx vitest run frontend/components/settings/__tests__/ChannelSettings.test.tsx frontend/i18n/__tests__/i18n.test.ts`
Expected: PASS (parity: key sets unchanged).

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/i18n/locales vibe-trading/frontend/components/settings/__tests__/ChannelSettings.test.tsx
git commit -m "docs(vibe): feishu guide no longer claims hot-apply delivery"
```

### Task 2: Remove dead `/live/halt` and `/live/resume`

**Files:**
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:1166-1190` (delete both handlers)
- Test: `vibe-trading/backend/__tests__/liveRuntime.honesty.test.ts`

**Interfaces:**
- Consumes: `GET /live/status` unchanged (still returns `global_halted` from `liveRuntimeState`, default false).
- Produces: `POST /live/halt` and `POST /live/resume` → 404.

- [ ] **Step 1: Write the failing test**

```ts
test("POST /live/halt and /live/resume are absent (no frontend caller remains)", async () => {
  for (const path of ["/live/halt", "/live/resume"]) {
    const res = await fetch(`${base}${path}`, { method: "POST", headers: { "content-type": "application/json" }, body: "{}" });
    assert.equal(res.status, 404, path);
  }
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `npx tsx --test backend/__tests__/liveRuntime.honesty.test.ts`
Expected: FAIL — 200 responses (handlers still registered).

- [ ] **Step 3: Implement**

Delete both route registrations in `workspaceRoutes.ts`. Leave `liveRuntimeState.global_halted` and `/live/status` untouched. Remove any test in `liveRuntime.honesty.test.ts` that asserts halt/resume success; keep the 404 assertions per Step 1.

- [ ] **Step 4: Run test to verify it passes**

Run: `npx tsx --test backend/__tests__/liveRuntime.honesty.test.ts && npm run test:backend`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/backend/routes/workspaceRoutes.ts vibe-trading/backend/__tests__/liveRuntime.honesty.test.ts
git commit -m "feat(vibe): remove dead live halt/resume endpoints"
```

### Task 3: Alpha Zoo interim honesty — readiness from coverage, bench/compare removed

**Files:**
- Modify: `vibe-trading/backend/services/alphaZoo.ts` (`getAlphaReadiness` at :226; delete `startAlphaBenchJob`, `startAlphaCompareJob`, `attachAlphaStream`, job maps, `deterministicJitter`)
- Modify: `vibe-trading/backend/routes/alphaRoutes.ts` (delete bench/compare/stream routes; keep `/alpha/readiness`, `/alpha/list`, `/alpha/:alphaId`)
- Modify: `vibe-trading/frontend/pages/AlphaZoo.tsx` (remove bench/compare run UI + `ResultPanel`/`TopTable`/`CategoryBadge` if now unused), `frontend/hooks/useAlphaJob.ts` (delete file + its test), `frontend/lib/api.ts` (remove `createAlphaBench`, `createAlphaCompare`, `alphaBenchStreamUrl`, `alphaCompareStreamUrl`, `getAlphaBenchJob`, `getAlphaCompareJob` and bench/compare result types)
- Test: create `vibe-trading/backend/__tests__/alphaHonesty.test.ts`; modify `backend/__tests__/agentHardening.test.ts` (remove bench-job assertions); modify `frontend/pages/__tests__/AlphaZoo.test.tsx` (remove bench UI assertions)

**Interfaces:**
- Consumes: `ALPHA_CATALOG` (unchanged, catalog browsing is real).
- Produces: `getAlphaReadiness(): { universes: Record<string, { ready: boolean; reason: "no_lake_coverage" | "lake_coverage" }>; zoo_counts: Record<string, number> }` — in Part A every catalog universe reports `{ready:false, reason:"no_lake_coverage"}` because the lake is NSE-equity-only and no alpha universe maps to it; Part D populates real coverage. `POST /alpha/bench`, `POST /alpha/compare`, stream routes → 404.

- [ ] **Step 1: Write the failing tests**

```ts
test("readiness never claims a universe the lake cannot serve", async () => {
  const body = await (await fetch(`${base}/alpha/readiness`)).json();
  for (const u of ["us_sp500", "csi300", "hk_hsi", "crypto_top20"]) {
    assert.equal(body.universes[u].ready, false, u);
    assert.equal(body.universes[u].reason, "no_lake_coverage", u);
  }
});
test("bench/compare execution is absent, not jittered constants", async () => {
  for (const p of ["/alpha/bench", "/alpha/compare"]) {
    const res = await fetch(`${base}${p}`, { method: "POST", headers: { "content-type": "application/json" }, body: "{}" });
    assert.equal(res.status, 404, p);
  }
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `npx tsx --test backend/__tests__/alphaHonesty.test.ts`
Expected: FAIL — readiness claims `ready:true`; bench returns 200.

- [ ] **Step 3: Implement backend**

In `alphaZoo.ts`: rewrite `getAlphaReadiness` to return the Produces shape above for every `ALPHA_CATALOG` universe; delete bench/compare job machinery. In `alphaRoutes.ts`: delete the six bench/compare/stream route registrations and now-unused imports.

- [ ] **Step 4: Implement frontend removal**

Delete `useAlphaJob.ts` + test; remove bench/compare sections from `AlphaZoo.tsx` (keep catalog list/detail); remove the api clients/types named above. Update `AlphaZoo.test.tsx` and `agentHardening.test.ts` accordingly.

- [ ] **Step 5: Run tests to verify they pass**

Run: `npm run test:backend && npm run test:frontend && npm run lint`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add vibe-trading/backend/services/alphaZoo.ts vibe-trading/backend/routes/alphaRoutes.ts vibe-trading/backend/__tests__ vibe-trading/frontend
git commit -m "feat(vibe): alpha bench removed pending real compute; honest readiness"
```

### Task 4: Stop auto-seeding backtest runs

**Files:**
- Modify: `vibe-trading/backend/services/backtestData.ts:542-575` (`ensureSeededRuns`)
- Modify: `vibe-trading/backend/routes/backtestRoutes.ts` (remove `await ensureSeededRuns()` calls)
- Test: `vibe-trading/backend/__tests__/backtestSeeding.test.ts` (create)

**Interfaces:**
- Consumes: `runDynamicBacktest` (unchanged) for user-created runs.
- Produces: `GET /runs` on a cold start returns only runs actually created this process (empty initially); `ensureSeededRuns` deleted. E2E fixture seeding remains available via `seed_e2e_datalake.py` (Python side, unchanged).

- [ ] **Step 1: Write the failing test**

```ts
test("GET /runs on a fresh router returns no seeded demo runs", async () => {
  const res = await fetch(`${base}/runs`);
  assert.equal(res.status, 200);
  const runs = await res.json();
  assert.deepEqual(runs, []);
});
test("seeded demo run ids are not fabricated into existence", async () => {
  const res = await fetch(`${base}/runs/run_20261124_nifty_largecap_momentum`);
  assert.equal(res.status, 404);
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `npx tsx --test backend/__tests__/backtestSeeding.test.ts`
Expected: FAIL — seeded runs present.

- [ ] **Step 3: Implement**

Delete `ensureSeededRuns` and its 8 call sites in `backtestRoutes.ts`. Grep for `run_20261124|run_20261121|run_20261118` in tests/fixtures and update any that assumed seeded runs to create runs via the real `POST /api/backtest/simulate` path (`backtestRoutes.ts:29`) instead.

- [ ] **Step 4: Run test to verify it passes**

Run: `npm run test:backend && npm run test:frontend`
Expected: PASS (fix any Reports/BacktestingLab tests that asserted seeded rows).

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/backtestData.ts vibe-trading/backend/routes/backtestRoutes.ts vibe-trading/backend/__tests__
git commit -m "feat(vibe): stop seeding demo backtest runs into Reports"
```

### Task 5: Demo-state labeling for Paper, Pixel Office, Intraday demo

**Files:**
- Modify: `vibe-trading/backend/services/state.ts` (`paperAccounts` seed at :79, `pixelOfficeState` seed at :194)
- Modify: `vibe-trading/backend/services/intradayEdge.ts:612` (`buildDemoScenario`), `vibe-trading/frontend/lib/intradayEdge.ts:372` (`loadIntradayDemoWorkspace`)
- Test: `vibe-trading/backend/__tests__/demoSeeding.test.ts` (create); update `paperPersistence.test.ts:151` assertion

**Interfaces:**
- Consumes: POST create endpoints for paper accounts (already real), pixel-office actions (already real).
- Produces: all three stores start **empty** (`paperAccounts = []`, pixel board `{agents: [], tasks: []}` with create flows unchanged); intraday demo state carries `demo: true` on the workspace payload and `/api/intraday/demo` responses, and the journal UI renders a demo badge from that field. `paper_us_core` no longer exists by default; `paperPersistence.test.ts` creates its account explicitly.

- [ ] **Step 1: Write the failing tests**

```ts
test("paper accounts start empty — no seeded demo account", async () => {
  const res = await fetch(`${base}/api/paper-accounts`);
  const accounts = await res.json();
  assert.deepEqual(accounts, []);
});
test("pixel office starts empty", async () => {
  const res = await fetch(`${base}/api/pixel-office`);
  const board = await res.json();
  assert.deepEqual(board.agents, []);
  assert.deepEqual(board.tasks, []);
});
test("intraday demo payload is machine-labeled demo", async () => {
  const res = await postJson("/api/intraday/demo", { mode: "active_banking" });
  const body = await res.json();
  assert.equal(body.demo, true);
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `npx tsx --test backend/__tests__/demoSeeding.test.ts`
Expected: FAIL — seeded rows present; no `demo` field.

- [ ] **Step 3: Implement**

Empty the two seed literals in `state.ts` (keep types). Add `demo: true` to the object returned by `buildDemoScenario` consumers (`/api/intraday/demos`, `/api/intraday/demo`) and to the frontend `loadIntradayDemoWorkspace` result type; render the existing demo badge in the journal from that field (no badge ⇒ no demo claim). Update `paperPersistence.test.ts:151` to create-then-assert instead of asserting the seed.

- [ ] **Step 4: Run tests to verify they pass**

Run: `npm run test:backend && npm run test:frontend && npm run lint`
Expected: PASS. Frontend Paper/Pixel tests that assumed seeds are updated to create their fixtures via the (mocked) create flows.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/state.ts vibe-trading/backend/services/intradayEdge.ts vibe-trading/backend/routes/intradayRoutes.ts vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/backend/__tests__ vibe-trading/frontend
git commit -m "feat(vibe): empty-start paper/pixel state; intraday demo machine-labeled"
```

### Task 6: Provenance schema + boundary validation; kill estimated backtest fields

**Files:**
- Create: `vibe-trading/shared/provenance.ts`, `vibe-trading/shared/schemas.ts`
- Modify: `vibe-trading/backend/services/backtestData.ts:375,383-398,406-409` (elapsed, sizes, hashes), `vibe-trading/backend/services/coreClient.ts` (validate simulate/correlation responses), `vibe-trading/backend/services/gateway.ts` (validate health response at the points consumed)
- Test: create `vibe-trading/backend/__tests__/backtestProvenance.test.ts`, `backend/__tests__/contractReplay.test.ts` + fixtures under `backend/__tests__/fixtures/`

**Interfaces:**
- Consumes: `SYNTHETIC_SOURCE`/`UNAVAILABLE_SOURCE` from `shared/format.ts` (unchanged values).
- Produces (exact):
  - `Provenance = { source: "datalake" | "gateway" | "provider" | "catalog" | "user" | "computed" | "unavailable"; as_of: string | null; reason?: string }` in `shared/provenance.ts`.
  - `artifactDigest(csv: string): { size_bytes: number; sha256: string }` exported from `backtestData.ts` — `size_bytes === Buffer.byteLength(csv)`, `sha256` = full lowercase hex sha256 of `csv`.
  - Backtest run payload gains `provenance: Provenance[]` (one per symbol, from `sourceBySymbol`) and `elapsed_seconds` measured with `performance.now()` around simulation (≥0, never constant 3.4); run_card artifact entries use `artifactDigest` over the actual generated CSV strings.
  - Core/gateway zod schemas in `shared/schemas.ts` (`simulatePortfolioResultSchema`, `gatewayHealthSchema`); parse failure ⇒ existing typed unavailable result, never partial fields.

- [ ] **Step 1: Write the failing tests**

```ts
test("artifactDigest hashes the actual csv bytes", async () => {
  const { artifactDigest } = await import("../services/backtestData.ts");
  const csv = "timestamp,equity,drawdown\n2026-01-01,100000,0\n";
  const d = artifactDigest(csv);
  assert.equal(d.size_bytes, Buffer.byteLength(csv));
  assert.equal(d.sha256, createHash("sha256").update(csv).digest("hex"));
});
test("malformed core simulate payload becomes typed unavailable, not NaN metrics", async () => {
  installCoreMockReturning({ equity_curve: "not-an-array" });
  const run = await runDynamicBacktest({ prompt: "t", codes: ["RELIANCE"], days: 30 });
  assert.equal(run.data.data_status, "unavailable");
  assert.ok(!JSON.stringify(run.data).includes("NaN"));
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `npx tsx --test backend/__tests__/backtestProvenance.test.ts backend/__tests__/contractReplay.test.ts`
Expected: FAIL — `artifactDigest` missing; malformed payload leaks through casts.

- [ ] **Step 3: Implement**

Add the two `shared/` modules. In `backtestData.ts`: build the real equity/trades CSV strings once, derive sizes/hashes via `artifactDigest`, measure elapsed, attach per-symbol `provenance`. In `coreClient.ts`/`gateway.ts`: zod-parse responses at the existing return points; parse failure returns the same null/unavailable path as transport failure today.

- [ ] **Step 4: Run tests to verify they pass**

Run: `npm run test:backend && npm run lint`
Expected: PASS. Record one real-shaped gateway health + one simulate payload as fixtures in Step 1's test file and assert schema acceptance.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/shared vibe-trading/backend/services/backtestData.ts vibe-trading/backend/services/coreClient.ts vibe-trading/backend/services/gateway.ts vibe-trading/backend/__tests__
git commit -m "feat(vibe): provenance + zod boundary validation; measured artifact digests"
```

### Task 7: Real Gemini model catalogue

**Files:**
- Create: `vibe-trading/backend/services/geminiModels.ts`
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts` gemini branch of `POST /settings/llm/models` (:739-751) and `state.ts:307,343-346` default model
- Test: create `vibe-trading/backend/__tests__/geminiModels.test.ts`

**Interfaces:**
- Consumes: `getProviderApiKey("gemini")` (unchanged).
- Produces: `fetchGeminiModelIds(apiKey: string): Promise<string[]>` — GET `https://generativelanguage.googleapis.com/v1beta/models` with header `x-goog-api-key` (never in URL), returns `models[].name` stripped of `models/` prefix, filtered to `supportedGenerationMethods` containing `generateContent`; throws on non-2xx. Route: no key ⇒ `{provider:"gemini", models:[], source:"unavailable", warning_code:"api_key_required"}`; fetch failure ⇒ same with `warning_code:"provider_unreachable"`. `state.ts` default gemini model becomes `process.env.GEMINI_MODEL ?? null` (type `string | null`); snapshot tolerates null by falling back to first fetched model at call time — no invented name anywhere (`grep gemini-4-hydrogen` returns only historical test fixtures, then none).

- [ ] **Step 1: Write the failing tests**

```ts
test("fetchGeminiModelIds strips prefix and filters to generateContent models", async () => {
  stubFetchToGemini([{ name: "models/gemini-x", supportedGenerationMethods: ["generateContent"] },
                     { name: "models/embed-y", supportedGenerationMethods: ["embedContent"] }]);
  assert.deepEqual(await fetchGeminiModelIds("k"), ["gemini-x"]);
});
test("POST /settings/llm/models for gemini without a key returns empty + warning, no invented names", async () => {
  const res = await postJson("/settings/llm/models", { provider: "gemini" });
  const body = await res.json();
  assert.deepEqual(body.models, []);
  assert.equal(body.warning_code, "api_key_required");
});
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `npx tsx --test backend/__tests__/geminiModels.test.ts`
Expected: FAIL — module missing; route returns hardcoded names.

- [ ] **Step 3: Implement**

Create `geminiModels.ts` per Produces; rewire the route branch; change `state.ts` default as specified (update `LLMSettings` consumers/tests that assumed a string default).

- [ ] **Step 4: Run tests to verify they pass**

Run: `npm run test:backend && npm run test:frontend && npm run lint`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/geminiModels.ts vibe-trading/backend/routes/workspaceRoutes.ts vibe-trading/backend/services/state.ts vibe-trading/backend/__tests__ vibe-trading/frontend
git commit -m "feat(vibe): gemini model catalogue from real models.list; no invented names"
```

### Task 8: Frontend types from shared schemas (migrated domains)

**Files:**
- Modify: `vibe-trading/frontend/lib/api.ts` (backtest-run + portfolio types), `vibe-trading/frontend/pages/Reports.tsx`, `frontend/pages/BacktestingLab.tsx` (only if their local types duplicate migrated ones)
- Test: `vibe-trading/frontend/lib/__tests__/api.contract.test.ts` (create; feed Task 6 recorded fixtures through the client parsers)

**Interfaces:**
- Consumes: `shared/schemas.ts` schemas + types from Task 6.
- Produces: `api.getRun`/`listRuns` and portfolio snapshot return `z.infer` types; runtime parse failure throws `ApiError` with code `contract_violation` (new code, exported) instead of propagating malformed shapes into components.

- [ ] **Step 1: Write the failing test**

```ts
test("a malformed run payload fails closed with contract_violation", async () => {
  stubFetchOk({ run_id: 42, metrics: "hot" });
  await expect(api.getRun("r1")).rejects.toMatchObject({ code: "contract_violation" });
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `npx vitest run frontend/lib/__tests__/api.contract.test.ts`
Expected: FAIL — payload passes through unvalidated.

- [ ] **Step 3: Implement**

Import schemas in `api.ts`; parse in the migrated client fns; delete duplicated hand-written interfaces for those domains.

- [ ] **Step 4: Run tests to verify they pass**

Run: `npm run test:frontend && npm run lint && npm run build`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add vibe-trading/frontend/lib/api.ts vibe-trading/frontend/lib/__tests__/api.contract.test.ts vibe-trading/shared
git commit -m "feat(vibe): frontend consumes shared contract schemas, fails closed"
```

## 5. Verification gates (every task)

```bash
cd vibe-trading && npm run test:backend && npm run test:frontend && npm run lint && npm run build
```
Plus per-task greps from the steps above. Python suites must be run for any task touching Python (Part B–D); Part A touches none.

## 6. Self-review checklist (run before execution)

- Spec coverage: G1→Task 3, G2→Part B (§8), G3→Task 1 + Part C, G4→Tasks 4–5, G5→Task 6, G6→Task 7, G7→Task 2, G8→§7. No orphan findings.
- Step scan: every step names one action with a checkable result; bodies appear only where the signature/test leave a genuine choice (Task 6 schemas, Task 7 fetch shape) — those are pinned by exact interfaces instead.
- Type consistency: `Provenance`, `artifactDigest(csv)`, `fetchGeminiModelIds(apiKey)`, readiness shape, and `demo:true` are defined once (Tasks 3/5/6/7) and consumed verbatim later (Task 8).
- Review Focus coverage: DST cron → Part B tests + Task 6's `computeNextRunAt` precedent tests already in `researchSurfaceHonesty.test.ts`; legacy-row hydration → Tasks 4–6 fixture tests; schema drift → Task 6/8 contract tests; secret leakage → Task 7 header rule + existing settingsPersistence masked-key tests; restart double-fire → Part B entry constraint (§8).
- Proportion: this plan decides interfaces/tests/gates; it does not transcribe implementations.

## 7. Repo hygiene (before merging Part A)

- Commit the pre-existing working tree in logical chunks (vibe honesty work, Python gateway/interfaces, intraday rebuild) — 59 files is unreviewable as one diff.
- Run Python suites for the 5 modified Python files and fix fallout first; BFF contract fixtures (Task 6) must be recorded from the *actual* current core/gateway shapes.
- Delete orphaned i18n keys (`researchLab.*`, vault/channel-test strings) in the same commit that removes their last consumer (Tasks 1/3), guarded by `frontend/i18n/__tests__/i18n.test.ts` parity tests.

## 8. Follow-up plans (separate subsystem plans, written before execution)

- **Part B — Scheduler:** single-instance runner claiming due `scheduled_run` entities via entity-store CAS, executing via the existing session machinery, storing verdicts from actual output; `next_run_at` recomputed from the real scheduler semantics. Entry constraint: restart-double-fire test first.
- **Part C — Channel adapters:** adapter interface (configure/test/deliver) in Python core; Telegram + Discord over their HTTP APIs; secrets via provider-key mechanism; `/channels/status` derived from adapter registry + last real probe.
- **Part D — Alpha compute:** core-side IC/IR over lake bars evaluating catalog formulas (catalog expressions only, sandboxed), warmup filtering by `min_warmup_bars`, readiness from real coverage query; re-enables bench/compare UI removed in Task 3.
