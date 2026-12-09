# App Honesty Pass + State Persistence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove every UI surface that shows educational text, demo seeds, or hardcoded stub data where a real implementation should be, and move the remaining in-memory `vibe-trading` state slices onto the existing core entity-store persistence pattern so restarts lose nothing.

**Architecture:** Three phases. Phase A deletes dead code and rebuilds the stale frontend bundle. Phase B makes stub endpoints honest — the chosen strategy is **remove/hide**, matching the `/api/portfolio/history` precedent ("was fabricated sample data; removed on purpose"). Phase C adopts the existing `entityPersistence` write-through queue (`backend/services/entityPersistence.ts`, spec 0007 P3) for the state slices that survive Phase B: `paperAccounts`, `pixelOfficeState`, `portfolioState`. Stubs slated for removal do not get persistence.

**Tech Stack:** TypeScript/Express BFF (`vibe-trading/backend`), React/Vite frontend, `tsx --test` backend tests, Vitest frontend tests, core entity store on :8000 (`/entities/{kind}` routes in `interfaces/src/tradex_interfaces/routes/agent.py`).

**Spec:** Baseline audit of 2026-12-09 (this session): frontend page audit + backend endpoint audit + infra baseline. Decisions recorded: stubs are **removed/honest-empty**, not implemented; persistence target is the **core workspace/entity store**, not a new Node-local store; scope is everything (stubs, dead code, persistence, datalake verification).

## Global Constraints

- TDD: every behavior change gets a failing test first (`backend/__tests__/*.test.ts` run via `npm run test:backend` = `tsx --test`; frontend via `npm run test:frontend` = `vitest run`).
- No new dependencies. Reuse `entityPersistence.enqueuePut/hydrate` and the `settingsPersistence.ts`/`researchPersistence.ts` module shape exactly.
- Core entity `kind` is an arbitrary path string (`agent.py` `/entities/{kind}` is generic); use snake_case kinds: `paper_account`, `pixel_office`, `portfolio_state`.
- BFF auth (`bffAuthMiddleware` in `backend/app.ts`) and `CORE_SERVICE_TOKEN` forwarding are unchanged.
- When core is unconfigured, `entityPersistence` drops ops silently (cache-only mode) — hydration functions must return 0 and callers must tolerate empty state.
- Do NOT implement the removed integrations (Shannon/Gildata, Alpaca mandates, Telegram/Discord, history job runner). Honest absence only.
- The frontend `dist/` bundle currently contains the OLD four-tab Intraday Edge UI (`DailyRoutineTab`/`FivePointFilterTab` strings present in `dist/assets/IntradayEdge-*.js`). Every phase that touches frontend code ends with `npm run build` in `vibe-trading/`.

## Review Focus

1. **SSE `mandate.proposal` / `mandate.committed` events** — `frontend/lib/api.ts:2308-2440` types and `Agent.tsx`/`MandateProposalCard` consume them. If mandate routes are removed, no producer remains; the event types may stay (harmless) but no UI may render a card for an event that can never arrive. Test: Agent page renders without mandate card when no proposal events exist.
2. **Restart mid-queue** — `entityPersistence` revisions live in memory; `hydrate()` repopulates them. A paper-account advance enqueued but not flushed before restart must not double-apply on replay. The CAS revision makes replay conflict-safe; the conflict handler must adopt remote, never overwrite silently.
3. **Channel config vs channel runtime** — `channelState.channels` config is already persisted via `settingsPersistence`. After the honesty pass the config may still be saved, but `/channels/status` must never report `running: true` or `configured: true` for an adapter that does not exist.
4. **`advancePaperAccount` math** — persistence must wrap the mutation, not alter it. Quantity/mark-price logic in `state.ts:151` stays byte-identical; only a `enqueuePut` is added after the mutation.
5. **`/api/connections` GET is partially real** — `portfolioState.profiles` includes the real `tradex_gateway` profile. Only the per-connection `check`/`accounts` stubs and the `alpaca_paper` profile (no Alpaca adapter exists anywhere in the repo) are fake. Do not remove the gateway profile or break `ConnectionCenter`'s real path.

---

### Task 1: Delete dead Intraday Edge tabs and rebuild bundle

