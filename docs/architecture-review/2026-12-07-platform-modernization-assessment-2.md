# TradeX v4 — second review against the 2026-12-07 modernization assessment

Date: 2026-12-07
Baseline: `feat/intraday-edge-rebuild`, `a059be8fb9639db750dce5bc28ac39f938f087dd`, plus the uncommitted working tree (14 modified tracked files, 27 untracked entries).
Reference: [2026-12-07-platform-modernization-assessment.md](2026-12-07-platform-modernization-assessment.md) (Report 1, 642 lines).
Method: five parallel read-only review lanes (execution/OMS/risk, feed/gateway/stream, scanner/research, frontend/reproducibility, topology/perf/verification), each re-auditing Report 1 claims against current source with file:line evidence and offline probes. Coordinator spot-checked the load-bearing claims independently (race suite rerun, F6/F7/F10 lines). No application code was edited by this review. No service was started, no broker contacted, no order sent.

**Verdict unchanged:** keep the modular Python core, broker ports, durable SQLite execution path and separate data gateway. Fix order-state correctness, research integrity and release reproducibility before optimising or replacing infrastructure. Report 1's ranked findings hold up under re-audit: of the 16 findings, 3 remain repaired (5, 15, 16, all scoped), 1 is partially repaired (3), and 12 are confirmed still open with current evidence. The tree has moved since Report 1 was written, and Report 1's delivery status (seven-file scope, 4,898 verified, race as next slice) is now stale and must not be trusted as a description of the current tree.

## 1. Finding-by-finding verdicts

