**What this repo does:** TradeX v4 combines a historical market-data lake, strategy and scanner libraries, research interfaces, and a shared order/accounting engine for backtest, paper and live operation. Its user-facing research surfaces do not all use that engine. This audit assumes one operator, one host, one live execution writer, and a 500-stock research universe—not an exchange-scale service.

# Trading readiness: three acceptance gates

**Audit date:** 2026-12-09  
**Baseline:** working tree on `feat/intraday-edge-rebuild`, HEAD `f9bf8133b9f1cb3e7c8150602af1d206596b2c6d`. The tree was already dirty, including the lake routes and Vibe research services reviewed here, and another writer continued changing frontend/research surfaces during the audit. Findings describe the inspected working tree, not an immutable snapshot of that commit. Final checks revalidated the affected simulator/report anchors and corrected the Research Lab client observation; repeat the audit against a frozen snapshot before implementation sign-off.  
**Scope:** implementation audit and isolated offline probes. No production code, tests or configuration changed; no service started/restarted; no broker connected, order sent, dependency installed or commit created. This report is the only intended durable audit output.

## 1. Executive assessment

| Acceptance gate | Decision | Why |
|---|---|---|
| **Gate 1 — Research ready** | **NOT MET** | Reproduced future-data leakage, broken scanner clock wiring, calendar misalignment and gross-as-net trade metrics. Historical membership, complete-universe coverage and consistent costs are not established. |
| **Gate 2 — Paper trading ready** | **NOT MET; dependent on Gate 1** | Shared execution/accounting and recovery foundations exist. Source inspection found partial-fill and portfolio-risk defects. Recorded-session decision parity and live-feed qualification were not demonstrated. |
| **Gate 3 — Live-money ready** | **NOT QUALIFIED; dependent on Gates 1–2** | Startup checks, durable dispatch intent, UNKNOWN handling and cancellation safeguards exist. Admission races, non-replayable reconciliation and initial order-stream silence remain concerns. No venue or operational certification was performed. |

**Readiness evidence score: 4/10.** This is an assessment rubric, not a probability of financial loss: ten equally weighted domains receive 0 for a blocked contract, 0.5 for implemented components with incomplete/contradictory evidence, and 1 for demonstrated end-to-end acceptance. Data storage, screening, money accounting, execution, portfolio risk, replay/parity, statistical validation and operations each receive 0.5; causal timing and historical universe/action integrity receive 0. No domain receives full acceptance. A critical Gate 1 failure vetoes promotion regardless of the score.

**Recommendation:** preserve the shared engine and its working safeguards. First repair the research truth chain—data availability → historical eligibility → selection → execution → booked costs → metrics. Do not rewrite the platform or treat moving a simulator behind the core API as economic parity.

### Evidence language

- **Reproduced:** executed against existing recorded lake data or the existing offline tests.
- **Source-verified:** reachable behavior traced in implementation; not dynamically reproduced in this audit.
- **Unverified:** evidence needed for acceptance was not obtained. This does not mean every related test fails or the feature is absent.

## 2. Capability matrix

| Area | Current status and evidence | Acceptance gap | Priority |
|---|---|---|---|
| OHLCV storage | Parquet partitioning, timezone conversion, OHLC checks, atomic/fsynced writes. Recent 2.66m-row sample passed stated checks. F17. | Same-batch uniqueness, finite-value/missing-volume policy, full-history and exchange-calendar validation. | P0 |
| Historical time semantics | IST-naive storage conversion is explicit. | Aggregated future data and decision-minute leakage reproduced. F1–F2. | P0 |
| Universe and corporate actions | Current CSV universe; typed action store; optional canonical corporate-action application. | Dated membership, archived-symbol eligibility, immutable action provenance and adjustment convention are not wired into the audited research surfaces. F3. | P0/P1 |
| Canonical backtesting | Chart route explicitly wires risk, fees and slippage; real-data route/direct-engine tests pass. | Trade costs, partial remainders and multi-symbol sampling. F7–F9. | P0 |
| Lab / SQL simulations | Executable independent models; transport availability failures are exposed. | Different fees, fills, calendars and protection behavior. F2, F6, F10–F11. | P0 |
| Historical screener / Top N | SQL feature/ranking query returns real symbols. Domain scanner is independently reusable. | Clock wiring, full-universe eligibility, old-date loading, tie ordering and configurable logic. F2, F4–F5. | P1 |
| Strategy sizing / capital | Shared sizing policy and canonical cash ledger exist. | Identical mode configuration/equity inputs, short-margin realism, portfolio allocation and pending cash reservation need proof. F6, F9, F14. | P0/P2 |
| Multi-strategy risk | Order/rate/book-exposure limits, fresh-mark checks and strategy budgets exist. | Account-wide loss gate and atomic admission; distinct sector/correlation/open-risk/concurrent-position limits not present in the traced RiskConfig/manager path. F13–F14. | P0/P2 |
| Replay / parity | Durable event replay, idempotency, fee booking and several component parity suites exist. | Captured-session evidence, identical decisions and all-state comparison across actual modes. F15, F19. | P2 |
| Research statistics | Real train/optimize/test walk-forward library and derived promotion report exist. | No qualified strategy report produced here; saved-run “walk-forward” is curve slicing. F7–F8, F12. | P0/P3 |
| Reproducibility | Parameter hashes, report IDs and some output hashes exist. | Immutable input/config/code manifest; saved-run data hash is a row count. F18. | P1 |
| Broker integration | Shared single/bracket submission and runtime strategy injection traced. | Venue-observed lifecycle, reconnect, deduplication and reconciliation evidence. | P2/Gate 3 |
| Safety / operations | Kill switch, startup validation, feed monitoring, deployment and alert definitions exist. | Dispatch races, durable corrections, initial order-socket liveness, a relative runtime root that splits per-process state, and operational drills. F14–F16, F20. | P0/P2 |
| Performance | Actual local SQL timings measured below. | Full 500-stock pipeline, concurrent research/live isolation, latency distributions and sustained-memory behavior. | P4 |

## 3. Actual architecture and proposed convergence

### Inspected execution paths

```text
Historical providers → Parquet lake → domain/window providers
                                      ├─ chart backtest → BacktestEngine
                                      │                  → strategy/sizer
                                      │                  → ExecutionEngine
                                      │                  → simulated fills / OMS / cash / fees
                                      ├─ domain ScannerEngine → chart scanner route
                                      ├─ DuckDB intraday selection → SQL return arithmetic
                                      └─ daily lake bars → standalone lab / portfolio simulators

Vibe BacktestingLab → Express /api/backtest/simulate
                   → core /api/lake/simulate → standalone daily simulator
Vibe saved runs    → core /api/lake/simulate-portfolio → standalone portfolio simulator
                   → BFF report/validation formatting

Runtime strategy engine ─┐
Plain/bracket HTTP orders ├→ ExecutionEngine.submit
                         └→ risk / dispatch intent / fill source / OMS / ledger / event log
                                                                  ↑
Broker order updates → fill bridge ────────────────────────────────┘
Event log → recovery; venue snapshots → startup/periodic reconciliation
```