**Files:**
- Delete: `vibe-trading/frontend/components/intraday/DailyRoutineTab.tsx`
- Delete: `vibe-trading/frontend/components/intraday/FivePointFilterTab.tsx`
- Check/delete: `vibe-trading/frontend/components/intraday/__tests__/` entries that import them
- Verify no other imports: `grep -rn "DailyRoutineTab\|FivePointFilterTab" vibe-trading/frontend`

**Interfaces:**
- Consumes: nothing.
- Produces: a `dist/` bundle matching current source (3-tab Intraday Edge: desk/watchlist/journal).

- [ ] **Step 1: Confirm zero importers**

Run: `cd vibe-trading && grep -rn "DailyRoutineTab\|FivePointFilterTab" frontend/ | grep -v "components/intraday/\(DailyRoutineTab\|FivePointFilterTab\).tsx:"`
Expected: no output.

- [ ] **Step 2: Delete the two files and any tests importing them**

- [ ] **Step 3: Run frontend tests and lint**

Run: `cd vibe-trading && npm run test:frontend && npm run lint`
Expected: PASS (adjust or delete tests that only covered the removed components).

- [ ] **Step 4: Rebuild and verify stale strings gone**

Run: `npm run build && grep -rl "Daily Intraday Selection Routine\|Mark No-Trade Day" dist/assets/`
Expected: build succeeds; grep returns nothing.

- [ ] **Step 5: Commit**

```bash
git add -A vibe-trading/frontend vibe-trading/dist 2>/dev/null; git add vibe-trading/frontend
git commit -m "chore(vibe): remove dead intraday routine tabs, rebuild bundle"
```

(`dist/` is likely gitignored — stage only if tracked; check `git check-ignore vibe-trading/dist` first.)

---

### Task 2: Shannon Portfolio — honest absence

**Files:**
- Modify: `vibe-trading/backend/routes/portfolioRoutes.ts:305-371` (the `/api/shannon/*` handlers)
- Delete: `vibe-trading/frontend/components/charts/ShannonPortfolio.tsx`
- Delete: `vibe-trading/frontend/lib/shannon.ts`
- Delete/update: `vibe-trading/frontend/components/charts/__tests__/ShannonPortfolio.test.tsx`, `frontend/lib/__tests__/shannon.test.ts`, `frontend/pages/__tests__/Correlation.test.tsx` (remove Shannon tab assertions)
- Modify: `vibe-trading/frontend/pages/Correlation.tsx` (remove the Shannon tab and its `shannon.status` gate)
- Modify: `vibe-trading/frontend/lib/api.ts` (remove shannon client fns if any — check `lib/shannon.ts` first; `api.ts:1364` lists "shannon" in some array, verify context)

**Interfaces:**
- Consumes: `/api/shannon/status` contract `{configured: boolean}`.
- Produces: no Shannon surface anywhere; Correlation page has no Shannon tab.

- [ ] **Step 1: Failing test — status reports unconfigured**

In `backend/__tests__/` add a test asserting `GET /api/shannon/status` → `{configured: false}` and `GET /api/shannon/catalog` + `POST /api/shannon/diagnosis` → 404. Run `npm run test:backend` — expect FAIL.

- [ ] **Step 2: Implement** — delete the three stub handlers; register nothing (404 is the honest answer). Simplest is removing the routes entirely.

- [ ] **Step 3: Remove frontend Shannon surface** — delete component, lib, tests; strip the tab from `Correlation.tsx`.

- [ ] **Step 4: Run tests** — `npm run test:backend && npm run test:frontend && npm run lint && npm run build`. Expected PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat(vibe): remove stubbed Shannon portfolio diagnosis"`

---

### Task 3: Live runtime / mandate stubs — honest absence

