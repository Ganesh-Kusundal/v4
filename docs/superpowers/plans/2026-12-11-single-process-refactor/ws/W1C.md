# W1C — Desk safety in Node (wave 1, interim)

> Consolidated brief. Sources: master plan §5 W1C block, §0.3, §4; `corrections.md`
> Part 1 (C8, C9, C11) and Part 2 (R6/D7, R9, R10, D11); `review.md` §A–§D;
> `verify/node-backend.md`. Where sources conflict, Part 2 wins (noted as one line
> where it bites). This code is deleted in W4F; fixes land now because live orders
> pass through it until then (master §5 W1C).

## Wave / gate / merge order / live trading (R6)

- **Wave:** 1 (parallel with W1A, W1B, W1D, W1E). Depends on W0 fixtures existing;
  `sizing.json`/`gates.json`/`fees.json` are **re-captured after this workstream**
  by INT at the end of wave 1 (C11) — W1C does not capture them.
- **Gate to leave wave 1 (master §4, as rewritten by R9):** each §1 correctness
  item W1C owns has a named test that failed before and passes now; golden hashes
  unchanged except listed reasons. Issue 6 (circuit mapping) is **CONFIRMED**
  (W0V verdict, leads.md §9): the wave-1 gate **counts** it as a known defect
  whose fix lands in W4B (D11 drops the Node fix). Remedy is narrowed there:
  W4B must define the circuit-prone predicate against known symbols
  (`circuitBandPct` is always null in-tree) — not merely flip the boolean.
- **Merge order in wave 1:** W1D → W1A → W1B → W1E → **W1C last** (master §4).
  W1C merges last so INT's end-of-wave-1 fixture re-capture (C11) sees post-fix
  sizing/gates/fees values.
- **Live trading (D7/R6 table):**

  | After | Live orders through the Node desk |
  |---|---|
  | L0, waves 0–2b | Yes, after wave 1's gate |
  | 3a, 3b | **No — paper only** |
  | 3c gate passed → 4b | **No — paper only** |
  | 4c gate passed | Desk is Python now (W4B): yes |

  Between 3a and 4c the Node desk still needs quotes/bars/depth from the core
  compatibility router (W3B T10, INT-owned setting); W1C owns nothing there.

## Files

Manifest authority: `file-manifest.csv`, counted with ownership split on
`owners_in_order`. **112 rows. Final action: 110 delete (in W4F) · 2 modify (here).**

| Group | Count |
|---|---|
| `vibe-trading/backend/__tests__/` | 71 |
| `vibe-trading/backend/services/` | 29 |
| `vibe-trading/backend/routes/` | 8 |
| `vibe-trading/backend/app.ts`, `backend/utils/` | 1 + 1 |
| `vibe-trading/frontend/lib/api.ts` | 1 (modify, this wave) |
| `vibe-trading/frontend/pages/IntradayEdge.tsx` | 1 (modify, this wave) |

- **Waves per row:** `1 4c` ×110 (this wave first owner, W4F last, final
  `delete`); `1 4b` ×2 (this wave, then W4E; final `modify`).
- **Co-owners:** W4F ×110 (deletes the backend tree in 4c); W4E ×2 (owns the two
  frontend files after this wave).
- **Touch in wave 1 only:** the two frontend `modify` files (C8, C9) and the
  backend service/route/test files its interim fixes need. The other ~108 backend
  rows are read/left alone until W4F deletes them; listing them here would be a
  full path dump, so they are grouped above. The 71 `__tests__` files are the
  only executable spec of desk behaviour (`verify/node-backend.md` Exceptions);
  W1C edits only the tests its fixes break, and says so in hand-off.

## Consumes / Produces

**Consumes**

- W0 fixtures as they stand at wave-1 start (`fees.json`, `sizing.json`,
  `gates.json` inputs) — knowing they will be re-captured after W1C (C11).
- Core gateway `/v1/*` quotes, bars, depth (unchanged in wave 1; the gateway
  still runs). W1C T1's confirm-time price recheck depends on this feed being live.
- W0V verdicts on the leads it touches (issue 6 circuit mapping — see Dropped).