Verified edges: [frontend/pages/BacktestingLab.tsx:175][lab-ui], [backend/routes/backtestRoutes.ts:29][lab-route], [backend/services/coreClient.ts:875][lab-client], [backend/services/coreClient.ts:908][portfolio-client], [chart.py:221][chart-engine], [application/orders.py:242][orders], [runtime/startup.py:864][strategy-injection]. These links are relative labels within the Vibe or package trees, not claims that every frontend action was browser-tested.

Plain **and bracket** orders now call the engine. Older claims that brackets bypass risk must not be carried forward. Vibe also has a Compose profile; older claims that it is wholly outside deployment are stale. See [deploy/compose.yml:135][compose-vibe].

The inspected BFF has removed the Research Lab job surface at [vibe-trading/backend/routes/workspaceRoutes.ts:397][lab-jobs-removed]. An earlier observation that its frontend client methods remained was superseded by concurrent edits: the final check found those methods removed, while [vibe-trading/frontend/lib/api.ts:635][lab-jobs-client] still exposes the separate Backtesting Lab simulator. The canonical Python walk-forward library still exists; absence of the job surface does not mean absence of the library.

### Target, without a new framework

```text
Versioned real-data snapshot + dated universe/actions + explicit decision clock
  → availability-filtered indicators / scanner / stable Top N
  → existing strategy + sizing policy
  → existing execution/risk/accounting engine
      ├─ research: declared deterministic execution assumptions
      ├─ paper: live data + paper execution adapter
      └─ live: approved broker adapter
  → one timestamped portfolio ledger / itemized fees / round trips
  → canonical metrics + genuine OOS validation + immutable run manifest
```

Keep specialized vectorized screening. Replace or clearly segregate independent economic simulators rather than maintaining several implementations all labeled equivalent. Reuse the existing canonical metrics and validation producers after their upstream inputs are corrected. No architectural change is implemented by this report.

## 4. Ranked findings

### Must fix

### F1. A historical aggregate can contain prices after its requested cutoff

- **What this is:** Bulk-prefetched minute data supplies wider-timeframe history. **Reproduced; Gate 1/P0.**
- **Problem:** Resampling happens over the entire prefetched frame before filtering the aggregate's start timestamp. With IFCI on 2026-12-08, a noon D1 request returned close **56.83**, the observed **15:14** close; the minute close at noon was **57.04**. This is future information, not merely a timezone-label issue.
- **Fix:** Enforce observation availability before aggregation, and distinguish partial aggregates from completed bars. A completed-bar strategy must not receive the current incomplete daily bucket.
- **If skipped:** Historical indicators and selections can depend on the future. Evidence: [market_provider.py:184][bulk-filter], [market_provider.py:268][bulk-resample].

### F2. Historical selection can see a minute's close and enter at its open

- **What this is:** SQL intraday scanning and its companion backtest. **Reproduced feature leakage; source-verified fill timing; Gate 1/P0.**
- **Problem:** `tm <= scan_time` includes all OHLCV of the start-stamped decision minute. Validation rejects `entry_time < scan_time` but permits equality, and entry uses the first open. At 09:50, the 09:50 minute's close is not yet available. The real Dec 8 probe changed feature values when including that minute; the Top 3 membership happened to remain unchanged.
- **Fix:** Select only observations available at the declared decision instant; require execution no earlier than signal availability. Pin timestamp/start/end conventions, including wider bars, in the actual route tests.
- **If skipped:** A close-selected strategy can get a price from before its decision. Evidence: [lake_query.py:633][sql-cutoff], [lake_query.py:1095][sql-time-check], [lake_query.py:1265][sql-entry].

### F3. Historical eligibility and corporate-action provenance are not established

- **What this is:** Universe loading, archive policy and action data supplied to research. **Source-verified limitation; Gate 1/P0–P1.**
- **Problem:** Universe loading reads today's named CSV without an effective date; syncing can archive removed symbols on missing broker evidence. The action store is in-memory and its simple split-price ledger is undated. The canonical engine can apply supplied typed actions, but the chart constructor does not supply them. A pre-reconstitution or split-spanning run therefore lacks a proven historical eligibility/adjustment contract.
- **Fix:** Supply dated membership and verified action snapshots to the selected research path; retain delisted history as eligible on its historical dates. Declare raw versus adjusted price/accounting semantics and prevent double adjustment. Fail the qualified run when the required evidence is absent.
- **If skipped:** Survivorship and split/dividend effects can masquerade as strategy edge. Evidence: [domain/universe.py:72][universe], [universe_sync.py:139][archive], [universe_sync.py:177][archive-evidence], [corporate_actions.py:30][actions], [backtest.py:1233][apply-actions], [chart.py:268][chart-engine-return]. This is not a claim that corporate-action arithmetic is absent everywhere.

### F4. “501-stock universe” does not mean 501 stocks were historically evaluated

- **What this is:** Partition selection, coverage admission and post-selection execution eligibility. **Reproduced coverage; source-verified policy; Gate 1/P1.**
- **Problem:** The universe count is existing symbol directories; recent partitions are selected relative to today's clock. A 501-directory backtest admits days with only 125 symbols. Recent measured coverage was 60 symbols on Dec 7–9 and about 260 on Dec 1–4. Picks without future execution rows disappear through an inner join, after which remaining returns are reweighted. Old as-of requests can miss existing older partitions.
- **Fix:** Resolve the requested dated universe and interval first; require declared coverage or return an explicit non-qualified partial result. Freeze the selection before future data is inspected, retain missing-execution outcomes and do not silently redistribute their weights.
- **If skipped:** Different available subsets are reported as the same experiment, and future data availability influences the portfolio. Evidence: [lake_query.py:400][recent-files], [lake_query.py:1223][coverage], [lake_query.py:1251][trade-window], [lake_query.py:1394][sql-equity]. `has_gap` is present; the defect is accepting an economically altered run, not total absence of a warning.

### F5. The chart scanner is constructed without the clock it requires

- **What this is:** `/api/charts/scanner/run` and ScannerEngine history. **Reproduced; Gate 1/P1.**
- **Problem:** The route creates the engine without `as_of` and supplies no streamed bar to establish a clock. It returns HTTP 200 with no momentum results. On the same real prefetched data, an explicit IST-naive anchor produced a TCS match; an aware UTC anchor instead raised a naive/aware comparison error.
- **Fix:** Pass the intended decision clock and normalize it consistently with provider timestamps. Replace empty-result-permitting tests with a recorded-data positive control and a genuine no-match case.
- **If skipped:** A broken scanner looks like “no opportunities.” Evidence: [chart.py:1146][scanner-route], [scanner.py:257][scanner-anchor], [scanner.py:564][scanner-history], [scanner.py:607][scanner-compare], [test_chart_backtest.py:341][scanner-tests].

