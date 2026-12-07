# TradeX v4 modernization assessment

Date: 2026-12-07  
Baseline: `feat/intraday-edge-rebuild`, `a059be8fb9639db750dce5bc28ac39f938f087dd`  
Status: assessment complete; user authorized incremental implementation on 2026-12-07. First implementation slice completed and verified offline; 13 findings remain open. Changes are uncommitted.

**What this repo does:** TradeX combines broker market data, scanning, strategies, execution, risk, accounting, and historical research. Vibe Trading is a React application with its own Express backend; it is not just a rendering layer over the Python platform. The assessment assumes the repository's single-operator, single-host deployment model, not an exchange-scale or multi-tenant workload.

**Verdict:** Keep the existing modular Python core, broker ports, durable execution path, and separate data gateway. Fix order-state correctness, research integrity, and release reproducibility before optimizing or replacing infrastructure. Passing tests and a fast bare event bus do not establish live-trading readiness.

## Delivery status

| Requested deliverable | This assessment provides | Still required |
|---|---|---|
| A. Architecture Review | Implementation-derived topology, dependencies, ownership, ranked findings | Further deployment and live-workload validation |
| B. Target Architecture | Recommended boundaries, event policies, alternatives, migration gates; incremental work authorized | Detailed design for later safety/consolidation slices |
| C. Performance Report | Local measurements with workloads and limitations; corrected offline order harness | Representative end-to-end baseline, before/after optimization comparisons |
| D. Refactoring Report | Preserve/consolidate decisions; first three repairs recorded below | Remaining safety findings and evidence-led consolidation |
| E. Verification Report | Baseline, offline probes, new regressions and post-change checks | Remaining fault recovery, browser and deployment validation |

The assessment phase changed no application code or tests. The user subsequently authorized implementation; the first bounded increment repairs findings 5, 15, and 16, with verification recorded below. No configuration, ignore rule, or dependency was changed. No service was started or restarted, no broker was contacted, and no order was sent to a venue. No commit or push was made.

The tree already contained a three-line modification to [interfaces/src/tradex_interfaces/fastapi_app.py](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/fastapi_app.py), untracked implementation/specification files, and a Git-excluded Vibe tree. They were preserved. Results describe this working tree, not a clean checkout of HEAD alone.

# A. Architecture Review

## A1. Inventory and actual topology

Verified inventory from Git and [pyproject.toml](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/pyproject.toml):

- 16 uv workspace members.
- 366 tracked Python files under source directories; 610 tracked Python files named `test_*.py`.
- The local Vibe frontend/backend/shared tree contains 341 TypeScript/TSX files, approximately 83,375 lines in the inspected inventory. None is tracked by this Git repository.
- Runtime storage is separate from the source package also named `runtime`; the test bootstrap redirects mutable state to temporary directories.
- SQLite is the existing durable execution authority. Parquet holds historical bars; DuckDB supplies analytical queries over that lake. These stores have different responsibilities.

```mermaid
flowchart TB
  UI["Vibe React browser"]
  BFF["Vibe Express backend"]
  GW["Read-only FastAPI gateway"]
  API["Trading FastAPI interfaces"]
  BOOT["Runtime composition and lifecycle"]
  CORE["Execution engine, risk, OMS projection, cash"]
  LOG[("SQLite execution events / idempotency")]
  BROKERS["Dhan / Upstox / Paper adapters"]
  VENUE["External broker APIs and streams"]
  FEED["MarketFeed, integrity, recovery"]
  BUS["Synchronous in-process Rx bus"]
  QUANT["Analytics, strategies, scanner"]
  HIST["MarketWindowLoader / Parquet provider"]
  LAKE[("Parquet OHLCV")]
  DUCK["DuckDB analytical reader"]
  REPLAY["Python replay / backtest"]
  TSBT["Vibe TypeScript research engines"]

  UI -->|"HTTP and WebSocket"| BFF
  BFF -->|"data HTTP / stream relay"| GW
  BFF -->|"order HTTP / core data fallback"| API
  BFF -->|"local query bridge"| DUCK
  BFF --> TSBT
  API --> BOOT
  BOOT --> CORE
  BOOT --> FEED
  CORE -->|"synchronous commands"| BROKERS
  CORE -->|"durable transitions"| LOG
  BROKERS <-->|"network boundary"| VENUE
  BROKERS -->|"market stream callbacks"| FEED
  BROKERS -->|"order updates via LiveFillBridge"| BUS
  FEED --> BUS
  BUS --> CORE
  BUS --> QUANT
  QUANT -->|"execution command"| CORE
  HIST --> LAKE
  DUCK --> LAKE
  REPLAY --> HIST
  REPLAY --> BUS
  GW -->|"data-only sessions"| BROKERS
```

Arrows show dependency/data direction, not a promise that every hop is asynchronous. Network streams invoke callbacks; the core bus then delivers synchronously. The gateway's `LiveHub` is a separate fan-out path, not another stop on the runtime Rx bus.

Key composition evidence:

- [runtime/src/tradex_runtime/startup.py:414](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/startup.py#L414): full boot; feed, durability, engine, strategy/scanner, recovery, and lifecycle wiring.
- [runtime/src/tradex_runtime/data_only.py:60](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/data_only.py#L60): data-only session, no OMS/cache/event store and live orders disabled. Its boot refuses order-enabled configuration.
- [gateway/src/tradex_gateway/app.py:85](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/gateway/src/tradex_gateway/app.py#L85): separate request and history-batch executors; this avoids nesting batch work into the same saturated pool.
- [gateway/src/tradex_gateway/cli.py:55](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/gateway/src/tradex_gateway/cli.py#L55): single worker constraint for process-local provider quotas.
- [deploy/compose.yml](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/deploy/compose.yml): single-host API, optional data gateway and monitoring, loopback-published ports, persistent data/state mounts. Vibe is not a service in this compose file.

## A2. Execution and ownership

| Flow | Actual implementation | Authority / important boundary |
|---|---|---|
| Interactive order | Browser → Express proposal/confirmation → core order route → application adapter → execution engine → broker fill source | Python execution owns acceptance and durable order state; Express owns candidate/proposal state |
| Strategy order | Broker feed → runtime bus → analytics/strategy engine → sizing → injected execution command | An order is a synchronous command, not arbitrary event-bus intake |
| Live fill | Broker cumulative order update → trade-book resolver → raw `OrderFilled` bus event → engine deduplication, persistence, cash/position booking | Raw inbound fill is not the same as a committed execution notification |
| Recovery | Durable event replay reconstructs local state; broker reconciliation checks it | Venue facts and local projections must agree before new exposure |
| Browser data stream | Broker → gateway `LiveHub` → gateway WebSocket → Express relay → browser | A lossy UI quote projection, not the durable order ledger |
| Historical window | Window loader → Parquet provider → partition-pruned read → domain candles → resampling | Stored bar timestamps are IST-naive; interval/session policy matters |
| Scanner | Provider history until any streaming buffer exists; batch indicator evaluation | Buffer currently keys only by instrument, creating finding 8 |
| Python backtest | Historical events and replay clock → analytics/strategy/execution/accounting; recorded-signal bridge and simulated protection | Shares substantial core behavior but still owns simulation-specific logic |
| Vibe research | Separate single-symbol simulator and seeded multi-asset run builder | Not established as equivalent to Python backtests; currently contains correctness problems |
| Portfolio screens | Gateway broker snapshots and frontend projections | Different purpose from execution's event-derived accounting; do not merge blindly |

Broker capability checks already default to unsupported rather than silently assuming every provider can do everything; see [domain/src/tradex_domain/capabilities.py:43](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/domain/src/tradex_domain/capabilities.py#L43). Adding a broker means implementing the relevant ports and capabilities, not modifying strategy logic to recognize another SDK.

Current bracket orders go through the execution pipeline, including risk and idempotency; see [interfaces/src/tradex_interfaces/routes/orders.py:236](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/orders.py#L236). A claim that brackets universally bypass the engine would be stale.

## A3. Static package dependency map

Derived from source imports, excluding `TYPE_CHECKING`-only edges. Names below abbreviate Python packages; `httputil` exposes `tradex_http`, and the DuckDB service exposes `duck_analytics`.

| Package | Internal runtime dependencies found |
|---|---|
| domain | none |
| observability | none |
| httputil | none |
| config | domain |
| brokers | config, domain |
| analytics | domain |
| reactive | domain |
| execution | domain, observability, reactive |
| strategy | analytics, domain |
| market_data | config, domain |
| replay | analytics, domain, execution, market_data, reactive, strategy |
| application | domain; execution additionally appears in type-only imports |
| runtime | brokers, config, domain, execution, market_data, observability, reactive, replay, strategy |
| interfaces | analytics, application, brokers, config, domain, execution, httputil, market_data, replay, runtime, strategy |
| gateway | brokers, config, domain, httputil, market_data, runtime |
| duck_analytics | domain |

The listed graph is acyclic. The gateway's runtime dependency is the data-only composition path, not proof that it boots the execution engine. Import-linter checked 351 files / 1,438 dependencies and kept all 16 declared contracts. This does not prove absence of dynamic imports, runtime cycles, or semantic ownership problems, and it excludes the untracked TypeScript application.

## A4. Ranked findings

Evidence labels distinguish an **offline reproduction**, a **component probe**, and **source-verified** behavior. None is an observation of a live venue incident. Findings 5, 15, and 16 are repaired in the working tree by increment 1; their descriptions retain the baseline failure for comparison. Findings 1–4 and 6–14 remain open.

### Must fix before relying on these paths for live trading or research decisions

### 1. A lost order response can lead to a second economic order

- **What this is:** Vibe gives each proposal a fresh idempotency key, deletes the proposal before awaiting core submission, and maps transport failure to a generic error. Evidence: [vibe-trading/backend/services/intradayEdge.ts:1785](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/intradayEdge.ts#L1785) and [coreClient.ts:218](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/coreClient.ts#L218).
- **Problem:** Core can accept the order while its response is lost; proposing again generates another key, so core's otherwise-valid deduplication sees a new request. The candidate is only marked active after a successful response. **Source-verified; accepted-response-lost integration test not run.**
- **Fix:** Persist one economic-intent identity through confirmation and reconciliation. Represent uncertain submission explicitly, block a replacement intent, and query/reconcile the original operation before any permitted retry; do not blindly retry placement.
- **If skipped:** A user trying to recover from a timeout can double exposure.

### 2. Outstanding orders do not reserve the exposure budget

- **What this is:** Risk calculates resulting exposure from filled positions plus the incoming request, while runtime binds only `engine.cache.all_positions`. Evidence: [execution/src/tradex_execution/risk.py:217](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L217) and startup line 1225.
- **Problem:** **Offline reproduction:** two separate ACK-only buys, each notional 1,000, both passed a gross cap of 1,500; the cache held two orders and zero positions. No concurrency or venue was needed.
- **Fix:** Account for unfilled, accepted/in-flight exposure as part of the existing risk admission operation. Transfer reservations on fills, release only on confirmed terminal outcomes, adjust on modification, and restore them on restart; ambiguous orders retain reservations.
- **If skipped:** Several individually acceptable working orders can fill into a position book above the configured limit. Fixing only filled-position arithmetic is insufficient.

### 3. Cancel and modify can overwrite a fill received during the venue call

- **What this is:** Cancel constructs its replacement order before network dispatch and writes it afterward; modify also replaces an old snapshot. Evidence: [execution/src/tradex_execution/engine.py:1657](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L1657) and line 1794.
- **Problem:** **Offline reproduction:** a four-share fill delivered inside the cancel callback produced a position of four shares but a CANCELLED order reporting zero filled shares. The analogous modify interleaving is source-verified, not separately reproduced.
- **Fix:** Serialize/revalidate the per-order state commit against the latest fill state and merge the venue outcome without discarding fills. Do not hold a global execution lock across the network call; explicitly handle a terminal fill winning the race.
- **If skipped:** Order projections and position accounting disagree, and the stale terminal snapshot can become durable. Append-before-publish alone does not fix stale input to the append.

### 4. A fresh trade resolver can consume its delta allowance with an old fill

- **What this is:** The resolver's handed-out trade IDs start empty on construction. It limits selected trades before the engine's durable deduplication. Evidence: [runtime/src/tradex_runtime/live_fill_bridge.py:191](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/live_fill_bridge.py#L191), lines 236–260 and 392–414; engine lines 1324–1327.
- **Problem:** After restart, T1=100 is already booked, T2=100 is new, and the remaining cumulative delta is 100. **Component probe:** with trade-book rows T1 then T2, a fresh resolver returned T1 only; the engine's existing dedup then discards T1. T2 can remain unapplied until another update causes another resolution.
- **Fix:** Exclude already-durable trade identities before applying the quantity allowance, using the existing execution identity authority. Add a combined restart/resolver/durable-dedup test, including trade-book ordering variations.
- **If skipped:** A healthy deduplication guard can mask a genuinely new fill because the upstream selection chose the wrong occurrence.

### 5. Position-quantity drift fell below the startup halt threshold — repaired

- **Baseline:** Quantity mismatch inherited LOW severity, below startup's HIGH/CRITICAL threshold. Other order/funds drifts could independently halt; they did not make this classification safe.
- **Implemented:** Every nonzero quantity difference is HIGH with reason `quantity mismatch` in [execution/src/tradex_execution/reconciliation.py:109](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/reconciliation.py#L109). [runtime/src/tradex_runtime/startup.py:1902](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/startup.py#L1902) also refuses startup for blocking drift when the kill switch was already configured on; previously that masked the blocking return value.
- **Evidence:** Twenty real-engine startup-decision cases cover unequal, missing, flat, opposite-sign, matching, and average-price-only positions, with the switch both initially off and on. Before changes, 12 failed; changing severity alone left 6 failures; both changes pass. Golden and metric expectations now classify quantity drift as HIGH.
- **Limits:** This does not repair partial/unavailable snapshot policy or automate position adoption. Position rows remain unchanged; matching quantities and average-price-only drift retain their previous nonblocking behavior.

### 6. Late recovery success can restore readiness after disconnection

- **What this is:** Stop degrades the supervisor, but recovery success unconditionally sets READY and reads the generation only after recovery work. Evidence: [runtime/src/tradex_runtime/market_feed.py:437](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/market_feed.py#L437), [feed_recovery.py:320](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/feed_recovery.py#L320), and [feed_supervisor.py:76](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/feed_supervisor.py#L76).
- **Problem:** **Component probe:** connected → recovery started → disconnected → late success ends READY. The single in-flight recovery flag prevents concurrent starts, not stale completion.
- **Fix:** Capture an epoch when recovery starts, invalidate it on stop/disconnect/reconnect, and condition success/failure and replay side effects on the same current epoch. A blocked recovery completing after stop must not reopen exposure.
- **If skipped:** Readiness can describe an earlier connection rather than the currently usable feed.

### 7. The WebSocket writer silently discards one simultaneously available frame

- **What this is:** The writer waits on data and control queue reads, then sends only `next(iter(done))`. Evidence: [gateway/src/tradex_gateway/routes/stream.py:49](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/gateway/src/tradex_gateway/routes/stream.py#L49).
- **Problem:** **Minimal asyncio reproduction of the writer algorithm:** two prefilled queues produced two completed gets, one selected frame, and zero frames left queued. The other frame was dequeued without delivery or the normal drop counter; it can be a subscription acknowledgement.
- **Fix:** Handle every completed read with defined control priority and cancel/await the remaining read tasks safely on all exits. Keep deliberate quote coalescing separate from acknowledgement delivery.
- **If skipped:** Browser state can disagree with the server's actual subscriptions even below queue capacity.

### 8. Streaming scanner history can use the wrong timeframe and lose warmup

- **What this is:** `consume` keys its buffer by instrument only; any nonempty buffer becomes a series labelled with the requested timeframe. Evidence: [strategy/src/tradex_strategy/core/scanner.py:256](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L256), lines 489–507; startup lines 1094–1097 wire all Candle events into it.
- **Problem:** After an M1 candle arrives, a D1 scan uses the minute buffer rather than fetching daily history, even with only one candle available. `HistoricalSeries` does not validate that each candle matches its declared timeframe. **Source-verified.**
- **Fix:** Key by instrument and timeframe, require sufficient warmup, and fetch/merge matching history when needed. Define closed-bar eligibility and replay clock use rather than silently relabelling bars.
- **If skipped:** A scanner can return different decisions depending on which stream happened to run first.

### 9. Repeated indicator names overwrite distinct parameterizations

- **What this is:** Scanner values are stored by `cond.name`, then reused for every condition of that name. Evidence: scanner lines 566–583.
- **Problem:** SMA(20) and SMA(50) are both computed, but both thresholds read the last SMA value; reversing the conditions can change matches. **Source-verified; repeated names are not rejected by the inspected validation path.**
- **Fix:** Evaluate condition/value pairs or key computations by normalized name and parameters, with unambiguous result identities. Test order independence and compute-once behavior for truly identical requests.
- **If skipped:** A valid multi-condition definition produces the wrong selection and wastes a computation.

### 10. DuckDB and domain aggregation disagree on intraday bar boundaries

- **What this is:** SQL uses unanchored `time_bucket`, while the domain anchors intraday bars at 09:15 IST. Evidence: [services/duckdb-analytics/src/duck_analytics/resample.py:43](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/services/duckdb-analytics/src/duck_analytics/resample.py#L43) and [domain/src/tradex_domain/timeframe.py:150](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/domain/src/tradex_domain/timeframe.py#L150). The SQL catalog casts the stored timestamp to `ts`; it does not shift the origin.
- **Problem:** **Component probe:** 2026-11-06 09:20 mapped to 09:00 in DuckDB and 09:15 in the domain for both M30 and H1. This establishes label/grid disagreement; full OHLCV parity was not tested here.
- **Fix:** Derive SQL's intraday origin from the same session policy while retaining correct daily semantics. Compare bucket membership, OHLCV, and labels across domain, bulk, and SQL implementations.
- **If skipped:** Charts/scans/research can compute on different candles while using the same timeframe name. SQL acceleration is legitimate; a second business rule for the session grid is not.

### 11. Python backtest removes protection before the protective exit fills

- **What this is:** The bracket quantity is reduced or removed using requested exit quantity before `engine.submit`. The fill handler assumes that reduction already happened. Evidence: [replay/src/tradex_replay/backtest.py:1258](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1258) and lines 945–998.
- **Problem:** If the exit is rejected, the position remains but its bracket has already been removed. Partial-fill continuation stores quantity/side/instrument, not the original protective levels. **Source-verified; rejected/partial-exit regression not added or executed.**
- **Fix:** Track pending protective submission and reduce protection only for confirmed filled quantity. Preserve/re-arm remaining protection after rejection or zero fill without double-decrementing later fills.
- **If skipped:** Backtest risk behavior understates the state that a real unfilled protective order leaves behind.

### 12. Seeded research runs present invented validation and biased returns

- **What this is:** The multi-asset run builder enables synthetic fallback, discards the returned source, declares fixed sources/no warnings, and emits fixed statistical validation. Evidence: [vibe-trading/backend/services/backtestData.ts:54](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestData.ts#L54), lines 98–157, 316–324 and 412–424; [marketData.ts:546](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/marketData.ts#L546).
- **Problem:** It claims a Sharpe p-value of 0.032 and 500 simulations without computing those experiments. It also selects holdings using today's close and applies those holdings to today's close-to-close return. The preview endpoint marks the run report-worthy: [backend/routes/backtestRoutes.ts:47](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/routes/backtestRoutes.ts#L47). **Source-verified; no synthetic research run was generated for this assessment.**
- **Fix:** Return honest unavailable results when real data or validation is missing, carry actual provenance, and remove fabricated metrics. Apply signals only after their information becomes available and derive costs/returns from actual position transitions.
- **If skipped:** A visually complete report can be mistaken for evidence supporting a trading decision. This finding is about the seeded multi-asset builder, not a claim that every Vibe computation is synthetic.

### 13. The separate TypeScript simulator processes daily events out of order

- **What this is:** It checks intraday stops/targets on existing positions before processing opening signal exits, then enters new positions after that day's protective checks. Evidence: [vibe-trading/backend/services/backtestEngine.ts:406](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestEngine.ts#L406).
- **Problem:** An opening entry cannot stop out on its entry day; an opening signal exit can instead be assigned a stop hit later in the day. The prior-bar signal shift is correct but does not fix this execution chronology. **Source-verified.**
- **Fix:** Define opening execution before subsequent intrabar protection, including same-bar entry risk, gaps, costs, and conservative treatment when OHLC does not reveal stop/target ordering. Validate before replacing this engine with Python results.
- **If skipped:** Research P&L changes because of loop ordering rather than the declared strategy or fill model.

### 14. The frontend application cannot be reproduced from this repository

- **What this is:** `git ls-files vibe-trading` returns no files, and `git check-ignore -v vibe-trading` identifies the local exclude rule at [.git/info/exclude:51](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/.git/info/exclude#L51). `git -C vibe-trading rev-parse --show-toplevel` returns the parent repository, not an independent repository.
- **Problem:** Local typechecking and backend tests exercise code a checkout of HEAD does not contain. The local DuckDB bridge and development launcher are also untracked. **Verified with Git.** The examined Python quality/parity workflows do not supply a frontend build/test gate.
- **Fix:** Decide explicit source ownership, then version the intended app, lockfile, bridge, and launch contract after reviewing for secrets/generated assets. Add frontend verification and a reproducible full-stack launch only after that decision; no ignore or CI change was made here.
- **If skipped:** Another machine or deployment can pass the Python gate while omitting the actual trading UI and its backend behavior.

### Should fix to make verification and performance claims trustworthy

### 15. The order-path benchmark measured rejection — repaired

- **Baseline:** Requests lacked the deterministic fill timestamp, and receipts were ignored. The observed 16.8 µs median measured REJECTED receipts, not successful execution.
- **Implemented:** [benchmarks/bench_order_path.py](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/benchmarks/bench_order_path.py) uses a fixed reference timestamp, verifies every receipt is FILLED and checks filled-order count and aggregate position quantity before reporting. Engine and bus cleanup run on success or failure. The label states offline simulated engine submission, not paper-session/HTTP/venue latency.
- **Evidence:** Four real-engine regressions cover one/three successful submits and rejection on the first/third submit; rejection produces no timing output. They also verify cleanup.
- **Limits:** Fixed order test inputs are not market observations. The placeholder tick-parser benchmark remains unsuitable for decoder evidence; durable and HTTP-to-venue stage measurements remain future work. Correcting this workload is not a speedup.

### 16. A baseline test contradicted runtime-directory isolation — repaired

- **Baseline:** [interfaces/tests/agent/test_store.py:122](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/tests/agent/test_store.py#L122) required the parent basename `runtime`, although [conftest.py:128](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/conftest.py#L128) deliberately isolates runtime state in a temporary directory. This failed both in the package batch and alone.
- **Implemented:** The test now pins a temporary runtime directory explicitly and verifies the agent-specific DB override takes precedence.
- **Preserved:** [interfaces/src/tradex_interfaces/agent/store.py:112](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/agent/store.py#L112), the production path resolver, and the hermetic bootstrap are unchanged.

## A5. Capacity and maintainability evidence, without unmeasured severity claims

- [reactive/src/tradex_reactive/thread_safe_bus.py:45](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/reactive/src/tradex_reactive/thread_safe_bus.py#L45) holds its lock across synchronous delivery. [reactive/src/tradex_reactive/bus.py:265](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/reactive/src/tradex_reactive/bus.py#L265) invokes all-event subscribers before typed-lane subscribers. A slow callback can delay later money events; lane names do not imply independent scheduling. Actual delay under representative load is unmeasured.
- The bus's bounded nested-delivery mechanism can discard nested publications. Durable order writes reduce some consequences, but this is not proof that raw fill ingress and every critical consumer are lossless. Critical overflow needs a fail-closed/reconciliation policy, not only a log counter.
- [gateway/src/tradex_gateway/live.py:431](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/gateway/src/tradex_gateway/live.py#L431) applies queue bounds inside a callback scheduled with `call_soon_threadsafe` per frame/client. The event loop's pending callback backlog is upstream of that bound. Queue capacities alone do not bound total retained frames.
- The gateway's data/control queues are 4,096/256. Data drops are normally counted; control overflow requests connection closure. These are useful existing policies, distinct from finding 7's accidental loss.
- Worker count bounds parallel execution, not executor admission. A timed-out request can leave a broker operation running. Retrying an order because an HTTP timeout expired is unsafe.
- Scanner batch indicators repeat work across differing definitions; selected strategy indicators already have incremental caches. Measure each path before introducing a universal cache or rewriting all indicators.
- Monthly Parquet updates read/rewrite an affected partition; historical reads repeatedly convert, mask sessions, and sort. These are concrete work mechanisms, not proof that they dominate the user's actual workload.
- No line-count or dependency-removal saving is claimed. Large files alone are not grounds for splitting, and no component was labelled dead without a complete caller check.

# B. Proposed Target Architecture

## B1. Alternatives

| Approach | Trade-off | Recommendation |
|---|---|---|
| Harden the existing modular core; keep gateway and a thin Vibe backend | Reuses durable execution and ports; requires careful repair of state transitions and research parity | **Recommended** |
| Immediately move every Vibe computation into Python | Could reduce duplicated semantics, but risks losing currently distinct workflows before contracts/parity exist | Migrate only equivalent behavior after a feature/parity inventory |
| Introduce distributed services and Redis/Kafka now | Adds transport, ordering, deployment and recovery obligations without a measured scale requirement | Do not do this now |

No measured requirement currently justifies a new distributed transport, another OMS, a new broker factory, or replacing SQLite solely for scale.

## B2. Boundaries and contracts

```mermaid
flowchart LR
  UI["Vibe UI"] --> BFF["Presentation / workflow backend"]
  BFF -->|"commands + operation status"| APP["Existing application / interfaces"]
  APP --> EXEC["Execution authority"]
  EXEC -->|"intent / outcome / identity"| DB[("Existing durable store")]
  EXEC --> ADAPT["Broker command adapters"]
  ADAPT -->|"venue observations"| EXEC
  EXEC -->|"committed notifications"| PROJ["Bounded UI / analytics projections"]
  BFF -->|"data queries"| GW["Read-only data gateway"]
  MD["Market normalization / integrity"] --> QUANT["Shared time, indicator and strategy semantics"]
  QUANT -->|"sized intent"| EXEC
  HIST["Parquet / DuckDB / recorded events"] --> QUANT
  PROJ --> UI
```

1. **Domain:** instrument identity, Decimal money/quantity, lifecycle rules, trading-session buckets, canonical contracts. Keep it independent of SDKs, WebSockets, pandas, and databases.
2. **Execution:** a single authority for idempotency, accepted/in-flight risk reservations, venue intent, durable outcomes, fills, positions, cash, and reconciliation. Distinguish accepted, rejected, and unknown outcomes at every API boundary.
3. **Market data:** one meaning for timestamps, timeframe, source, quality, completeness, closed-bar state, and recovery generation. Keep historical providers and live subscription lifecycle separate behind related contracts.
4. **Research:** share semantic rules and indicator identity; retain optimized SQL/bulk/incremental implementations when parity proves equivalence. Store engine version, data fingerprint, costs, calendar, parameters, and known gaps with results.
5. **Gateway:** data-only broker sessions and browser fan-out. Its portfolio views do not become the execution ledger, and failover to a different data provider must not authorize order retry at another venue.
6. **Vibe backend:** presentation, user workflow, and typed protocol adaptation. Draft proposals may live here; committed order truth must come from core. Remove fabricated output rather than preserving it for visual completeness.
7. **Composition:** existing runtime remains the owner of construction, handle registration, startup gates, and reverse-order shutdown. Do not create duplicate initialization paths per route or broker.

Boundary rules should be explicit: UTC-aware event instants versus IST-naive lake wall time; Decimal strings versus JavaScript numbers; return fractions versus percentage points; provider instrument IDs versus canonical identity. Validate external DTOs, not every internal function repeatedly. HTTP errors must distinguish validation, unsupported capability, temporary data unavailability, and an uncertain order outcome.

## B3. Event, retry, and overload policy

| Work | Ordering / durability | Overload or failure |
|---|---|---|
| Order command | Direct command; stable operation identity; durable intent before venue side effect | Reject before dispatch if admission/durability unavailable; after ambiguity retain identity/reservation and reconcile |
| Venue fill / critical transition | Per-order/account sequencing; durable identity; idempotent projection | Never silently drop; halt new exposure and recover from venue/durable evidence if safe acceptance fails |
| Committed order/account notification | Published only after durable state is established | Subscribers cannot change the truth; lagging projections refresh/replay from authority |
| Market quote for UI | Latest-value projection with source/time/generation | Bounded coalescing/drop policy, visible gap and freshness status |
| Closed strategy bars | Ordered by instrument/timeframe; warmup/continuity checked | Missing/late data blocks dependent exposure until explicit recovery |
| Scanner/backtest/report job | Bounded admission and cancellation; immutable input identity | Return overload/unavailable honestly; no blocking CPU work in critical feed/order callbacks |
| Provider read | Bounded retry/backoff within provider quotas where safe | Stale-if-error only with explicit age/source; no fabricated history |

Keep the critical synchronous execution path. Offload only measured noncritical consumers, with bounded staging before event-loop scheduling and at most one outstanding drain notification per staging buffer. Do not replace lock contention with unbounded tasks.

Define schema versioning at durable/transport boundaries, not for every internal function call. Preserve readable old durable events until an explicit tested migration removes that requirement. For critical malformed/failed venue observations, retain enough diagnostic evidence to reconcile and fail closed; a generic dead-letter queue is not a substitute for restoring the account book.

## B4. Startup and shutdown

Proposed startup gate: durable state replay → recover outstanding operation identities/reservations → complete broker reconciliation → feed continuity and warmup → permit new exposure. A usable socket alone is not READY.

Proposed shutdown sequence: refuse new exposure → invalidate recovery epochs → stop producer subscriptions → resolve/drain accepted critical work within an explicit policy → flush durable state → dispose consumers/executors/handles. Late callbacks must not restore readiness or publish into disposed consumers. Destruction of a UI client must not cancel a venue order whose outcome is unknown.

# C. Performance Report

## C1. Environment and measurements

Local environment: Darwin arm64; Python 3.13.5 in the existing virtual environment; Node v24.22.1. These measurements are not equivalent to the repository's Python 3.12 CI/container environment. Background verification may have competed for CPU. There was no controlled hardware isolation or live-feed load.

| Measurement | Workload | Observed result | Valid interpretation |
|---|---|---|---|
| Existing bus benchmark | 10,000 `OrderPlaced(order=None)` events, one list-appending subscriber | median 1.88 µs; p95 2.04 µs; max 1,302.79 µs; 10,000 received | Mechanical synchronous dispatch only; not order throughput or representative event processing |
| Existing order benchmark | 1,000 in-process submissions, no durable/HTTP/venue workload | median 16.8 µs; p95 24.9 µs; max 235.3 µs | **Rejected submissions**, not successful order latency |
| Production Parquet reader | RELIANCE 1m, selected 2026 partitions, real copied files | first call 74.560 ms; 30 repeats median 72.134 ms, p95 73.660 ms, max 82.507 ms | One-symbol local repeated-read baseline; first call is not an OS-cold read |

The bus workload is defined in [benchmarks/bench_bus_throughput.py:23](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/benchmarks/bench_bus_throughput.py#L23). No fabricated market bars were used as performance evidence. Test fixtures/mechanical events are not represented as market data.

The placeholder tick-parser benchmark and mocked parallel-fetcher benchmark were not used for throughput claims. No broker limit was exercised. No optimization or before/after speedup has been demonstrated.

## C2. Real historical-data profile

Input: 11 existing RELIANCE monthly partitions from the 2026 local lake, copied to an isolated temporary directory before calling the production reader. This avoids the reader's corruption-quarantine behavior touching the original lake.

- Total input bytes: 1,880,788.
- SHA-256 of concatenated file bytes in sorted path order: `e258432b786f2749cc975d619bae4a8a7a179b2b1386d4174c3d06fb13591f2a`.
- Query: symbol RELIANCE, 2026-01-01 through 2026-11-30 23:59:59, timeframe `1m`.
- Output: 77,808 rows; first timestamp 2026-01-01 09:15; last timestamp 2026-11-06 15:14.
- This describes the selected files, not the freshness or completeness of the entire lake.
- Original source fingerprints were unchanged afterward.
- Repeated-read p95 used nearest-rank index 28 of 30 sorted samples.

Ten profiled reads took 0.737 seconds, with 193,951 calls / 189,691 primitive calls:

| Profile entry | Time | Interpretation |
|---|---|---|
| `ParquetStorage.read` | 0.737 s cumulative | Whole measured read path |
| `market_session_mask` | 0.196 s cumulative | Session filtering is material in this workload |
| pandas `.dt.time` | 0.131 s own time | Time-object extraction inside filtering |
| 110 partition reads | 0.122 s cumulative | Eleven partitions per read |
| `_read_filtered` | 0.115 s cumulative | Nested within partition reads |
| `sort_values` | 0.103 s cumulative | Repeated ordering work |

These entries overlap and must not be summed. The evidence supports investigating session masking/conversion and ordering before assuming Parquet I/O or broker count is the bottleneck. It does not establish the fastest replacement.

## C3. Missing baseline and next measurement contract

Not measured: CPU saturation, peak/RSS memory, sustained tick rate, callback backlog, gateway fan-out latency, browser frame age/render responsiveness, successful durable order p50/p95/p99, venue latency, real scanner duration, indicator/backtest end-to-end latency, and full recovery duration.

Before performance implementation:

1. Record the actual operator workload: universe, timeframes, active strategies, subscribed instruments, UI clients, arrival bursts, and hardware. Current caps are limits, not observed usage.
2. Use authorized recorded feeds and existing real historical partitions with fingerprints. Label accelerated replay separately from real-time arrival; do not send stress traffic to brokers.
3. Measure independent stages: ingest → normalization → bus wait/callback → indicator/signal → risk/intent append → adapter dispatch → venue acknowledgement → durable outcome → UI delivery.
4. Record correctness alongside latency: submitted/accepted/rejected/unknown counts, fill identities, durable events, drops, gaps, backlog age, and shutdown leftovers.
5. Compare the same immutable workload before/after, including output parity, multiple repetitions, variability, memory, and tails. Define a success threshold only after measuring baseline noise and the operator's required latency; do not invent an SLO from a microbenchmark.

## C4. Corrected successful-submit baseline

After all verification batches finished, three fresh-process executions of `.venv/bin/python benchmarks/bench_order_path.py` each measured 1,000 successful offline simulated submissions:

| Run | Median | p95 | Maximum |
|---|---|---|---|
| 1 | 52.0 µs | 58.7 µs | 1,910.0 µs |
| 2 | 52.2 µs | 174.5 µs | 1,759.8 µs |
| 3 | 52.5 µs | 372.5 µs | 8,189.5 µs |

Each run verified 1,000 FILLED receipts, 1,000 filled cached orders, and aggregate position quantity 10,000 before printing timings. Inputs were a fixed test limit order, quantity 10 at price 100, with a fixed reference timestamp. These are test inputs, not historical observations or research results. Receipt validation, aggregate checks, construction, and cleanup are outside the timed `engine.submit` call; there is no separate warmup. The script's p95 selects sorted zero-based index 950 of 1,000.

There is no durable store, HTTP, or venue workload. These runs establish a new in-process successful-submit baseline; comparison with the former 16.8 µs rejection median would compare different operations, not demonstrate improvement or regression. Tail variability is substantial, and hardware/background OS activity was not isolated. No latency guarantee is inferred.

# D. Refactoring Report and Incremental Migration

## D1. Preserve versus consolidate

| Component pair / existing seam | Decision |
|---|---|
| Full runtime and data-only gateway runtime | Preserve separate lifecycles; share safe composition primitives, not an execution-capable session |
| Runtime event bus and gateway/browser stream | Preserve different reliability semantics; do not route money through lossy UI queues |
| Event-derived OMS and broker portfolio snapshot | Preserve authority versus read projection distinction |
| Live providers and historical providers | Preserve different latency, coverage and reconnect responsibilities |
| Domain / bulk / SQL resampling | Share the bucket policy and parity fixtures; keep specialized implementations where beneficial |
| Scanner and strategy indicator requests | Share parameter identity/warmup semantics; merge caches only after workload and invalidation evidence |
| Python backtest and two Vibe research workflows | Inventory feature differences, establish contracts/parity, then select the authoritative path per supported workflow |
| Existing durable event types | Do not delete replay compatibility types solely because they are no longer intake APIs |
| Existing capability/port abstractions | Reuse and strengthen contract tests; no new universal broker abstraction without a missing requirement |

There is one confirmed duplicated business rule with contradictory behavior: the intraday bucket grid. Distinct engines and projections are not automatically redundant. There is no evidence-backed deletion count or dependency reduction estimate yet.

## D2. Proposed sequence and acceptance gates

Each row is a separately reviewable increment, not one rewrite. Establish failing regressions first, retain existing public behavior except explicitly corrected defects, and obtain slice approval before edits.

| Increment | Scope | Exit evidence / rollback boundary |
|---|---|---|
| 0. Reproducible baseline | Source ownership for Vibe/bridge, repair baseline test, honest benchmark assertions | Clean-checkout full-stack build/test contract; no secrets/generated assets accidentally included; independent configuration review |
| 1. Order intent/state safety | Findings 1–5, one defect per change | Lost-response intent replay, concurrent pending reservations, partial-fill cancel/modify, restart trade identity, real reconciliation classifier tests; venue writes disabled during validation |
| 2. Feed/stream correctness | Findings 6–7 and critical-overflow policy | Stop/reconnect during blocked recovery cannot restore readiness; simultaneous frames preserved; shutdown leaves no pending readers |
| 3. Shared data/research semantics | Findings 8–13 | Matching timeframe/warmup, parameter identities, SQL/domain bucket parity, protective quantity conservation, truthful research output and chronology |
| 4. Ownership consolidation | Migrate only proven equivalent Vibe computations and repeated policy | Contract/UI parity, retained workflow capability inventory, no hidden broker logic moved into frontend |
| 5. Bounded noncritical work | Measured slow callbacks, job/executor admission and browser fan-out | Bounded memory/backlog; critical latency under recorded bursts; visible overload; no dropped critical observations |
| 6. Profile-led optimization | Session mask/sort, indicator reuse, batch historical access only when benchmark warrants | Same data/output correctness, statistically credible improvement, no tail-latency or memory regression |
| 7. Release verification | Browser workflows, recorded-feed end-to-end, crash/restart, deployment | One-operator paper workflow demonstrated; explicit approval before any live/broker exercise |

For code-only changes, rollback is to the preceding reviewed increment. For durable schema/state changes, first prove old/new replay compatibility and a tested migration/backup/restore path; reverting code alone may be unsafe. Do not roll back by deleting state, dropping unknown orders, weakening gates, or blindly resubmitting.

## D3. First implementation slice — 2026-12-07

This bounded delivery covers parts of roadmap stages 0 and 1, not their complete exit gates.

1. **Baseline repair:** pin temporary runtime storage in the failing test; add real-engine benchmark regressions before making successful fills mandatory. Preserve production path resolution and root isolation.
2. **Startup safety:** reproduce real quantity drift through the startup decision with the switch initially off/on; classify quantity differences HIGH and return a blocking decision independent of the prior switch state. Update the golden and metric tests for this intentional behavior change. Do not adopt or rewrite positions.
3. **Verification:** run the affected tests and expanded offline suites sequentially, check import boundaries and scoped lint, review the diff independently, then measure the repaired offline workload. Record results in E5.

No broker adapter, dependency, public API signature, database schema, event format, or frontend was changed. No performance optimization or dependency-removal saving is claimed. Vibe tracking/CI requires a separate source-ownership decision. The fill/cancel/modify race, pending exposure reservations, uncertain submission identity, restart resolver, feeds and research remain open.

# E. Verification Report

## E1. Pre-change commands and results

Commands ran from the repository root unless shown otherwise, using existing installed dependencies. Tests ran with the repository's temporary runtime-root bootstrap; no live-marked tests were selected.

```bash
.venv/bin/lint-imports --no-cache

.venv/bin/python -m pytest -c pyproject.toml \
  domain/tests execution/tests reactive/tests runtime/tests observability/tests \
  tests/test_import_boundaries.py tests/test_hermetic_runtime.py \
  -q -p no:cacheprovider -m 'not live' --timeout=30 --maxfail=10

.venv/bin/python -m pytest -c pyproject.toml \
  brokers/tests gateway/tests market_data/tests analytics/tests strategy/tests \
  replay/tests interfaces/tests application/tests config/tests httputil/tests \
  services/duckdb-analytics/tests \
  -q -p no:cacheprovider -m 'not live' --timeout=30 --maxfail=10

.venv/bin/python -m pytest -c pyproject.toml \
  trading/tests/execution/test_engine_risk_gaps.py \
  trading/tests/strategy/test_scanner_timeframe.py \
  trading/tests/strategy/test_strategy_scanner.py \
  trading/tests/replay/test_backtest_bracket_lots.py \
  -q -p no:cacheprovider -m 'not live' --timeout=30 --maxfail=5

.venv/bin/python -m pytest -c pyproject.toml \
  interfaces/tests/agent/test_store.py::test_the_default_path_is_the_runtime_root \
  -q -p no:cacheprovider -m 'not live' --timeout=30

(cd vibe-trading && npm run lint)
(cd vibe-trading && ./node_modules/.bin/tsx --test \
  backend/__tests__/gateway.test.ts \
  backend/__tests__/gateway.batch.test.ts \
  backend/__tests__/intradayOrders.test.ts \
  backend/__tests__/portfolio.test.ts \
  backend/__tests__/wsTickRelay.test.ts)
```

| Check | Actual outcome |
|---|---|
| Import contracts | 16 kept, 0 broken; 351 files / 1,438 dependencies analyzed |
| Python batch 1 | 782 passed, 1 warning, 15.56 s |
| Python batch 2 | 2,442 passed, 1 failed, 17 skipped, 1 deselected, 1 warning, 58.16 s |
| Focused trading tests | 70 passed, 1.40 s |
| Isolated failure reproduction | Same runtime-basename assertion failed, 0.17 s |
| Vibe `npm run lint` | `tsc --noEmit`, exit 0; this is typechecking, not a browser or lint-rule audit |
| Selected Vibe backend tests | 41 passed, 0 failed, 15.675 s; mocked integration boundaries |

Python total across the three nonoverlapping batches: **3,294 passed, 1 failed, 17 skipped, 1 deselected**. The isolated rerun repeats the same failure and is not a second distinct defect. Python warnings concerned Starlette's deprecated httpx TestClient integration.

These counts are not the full repository suite or a coverage percentage. In particular, most of `trading/tests` and other root suites were not run. Existing passing tests do not cover all the interleavings identified above.

## E2. Executed offline probes

| Probe | Observation | Limit |
|---|---|---|
| Two ACK-only orders under gross cap | Both ACK; two working orders; no positions; combined notional above cap | Production engine/risk with local non-venue fill source |
| Fill delivered during cancel callback | CANCELLED order filled quantity 0; position quantity 4 | Production execution/event APIs; deterministic interleaving, not a network/thread stress run |
| Fresh resolver with old/new trade rows | Delta 100 selected the already-durable old trade ID | Resolver component; complete restart composition not exercised |
| Late recovery success | DEGRADED changed to READY | Supervisor component; actual blocked I/O race still needs regression test |
| Prefilled data/control queue reads | Two completed gets, one selected frame, queues empty | Exact writer selection pattern, not a browser/WebSocket E2E |
| Domain versus DuckDB bucket | 09:15 versus 09:00 for M30/H1 at 09:20 | Timestamp-grid probe, not full aggregate parity |

These probes used local control/order test inputs, not live trading or invented market-performance evidence. They were one-off diagnostics, not newly committed tests.

### Minimal reproduction of the order-state probes

This uses the existing correlation test's request fixture and the production engine, with a fill source that cannot reach a venue. It does not boot a broker or open durable runtime state.

```python
import runpy
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from tradex_domain.enums import OrderStatus
from tradex_domain.events import OrderFilled
from tradex_domain.execution import Fill
from tradex_domain.order_factory import create_order
from tradex_domain.value_objects import CorrelationId, Quantity
from tradex_execution.engine import ExecutionEngine
from tradex_execution.risk import RiskManager
from tradex_reactive.bus import ReactiveBus

fixture = runpy.run_path("execution/tests/test_correlation_propagation.py")
request = replace(fixture["_req"]("audit-1"), quantity=Quantity(Decimal("10")))

class AckSource:
    reaches_venue = False
    position_projection_owned = False

    def __init__(self):
        self.sequence = 0

    def submit(self, request):
        self.sequence += 1
        return create_order(request, f"audit-{self.sequence}", status=OrderStatus.ACK), None

bus = ReactiveBus()
source = AckSource()
risk = RiskManager(max_gross_exposure=Decimal("1500"))
engine = ExecutionEngine(bus, source, risk_manager=risk, cash=Decimal("100000"))
risk.set_positions_provider(engine.cache.all_positions)
print(engine.submit(request).status)
print(engine.submit(replace(request, correlation_id=CorrelationId("audit-2"))).status)
print(len(engine.all_orders()), len(engine.cache.all_positions()))
engine.shutdown()
bus.dispose()

bus = ReactiveBus()
source = AckSource()
engine = ExecutionEngine(bus, source, cash=Decimal("100000"))
receipt = engine.submit(request)

def fill_during_cancel(order_id):
    bus.publish(OrderFilled(fill=Fill(
        order_id=order_id, instrument=request.instrument, side=request.side,
        quantity=Quantity(Decimal("4")), price=request.price,
        timestamp=datetime(2026, 11, 6, 4, 0, tzinfo=UTC), fill_id="audit-partial-1",
    )))

source.cancel = fill_during_cancel
engine.cancel(receipt.order_id)
print(engine.get_order(receipt.order_id).filled_quantity.value)
print(engine.cache.all_positions()[0].quantity.value)
engine.shutdown()
bus.dispose()
```

Observed outputs: `ACK`, `ACK`, `2 0`, then `0`, `4`.

## E3. Required regression and failure matrix

- Stable economic intent across response loss, timeout, process restart, explicit rejection, and confirmed success; a second client attempt cannot become a second venue order accidentally.
- Two concurrent working orders, modify quantity changes, partial fills, cancel rejection, and unknown venue outcomes conserve risk reservations.
- Fill/cancel/modify races preserve cumulative quantity and terminal-state legality in both live projection and durable replay.
- Old/new trade IDs across restart do not suppress new equal-lot fills; duplicate delivery changes neither cash nor positions.
- Unavailable/partial broker reads and failed adoption cannot authorize new exposure. The real quantity-drift classifier/startup decision is covered by the first implementation slice; broader reconciliation recovery remains unverified.
- Stop, disconnect, another reconnect, history failure, and shutdown during recovery invalidate stale completions and stale replay side effects.
- Simultaneous data/control availability, client disconnect, control overflow, stalled event loop, and subscriber exceptions have explicit outcomes and no orphan readers.
- Scanner mixed timeframes, insufficient warmup, repeated names with different parameters, ordering changes, and replay-time history bounds are deterministic.
- Domain/SQL/bulk bar labels and OHLCV match around session open and bucket seams; daily and holiday/calendar assumptions are explicit.
- Rejected, zero-fill, and partial protective exits preserve remaining protection; same-bar stop/target ambiguity uses an explicit model.
- Real-data-only research reports carry source and gaps; absent statistical validation stays absent, and signals cannot earn returns before execution.
- Browser golden paths and failures: propose → confirm → observed order, uncertain submission recovery, cancel, stale feed indicator, subscription acknowledgement, history gaps, and honest research unavailable states.

## E4. Checked safeguards and limitations

Checked safeguards worth retaining include mandatory mutation idempotency at the core route, risk/capability gates for brackets, durable intent/outcome handling, fill deduplication and ledger locking, append-before-publish on cancel/modify outcomes, data-only sessions with orders disabled, import boundaries, temporary runtime isolation, body-size limiting, bounded stream queues, and registered lifecycle handles. These strengths narrow the required work; they do not invalidate the specific defects above.

Review coverage combined repository inventory/dependency extraction with four bounded read-only reviews: OMS/risk/recovery, streaming/lifecycle, Vibe integration/research, and historical/scanner/backtest. Reported critical code paths and candidate findings were then checked directly; source-only findings remain labelled as such.

Whole-file review coverage included the historical storage/provider/window loader, scanner, strategy runtime/core engine/validator, Python backtest, analytics engine/registry/views/cache, domain timeframe/builder, feed supervisor, and gateway stream route. Larger composition, execution, Vibe services, deployment and interface files were examined by flow and focused ranges. This is not a claim that every one of the 366 source files or 341 local TypeScript files was manually read end to end.

**Not checked:** live broker behavior or authentication internals; credentials; production configuration/process state; exchange holiday completeness; whole-lake data quality; full test/coverage/lint/type suites for Python; every frontend route; a browser demo; frontend build/package deployment; Docker build/run; real feed/load/soak behavior; complete crash-durability and live/paper/backtest parity under all identified cases. Existing CI definitions were inspected, not executed as a complete deployment pipeline.

## E5. Post-change verification — first implementation slice

Tests used the existing Python 3.13.5 environment and temporary runtime isolation. Broad test batches ran sequentially; no live tests or services were enabled.

```bash
.venv/bin/python -m pytest -c pyproject.toml \
  domain/tests execution/tests reactive/tests runtime/tests observability/tests \
  trading/tests/execution trading/tests/runtime trading/tests/parity \
  tests/test_import_boundaries.py tests/test_hermetic_runtime.py \
  tests/test_bench_order_path.py \
  -q -p no:cacheprovider -m 'not live' --timeout=30 --maxfail=10 --tb=short

.venv/bin/python -m pytest -c pyproject.toml \
  brokers/tests gateway/tests market_data/tests analytics/tests strategy/tests \
  replay/tests interfaces/tests application/tests config/tests httputil/tests \
  services/duckdb-analytics/tests \
  -q -p no:cacheprovider -m 'not live' --timeout=30 --maxfail=10 --tb=short

.venv/bin/lint-imports --no-cache
.venv/bin/ruff check --no-cache \
  benchmarks/bench_order_path.py tests/test_bench_order_path.py \
  interfaces/tests/agent/test_store.py \
  execution/src/tradex_execution/reconciliation.py \
  runtime/src/tradex_runtime/startup.py \
  trading/tests/runtime/test_boot_reconcile_before_start.py \
  trading/tests/execution/test_c3_metrics.py
git diff --check
```

| Final check | Result |
|---|---|
| Expanded core, execution/runtime/parity and selected root tests | 2,455 passed, 24 xfailed, 10 xpassed; 58.61 s |
| Remaining package batch, including agent-store tests | 2,443 passed, 17 skipped, 1 deselected, 1 Starlette deprecation warning; 81.10 s |
| Targeted reconciliation/startup/golden run | 61 passed; overlaps the expanded batch and is not added to totals |
| Import contracts | 16 kept, 0 broken; 351 files / 1,438 dependencies |
| Scoped Ruff and `git diff --check` | Passed |
| Report validation | All local links resolve and line anchors are in range; numbered findings 1–16 preserved |

The two final broad batches are nonoverlapping: **4,898 passed, 0 failed, 24 xfailed, 10 xpassed, 17 skipped, 1 deselected**. Expected-failure markers and unexpected passes were not removed or reclassified. These are selected suites, not a complete repository/CI run. Python 3.12, browser, deployment, live connectivity, and the remaining fault cases were not validated.

Regression sources: [tests/test_bench_order_path.py](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/tests/test_bench_order_path.py), [trading/tests/runtime/test_boot_reconcile_before_start.py](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/runtime/test_boot_reconcile_before_start.py), and the repaired agent-store test in finding 16. The severity contract also updates [trading/tests/parity/goldens/recon_startup_drift.json](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/parity/goldens/recon_startup_drift.json) and [trading/tests/execution/test_c3_metrics.py](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/execution/test_c3_metrics.py).

The first expanded core run caught an existing metrics expectation for `low.position`; the corrected classifier emits `high.position`. That test now verifies one HIGH counter and no LOW counter. This was an intentional observable contract change, like the corrected golden, not a relaxed assertion.

An independent source reviewer accepted the seven-file implementation/test scope with no supported findings, conditional on the broader checks. The subsequent metrics assertion update was reviewed directly. No review covered the remaining modernization findings or authorized release.

Incremental implementation was authorized after the assessment. The next code slice is the fill/cancel/modify race: preserve the latest cumulative fills and terminal state without holding a lock across venue I/O, and verify durable replay. Separate approval is still required for service operations, live/broker exercises, source-ownership/CI changes, and publication. No live-trading readiness or performance improvement is asserted.