| # | Finding | Report 2 verdict | Current evidence |
|---|---|---|---|
| 1 | Lost order response can lead to a second economic order | CONFIRMED-OPEN | Core is sound for a stable key (`interfaces/.../routes/orders.py:115,208,252,335`, `engine.py:666-693`). Vibe still mints a fresh key per proposal (`vibe-trading/backend/services/orderProposals.ts:42` `randomUUID`), deletes the proposal before awaiting submission (`orderProposals.ts:64-68`, `intradayEdge.ts:1795-1802`), maps timeout/transport failure to one generic 502 with no `uncertain` variant (`coreClient.ts:255-256,290-291`), and marks the candidate active only on receipt (`intradayEdge.ts:1811-1814`). Tests cover token reuse and explicit 422 only, no lost-response case. |
| 2 | Outstanding orders do not reserve the exposure budget | CONFIRMED-OPEN | `risk.py` untouched by the dirty diff: filled-positions-only arithmetic (`risk.py:217-261,574-588`), startup binds only `engine.cache.all_positions` (`startup.py:1225`). No reservation logic exists. Report 1's offline reproduction stands. |
| 3 | Cancel/modify can overwrite a fill received during the venue call | PARTIALLY-REPAIRED | Fix landed uncommitted: per-order locks (`trading_cache.py:51-64`), deferred append/publish (`engine.py:395-446`), cancel latest-re-read + terminal-wins (`engine.py:1784-1838`), modify + below-filled halt (`engine.py:1930-2011`), late-fill booking (`order_manager.py:55-62`, `recovery.py:93-95`). 18 of 20 race tests pass; both `test_venue_io_is_not_blocked_by_a_pending_fill_commit[*cancel]` variants fail deterministically (see section 2). Replay convergence is proven for the passing subset. |
| 4 | Fresh trade resolver can consume its delta allowance with an old fill | CONFIRMED-OPEN | `live_fill_bridge.py` untouched: `_given` starts empty per construction (`:191`), quantity allowance applied in trade-book row order with no durable-identity exclusion before it (`:236-265`), fresh resolver constructed at startup (`startup.py:1358`). |
| 5 | Position-quantity drift below startup halt threshold | REPAIRED (scoped) | Every nonzero quantity difference is HIGH with reason `quantity mismatch` (`reconciliation.py:109-119`); startup refuses even when the kill switch was already on (`startup.py:1964-1967`). Residual partial/unavailable-snapshot policy remains open as new finding X3 below. |
| 6 | Late recovery success can restore readiness after disconnection | CONFIRMED-OPEN | `feed_supervisor.py:76-90` sets READY unconditionally on success, `:92-96` HALTED on failure, `:104-107` disconnect does not bump or invalidate the generation (increment only on connect, `:69`). `feed_recovery.py:320` reads the generation only after fetch (`:257-266`) and history seeding (`:291-319`); success applied at `:321-324`. `market_feed.py:437-450` stop degrades via disconnect only. Probes P1/P2 (section 3) reproduce both stale-success READY and stale-failure HALTED of a new generation. |
| 7 | WebSocket writer silently discards one simultaneously available frame | CONFIRMED-OPEN | `gateway/.../routes/stream.py:54-67` waits with `FIRST_COMPLETED` and sends only `next(iter(done)).result()` (`:66`); the other completed read is dequeued and lost with no counter. Pending gets are cancelled but never awaited (`:61-62`). Queues are 4096 data / 256 control (`:43-44`). Probe P3 reproduces 2 ready frames, 1 sent, queues empty. |
| 8 | Streaming scanner history can use the wrong timeframe and lose warmup | CONFIRMED-OPEN | Buffer keyed by instrument only (`scanner.py:204,270`); any nonempty buffer is relabelled with the requested timeframe (`scanner.py:489-507`); `HistoricalSeries` does not validate candle timeframe (`market.py:175-182`); startup feeds all Candle events into the scanner (`startup.py:1097`). Probe: one M1 candle makes a D1 scan match with 0 provider calls. Existing tests cover only the snapshot path. |
| 9 | Repeated indicator names overwrite distinct parameterizations | CONFIRMED-OPEN | Values keyed by `cond.name` only (`scanner.py:572`), every same-name condition reads the last computed value (`:573`), output name-keyed (`:583`); no duplicate-name rejection in validation (`spec_validator.py:92-151`). Probe: SMA(20)=149.5 and SMA(50)=134.5 collapse to `{'sma': 134.5}`. |
| 10 | DuckDB and domain aggregation disagree on intraday bar boundaries | CONFIRMED-OPEN | Domain anchors intraday buckets at 09:15 IST (`timeframe.py:150-182`); DuckDB uses unanchored `time_bucket(INTERVAL ..., ts)` (`resample.py:46`), also in `rs_score.py:52` and `scripts/duckdb_bridge.py:751`. Probe with real DuckDB: 2026-11-06 09:20 maps to 09:15 domain vs 09:00 DuckDB for M30 and H1; M1/M5/M15 and daily coincide. An anchored-origin SQL form returns 09:15, confirming the fix direction. |
| 11 | Python backtest removes protection before the protective exit fills | CONFIRMED-OPEN | Bracket quantity shrunk/removed before `engine.submit` (`backtest.py:1258-1290`); the rejected-exit handler records only, never restores (`backtest.py:1002-1024`); the fill handler assumes the reduction already happened (`backtest.py:945-958`); partial-fill continuation drops the original stop/target levels (`backtest.py:989-998`). |
| 12 | Seeded research runs present invented validation and biased returns | CONFIRMED-OPEN | Synthetic fallback enabled and its source discarded (`backtestData.ts:56`); synthetic generator (`marketData.ts:546-550,215-256`); fixed sources and empty warnings claimed regardless (`backtestData.ts:322,324`); fixed Sharpe p-value 0.032 and 500 simulations emitted without computation (`backtestData.ts:412-424`); same-close signal and return lookahead (`backtestData.ts:98-157`); preview endpoint marks the run report-worthy (`backtestRoutes.ts:56`). |
| 13 | TypeScript simulator processes daily events out of order | CONFIRMED-OPEN | Stops/targets on existing positions checked first (`backtestEngine.ts:419,427`), opening signal exits after (`:433-436`), new entries after that day's protective checks (`:470-484`). An opening entry cannot stop out on its entry day; an opening signal exit can be assigned a stop hit later in the same day. |
| 14 | Frontend application cannot be reproduced from this repository | CONFIRMED-OPEN | `git ls-files vibe-trading` returns 0 files; the exclude rule is `.git/info/exclude:51`; there is no nested `vibe-trading/.git` and the top level is the parent repository. 349 TS/TSX files locally (untracked), `node_modules` present but untracked, `package-lock.json` untracked alongside a stale `bun.lock`, no `packageManager`/`engines` pin. Untracked-but-required: `scripts/dev_stack.sh`, `scripts/duckdb_bridge.py`, `interfaces/.../routes/restrictions.py` with its `fastapi_app.py:331-333` mount. Vibe is still not a service in `deploy/compose.yml`. |
| 15 | Order-path benchmark measured rejection | REPAIRED | Benchmark verifies every receipt is FILLED plus count/quantity checks, cleanup in `finally` (`benchmarks/bench_order_path.py`, `tests/test_bench_order_path.py`). Method confirmed exact; numbers themselves are load-sensitive (section 4). |
| 16 | Baseline test contradicted runtime-directory isolation | REPAIRED | Test pins a temporary runtime directory and verifies agent DB override precedence; production resolver and hermetic bootstrap unchanged. Representative batch including this test passes (47 passed). |