### F6. The research surfaces do not share a credible net-cost execution model

- **What this is:** SQL, daily-lab, portfolio-lab and canonical execution costs. **Source-verified; Gate 1/P0.**
- **Problem:** SQL subtracts a flat slippage fraction; lab simulators use scalar percentage costs; canonical execution uses product fee schedules. SQL has no quantity/cash/margin/risk ledger and fills stop thresholds without a gap-aware executable-price model. Canonical schedules are keyed only by product, not date/exchange/broker; IPFT is not an itemized field, stamp duty is computed without side selection, and constructor rate overrides are not consulted.
- **Fix:** Make qualified research use the shared fee/accounting contract and explicit execution assumptions. Validate dated Indian schedules against authoritative rate notices and real contract notes, including side, product, brokerage caps, GST base, STT, exchange, SEBI, stamp and applicable IPFT/other charges. Keep unsupported products refused.
- **If skipped:** “Net profitable” means different things in different screens. Evidence: [lake_query.py:1298][sql-exit], [lake_query.py:1353][sql-cost], [lake_simulator.py:929][lab-sim], [lake_simulator.py:474][portfolio-sim], [fees.py:102][fees-shape], [fees.py:149][fees-arithmetic], [fees.py:206][fee-schedules], [fees.py:259][fee-overrides]. Statutory rate accuracy was **not externally certified** in this audit; passing arithmetic tests does not certify the schedule.

### F7. Canonical trade “net P&L” omits booked fees

- **What this is:** Round trips feeding win rate, expectancy and profit factor. **Reproduced; Gate 1/P0.**
- **Problem:** The fill-to-trip converter sets costs to zero and net equal to gross. On 34 recorded RELIANCE daily bars, the engine booked **₹142.27** fees, while both closed trips reported **₹0.00** costs; aggregate reported gross and net were both **₹412.01**. An open short remained, so this audit does not allocate all run fees to those two closed trips.
- **Fix:** Carry actual booked fees into trade reconstruction and allocate them across completed/open position lifecycles; reconcile corporate-action effects too. Require trade/position/cash reconciliation before advertising net expectancy.
- **If skipped:** A fee-negative trade can be labeled a winner even when account equity correctly reflects its costs. Evidence: [backtest.py:1031][fill-records], [backtest.py:1756][trade-stats], [_round_trips.py:486][closed-trip].

### F8. Multi-symbol equity observations are annualized as if each were a time period

- **What this is:** Canonical portfolio return sampling. **Source-verified; Gate 1/P0.**
- **Problem:** Equity is appended for every instrument candle, but frequency comes from the first event's timeframe. Adding a non-traded instrument at the same timestamps changes the observation count without adding elapsed periods. A leading quote can also leave the default minute factor on daily data.
- **Fix:** Emit one timestamped portfolio observation per declared sampling interval, using all as-of marks. Reject ambiguous mixed frequencies or resample explicitly; test that adding an inactive symbol cannot change time-based metrics.
- **If skipped:** Sharpe, volatility and Calmar depend on stream composition rather than portfolio performance. Evidence: [backtest.py:1593][equity-events], [backtest.py:1701][annualization]. The ordinary single-instrument daily test does not cover this case.

### F9. Partial-fill chasing changes order identity and loses entry protection

- **What this is:** Canonical volume-capped remainder execution. **Source-verified; Gates 1–2/P0.**
- **Problem:** Remainders are new orders with new correlation IDs. Their legs are recovered only from pending protective exits, not ordinary bracketed entries; remainder-tagged fills also do not register a new bracket. Brokerage cap accrual is per order ID. An initial zero-fill ACK does not enter this fill-triggered remainder queue.
- **Fix:** Track outstanding quantity from placement and preserve the logical order's product, entry protection and fee identity. Distinguish an actual cancel/replace policy from later fills of the same order, and account for terminal outstanding quantity.
- **If skipped:** Later entry quantity can be unprotected, fee caps restart, and unfilled orders are modeled inconsistently. Evidence: [backtest.py:930][pending-legs], [backtest.py:1064][remainder-bracket], [backtest.py:1116][remainder-queue], [backtest.py:1534][remainder-submit], [fee_processor.py:62][fee-cap]. No invented liquidity fixture was created to exercise this branch.

### F10. The daily lab skips stops and targets on the final bar

- **What this is:** End-of-window handling in the standalone daily simulator. **Source-verified; Gate 1/P0.**
- **Problem:** Protection is checked only when `i < last_index`; any remaining position is then closed at the last close. A final bar that crosses a live stop but recovers before close ignores that stop.
- **Fix:** Evaluate existing protection on every executable bar before terminal liquidation. Preserve the declared stop-first policy when both thresholds are touched.
- **If skipped:** Choosing a different end date changes whether a protection rule exists. Evidence: [lake_simulator.py:1016][last-bar]. No real edge-case fixture was selected to quantify this defect here.

### F11. Portfolio simulation aligns rows, not trading dates

- **What this is:** `simulate_portfolio` combines trailing equal-length arrays under the first symbol's dates. **Reproduced; Gate 1/P0.**
- **Problem:** Signals are keyed by the displayed date, but fills and marks use positional offsets. Existing Nov–Dec IFCI/TCS data contained 25 versus 10 daily bars; all ten aligned rows had different dates. The first combined row labeled **Nov 25** used TCS's **Nov 2** price. The simulator still returned ten equity points.
- **Fix:** Join by actual session timestamp and define missing-bar eligibility before orders/marks. Do not forward-fill or invent bars; refuse an unsupported incomplete portfolio window.
- **If skipped:** Portfolio cash, prices, signals and timestamps describe different days. Evidence: [lake_simulator.py:500][portfolio-align], [lake_simulator.py:526][portfolio-exec], [lake_simulator.py:602][portfolio-mark].

### F12. Saved-run “walk-forward” is not train/select/test validation

- **What this is:** Vibe saved-run validation metadata. **Source-verified; Gate 1/P3, honesty correction before qualification.**
- **Problem:** Four segments of the already-computed equity curve are published under `validation.walk_forward`. No fold trains, selects parameters or reruns unseen data there. Nearby metadata explicitly says no walk-forward simulation ran. This is different from the genuine canonical walk-forward library.
- **Fix:** Label these as period breakdowns or return validation unavailable. Publish walk-forward only from the actual fold producer with train/test boundaries and parameter lineage.
- **If skipped:** A time-sliced in-sample result can be mistaken for evidence against overfitting. Evidence: [backtestData.ts:313][wf-slices], [backtestData.ts:480][wf-output], contrasted with [walk_forward.py:676][real-fold] and [validation.py:113][validation-producer].

