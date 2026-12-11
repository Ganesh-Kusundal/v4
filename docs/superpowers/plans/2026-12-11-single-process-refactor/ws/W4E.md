# W4E — UI as projection (wave 4b)

Consolidated brief. Sources: master plan §4/§5 (W4E), §0.3 (T7), §0.4 (T7 extended), §0.5 (T8), §2
(handoff), `corrections.md` Part 1 (C7, W4E T4/T5/T6/T9 rows) and Part 2 (R5, R6, R9, D8, D10, D11),
`review.md` §A/§B/§C/§D/§F, `verify/frontend.md`, `verify/node-backend.md`, `verify/routes-node.md`,
`verify/tests.md`, `file-manifest.csv`. Part 2 wins over Part 1 and the master plan.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 4b (sole workstream in the wave) |
| Gate to leave the wave (§4) | UI runs against a recorded stream with no backend; lint finds no arithmetic on price or quantity |
| Merge order | After 4a (W4C, W4B, W4D, W4A). Consumes W4A's generated client/schema, W4B desk, W4C options, W4D agent routes |
| Live trading (R6/D7) | Core live orders: **yes, at a tag**. Live orders through the Node desk: **paper only** until 4c |

## Files (manifest counts by action, grouped by dir; co-owners)

280 rows list W4E. `file-manifest.csv` (checked 2026-12-11):

| Dir | modify | move | delete | Co-owners |
|---|---|---|---|---|
| `vibe-trading/frontend/` | 271 | 0 | 3 | W1C on 2 (`lib/api.ts`, `pages/IntradayEdge.tsx`, then W4E) |
| `vibe-trading/shared/` | 6 | 0 | 0 | W4A on all 6 (4a then 4b) |

- The 3 deletes: `components/common/ConfirmDialog.tsx`, `lib/indicators.ts`, `lib/tearsheet.ts`.
- Discrepancies to fix at merge (see Review disposition): `ConfirmDialog.test.tsx` and
  `lib/__tests__/tearsheet.test.ts` are `modify` in the manifest but must be deleted with their subjects
  (D9: tests of deleted modules are removed by the deleting workstream via the integrator).
  `lib/apiAuth.ts` is `modify`; `verify/frontend.md` says delete (BFF token + SSE ticket, API key in
  localStorage). T1 below deletes it when the generated client replaces it — **INT to confirm the
  manifest action** (OPEN 1).

## Consumes / Produces

**Consumes:** W4A `contracts/schema.json` + generated client (`vibe-trading/shared/generated/api.ts`,
master T3 was W4A's; D6 dev dependency approved); W3D envelope/stream contract (`Envelope`,
`/snapshot`, replay REST — schema, not versioned dual-serve: UI and backend ship together); W4B desk
routes (`propose`/`confirm`/`cancel`, workspace projection); W4C options routes (registered by W4A T7);
W4D agent routes/tools; W1E `routes/safety.py` (`GET /safety`, R5). `PlanSpec` (W2A T6) for T7/T8 —
T7 does **not** wait for wave 6 (D8).

**Produces:** one generated client and one stream connection; per-stream `reduce(state, envelope)`;
render-only pages/components (no trading math, no trading state, no API key, no cached server results
in browser storage); halt control rendered from `GET /safety` (R5); research-journey UI (T7);
chat/workbench `PlanSpec` draft UI (T8, wave 6).

## Tasks

Test column: exact named test from the plan, or the explicit fallback the brief is allowed to use.

- [ ] **T1** Rewire the client to the generated client; one stream connection; delete raw fetches
  (17 raw `fetch(` sites outside `lib/api.ts`, incl. `lib/intradayEdge.ts` ×12, `IntradayChartSidecar.tsx:99`,
  `CandlestickWidget.tsx:140`) and the 19 unused `api.*` methods (`verify/frontend.md` list).
  Covers corrections **W4E T9**: ~97 of 122 UI endpoints exist only in the Node backend, ~25 have a
  Python route under a different path — every call site is repointed at the W4A/W4B/W4C/W4D route.
  `lib/intradayEdge.ts` is the desk API client (14 fetch sites, 35 wire types, 9 importers) — **modify,
  not delete** (C7); its fetches move to the generated client, types to generated types, `formatInr*`
  to `lib/formatters.ts`, and the localStorage workspace copy is dropped (server copy wins; the live
  overwrite bug was already fixed in W1C T2/C8). Delete `lib/apiAuth.ts` with its callers once no
  ticket flow remains (OPEN 1). *Test: no named test — gate: `git grep` finds no raw `fetch(` outside
  the generated client and no `/auth/sse-ticket` caller; existing `lib/__tests__/api*.test.ts` rewritten
  against the generated client (they break on replacement, `verify/frontend.md` "Tests").*