Count: 3 repaired (5, 15, 16), 1 partially repaired (3), 12 confirmed open (1, 2, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14). No Report 1 finding was refuted. One Report 1 nuance needed correction: the A5 nested-discard claim (finding below, section 5) is partially overstated for below-cap nesting.

## 2. Finding 3 slice: what landed, what still fails

The uncommitted execution slice (Finding 3) is real progress and should be landed deliberately rather than left as drift:

- Per-order commit locks with deferred durable append and publish outside the lock (`engine.py:395-446`), latest-state re-read before committing cancel (`engine.py:1784-1838`) and modify (`engine.py:1930-2011`) outcomes, terminal-fill-wins semantics, halt on modify below already-filled quantity, and late-fill quantity booking on cancelled orders (`order_manager.py:55-62`) with recovery replay accepting terminal-after-fill (`recovery.py:93-95`).
- Lock ordering is sound: inbound path ledger then order lock, cancel/modify take the order lock only, publishes and kill trips deferred outside locks. No inversion found.
- Coordinator rerun of `trading/tests/execution/test_order_mutation_races.py`: **18 passed, 2 failed** (12.38s). Both failures are `test_venue_io_is_not_blocked_by_a_pending_fill_commit[no-ledger-cancel]` and `[ledger-cancel]`, deterministic across repeated runs in both lanes.

Root cause (N1): the fill thread parks inside the durable append while holding the per-order lock; the cancel dispatches to the venue but then blocks committing against that lock, so the test's release path is unreachable until its 3-second timeout fires; the append then fails, the deferred kill-trip path re-cancels the still-ACK order, and the venue sees a duplicate cancel (`['race-order', 'race-order']`). Fail-closed behaviour (kill trip) mitigates money risk, but this is exactly the live/replay divergence class the slice exists to eliminate, and no test covers append failure on the cancel acknowledgement path. The corresponding modify path is append-before-project, so the two are also asymmetric.

Two further slice-adjacent defects found by the execution lane:

- Routes misreport terminal-wins outcomes: the engine now returns the FILLED order when a fill wins, but the HTTP routes return hardcoded `CANCELLED_STATUS` / `MODIFIED_STATUS` (`routes/orders.py:342,309`), telling the client "cancelled" for a filled order.
- Entry-snapshot TOCTOU remnants: cancel validates on the entry snapshot before dispatch, modify runs pre-venue quantity/risk checks on entry filled quantity. Both are mitigated after the venue call (halt path for modify), but a venue cancel can still be dispatched against a just-filled order. Noisy, not unsafe.

Recommended close-out for this slice before commit: fix N1 (the append-failure-on-cancel-ack path and the test design that deadlocks against the lock), add append-failure coverage for both cancel and modify acknowledgements, return the engine's actual order status from the routes, then re-run the race suite plus kill-switch/recovery-ordering/boot-reconcile suites (currently 31 passed) and the risk-gap suites (143 passed).

## 3. Feed, gateway and bus (Findings 6, 7, A5)

Both findings confirmed open at HEAD; none of the lane files are in the dirty diff. Fresh offline probes (wyvern lane, coordinator-verified lines):

| Probe | Observation |
|---|---|
| P1 late success | Disconnected (DEGRADED) then late recovery success ends READY with `ready=True`; same after a generation-2 reconnect. |
| P2 blocked recovery | Fetch blocked in flight, disconnect, then release: success applies READY and seeds history. A late failure after reconnect HALTs generation 2. |
| P3 writer frames | Both queues prefilled: `done=2`, 1 frame sent, both queues empty afterwards. Over 20 iterations the survivor is always DATA, never CONTROL. |
| P4 bus ordering | Delivery order is all-stream, all-subscribe, then typed. Below-cap nested publishes are all delivered; a second publish blocks for 0.3s behind a slow callback. |
| P5 LiveHub backlog | Stalled event loop: 10 sends produce 10 pending `call_soon_threadsafe` callbacks with queue size 0 and 0 drops. The queue bound only applies after drain. |