### F13. Global loss limits become strategy-local on attributed books

- **What this is:** Portfolio daily-loss/drawdown admission. **Source-verified; Gates 2–3/P0.**
- **Problem:** The selected strategy budget replaces global limits, and an attributed request checks its own strategy's P&L bucket. Two strategies can each remain below the global loss amount while their combined loss exceeds it. The helper's `None` bucket filters unattributed positions rather than summing attributed positions, and the unattributed baseline is memory-only.
- **Fix:** Check a persisted account aggregate first, then additional strategy limits. Initialize/reset session baselines explicitly and retain them across restart.
- **If skipped:** Splitting trading across strategies can bypass the intended account loss ceiling. Evidence: [risk.py:198][risk-budget], [risk.py:875][risk-bucket], [risk.py:1034][risk-pnl], [risk.py:1111][risk-baseline]. Gross/net exposure checks do exist; this finding concerns the loss/drawdown boundary.

### F14. Admission is not atomic with exposure reservation or halting

- **What this is:** Concurrent orders before broker acknowledgement. **Source-verified race; Gates 2–3/P0.**
- **Problem:** Risk check precedes venue submission; OMS creation follows its return. The public submit path does not hold an admission lock across that boundary or call the explicit risk reservation API. Two callers can pass against the same free capacity. Cash checks also omit local pending commitments/fees. A kill-switch trip can occur after the intake check but before an unresolved dispatch appears in the cache.
- **Fix:** Atomically check-and-reserve exposure/cash before dispatch, transfer reservations on acknowledgement, and coordinate halt activation with unresolved dispatches. Preserve UNKNOWN reservations until authoritative resolution.
- **If skipped:** A single writer process with multiple caller threads can exceed limits or send an order after a halt has taken its cancellation snapshot. Evidence: [engine.py:683][admission], [engine.py:762][risk-call], [engine.py:890][venue-submit], [engine.py:1009][oms-after], [risk.py:269][risk-reserve], [risk.py:793][cash-check], [kill_switch.py:168][kill-trip]. This was not tested with real concurrent venue calls.

### F15. Periodic position adoption is outside replayable accounting

- **What this is:** Runtime reconciliation after startup. **Source-verified; Gates 2–3/P0.**
- **Problem:** The periodic monitor compares positions, then can adopt them directly into cache. It does not reconcile cash/orders as one accounting operation or persist a replayable correction before applying it. A manual venue position can therefore change the live book without the cash effect or recovery event that reproduces it. Failed evidence is logged, not a demonstrated admission halt in this path.
- **Fix:** Compare-and-halt on material drift or unavailable authoritative evidence by default. Any approved adoption must be an explicit durable accounting adjustment with orders, positions and funds reconciled together.
- **If skipped:** The running book and crash-recovered book can disagree. Evidence: [reconciliation_monitor.py:245][monitor-cycle], [reconciliation_monitor.py:659][monitor-compare], [engine.py:1699][adoption-door], [reconciliation.py:949][adoption-write], [recovery.py:293][recovery-fold]. Good startup reconciliation does not close the periodic path's gap.

### F16. An order stream that never delivered a frame never becomes stale

- **What this is:** Order-socket watchdog liveness. **Source-verified; Gates 2–3/P0.**
- **Problem:** Before its first frame, age is `None` and staleness is false; reset restores that state. Fresh quotes and successful startup snapshots do not prove that subsequent fills will be observable. Quiet but healthy order streams must also not be confused with failed subscriptions.
- **Fix:** Require bounded subscription/liveness proof, using acknowledgements/heartbeats or an authoritative REST check—not the occurrence of a trade. Include zero-frame startup and reconnect in readiness tests.
- **If skipped:** New exposure can be admitted while the order update channel has never worked. Evidence: [feed_monitor.py:412][watchdog], [feed_monitor.py:241][watchdog-gate]. Previously active silent streams are monitored; this is specifically the initial-silence case.

### Should fix before the relevant gate

### F17. Same-batch duplicates and missing-volume coercion weaken lake integrity

- **What this is:** Parquet upsert/normalization boundary. **Source-verified; Gate 1/P0 data qualification.**
- **Problem:** Upsert removes old rows matching incoming keys but concatenates the incoming batch without deduplicating it. Normalization converts absent/nonnumeric volume to zero and does not explicitly reject non-finite prices. These policies can conceal vendor defects or double-count a repeated row.
- **Fix:** Reject conflicting duplicate keys and define deterministic handling for identical repeats before writing. Refuse unavailable volume/non-finite values for qualified research rather than inventing observations; retain explicit rejection/coverage evidence.
- **If skipped:** Clean reads today do not guarantee clean subsequent ingestion. Evidence: [parquet_storage.py:398][upsert], [parquet_storage.py:503][normalize]. **No duplicates or invalid OHLCV were observed in the measured recent sample**; this is a boundary defect, not a claim of current sample contamination.

### F18. Saved-run provenance cannot reproduce the input experiment

- **What this is:** Vibe run cards and report metadata. **Source-verified; Gate 1/P1.**
- **Problem:** `load_data.result_hash` hashes the number of observations, not their contents. A seed/app version and output hashes do not identify the lake, membership, actions, fee schedule or execution policy. `elapsed_seconds` is hardcoded to 3.4 rather than measured.
- **Fix:** Record immutable content identifiers for actual inputs, source tree including dirty changes, strategy/scanner parameters, calendar/timezone, costs and execution settings. Measure elapsed time or leave it unavailable. Persist the manifest with the result.
- **If skipped:** Two different datasets of the same length appear equivalent, and performance metadata is misleading. Evidence: [backtestData.ts:369][run-provenance]. The audit's timings below were measured independently, not taken from this field.

### F19. Current parity and scanner tests are insufficient acceptance evidence

- **What this is:** The distinction between component tests and recorded-session qualification. **Source-verified coverage gap; Gates 1–2/P2.**
- **Problem:** The “recorded session” parity fixture is a hand-authored price sequence written through a real recorder. That is useful plumbing coverage, not captured venue provenance. The momentum scanner assertion accepts an empty result, and the Nifty scanner test skips on empty results; the selected run actually took that skip.
- **Fix:** Add immutable, provenance-bearing real captures; compare decisions and complete state at every event boundary, with controls that fail when the exercised path is removed. Require non-vacuous recorded-data scanner results. Keep unit/component tests, but label their scope honestly.
- **If skipped:** A green suite can coexist with a broken scanner and unqualified paper/live behavior. Evidence: [test_backtest_live_tape_parity.py:142][parity-fixture], [test_backtest_live_tape_parity.py:195][parity-recorder], [test_chart_backtest.py:341][scanner-tests]. Synthetic market-fixture suites were not executed or extended in this audit.

### F20. A relative runtime root is accepted and forks per-process state