- [ ] **T2** `reduce(state, envelope)` per stream, replacing the hand-rolled reducers
  (`stores/agent.ts`, `lib/swarmStatus.ts`, `hooks/useLiveQuotes.ts` socket, `hooks/useSSE.ts`).
  *Test: reducer tests replay a recorded stream (master §5 T2; §0.3 T7 proof) — the 4b gate.*
- [ ] **T3** Delete browser trading math (C7 + `verify/frontend.md` "Browser math"):
  `lib/indicators.ts` (sole production importer `CandlestickChart.tsx:6` — same commit);
  `lib/tearsheet.ts` **only after** the run payload carries server monthly/annual returns and drawdown
  episodes (importers `RunDetail.tsx:41`, 4 chart components take types only — re-home to generated);
  `LiveDeskView.tsx:170-202` (gates/score/stop/target), `IntradayChartSidecar.tsx:161-185`
  (tick→forming candle), `WatchlistSizerTab.tsx:206-208` (2x-SL size), `lib/positions.ts:127,174-212`,
  `lib/liveIndices.ts:46-52`, `lib/options.ts:640-645,474-483,404-409`, `VolSurfaceWidget.tsx:44-89`,
  `FactorResearchPanel.tsx:55-62`, `RunDetail.tsx:710-719,1029`, `Dashboard.tsx:294,303`,
  `Portfolio.tsx:316,429`, `Compare.tsx:55`. Sizing/gates/fees come from W4B (`fees.py` is the one fee
  function); D11: fix once, in the Python port — do not re-fix Node behaviour here.
  *Test: no named test — gate: 4b lint (T5) + `lib/__tests__/indicators.test.ts`/`tearsheet.test.ts`
  deleted with their files; `RunDetailDrawdowns.test.tsx` rewritten against server values.*
- [ ] **T4** Browser storage holds **presentation preferences only** (theme, layout, language —
  reworded per corrections): keep `qa-theme`, `qa-sidebar`, `i18nextLng`, `vt-chunk-reload-path`;
  drop every cached server result (`vibe-analysis-v1:*` results, `options-chain`, intraday workspace
  copy, `swarm-continuation:*`, `optionsPayoffCache` module cache) and the API key
  (`vibe_trading_api_auth_key`). *Test: no named test — gate: `git grep` over the storage sites in
  `verify/frontend.md` "Browser storage" shows only the four named preference keys.*
- [ ] **T5** Lint rule (reworded): **no arithmetic outside the display-formatting module**, exceptions
  listed in the lint config with a reason each; no hand-declared wire types (generated only). The rule
  must key on generated wire-type numeric fields, not identifier spelling, and allowlist percent
  formatting/sort comparators (`verify/frontend.md` lint consequences).
  *Test: no named test — gate: lint passes; this lint is half of the 4b gate.*
- [ ] **T6** Replay controls: **new build** (no replay UI exists today — corrections; `verify/frontend.md`
  "Replay UI"). Controls send clock commands with a run id to W3D's REST (`POST /runs`, `/runs/{id}/clock`)
  and render through the live reducer. Backtest is one synchronous call with no run id until W4A T5 (202 + run id).
  *Test: no named test — gate: replay of a recorded stream through the controls equals the same stream
  via T2's reducer test.*
- [ ] **T7** Research journey (T25, §0.3/§0.4 extended): build a plan stage by stage
  (screen → backtest → walk-forward → result), all values server-side; takes a `PlanSpec`; results show
  path (`screened`/`backtested`) and fill model. The fast screen itself is wave 6 (W3E, D8) — T7 does
  not wait for it. Run-page tabs whose endpoints are dropped (`/code`, `/pine`, `/factor`, `/attribution`,
  `/positions/sectors` — D1 drop list) are removed, not left as 404s.
  *Test: reducer tests on a recorded stream (§0.3 T7 proof).*
- [ ] **T8 (wave 6, D8)** Chat and workbench edit the same `PlanSpec` draft; cards render from run ids
  over the event stream; nothing in a card is computed in the browser (§0.5). Moved out of 4b by D8.
  *Test: reducer tests on a recorded stream (§0.5 proof). Gate for wave 6, not for 4b.*
- [ ] **T9 (R5)** Halt control: render kill-switch / live-arm state from `GET /safety` (W1E T10:
  `POST /safety/kill-switch`, `POST /safety/live-orders`); trip/reset/arm/disarm send those commands.
  Replaces Node's `global_halted`, which has no Python equivalent today.
  *Test: no named test — gate: component renders recorded `GET /safety` payloads (tripped, armed,
  disarmed) and sends the W1E commands; no local halt state.*