A5 claim verdicts:

- Lock held across synchronous delivery: CONFIRMED (`thread_safe_bus.py:47-48` wraps the drain in `bus.py:246-277`).
- All-event subscribers before typed-lane subscribers: CONFIRMED (`bus.py:268-270`). Report 1's anchor `bus.py:265` is the `try:` line; dispatch proper is 268-271.
- Bounded nested delivery discards publications: PARTIALLY CORRECT as written in Report 1. Below the 10,000 cap, nested publications are enqueued and delivered (`bus.py:243-245`); at or above the cap they are dropped with a counter (`bus.py:229-240`) but still fail-open, with no halt-new-exposure policy. The defect is the missing fail-closed policy at overflow, not silent loss below the cap.
- LiveHub queue bounds sit downstream of an unbounded scheduling backlog: CONFIRMED (`live.py:454`).
- Gateway data/control queues 4096/256 with counted data drops and control-overflow close: CONFIRMED (`stream.py:43-44`, `live.py:438-451`); the subscription-ack reader path at `stream.py:102-113` bypasses the counted-drop path, which is what makes Finding 7 user-visible.
- Worker count bounds parallelism, not admission: CONFIRMED for gateway executors (`app.py:85-95`, unbounded internal queues, only the wait is bounded in `routes/deps.py:14-24`).

Startup gating matches Report 1's B4 in substance (replay, reconcile, feed continuity before exposure). Shutdown is broad reverse order but lacks B4's epoch invalidation and early refusal of new exposure, which is the same root defect as Finding 6: `session.stop()` re-read can resurrect recovery/reconciliation after stop.

New feed-lane findings beyond Report 1 are listed as X5-X7 in section 6.

## 4. Topology, performance and verification re-audit

Topology and dependency map (Report 1 A1/A3): PASS, accurate. 16 uv workspace members; 366 source Python files and 610 test files at HEAD reproduce from `git ls-files`. Spot-checked package edges for gateway, runtime and interfaces match A3 exactly (interfaces reaches brokers/config/strategy only through lazy imports). `lint-imports --no-cache`: 351 files / 1,438 dependencies, 16 contracts kept, 0 broken, identical in the dirty tree. Two caveats: untracked `scripts/duckdb_bridge.py` (1,471 lines), the race tests and `tests/test_bench_order_path.py` sit outside the analysed package roots, so "16 kept" says nothing about them; and the dirty tree wires a new route absent from Report 1's topology (section 5, errata 6).

Performance (Report 1 C1-C4):

- C1 bus benchmark: CONFIRMED. Fresh run median 1.88 microseconds, p95 2.00, max 1286.83, 10,000 received (Report 1: 1.88 / 2.04). Mechanical dispatch only, as Report 1 states.
- C1/C4 order benchmark method: CONFIRMED exact (FILLED assertion per receipt, count and quantity checks, `finally` cleanup). C4 numbers: STALE. Report 1 recorded medians 52.0-52.5 microseconds across three runs; four fresh runs now give medians 28.8-30.8 microseconds, p95 32.7-35.9, max 181-212. The method is unchanged, so this is load and code-state sensitivity (the dirty engine slice is in the timed path), not a method change and not a demonstrated speedup. Neither number set is fit for an SLO, per Report 1's own C3 contract.
- C2 historical profile: CONFIRMED by code and measurement. Copied lake: 11 partitions, 1,880,788 bytes, 77,808 rows, first 2026-01-01 09:15 to last 2026-11-06 15:14, repeated-read median 73.6 ms (Report 1: 72.1 ms). Cost sits in `market_session_mask` `.dt.time` extraction (`parquet_storage.py:134,143,627`), repeated `sort_values` (`:628`) and nested `_read_filtered` (`:329` inside `_read_partition:323`). Original lake untouched.
- Placeholder benchmarks: CONFIRMED. `bench_tick_parse.py:23` feeds `b"\x00" * 100` and swallows errors; the parallel-fetcher benchmark is mocked. Neither supports throughput claims.

Verification (Report 1 E1/E5):