- **What this is:** The runtime directory resolver and the operator env file. **Source-verified; Gate 3/P1, and a live-writer safety concern.**
- **Problem:** `default_runtime_dir()` trusts `TRADEX_RUNTIME_DIR` verbatim, so a relative value makes the runtime root depend on the current directory again, which is the defect that resolver was written to remove. The operator's `.env.local` holds exactly that value, `TRADEX_RUNTIME_DIR=./runtime`, and the lake route copies the file into the process environment at runtime. Broker token state, the single-writer lock and the runtime caches then land in different places for two processes started from different directories, and the single-writer guard stops being a process wide guarantee.
- **Fix:** Resolve the runtime root to an absolute path, or reject a relative `TRADEX_RUNTIME_DIR` loudly at boot, in the config and domain layer rather than trusting the operator file. Correct the operator env file to an absolute path. Make the repository root conftest apply to the `trading/` test subtree, so the session pin and the runtime tree guard actually run there.
- **If skipped:** Two live processes can hold the same account believing each holds the only writer lock, and token state can be read from a different directory than the one it was written to. Evidence: [paths.py:47][default_runtime_dir], [lake_query.py:126][env-local-loader], [conftest.py:128][session-pin]. Measured 2026-12-09: the variable read `None` for the first tests of a `trading/tests` run and `./runtime` afterwards, and two runtime lock path assertions failed only when the interface tests ran first in the same process.

These are 20 prioritized findings. Other observations are recorded as scope limitations below, not promoted into an unverified long-tail defect list.

## 5. End-to-end Nifty 500 → 09:50 → Top 3 verification

| Stage | What was actually traced/executed | Verdict |
|---|---|---|
| Historical Nifty 500 membership | Current CSV/directory discovery, not dated membership. | **Fail qualification.** |
| 500-stock observation coverage | 501 directories; only 60 symbols on Dec 8. | **Fail the requested full-universe run.** |
| 09:50 features | Real lake SQL; previous-day lag/SMA and preceding-volume windows exist, but the current minute is included. | **Fail causal cutoff.** |
| Rank / Top 3 | Dec 8 returned IFCI, INTELLECT, HINDPETRO. SQL order clauses lack a final symbol tie-break. | **Works for this input; deterministic ties unproved.** |
| Independent screener logic | Domain scanner ranks matched-condition share, accepts any matched condition, sorts score then symbol. Definition has rank/limit fields, not a general Boolean expression tree. | **Partial:** no demonstrated configurable AND/OR + arbitrary ranking contract across the surfaces. |
| Strategy after selection | SQL path applies fixed direction/stop/target arithmetic; no selected strategy engine is invoked. | **Missing requested strategy handoff.** |
| Sizing / portfolio risk | SQL equal-weights surviving trade returns; initial equity hardcoded at 100,000. | **Not a capital/risk-constrained portfolio.** |
| Execution | First execution-window open; threshold stop/target; fallback last available close. | **Not OMS/partial-fill/market-depth simulation.** |
| Costs | Flat slippage deduction, not itemized Indian fees. | **Fail net-P&L qualification.** |
| Square-off | Requested 15:15; common recorded tail ends at 15:14. | **No proof of an executable 15:15 close.** |
| Analytics / reproducibility | Curve and summary returned; only last 25 trade rows in response; no complete immutable experiment manifest. | **Partial, not auditable end to end.** |

Source anchors: [lake_query.py:580][rank-order], [lake_query.py:620][sql-lags], [lake_query.py:1387][sql-capital], [lake_query.py:1487][sql-trade-tail], [scanner.py:403][scanner-run], [scanner.py:678][scanner-score].

**Conclusion:** selection and a return model execute, but the requested full workflow does not. A transport-success response is not evidence of a complete research-to-trade pipeline. Universe eligibility must be applied **before** ranking, never as a post-hoc filter on existing picks.

## 6. Zero-parity report

“Zero parity” should mean identical decisions and state under identical normalized observations, configuration, clocks and fills—not identical real-world execution prices under different market conditions.

| Contract | Evidence obtained | Still required |
|---|---|---|
| Chart route vs canonical engine | Existing real-lake tests compare fills, curve, fees and metrics; passed. | Independent economic correctness; not just agreement between two callers. |
| Strategy submission reuse | Runtime injects `engine.submit`; HTTP single/bracket routes use it too. | Same strategy/scanner versions, clocks, availability and sizing inputs in each mode. |
| Economic accounting | Decimal fees and per-order cap accrual; durable fee amounts consumed by recovery. | Correct trade attribution of costs, partial-order identity and cash/exposure reservations. |
| Replay determinism | Ordered recovery and duplicate-fill handling source-inspected. | Repeated captured-session replay equality, including corrected positions/cash, pending orders, risk baselines and restart points. |
| Simulated vs paper bar-grid parity | Existing suite inspected; hand-authored tape, common simulated bar-grid assumptions. | Real captured observations/fills and actual mode adapters; no claim of a fresh passing suite. |
| Live mode | Adapter/runtime seams source-inspected. | Authorized venue evidence: ACK, partials, reject, modify, cancel, late fill, timeout UNKNOWN and reconnect. |

Mode differences requiring explicit alignment include startup's dynamic cash source versus backtest opening-capital sizing, configurable runtime fill reference, short-selling policy, market-data availability and the independent lab/SQL engines. See [startup.py:840][sizing-mode], [chart.py:251][chart-short]. No all-mode, all-decision zero-parity certificate is issued.

## 7. Strategy validation report

**No strategy is promoted by this audit.** The five-day SQL output is a diagnostic execution result, not an edge study or an out-of-sample validation.

Implemented canonical research primitives deserve preservation:

- `_fold` optimizes on training data, separately runs train and OOS inputs, carries warmup/embargo, and wraps failed folds instead of silently dropping them: [walk_forward.py:596][oos-partition], [walk_forward.py:676][real-fold].
- The report producer uses concatenated OOS equity, pairs trades per instrument, requires a supplied cost-stress run and grid statistics, and can persist the report: [validation.py:273][validation-required], [validation.py:304][validation-build].
- Promotion verdicts are derived from six metric fields rather than accepted as constructor assertions: [validation_report.py:155][promotion-criteria], [validation_report.py:222][promotion-derived].

| Existing promotion criterion | Threshold | This audit's result |
|---|---:|---|
| Concatenated OOS Sharpe | ≥ 1.0 | Not evaluated on a qualified strategy run. |
| OOS round trips | ≥ 100 | Not established. |
| OOS calendar span | ≥ 90 days | Not established; span is not continuous OOS coverage. |
| Net OOS P&L at 2× modeled costs | > 0 | Not established; verify that stressed rates actually affect the engine, given ignored fee constructor overrides. |
| Deflated Sharpe | ≥ 0.0 | Not established from a complete trial history. |
| Parameter-stability share | ≥ 0.60 | Not established from a qualified grid search. |