**Produces**

- Interim-safe Node desk behaviours T1–T3, T5 (narrowed) below, in
  `vibe-trading/backend/**` plus the two frontend files.
- Post-fix `calculatePositionPlan` output (one fee model) that INT re-captures
  into `sizing.json` at end of wave 1 (C11).
- Nothing that survives W4F: no new Python API, no new wire type. The Python
  desk (W4B, wave 4a) re-implements the dropped fixes (T4, T6) once.

## Tasks

Master §5 W1C T1–T6, narrowed by **D11 (accepted)**: keep only T1–T3, C8, C9 and
T5's two tests; drop the T4 and T6 Node fixes (done once in the W4B Python port).
Part 2 (D11/R10) wins over master §5 T4/T5/T6 wording.

- [ ] **T1 — Confirm rechecks gates and price; reject on drift** (master T1;
  Review Focus 4; issue 3). Test: `confirm rechecks gates and price`.
- [ ] **T2 — `PUT /api/intraday/state` accepts intents only; computed fields
  ignored** (master T2; issue 2, client-set half). Test: `client cannot set restrictions or plan`.
- [ ] **C8 (in T2) — Server workspace copy wins on load.** `pages/IntradayEdge.tsx:86-96`
  PUTs the browser's copy over the server's before any server read; remove that
  overwrite (corrections C8, live today). No named test — gate: hydration path
  performs no PUT before the server read, and the wave-1 existing backend suite
  (`npm run test:backend`) is green.
- [ ] **T3 — One confirm path; the second route calls it** (master T3; issue 4).
  Test: `orders confirm route marks the candidate active`.
- [ ] **C9 (in T3) — Fix the dead confirm path.** `frontend/lib/api.ts:972` posts
  to `/orders/confirm`; the Node route is `/api/orders/confirm` (corrections C9;
  verified in review §E). No named test — gate: no `/orders/confirm` literal
  remains in `api.ts`, and T3's test is green.
- [ ] **T5 (narrowed by D11 to its two tests) — One fee model in
  `calculatePositionPlan` (`priceRoundTrip`)** (issue 1; `intradayEdge.ts:378,388`
  vs `:396` call both models today). Test: `plan uses one fee model`.
- [ ] **T5 (narrowed) — Missing volatility and regime are `null`, not defaults**
  (issue 12). Test: `missing volatility and regime are null`.
  - Not carried: master's third T5 clause ("invalid symbol or strategy returns
    400", issue 11 Node half) has no named test in any source and is not among
    D11's retained items; it is deferred to the W4B port. If the integrator
    expects it in wave 1, that is an OPEN item (see Review disposition).

### Dropped in Node (D11 accepted — done once in W4B, wave 4a)

- [ ] ~~T4 Empty default state, not the demo scenario; an active trade is never
  demoted on hydration~~ (issues 2 demo half, 5). Dropped by D11. The named test
  `active trade survives hydration` (R10) becomes a **W4B** acceptance test, not
  a wave-1 Node test.
- [ ] ~~T6 Circuit-prone mapping fix~~ (issue 6). Dropped by D11. R9: W0V
  confirms/refutes the defect first; if not a defect the wave-1 gate does not
  count it. Any real fix lands in W4B.

## Shims

None created, none owed. W1C moves/renames no module. The two frontend edits
(C8 in `IntradayEdge.tsx`, C9 in `api.ts`) are in-place fixes in files W1C
already co-owns (wave 1, then W4E); no re-export at an old path is needed and
no importer outside W1C/W4E ownership is affected.

## Review disposition

Every `review.md` §A/§B/§C/§D item touching W1C. `Fixed R#` = resolved in
corrections Part 2; `Dropped D#` = owner decision D11/D7; `Deferred` = named
later owner; `OPEN` = resolution still needed.