- E1 pre-change counts reproduce exactly: batch 1 collects 782; batch 2 collects 2,461 = 2,442 passed + 17 skipped + 1 failed + 1 deselected at HEAD.
- E5 post-change total is NOT reproducible as written. The expanded batch now collects 2,509 against the doc-implied 2,489, a delta of exactly the 20 untracked mutation-race tests under `trading/tests/execution`, which the E5 path list includes. "4,898 passed, 0 failed" described the tree at E5 write time, before the race slice existed; with the race slice present the same command collects more tests and includes 2 deterministic failures.
- Representative coordinator/lane batch (`tests/test_bench_order_path.py`, import boundaries, hermetic runtime, agent store): 47 passed in 4.51s.
- Scanner lanes: specified scanner tests 46 passed; `test_backtest_bracket_lots.py` 3 passed. `tsc --noEmit` exit 0 in both TS lanes; Vibe backend subsets pass (gateway + intradayOrders 24/24 in 15.4s). TS research suites and seeded-run generation were deliberately not executed; Findings 12/13 verdicts are source-read with probe confirmation on the Python side.

## 5. Report 1 errata (doc accuracy)

Claims in Report 1 that are wrong or stale against the current tree. None overturn Report 1's verdict or ranking; several change what a reader believes is currently verified.

1. Delivery status (Report 1 lines 5, 21, 437, 640-642) says the race is the next slice and scope is seven files. The tree now contains the Finding 3 race slice itself (engine, order_manager, recovery, trading_cache changes plus the 347-line untracked race test). Finding 3 must read PARTIALLY-REPAIRED, not open-untouched and not done.
2. E5 total "4,898 passed, 0 failed" (line 634) is superseded: collection grew by the 20 race tests and 2 of them fail deterministically. Any re-verification must recount.
3. C4 medians 52.0-52.5 microseconds (lines 386-388) are superseded by fresh medians 28.8-30.8 microseconds under the dirty engine. Method exact, numbers stale, no speedup claim either way.
4. C1 environment "Node v24.22.1" (line 331): `node --version` now reports v22.22.3. Python 3.13.5 and arm64 unchanged. Immaterial to Python numbers, wrong for the record.
5. A1 Vibe count "341 TypeScript/TSX files" (line 33): now 345 under frontend+backend+shared, 349 including root ts/tsx excluding node_modules. The tree is untracked and moving; both numbers are snapshots.
6. A1/A2 topology omits a wired surface: untracked `interfaces/src/tradex_interfaces/routes/restrictions.py` mounted at `fastapi_app.py:331-333` as `/api/intraday/restrictions`. Report 1 line 23 mentions a pre-existing three-line `fastapi_app.py` modification without identifying it as this new route. Its test lives under `trading/tests/interface`, outside both E5 batches, so current counts silently omit a wired route's tests.
7. Minor anchor imprecision: A5 cites `bus.py:265` (the `try:`; dispatch is 268-271) and `thread_safe_bus.py:45` (the `def publish` line; lock at 47-48). Substance correct. All other spot-checked anchors are exact.
8. A5 nested-discard wording overstates below-cap loss (see section 3): below-cap nested publications are delivered; only at-cap overflow drops, counted but fail-open.

## 6. New findings beyond Report 1

### X1. N1: cancel acknowledgement can deadlock against a parked fill append, then double-cancel at the venue (P1, blocks Finding 3 closure)

Covered in section 2. Root cause is structural, not test-only: commit holds the per-order lock across durable append IO, so a slow or blocked append stalls that order's cancel commit, and the failure path re-cancels a still-working order. Needs an explicit append-failure policy for cancel/modify acknowledgements plus coverage, and a test whose release path does not depend on the blocked thread.

### X2. Environment and evidence drift (P1, process)

Report 1's numbers were accurate when measured and are already stale (errata 2-4). The pattern to fix is quoting point measurements as durable facts: C4 medians, E5 totals, Node version, Vibe file counts. Report 2 recommendation: date-stamp every number, state dirty-tree scope next to counts, and re-run C4/E5-counts at each slice boundary rather than carrying them forward.

### X3. Partial broker snapshot at startup still authorises trading (P1)

`startup.py:1916` refuses startup only when both orderbook and positions are unavailable. Positions alone being unavailable skips position comparison (`engine.py:1585ff` guards each input independently), so a clean-orders reconcile can return False and the feed can reach READY without any position check. Cash read failure likewise yields no drift by design (`startup.py:1817-1819`). This is Report 1 E3's open "unavailable/partial broker reads" item; Finding 5's repair does not cover it. Startup must fail closed on any unavailable required snapshot, with the availability matrix tested.