**Files:**
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:896-968` (`/live/accounts`, `/mandate/commit`, `/live/authorize`, `/live/connectors/:profileId/verify`)
- Modify: `vibe-trading/backend/services/state.ts:764` (`liveRuntimeState`)
- Frontend consumers to audit then gate/remove: `frontend/components/chat/MandateProposalCard.tsx`, `frontend/components/chat/LiveRuntimePanel.tsx`, `frontend/components/chat/RunnerStatus.tsx`, `frontend/pages/Runtime.tsx`, `frontend/pages/Agent.tsx`, `frontend/lib/api.ts:1029-1062` and the mandate event types at `:2308-2440`
- Tests: `frontend/components/chat/__tests__/MandateProposalCard.test.tsx`, `RunnerStatus.test.tsx`, `pages/__tests__/Runtime.test.tsx`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: no endpoint returns a fabricated account/mandate/authorization. `Runtime.tsx` keeps its real broker-status polling (`api.getLiveStatus`); only mandate/live-account panels backed by stubs are removed or show an honest empty state.

- [ ] **Step 1: Map every consumer** — grep `frontend/` for `live/accounts`, `mandate/commit`, `live/authorize`, `connectors/`, `mandate.proposal`, `mandate.committed`. List which components render only stub-fed data.

- [ ] **Step 2: Failing backend test** — each removed endpoint returns 404; `GET /live/status` (if it exists and is real) still works. Run, expect FAIL.

- [ ] **Step 3: Remove stub routes and `liveRuntimeState`** if no real consumer remains; otherwise reduce endpoints to honest shapes (empty account list, `configured:false`).

- [ ] **Step 4: Gate/remove the UI components** that only rendered stub data. Keep SSE event types in `api.ts` only if Agent page still references them; otherwise delete the types and `MandateProposalCard`/`LiveRuntimePanel` if orphaned.

- [ ] **Step 5: Run tests + build.** Expected PASS. Commit `feat(vibe): remove stubbed live-runtime and mandate endpoints`.

---

### Task 4: Channels — honest runtime status

**Files:**
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:763-830` (`/channels/status`, `/channels/config*`, `/channels/:name/test`, start/stop/pairing)
- Modify: `vibe-trading/frontend/components/settings/ChannelSettings.tsx`, `ChannelConfigPanel.tsx`
- Consumer: `frontend/pages/Scheduled.tsx:163-178,392-570` (delivery channel picker — already handles "no channels" empty state)
- Tests: `frontend/pages/__tests__/SettingsChannels.test.tsx`, `Scheduled.test.tsx`

**Interfaces:**
- Consumes: persisted `channelState.channels` config (settings kind `channels` — stays).
- Produces: `/channels/status` reports `running:false` always and `configured:false` per channel (no adapter exists); `/channels/:name/test` returns `{ok:false, error:"no adapter implemented"}` or the route is removed; config GET/PUT may remain (it is real persisted settings) but the UI labels it "configuration only — no delivery adapter".

- [ ] **Step 1: Failing test** — status never reports running/configured for telegram/discord/email; test endpoint does not return `ok:true`. Run, expect FAIL.

- [ ] **Step 2: Implement honest status** in the route handlers (derive from a hardcoded empty adapter registry, or delete runtime routes and keep only config GET/PUT).

- [ ] **Step 3: Update UI copy** — ChannelSettings shows the "no adapter" note; Scheduled delivery picker already degrades to `deliveryNoChannels`.

- [ ] **Step 4: Run tests + build.** Commit `feat(vibe): honest channel runtime status (no adapters)`.

---

### Task 5: Data sources & history jobs — remove fabricated jobs