Before using these thresholds, fix upstream data/cost/sampling defects and validate the fold execution policy, including warmup positions, embargo trades, overlapping test windows and multi-instrument sampling. The inspected fold runs the warmup/gap through the callback; trimming its equity later is not by itself proof that warmup cannot influence scored holdings. That behavior was not independently certified here.

Metric boundaries: canonical equity is fee-aware but canonical trip net metrics are not (F7); SQL and saved-run Sharpe formulas also differ from the canonical arithmetic-return definition. SQL uses annualized compounded return in its numerator and a sentinel profit factor of 99 with no losses. Treat cross-screen statistics as unqualified until reconciled to an independent ledger and timestamped return series. See [lake_query.py:1416][sql-metrics], [backtestData.ts:286][saved-metrics].

## 8. Executed evidence and performance report

All market probes used existing recorded bars. No prices, volumes, timestamps, corporate actions or market-event labels were invented. Local TestClient calls were in-process, with temporary runtime paths; they did not start a service. Pure fee arithmetic tests were also run.

### Tests

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest \
  trading/tests/interface/test_chart_backtest.py \
  trading/tests/execution/test_fees_pricing.py \
  trading/tests/execution/test_fee_rounding_mode.py \
  -q -rs -p no:cacheprovider -m 'not live'
