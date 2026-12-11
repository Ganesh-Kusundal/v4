# Parallel Execution Plan for the 0009 Replan

> **SUPERSEDED 2026-12-11** by `2026-12-11-single-process-refactor.md` (owner decision). Do not execute from this file.

**Date:** 2026-12-11 · **Status:** READY TO LAUNCH on operator go-ahead · **Source:** [0009 replan](../../specs/0009-tradex-replan-after-full-review.md), sections 3 and 6.

This plan says which items run at the same time, which agent owns which files, and how a result gets from "agent says done" to "integrated". It executes nothing by itself.

## 1. Why the split is by package, not by task

Three facts about this repository decide the shape:

1. **Worktrees do not isolate anything here.** The shared `.venv` is an editable install pointing at the main checkout, so a test run from a worktree imports the main tree's source. Agents therefore edit **in place**, in the one checkout.
2. **In-place parallel work is only safe if no two agents touch the same file or run the same test files.** A half-edited `engine.py` makes another agent's test run fail for reasons that are not its own. So each stream owns one package's files and adds its own **new** test files.
3. **A concurrent writer has uncommitted changes in the tree.** Four files this plan needs are already modified: `runtime/.../feed_monitor.py`, `market_feed.py`, `startup.py` and `brokers/.../ws_reconnect.py`. Agents edit on top and never revert.

## 2. Preconditions (yours to confirm before launch)

| # | Needed | Why |
|---|---|---|
| P1 | Production code changes for Phase 0 are authorized | 0008's global constraints forbid them under the planning authorization |
| P2 | The other writer is paused on the files in section 4, or you accept edits on top of theirs | Two writers in one file is the one conflict this plan cannot detect |
| P3 | Live strategy orders stay off until Wave 1 is integrated | Four of the defects affect live order flow |
| P4 | Usage budget | The review used about 1.8M subagent tokens for 9 agents and hit the weekly limit once. Wave 1 is 18 agent runs; expect 2–3M |

Before any agent starts, the orchestrator saves `git diff` of the section 4 files to the session scratch directory, so the pre-wave state of the other writer's work can be recovered without `git stash` or `reset`.

## 3. Waves

```mermaid
flowchart LR
  subgraph W1[Wave 1 - all parallel]
    S1[S1 runtime R02 R01]
    S2[S2 strategy R03 R04 R08]
    S3[S3 execution R06 R05 R11]
    S4[S4 replay R09]
    S5[S5 BFF R07]
    S6[S6 lake scripts R10]
    S7[S7 brokers R12]
    S8[S8 verify 14 leads, read-only]
  end
  W1 --> INT1[Integration 1: serial suites and your out-of-sandbox run]
  INT1 --> W2
  subgraph W2[Wave 2 - all parallel]
    T1[brokers R13]
    T2[scripts R15]
    T3[market_data and scanner R16]
    T4[cleanup R17]
    T5[gateway G1, only leads S8 confirmed]
    T6[runtime leads S8 confirmed]
  end
  W2 --> INT2[Integration 2 and A8 review G2]
  INT2 --> W3
  subgraph W3[Wave 3 - one stream per package]
    U1[replay T11 then T12 then T14 then T15]
    U2[execution T16 rest then T17 then T18]
    U3[strategy T08 core then T09 then T10]
    U4[gateway T37 then T36 rest then T38]
  end
```

Items inside one stream run in the order shown, by the same agent. Streams in one wave never share a file.

**Held back, not scheduled:** R14 and T05/T13 (need external evidence), R19 (needs the pytest-config approval in ledger section 13), R20 (needs an A0 contract note), the reconnect cadence change (needs a decision), and returning HTTP 422 for rejected receipts (changes the wire contract; see S5).

## 4. Wave 1 streams

Every stream follows the same cycle, which is 0008's task cycle done in place:

1. Write the regression in a **new** test file. Run it. It must **fail** for the stated reason. If it cannot be made to fail, stop and report BLOCKED; do not "fix" anything.
2. Make the smallest change inside the owned files.
3. Re-run the new test and the listed neighbour tests.
4. Report: files changed, test commands with exit codes, what was not done.

Then an independent reviewer agent, which did not write the change, reads the diff, tries to break it, and re-runs the tests.

| Stream | Items, in order | Owned files (nothing else may be edited) | New test file | Run from |
|---|---|---|---|---|
| **S1 runtime** | R02, then R01 | `runtime/src/tradex_runtime/market_feed.py` (`FeedRegistry` only), `feed_monitor.py`, `startup.py` (order-stream reconnect hook only) | `trading/tests/runtime/test_feed_registry_boot_tape.py`, `test_order_stream_degraded_recovers.py` | `trading/` with `PYTHONPATH=..` |
| **S2 strategy** | R03, R04, then R08 | `strategy/src/tradex_strategy/core/engine.py`, `core/sizing.py` | `strategy/tests/test_stop_purges_deferred.py`, `test_candle_ingested_once.py`, `test_exit_sizing_clamped.py` | `strategy/` |
| **S3 execution** | R06, R05, then R11 | `execution/src/tradex_execution/sqlite_event_store.py`, `risk.py`, `engine.py` | `execution/tests/test_event_allowlist_closure.py`, `test_account_caps_and_budget.py`, `test_cash_refused_fill_terminal.py` | `execution/` |
| **S4 replay** | R09 | `replay/src/tradex_replay/backtest.py` (metric naming and docs only) | `replay/tests/test_metrics_gross_labelled.py` | `replay/` |
| **S5 BFF** | R07 | `vibe-trading/backend/services/coreClient.ts` | one new file under `vibe-trading/backend/__tests__/` | `vibe-trading/` |
| **S6 lake scripts** | R10 | `trading/scripts/sync_universe.py`, `trading/scripts/seed_e2e_datalake.py`, `market_data/src/tradex_market_data/universe_sync.py` | `trading/tests/datalake/test_destructive_tools_refuse.py` | `trading/` with `PYTHONPATH=..` |
| **S7 brokers** | R12 (flap guard only) | `brokers/src/tradex_brokers/common/ws_reconnect.py` | `brokers/tests/common/test_ws_reconnect_flap_guard.py` | `brokers/` |
| **S8 verify** | 14 unverified leads from 0009 §3.3, plus the second-review claims listed below | none (read-only) | none | — |

Test command, from the stream's directory: `../.venv/bin/python -m pytest <files> -q -p no:cacheprovider --rootdir .`

### What each item must achieve

| Item | The regression proves | Smallest acceptable change | Out of scope |
|---|---|---|---|
| R02 | A client subscribing then unsubscribing a boot-tape symbol leaves it on the feed and the supervisor READY | Seed `FeedRegistry` with a permanent reference for every instrument already on the feed; never unsubscribe what the registry did not add | Per-subscriber tick filtering |
| R01 | Order stream that degrades and then shows a frame or a readiness proof returns to READY; a quiet healthy account does not degrade | Watchdog remembers it caused the degrade and restores it; monitor poll records readiness from the broker's existing REST health check; `reset()` wired to the existing reconnect hook | A new broker heartbeat endpoint; changing the quote-staleness rules |
| R03 | After stop, pause or unregister, that strategy's deferred orders are never submitted | One purge helper called from the three sites; flush skips gated strategies | Draining semantics (T10) |
| R04 | Two strategies on one symbol: bar count equals bars published | Ingest in the first-sight branch, once per candle | — |
| R08 | An exit signal is never sized above the held quantity and never flips the position | Clamp a reducing order to the held quantity, using the position source the engine already has | Per-binding owned lots (T09). If this needs `startup.py`, report BLOCKED: S1 owns it |
| R06 | Every `DomainEvent` subclass in `events.py` appends and replays equal | Add the seven events and the value types they carry to the allowlist | Deriving bus lanes from event definitions |
| R05 | An order inside its strategy budget but over an account cap is refused, and the reverse | Check account caps against the whole book, then the budget; deny if either fails | Durable account baseline (rest of T16) |
| R11 | A sync fill refused for cash ends REJECTED with a durable event; the cash gate counts pending buys and a quoted fee | As stated | Admission coordinator (T17) |
| R09 | Metrics that are gross of fees are named or documented as gross wherever `backtest.py` emits them | Additive only: no field removed or renamed. List every consumer that still reads them as net | Net metrics (T14, T15) |
| R07 | A 2xx core response whose status is REJECTED is recorded as a refusal, in both submit paths | BFF reads the receipt status | Core returning 422. That is the better fix but changes the wire contract; decide separately |
| R10 | `sync_universe --dry-run` changes nothing on disk; `seed_e2e_datalake` refuses the real lake | Split diff from archive; require an explicit root and refuse the default lake | Rewriting the scripts onto one ingest policy (R15) |
| R12 | A socket that opens and dies inside the grace window keeps backing off | Compare socket lifetime, death minus open, against grace | Changing base delay or cap |
| S8 | Each lead is confirmed, refuted or narrowed, with file and line | — | Fixing anything |