**Files:**
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:379-436` (`/data/scans`, `/data/capabilities`, `/data/history/*`)
- Modify: `vibe-trading/backend/services/state.ts:487-509` (`historyStorageState`, `historyJobs`, `scanJobs`), `:648-663` (`dataSourceSettingsState`)
- Frontend: `frontend/components/settings/HistoryStorageSettings.tsx`, `frontend/pages/Settings.tsx` (data-source sections), `frontend/lib/api.ts:623-636`, route `/history-storage` in `frontend/router.tsx:182-183`, nav entry in `frontend/components/layout/navigation.ts`
- Tests under `frontend/components/settings/__tests__/` and `pages/__tests__/`

**Interfaces:**
- Produces: `/history-storage` route and nav item gone; `/data/*` endpoints either deleted (404) or return honest empties (`[]`, `sources: []`); `dataSourceSettingsState.gildata_features` UI section removed (Gildata/Tushare/Baostock have no implementation).

- [ ] **Step 1: Decide per endpoint** — verify each handler in `workspaceRoutes.ts:379-436`; any that computes real state stays, all hardcoded ones go. Document the split in the commit message.

- [ ] **Step 2: Failing tests** — removed endpoints 404; `dataCapabilities` (if kept) returns `sources: []`.

- [ ] **Step 3: Remove page, route, nav item, api client fns, and dead state slices.** Remove `gildata_features` from `dataSourceSettingsState` and its `settingsPersistence` applier (`settingsPersistence.ts:62-69,139-147`) — keep the entity kind but drop the field, or leave the applier tolerant of missing field (it already is: only applies when array present).

- [ ] **Step 4: Run tests + build.** Commit `feat(vibe): remove fabricated history-job and data-source surfaces`.

---

### Task 6: Connections stubs — real check, empty accounts, drop Alpaca

**Files:**
- Modify: `vibe-trading/backend/routes/portfolioRoutes.ts:226-245` (`/api/connections/:id/check`, `/accounts`, plus `PUT endpoint` at `:220` which returns ok unconditionally)
- Modify: `vibe-trading/backend/services/state.ts:16-108` (`portfolioState.profiles` — remove `alpaca_paper` and any other profile with no adapter; keep `tradex_gateway`)
- Frontend: `frontend/components/portfolio/ConnectionCenter.tsx`, `PortfolioSourceEditor.tsx` — verify they handle `accounts: []` and a failed check honestly
- Tests: `frontend/components/portfolio/__tests__/ConnectionCenter.test.tsx`

**Interfaces:**
- Produces: `check` performs a real probe — for `tradex_gateway`, call gateway health (`gateway.ts` client already exists); for anything else return `{ok:false, error:"no adapter"}`. `accounts` returns `accounts: []` unless a real broker account source exists. `alpaca_paper` profile removed from `profiles`.

- [ ] **Step 1: Failing tests** — `check` on `tradex_gateway` reflects gateway reachability (mock fetch); `accounts` never returns `PA-849201`; `GET /api/connections` no longer lists `alpaca_paper`.

- [ ] **Step 2: Implement** — wire check to the existing gateway client health call; empty accounts; delete alpaca profile block.

- [ ] **Step 3: Run tests + build.** Commit `feat(vibe): honest connection checks; drop unimplemented alpaca profile`.

---

### Task 7: Misc stubs — provider test and system update

**Files:**
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:72-79` (`/api/system/update`), `:717-724` (`/settings/custom-providers/test`)
- Frontend callers in `frontend/lib/api.ts:638,892` and Settings pages

**Interfaces:**
- Produces: `/settings/custom-providers/test` performs a real minimal probe (e.g., GET the provider `base_url` with a short timeout, report status/latency, never fabricate `response_preview:"OK"`), or returns an honest error when no base_url is configured. `/api/system/update` either stays `{available:false}` (honest — no update channel exists; acceptable) or the Settings "check for updates" button is removed. Pick removal if the button implies a feature that cannot exist.

- [ ] **Step 1: Failing test** for custom-providers test endpoint (mock fetch: unreachable → `ok:false`; reachable → real status). Run, expect FAIL.

- [ ] **Step 2: Implement real probe or honest error.** Decide update endpoint per above; implement choice.

- [ ] **Step 3: Run tests + build.** Commit `feat(vibe): real custom-provider probe; honest update check`.

---

### Task 8: Persist `paperAccounts` via entity store

**Files:**
- Create: `vibe-trading/backend/services/paperPersistence.ts` (mirror `researchPersistence.ts` shape)
- Modify: `vibe-trading/backend/services/state.ts:109-224` (`paperAccounts`, `advancePaperAccount`)
- Modify: `vibe-trading/backend/routes/portfolioRoutes.ts:263-301` (call persist after create/advance)
- Modify: `vibe-trading/server.ts:29-35` (add `hydratePaperAccountsFromCore()`)
- Test: `vibe-trading/backend/__tests__/paperPersistence.test.ts`

**Interfaces:**
- Consumes: `entityPersistence.enqueuePut(kind, entityId, data, onConflict)` / `.hydrate(kind)`; `EntityRow {entity_id, data, revision}`.
- Produces: `persistPaperAccount(account)` and `hydratePaperAccountsFromCore(): Promise<number>`. Kind: `paper_account`, entityId: account id. On conflict, adopt remote record (replace local) — paper account is server-owned truth.

- [ ] **Step 1: Failing test** — create account → `enqueuePut` called with kind `paper_account`; hydrate replaces `paperAccounts` contents; conflict handler adopts remote.

- [ ] **Step 2: Implement `paperPersistence.ts`** copying the `researchPersistence.ts` pattern (read it first — 93 lines).

- [ ] **Step 3: Wire mutations** — `POST /api/paper-accounts` and `advancePaperAccount` call `persistPaperAccount` after mutating state. `advancePaperAccount` math unchanged.

- [ ] **Step 4: Wire hydration in `server.ts`** alongside existing hydrate calls, with the same `[paper] hydrated N account(s)` log line.

- [ ] **Step 5: Run tests.** Commit `feat(vibe): persist paper accounts to core entity store`.

---

### Task 9: Persist `pixelOfficeState`

**Files:**
- Modify: `vibe-trading/backend/services/state.ts:225-269`
- Modify: `vibe-trading/backend/routes/workspaceRoutes.ts:104-145` (pixel-office actions)
- Create or extend: a small persistence module (can live in `state.ts`-adjacent `pixelPersistence.ts` or reuse a generic single-doc helper if one exists — check `researchPersistence.ts` first)
- Modify: `vibe-trading/server.ts` hydration block
- Test: `backend/__tests__/pixelPersistence.test.ts`

**Interfaces:**
- Produces: kind `pixel_office`, single entity `board` holding `{agents, tasks}`; `persistPixelOffice()` after every action mutation; `hydratePixelOfficeFromCore(): Promise<number>` restores both arrays.

- [ ] **Step 1: Failing test** — action mutation enqueues put; hydrate restores agents/tasks.
- [ ] **Step 2: Implement** persistence module + wire action handlers + server.ts hydration.
- [ ] **Step 3: Run tests.** Commit `feat(vibe): persist pixel office board to core entity store`.

---

### Task 10: Persist `portfolioState` (connections + sources + display settings)

**Files:**
- Modify: `vibe-trading/backend/services/state.ts:16-108`
- Modify: `vibe-trading/backend/routes/portfolioRoutes.ts` (every mutation of `portfolioState.settings`/`connections`)
- Create: `vibe-trading/backend/services/portfolioPersistence.ts`
- Modify: `vibe-trading/server.ts` hydration block
- Test: `backend/__tests__/portfolioPersistence.test.ts`

**Interfaces:**
- Produces: kind `portfolio_state`, entities `settings` and `connections` (or one doc — pick one doc `portfolio` if simpler; entity store handles either). Hydrate restores `display_currency`, `sources`, `connections` array.

- [ ] **Step 1: Failing test** — PUT settings/connections enqueues; hydrate restores.
- [ ] **Step 2: Implement** module + wire mutation routes + server.ts hydration.
- [ ] **Step 3: Run tests.** Commit `feat(vibe): persist portfolio connections and settings`.

---

### Task 11: Datalake coverage verification (no code — verification gate)

**Files:** none modified. Produces a findings note appended to `AGENTS.md` or reported in the session.

- [ ] **Step 1: Inventory** — `.venv/bin/python -c` snippet using `ParquetStorage('data/')`: `symbols()` count, `date_range` per a sample, total size (`du -sh data/` → currently ~4.6G with `ohlcv/`, `fundamentals/`).

- [ ] **Step 2: Gap check** — `python trading/scripts/backfill_parquet.py --dry-run --universe nifty50 --timeframe 1m --months 1` to see what the lake is missing; do NOT run the real backfill in this plan (it hits broker APIs; flag to user as a follow-up ops task).

- [ ] **Step 3: Report** coverage vs gaps in the final summary.

---

### Task 12: Final verification sweep

- [ ] **Step 1:** `cd vibe-trading && npm run test:backend && npm run test:frontend && npm run lint && npm run build`
- [ ] **Step 2:** Python side untouched except reads — run `.venv/bin/python -m pytest tests/ -q -x` only if any Python file changed (none should have).
- [ ] **Step 3:** Restart `server.ts` (or note the user must), confirm boot logs show hydration lines and `/api/health` is ok; spot-check `/intraday-edge`, `/correlation`, `/settings`, `/portfolio` render without stub data.
- [ ] **Step 4:** Commit any stragglers; final summary lists removed surfaces, persisted slices, and datalake findings.

## Self-Review notes

- Spec coverage: stubs → Tasks 2-7; dead code → Task 1; persistence → Tasks 8-10; datalake → Task 11; verification → Task 12. `liveRuntimeState`, `historyStorageState`, `historyJobs`, `scanJobs`, `dataSourceSettingsState.gildata_features` are intentionally NOT persisted — their surfaces are removed in Tasks 3/5.
- Open dependency: Task 3 is the riskiest (SSE mandate events, chat UI). If consumers turn out to be load-bearing for spec 0007 agent work, fall back to honest-empty endpoints instead of deletion and note it in the commit.