```

**Latest run: 31 passed, 1 skipped in 10.24 seconds.** The skip was `test_chart_backtest.py:357`: “no symbol matched (thin datalake).” Earlier execution of the same selected files took 8.74 seconds with the same counts. Neither run was the full suite, a current CI run, statutory fee certification or paper/live parity qualification.

### Lake inventory and measured integrity

| Measurement | Observed |
|---|---:|
| Parquet files under active OHLCV partitions | 27,129 |
| Bytes | 4,868,803,913 |
| Symbol directories | 501 |
| Partition-month range | 2022-01 through 2026-12 |
| Recent sample | 761 files; 2,657,791 bars; 501 symbols |
| Recent sample timestamp range | 2026-11-02 09:15 to 2026-12-09 14:03, IST-naive |
| Missing/non-finite OHLC or missing volume | 0 |
| Nonpositive/bad OHLC ordering or negative volume | 0 |
| Duplicate `(symbol, timestamp)` keys | 0 |
| Outside 09:15–15:30 / weekend rows | 0 / 0 |
| Recent integrity-query wall time | 0.461 s |

This is structural evidence over November/December, not a five-year validation, vendor reconciliation or corporate-adjustment audit. Weekday/time checks are not a holiday/special-session calendar oracle.

| Date | Symbols observed | Bars | Last bar stamp |
|---|---:|---:|---|
| Dec 9 | 60 | 17,340 | 14:03 |
| Dec 8 | 60 | 21,600 | 15:14 |
| Dec 7 | 60 | 21,600 | 15:14 |
| Dec 4 | 260 | 93,600 | 15:14 |
| Dec 3 | 260 | 93,600 | 15:14 |
| Dec 2 | 261 | 93,975 | 15:29 |
| Dec 1 | 260 | 93,600 | 15:14 |

### Actual local timings

Host: darwin arm64, existing Python 3.13 environment, single process/operator. OS/page caches were not reset. These are single observations, not p50/p95/p99 estimates. Peak RSS is cumulative process high-water usage, not incremental memory per call.

| Workload | Parameters/result | Wall / CPU | Process peak RSS |
|---|---|---:|---:|
| Historical SQL Top 3 | as-of Dec 8, scan 09:50, max picks 3; IFCI / INTELLECT / HINDPETRO; `has_gap=true` | 1.929 s / 2.313 s | 1,114,652,672 bytes |
| SQL screener backtest | 5 days, Top 3, 09:50 scan, 09:51 entry, 15:15 exit, SL 1%, target 2%, slippage 10 bps | 0.838 s / 2.376 s | 1,440,333,824 bytes |

The backtest actually evaluated **Nov 30–Dec 4**, five signal days and 15 modeled trades, because later coverage did not qualify. It returned final equity **100,369.06** on its hardcoded 100,000, reported return **0.0037**, Sharpe **1.151**, win rate **0.4667**, profit factor **1.13**, and `has_gap=true`. These are outputs of the flawed model described above, **not endorsed performance**. In particular, neither benchmark demonstrates a complete 500-stock strategy/execution/risk pipeline.

### Reproduction details for decisive probes

| Probe | Input / procedure | Observation |
|---|---|---|
| Aggregate availability | `BulkPrefetchMarketProvider(['IFCI'], Dec 8 00:00, Dec 8 15:30)`; request D1 through noon; compare unchanged M1 prefix and full day | 360 full M1 bars; 166 through noon; noon close 57.04; D1 close 56.83 equaled 15:14 close. |
| Decision minute | Existing production SQL CTE on Dec 8; compare inclusive 09:49 and 09:50 cutoffs | IFCI scan close 57.10 → 56.95; INTELLECT 589.80 → 587.50; HINDPETRO 388.65 → 388.80. Same three members in this probe. |
| Scanner clock | Same real RELIANCE/TCS prefetch; no engine anchor vs explicit current IST-naive anchor; actual chart route through TestClient | No anchor/route: empty. Explicit anchor: TCS score 1.0, close 2555. UTC-aware anchor: TypeError at scanner.py:609. |
| Portfolio calendar | Unmodified IFCI/TCS D1 histories, Nov 1–Dec 8; call `simulate_portfolio` with fast 2/slow 5 | 25 vs 10 bars; all ten positional pairs on different dates; ten equity points still returned. |
| Trip costs | Existing test's RELIANCE window and independent `_engine_with_costs(100000)` / SMA strategy helpers | 34 bars, two closed trips, ₹142.27 booked fees, zero costs on both trips, reported gross=net=₹412.01; remaining position −77 shares. |

The initial aggregate probe selected TCS on Dec 8 and hit an empty-series indexing error; it established nothing. It was replaced with IFCI, whose raw-day coverage had already been observed. An initial scanner probe using UTC awareness failed as noted; only the normalized positive control demonstrates the clock omission. Failed exploratory SQL aliases were corrected before measurement. No failing probe is counted as a passing check.

### Performance work still needed

Measure a fixed, qualified real-data 500-symbol snapshot: cold/warm ingestion reads, multi-timeframe scan, deterministic ranking, portfolio backtest, grid search and genuine walk-forward. Record per-stage wall/CPU/RSS, at least 30 repeated scan measurements for percentiles, and concurrent research impact on the execution/feed path. Start with profiling and bounded data windows; do not introduce distributed compute from these two SQL timings.

## 9. Dependency-aware roadmap

Effort bands below are planning estimates in focused engineer-days, not commitments. They include regression evidence, not waiting time for vendor data or market sessions; parallel work does not remove acceptance dependencies.

| Order | Slice / ownership | Depends on | Exit artifact | Estimate |
|---|---|---|---|---:|
| **P0-A** | Data + research: availability clocks, closed bars, calendar joins, full coverage; F1–F4, F11, F17 | Freeze the real input snapshot and timestamp contract | Recorded-data regression bundle and coverage ledger; no fabricated repair bars | 4–8 |
| **P0-B** | Execution + analytics: dated fee contract, trade costs, portfolio sampling, remainder/protection rules; F6–F10 | P0-A contract; authoritative fee/action evidence | Independent cash/position/trade reconciliation and executable edge-case regressions | 6–12 |
| **P1** | Research: scanner clock and logic, PIT universe/actions, Top N tie policy, real strategy handoff, input manifests; F3–F5, F18 | P0-A/B | Full historical 09:50 → Top 3 → canonical-engine run, reproducible from manifest | 5–10, plus data acquisition |
| **Gate 1 review** | Research + independent QA | Above | Signed evidence pack satisfying every Gate 1 item below | 1–2 |
| **P2** | Runtime + execution: account risk, atomic admission, durable reconciliation, liveness and captured-session parity; F9, F13–F16, F19 | Stable money/clock contracts; no paper promotion before Gate 1 | Repeated replay, concurrency/restart evidence and paper soak report | 6–12, plus capture/soak time |
| **P3** | Analytics + research: genuine validation and one metrics contract; F12 plus statistical checks | Qualified inputs/execution; validation required for candidate promotion | Canonical OOS/cost-stress/grid report with full trial history | 3–6 |
| **Gate 2 review** | Runtime + independent QA | Gate 1, P2 and candidate validation | Paper qualification record; zero unexplained decision/state differences | 1–2 plus required sessions |
| **P4** | Platform + QA: benchmark and optimize measured bottlenecks, advanced ranking/risk models | Correctness gates; fixed workloads | Reproducible 500-symbol performance report and resource envelope | 3–6 initially |
| **Gate 3 review** | Broker + operations + user | Gates 1–2; explicit separate live authorization | Venue/incident/restore evidence and bounded rollout approval | Market-dependent; not estimable from source |

Priority is not permission to operate. Safety findings should prevent promotion now; repair work can proceed independently where contracts are stable. An advanced correlation model, optimizer or faster scanner must not delay money correctness. Renaming false validation output and removing manufactured elapsed time are small honesty corrections, not reasons to build another framework.

## 10. Measurable definitions of done

The following are **proposed acceptance thresholds**, not claimed results or already approved service-level objectives.

### Gate 1 — Research ready

All required:

1. **Immutable inputs:** every qualified run records dataset file/content hashes, dated universe membership, action/adjustment version, source-tree identity including local diff, strategy/scanner parameters, calendar, timezone, cost schedule and execution configuration. Repeating it three times yields identical selections, fills, ledger and metrics.
2. **Historical data:** the entire declared research window has zero duplicate keys, invalid/non-finite OHLCV or unclassified missing observations. Every expected instrument/session/minute is either observed or explicitly excluded under an eligibility rule fixed before selection. A claimed Nifty 500 run covers the historically eligible index—not today's directory count.
3. **No look-ahead:** recorded-prefix and full-dataset evaluations produce identical decisions through the prefix cutoff. Future bars and actions cannot affect earlier decisions; incomplete aggregates are never passed off as completed bars. Signals never fill before their availability time.
4. **No survivorship:** additions, removals, delistings and symbol/ISIN changes are reconstructed from dated evidence. Split/dividend cases reconcile both raw prices and holdings/cash without double adjustment. Missing source evidence blocks qualification.
5. **Historical screening:** fixed 09:50 cases demonstrate requested AND/OR logic, multi-timeframe availability and rank definitions. Ties have a stable final key. Top 3 is selected before any future execution-data check. The independent scanner and integrated run agree on eligible symbols and decisions.
6. **Reliable execution:** real captured cases cover next-open entry, gap stops, same-bar threshold ambiguity, terminal-bar protection, partial/zero fills and rejects. State unsupported microstructure assumptions explicitly; missing real fixtures remain an open gate item, not invented data.
7. **Money correctness:** itemized charges agree with the approved dated schedule/contract-note oracle to its rounding unit. Closed/open trade fees, realized/unrealized P&L, cash and total equity reconcile with zero unexplained difference. Short/margin modes are either verified or refused.
8. **Complete pipeline:** one qualified historical Nifty 500 → 09:50 → Top 3 → declared strategy → sizing/risk → execution → exit/square-off → analytics run produces a complete event/trade record, not just a summary.
9. **Independent evidence:** blocking tests actually exercise these paths and fail when the protected behavior is removed; unavailable data is not converted into a passing test or a qualifying skip. No strategy is promoted from curve slicing.

### Gate 2 — Paper trading ready

Gate 1 must be accepted first. Then:

1. Replay the same provenance-bearing real observations/fills three times with exact normalized decision/order-intent sequences and exact Decimal book/cash/fee/risk state after every event boundary. Define only legitimate ID/transport metadata normalization; do not remove economic timestamps.
2. Compare backtest, paper and live-adapter replay with identical strategy/scanner/sizer configuration and clocks. Distinguish decision parity from execution differences and attribute every execution difference to an explicit model or observed venue event.
3. Demonstrate partial fills, cancel/modify races, rejects, duplicate/out-of-order reports and zero-fill ACKs using real captures. Every outstanding quantity and fee cap is conserved.
4. Prove account-wide and strategy limits simultaneously. Barrier-controlled concurrent submissions cannot exceed reserved cash/exposure; halt races cannot dispatch untracked orders. Test reductions and emergency policy separately from new exposure.
5. Recover across pre-dispatch, ambiguous dispatch, ACK, partial fill, cancellation and reconciliation adjustment boundaries with identical durable state and no duplicate order intent. A restart cannot reset the loss budget or invent available cash.
6. Prove quote **and order** channel readiness, including zero-frame startup, disconnect, reconnect and stale/missing symbols. Proposed liveness proof deadline: 30 seconds or a stricter broker-supported contract; do not infer it from quote freshness alone.
7. Complete at least five consecutive representative market-session paper runs with zero unexplained position/order/cash differences and zero unreconciled end-of-session exposure. Record actual latency/slippage and missing-data incidents; five sessions do not replace the failure-case corpus.

### Gate 3 — Live-money ready

Gates 1–2 must be accepted, and the user must separately authorize venue exercises. Then:

1. Validate the intended broker/account/product capabilities with venue-observed receipts, fills, cancels and contract notes. Include timeout-after-send, partial-fill/cancel and reconnect resolution; zero duplicate venue orders on retry.
2. Reconcile orders, positions and funds before admission, periodically during operation and at close. Every material drift/unavailable snapshot blocks new exposure until resolved by an auditable operator-approved action.
3. Demonstrate kill-switch intake freeze and all outstanding cancellation outcomes, including an in-flight dispatch. Demonstrate a separate approved emergency flatten/manual-broker procedure; the present kill switch cancels orders but does not flatten positions.
4. Exercise process loss, lost acknowledgement, unavailable broker, stale feeds, persistence failure, restore from backup and restart. Preserve economic state and idempotency; no unexplained balance reset or UNKNOWN silently reclassified as rejection.
5. Prove monitoring and delivery—not only configuration—for loss/exposure, stale channels, UNKNOWN orders, reconciliation failures, durable-write failure and process health. Proposed critical-alert delivery target: within 60 seconds; measure and approve it before rollout.
6. Sign an operational runbook with operator responsibilities, loss/exposure limits, recovery and rollback criteria. Begin only with explicitly approved bounded capital/order size; expand after reviewed live evidence, not automatically on a green test suite.

## 11. Method, evidence limits and final verdict

The audit mapped package/deployment entry points and traced the highest-risk research, money and safety paths. Three independent read-only lanes returned usable data, canonical-engine and execution-safety reviews; their promoted findings were checked against source by the main reviewer. A fourth lab lane returned an unusable fragment, so that scope was completed inline rather than represented as an independent review. No agent authored implementation changes.

This is a focused cross-system audit, not a claim that every file was read. No browser walkthrough, full test suite, current CI verification, external statutory-rate review, complete five-year vendor comparison, market-session paper run or authorized live venue exercise occurred. No synthetic market fixtures were created; existing synthetic parity suites were inspected, not run. No strategy/grid/WFO campaign was run against a qualified immutable dataset. Auth/secret internals, unrelated UI features and exchange-scale load are outside this audit's acceptance evidence.

Other unqualified boundaries include sector/correlation/open-risk controls, short borrow/margin, order-book spread/impact calibration, special-session calendar behavior, strategy warmup-position policy and emergency liquidation. These require explicit evidence or exclusion from the approved operating scope—not blanket claims that interfaces prove support.

**Verdict:** fix Gate 1's temporal, historical-selection and net-money correctness first; preserve the existing canonical engine and safety infrastructure while closing their concrete defects. **Do not qualify paper readiness yet, and do not approve live money from the current evidence.**

**Not checked:** real broker outcomes, live feeds, production alert delivery/restore drills, full-history corporate-action and membership correctness, complete all-mode parity, all strategies, full UI behavior and sustained 500-stock end-to-end load.

## Source links

[lab-ui]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/frontend/pages/BacktestingLab.tsx#L175
[lab-route]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/routes/backtestRoutes.ts#L29
[lab-client]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/coreClient.ts#L875
[portfolio-client]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/coreClient.ts#L908
[chart-engine]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/chart.py#L221
[orders]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/application/src/tradex_application/orders.py#L242
[strategy-injection]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/startup.py#L864
[compose-vibe]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/deploy/compose.yml#L135
[lab-jobs-client]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/frontend/lib/api.ts#L635
[lab-jobs-removed]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/routes/workspaceRoutes.ts#L397
[bulk-filter]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/market_provider.py#L184
[bulk-resample]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/market_provider.py#L268
[sql-cutoff]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L633
[sql-time-check]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1095
[sql-entry]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1265
[universe]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/domain/src/tradex_domain/universe.py#L72
[archive]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/universe_sync.py#L139
[archive-evidence]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/universe_sync.py#L177
[actions]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/corporate_actions.py#L30
[apply-actions]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1233
[chart-engine-return]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/chart.py#L268
[recent-files]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L400
[coverage]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1223
[trade-window]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1251
[sql-equity]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1394
[scanner-route]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/chart.py#L1146
[scanner-anchor]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L257
[scanner-history]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L564
[scanner-compare]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L607
[scanner-tests]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/interface/test_chart_backtest.py#L341
[sql-exit]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1298
[sql-cost]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1353
[lab-sim]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L929
[portfolio-sim]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L474
[fees-shape]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/fees.py#L102
[fees-arithmetic]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/fees.py#L149
[fee-schedules]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/fees.py#L206
[fee-overrides]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/fees.py#L259
[fill-records]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1031
[trade-stats]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1756
[closed-trip]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/analytics/src/tradex_analytics/_round_trips.py#L486
[equity-events]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1593
[annualization]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1701
[pending-legs]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L930
[remainder-bracket]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1064
[remainder-queue]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1116
[remainder-submit]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/backtest.py#L1534
[fee-cap]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/fee_processor.py#L62
[last-bar]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L1016
[portfolio-align]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L500
[portfolio-exec]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L526
[portfolio-mark]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L602
[wf-slices]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestData.ts#L313
[wf-output]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestData.ts#L480
[real-fold]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/walk_forward.py#L676
[validation-producer]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/validation.py#L113
[risk-budget]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L198
[risk-bucket]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L875
[risk-pnl]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L1034
[risk-baseline]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L1111
[admission]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L683
[risk-call]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L762
[venue-submit]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L890
[oms-after]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L1009
[risk-reserve]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L269
[cash-check]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/risk.py#L793
[kill-trip]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/kill_switch.py#L168
[monitor-cycle]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/reconciliation_monitor.py#L245
[monitor-compare]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/reconciliation_monitor.py#L659
[adoption-door]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/engine.py#L1699
[adoption-write]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/reconciliation.py#L949
[recovery-fold]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/execution/src/tradex_execution/recovery.py#L293
[watchdog]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/feed_monitor.py#L412
[watchdog-gate]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/feed_monitor.py#L241
[upsert]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/parquet_storage.py#L398
[normalize]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/market_data/src/tradex_market_data/parquet_storage.py#L503
[run-provenance]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestData.ts#L369
[parity-fixture]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/parity/test_backtest_live_tape_parity.py#L142
[parity-recorder]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/trading/tests/parity/test_backtest_live_tape_parity.py#L195
[rank-order]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L580
[sql-lags]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L620
[sql-capital]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1387
[sql-trade-tail]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1487
[scanner-run]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L403
[scanner-score]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/strategy/src/tradex_strategy/core/scanner.py#L678
[sizing-mode]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/runtime/src/tradex_runtime/startup.py#L840
[chart-short]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/chart.py#L251
[oos-partition]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/walk_forward.py#L596
[validation-required]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/validation.py#L273
[validation-build]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/replay/src/tradex_replay/validation.py#L304
[promotion-criteria]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/analytics/src/tradex_analytics/validation_report.py#L155
[promotion-derived]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/analytics/src/tradex_analytics/validation_report.py#L222
[sql-metrics]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/interfaces/src/tradex_interfaces/routes/lake_query.py#L1416
[saved-metrics]: file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/vibe-trading/backend/services/backtestData.ts#L286