| Review item | Disposition |
|---|---|
| §A issue 1 (two fee models, no named test) | Fixed R10 — W1C T5 narrowed, test `plan uses one fee model` |
| §A issue 2 (client sets gates; demo default, T4 untested) | Split: T2 client half Fixed (kept, D11); demo-default half **Dropped D11** → W4B |
| §A issue 3 (no recheck at confirm) | Kept — W1C T1, test exists (ok in review) |
| §A issue 4 (second confirm route; C9 file not W1C's) | Fixed R2–R4/C9 — W1C co-owns `api.ts` (manifest confirms); T3 + C9 above |
| §A issue 5 (open trade demoted, no test) | **Dropped D11** → W4B with test `active trade survives hydration` (R10 names it there) |
| §A issue 6 (circuit mapping, unnamed test, gate unmeetable) | **CONFIRMED defect (W0V leads §9); counted in wave-1 gate per R9; Node fix dropped by D11, fix in W4B** |
| §A issue 11 Node half (invalid input replaced, no test) | **Deferred** to W4B (not in D11's retained set); see Tasks note — OPEN if INT expects it in wave 1 |
| §A issue 12 (defaults shown as data, no test) | Fixed R10 — test `missing volatility and regime are null` |
| §B node-backend: fixture timing (W0 capture then W1C T5 changes output) | Fixed C11/R9 — re-capture at end of wave 1 by INT, after W1C merges last |
| §B node-backend: 71 backend tests are the only executable spec; no Python counterparts named | Deferred — Python counterparts are W4B's job (wave 4a gate); W1C keeps the Node tests green, ports nothing |
| §B node-backend: uncertain proposal state must survive the port | Deferred — W4B T2 (journal proposals); not a wave-1 Node change |
| §B node-backend gaps 6–10 (tool parity, sessions, run tabs 404, dev proxy/SPA, `{detail}`) | Not W1C — W4D/W4E/W4A in wave 4; no action here |
| §B routes-node: second dead path `GET /api/reports/:id` (`api.ts:63`) | **OPEN** — only C9's path was assigned (W1C T3); INT/W4E must assign or drop the reports path; W1C does not fix it silently |
| §B frontend "three delete files" (`tearsheet.ts` etc.), `ConfirmDialog`/`apiAuth` manifest mismatches | Not W1C — W4E owns frontend; untouched here except the two co-owned files |
| §C3 (C8/C9 assigned to files W1C did not own; checker rejects) | Fixed R2–R4 — manifest now lists W1C before W4E on both files |
| §C6 (wave-1 gate unmeetable on issue 6) | Fixed R9 — confirmed defect counts in gate, carried to W4B (INT ruling 2026-12-11 correcting earlier brief wording) |
| §C10 (§5 "Files" lines vs manifest) | Fixed by manifest authority — counts above are from `file-manifest.csv` |
| §D2 (waves 3a–4c: live desk loses gateway data source; nobody owns backend 1→4c) | Fixed R6/D7 — Node desk paper-only 3a–4c; W3B T10 core compatibility router serves `/v1/*`; base URL repoint is INT |
| §D8 (no halt control in UI after `global_halted` goes) | Deferred — W4E renders halt control from W1E `GET /safety` (R5); Node `global_halted` stays until W4F |

## Handoff checklist (master §2)

- [ ] Own-environment check passes (`uv sync --frozen` in worktree; import-path
  assert) — required by §2 isolation rule before any test run.
- [ ] `check_ownership.py W1C <base-commit>` clean (only `vibe-trading/backend/**`
  plus the two co-owned frontend files changed).
- [ ] `lint-imports` untouched (no Python contract change); ruff/mypy ratchets
  not risen (no Python files changed).
- [ ] Backend suite green: `cd vibe-trading && npm run test:backend`; each kept
  task's named test fails-before/passes-after is recorded in the hand-off.
- [ ] Tests W1C could not edit (owned elsewhere in wave 1) that its changes
  break are listed with file + reason for the integrator (corrections
  "no overlap" rule).
- [ ] Hand-off note to INT: "ready for end-of-wave-1 fixture re-capture (C11)"
  — only after W1C is merged last.
- [ ] Fresh reviewer pass against this brief's Interfaces (Tasks) before merge.
- [ ] Stop conditions honoured: no golden hash changed without a listed reason;
  no file outside ownership edited; dropped T4/T6 not half-implemented.