- [ ] **T10 (D1)** Remove pages for the dropped Node surfaces (scheduled runs, custom providers,
  session goals, uploads, alpha catalog, pixel office, swarm, connections/paper accounts) and keep
  pages for what D1 ports (market overview, heatmap, news, expired contracts, research artifacts, CSV
  export). Fix the dead `GET /api/reports/:id` caller (`lib/api.ts:63`, review §B) — repoint or delete
  with D1's ruling. *Test: no named test — gate: every remaining route in the UI has a Python route
  behind the generated client (T1 grep); dropped pages deleted, not hidden.*

## Shims

New client code only; no Python module moves in this wave, so no re-export shims are left by W4E.
`lib/api.ts` and `lib/intradayEdge.ts` keep their exports until their last W4E-internal caller moves
(same-commit, same workstream). If a W4B/W4D route is missing at 4b merge, W4E lists it in the
hand-off — it does not shim a Node endpoint.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §A #2 demo-default half untested; #5 open trade demoted — no test | Fixed by D11: W1C T4 dropped in Node; empty-state/hydration behaviour is rendered once from Python values (T1/T3). Named tests `plan uses one fee model` / `active trade survives hydration` belong to W1C T5/W4B, not W4E |
| §A §7 versioning "two versions served" | Dropped: UI and backend ship together (Part 2, scope table) |
| §A §7 replay stop / day-state / job-status queries | Fixed upstream: queries + stop command are W3D's (R10); T6 renders them |
| §B frontend: three delete files / importers; tearsheet needs server values first | Fixed: T3 sequences tearsheet deletion after the server payload; OPEN 2 names the missing producer |
| §B frontend: most-math files have no tests (`useLiveQuotes`, `IntradayEdge`, `LiveDeskView`, `IntradayChartSidecar`, `CandlestickChart`) | Fixed: T2 recorded-stream tests + T5 lint are the gate; no per-file unit tests are promised (no named test — gate stated per task) |
| §B frontend: `ConfirmDialog.tsx`, `lib/apiAuth.ts` delete-in-text / modify-in-manifest | OPEN 1 (INT): confirm manifest action; brief deletes both when callers are gone, deletes `ConfirmDialog.test.tsx` with it |
| §B node-backend gaps 6–10 (tools, two session stores, run tabs→404, dev proxy/SPA fallback, `{detail}`) | Fixed split: tools/sessions are W4D's; run tabs removed in T7; dev proxy + static mount are W4F T1/T2 (files are W4F's); error shape is W4A T4 → T1 consumes it. Whether agent SSE rides the WS envelope stays OPEN 3 |
| §B node-backend: uncertain proposal state must survive the port | Fixed upstream (W4B T2 journal events incl. uncertain); T1 renders the 202/uncertain state from server values, computes nothing |
| §B routes-node: `GET /api/reports/:id` dead path | Fixed: T10 |
| §C9 stale numbers ("3 math files deleted") | Fixed: manifest now deletes exactly the 3 named files; `intradayEdge.ts` is modify (C7) |
| §D8 wave 4b: no halt control in the UI | Fixed R5: T9 renders `GET /safety` |
| §D2 4a error shape / 202 while Node classifies | Fixed upstream: W3B T10 compat router (3a–4c) + W4A T4 shape; W4E lands after both |
| §F envelope versioning; §F W4E T8 (§0.5 AI tier) | Dropped (versioning). Deferred wave 6 (T8, D8) |
| §F D1 ports "drop all" | Not changed: owner decided D1; T10 follows D1's port/drop split |

**OPEN 1** — Manifest actions for `lib/apiAuth.ts` and `ConfirmDialog.test.tsx` (`modify` vs
`delete`). Needed: INT confirms delete; until then W4E treats both as delete-with-subject and lists
them in the hand-off. **OPEN 2** — Who produces server monthly/annual returns + drawdown episodes on
the run payload (tearsheet T3 prerequisite)? No workstream names it (candidates W3A T8 experiment
store / W4A T5 results routes). Needed: INT assigns before T3's tearsheet deletion. **OPEN 3** — Do
agent events ride the W3D WS envelope or stay SSE (W4D routes)? Needed: W1E/W4A/W4D contract decision;
T1/T2 cannot finish the agent stream until answered.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; the `tradex_domain.__file__` path assert passes
  before the first test run (editable-venv trap).
- [ ] `check_ownership.py W4E <base-commit>` clean; `lint-imports` 0 violations / empty `ignore_imports`.
- [ ] `scripts/ruff_ratchet.py` and `scripts/mypy_ratchet.py` not raised; T5 lint config added with
  reasons per exception.
- [ ] Frontend tests: vitest over owned paths + recorded-stream reducer tests; Python owned tests if
  any (`-m "not live"`). One owner run of `trading/tests` outside the sandbox at the integrator gate.
- [ ] Fresh reviewer reads the diff against this brief before merge.
- [ ] Hand-off lists: any test W4E breaks but does not own (per corrections ownership rule — e.g. page
  tests mocking `@/lib/api`), any shim left, and OPEN 1–3 above. No file outside W4E ownership edited.
