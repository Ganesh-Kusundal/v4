# Pending replan (2026-12-08)

> Evidence stamp: code HEAD 7cd85216 on `feat/intraday-edge-rebuild`, 2026-12-08. Counts from `git log` and `grep -c` at that HEAD, before this docs commit. 2026-12-06 plan: 55 step boxes open, 0 checked (now synced, see (b)). Modernization plan: 3 boxes open, all Inc6 (lines 236 to 238); 56 checked.
>
> **Round closure 2026-12-08 (later same day, HEAD 8f7560d1):** parallel-lane round landed the spec 0006 frontend remainder (30s refresh loop with save guards, journal expectancy tiles/curve, sizer side/fees, SHORT end-to-end fixes), screener AC-6 beta, and spec 0007 P1 slices 1-5 (query via-flag, breadth, momentum, intraday screener family, candles) with bridge parity per slice. Closing battery at 8f7560d1: backend TS 275/275, frontend vitest 1059/1059, full lake Python set 35/35, lint-imports 16/16, ruff/tsc/diff-check clean. All slices independently verified. Remaining P1 blocker: gap_sync end-state decision (owl inventory in lane report): core async job route vs CLI-only vs explicit bridge retention; parity suites still import the bridge in-process and need golden fixtures before `scripts/duckdb_bridge.py` can be deleted.
>
> **Pending-resume update 2026-12-08 (HEAD d8234f89):** P1 closed out. Slice 6 ported ``gap_sync`` to core async job routes (``POST /api/lake/gap-sync`` + status) with exact bridge report parity and switched the BFF core-first behind the fallback flag (`48aaf712`, `fb873165`). All six parity suites were then converted to captured-golden fixtures and the bridge spawn path plus ``scripts/duckdb_bridge.py`` deleted (`d8234f89`); lake golden set 43/43, backend TS 278/278 on the converted suite. Spec 0006 status flipped to Implemented; spec docs committed. Next: P2 quant relocation plan.

## (a) Done and committed

Spec 0006, 8 commits d9dc0660..7cd85216 on 2026-12-08 (`docs/superpowers/plans/2026-12-06-intraday-edge-rebuild.md`):

| Task | Commit |
|---|---|
| 1 Session day from bars | d9dc0660 fix(intraday): derive session day from bars per spec 0006 AC-1 |
| 2 Bar loader and core clients | f001fe5d feat(intraday): timeframe-aware intraday bar loader and core raw-history client (includes workspace clients and tests) |
| 3 Indicators | 683d88b1 feat(intraday): pure session indicators with Python parity fixtures |
| 4 Measured import | 17f72138 feat(intraday): measured 15m-first import with pace, completeness, evidence |
| 5 Screener universe | f2ec3baa feat(intraday): Nifty 500 screener universe with elapsed-window pace |
| 8 Fee-net sizer | 69ad59c5 feat(intraday): costed sizer with per-leg fee parity and side-aware breakeven |
| 10 Journal expectancy and refresh | 96553d04 feat(intraday): journal expectancy and curve, bulk candidate refresh |
| 11 Handbook sync | 7cd85216 docs(intraday): sync handbook with rebuilt data sources and state (CLAUDE.md plus spec 0004 follow-up line; spec 0006 status not touched) |

Tasks 6, 7, 9 landed earlier in ad5ce3f8 (2026-12-07) under equivalent names:

- Task 6: `interfaces/src/tradex_interfaces/routes/restrictions.py`, mounted at `fastapi_app.py:331-333`, `coreRestrictions` client, tri-state `boolean | null` restriction fields in both type copies, `trading/tests/interface/test_intraday_restrictions.py` plus `intradayRestrictions.test.ts`.
- Task 7: `coreWorkspaceGet`/`coreWorkspacePut` in `coreClient.ts`, used by `syncToCore`/`syncIntradayStateFromCore` in `intradayEdge.ts` (blob sync over a local file fallback; not the plan's `loadWorkspace`/`saveWorkspace` shape, and no `intradayWorkspace.test.ts` exists).
- Task 9: `proposeOrder`/`confirmOrder` in `intradayEdge.ts` over `orderProposals.ts`, `coreSubmitBracket`/`coreCancelOrder` in `coreClient.ts`, `intradayOrders.test.ts`.

Modernization plan (`docs/superpowers/plans/2026-12-07-modernization-remediation.md`), synced at e68f7e79 (2026-12-08): Inc 0 to 5 and 7 code landed in b06d8ccb..28476f02 (16 commits). Fresh battery recorded in that plan's status header: backend TS, frontend vitest, selected Python suites, lint-imports 16/16.

## (b) Bookkeeping pending

- This replan plus the 0006 plan checkbox sync (55 step boxes checked, 0 open) land together in one `docs(plan)` commit. The 2026-12-06 plan file was untracked until this commit.
- Spec 0006 `**Status**: Proposed` (index.md line 4) needs user ratification before it flips to done. Spec text already matches landed code, AC-8 tri-state included. Not flipped here.
- `docs/specs/0006-intraday-edge-rebuild/` (index.md, flows.md, rationale.md) and `docs/specs/0007-vibe-trading-full-app-blueprint/` (index.md, flows.md, rationale.md, testing.md) are untracked and await a ratification and commit decision. Not committed wholesale here.
- Modernization plan inconsistency to resolve when next touched: Inc7 boxes at lines 246 to 249 are checked in the file, while its status header (line 5) says the browser golden path and clean-clone compose items remain open. One of the two is stale (see (e)).

## (c) Spec 0007 phases P1 to P6

Source: `docs/specs/0007-vibe-trading-full-app-blueprint/index.md` Build plan and `testing.md` exit gates. P0 rebaseline is largely absorbed by the 2026-12-08 landings in (a). Each phase still needs its own task plan with failing tests first before coding starts.

- **P1 Lake door consolidation (bridge retirement, first). DONE 2026-12-08** (`48aaf712`, `fb873165`, `d8234f89`): core lake routes for query/breadth/momentum/intraday screeners/candles/gap-sync behind the BFF signatures; gap sync is a core async job with exact bridge report parity; parity suites run on captured goldens; bridge script and spawn path deleted. Exit gate met: golden suite 43/43, fallback flag exercised in tests, core-only failure shapes typed.
- **P2 Quant relocation. DONE 2026-12-08** (`9be83e22`, `cdfc2e17`, `dadca63a`, `84a9bec8`, `819eb6b3`, `972931c2`): core ``lake_simulator`` ports the TS lab simulator and seeded portfolio with golden parity, ``POST /api/lake/simulate`` + ``/simulate-portfolio`` + ``/correlation`` behind auth, BFF lab/tool/correlation delegate to core, TS engines deleted in a separate commit, chronology cases ported to Python. Exit gate met: P2 Python suites 20/20, backend TS 276/276.
- **P3 Persistence plane. DONE 2026-12-08** (`docs/superpowers/plans/2026-12-08-spec0007-p3-persistence.md`, commits b8e409e9..Task6): core entity CAS store + routes, BFF cache-over-core for sessions/goals, settings (masked provider keys), research artifacts/lab jobs/scheduled runs, swarm runs with resume, bounded degraded queue, SSE replay. Exit battery: backend TS 296/296, frontend 1059/1059, P3 Python 84/84, lint-imports 16/16 (`docs/architecture-review/2026-12-08-p3-exit-evidence.md`). Browser two-tab/clean-clone/crash-drill evidence runs remain operator-gated.
- **P4 Agent hardening.** Goal: one confirm implementation shared by chat and Intraday Edge proposals, provider settings persisted, upload read confinement tests, usage counters persisted with settings. First task: unify proposal tokens between `orderProposals.ts` and intraday `proposeOrder`/`confirmOrder` (single use, idempotency key minted at propose time). Exit gate: confirm path tests green for chat and intraday proposals (success, refusal, reuse, expiry), upload confinement and SQL guardrail cases green. Depends on P3 (settings and counters) and P1 (SQL guardrail door).
- **P5 Streaming relay.** Goal: `/ws/ticks` with ref counting to gateway `/v1/stream`, `useLiveQuotes` hook, Dashboard and Options Lab migrated, Intraday Edge refresh loop remains as fallback. First task: refcount relay implementation with fallback polling test. Exit gate: relay refcount tests green, fallback polling test green with relay down. Depends on P4 and the landed Inc5 auth on the relay path.
- **P6 Frontend and surface cleanup.** Goal: domain split of `api.ts` behind the facade, shared type migration for intraday, options, and run shapes, AlphaZoo stats removed or computed, dead connector profiles removed, version single sourced, Pixel Office stays gated. First task: facade tests plus honest surface assertions per touched page. Exit gate: facade tests green, honest surface assertions green, full battery green (backend, frontend, lint, targeted Python), live smoke checklist signed per touched page. Depends on P1 to P5.

Sequencing from the blueprint: P1 lake door, P2 quant, P3 persistence, then P4 agent confirm, P5 streaming, P6 frontend cleanup. Bridge retirement is P1 by design, because lake tools and the screener already depend on the bridge today.

## (d) Modernization Inc6 blocked on operator workload

Inc6 (profile-led optimisation, lines 232 to 240) stays open by design: no measured baseline exists yet, and the plan forbids code changes until the measurement contract is met per candidate. First step is operator supplied data, not code: record the operator workload (universe, timeframes, strategies, subscriptions, UI clients, bursts, hardware), then baseline with authorized recorded feeds and fingerprinted real partitions, correctness counters beside latency at every stage. Only then pick candidates in evidence order (Parquet reader session-mask `.dt.time` extraction plus repeated sort, scanner batch-indicator reuse, gateway fan-out backlog). Exit gate: same immutable workload before and after, output parity, repeated runs, no tail or memory regression. Unblocks when: the operator records the workload.

## (e) Inc7 remainder needs stack boot approval

Inc7 code landed in the recount commits (b06d8ccb..28476f02): crash and restart recovery, WS ticket auth and locale grouping fixes, release recounts. Still open per the modernization plan status header: browser golden paths and deployment from a clean clone via compose. Both need a running stack, and Inc7 requires explicit approval recorded before any live or broker exercise (plan line 249). Next step: obtain stack boot approval, then run the browser golden paths (propose -> confirm -> observed order, uncertain-submission recovery, cancel, stale-feed indicator, subscription acknowledgement, history gaps, honest research unavailable states) and a clean-clone compose boot. Reconcile the checked Inc7 boxes against the status header when this runs (see (b)).

## (f) Small follow-ups

- Ratify spec 0006 Status (Proposed to done) and commit `docs/specs/0006` and `docs/specs/0007`, or record a decision to keep them untracked. Other untracked specs and plans in the tree (0005, older superpowers plans) take the same decision; no action in this lane.
- Task 11 Step 3 live smoke outputs are not recorded in the repo (7cd85216 carries handbook changes only). Rerun the smoke or record where the outputs live.
- Task 7 shape gap: the plan named `loadWorkspace`/`saveWorkspace` and `intradayWorkspace.test.ts`; landed `syncToCore`/`syncIntradayStateFromCore` has no dedicated workspace suite. Decide: add tests or amend the plan note.
- Bridge script removal after the P1 fallback window (`scripts/duckdb_bridge.py` plus the spawn path in `duckdbService.ts`).
- Corporate action store backfill seeding: the production store starts empty (Task 6 note), so the Gate 3 corporate-action leg stays unverified until seeded.
- P1 latency note (recorded at the P1 exit gate) is the first input to the Inc6 baseline if timing allows.