### Second-review claims added to S8

Source: `docs/audit/2026-12-10-principal-trading-review.md`. A spot check on 2026-12-11 found two of its statements wrong (it says production never calls `mark_filled`, but `runtime/.../bar_aggregator.py:637` does; it counts 397 Python tests where there are 651 test files), so every claim below is a lead until S8 confirms it with file and line.

| # | Claim to confirm, refute or narrow | Where it points |
|---|---|---|
| A1 | A real fill does not freeze its bar: does any live or paper fill path reach `mark_filled`? | `runtime/.../bar_aggregator.py`, composition in `startup.py` |
| A2 | Sizer equity differs between backtest and live for the same inputs | `docs/DIVERGENCE.md`, `strategy/core/sizing.py`, `replay/.../backtest.py` |
| A3 | Backtest allows negative cash; backtest keeps unfilled orders forever | `docs/DIVERGENCE.md`, `replay/.../backtest.py` |
| A4 | Fill timestamps fall back to wall-clock `now()` | `fill_model.py:104` |
| A5 | The float fee calculator can disagree with the exact-paise one and with core `fees.py` | `vibe-trading/backend/services/intradayAnalytics.ts:376`, `intradayFees.ts` |
| A6 | Browser indicators can show a different value from the backend registry | `vibe-trading/frontend/lib/indicators.ts`, `components/charts/CandlestickChart.tsx` |
| A7 | `RiskManager.check_order` is called only by tests and reads state outside the lock | `execution/.../risk.py:1238` |
| A8 | `StrategyContext.positions` / `balance` have no reader; diagrams still draw `PlaceOrderCommand` as the live order path | `strategy.py:62-66`, `docs/diagrams/*.json` |
| A9 | The remaining `DIVERGENCE.md` rows: which are still true, and which file owns each | `docs/DIVERGENCE.md` |

S8 now runs as four read-only agents: runtime leads, gateway leads, API leads, and this table.

### Rules every agent is given

* Edit only the owned files and the named new test files. Anything else needed means stop and report BLOCKED with the reason.
* No commits, stashes, resets, checkouts or worktrees. Never revert a line you did not write.
* Do not edit an existing test's assertions. If an existing test pins the defect, name it in the report.
* Do not read `.env*` files or broker auth internals. Nothing that needs the network.
* No invented market data in tests beyond what the package's existing fixtures already construct.
* A doc claim is not evidence; re-derive from the code.

## 5. Integration after each wave

Agents finishing is not integration. This part is serial.