### X4. BFF and WS relay have no effective authentication while binding all interfaces (P1)

New from the frontend lane. The Express backend mounts 8 routers with no auth middleware; the frontend sends a Bearer token from localStorage that the backend never checks. `POST /auth/sse-ticket` (`sessionRoutes.ts:32-34`) mints tickets that nothing anywhere verifies. The frontend's "loopback dev mode bypass" comment (`apiAuth.ts:28-35`) is contradicted by `server.ts:38` listening on `0.0.0.0` and `dev_stack.sh` exposing port 3090 on all interfaces. Any host or LAN peer can propose orders (minting confirm tokens), use sessions, upload and settings. The WS tick relay upgrade checks only the pathname (`wsTickRelay.ts:276-288`): no auth, origin or ticket, and the upstream gateway socket is opened without credentials (`wsTickRelay.ts:117`). Core and gateway do carry service-token/API-key headers (`coreClient.ts:21-29`, `gateway.ts:316-318`); the BFF itself, which is the internet-facing tier, does not. Before any live reliance: bind loopback by default, verify SSE tickets, authenticate the BFF and the WS relay, or explicitly document and accept single-operator LAN exposure as a denied-by-design risk. Do not leave it implicit.

### X5. Writer and hub task hygiene can orphan frame consumers (P1)

Pending queue gets are cancelled but never awaited (`stream.py:61-62,136-137,143-144`); teardown cancels writer and reader without awaiting them. Orphaned inner `queue.get()` tasks can silently consume frames or log destroyed-but-pending warnings at loop close. This compounds Finding 7: fixing frame selection without fixing task hygiene leaves a second silent-loss path. Also: the writer notices `close_requested` only at the top of its loop (`stream.py:51-60`), so `hub.stop()` on an idle connection can wait up to 20 seconds.

### X6. Seeded-builder fabrication extends beyond Finding 12's original scope (P1)

- Fees in the seeded builder are written to trade rows but never deducted from the equity curve (`backtestData.ts:119,138` vs `:148-157`), so returns are gross while presented alongside fee figures.
- Sell quantity is recomputed from current equity (`backtestData.ts:127`) rather than the bought quantity (`:111`), so recorded quantity and PnL can disagree with the actual position.
- A default win rate (0.58, `backtestData.ts:186`) and a Sortino multiplier (x1.32, `:194`) are fabricated even when the underlying data is real.
- The TS simulator names PnL fields `*_usd` for `.NS` symbols and emits a `profit_factor: 99.9` sentinel when there are no losing trades (`backtestEngine.ts:62,88,625`).

### X7. Scanner snapshot window follows wall clock, not the replay clock (P1)

`scanner.py:512-513` anchors the provider history window to `datetime.now(UTC)`. In replay/backtest mode an empty streaming buffer therefore fetches a wall-clock window, i.e. future data relative to bar time, violating Report 1 E3's "replay-time history bounds are deterministic" requirement. This is the same class as Finding 8 (history source must be a function of bar time and timeframe, never of arrival order or wall clock).

### X8. Smaller defects (P2)