| Step | Who | What |
|---|---|---|
| 1 | Orchestrator | Check each stream's diff touches only its owned files; collect BLOCKED reports |
| 2 | Orchestrator | Run package suites one at a time: `brokers`, `execution`, `strategy`, `replay`, `gateway`, and the BFF tests |
| 3 | **You** | Run `.venv/bin/python -m pytest trading/tests -q` outside the sandbox. Session-boot tests cannot run inside it (`.env.local` is blocked), and they are the ones that exercise S1, S2 and S3 together |
| 4 | Orchestrator | Report per item: integrated, rejected by review, or blocked. Update 0009 §2 |
| 5 | You | Decide on committing. Nothing is committed by agents or by the orchestrator without that |

A stream whose reviewer rejects it does not block the others; its files stay as the agent left them and the rejection is reported with the reviewer's reason.

## 6. Wave 2 and Wave 3 in brief

**Wave 2** starts only after Integration 1 is clean, because R13 builds on R12 and G1 depends on what S8 confirms.

| Stream | Items | Owned area |
|---|---|---|
| brokers | R13: fold receive loop, close, disconnect handling and authorize into the mixin; rollback on order and portfolio subscribe; `subscribe_depth` raises | `brokers/.../common/ws_reconnect.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py`, adapters |
| scripts | R15: every lake writer through one ingest policy | `trading/scripts/backfill_parquet.py`, `reconcile_bars.py`, `seed_e2e_datalake.py` |
| market_data + scanner | R16: served scanner reads through the causal door | `market_data/.../market_provider.py`, `window_loader.py`, `strategy/core/scanner.py` (already modified by the other writer: confirm first) |
| cleanup | R17: delete `analytics/screening.py` and its test | `analytics/` |
| gateway | G1, limited to leads S8 confirmed | `gateway/src/tradex_gateway/live.py`, `connector_workers.py` |
| runtime | Recovery and staleness leads S8 confirmed; A1 if confirmed | `runtime/.../feed_recovery.py`, `market_feed.py`, `bar_aggregator.py` |
| BFF fees | A5 if confirmed: one fee calculator in the BFF, product-aware | `vibe-trading/backend/services/intradayAnalytics.ts`, `intradayFees.ts`, `intradayEdge.ts` |
| frontend | A6 if confirmed: chart reads indicators from the backend; delete `lib/indicators.ts` once nothing imports it | `vibe-trading/frontend/lib/indicators.ts`, `components/charts/` |
| dead code | A7 and A8 if confirmed | `execution/.../risk.py` (after S3 is integrated), `strategy.py`, `docs/diagrams/` |

**Divergence rows (A2–A4, A9)** are not Wave 2 fixes. Each confirmed row is attached to the Wave 3 stream that owns its file (sizing to strategy, cash and order lifetime to replay), so one writer changes that code once.

**Decision gate before Wave 3.** The second review proposes one `TradingLoop` with mode as adapters, a `TradingDay` aggregate, and splitting `startup.py`, `engine.py` and `backtest.py`. Those are the files Wave 3 gives to single writers, and 0008 forbids a new execution engine. Decide to adopt, adapt or decline that redesign before Wave 3 starts; do not run both.

**Wave 3** is the 0008 cards, one long-running stream per package so each file has a single writer: replay (T11 → T12 → T14 → T15), execution (T16 remainder → T17 → T18), strategy (T08 core → T09 → T10), gateway (T37 → T36 remainder → T38). These are multi-day items; each needs its own card-level plan before launch and should not be started from this document alone.

## 7. What can go wrong

| Risk | Mitigation |
|---|---|
| Two streams turn out to need the same file | Rule: stop and report BLOCKED. The orchestrator re-sequences; it does not let both proceed |
| An agent's test passes only because another stream's half-edit was in the tree | Reviewer re-runs after its stream finishes; Integration step 2 re-runs everything serially |
| The other writer changes an owned file mid-wave | The pre-wave diff snapshot shows what was theirs; step 1 flags any unexpected hunk |
| Usage limit mid-wave | The workflow resumes from completed agents; unfinished streams restart, finished ones are not redone |
| A fix is right in isolation and wrong live | Step 3 is the only run that boots a session. Do not skip it |