- `_order_locks` in `trading_cache.py:44-64` grows one RLock per order id forever; `clear()` (`:236-243`) empties orders/positions/quotes but not the lock map. Slow unbounded leak in a long-lived process.
- Overfill clamp asymmetry: order quantity is clamped for the order copy (`order_manager.py:38-45`) but position booking uses the unclamped fill (`engine.py:1522-1526`, recovery `recovery.py:320`). Pre-existing pattern, newly reachable through the late-fill path: an overfill on a cancelled order can book more position than the order's filled quantity. Source-verified, not reproduced.
- Feed registry refcount mutations race (`market_feed.py:727-739` vs the locked accessor at `:752`); `MarketFeed.stop()` and quote/depth membership checks do not take `_stream_lock` (`:439-450,490,525`), so a subscribe racing stop can leave a zombie subscription.
- WS connection cap is a racy soft check-then-add (`stream.py:38-46`, admitted at `:37`); `LiveHub.add_client` silently overwrites an existing client id (`live.py:239-240`).
- `session_impl.stop()` and `DataOnlySession.stop()` idempotency is check-then-act without a lock (`session_impl.py:255-256,344-345`, `data_only.py:94-97`). Concurrent double-stop can double-close; dispose itself is idempotent, so impact is contained.
- `LiveHub.stop()` never joins the monitor thread (`live.py:658-665,721-731`) and `_ensure_monitor()` ignores the stop flag; concurrent `_rebalance()` calls can interleave feed syncs outside `_switch_lock` (`live.py:563-564`). Likely converges; benign waste and transient inconsistency respectively.
- Dead constants `_TICK_QUEUE_MAX` / `_CONTROL_QUEUE_MAX` in `live.py:29-30` have no use in that module (real sizes are in `stream.py:43-44`), inviting exactly the attribution confusion A5 warns about. The `bus.py` R2 comment claiming a slow market consumer "does not block order delivery" overclaims isolation against the sequential drain under the thread-safe lock; correct the comment.
- `HistoricalSeries.resample` preserves original start/end after bucket clipping (`market.py:189-195`); DuckDB `TF_TO_INTERVAL` lacks `1w` while the domain defines W1 (`resample.py:61-68`); scanner `matched_conditions` name-duplicates inflate the match score (Finding 9 corollary).
- Dual proposal stores in the Vibe chat path (tool-registry pending map vs shared proposal map) can diverge: confirm clears only the latter, expiry handled separately in each, so UI state can show a proposal core already consumed. Cancel mints a fresh idempotency key per attempt (`intradayEdge.ts:1828`), same uncertain-response shape at lower risk since the order id is known. `npm start` runs `node server.ts` directly with no strip-types flag; the production path is unverified (dev uses `tsx`). Hardcoded app version `0.1.19` duplicates `package.json` (`workspaceRoutes.ts:45,55`).
- Tracked runbook/bootstrap are stale relative to the running app: tracked docs describe a read-only upstream clone while the running tree is a heavily modified git-less tree the bootstrap refuses to touch. An operator following the runbook gets a different application.

## 7. Divergence inventory (research semantics)

Confirmed by the scanner lane. One row per axis; the fix is a shared policy with parity fixtures, not engine replacement (Report 1 D1 stands).

| Axis | Python domain/bulk/live | DuckDB service + bridge | TS simulator (`backtestEngine`) | TS seeded builder (`backtestData`) |
|---|---|---|---|---|
| Intraday grid | 09:15 IST anchored, shared function | Unanchored midnight origin; M30/H1 off by 15 min | Daily bars only | Daily bars only |
| Signal timing | Next-bar-open fills | n/a | Prior-bar signal at today's open (partially aligned) | Same-bar close signal and same-day return (lookahead) |
| Protection vs signal order | Protective exit after bar publish, prior-bar ratcheted stops | n/a | Protection before opening signal exit; entry after protection | No stops (SMA cross only) |
| Costs in equity | Engine fee/slippage model | n/a | Commission + slippage deducted via cash | Fees recorded but never deducted; sell qty recomputed |
| Data provenance | Parquet lake, explicit windows (except scanner wall-clock fallback, X7) | Lake view with `ts = CAST(timestamp)` | Returns source; empty raises validation error | Source discarded; synthetic fallback; fixed source list |
| Validation metrics | Computed from fills/equity | n/a | Real formulas; 99.9 profit-factor sentinel | Fixed p-values/counts; fabricated win rate and Sortino |

## 8. Recommended sequence from here

Report 1's D2 increments stand. Updates from this review, in order:

0. **Land or revert the Finding 3 slice deliberately.** Fix N1 (append-failure policy on cancel/modify ack, test release path), add ack-failure coverage, return real order status from routes (N4), then commit as its own reviewed increment. Do not carry it as uncommitted drift into further slices; E5-style counts are already being corrupted by its untracked tests.
1. **Reproducibility decision (Finding 14 + restrictions route + bridge).** Choose in-repo tracking vs nested repo/submodule explicitly; before any `git add`, ignore local state (`.data/`, `.uploads/`, logs), keep exactly one lockfile, pin `packageManager`/`engines`, secret-scan. Commit the launch contract as one unit: `vibe-trading/`, `scripts/dev_stack.sh`, `scripts/duckdb_bridge.py`, `routes/restrictions.py` with its mount and tests. Fix `dev_stack` readiness (poll health, not `sleep 1`) and bind Vibe loopback by default. Add the Node CI job (`npm ci`, lint, backend suite, frontend vitest) that HEAD currently cannot run.
2. **Order intent/state safety (Findings 1, 2, 4; X3).** Persist one economic-intent key per candidate through uncertain outcomes with an explicit `uncertain` state and core reconciliation before any re-proposal; pending-order exposure reservations with restart restore; resolver durable-identity exclusion before the delta allowance; fail-closed startup on any unavailable required snapshot. Venue writes disabled during validation, per-finding regressions first.
3. **Feed/stream correctness (Findings 6, 7; X5).** Epoch captured at recovery start and invalidated on stop/disconnect/reconnect, gating success/failure and every side effect; writer delivers every completed frame with defined control priority and awaits cancelled reads; bound the LiveHub scheduling backlog before the queue bound. Exit evidence: blocked recovery completing after stop/disconnect/reconnect cannot seed, publish or restore readiness, and late failure cannot HALT the new generation.
4. **Shared data/research semantics (Findings 8-13; X6, X7).** Buffer keyed by instrument + timeframe with warmup and clock-bounded history; condition/value pair identity; single 09:15-anchored bucket policy across domain, bulk and SQL with OHLCV parity fixtures; protective quantity conserved until confirmed fill; honest research output (real provenance, no fabricated metrics, fees deducted, no same-bar lookahead) and defined opening-execution chronology for the TS simulator.
5. **BFF/WS authentication (X4).** Treat as part of increment 1's launch contract or a standalone pre-live gate; either way it must be an explicit decision, not an implicit LAN exposure.
6. **Profile-led optimisation only after the above**, with Report 1 C3's measurement contract (immutable workload, per-stage latency, correctness counters, repeated fresh-process runs). Session-mask/sort and indicator-reuse candidates remain code-confirmed, still unmeasured end-to-end.

## 9. Verification summary for this review

Commands run by lanes and coordinator (offline only, existing venv, temporary runtime isolation, `not live`):

| Check | Result |
|---|---|
| Race suite `trading/tests/execution/test_order_mutation_races.py` (coordinator rerun) | 18 passed, 2 failed (`test_venue_io_is_not_blocked_by_a_pending_fill_commit[no-ledger-cancel]`, `[ledger-cancel]`), 12.38s |
| Related execution suites (lane) | kill-switch + recovery-ordering + boot-reconcile 31 passed; engine risk-gaps + execution package 143 passed |
| Representative batch (bench/import/hermetic/agent-store) | 47 passed, 4.51s |
| Scanner suites (lane) | 46 passed; bracket-lots 3 passed; `tsc --noEmit` exit 0 |
| Vibe backend subset (lane) | gateway + intradayOrders 24/24, 15.4s; `npm run lint` exit 0 |
| Import contracts (lane) | 351 files / 1,438 dependencies, 16 kept, 0 broken |
| E1 collection counts (lane) | 782 and 2,461 reproduce exactly at HEAD |
| Bench bus (lane) | median 1.88us, p95 2.00us, 10,000 received |
| Bench order path x4 (lane) | medians 28.8-30.8us, p95 32.7-35.9us, max 181-212us (method exact, numbers supersede C4) |
| Parquet read (lane, copied lake) | 77,808 rows, median 73.6ms; original lake untouched |
| Offline probes P1-P5 (feed lane), F8/F9/F10 (scanner lane) | Reproduced as reported in sections 1 and 3 |

Not done, by design: no full-suite run (Report 1 E5's 4,898 is superseded, see errata 2; a fresh full selected-suite run is required before the Finding 3 slice can be called verified), no browser/deployment/live validation, no broker contact, no synthetic research generation, no production-code edits.

## 10. Bottom line

Report 1 was accurate and remains the correct plan. Since it was written, one slice of real progress landed (Finding 3, partially), and the evidence base partially rotted (E5 total, C4 numbers, environment record, topology omission). The confirmed-open set is unchanged in kind: order intent and reservations (1, 2, 4), feed/stream correctness (6, 7), research integrity (8-13), and reproducibility (14), now joined by BFF/WS authentication exposure (X4) and startup partial-snapshot authorisation (X3) as pre-live gates. Close the Finding 3 slice cleanly, decide Vibe source ownership, then proceed through Report 1's increments in order. Nothing in this review supports optimising, replacing infrastructure, or exercising live paths before those gates pass.
