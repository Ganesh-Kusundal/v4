# TradeX v4 Target Architecture and Multi-Agent Engineering Execution Blueprint

**Date:** 2026-12-09  
**Status:** PROPOSED, awaiting architecture, contract and execution approval  
**Goal:** Converge research, paper and live operation around the existing strategy, execution and accounting components without replacing working infrastructure.  
**Architecture:** Retain the modular Python platform, Parquet/DuckDB data plane, FastAPI Core, Express BFF and React Vibe application. Share economic decisions and accounting; vary clocks, data sources and execution adapters. Isolate heavy research in a bounded local process, not a new distributed platform.  
**Spec:** This document contains both the proposed design and its implementation plan. It refines the readiness audit and existing specifications 0002, 0006 and 0007; it does not silently approve or supersede them.  
**Delivery:** Small vertical increments with recorded evidence and independent review. No implementation has been authorized by producing this document.

> For future agentic workers: read the global constraints, the relevant contract, the task card and the ownership lease before coding. Use test first implementation and independent verification. A plan approval is not permission to connect a broker, place orders, restart services, modify permissions, commit or push.

## 1. Executive recommendation

Keep the existing platform. Correct the data clock and accounting, then route every trading research surface through the existing canonical engine. Retain SQL for fast feature computation and selection, not for independent fills, portfolio cash or net returns.

The main risk is not missing infrastructure. It is that apparently similar paths use different information, execution rules and financial calculations. A shared endpoint or class name does not establish shared economics. The current Core lake simulators remain independent of the canonical execution path.

Recommended order:

1. Approve this plan and resolve source ownership. Freeze the execution baseline and real input evidence.
2. Deliver a small causal history and scanner increment. Do not call it research qualification.
3. Correct fills, fees, trade attribution and timestamped portfolio metrics; integrate the reference research workflow.
4. Prove research readiness, then captured-session paper/replay parity and recovery.
5. Qualify live operation separately, with explicit operator authorization and broker evidence.

**Current conclusion:** All F1 through F19 remain supported in the frozen source. Gate 1 is not met, Gate 2 is not met, and Gate 3 is not qualified. This document is an execution proposal, not a new readiness certification.

### Global constraints

* No new execution engine, scanner framework, distributed queue or service mesh.
* No independent financial accounting in the BFF, browser or SQL screening path.
* Preserve broker adapters, explicit live strategy consent, proposal confirmation, OMS, protective orders, kill switch and recovery safeguards.
* Preserve existing Vibe functionality through explicit route and result migration. Do not resurrect removed Research Lab routes.
* Use unmodified recorded market observations. Do not invent bars, prices, volumes, timestamps, membership, labels or captured-session provenance, including for tests. No forward filling, flat filling or fabricated edge cases.
* Modeled fills are execution outcomes derived from real observations and a named policy, not fabricated market observations. Never label modeled fills as actual broker executions.
* Missing evidence blocks qualification. It never becomes a successful empty test, invented default or skipped acceptance criterion.
* Keep Parquet timestamps IST-naive for compatibility. New boundary timestamps are timezone aware and converted explicitly.
* Preserve package import boundaries. Strategy cannot import execution or market data; execution cannot import analytics; application cannot import replay; interfaces cannot import the validation producer.
* No production code, service, credential, permission, CI or broker changes under the present planning authorization.
* No commits, pushes, stashes, resets, cleaning, branch deletion or worktree creation under the present authorization.
* Do not overwrite the concurrent writer. A0 controls integration and must first obtain a safe write arrangement.

## 2. Frozen baseline and evidence limits

### 2.1 Identity

| Item | Value |
|---|---|
| Branch | `feat/intraday-edge-rebuild` |
| HEAD | `f9bf8133b9f1cb3e7c8150602af1d206596b2c6d` |
| Capture time | `2026-12-09T14:09:34.010806+00:00` |
| Source files | 1,786, including eligible uncommitted and untracked source |
| Uncompressed source bytes | 19,813,003 |
| Source tree manifest identity | `072a92019f396ee661def3dc11df1a9af702eb47b82b32808258a7b80262b499` |
| Archive SHA256 | `cd6408bfbe9260063b6aa34d60a0c9a891256a279e6a866ff3d6fff2761d0a95` |
| Durable archive | [2026-12-09-blueprint-baseline.tar.gz](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/docs/architecture-review/2026-12-09-blueprint-baseline.tar.gz) |
| Original audit | [2026-12-09-trading-readiness-gates-audit.md](file:///Users/apple/Downloads/v2-cleanup-remove-dead-temp-legacy-2026-07-31/v4/docs/architecture-review/2026-12-09-trading-readiness-gates-audit.md) |

The archive contains `source/`, `manifest.json`, `git-status.txt` and `working-tree-vs-head.patch`. Source file hashes, not the later diff, identify the authoritative copied bytes. Capture checked file contents and candidate enumeration twice. Subsequent archive verification checked all 1,786 member hashes with zero mismatches.

This is a **scoped source snapshot**, not a full repository or market dataset snapshot. It excludes secrets, runtime state, the market lake, virtual environments, dependencies, binaries, Git metadata, symlinks and unrelated documents. It includes current universe CSVs, relevant specifications and the ignored DuckDB service source. Dataset and dependency qualification remain T02 and T00 obligations.

Frozen evidence root, called `S` below:

`/var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source`

Evidence links point to `S`, not a changing checkout. If the temporary extraction expires, extract the archive into a new directory and resolve the same relative paths through its manifest. Never overwrite a working repository with the archive.

### 2.2 What was checked

Four bounded, read only agent lanes revalidated historical integrity, execution/accounting, risk/recovery and research APIs/parity. The controller inspected orchestration, import rules, lifecycle, sizing, manifests and decisive finding excerpts. Agents used the same frozen source; this was not a separate-model review or a finished-blueprint review.

A fresh narrow baseline ran:

```text
pytest tests/test_import_boundaries.py
       trading/tests/execution/test_fees_pricing.py
       trading/tests/execution/test_fee_rounding_mode.py
       -q -rs -p no:cacheprovider -m 'not live'
```

Result: **43 passed, 1 failed, 343.80 seconds**. `test_known_import_cycles_all_still_exist` exceeded the existing 120 second pytest timeout while walking Python ASTs. This does not demonstrate an import cycle regression, but the architecture suite is not green. No timeout or assertion was weakened. No full suite, captured parity suite, UI or broker exercise was run for this blueprint.

The harness put frozen package source directories ahead of editable installs. Its initial import-origin guard incorrectly compared resolved `/private/var/...` paths to unresolved `/var/...` paths, producing outer exit code 10. Normalizing both sides subsequently confirmed all 48 loaded `tradex_*` modules came from the snapshot. This harness correction does not erase the actual pytest failure.

The prior audit's 31 passes and one scanner skip, lake counts, Top 3, timing, memory measurements and price/P&L reproductions remain **historical audit observations**, not fresh measurements here. In particular, the dataset is not in this source archive.

### 2.3 Concurrent drift and change attribution

HEAD remained unchanged during inspection, but the working tree was dirty and still changing. A subsequent hash comparison found these 13 captured files had changed in the original checkout:

```text
vibe-trading/backend/__tests__/agentHardening.test.ts
vibe-trading/backend/__tests__/paperPersistence.test.ts
vibe-trading/backend/__tests__/pixelPersistence.test.ts
vibe-trading/backend/routes/backtestRoutes.ts
vibe-trading/backend/routes/intradayRoutes.ts
vibe-trading/backend/services/backtestData.ts
vibe-trading/backend/services/intradayEdge.ts
vibe-trading/backend/services/state.ts
vibe-trading/frontend/lib/api.ts
vibe-trading/frontend/lib/intradayEdge.ts
vibe-trading/frontend/pages/AlphaZoo.tsx
vibe-trading/frontend/pages/IntradayEdge.tsx
vibe-trading/frontend/pages/__tests__/AlphaZoo.test.tsx
```

This is a comparison of previously captured paths, not a complete enumeration of newly created files. T00 must enumerate additions and deletions afresh. Findings in this document apply to the frozen bytes and must be rechecked against the implementation baseline. No exact chronology of all changes since the original audit can be proved because that audit did not preserve an equivalent complete source snapshot. Research Lab removal was already acknowledged by the final audit, not newly discovered removal since it.

## 3. Current system, responsibilities and reuse

### 3.1 Current architecture

```mermaid
flowchart TD
  UI[Vibe React] --> BFF[Express BFF]
  BFF --> LQ[Core lake SQL screening and Top N returns]
  BFF --> LS[Core daily and portfolio simulators]
  BFF --> CR[Core canonical chart backtest]
  BFF --> BR[BFF report calculations and equity slices]
  LQ --> PQ[Parquet and DuckDB]
  LS --> PQ
  CR --> BT[BacktestEngine]
  BT --> ST[ReactiveStrategyEngine]
  ST --> DP[DecisionPipeline and PositionSizer]
  DP --> EX[ExecutionEngine and RiskManager]
  EX --> FS[Simulated fill source]
  EX --> LED[OMS cash and position projections]
  LED --> AN[Analytics]
  RT[Runtime session] --> ST
  RT --> EX
  EX --> BA[Paper or live broker adapter]
  EX --> ES[SQLite events and recovery]
  WF[Actual walk forward library] --> BT
```

### 3.2 Component inventory

Paths below are relative to `S`; evidence anchors E01 through E30 are indexed in section 15. Test entries are existing locations, not claims that every test passes or uses qualified market data.

| Component and implementation | Responsibility and consumers | Dependencies and tests | Defect and action |
|---|---|---|---|
| `domain/.../market.py`, `timeframe.py`, `market_calendar.py`, `protocols.py` | Candle, history, interval grid, calendar and clocks; used throughout Python | Pure domain; `domain/tests/test_market_calendar.py` | Keep models/grid. Extend availability envelopes; holiday coverage needs evidence. E01 |
| `market_data/.../parquet_storage.py`, `sync_service.py` | Normalize, partition, upsert and quarantine; ingestion and history | Domain/config, pandas/Parquet; `trading/tests/datalake/test_parquet_storage.py` | F17 boundary correction, no fabricated volume. Keep atomic writes. E02 |
| `market_data/.../market_provider.py`, `window_loader.py` | History, bulk prefetch, resampling and source provenance; chart/scanner/replay | Domain/config; provider/window tests under `trading/tests/datalake/` | F1, availability contract, preserve loader. Ordinary and bulk providers are not equally defective. E03 |
| `domain/.../universe.py`, `market_data/.../universe_sync.py`, `corporate_actions.py` | Current membership, archives, mapping, typed actions; research/runtime | Domain/config; strict universe and corporate action tests | F3/F4, add dated membership and provenance, preserve raw archives. Typed actions already have ex dates. E04 |
| `services/duckdb-analytics/src/duck_analytics/`, `interfaces/.../routes/lake_query.py` | Vectorized lake queries, feature screening, Top N and independent return SQL | DuckDB/domain; lake route tests | Retain feature/query acceleration, retire financial return SQL. F2/F4/F6. E05 |
| `strategy/core/scanner.py`, domain scanner models | Warmup, conditions, buffers, scores; runtime and chart | Domain/analytics; timeframe tests | F5, explicit cutoff, boolean expression and stable ranking contract. Existing run ignores general rank/limit semantics. E06 |
| `analytics/.../runtime.py`, indicator modules | Incremental/shared indicators; strategies and research | Domain only; analytics tests | Keep; ensure identical warmup, feature version and input availability. Not a wholesale indicator audit. E07 |
| `strategy/core/protocols.py`, `definitions.py`, `routing.py`, `engine.py`, `strategy/runtime.py` | Strategy callbacks, per-instrument factories, subscriptions, lifecycle | Domain/analytics; engine/registry tests | Keep framework. Add binding orchestration and entry-only draining. Existing pause gates events; stop removes subscriptions. E08 |
| `strategy/core/decision_pipeline.py`, `sizing.py`, `brackets.py` | Signal to sized/protected request; historical and runtime | Domain/analytics; strategy tests | Keep pure pipeline. Equity inputs differ by mode and fallback sizing cannot qualify missing risk inputs. E09 |
| `execution/.../engine.py`, `order_manager.py`, `trading_cache.py`, `fill_sources.py` | Admission, broker calls, OMS and simulated fills | Domain/reactive/observability; execution and partial-fill tests | F9/F14, preserve identities, reservations and late acknowledgements; one engine. E10 |
| `execution/.../risk.py`, `risk_baseline_store.py`, `kill_switch.py` | Limits, budgets, halt and baselines | Execution/domain; budget/reservation/restart tests | F13/F14, conjunctive account plus strategy guards, account scope and durable reservations. E11 |
| `execution/.../fees.py`, `fee_processor.py`, `cash_ledger.py`, `position_accountant.py` | Fee quote/commit, cash and positions | Decimal/domain; fee/rounding/cash tests | Preserve ledger and quote/commit. F6/F7, dated itemization and exact allocation. E12 |
| `replay/.../backtest.py` | Canonical historical orchestration and protection | Market data/strategy/execution/analytics/reactive; replay tests | F7/F8/F9, fix recorder, lifecycle and portfolio clock; do not replace. E13 |
| `interfaces/.../routes/lake_simulator.py` | Independent daily and portfolio execution loops | Market inputs and route DTOs; lake parity/chronology tests | F6/F10/F11, migrate consumers then remove loops, not a second long term repair programme. E14 |
| `analytics/.../_round_trips.py`, `trade_metrics.py` | Trades, costs and performance projections | Domain; trade metrics tests | F7/F8, exact fee retention, net metrics and timestamp semantics. E15 |
| `replay/.../walk_forward.py`, `validation.py`; analytics validation report | Real optimization, OOS evaluation, derived promotion | Existing canonical callbacks; WFO/validation tests | Retain; fix time-based slicing and flat scored start. Do not expose producer directly in interfaces. E16 |
| `strategy/artifacts.py`, `execution/validation_report_store.py` | Strategy/experiment identity, persisted validation | Existing dataclasses/SQLite; artifact/store tests | F18, extend manifest; complete immutable run persistence is not established. E17 |
| `reactive/bus.py`, `thread_safe_bus.py`, runtime aggregation/feed | Event delivery, recorded tape, tick to bars | Domain; runtime/stream tests | Keep; bus serialization is not atomic order admission. Add event-order/capture proof. E18 |
| `execution/sqlite_event_store.py`, `recovery.py`, `reconciliation.py`; runtime monitors | Sequenced durable events, replay and remote comparison | SQLite/domain; event-store/restart/reconciliation tests | F15, replayable corrections and scoped recovery. Existing startup reconciliation is broader than periodic adoption. E19 |
| `runtime/feed_monitor.py`, `startup.py`, `session_impl.py` | Session readiness, wiring and order-stream liveness | Existing packages excluding direct analytics; watchdog tests | F16, bounded initial silence. Keep writer lock, explicit live strategy selection and safe shutdown. E20 |
| `brokers/`, `gateway/`, `application/orders.py`, Core routes | Venue isolation, market-data gateway and command application | Existing import limits and adapter tests | Preserve. Gateway stays data-only. Live broker qualification not performed here. E21 |
| BFF `coreClient.ts`, `backtestData.ts`, `backtestRoutes.ts` | Transport, active simulation and saved run reports | Core HTTP, process Map, frontend consumers; honesty/preview tests | F12/F18, remove economics, fake elapsed time and false WFO, preserve routes during migration. E22 |
| BFF `researchPersistence.ts`, `workspaceRoutes.ts` | Artifact revisions and schedule record persistence | Core entity persistence; honesty/persistence tests | Reuse for UI metadata. Schedules are not proof of execution workers; removed Lab remains absent. E23 |
| React `BacktestingLab.tsx`, `lib/api.ts` | Configure/display research | BFF typed transport; frontend tests | Keep display. Resolve INR versus `_usd`, availability and validation labels. No browser trading logic. E24 |
| `tests/test_import_boundaries.py`, parity tests | Architecture and equivalence guards | AST analysis and recorded test surfaces | F19, retain useful component tests but do not mislabel authored tape as venue captures. E25 |

### 3.3 Duplicated business logic and convergence decisions

| Concern | Competing implementations | Target authority |
|---|---|---|
| Feature eligibility/ranking | SQL CTEs versus ScannerEngine | One condition/ranking definition; Python reference evaluator, SQL compiled execution checked against it |
| Orders, stops and fills | BacktestEngine, daily lab, portfolio lab, Top N return SQL | Existing ExecutionEngine plus canonical historical fill/protection orchestration |
| Costs | Product schedules, scalar fee percentages, flat return deductions | FeeProcessor using qualified dated schedules and one charged-fill record |
| Equity/trades/metrics | Ledger and analytics, independent Python loops, BFF metrics | Canonical ledger projections and analytics over timestamped portfolio snapshots |
| Validation | Genuine WFO library versus four BFF equity slices | Existing WFO/validation producer; slices may be period breakdowns only |
| Identity/persistence | ExperimentManifest, BFF hashes/Map, entity revision store | Extended existing manifest plus immutable Core run/result storage; UI entities reference IDs |
| Portfolio ownership | Instrument net position with one strategy ID | Broker net position plus attributed virtual lots derived from the same fills, not another cash ledger |

Transport consolidation in spec 0007 is useful, but it is not completed economic convergence. No independent simulator is retained as a hidden fallback once migrated.

## 4. Target architecture and package placement

### 4.1 Logical architecture

```mermaid
flowchart TD
  CAP[Broker observations or immutable historical snapshot] --> DAT[Qualified history and availability]
  MEM[Dated membership calendar actions] --> DAT
  DAT --> SC[Shared screening features and conditions]
  SC --> SEL[Deterministic ranking and selection]
  SEL --> ORC[Strategy binding lifecycle]
  DAT --> ORC
  ORC --> SIG[Existing strategy and decision pipeline]
  SIG --> RISK[Account and strategy risk plus reservations]
  RISK --> EX[Existing execution engine and OMS]
  EX --> SIM[Canonical historical fill source]
  EX --> PAPER[Paper adapter]
  EX --> LIVE[Existing live adapters]
  SIM --> FILL[Charged fills and economic events]
  PAPER --> FILL
  LIVE --> FILL
  FILL --> LED[Cash net positions and attributed lots]
  LED --> MET[Timestamped equity trades and net metrics]
  MET --> RES[Immutable run results and real validation]
  RES --> API[Core API]
  API --> BFF[BFF transport and presentation shaping]
  BFF --> UI[Vibe research views]
```

### 4.2 Dependencies, not new services

```mermaid
flowchart BT
  D[domain] --> S[strategy]
  D --> M[market_data]
  D --> E[execution]
  D --> A[analytics]
  A --> S
  M --> R[replay]
  S --> R
  E --> R
  A --> R
  R --> RT[runtime composition]
  E --> APP[application orders]
  RT --> I[interfaces]
  APP --> I
  I --> B[BFF]
  B --> U[React]
```

Arrows mean provider to allowed consumer, not event direction. This is the relevant subset of existing import permissions, not a new relaxed allowlist. Brokers continue to depend on domain/config; the gateway stays outside execution/strategy/replay.

**Placement proposals:**

* Add pure envelopes and run request/result boundary types in `domain/src/tradex_domain/research.py`; extend existing events only where durability requires it. Keep Candle, Signal, OrderRequest, Fill, Position and Money as the underlying concepts.
* Extend the existing ExperimentManifest in `strategy/src/tradex_strategy/artifacts.py`. Do not create a competing manifest in domain. Persistence stores its canonical bytes and digest without importing strategy.
* Add `strategy/src/tradex_strategy/core/selection.py` for boolean/ranking interpretation and `orchestration.py` for binding transitions. Inject historical windows and execution callbacks. Do not import market data or execution here.
* Add `replay/src/tradex_replay/research.py` as the canonical research composition that can legally consume history, strategies, execution and analytics.
* Add `runtime/src/tradex_runtime/research_worker.py` to run bounded research jobs and invoke the existing validation producer outside HTTP routes. Interfaces use a job submission/read protocol, not direct validation imports or caller-supplied verdicts.
* Add a narrow immutable `execution/src/tradex_execution/research_run_store.py`, using SQLite and content-addressed result files. Store canonical payload bytes, input/result hashes and job transitions; no calculations in persistence. Keep the live event database separate.
* Extend existing routes and clients before considering a new UI page. Research APIs accept allowlisted strategy IDs and validated parameters, never arbitrary Python supplied by a browser.

These are proposed new files, not existing capabilities. Prefer extending a current cohesive module if implementation inspection shows the proposed file only forwards a call.

### 4.3 Common and mode-specific responsibilities

| Shared in every mode | Intentionally different |
|---|---|
| Feature definitions, available input view, strategy artifact and binding IDs | Clock driver: replay clock versus observed live time |
| Signal interpretation, stop/target intent, sizing and budget rules | Source: immutable data view versus captured/live feed |
| Admission, reservations, OMS transitions and fill accounting | Historical execution model versus paper venue versus actual broker fills |
| Fees booked once, attributed lots, equity and metrics | Broker acknowledgements, latency, spread and partial execution |
| Event identity, recovery and normalized state comparison | Operational health, reconnect and external reconciliation |

Zero parity means zero unexplained differences under identical normalized inputs, clock/configuration and execution reports. It does not mean real brokers must fill at a backtest's modeled price.

## 5. Proposed shared contracts

All contracts below are version 1 proposals. A0 publishes the exact schema and serialization tests in T01 before writers begin. Integers represent sequences/counts; Decimal monetary values serialize as strings with explicit currency; instants serialize as timezone-aware ISO 8601. No NaN or infinity is a valid JSON metric. Optional observations are null with a reason, never zero by default.

### C01. Market events and historical availability

`MarketObservation` envelopes the existing Candle, Quote or Depth:

```text
schema_version, event_id, source_id, source_sequence?, instrument_id,
event_time, available_at, received_at?, interval_start?, interval_end?,
completion = CLOSED | FORMING, provenance_ref, payload
```

* `event_time` retains the original event meaning; Candle timestamps remain bucket starts in stored source.
* `interval_end` is exclusive. A closed start-stamped M1 bar at 09:49 can enter a 09:50 decision only when its availability rule permits it. The completed 09:50 bar cannot.
* `available_at` comes from captured availability or a manifest-declared historical closure/latency policy. An assumed closure policy is not measured venue latency. `received_at` is absent when not captured, not invented.
* `history_as_of(instrument, timeframe, start, decision_at, snapshot_id, closed_only=True) -> MarketWindow` clips constituent observations before aggregation and omits incomplete buckets for trading decisions. Existing chart forming bars remain display-only.
* Cache identity includes snapshot, instrument, timeframe, cutoff/watermark, adjustment and completion policy. Streaming buffers obey the same cutoff.
* D1 completion follows the qualified session calendar, not midnight merely because the bucket label is midnight. Multi-timeframe warmup consumes only completed constituent sessions.

### C02. Universe, actions and coverage

```text
UniverseSnapshot: universe_id, decision_at, effective_session, source_version,
  membership_hash, members[instrument_id, isin?, symbol, exchange, series,
  valid_from, valid_to?, known_at, source_ref]
CoverageReport: universe_snapshot_id, required_window, calendar_version,
  expected_members, evaluated_members, per_member_status, missing_intervals,
  excluded_members_with_reason, qualification
ActionEvidence: action_id, instrument_id, action_type, ex_date, known_at,
  source_ref, source_hash, original_values, adjustment_policy
```

Membership and action knowledge must both be valid as of the decision. Symbol rename is a mapping, not permission to rewrite historical identity. Keep raw observations immutable; adjusted feature views are derived and separately identified. Execution uses raw tradable prices; splits/dividends affect holdings/cash through canonical action processing.

Strict historical Nifty 500 qualification requires a disposition for every historically eligible member and complete declared input windows for evaluation. A documented suspension is an ineligible disposition, not a fabricated bar. Unknown data loss invalidates the strict decision rather than silently removing a candidate. An exploratory subset is allowed only as a separately named, unqualified universe.

### C03. Screening, ranking and selection

Extend existing ScannerDefinition/ScannerResult, rather than replacing the scanner:

```text
ScreenSpec: id, version, expression, feature_definitions, rank_terms, top_n,
  decision_schedule, warmup_requirements
ScreenResult: screen_id, decision_at, universe_snapshot_id, coverage_id,
  feature_snapshot_hash, rows[instrument_id, eligible, values, score,
  predicate_results, unavailable_reason], qualification
Selection: selection_id, decision_at, screen_result_ids, policy_version,
  ranked_instrument_ids, selected_instrument_ids, exclusions, top_n
```

Expressions are explicit nested `all`/`any` predicate trees. A leaf names a feature, one of `gt/gte/lt/lte/eq/between`, and decimal bounds or another declared feature. Each feature names an existing indicator/calculation ID and version, input field, timeframe, lookback, parameters and unit. Only registered calculations are accepted; requests cannot supply executable formulas. Missing features are UNKNOWN, not FALSE disguised as zero; strict qualification rejects incomplete evaluation. Filters run before ranking. Rank terms are a lexicographic list of feature ID and ascending/descending direction; unavailable values cannot rank in a qualified selection. An optional score is a configured weighted sum of explicitly declared features, with weights stored in ScreenSpec, never an implicit mixture of units. Quantize ranking operands and the score to eight decimal places using half-even rounding in both evaluators. Final ties use immutable instrument ID, with symbol as display only. Do not normalize with future full-period statistics.

Multiple screens combine by configured union or intersection, then one declared ranking rule. Duplicate instruments are deduplicated before Top N. Fewer than N genuine matches yields fewer selections, not filler stocks. At least one recorded positive case must exercise selection in qualification tests.

### C04. Strategy initialization, events and order intents

Reuse `Strategy.on_start/on_bar/on_quote/on_depth/on_fill/on_stop`, StrategyDefinition, StrategyRuntime, Signal, DecisionPipeline and OrderRequest.

```text
Binding: binding_id, strategy_artifact_id, instrument_ids, selection_id,
  account_id, budget_id, lifecycle, warmup_watermark, parameter_hash
DecisionContext: decision_at, observation_watermark, selection_id,
  immutable_market_view, account_equity_snapshot_id, attributed_positions
IntentEnvelope: intent_id, binding_id, selection_id, decision_sequence,
  decision_at, observation_watermark, request: OrderRequest
```

Identifiers are deterministically derived from manifest, binding and decision sequence for replay; venue order IDs are mapped, not compared literally. Initialization is deterministic. Warmup delivers actual historical observations with entries disabled. A missing configured stop, unknown equity or unavailable contract specification refuses risk sizing, rather than falling back to notional sizing in a qualified run.

A binding enters `WARMING -> ACTIVE -> DRAINING -> STOPPED`. Draining refuses new entry intents but preserves fill, protection and exit processing. Current pause/stop methods are not substitutes: pause gates event delivery and stop disposes subscriptions. Removal does not flatten someone else's position. Stop occurs only after owned lots are flat and owned orders/reservations are terminal. Explicit emergency flatten remains a separate account command.

### C05. Risk decisions and capital reservations

```text
RiskDecision: intent_id, account_id, binding_id, snapshot_sequence,
  policy_version, allowed, reason_codes, permitted_quantity,
  required_cash, fee_buffer, required_margin, stop_risk, position_slots,
  reservation_id?, halt_epoch
Reservation: reservation_id, intent_id, account_id, binding_id,
  cash, margin, stop_risk, remaining_quantity, slot_instrument_id,
  state = RESERVED | DISPATCHING | WORKING | UNKNOWN | RELEASED,
  event_sequence, halt_epoch
```

Account limits and strategy budgets apply conjunctively. Available cash subtracts outstanding commitments, including fee buffers; unknown outcomes retain commitments. Distinct instrument slots count open positions and pending entries together. Strategy ownership is tracked separately even when the broker nets by instrument.

Sizing uses the same marked net account equity snapshot in each mode. Proposed reference policy: long-only cash equity, no leverage, 0.5% risk per trade, 1.5% maximum aggregate open stop risk, three distinct instrument slots, 2% session loss cap and 5% equity drawdown cap. The last three financial policy choices beyond the supplied risk/slots are recommendations requiring approval, not existing defaults. Missing risk parameters block qualified operation.

Initial equity ₹5,000,000 implies an initial nominal risk budget of ₹25,000. Quantity is lot-rounded down subject to stop distance, conservative costs/slippage buffer, cash, concentration and remaining risk. Equity is refreshed after committed fills/marks; it is not always opening capital or broker available cash. Net equity drawdown is measured from net equity high water; session loss is relative to the session-opening equity, adjusted for external flows. Neither is decline from a positive P&L peak.

### C06. Execution, fills and fees

Retain existing OrderRequest, Order, Fill and `OrderFilled.fee_amount`:

```text
ExecutionReport: account_id, intent_id, logical_order_id, venue_order_id?,
  report_id, report_sequence?, observed_at, status, cumulative_qty,
  leaves_qty, fill?: Fill, rejection_reason?, source_ref
ChargedFill: fill: Fill, logical_order_id, intent_id, binding_id,
  fee_amount: Money, fee_components, fee_schedule_id, booking_sequence
FeeComponent: code, amount: Money, taxable_base, rounding_rule, evidence_ref
```

ChargedFill is an envelope/projection of the existing booked event, not a second fill ledger. Persist the actually charged total and itemization. Recovery consumes those values and does not reprice old fills using a new schedule. Schedules are selected by effective date, exchange, segment, product, side and broker where relevant. Brokerage caps accrue over the original logical order across all partials; replacement order policy must state whether the venue creates a genuinely new chargeable order.

Zero-fill acknowledgement leaves a working order. Partial execution retains remaining quantity, attribution and protection identity. Historical fill advancement updates the same logical order rather than resubmitting anonymous remainder orders. Protective quantity follows confirmed owned filled quantity, not requested quantity.

### C07. Positions, portfolio equity, trades and metrics

```text
AttributedLot: account_id, binding_id, instrument_id, opening_fill_id,
  open_quantity, entry_price, remaining_entry_fee, realized_gross,
  allocated_fees, protection_ref
EquityPoint: account_id, timestamp, sequence, cash, positions_value,
  net_equity, cumulative_fees, external_flows, mark_provenance, stale_marks
TradeRecord: trade_id, account_id, binding_id, instrument_id,
  entry_fill_allocations, exit_fill_allocations, quantity, entry_time,
  exit_time, gross_pnl, entry_fees, exit_fees, costs, net_pnl
MetricValue: value?, unit, basis, sample_start, sample_end, sample_count,
  unavailable_reason?
```

Broker net positions stay in TradingCache. Attributed lots are a projection of the same fills, needed because one Position.strategy_id cannot represent several strategies. Net quantity equals summed attributed quantity plus explicit unattributed external holdings. Same-direction strategy holdings may coexist. Opposing new exposure across bindings is rejected in version 1; a strategy may reduce only its own lots. No implicit internal crossing, hedge accounting or shared P&L reassignment.

Fee allocation conserves paise exactly. Allocate proportionally with a deterministic final residual, including partial closes and reversals. Open lots retain unallocated entry fees. Closed net P&L alone need not equal account equity change while positions remain open. Reconcile:

```text
sum(charged fees) = closed allocated fees + open unallocated fees
net equity = cash + signed marked position value
net equity change - external flows = gross realized + gross unrealized
                                    + economic action income - booked fees
```

Use the cash identity as authority; do not deduct fees again when Position.realized_pnl already contains them. Capital reservations restrict availability but are not cash expenses. Slippage belongs in fill prices; report its attribution separately rather than charging it twice.

Sample portfolio equity once after all events at an observation boundary, with actual timestamps. Performance daily returns use qualified session-closing equity, not one sample per symbol candle. Store intraday observations for drawdown and attribution. Annualization uses the manifest's calendar/frequency convention. Net profit factor uses net winners/losses; gross profit factor, if retained, is separately named. No-loss/too-short samples produce explicit unavailable or infinite classifications, not a misleading zero.

### C08. Replay and recovery

```text
ReplayEnvelope: schema_version, account_scope, stream_id, sequence,
  event_id, causation_id?, correlation_id?, event_time, available_at,
  event_type, payload, previous_hash, payload_hash, provenance_ref
EconomicCorrection: correction_id, account_scope, snapshot_ref,
  expected_projection_sequence, position_changes, cash_change,
  reason, approval_ref, created_at
```

Use the existing SQLiteEventStore and decoder. Event order is monotonic per account stream. Captured source ordering wins when available. Historical equal-time bars use a declared stable instrument ordering and a boundary barrier; exits and committed fills update risk before new admissions. Deduplicate by source event/report identity, not Python object identity alone.

Persist reservation/dispatch and correction facts before acknowledging committed economic state. One authoritative event transaction spans each local economic operation; separate SQLite connections are not a distributed transaction. Idempotency and caches are projections recoverable from that journal.

Recovery rebuilds reservations, OMS, cash, attributed lots, risk baselines and halt state. Unresolved dispatch intent becomes UNKNOWN with retained commitment and reconciliation required, never automatic resubmission. Corrections check the projection sequence again at commit. Stale remote reads cannot overwrite intervening fills. If position drift cannot be reconciled with trustworthy cash/order evidence, halt and require resolution; do not invent a balancing cash adjustment.

### C09. Experiments and immutable results

Extend existing ExperimentManifest with:

```text
schema_version, source_tree_hash, dependency_lock_hash, data_snapshot_id,
input_files[path, sha256, bytes], universe_membership_hash,
calendar_version_hash, action_evidence_hash, availability_policy,
screen_spec_hash, selection_policy_hash, strategy_artifact_ids,
account_and_strategy_risk_policy, fee_schedule_hashes,
execution_model_version, clock_ordering_policy, warmup_policy,
validation_split_definition, search_budget, seed, provenance_quality
```

No credential, token, account secret or live runtime file enters the manifest. `manifest_hash` is the full SHA256 of canonical inputs; timestamps/run IDs are outside its identity where they do not affect execution. A run attempt has its own ID, measured start/end/elapsed, state, result digest and validation references. Same inputs may have multiple attempts; result comparison uses normalized economic/event traces, excluding wall-clock duration and venue UUIDs.

Input files are immutable and checked before and after the run. Mutating a file without changing its path invalidates the run. Do not hash row counts as dataset identity. Results and reports are written atomically, and a job becomes COMPLETED only after durable result storage. Worker death yields INTERRUPTED with no successful report. Old BFF Map records are legacy/unqualified until rerun; never backfill missing provenance by guessing.

### C10. API and qualification states

Proposed Core job APIs are private/local, not a new public service, and must never dispatch live orders. Require a configured authenticated operator boundary and derive owner scope server-side; never trust an owner/account ID from request JSON. If that boundary is unavailable, keep job routes unavailable until separately approved security wiring exists. Remote exposure requires a separate security review. No existing auth internals were assessed here.

`RunSpec` is the following exact proposed request shape. All fields are required unless marked optional; all nested money/risk/strategy values obey C01 through C09.

```text
schema_version: 1
mode: BACKTEST | RECORDED_REPLAY
input_snapshot_id: string
session_start: ISO date
session_end: ISO date
timezone: Asia/Kolkata
universe_id: string
membership_version: string
calendar_version: string
action_evidence_version: string
coverage_policy: STRICT | EXPLORATORY_NAMED_SUBSET
screen_specs: nonempty list[ScreenSpec]
selection_policy: {combine: UNION | INTERSECTION, rank_terms, top_n: positive int}
strategy_bindings: nonempty list[{strategy_artifact_id, parameter_hash,
  screen_ids, budget_id}]
initial_capital: {amount: decimal string, currency: INR}
risk_policy: {risk_fraction, max_open_risk_fraction, max_position_slots,
  max_instrument_notional_fraction, max_session_loss_fraction,
  max_equity_drawdown_fraction, leverage: 1, side_policy: LONG_ONLY,
  strategy_budgets: list[{budget_id, capital_fraction, open_risk_fraction}]}
decision_schedule: list[local session time]
square_off_at: local session time
risk_reward_ratio: decimal string
availability_policy_id: string
execution_policy_id: string
fee_schedule_ids: nonempty list[string]
validation_plan: optional {split_definition, parameter_grid, search_budget,
  seed, warmup_policy, embargo_policy, cost_stress_policy_id}
benchmark_snapshot_id: optional string
```

Qualified jobs refuse unsupported instruments/products, unknown strategies/policies or missing evidence. Validation omission means NOT_RUN, not PASSED. The supplied reference request uses 09:50, 15:15, Top 3, INR 5000000, risk fraction 0.005, three slots and ratio 2. Proposed additional reference concentration is one-third of current net equity per instrument; the single selected strategy receives the whole account capital/risk budget, while multiple strategies require explicit nonoverlapping capital fractions summing to at most one. All budgets remain subject to account caps. No leverage or short-margin assumptions are silently inferred.

Proposed `ResearchJobPort` in domain protocols has these callable signatures; owner_scope comes from authenticated Core context:

```text
submit(owner_scope: str, spec: RunSpec, idempotency_key: str) -> RunStatus
get(owner_scope: str, run_id: str) -> RunStatus
cancel(owner_scope: str, run_id: str) -> RunStatus
read_artifact(owner_scope: str, run_id: str, name: str) -> ArtifactBytes
```

`RunStatus` carries run_id, state, manifest_hash, submitted_at, started_at?, ended_at?, elapsed_seconds?, progress_stage, result_ref?, validation_refs, qualification, reason_codes and error?. `ArtifactBytes` carries allowlisted name, media_type, sha256 and bytes. Error records carry code, stage, message and affected input references, never credentials or arbitrary tracebacks. The canonical result contains manifest/run IDs, evaluated coverage and selections, intent/execution traces, charged fills, final orders/reservations/positions, attributed lots, EquityPoints, TradeRecords, MetricValues and unresolved outcomes. These are references to C03 through C09 models, not new independent arithmetic DTOs.

A repeated idempotency key with identical normalized RunSpec returns the same attempt; a changed spec returns 409. Artifact digests use canonical result bytes. Core's worker constructs and extends the existing ExperimentManifest from resolved input evidence before execution; the browser cannot submit fabricated manifest hashes or a promotion verdict.

| Method and path | Input | Output and failures |
|---|---|---|
| `POST /api/research/runs` | Versioned RunSpec, operator idempotency key | 202 run ID/status; 409 conflicting same key; 422 invalid/unqualified strict inputs; 429 bounded capacity |
| `GET /api/research/runs/{id}` | Scoped run ID | State, manifest hash, qualified results or reasons; 404 unknown/not owned |
| `POST /api/research/runs/{id}/cancel` | Scoped ID | Cooperative cancellation; terminal state is idempotent, not deletion |
| `GET /api/research/runs/{id}/artifacts/{name}` | Allowlisted artifact name | Digest/bytes, no arbitrary filesystem path |
| Existing `/api/lake/simulate`, `/api/lake/simulate-portfolio` | Existing validated request | Temporary translation to canonical RunSpec/result; no fallback economics |
| Existing BFF simulation and run routes | Existing frontend contract | Projection of Core outputs with explicit legacy version/deprecation metadata |

Existing simulation routes preserve their completed-result JSON for jobs finishing within the current caller deadline. Longer jobs return a documented 202 run-status envelope, never an invented completed result; T22 updates every affected browser/tool caller to follow the run ID and show pending/cancel/failure states in the same integration. Retries retain the original idempotency key. Caller timeout does not resubmit another financial experiment or fall back to the old simulator.

Run states: `QUEUED, RUNNING, COMPLETED, FAILED, CANCELLED, INTERRUPTED`. Qualification is separate: `UNQUALIFIED, RESEARCH_QUALIFIED, PAPER_QUALIFIED, LIVE_QUALIFIED`, with evidence IDs and reasons. Completion, positive returns and report availability do not imply qualification. Validation has `NOT_RUN, INSUFFICIENT_DATA, FAILED, PASSED`; verdict is computed by the existing producer, not accepted from requests.

### C11. Feed state, supervisor events and socket budget

Introduced by the gateway reliability workstream. Normative text lives in `docs/superpowers/plans/2026-12-09-gateway-reliability-workstream.md` §4; this is the programme-level statement.

`FeedState` is `INIT | CONNECTING | READY | DEGRADED | SWITCHING | NO_FEED | HALTED`, owned by exactly one authority, the FeedSupervisor. `HALTED` is reachable only from `NO_FEED` after `halt_after_seconds`. The client-visible `status.state` vocabulary (`ready|degraded|switching|halted`) is a mapping over it, not a second machine: READY→ready, DEGRADED and NO_FEED→degraded, SWITCHING→switching, HALTED→halted. Feed `HALTED` is never the A5 kill switch and the two must not be conflated in any surface.

Supervisor events are versioned and carry `(broker, kind, generation)`: `ClientSubscribed`, `ClientUnsubscribed`, `SocketUp`, `SocketDown`, `FirstTick`, `Tick`, `StaleWindowElapsed`, `CooldownExpired`, `HalfOpenProbeResult`. The supervisor drops any event whose generation is not current for its `(broker, kind)`. Connector workers translate adapter callbacks into events and own all network I/O; **no supervisor lock may be held across a broker network operation.**

Four concerns stay separate and are not interchangeable inputs to a switch decision: socket liveness, broker health, subscription health, instrument freshness. A switch may be triggered only by a socket or broker level signal, or by all wanted instruments being stale; one silent instrument degrades that instrument alone. Subscription health distinguishes *requested* from *bound*.

Socket budget is a hard constraint measured **per broker account, across processes**: Dhan allows 5 live sockets total across order/market/depth and drops the oldest socket (code 805) beyond that; the Upstox figure is unconfirmed and must be cited, not assumed. The registry is opened against a free slot, reconnects close-before-open with a settle, and publishes its own count. A gateway process does not open the Dhan order stream today, so the budget's real exposure is a co-located runtime sharing the credentials.

### C12. Gateway timing budget

One configuration table, `GATEWAY_*`, validated as a set at boot rather than tuned per constant. Rows: WS ping interval/timeout, broker reconnect backoff ladder, supervisor stale threshold, switch backoff ladder, breaker cooldown ladder with half-open probe and failback dwell, halt-after.

**Shipped at T32, with the contract amended.** The five gateway-owned rows are `stale_after_seconds`, `halt_after_seconds`, `switch_delays_seconds`, `breaker_base_cooldown_seconds`, `breaker_max_cooldown_seconds`; each reads from `GATEWAY_*`, and a malformed table refuses to boot naming the variable (empty ladder, non-positive or descending rung, non-positive base, cap below base), while a partial environment keeps the omitted rungs. Two of rev 2's four invariants do not survive contact with the shipped values and are amended rather than quietly dropped: `halt_after > max cooldown` is **removed from C12** (false at 60s/120s; HALTED is a client-visible degradation while a cooldown is a broker bench expiry, and enforcing it would move a Phase 0 mitigation G0 froze), and `ping_timeout <= stale_after/2` is **restated as the detection round trip**, `ping + timeout <= 2 × stale_after` (the literal form is false at 10s/15s). `halt_after >= stale_after` stays boot-enforced. The two cross-layer orderings are asserted over the production table (`gateway/tests/test_timing_coherence.py::test_shipped_budget_is_coherent_across_the_layers`) instead of rejected at boot, because the harness builds deliberately incoherent configs — a 3600s stale window — so tests can step without sleeping. Socket liveness and the reconnect ladder stay owned by `brokers/` and are **not** mirrored into `GatewayConfig`: a second copy of a timer is the defect this contract exists to remove.

## 6. Reference workflow and event flows

### 6.1 Mandatory scenario

The supplied acceptance configuration is historical Nifty 500, decision at 09:50 IST, configurable momentum/volume/breakout, stable Top 3, a configurable intraday strategy, ₹50 lakh opening capital, 0.5% risk per trade, three concurrent positions, 1:2 risk/reward, square-off at 15:15 IST.

The exact strategy artifact, its stop rule and parameters are operator inputs captured in the manifest. The plan does not invent them. T02 selects a provenance-qualified session that can exercise positive and negative screening, warmup and actual execution. A date is not certified just because files exist. For a concrete configured run, missing strategy/stop parameters return validation errors before execution.

1. Resolve membership and knowledge effective at that session, including removed/renamed securities.
2. Check all required calendar sessions, prior-day inputs, warmup intervals and candidate coverage before scoring.
3. At 09:50, expose only available closed data. For zero-latency historical closure, this means minute bars through 09:49, never the complete 09:50 bar.
4. Evaluate configured predicates, rank deterministically, persist the evaluated universe and selection. Do not select from the full market and filter to Nifty afterward.
5. Create bindings, warm with actual prior observations, enable entries only after warmup and the selection event.
6. Generate strategy signals, size against the current canonical equity, and apply account plus binding budgets.
7. Reserve cash, fees, risk and slots before dispatch; maintain pending commitments across partial and unknown outcomes.
8. Advance the canonical fill/protection policy; book charged fills exactly once and preserve ownership.
9. At 15:15, cancel new entries and request reduction of remaining owned positions through the same engine.
10. Reconcile the ledger, produce timestamped equity and exact net trades, persist the manifest/result and report qualification honestly.

A 15:14 start-stamped bar closes at 15:15. Its close is not a guaranteed fill for an order first created at 15:15. If the data ends there and contains no executable postdecision observation, the square-off is unresolved and strict qualification fails. Use actual later observations or broker execution evidence; do not invent a 15:15 tick or terminal liquidation price. A close-auction assumption would be a different explicit strategy/execution policy, not a silent repair.

With bar-only data, execution at the next interval open is a declared zero-latency simulation convention, not venue-realistic proof. Decisions emitted after processing a full bar cannot fill at that same bar's open. Gate 2 adds captured event ordering/latency evidence.

### 6.2 Ingestion and historical screening

```mermaid
flowchart LR
  R[Recorded raw source] --> V[Validate identity timezone finite OHLCV]
  V -->|invalid or conflicting| Q[Quarantine and explicit evidence gap]
  V -->|valid| P[Atomic immutable Parquet snapshot]
  P --> H[Cut constituents at decision availability]
  CAL[Dated calendar and membership] --> H
  H --> AG[Completed timeframe aggregation]
  AG --> CV[Coverage before scoring]
  CV --> FE[Features and boolean conditions]
  FE --> RK[Stable ranking]
  RK --> TOP[Top N with provenance]
```

### 6.3 Screener to strategy and dynamic ownership

```mermaid
stateDiagram-v2
  [*] --> WARMING: selected binding
  WARMING --> ACTIVE: complete real warmup
  WARMING --> STOPPED: removed before entries
  ACTIVE --> DRAINING: deselection or stop request
  DRAINING --> DRAINING: fills protection exits
  DRAINING --> STOPPED: flat and no pending commitment
  STOPPED --> [*]
```

Multiple screens may feed one binding. Multiple bindings may observe one stock; duplicate signals within a binding deduplicate by intent ID. Concurrent same-direction entries retain separate attributed lots; opposing entries are refused. A newly selected binding cannot inherit another binding's state, fees or protection. Resubscription retains prior state only for the same still-draining binding and compatible artifact; a changed artifact starts a new binding after ownership checks.

### 6.4 Canonical backtest sequence

```mermaid
sequenceDiagram
  participant R as Research worker
  participant H as Qualified history
  participant S as Screener and bindings
  participant E as Execution engine
  participant F as Historical fill source
  participant L as Ledger and metrics
  R->>H: Resolve immutable inputs and clock
  H->>S: Available closed observations
  S->>S: Screen rank warm and signal
  S->>E: Sized protected intent
  E->>E: Check and reserve atomically
  E->>F: Dispatch tracked order
  F->>E: Ack partial fill or rejection
  E->>L: Durable charged economic event
  L->>S: Owned positions and equity
  R->>E: Scheduled square-off intent
  E->>L: Final resolved events or unresolved state
  L->>R: Reconciled result and qualification reasons
```

### 6.5 Paper sequence

```mermaid
sequenceDiagram
  participant C as Captured or live source
  participant B as Shared bar and event boundary
  participant S as Same strategy and risk policy
  participant E as Same execution engine
  participant P as Paper adapter
  participant J as Event store and ledger
  C->>B: Original observations and availability
  B->>S: Ordered available events
  S->>E: Deterministic intent
  E->>J: Reservation and dispatch intent
  E->>P: Tracked order
  P->>E: Execution reports
  E->>J: Charged fill and projections
  J->>S: Updated owned state
```

### 6.6 Live sequence

```mermaid
sequenceDiagram
  participant O as Authorized operator
  participant R as Runtime readiness
  participant E as Execution engine
  participant B as Existing broker adapter
  participant J as Durable event store
  participant M as Reconciliation and liveness
  O->>R: Explicit approved strategy activation
  R->>M: Require feed and account health
  R->>E: Enable permitted admissions
  E->>J: Reserve and record dispatch
  E->>B: Submit with stable client identity
  B->>E: Ack fills or ambiguous outcome
  E->>J: Book facts and preserve unknowns
  M->>B: Scoped order position and funds snapshots
  M->>E: Match or halt and propose correction
```

### 6.7 Accounting and risk boundary

```mermaid
flowchart TD
  I[Intent] --> G[Admission coordinator and halt epoch]
  G --> A[Account checks]
  A --> S[Strategy budget and owned position checks]
  S --> R[Durable reservation plus dispatch intent]
  R --> V[Venue call outside account lock]
  V --> U[Report identity and cumulative quantity checks]
  U --> F[Fee quote then committed charge]
  F --> J[Atomic economic event]
  J --> P[Cash net position attributed lots]
  P --> B[Release or transfer reservation]
  P --> EQ[Boundary equity]
  P --> T[Trade fee allocation]
  EQ --> MET[Net metrics]
  T --> MET
  K[Kill request] --> G
  K --> C[Cancel tracked working and in-flight orders]
  U -->|late acknowledgement after halt| C
```

Admission and halt share a linearization point. A pre-halt dispatch permit is already an in-flight commitment visible to kill/recovery, even before venue acknowledgement. A later halt does not magically retract a call crossing the network. Kill remains quiescing until outstanding dispatches are reconciled/cancelled; late acknowledgements trigger cancellation. No new dispatch permit is granted after halt. Do not hold the account/risk lock through network calls, acquire the existing non-reentrant risk lock recursively, or invoke callbacks while committing journal state.

### 6.8 Recovery and parity

```mermaid
flowchart LR
  J[Versioned journal and snapshot] --> R[Replay committed facts]
  R --> O[OMS and pending reservations]
  R --> L[Cash positions lots fees]
  R --> B[Risk baselines and halt]
  O --> U[Unresolved dispatch inventory]
  U --> X[Broker reconciliation when authorized]
  X --> C[Sequence checked durable correction]
  C --> J
  CAP[Provenance-bearing capture] --> N[Normalize clock IDs and execution reports]
  N --> BT[Canonical backtest]
  N --> PP[Paper replay]
  BT --> D[Compare every decision boundary]
  PP --> D
  D --> Q[First differing event or verified equivalence]
```

### 6.9 Frontend and API flow

```mermaid
flowchart LR
  UI[Existing Vibe controls] --> DTO[Shared request schema]
  DTO --> BFF[BFF validation and transport]
  BFF --> API[Core job API]
  API --> DB[Research job and result store]
  W[Bounded local research worker] --> DB
  W --> PIPE[Canonical research pipeline]
  PIPE --> VAL[Existing validation producer]
  DB --> VIEW[Canonical result projection]
  VIEW --> BFF
  BFF --> UI
```

The BFF may rename fields, paginate and format display data. It must not calculate P&L, fees, position sizing, Sharpe, trade counts or promotion verdicts. Unsupported analytical panels render unavailable with a reason.

## 7. Architecture decisions for approval

All decisions are **proposed**. Effort comparisons are relative unless a task estimate is named. Blank decisions are intentional approval records, not missing implementation detail. A letter is sufficient approval for a specific ADR; it does not authorize unrelated actions.

| ADR | Alternatives and tradeoffs | Recommendation and basis | Decision |
|---|---|---|---|
| D01 Economic convergence | A: repair every simulator, lower immediate migration work but repeated financial defects. B: converge callers on existing canonical engine, moderate integration work and highest reuse. C: replace engine, highest cost and safety regression risk. | **B**, preserve engine and delete competing economics after consumer proof, E10/E13/E14. | ______ |
| D02 Time and data | A: replace every Candle timestamp, broad compatibility risk. B: preserve storage and add availability envelopes, moderate boundary work. C: rely on caller filtering, cheapest but cannot enforce causality. | **B**, C01 and recorded closure policy, E01/E03. | ______ |
| D03 Historical universe | A: dated evidence with strict coverage, acquisition can block delivery. B: current membership proxy, quick but survivorship-biased. | **A** for qualification; B only separately labeled exploratory runs, E04/E05. | ______ |
| D04 Multi-strategy ownership | A: one exclusive trading owner per instrument, cheaper but restrictive. B: same-fill attributed lots, moderate accounting work and supports shared same-direction holdings. C: arbitrary opposing virtual books/internal crossing, highest complexity. | **B**, reject conflicting new opposing exposure in v1, no second cash ledger, E11. | ______ |
| D05 Admission and durability | A: patch risk check alone, cheap but leaves dispatch/restart gaps. B: tracked durable reservations and shared admission/halt coordinator, moderate work. C: distributed transaction/queue, unjustified operational cost. | **B**, one live writer plus replayable local journal, E10/E19. | ______ |
| D06 Execution realism | A: preserve current conservative stress stop model as realistic, misleading. B: explicit OHLC policy plus separate stress model and capture qualification, moderate work. C: full order-book simulator, expensive and unsupported by present data. | **B**, gap-aware raw-price fills, stop-first ambiguous bars, named slippage; no microstructure claim, E13. | ______ |
| D07 Workload isolation | A: run all research in live process, least setup but blocks safety work. B: one bounded local research worker with separate runtime/db, modest operational cost. C: distributed scheduler, no measured need. | **B**, same packages and engine, queue at most two pending jobs and one running job initially; tune only from measurements. | ______ |
| D08 Fees | A: scalar percentages, easy but unqualified. B: evidence-backed dated schedules and booked itemization, acquisition and verification cost. C: external calculation service, new dependency and still needs reconciliation. | **B**, preserve FeeProcessor, E12. | ______ |
| D09 Reference risk policy | A: opening-capital sizing forever, simpler but mode mismatch. B: current canonical net equity, shared marks and durable session baselines, more state discipline. | **B**, C05; long-only/no leverage initial scope; proposed 1.5% open risk, 2% daily loss, 5% drawdown require explicit approval. | ______ |
| D10 Integration isolation | A: approved isolated source copies and patch bundles, safe without branch proliferation. B: approved temporary worktrees, stronger native diffs but editable-install and branch-management risks. C: concurrent writers in one tree, lowest setup and unacceptable overwrite risk. | **A** under current one-active-branch preference; B only if separately approved. Never C. | ______ |

### Consequences

The result should be easier to reason about because one economic pipeline owns each number. It will initially expose more blocked/unavailable results and fewer attractive but unqualified reports. Dataset acquisition, cost evidence, genuine captures and safe same-stock attribution are real engineering costs. Existing results can change legitimately; preserve their original unqualified identities rather than forcing parity with wrong values.

No hosting, dependency installation, secrets or new distributed infrastructure is proposed. A local research process adds one lifecycle and resource limit to operate. Live broker compliance and deployment security remain separate approval requirements.

## 8. Multi-agent organization and ownership

| Agent | Role and exclusive responsibility | Deliverable and reviewer |
|---|---|---|
| A0 | Lead architect, shared contracts, baseline, leases, core integration and approval ledger | Integrated patch/evidence set; A8 independently reviews |
| A1 | Market data, ingestion, availability, calendars, membership/actions and coverage | Qualified data contracts and provenance; A8 with A2 consumption check |
| A2 | Scanner semantics, rank/selection and strategy binding orchestration | Selection/binding behavior; A8 with A1/A5 interface review |
| A3 | Order/fill mechanics, pending lifecycle, historical execution/protection/calendar semantics | Canonical simulator corrections; A8 with A4 conservation review |
| A4 | Fee schedules, charged-fill accounting, allocation, equity and metrics | Reconciled net financial outputs; A8 with A3 lifecycle review |
| A5 | Strategy ownership projection, risk, reservations, halt, recovery and liveness | Account safety proof; A8 with A4 economic correction review |
| A6 | Real capture provenance, replay/parity, manifest, validation and reproducibility | Replay traces and genuine OOS reports; A8 |
| A7 | Core transport adapters, BFF/browser migration and existing Vibe regressions | Contract-only UI/API consumption; A8 plus operator demo |
| A8 | Independent QA, architecture checks, negative controls and integrated gate verdicts | Read only reviews and separately owned acceptance tests; never self-approves implementation |
| A9 | Gateway live-feed reliability: feed supervision, broker socket budget and fencing, gateway timing coherence, readiness and observability | Single-owner supervised feed with budgeted fenced sockets and chaos/soak evidence; A8 with A1 market-data and A5 safety interface review |

A0 coordinates, rather than rewriting every subsystem. A3 owns mechanics; A4 owns money. A6 does not repair risk in A5 files. A7 does not invent backend fields or arithmetic to unblock a screen.

### Shared-file lease matrix

A task owner may write a shared file only during its exclusive lease. A0 approves and records lease handoff after integration; line ranges are review boundaries, not permission for simultaneous edits in one file.

| Shared path | Ordered write leases | Parallel restriction |
|---|---|---|
| `domain/.../research.py`, `events.py`, `protocols.py` | A0 T01; later schema changes require a contract revision first | No independent domain writers |
| `replay/.../backtest.py` | A3 T11, then T12; A4 T14, then T15; A0 T21 | Mechanics and accounting never edit concurrently |
| `execution/.../engine.py` | A4 T13 fee envelope integration; A5 T17 then T18 | No fee/risk/recovery overlap |
| `execution/.../trading_cache.py`, `position_accountant.py` | A5 T09 attribution; A4 T14 accounting consumer; A5 T18 recovery | Sequential; event contract fixed first |
| `execution/.../risk.py`, `risk_baseline_store.py` | A5 T16 then T17 then T18 | One safety task at a time |
| `runtime/.../startup.py` | A5 T19; A2 T10 binding wiring; A5 T18 recovery; A0 T30 worker boundary | T10 and T18 wait for preceding lease release |
| `strategy/core/engine.py`, `sizing.py` | A5 T09 position context; A2 T10 lifecycle; A5 T16 sizing policy | No simultaneous strategy/risk edits |
| `interfaces/.../routes/chart.py` | A2 T07 clock; A0 T21 composition; A7 T22 transport | No overlapping route changes |
| `interfaces/.../routes/lake_query.py` | A2 T08 eligibility/features/ranking; A7 T22 canonical adapter; A0 T29 removal | A1 supplies data contracts, not edits in A2 CTEs |
| `interfaces/.../routes/lake_simulator.py` | A7 T22 adapter replacement; A0 T29 verified dead-loop removal | A3/A4 do not separately repair the legacy loops |
| `walk_forward.py`, `validation.py` | A6 T23 after equity contract T15 | No assumed one-bar-one-equity compatibility |
| `coreClient.ts`, `backtestData.ts`, `frontend/lib/api.ts` | A7 T22 then T25; A0 T29 cleanup | Current external writer must release these paths first |
| Existing test files | Same owner/lease as the production task | A8 adds separate acceptance files; never edits an implementer's assertions to get green |
| `gateway/.../live.py` | A9 T33, T34 (landed), then T35 feed construction and T38 status export | Single A9 writer; T35 and T38 may run together only because neither moves a transition |
| `gateway/.../feed_supervisor.py`, `connection_manager.py` | A9 T34 then T35 | No other lane writes gateway feed state |
| `gateway/.../config.py` | A9 T32 then T37 | Timing table is one reviewed unit |
| `brokers/.../ws_reconnect.py`, `ws_shared.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py` | A9 T36 lifecycle only | Stream lifecycle edits never touch parsing; no concurrent A1 edits; preserves the adapters' documented retry-indefinitely contract |
| `gateway/.../routes/health.py`, `routes/metrics.py` | A9 T38 | Health fields stay additive; A7 notified before any shape change |
| `gateway/tests/load_harness.py` | A9 T39 | A6 holds the recorded-fixture lease for the same task |

Isolated source copies are not enough if tests import the live checkout. Every run asserts resolved import origins and records its baseline hash. Integrate patch bundles including freshly enumerated untracked files; do not use a HEAD-only diff as the deliverable. **Extended 2026-12-10:** section 18 adds the scanner, interface contract, spec validator and golden rows that this matrix omitted.

## 9. Build plan and task registry

### 9.1 Execution protocol and status model

All tasks below are **PLANNED** at document creation. T02, T05, T13, T24 and T28 additionally have external evidence/authorization blockers. No task is READY until required approvals, predecessor integration, real fixtures and file leases exist. That sentence describes this document as written on 2026-12-09; the current status of every task is carried in the execution ledger, not here, and section 16 records the authorization that has since been given.

```mermaid
stateDiagram-v2
  PLANNED --> READY: approved contracts inputs lease
  READY --> IN_PROGRESS: dispatch one task
  IN_PROGRESS --> BLOCKED: missing evidence or conflict
  BLOCKED --> READY: blocker resolved and rechecked
  IN_PROGRESS --> IMPLEMENTED: patch and local evidence
  IMPLEMENTED --> REVIEW_REQUIRED: submitted to A8
  REVIEW_REQUIRED --> IN_PROGRESS: review rejects
  REVIEW_REQUIRED --> VERIFIED: independent verification
  VERIFIED --> INTEGRATED: A0 applies and integrated checks pass
  INTEGRATED --> REVIEW_REQUIRED: later regression invalidates evidence
```

Each task follows this concrete cycle:

- [ ] Assert input/source hashes and refute any stale premise before edits.
- [ ] Run the named regression on approved recorded inputs and capture the failing behavior. A missing real case is BLOCKED, not fabricated.
- [ ] Apply only the task's specified change within its lease.
- [ ] Re-run the regression, direct consumer tests and import/contract checks; capture commands, exit codes and import origins.
- [ ] Prove the regression fails against the baseline in a separate source copy, without reverting the shared tree or weakening assertions.
- [ ] Hand A8 the patch, fresh untracked inventory, fixture hashes, limitations and integration instructions.
- [ ] A0 integrates only after A8 verifies, then reruns affected consumer checks on the integrated source. No automatic commit is part of this cycle.

Registry operational fields for **every** task initially are: `branch/worktree = unassigned`, `files_changed = []`, `tests_executed = none`, `integration_status = not integrated`, `review_status = not reviewed`, `blockers = approval plus named dependencies/evidence`. The Files and Tests fields on cards are planned changes, not completed work. A0 updates these fields per task at dispatch and handoff; an agent completion message alone never advances VERIFIED.

Estimates are focused engineer-days, including implementation and local tests, excluding external evidence wait. T26/T27 separately budget independent gate QA; continuous A8 review and A0 coordination are estimated in section 10. They are planning estimates, not agent wall-clock promises. Risk is regression risk. New file paths are explicitly marked **new**.

Path shorthand is exact: `<package>/.../x.py` means `<package>/src/tradex_<package>/x.py`, except the package `market_data` expands to `market_data/src/tradex_market_data/`. `strategy/core/x.py` means `strategy/src/tradex_strategy/core/x.py`. Unprefixed Python test filenames inherit the explicitly named test directory in their card. BFF means `vibe-trading/backend/`; frontend means `vibe-trading/frontend/`. No proposed new path is evidence of an existing module.

### T00. Approve and rebaseline the execution workspace

**Owner:** A0. **Findings:** all. **AC:** AC01. **Effort:** 1 day. **Risk:** high. **Dependencies:** none. **Contracts:** all. **Parallel:** no implementation before completion.

**Files:** This plan, approved source-copy manifest and patch inventory; no production edits.

**Problem/change:** The checkout has concurrent uncommitted changes and drift after capture. Obtain exclusive integration ownership, enumerate tracked/untracked/ignored relevant source afresh, compare drift to frozen findings, preserve other work, select approved isolated-copy arrangement and record ADR/contract approval. Investigate the AST timeout under controlled resources without weakening its guard. Pin interpreter/dependency-lock evidence and imported source roots.

**Tests/acceptance:** Recheck F1 through F19 where files drifted; archive hashes match; import-origin probe resolves inside approved source; exact architecture timeout disposition is recorded. A failed test remains visible with owner and correction scope. **Integration:** A8 verifies baseline and leases; source approval precedes dispatch.

### T01. Publish and enforce shared schemas

**Owner:** A0. **Findings:** F1,F2,F6,F7,F8,F13,F14,F15,F18. **AC:** AC01,AC02,AC05,AC06. **Effort:** 3 days. **Risk:** high. **Dependencies:** T00. **Contracts:** C01 through C10. **Parallel:** foundation gate.

**Files:** **new** `domain/src/tradex_domain/research.py`; extend `domain/.../events.py`, `protocols.py`; extend `strategy/.../artifacts.py`; **new** `trading/tests/contracts/test_research_contracts.py`.

**Problem/change:** No shared availability/selection/charged-result contract connects all consumers. Encode the field tables, units, enums, validation, exact serialization, immutable identity and existing-model references. Preserve existing Fill/Signal/OrderRequest. Add reservation/correction event decoder cases with backward-readable existing event versions, not fake historic fields. A0 records approved defaults and forbidden client fields.

**Tests/acceptance:** Round-trip existing and new genuine serialized events; Decimal and timezone boundary tests; reject missing strict input hashes, client promotion flags and ambiguous currency; all consuming packages respect import rules. **Integration:** Publish schema digest; any subsequent contract change blocks affected tasks for re-review.

### T02. Qualify and freeze real evidence inputs

**Owner:** A6, with A1 supplying data requirements. **Findings:** F1,F3,F4,F9,F10,F11,F17,F18,F19. **AC:** AC01,AC02,AC03,AC07. **Effort:** 3 days. **Risk:** high. **Dependencies:** T01. **Contracts:** C01,C02,C08,C09. **Parallel:** with T19; blocks data-dependent acceptance.

**Files:** **new** `trading/tests/fixtures/recorded/manifest.json` and provenance-bearing unmodified captures/selected original data files; **new** `trading/tests/contracts/test_recorded_provenance.py`. No generated OHLCV.

**Problem/change:** Source freeze excludes datasets, and authored parity observations are not captures. Inventory actual vendor/session records, permissions and hashes; choose positive/negative scanner, gaps, unequal dates, partial/zero-fill and terminal-exit cases. Pin membership/calendar/action/fee source references separately. Missing cases receive explicit unavailable records and block the associated task.

**Tests/acceptance:** Verify byte hashes, source identity, event ordering and capture method; no generator masquerades as a recorder; changing one input byte invalidates identity. Recorded subsets may select original rows but never alter values. **Integration:** A8 independently checks provenance and required branch observability before any acceptance claim.

### T03. Correct ingestion without inventing observations

**Owner:** A1. **Findings:** F17. **AC:** AC02. **Effort:** 2 days. **Risk:** medium. **Dependencies:** T02. **Contracts:** C01,C02. **Parallel:** first coding batch, not another A1 task.

**Files:** `market_data/.../parquet_storage.py`, `sync_service.py`; `trading/tests/datalake/test_parquet_storage.py`.

**Problem/change:** Incoming duplicates survive and missing volume becomes zero. Deduplicate byte-equivalent same-key observations; quarantine conflicting same-key records unless a source revision rule proves precedence. Validate finite OHLCV, ordering and explicit volume presence at ingestion. Preserve true reported zero volume with provenance; do not rewrite historic unknown zeros as verified data.

**Tests/acceptance:** Replay captured repeated batches; idempotent stored rows; conflicting captured records fail loudly; recorded invalid payloads do not reach the qualified store. If no genuine invalid-payload fixture exists, that branch's qualification stays blocked. **Integration:** A1 publishes counts/quarantine reasons; no production lake rewrite without separate approval.

### T04. Make history and aggregates causal

**Owner:** A1. **Findings:** F1. **AC:** AC02. **Effort:** 3 days. **Risk:** high. **Dependencies:** T03. **Contracts:** C01. **Parallel:** with non-data lanes only.

**Files:** `market_data/.../market_provider.py`, `window_loader.py`; `trading/tests/datalake/test_market_provider.py`, `test_market_window_loader.py`.

**Problem/change:** Bulk resampling uses the full prefetched bucket. Clip constituents by availability before aggregation, emit only qualified closed buckets, and key caches by snapshot/cutoff/completion. Use the existing grid and timezone conversion. Retain explicit forming display views outside the decision contract.

**Tests/acceptance:** For unmodified recorded sessions, changing the accessible suffix after decision time cannot change the prefix result; bulk and ordinary providers agree on qualified windows; M1/M5/D1 boundaries and timezone-equivalent requests agree. **Integration:** A2 consumes the same contract; A8 reproduces the audit's class of leakage without invented prices.

### T05. Add historical membership and action provenance

**Owner:** A1. **Findings:** F3. **AC:** AC03. **Effort:** 4 days. **Risk:** high. **Dependencies:** T04. **Contracts:** C02,C09. **Parallel:** with scanner integration after T04; external evidence blocked until available.

**Files:** `domain/.../universe.py`, `market_data/.../universe_sync.py`, `corporate_actions.py`; **new** `market_data/src/tradex_market_data/universe_history.py`; strict universe and corporate action tests.

**Problem/change:** Current CSVs and archive moves cannot establish historical membership. Load effective/known-at membership and symbol mappings from cited evidence, preserve removed data, and qualify dated action provenance. Feed typed actions to existing backtest action processing without rewriting raw observations.

**Tests/acceptance:** Recorded membership additions/removals/renames select the correct universe before ranking; known-at cutoff prevents future membership/actions; split/dividend positions and bracket rebasing reconcile. No authoritative membership means strict Nifty 500 status remains unavailable. **Integration:** A0 wires actions in T21; A1 does not concurrently edit backtest.py.

### T06. Qualify calendars and coverage before scoring

**Owner:** A1. **Findings:** F3,F4. **AC:** AC02,AC03. **Effort:** 3 days. **Risk:** high. **Dependencies:** T05. **Contracts:** C01,C02. **Parallel:** independent of mechanics/accounting leases.

**Files:** `domain/.../market_calendar.py`; **new** `market_data/src/tradex_market_data/coverage.py`; `window_loader.py`; calendar/window tests and **new** `trading/tests/datalake/test_historical_coverage.py`.

**Problem/change:** Weekday/fixed-hour checks and current-relative partitions do not certify the requested session. Resolve partitions from requested dates, qualify complete calendar evidence including special sessions, and produce per-member coverage before scoring. A1 returns data/coverage APIs for A2, not a competing query implementation.

**Tests/acceptance:** Every eligible member has evaluated, documented-ineligible or missing status; missing rows cannot silently shrink the universe or reweight a selected portfolio; archives remain discoverable. **Integration:** T08 removes the route's 25% admission shortcut using this contract.

### T07. Repair chart scanner clock and warm-buffer cutoff

**Owner:** A2. **Findings:** F1,F5,F19. **AC:** AC02,AC04. **Effort:** 2 days. **Risk:** medium. **Dependencies:** T04. **Contracts:** C01,C03. **Parallel:** with T05; exclusive chart/scanner lease.

**Files:** `interfaces/.../routes/chart.py`, `strategy/core/scanner.py`; `trading/tests/interface/test_chart_backtest.py`, `trading/tests/strategy/test_scanner_timeframe.py`.

**Problem/change:** Chart scanner has no anchor and warm buffers may bypass as-of filtering. Inject a normalized decision clock, enforce the same cutoff on buffered and provider history, and make absent clock/data an explicit error rather than success with empty results.

**Tests/acceptance:** A known real positive scanner case returns expected membership/order; a real no-match case returns an honest empty result; aware and equivalent IST requests agree. No acceptance skip for empty results. **Integration:** Keep response shape until T22; A8 verifies the test fails on the captured baseline.

### T08. Unify screener predicates, ranking and Top N

**Owner:** A2. **Findings:** F2,F4,F5. **AC:** AC03,AC04. **Effort:** 3 days. **Risk:** high. **Dependencies:** T06,T07. **Contracts:** C01,C02,C03. **Parallel:** no other scanner/lake-query writer.

**Files:** `strategy/core/scanner.py`; **new** `strategy/core/selection.py`; `interfaces/.../routes/lake_query.py`; scanner tests and **new** `trading/tests/interface/test_historical_selection_contract.py`.

**Problem/change:** OR-style matching, ignored rank/limit, unstable SQL ties and inclusive current-minute windows disagree. Implement explicit boolean/ranking semantics and a SQL compiler over the same definitions. Reject unavailable features under strict policy. Apply historical eligibility/coverage before scoring; retain selected-but-unexecutable outcomes for T21 instead of dropping/reweighting them.

**Tests/acceptance:** Recorded Python/SQL feature, predicate and rank parity; strict 09:50 cutoff; stable ties; multiple screens and fewer-than-N outcomes; no same-bar hindsight entry. **Integration:** SQL remains a feature/selection accelerator, not a financial simulator.

### T09. Establish attributed strategy ownership

**Owner:** A5. **Findings:** F13,F14. **AC:** AC05,AC06. **Effort:** 5 days. **Risk:** high. **Dependencies:** T02,T11,T19. **Contracts:** C04,C06,C07,C08. **Parallel:** after A5 T19; must finish before A4 T14.

**Files:** `execution/.../trading_cache.py`, `position_accountant.py`; **new** `execution/src/tradex_execution/attribution.py`; `strategy/core/engine.py`; **new** `trading/tests/execution/test_attributed_lots.py`.

**Problem/change:** One strategy_id on an instrument-net Position cannot identify shared holdings. Project per-binding lots from the same fills, supply binding-filtered strategy contexts, and preserve broker net positions. Permit same-direction shared holdings, reject opposing new exposure, and constrain exits/protection to owned quantity. External holdings occupy an explicit unattributed bucket.

**Tests/acceptance:** Captured fill sequences conserve account quantity and fees across two same-stock bindings; one exit cannot reduce another's owned lots; conflicting entries reject; ownership survives replay. **Integration:** A4 owns fee-allocation math in T14; A5 supplies the ownership keys and quantities.

### T10. Connect selection to dynamic strategy bindings

**Owner:** A2. **Findings:** F2,F5,F13. **AC:** AC04,AC05. **Effort:** 4 days. **Risk:** high. **Dependencies:** T08,T09,T19. **Contracts:** C03,C04,C05. **Parallel:** after startup and engine leases release.

**Files:** **new** `strategy/core/orchestration.py`; `strategy/core/engine.py`, `definitions.py`, `routing.py`; `runtime/.../startup.py`; **new** `trading/tests/strategy/test_selection_bindings.py`.

**Problem/change:** Selection does not currently orchestrate the target strategy workflow. Instantiate existing definitions per binding, warm deterministically, deduplicate multi-screen subscriptions and implement entry-only draining. Preserve fills/protection/exits through deselection; stop only flat and terminal.

**Tests/acceptance:** Recorded additions/removals, same symbol across strategies, parameter changes, warmup failure and restart state exercise lifecycle; no entry during warmup/draining; no lost protective management. **Integration:** A0 injects these hooks in T21; no execution imports in strategy.

### T11. Preserve logical orders across partial and zero fills

**Owner:** A3. **Findings:** F6,F9. **AC:** AC06. **Effort:** 4 days. **Risk:** high. **Dependencies:** T02. **Contracts:** C05,C06,C08. **Parallel:** first coding batch, disjoint from A4 fees.

**Files:** `replay/.../backtest.py`, `execution/.../fill_sources.py`; partial/protection tests and **new** `replay/tests/test_recorded_order_lifecycle.py`.

**Problem/change:** Remainder resubmission changes identities and loses entry protection/attribution; zero-fill ACK is not advanced. Advance pending simulated orders on subsequent real observations under original identity. Preserve product, binding, fee-cap family and remaining protection. Count outstanding quantities at terminal state.

**Tests/acceptance:** Genuine captured low-liquidity/zero-fill cases actually enter the branches; cumulative fill never exceeds request; original order cap and protection survive; expiry/cancel releases only terminal remainder. Missing real branch evidence blocks acceptance. **Integration:** A3 hands backtest.py to T12 before A4 T14.

### T12. Correct canonical terminal and multi-symbol execution policy

**Owner:** A3. **Findings:** F2,F6,F9,F10,F11. **AC:** AC02,AC06. **Effort:** 3 days. **Risk:** high. **Dependencies:** T11,T04. **Contracts:** C01,C06,C07. **Parallel:** serialized with T11/T14.

**Files:** `replay/.../backtest.py`; existing chronology/protection tests plus **new** `replay/tests/test_recorded_terminal_calendar.py`.

**Problem/change:** Legacy final-bar and positional-date semantics must not survive migration; canonical stop stress pricing is not qualified realism. Use timestamp-keyed multi-symbol event boundaries, explicit gap/stop/target priority, no fill before decision, and ordinary protection on the final observable bar. Distinguish OHLC execution from adverse stress policy; an unobservable square-off remains unresolved.

**Tests/acceptance:** Real unequal calendars never pair different sessions; recorded final-bar stop and gap cases follow declared policy; dual-hit ambiguity is explicit; 15:15 without later executable evidence fails qualification. **Integration:** T22 retires legacy loops instead of adding parallel fixes to lake_simulator.py.

### T13. Qualify fee schedules and charged-fill itemization

**Owner:** A4. **Findings:** F6. **AC:** AC06. **Effort:** 4 days. **Risk:** high. **Dependencies:** T02. **Contracts:** C06,C09. **Parallel:** first coding batch; exclusive engine fee lease before T17.

**Files:** `execution/.../fees.py`, `fee_processor.py`, `engine.py`; existing fee/rounding tests; **new** `trading/tests/execution/test_recorded_fee_schedule.py`.

**Problem/change:** Product-only schedules and scalar caller overrides cannot qualify dated charges. Resolve effective exchange/product/side/broker schedules, explicit itemization including applicable IPFT, side-specific stamp and order-level brokerage caps. Honor or reject overrides explicitly. Preserve quote/commit separation and persist charged total/components.

**Tests/acceptance:** Reconcile against authorized dated notices and redacted actual contract-note examples to the documented rounding boundary; partial fills share cap correctly; unsupported periods/products refuse qualification. Do not invent statutory rates. **Integration:** External evidence may block; A5 cannot edit engine.py until this lease ends.

### T14. Conserve fees through trades and ownership

**Owner:** A4. **Findings:** F7. **AC:** AC06. **Effort:** 4 days. **Risk:** high. **Dependencies:** T09,T12,T13. **Contracts:** C06,C07. **Parallel:** after mechanics handoff; A5 may work on risk files.

**Files:** `replay/.../backtest.py` fill recorder; `analytics/.../_round_trips.py`; `execution/.../position_accountant.py` only if needed for consistent projection; trade metrics tests and **new** `trading/tests/analytics/test_recorded_fee_conservation.py`.

**Problem/change:** Recorder drops fee/identity and lifecycle trades report zero costs. Retain charged event values and identities; allocate actual costs across entries, partial closes and reversals with exact residual handling. Do not reuse the current per-order/per-fill division as an exact allocator.

**Tests/acceptance:** Charged fees equal closed allocation plus remaining open allocation to the paise; account cash and positions reconcile; no double deduction of fee-inclusive realized P&L; multiple fills of one order do not multiply its cost. **Integration:** Publish canonical TradeRecord semantics before metrics/API tasks.

### T15. Produce timestamped portfolio equity and net metrics

**Owner:** A4. **Findings:** F7,F8,F11,F18. **AC:** AC06,AC08. **Effort:** 3 days. **Risk:** high. **Dependencies:** T14. **Contracts:** C07,C09. **Parallel:** no backtest.py writer; A6 waits before WFO slicing.

**Files:** `replay/.../backtest.py`, `analytics/.../trade_metrics.py`; **new** `trading/tests/analytics/test_portfolio_clock_metrics.py`.

**Problem/change:** Per-candle event count drives annualization and profit factor uses gross trades. Sample one portfolio point per timestamp boundary, retain provenance/stale marks, derive daily performance from qualified sessions, and expose explicit gross versus net measures. Define unavailable/zero-variance/no-loss metric behavior.

**Tests/acceptance:** Reordering equal-time symbol input or adding an inactive instrument cannot change economic metrics; timestamp identity survives serialization; net profit factor/expectancy use net trades; short histories are not annualized as confident evidence. **Integration:** T23 updates all one-bar-one-equity consumers before qualification.

### T16. Enforce account risk and strategy budgets together

**Owner:** A5. **Findings:** F13. **AC:** AC05,AC06. **Effort:** 3 days. **Risk:** high. **Dependencies:** T10,T13. **Contracts:** C04,C05,C07. **Parallel:** with T14/T15, no shared backtest/accounting files.

**Files:** `execution/.../risk.py`, `risk_baseline_store.py`; `strategy/core/sizing.py`; budget/baseline tests and **new** `trading/tests/execution/test_account_strategy_conjunction.py`.

**Problem/change:** Strategy budgets replace account guards, unattributed bucket is mistaken for aggregate, and sizing inputs differ by mode. Always check true account totals plus the requesting budget; use canonical equity, external-flow-adjusted daily baseline and equity high water. Persist account/session/binding scope. Missing durability/equity makes qualified admissions fail closed, not default to notional sizing.

**Tests/acceptance:** Several individually compliant strategies jointly breach account limits and are refused; manual/unattributed holdings count; restart cannot reset a tripped baseline; 0.5% sizing uses identical equity across modes. **Integration:** A0 approves risk definitions, not merely existing flag names.

### T17. Make reservation, dispatch and halt coherent

**Owner:** A5. **Findings:** F14. **AC:** AC06,AC07. **Effort:** 4 days. **Risk:** high. **Dependencies:** T16. **Contracts:** C05,C06,C08. **Parallel:** no other engine/risk writer.

**Files:** `execution/.../engine.py`, `risk.py`, `kill_switch.py`, `sqlite_event_store.py`; reservation/cash-concurrency tests and **new** `trading/tests/execution/test_dispatch_halt_boundary.py`.

**Problem/change:** Check and dispatch have no atomic pending financial commitment. Under one admission coordinator, validate latest account state, reserve and journal intent before external dispatch; register all in-flight work for kill/recovery. Network calls remain outside account locks; late ACKs after halt cancel; UNKNOWN retains reservations. Idempotency reservation is not financial reservation.

**Tests/acceptance:** Deterministic barriers exercise simultaneous requests and kill between check/dispatch/ACK; total admitted commitment never exceeds limits; no permit after halt; no untracked late order; modify/cancel/partial/unknown paths conserve commitments. Use recorded reports, never simulated market observations. **Integration:** A8 inspects lock order and callback boundaries, not just stress-test pass counts.

### T18. Replay durable corrections and uncertain commitments

**Owner:** A5. **Findings:** F15,F14,F13. **AC:** AC06,AC07. **Effort:** 4 days. **Risk:** high. **Dependencies:** T17,T14,T10. **Contracts:** C05,C07,C08. **Parallel:** after startup/accounting lease handoff.

**Files:** `execution/.../reconciliation.py`, `recovery.py`, `engine.py`, `sqlite_event_store.py`; `runtime/.../reconciliation_monitor.py`, `startup.py`; restart/reconciliation tests.

**Problem/change:** Periodic adoption changes cache without replayable cash/position correction; dispatch-only recovery loses financial commitments. Route authorized corrections through one durable sequence-checked economic operation with original evidence. Recover unknown dispatches, reservations, attributed lots and risk state. Keep account/broker stores isolated or explicitly scoped; never replay bare cross-account streams as one book.

**Tests/acceptance:** Recorded snapshots with intervening fills cannot overwrite newer state; crash before/after each commit boundary yields the same ledger; repeated correction ID is idempotent; missing funds/orders causes halt, not fabricated balancing entries. **Integration:** Preserve startup/reconnect full reconciliation and existing partial/out-of-order snapshot guards.

### T19. Bound order-stream initial silence

**Owner:** A5. **Findings:** F16. **AC:** AC07. **Effort:** 2 days. **Risk:** medium. **Dependencies:** T01. **Contracts:** C08. **Parallel:** earliest independent safety task, before T09/T10 startup lease.

**Files:** `runtime/.../feed_monitor.py`, `startup.py`; `trading/tests/runtime/test_order_stream_watchdog.py`.

**Problem/change:** Before the first order frame, age is None forever. Track subscription-attempt/readiness time separately from last frame; require captured broker subscription ACK, heartbeat or qualified REST-health proof within a bounded policy interval. Quiet healthy accounts must not require a trade to prove liveness. Reset restarts the deadline, not an infinite exemption.

**Tests/acceptance:** Recorded never-ready, quiet-healthy, disconnect/reset and recovery signals produce bounded honest readiness; quote-only recovery cannot clear order-stream failure. **Integration:** No broker auth investigation; provider-specific evidence unavailable means readiness remains unqualified.

### T20. Persist immutable experiment attempts and results

**Owner:** A6. **Findings:** F18. **AC:** AC08. **Effort:** 3 days. **Risk:** medium. **Dependencies:** T02. **Contracts:** C09,C10. **Parallel:** first coding batch, no BFF edits.

**Files:** `strategy/.../artifacts.py` under approved contract lease; **new** `execution/.../research_run_store.py`; **new** `execution/tests/test_research_run_store.py`; artifact tests.

**Problem/change:** Saved-run Map and row-count hashes cannot reproduce experiments. Persist extended canonical manifest bytes, job state and content-addressed artifacts; distinguish input identity from attempts; use measured elapsed times. Enforce immutable results, safe artifact names and restart states.

**Tests/acceptance:** Process restart preserves run/result identities; same path with changed content is rejected; interrupted writes cannot produce COMPLETED; no default/demo run materialization. **Integration:** Existing Vibe entity revisions reference Core run IDs, not duplicate economic results.

### T21. Integrate the canonical reference research pipeline

**Owner:** A0. **Findings:** F1,F2,F3,F4,F5,F6,F7,F8,F9,F10,F11,F13,F18. **AC:** AC02 through AC08. **Effort:** 4 days. **Risk:** high. **Dependencies:** T10,T15,T17,T20. **Contracts:** all. **Parallel:** core integration lease, no backtest/chart writer.

**Files:** **new** `replay/.../research.py`; `replay/.../backtest.py` composition seam; `interfaces/.../routes/chart.py` shared construction; **new** `trading/tests/replay/test_reference_research_pipeline.py`.

**Problem/change:** SQL selections and independent simulators bypass configured strategies and canonical economics. Compose qualified membership/history, existing scanner/bindings, account sizer, risk, execution, charged ledger and analytics. Wire real action evidence. Preserve explicitly selected outcomes even when execution is unavailable and fail strict qualification rather than renormalize.

**Tests/acceptance:** The 15-stage reference workflow runs on the qualified recorded session with traceable IDs; three-slot and cash/risk constraints hold; final unresolved orders are visible; all ledger identities reconcile. Each stage must actually execute. **Integration:** A8 reviews integrated outputs before API rollout; this task alone does not declare Gate 1.

### T22. Migrate active research APIs and BFF reports

**Owner:** A7. **Findings:** F6,F10,F11,F12,F18. **AC:** AC08,AC09. **Effort:** 4 days. **Risk:** high. **Dependencies:** T21,T30. **Contracts:** C09,C10 and canonical C07 results. **Parallel:** no shared API/TypeScript writer.

**Files:** `interfaces/.../routes/lake_simulator.py`, `interfaces/.../routes/lake_query.py`; **new** `interfaces/src/tradex_interfaces/routes/research.py`; BFF `services/coreClient.ts`, `services/backtestData.ts`, `routes/backtestRoutes.ts`, `services/duckdbService.ts`, `services/toolRegistry.ts`; `frontend/lib/api.ts`, `frontend/pages/BacktestingLab.tsx` for pending-result handling only; lake parity and BFF honesty/preview tests.

**Problem/change:** Active simulation, dynamic portfolio tools and screener registration consume different economics. Translate every active path to canonical jobs/results; keep existing route shapes temporarily through explicit projections. Remove BFF financial calculations, false WFO, hardcoded elapsed times and predefined runs. Unsupported panels return unavailable. Do not restore removed Lab routes.

**Tests/acceptance:** Direct Core, existing route and BFF consumers expose the same canonical amounts/IDs; timeout/failure never triggers legacy simulation; old INR-misnamed fields translate with declared currency, not silently change units. **Integration:** Record each consumer migration before T29 deletion; default reads do not create experiments.

### T23. Wire genuine walk-forward validation

**Owner:** A6. **Findings:** F12,F8,F18. **AC:** AC08. **Effort:** 4 days. **Risk:** high. **Dependencies:** T15,T21,T30. **Contracts:** C07,C09,C10. **Parallel:** with A7 API/UI work; no financial projection rewrites.

**Files:** `replay/.../walk_forward.py`, `validation.py`; `runtime/.../research_worker.py` exclusive lease after T30; WFO/validation tests and analytics validation report tests.

**Problem/change:** Real producer is separate from saved reports and assumes equity indexing. Use timestamped scored windows, train/optimize only on training data, warm without opening scored positions, purge/embargo by declared time/session boundaries and rerun OOS with fixed selected parameters. Apply actual cost stress to the same OOS inputs. Keep derived promotion thresholds server-owned.

**Tests/acceptance:** Every fold records boundaries, selected parameters, grid statistics, input hashes and OOS counts; no training or warmup position contaminates scored start; perturbing accessible OOS data cannot alter earlier training selection; true insufficient folds fail visibly. **Integration:** Interfaces submit jobs/read reports without importing validation.py or accepting `passed`.

### T24. Prove captured-session decision and state parity

**Owner:** A6. **Findings:** F9,F14,F15,F18,F19. **AC:** AC07. **Effort:** 4 days. **Risk:** high. **Dependencies:** T18,T21,T23. **Contracts:** C01 through C09. **Parallel:** with UI work, not another A6 write task.

**Files:** `trading/tests/parity/test_backtest_live_tape_parity.py` provenance wording; **new** `trading/tests/parity/test_captured_session_parity.py`; replay/tape adapters only where trace extraction requires it.

**Problem/change:** Authored tape/component assertions do not qualify real state equivalence. Compare recorded inputs under normalized identical execution reports after every decision/fill boundary: selections, signals, intents, risk decisions, reservations, positions, protection, cash, fees, equity, trades, metrics and recovery. Preserve useful existing component tests but exclude them from capture qualification.

**Tests/acceptance:** Zero unexplained differences; nonzero selections, intents, fills and charged fees; real partial/zero-fill/restart branches are observed; a deliberately omitted/reordered original event must be detected. Do not modify recorded market values to manufacture a negative control. **Integration:** Missing genuine capture branches block Gate 2, not skipped tests.

### T25. Deliver the existing Vibe research journey

**Owner:** A7. **Findings:** F12,F18,F19. **AC:** AC09. **Effort:** 4 days. **Risk:** medium. **Dependencies:** T22,T23,T29. **Contracts:** C03,C04,C07,C09,C10. **Parallel:** with parity work.

**Files:** `vibe-trading/frontend/pages/BacktestingLab.tsx`, `frontend/lib/api.ts`; existing research consumers under controlled lease; frontend/browser tests; BFF projection changes only if contracted.

**Problem/change:** The UI lacks one honest screen-to-strategy experiment journey and clear qualification. Reuse current controls to select universe/as-of, screener, Top N, strategy artifact, capital/risk and dates; display coverage exclusions, run stages, trades/itemized fees, equity, manifest and genuine validation. Expose unsupported metrics as unavailable. Compare only compatible manifest bases; no synthetic demos.

**Tests/acceptance:** After separate service-start approval, browser-test creation, completion, no matches, missing evidence, queue/cancel/reload, failed validation and comparison. Check saved portfolio/settings/paper account/pixel-office navigation regressions. **Integration:** Operator sees a real recorded-data run before acceptance; unit tests alone cannot mark this task VERIFIED.

### T26. Independently accept Gate 1

**Owner:** A8. **Findings:** F1 through F12,F17,F18,F19 research portion. **AC:** AC02,AC03,AC04,AC06,AC08,AC09. **Effort:** 3 days. **Risk:** high. **Dependencies:** T25,T29. **Contracts:** all research contracts. **Parallel:** independent review, resource-heavy tests run sequentially.

**Files:** **new** `trading/tests/acceptance/test_research_gate.py` and evidence report; no implementation fixes by the reviewer.

**Problem/change:** Local component greens do not prove the complete experiment. Independently verify frozen inputs, causal selections, canonical execution, accounting, net metrics, genuine WFO and active consumer migration. Review branches not exercised and compare baseline regression evidence.

**Tests/acceptance:** AC02/03/04/06/08/09 evidence complete; all relevant failed/timeout tests resolved or gate remains blocked; no unqualified data marketed as Nifty 500 qualification. **Integration:** A0 records verdict/evidence, not a self-certified completion percentage.

### T27. Independently accept Gate 2

**Owner:** A8. **Findings:** F9,F13,F14,F15,F16,F19. **AC:** AC05,AC07. **Effort:** 3 days. **Risk:** high. **Dependencies:** T26,T24. **Contracts:** C04 through C08. **Parallel:** no concurrent full-suite/resource-heavy QA run.

**Files:** **new** `trading/tests/acceptance/test_paper_gate.py`; capture/recovery and operational evidence report.

**Problem/change:** Paper readiness needs integrated decisions, reservations, liveness, recovery and real feed provenance, not only a simulated backtest. Review C05 linearization, unknown-order conservation, corrections and captured parity; observe paper sessions only after explicit authorization.

**Tests/acceptance:** Gate 1 remains valid; AC05/07 complete; proposed minimum five complete market sessions with no unexplained state divergence plus recorded required edge cases. The session count is an approval proposal, not a statistical guarantee. Missing cases block. **Integration:** Mark PAPER_QUALIFIED only with independent evidence IDs.

### T28. Qualify live operations separately

**Owner:** A5, independently verified by A8 and operator. **Findings:** F13,F14,F15,F16. **AC:** AC10. **Effort:** 5 days. **Risk:** high. **Dependencies:** T27. **Contracts:** C05,C06,C08. **Parallel:** no live rollout concurrent with engine changes; separately authorized.

**Files:** Existing broker/runtime safety tests and an operator-approved operational evidence record. No auth/token code exploration or changes implied.

**Problem/change:** Source inspection does not prove venue integration, monitoring or recovery. Validate broker ACK/fill/cancel/modify mapping, redacted contract-note costs, reconnect, scoped balances, unknown orders, alarms, restore and kill/flatten procedures. Start with read-only and paper evidence; live canary size, instruments, loss budget, duration and operator stop authority require separate signed approval.

**Tests/acceptance:** AC10 and all prior gates hold; no unresolved reconciliation/stream failures; documented rollback/flatten procedure demonstrated under authorized scope. No automatic live orders to finish this task. **Integration:** A8/operator sign-off required; deployment and money authorization are distinct from code integration.

### T29. Retire migrated duplicate economics

**Owner:** A0. **Findings:** F6,F10,F11,F12,F18. **AC:** AC01,AC09. **Effort:** 2 days. **Risk:** high. **Dependencies:** T22,T23. **Contracts:** C07,C10. **Parallel:** before A7 T25 shares BFF/API files; A7 waits for lease handoff.

**Files:** `interfaces/.../routes/lake_simulator.py`, economic CTEs in `lake_query.py`, BFF `backtestData.ts`; direct/string/dynamic caller tests.

**Problem/change:** Unused legacy loops become attractive fallback paths. After every known caller is migrated and verified, delete independent simulation/financial formulas and false validation adapters. Keep feature SQL and response translation only where an active supported consumer needs it.

**Tests/acceptance:** Whole-snapshot reference search plus direct consumer tests proves no active route/tool path reaches old economics; tests assert unsupported legacy options fail explicitly. Do not delete unrelated pages/components. **Integration:** Preserve prior source archive and original unqualified artifacts for explanation; do not revive wrong accounting as rollback.

### T30. Isolate and bound research execution

**Owner:** A0. **Findings:** F18 and workload safety dependency. **AC:** AC08,AC09,AC10. **Effort:** 3 days. **Risk:** high. **Dependencies:** T18,T21. **Contracts:** C09,C10. **Parallel:** no startup/worker writer until handoff to T23.

**Files:** **new** `runtime/.../research_worker.py`; `runtime/.../startup.py` only for separation guard; Core dependency wiring; **new** `trading/tests/runtime/test_research_isolation.py`.

**Problem/change:** Long research computation must not share the live event loop, mutable account book or writer DB. Run one bounded local worker with separate run/runtime directories, immutable data inputs, one active/two queued jobs and cooperative cancel between event boundaries. Research composition must not instantiate live brokers. Public requests cannot change worker executable or artifact paths.

**Tests/acceptance:** Worker death produces INTERRUPTED, no lost live state; queue overflow returns 429; cancellation preserves partial artifacts as incomplete; compare captured live-loop latency before/during approved research load and require no more than 10% p99 increase plus no missed safety deadline. Measure baseline first; if thresholds cannot be measured, isolation qualification stays blocked. **Integration:** Starting or rewiring services remains a separate operator action.

### T31. Anchor the runtime root and extend the test guard to the trading subtree

**Owner:** A0. **Findings:** F20. **AC:** AC10. **Effort:** 2 days. **Risk:** medium. **Dependencies:** T01. **Contracts:** C10. **Parallel:** independent of every other lane; it touches no leased file.

**Files:** `domain/src/tradex_domain/paths.py`; `config/src/tradex_config/schema.py`; `config/src/tradex_config/env.py`; the repository `conftest.py` and `trading/pyproject.toml`; **new** `trading/tests/runtime/test_runtime_root_resolution.py`.

**Problem/change:** A relative `TRADEX_RUNTIME_DIR` is accepted verbatim, so the runtime root becomes current directory dependent again. The operator `.env.local` holds `TRADEX_RUNTIME_DIR=./runtime` and the lake route copies that file into the process environment at runtime, which splits broker token state, the single writer lock and the runtime caches per working directory. Separately, `trading/pyproject.toml` carries its own pytest configuration, so a run under `trading/` never loads the repository root conftest, and the session runtime pin and the runtime tree guard are silently absent for that subtree. Resolve the runtime root to an absolute path or refuse a relative value loudly at boot, and make the root conftest reach the `trading/` subtree.

**Tests/acceptance:** A relative runtime root is rejected or resolved to an absolute path, and the error names the offending variable. The runtime root is identical for two different current directories. The repository conftest applies to a `trading/` test run, and the runtime tree guard reports a write into the repository `runtime/` directory. No test writes into the operator runtime directory.

**Integration:** The operator `.env.local` is a local secret file and is never modified by this task. The correction to the operator value is an operator action, recorded in the runbook, not a code change. A0 owns the shared config and domain path resolution here because no other card holds those files.

**Progress note, 2026-12-09.** The card was split in two by its own acceptance criteria, and only the first half is implemented. The domain half is done: `tradex_domain.paths.default_runtime_dir` now anchors a relative `TRADEX_RUNTIME_DIR` to the repository root, normalises it, expands a `~` value and reports the variable by name, while an absolute value is still used exactly as written. The new file `domain/tests/test_runtime_root_resolution.py` (7 tests) carries the proof, and one cross layer test was added to `config/tests/test_runtime_dir_resolution.py`. The second half, making the repository root conftest reach the `trading/` subtree, changes `trading/pyproject.toml` and the root `conftest.py`. Both are test configuration files, and configuration changes are outside this cycle's standing approval, so that half is recorded as an open approval item in the task ledger rather than implemented on the side. The measured reason it still matters: with the root conftest absent, a `trading/` subtree run writes into the operator runtime tree at `<repo>/runtime` instead of a session temporary directory.

### 9.2 Gateway reliability lane (A9, T32–T40)

Added 2026-12-09 from `docs/architecture-review/2026-12-09-gateway-live-feed-architecture-review.md`. **Full cards, contracts C11/C12 and the file-level lease matrix live in `docs/superpowers/plans/2026-12-09-gateway-reliability-workstream.md`; that file is the card source, the ledger is the status source, and this table is the programme index.** Identifier note: this lane originally claimed `T31` and `AC09`/`AC10`, which collided with `T31` (runtime root, A0) and `AC09`/`AC10` above; the lane is renumbered `T32`–`T40` and `AC11`–`AC14`, and its Phase 0 baseline task is retired as `G0` because it completed in `bfc2e9da`/`372adbaf`. `T33`/`T34` keep their numbers to match the commits already on `main`.

| Task | Title | Depends | AC | Status on the tree (verified, not asserted) |
|---|---|---|---|---|
| T32 | C11/C12 contracts and the timing budget table | G0 | AC11, AC13 | **done, committed within `7433d7ce` (the T35 commit).** Five gateway rows are one config table with five boot-rejected shape guards; the hub reads it. C12 amended: `halt_after > max cooldown` dropped (false at 60s/120s), reconnect ladder left to the broker layer. **A8 reviewed and A0 verified: APPROVE WITH FINDINGS (ledger section 19)** |
| T33 | Explicit feed FSM, characterization-preserving | T32 | AC11 | **landed** `d21619e0`, `test_live_fsm.py`. **A8 reviewed and A0 verified: APPROVE WITH FINDINGS, two bypasses and no edge table (ledger section 19)** |
| T34 | Actor single-owner supervisor | T33 | AC11 | **landed, partial** `cc5659c0`; `_switch_lock` still spans broker I/O. **A8 reviewed and A0 verified: REJECT, AC11 is not met; the remainder is carried by T36 (ledger section 19)** |
| T35 | ConnectionManager: socket budget and generation fencing | T32, T34 | AC12 | not started; no *connection* generation exists, but `generation` is already a mint gate in `brokers/src/tradex_brokers/common/token_lifecycle.py:238` — T35 reuses that idiom and names its fence distinctly |
| T36 | Connector workers, per-stream lifecycle, close-before-open | T34, T35 | AC11, AC12 | not started; also carries T34's I/O remainder and the A5 T19 watchdog-reset handoff |
| T37 | Breaker, half-open probe, failback dwell, timing retune | T35, T36 | AC13 | not started; no dwell exists, but a HALF_OPEN breaker **does** (`brokers/src/tradex_brokers/common/resilience.py:234`, REST path) — T37 aligns with it instead of writing a second one |
| T38 | Readiness semantics, bulkheads, observability | T33 | AC14 | not started; `routes/health.py` readiness ignores feed state; 2 unlabelled counters only |
| T39 | Chaos, soak, recorded-session and 30-min MCX evidence | T37, T38 | AC13, AC14 | not started; harness injects method failures, not socket failures |
| T40 | Programme integration and gateway readiness gate | T39 | AC11–AC14 | not started |

Parallelism available now: T32 has landed, so **T35** and **T38** are both unblocked and touch disjoint files (`connection_manager.py` + `live.py` construction path vs `routes/health.py` + `routes/metrics.py`). T34's I/O remainder waits for T35's manager. T37 is strictly after T35 and T36. **Corrected 2026-12-10:** the cells above are the 2026-12-09 snapshot; seven commits naming T35 to T39 are now on `main` (`7433d7ce` to `bea79115`, 11:59 to 12:37 IST), unreviewed, and ledger section 45 records them without advancing any status.

## 10. Dependency graph, parallel schedule and effort

### 10.1 Orchestration and integration control

```mermaid
flowchart TD
  USER[Operator approvals and constraints] --> A0[A0 architecture contracts and leases]
  A0 --> A1[A1 historical integrity]
  A0 --> A2[A2 selection and bindings]
  A0 --> A3[A3 execution mechanics]
  A0 --> A4[A4 accounting and metrics]
  A0 --> A5[A5 risk recovery safety]
  A0 --> A6[A6 evidence replay validation]
  A0 --> A7[A7 API and Vibe]
  A1 --> PK[Task patch and evidence bundle]
  A2 --> PK
  A3 --> PK
  A4 --> PK
  A5 --> PK
  A6 --> PK
  A7 --> PK
  PK --> A8[A8 independent review and reproduction]
  A8 -->|reject| A0
  A8 -->|verified| INT[A0 incremental integration]
  INT --> REG[Integrated consumer regressions]
  REG --> G[Independent gate decision]
  G --> USER
```

A0 may integrate one verified task while unrelated agents continue. There is no requirement to wait for every lane. A8 reviews actual bundles and connected code, not summaries alone. A8 reports a blocking problem back to its owner; the reviewer does not make the risky code appear green by changing the test.

### 10.2 Task dependency DAG

This graph is authoritative together with the task-card dependency fields. There are 32 tasks and no dependency cycles.

```mermaid
flowchart TD
  T00 --> T01
  T01 --> T02
  T01 --> T19
  T02 --> T03
  T02 --> T11
  T02 --> T13
  T02 --> T20
  T03 --> T04
  T04 --> T05
  T04 --> T07
  T04 --> T12
  T05 --> T06
  T06 --> T08
  T07 --> T08
  T11 --> T09
  T02 --> T09
  T19 --> T09
  T11 --> T12
  T08 --> T10
  T09 --> T10
  T19 --> T10
  T09 --> T14
  T12 --> T14
  T13 --> T14
  T14 --> T15
  T10 --> T16
  T13 --> T16
  T16 --> T17
  T17 --> T18
  T14 --> T18
  T10 --> T18
  T10 --> T21
  T15 --> T21
  T17 --> T21
  T20 --> T21
  T18 --> T30
  T21 --> T30
  T21 --> T22
  T30 --> T22
  T15 --> T23
  T21 --> T23
  T30 --> T23
  T18 --> T24
  T21 --> T24
  T23 --> T24
  T22 --> T29
  T23 --> T29
  T22 --> T25
  T23 --> T25
  T29 --> T25
  T25 --> T26
  T29 --> T26
  T01 --> T31
  T26 --> T27
  T24 --> T27
  T27 --> T28
```

The longer dependency chain is intentional. Live admission, same-stock ownership and economic integration touch common files and state. Launching eight unrestricted writers does not remove those dependencies.

### 10.3 Complete scheduling registry

Earliest start/end are working-day offsets from T00 start, not calendar promises. They assume predecessors are independently verified and integrated at their modeled finish, real evidence is available, and approval is immediate. Continuous review buffers are added below. One implementation task per agent at a time; this schedule has no same-owner overlap.

| Task | Owner | Status | Dependencies | Days | Earliest start to end |
|---|---|---|---|---:|---|
| T00 | A0 | IMPLEMENTED | none | 1 | 0 to 1 |
| T01 | A0 | IMPLEMENTED | T00 | 3 | 1 to 4 |
| T02 | A6 | IMPLEMENTED | T01 | 3 | 4 to 7 |
| T03 | A1 | IMPLEMENTED | T02 | 2 | 7 to 9 |
| T04 | A1 | PLANNED | T03 | 3 | 9 to 12 |
| T05 | A1 | PLANNED | T04 | 4 | 12 to 16 |
| T06 | A1 | PLANNED | T05 | 3 | 16 to 19 |
| T07 | A2 | PLANNED | T04 | 2 | 12 to 14 |
| T08 | A2 | PLANNED | T06,T07 | 3 | 19 to 22 |
| T09 | A5 | PLANNED | T02,T11,T19 | 5 | 11 to 16 |
| T10 | A2 | PLANNED | T08,T09,T19 | 4 | 22 to 26 |
| T11 | A3 | PLANNED | T02 | 4 | 7 to 11 |
| T12 | A3 | PLANNED | T11,T04 | 3 | 12 to 15 |
| T13 | A4 | PLANNED | T02 | 4 | 7 to 11 |
| T14 | A4 | PLANNED | T09,T12,T13 | 4 | 16 to 20 |
| T15 | A4 | PLANNED | T14 | 3 | 20 to 23 |
| T16 | A5 | PLANNED | T10,T13 | 3 | 26 to 29 |
| T17 | A5 | PLANNED | T16 | 4 | 29 to 33 |
| T18 | A5 | PLANNED | T17,T14,T10 | 4 | 33 to 37 |
| T19 | A5 | IMPLEMENTED | T01 | 2 | 4 to 6 |
| T20 | A6 | IMPLEMENTED | T02 | 3 | 7 to 10 |
| T21 | A0 | PLANNED | T10,T15,T17,T20 | 4 | 33 to 37 |
| T22 | A7 | PLANNED | T21,T30 | 4 | 40 to 44 |
| T23 | A6 | PLANNED | T15,T21,T30 | 4 | 40 to 44 |
| T24 | A6 | PLANNED | T18,T21,T23 | 4 | 44 to 48 |
| T25 | A7 | PLANNED | T22,T23,T29 | 4 | 46 to 50 |
| T26 | A8 | PLANNED | T25,T29 | 3 | 50 to 53 |
| T27 | A8 | PLANNED | T26,T24 | 3 | 53 to 56 |
| T28 | A5 | PLANNED | T27 | 5 | 56 to 61 |
| T29 | A0 | PLANNED | T22,T23 | 2 | 44 to 46 |
| T30 | A0 | PLANNED | T18,T21 | 3 | 37 to 40 |
| T31 | A0 | IMPLEMENTED | T01 | 2 | 4 to 6 |

Per-card files, tests, acceptance, regression risk and parallel restrictions are part of each registry row. The registry's Status column is the plan of record as of the date below; the live status, the files changed, the tests executed, the integration state and the review state of each task are carried in the execution ledger `docs/architecture-review/2026-12-09-blueprint-task-ledger.md`, which is the only place a status is advanced. As of 2026-12-09 the rows above read IMPLEMENTED for T00, T01, T02, T03, T19, T20 and T31, which means implemented in the live working tree and independently reviewed; nothing in the convergence lane T00 to T31 is integrated or committed, and no convergence lane row is VERIFIED or INTEGRATED yet. The one open half of T31 is its pytest configuration change, which the ledger records as an approval item with the exact proposed diff, because it touches `trading/pyproject.toml` and the root `conftest.py`. **Corrected 2026-12-10:** that snapshot is superseded and the Status column above is stale for six rows, T04, T06, T07, T08, T11 and T13. The ledger now records twelve implemented tasks, six verified review rows, G0 as INTEGRATED and an A8 rejection of T34, and the gateway lane's four commits are on `main`. The column is deliberately left as the 2026-12-09 snapshot rather than edited, because this document is not the place a status is advanced; read the ledger's section 1 table for current state.

### 10.4 Engineering sequence and first batch

```mermaid
flowchart LR
  M0[Approve baseline contracts and leases] --> E[Freeze real evidence]
  E --> M1[Causal history and scanner slice]
  E --> F[Fill mechanics and fees]
  E --> P[Manifest persistence]
  M1 --> S[Historical selection and bindings]
  F --> A[Conserved accounting and metrics]
  S --> R[Account risk and admission]
  A --> C[Canonical reference integration]
  R --> C
  P --> C
  C --> W[Bounded worker and API migration]
  W --> V[Genuine validation and Vibe journey]
  V --> G1[Gate 1]
  G1 --> G2[Gate 2 with capture and recovery]
  G2 --> G3[Separately authorized Gate 3]
```

**First approval milestone M0:** T00 and T01. Approval covers architecture choices, exact schemas, policy recommendations, lease order and evidence requirements. It does not claim they are implemented already.

**First execution batch after M0:** A6 T02 real evidence inventory and A5 T19 bounded stream readiness, in parallel if both have their required existing recorded health evidence. A1/A2/A3/A4/A7 may inspect their input contracts read only; they do not start dependent edits.

**First broad coding batch after T02:** A1 T03 ingestion, A3 T11 logical fill lifecycle, A4 T13 fee schedules, A6 T20 manifest persistence. These have disjoint write sets. Do not launch a lane whose required recorded fixture or dated fee evidence is still missing. A8 starts independent checks as each bundle arrives. A2 starts T07 after T04; A5 starts T09 after T11 and T19; A7 starts code only when canonical backend results exist.

**Batch adjustment after the T02 inventory, 2026-12-09.** T02 measured which real evidence exists and which does not, so two lanes of that batch cannot be launched as written. T13 needs a dated fee schedule and there is none: the rates are hardcoded constants with no effective date dimension. T11 needs captured partial and zero fill cases and there are none. Both lanes stay PLANNED with a named blocker instead of running on invented rates or invented fills. The batch that actually launched is A1 T03, A6 T20 and A0 T31, with A8 reviewing each bundle as it arrives. A1 continues to T04 when T03 is verified, and A2 follows with T07. T09 waits for T11, and T13, T14, T21, T26 wait for a dated fee schedule to exist as data.

**Recommended first visible implementation milestone M1:** T03, T04 and T07, supported by T02. Show causal historical windows and a real positive scanner result through the existing Core route, with unavailable evidence shown honestly. Do not claim historical Nifty 500, full reference workflow or Gate 1 complete. No new UI shell or demo dataset is needed. An application demo waits for service-start approval.

### 10.5 Effort and critical path

| Owner | Task effort, engineer-days |
|---|---:|
| A0 | 15 |
| A1 | 12 |
| A2 | 9 |
| A3 | 7 |
| A4 | 11 |
| A5 | 23 |
| A6 | 14 |
| A7 | 8 |
| A8 gate QA | 6 |
| **Total task estimates** | **105** |

Add **12 to 18 engineer-days** for continuous independent review, coordination and integration handoffs, plus **20 to 30 engineer-days** of implementation uncertainty. Recommended total planning envelope: **137 to 153 engineer-days**, excluding market-data acquisition, broker approvals and observation waiting periods.

The computed earliest dependency path is **61 working days** through Gate 3, with Gate 1 at day 53 and Gate 2 at day 56. One maximum-length path is:

```text
T00 -> T01 -> T02 -> T03 -> T04 -> T05 -> T06 -> T08 -> T10
    -> T16 -> T17 -> T18 -> T30 -> T22 -> T29 -> T25
    -> T26 -> T27 -> T28
```

T21 ties T18 on the approach to T30; T23 ties T22 before T29. Continuous review/rework can add roughly 10 to 20 working days to the path, giving an initial **14 to 17 working-week** programme envelope before external waiting. Agent concurrency is not a justification for dividing 105 days by eight. A5 is the largest effort owner, while the critical chain also crosses data, selection and UI. Missing historical membership, qualified fee schedules, captures or live authorization can extend the calendar indefinitely.

## 11. Acceptance, QA and value provenance

### 11.1 Acceptance criteria

These criteria express the supplied requirements and the proposed measurable evidence, not achieved results.

| ID | Acceptance requirement | Implementing tasks |
|---|---|---|
| AC01 | Identified source/input baseline, approved contracts, controlled ownership, no unapproved infrastructure or duplicate economic authority | T00,T01,T02,T29 |
| AC02 | Only available observations influence each decision; finite authentic data, correct timezone/calendar and no same-bar hindsight | T03,T04,T06,T07,T12,T21,T26 |
| AC03 | Historically eligible universe and complete declared coverage are resolved before screening; no survivorship proxy disguised as qualification | T05,T06,T08,T21,T26 |
| AC04 | Configurable boolean/multi-timeframe screening and deterministic Top N feed the selected strategy, with real positive and empty cases | T07,T08,T10,T21,T26 |
| AC05 | Multiple screeners/strategies, same-stock ownership, dynamic binding lifecycle and conjunctive budgets are explicit and enforced | T09,T10,T16,T27 |
| AC06 | Order lifecycle, fees, cash, ownership, protection, net trades and timestamped metrics reconcile, including partial/unknown/terminal cases | T11,T12,T13,T14,T15,T16,T17,T18,T21,T26 |
| AC07 | Captured inputs produce zero unexplained normalized decision/state differences; reservations, liveness and recovery remain safe | T02,T17,T18,T19,T24,T27 |
| AC08 | Immutable reproducible experiments, measured attempts and genuine train/optimize/OOS/cost-stress results, no client-supplied promotion | T15,T20,T21,T22,T23,T30,T26 |
| AC09 | Existing Vibe consumers use canonical results, preserve working routes/features, expose gaps and complete a browser-demonstrated journey | T22,T25,T29,T30,T26 |
| AC10 | Separately authorized live integration, reconciliation, recovery, kill, monitoring and bounded workload isolation are demonstrated | T28,T30 |
| AC11 | Every client-visible feed transition comes from the single supervisor FSM, and no supervisor lock is held across a broker network call | T32,T33,T34,T36 |
| AC12 | Provider socket limits are never exceeded under reconnect storm, the per-account cross-process scope is declared and monitored, and superseded-generation callbacks are dropped and counted, never published | T35,T36 |
| AC13 | The gateway timing table is one boot-validated unit; under simulated silent upstream there is at most one switch per genuine drop and no loop over 10 simulated minutes, halt follows sustained `NO_FEED` only, recovery lands under 10s after the first post-drop tick, and one silent instrument never switches brokers | T32,T37 |
| AC14 | `/v1/history` survives a switch storm, `/v1/health` readiness reflects feed state, every transition is one structured log line, and a 30-minute MCX session with injected connection failure passes the evidence packet | T38,T39,T40 |

### 11.2 Gate evidence

| Gate | Required evidence | Explicit blockers |
|---|---|---|
| Gate 1, research | Qualified historical membership/calendar/actions, authentic coverage, causal selection, canonical strategy execution, reconciled net money, genuine validation and reproducible run through active consumers | F1 through F12, F17/F18, research portion of F19; any missing data/rate authority; unresolved relevant test failure |
| Gate 2, paper | Gate 1 plus captured-session parity, same-stock ownership, atomic commitment, realistic declared lifecycle, feed readiness, unknown-order/restart/correction proof and approved observation window | F9,F13 through F16,F19; absent actual edge-case captures or incomplete state comparison |
| Gate 3, live | Gate 2 plus broker-specific order/fee verification, scoped account reconciliation, operational drills, monitoring, restore and separately approved live canary | Missing operator/venue authorization, unresolved external state, untested safety scenario or workload interference |

A later UI feature or passing fee suite never overrides a failed earlier gate. Qualification belongs to a versioned combination of code, data, strategy, execution model, policies and evidence, not permanently to the repository.

### 11.3 Financial and temporal test oracles

* **Causality:** query a real captured prefix and the same prefix within a longer real session. Values available at the decision must match. Do not alter future prices to force a result.
* **Coverage:** compare expected historical membership/session windows with actual source records. Counts of directories, row counts or successful SQL execution are insufficient.
* **Ranking:** compare the reference evaluator with SQL on the same eligible member set and feature snapshot, including stable ties and unknown values.
* **Execution:** prove the tested branch actually executes. A test named partial fill is invalid evidence if its recorded liquidity always fills the whole order.
* **Accounting:** independently sum charged fill events, allocated fees, cash and marked holdings. Core-to-Core equality alone can repeat the same bug.
* **Metrics:** compare known formulas against timestamped canonical outputs; preserve meaning of gross/net and units. Verify invariance to equal-time symbol ordering and inactive subscriptions.
* **Replay:** compare each event boundary and show the first divergence, not only final equity. Include protection, pending reservations, cash, timestamps and fees omitted by the older component suite.
* **Recovery:** exercise interruptions around durable boundaries using captured reports and actual journal events. Duplicate/reordered delivery is a transport condition; do not invent market observations.
* **Validation:** audit folds and input lineage, selected parameters, embargo/warmup and flat scored start. A four-part equity chart is never WFO.
* **UI:** use real server results and failures, including unavailable states; verify in a browser after authorized service start. No hardcoded success cards or synthetic screenshots.

### 11.4 Test execution boundaries

The frozen baseline test is evidence, not a clean test gate. Before implementation, record and resolve the AST timeout without bypassing it. Existing tests with constructed market observations may remain as legacy component tests, but do not run them as evidence of recorded-data qualification or add more fabricated fixtures. A8 inventories this distinction before selecting suites.

Use the approved isolated source root and actual interpreter. Set source paths before imports; verify resolved `__file__` locations. Use a separate temporary runtime directory and no writes to the production lake. A read through ParquetStorage can quarantine a file or create directories, so data probes must use isolated/read-only inputs rather than assume reads cannot mutate.

Run targeted tests after each task and affected consumer tests after each integration. Resource-heavy suites run sequentially on this host, not concurrently with several agents' full runs. Contract/import tests, type checking and browser testing each prove different properties; none replaces the others. Record actual commands, complete exit codes, duration, source/input hashes, skips and observed branches. A skip on required acceptance means BLOCKED.

### 11.5 Value sourcing

| Produced value | Authoritative source |
|---|---|
| Historical eligible members and exclusions | Dated, known-at membership plus C02 coverage, not current CSV count |
| Calendar/session close/expected intervals | Versioned qualified calendar evidence |
| Available prices, volume and features | Original observations under C01 cutoff; versioned indicator definitions |
| Momentum/volume/breakout thresholds | Validated ScreenSpec inputs, not UI-invented defaults |
| Top N and selection IDs | C03 rank policy and fully recorded evaluated result |
| Strategy and stop/target policy | Selected StrategyArtifact and parameters; 1:2 target intent relative to configured stop distance |
| Initial capital, risk fraction and slots | Supplied reference request, ₹5,000,000, 0.005 and 3 |
| Current sizing equity | Canonical marked C07 equity at the decision boundary |
| Quantity, permitted exposure and reservation | Existing PositionSizer plus C05 account/binding policy and contract lot/tick evidence |
| Fill price/quantity/status | Recorded broker report, or named model applied to actual observations; source distinguished |
| Fees | Qualified schedule plus FeeProcessor committed charge, or actual booked broker fee evidence |
| Cash, positions, attributed lots and equity | Fold of durable economic events, not BFF reconstruction |
| Net trades and metrics | C07 allocation and named analytics definitions |
| 15:15 exit price | Actual later executable observation/report, never invented terminal close |
| Dataset and result identities | Full file/content digests and canonical manifest/result bytes |
| Elapsed time and run state | Measured worker monotonic duration and durable job transitions |
| WFO and promotion | Existing producer's real train/OOS/stress evidence with server-owned thresholds |
| UI labels, currency and qualification | Explicit canonical contract fields, never inference from endpoint name |

## 12. F1 through F20 disposition and task traceability

All statuses below mean **source-revalidated in S**, not newly runtime-reproduced and not certified against later checkout drift. **Traceability convention, added 2026-12-10 (review finding 8):** this table lists every task that owns or fixes a finding. A task card may additionally name a finding it enables, consumes or accepts as a gate dependency without owning the fix, so a card naming a finding whose row does not list it is deliberate. The six cases where this table listed a task whose card did not name the finding were reconciled in the cards on 2026-12-10: F1 added to T07, F2 and F9 to T12, F11 to T15, and F9 and F14 to T24.

| Finding | Frozen disposition and important qualification | Resolution and proof tasks | Gate |
|---|---|---|---|
| F1 | Open. Bulk resamples full prefetch before cutoff; ordinary provider clips first. Neither gives sufficient aggregate completion. E03 | T04,T07,T21,T26 | 1 |
| F2 | Open. SQL includes complete decision minute and allows equal-time entry open; prior-day feature windows do exist. E05 | T08,T10,T12,T21,T26 | 1 |
| F3 | Open. No qualified dated membership path. Typed corporate actions have ex_date and engine processing already exists; provenance/wiring is missing. E04,E13 | T02,T05,T06,T21,T26 | 1 |
| F4 | Open. Current-relative partitions, directory counts, low admission threshold and missing-execution inner-join attrition persist. E05 | T06,T08,T21,T26 | 1 |
| F5 | Open. Chart scanner lacks clock/history anchor; simply adding aware now does not solve naive comparisons or warm-buffer cutoff. Runtime already has a wired scanner. E06,E20 | T07,T08,T10,T26 | 1 |
| F6 | Open. SQL/daily/portfolio/canonical cost and execution policies diverge; dated fee authority not established. E10,E12,E14 | T11,T12,T13,T21,T22,T29,T26 | 1 |
| F7 | Open. Recorder drops charged fees and lifecycle trades emit costs=0. Net profit-factor correction is also required. E13,E15 | T14,T15,T26 | 1 |
| F8 | Open. Per-symbol Candle events become equity periods; WFO/stress consumers also assume input-bar indexing. E13,E16 | T15,T23,T26 | 1 |
| F9 | Open. Ordinary remainder identity/protection and initial zero-fill lifecycle remain wrong; some protective settlement code already works. E10,E13 | T11,T12,T24,T27 | 1/2 |
| F10 | Open. Daily legacy simulator bypasses protection on final bar. E14 | T12,T22,T29,T26 | 1 |
| F11 | Open. Portfolio legacy loop aligns row offsets instead of session identities. E14 | T12,T15,T22,T29,T26 | 1 |
| F12 | Open. BFF four equity slices still published as walk_forward; genuine library exists elsewhere. E16,E22 | T22,T23,T29,T26 | 1 |
| F13 | Open. Strategy limits replace account policy; None bucket is not aggregate. Strategy baseline persistence exists, but same-stock attribution is inadequate. E11 | T09,T10,T16,T18,T27 | 2 |
| F14 | Open. Initial check/dispatch/halt interval lacks financial reservation. Existing cached-residual/UNKNOWN/fill/cancel protections are not absent. E10,E11,E29 | T17,T18,T24,T27 | 2/3 |
| F15 | Open. Periodic adoption is guarded but not a replayable economic correction; startup reconciliation is broader and reusable. E19,E30 | T18,T24,T27,T28 | 2/3 |
| F16 | Open. Never-active order stream never becomes stale. Health proof must not require an actual trade. E20 | T19,T27,T28 | 2/3 |
| F17 | Open. Incoming duplicates, volume coercion and incomplete finite checks are boundary defects, not proof existing lake data is contaminated. E02 | T02,T03,T26 | 1 |
| F18 | Open. Row-count identity, hardcoded duration, Map runs and split source lineage are not reproducible experiments. E17,E22,E26 | T15,T20,T21,T22,T23,T26 | 1 |
| F19 | Open. Authored recorder input and empty/skip scanner assertions do not qualify a capture; useful non-vacuous component assertions still exist. E25 | T02,T07,T24,T26,T27 | 1/2 |
| F20 | Open. Added 2026-12-09 from the first batch's regression run. `default_runtime_dir()` trusts `TRADEX_RUNTIME_DIR` verbatim, the operator `.env.local` holds the relative `./runtime`, and the lake route copies that file into the process environment at runtime, so the runtime root, the writer lock and the token state become current directory dependent again. Measured: the variable read `None` and then `./runtime` across a `trading/tests` session, and two runtime lock assertions failed only when the interface tests ran first in the same process. E31 | T31, card at `:1113`, is that card: the runtime root resolution half is implemented and A8 reviewed, and the test configuration half, the repository root conftest reaching the `trading/` subtree, is open and needs engineer approval (ledger section 13). **Corrected 2026-12-10 (review finding 9).** | 3 |

Additional dependencies uncovered here are included in these tasks, not silently renumbered as new audit findings: attributed lots (T09), net profit factor (T15), partial fee allocation (T14), WFO timestamp/flat-start behavior (T23), account scope and intent-only recovery (T18), calendar evidence (T06), and source/import-origin isolation (T00). F20 is the one finding added after the plan was written. It is recorded here rather than folded into an existing card, because it touches the runtime root contract and the test configuration, and only the runtime root half has a card (T31); the test configuration half is an approval item (ledger section 13). **Corrected 2026-12-10:** T31, card at `:1113`, is that card and names F20.

## 13. Safe migration, retirement and regression control

### 13.1 Consumer migration ledger

| Existing surface | Migration target | Preservation requirement |
|---|---|---|
| Chart canonical backtest | Corrected canonical composition | Same supported route behavior, explicit provenance and fees |
| Interactive Backtesting Lab | C10 canonical run plus result projection | Existing parameters either map exactly or return a clear unsupported-policy error |
| Dynamic portfolio tool | Canonical multi-symbol RunSpec | Prompt/tool identity remains; capital/cost assumptions become explicit inputs |
| Screener backtest/report registration | Selection artifact plus actual configured strategy run | Selected symbols cannot be mistaken for strategy trades |
| Saved runs/detail/preview/code/attribution | Durable Core run and actual artifact reads | Legacy artifacts remain visible as unqualified, not silently regenerated |
| Artifact revisions and schedule records | Existing entity persistence referencing immutable run IDs | Preserve revision conflicts and CRUD; no claim that schedule records execute jobs |
| Removed Research Lab/proposal routes | Stay removed | No resurrection during migration |
| Portfolio connections/settings/paper accounts/pixel office | Existing behavior, regression only | No unrelated redesign, store migration or fixture replacement |

### 13.2 Migration phases

1. Establish baseline and contracts, then correct canonical components in place.
2. Exercise canonical composition on offline approved inputs. Old results are diagnostic comparison only, never the oracle for wrong economics.
3. Migrate one active API consumer at a time in T22 using explicit response translation. Do not add a hidden runtime toggle that switches to legacy accounting after a failure.
4. Wire genuine validation and immutable results, then remove competing economics in T29 after fresh dynamic/string/direct-reference checks.
5. Verify Vibe journey and regressions in T25, then independently accept the gates in order.

A temporary adapter is justified only to preserve an active route contract. Its exact consumer and removal condition belong in the ledger. No speculative compatibility re-export or unused dual schema remains indefinitely.

### 13.3 Rollback and state safety

For pure source migration, retain the verified prior source bundle and restore only the owned change under A0's approved integration process. Do not discard unrelated work or use blanket checkout/reset. Preserve old result identities and append new corrected attempts. Never overwrite old results to make their metrics match.

For a faulty research deployment, stop accepting new research jobs and display unavailable/last immutable results. Do not resume the known-wrong simulator as a silent fallback. Existing unrelated Vibe functions remain available.

For durable trading events, use versioned readers and forward corrections. Never delete an event or recompute historical fees as a rollback. A live-state rollback requires halt, snapshot/reconciliation and an operator-approved recovery plan; it is not authorized by this blueprint.

### 13.4 Integrated handoff flow

```mermaid
flowchart TD
  BASE[Approved baseline hash and contract digest] --> LEASE[Exclusive task file lease]
  LEASE --> RED[Recorded regression fails on baseline]
  RED --> PATCH[Minimal implementation bundle]
  PATCH --> LOCAL[Local test evidence and input hashes]
  LOCAL --> QA[Independent connected-code and behavior review]
  QA -->|reject or missing proof| LEASE
  QA -->|verified| APPLY[A0 integrate without unrelated edits]
  APPLY --> CHECK[Consumer regressions and import-origin checks]
  CHECK -->|failure| HOLD[Hold promotion and preserve evidence]
  CHECK -->|pass| NEXT[Release lease and ready dependent tasks]
  NEXT --> GATE[Independent milestone and gate review]
```

## 14. Risk register and approval checklist

| Risk | Trigger | Owner and response |
|---|---|---|
| Concurrent writer overwrites or invalidates plan | Hash drift, new untracked source, changed contracts | A0 stops affected dispatch, preserves both versions, rebaselines and rechecks findings |
| Same-file multi-agent collision | Lease requested on backtest.py/engine.py/startup.py/API files | A0 serializes complete-file ownership; never assume nonoverlapping line edits are safe |
| Data acquisition prevents historical qualification | Missing dated constituents, holiday sessions, actions or raw capture | A1/A6 record unavailable evidence and block the affected gate; never substitute current membership |
| Financial correction changes reported profitability | Costs/equity differ from legacy results | A4 publishes explained reconciliation deltas; no optimization to match incorrect output |
| Risk lock or dispatch race regression | New callbacks, nested lock, untracked in-flight order | A5 reviews linearization and lock ordering; deterministic race tests plus independent code review |
| Strategy ownership ambiguity | Same instrument across bindings or external holdings | T09 attributed lots, explicit conflict policy and unattributed bucket; never assign all P&L to requester |
| Mistaking stress pricing for realism | Stop fill outside observed range or unexplained OHLC ambiguity | A3 separates named stress policy and qualified model; capture evidence for Gate 2 |
| Tests prove the wrong source or a vacuous branch | Editable import outside snapshot, empty scanner, nominal partial test | A8 verifies origins, branch occurrence and red baseline failure; no shimmed green |
| Research blocks live safety loop | Resource contention or shared runtime/database | A0 T30 bounded separate worker and measured interference; halt promotion if unmeasured |
| Permission scope silently expands | Request to start service, upload data, inspect auth or trade | Operator approval required for the specific action; agent role does not grant authority |
| Independent reviewer fails or exhausts allowance | Missing review result | A0 marks REVIEW_REQUIRED, reports the gap; never fabricates an approval |
| Full programme becomes a rewrite | New engine/services/frameworks, broad unrelated cleanup | A0 rejects scope expansion unless a separately approved measured need exists |

### Approval checklist

- [ ] D01 through D10 choices and C01 through C12 fields/semantics approved.
- [ ] Reference strategy artifact, stop rule, risk policy recommendations and coverage policy approved for the first actual run.
- [ ] Source ownership, isolated-copy arrangement and fresh drift reconciliation approved.
- [ ] Real fixture/source-evidence gaps accepted as blockers, not permission to fabricate data.
- [ ] T00/T01 foundation and the named first parallel batch authorized. **Corrected 2026-12-10:** the batch that launched is T03, T20 and T31 per section 10.4 (`:1310`), and the authorization in force is in the plan approval record below and in ledger section 26.
- [ ] Service starts, broker access, external evidence acquisition, live canary, commits and pushes remain separately scoped approvals.

**Plan approval record:** decision: implementation authorized by the engineer on 2026-12-09 with the instruction to start working on it, recorded with the approved option for each of D01 to D10 in `docs/architecture-review/2026-12-09-blueprint-rebaseline-t00.md` section 1; approved task scope: the first milestone named in section 10.4, which is T00 to T04, T07, T19, T20 and T31, plus, by separate approval on 2026-12-10, T08 option B with its three-way split and T41 (ledger section 26); approver: the engineer, in session; date: 2026-12-09, extended 2026-12-10. **Not approved:** D09's numeric risk limits, T42, the `startup.py:1124` live decision clock opt in, and the pytest configuration half of T31 (ledger section 13). The scope line is A0's reconstruction from section 10.4's batch text and the ledger's approval sections, so the engineer should confirm or correct it. Section 16 carries the evidence and the current state.

At document creation no task was READY and no agent had been authorized to implement. That is no longer the state: the approval record above and section 16 carry what was authorized, and the execution ledger is the only place a status is advanced. No qualification gate is passed by filling in a plan schedule; Gates 1, 2 and 3 are all still unmet.

## 15. Frozen evidence index

All links below identify source in `S`. The archive preserves the relative path and bytes if the temporary extraction is removed. Line anchors are evidence of source behavior, not passing-test assertions.

* **E01:** [domain/src/tradex_domain/market_calendar.py:31](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/market_calendar.py#L31), [timeframe.py:150](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/timeframe.py#L150), [market.py:157](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/market.py#L157).
* **E02:** [market_data/src/tradex_market_data/parquet_storage.py:365](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/parquet_storage.py#L365), [sync_service.py:461](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/sync_service.py#L461).
* **E03:** [market_data/src/tradex_market_data/market_provider.py:175](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/market_provider.py#L175), [window_loader.py:45](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/window_loader.py#L45).
* **E04:** [domain/src/tradex_domain/universe.py:72](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/universe.py#L72), [market_data/src/tradex_market_data/universe_sync.py:114](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/universe_sync.py#L114), [corporate_actions.py:8](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/market_data/src/tradex_market_data/corporate_actions.py#L8).
* **E05:** [interfaces/src/tradex_interfaces/routes/lake_query.py:400](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_query.py#L400), [lake_query.py:1090](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_query.py#L1090), [lake_query.py:1223](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_query.py#L1223).
* **E06:** [strategy/src/tradex_strategy/core/scanner.py:393](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/scanner.py#L393), [scanner.py:530](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/scanner.py#L530), [interfaces/src/tradex_interfaces/routes/chart.py:1105](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/chart.py#L1105).
* **E07:** [strategy/src/tradex_strategy/core/engine.py:765](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/engine.py#L765).
* **E08:** [strategy/src/tradex_strategy/core/protocols.py:13](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/protocols.py#L13), [definitions.py:12](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/definitions.py#L12), [engine.py:857](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/engine.py#L857).
* **E09:** [strategy/src/tradex_strategy/core/decision_pipeline.py:31](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/decision_pipeline.py#L31), [sizing.py:175](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/core/sizing.py#L175).
* **E10:** [execution/src/tradex_execution/engine.py:683](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/engine.py#L683), [fill_sources.py:186](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/fill_sources.py#L186).
* **E11:** [execution/src/tradex_execution/risk.py:182](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/risk.py#L182), [risk.py:1034](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/risk.py#L1034), [trading_cache.py:26](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/trading_cache.py#L26), [domain/src/tradex_domain/position_math.py:95](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/position_math.py#L95).
* **E12:** [execution/src/tradex_execution/fees.py:102](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/fees.py#L102), [fee_processor.py:46](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/fee_processor.py#L46), [cash_ledger.py:146](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/cash_ledger.py#L146).
* **E13:** [replay/src/tradex_replay/backtest.py:100](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/backtest.py#L100), [backtest.py:1010](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/backtest.py#L1010), [backtest.py:1593](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/backtest.py#L1593), [backtest.py:1801](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/backtest.py#L1801).
* **E14:** [interfaces/src/tradex_interfaces/routes/lake_simulator.py:490](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L490), [lake_simulator.py:993](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_simulator.py#L993).
* **E15:** [analytics/src/tradex_analytics/_round_trips.py:149](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/analytics/src/tradex_analytics/_round_trips.py#L149), [_round_trips.py:486](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/analytics/src/tradex_analytics/_round_trips.py#L486), [trade_metrics.py:241](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/analytics/src/tradex_analytics/trade_metrics.py#L241).
* **E16:** [replay/src/tradex_replay/walk_forward.py:698](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/walk_forward.py#L698), [validation.py:7](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/validation.py#L7), [validation.py:392](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/replay/src/tradex_replay/validation.py#L392).
* **E17:** [strategy/src/tradex_strategy/artifacts.py:57](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/strategy/src/tradex_strategy/artifacts.py#L57), [execution/src/tradex_execution/validation_report_store.py:174](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/validation_report_store.py#L174).
* **E18:** [reactive/src/tradex_reactive/thread_safe_bus.py:59](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/reactive/src/tradex_reactive/thread_safe_bus.py#L59).
* **E19:** [execution/src/tradex_execution/recovery.py:176](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/recovery.py#L176), [reconciliation.py:887](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/reconciliation.py#L887), [runtime/src/tradex_runtime/reconciliation_monitor.py:245](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/runtime/src/tradex_runtime/reconciliation_monitor.py#L245).
* **E20:** [runtime/src/tradex_runtime/feed_monitor.py:241](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/runtime/src/tradex_runtime/feed_monitor.py#L241), [startup.py:367](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/runtime/src/tradex_runtime/startup.py#L367), [startup.py:1079](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/runtime/src/tradex_runtime/startup.py#L1079).
* **E21:** [tests/test_import_boundaries.py:74](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/tests/test_import_boundaries.py#L74).
* **E22:** [vibe-trading/backend/services/backtestData.ts:313](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/services/backtestData.ts#L313), [backtestData.ts:375](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/services/backtestData.ts#L375), [coreClient.ts:807](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/services/coreClient.ts#L807), [backtestRoutes.ts:29](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/routes/backtestRoutes.ts#L29).
* **E23:** [vibe-trading/backend/routes/workspaceRoutes.ts:397](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/routes/workspaceRoutes.ts#L397), [services/researchPersistence.ts:28](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/services/researchPersistence.ts#L28).
* **E24:** [vibe-trading/frontend/pages/BacktestingLab.tsx:171](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/frontend/pages/BacktestingLab.tsx#L171), [frontend/lib/api.ts:2382](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/frontend/lib/api.ts#L2382).
* **E25:** [trading/tests/parity/test_backtest_live_tape_parity.py:142](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/trading/tests/parity/test_backtest_live_tape_parity.py#L142), [trading/tests/interface/test_chart_backtest.py:341](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/trading/tests/interface/test_chart_backtest.py#L341).
* **E26:** [vibe-trading/backend/services/backtestData.ts:542](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/vibe-trading/backend/services/backtestData.ts#L542).
* **E27:** [tests/test_import_boundaries.py:1045](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/tests/test_import_boundaries.py#L1045), the test whose AST walk timed out in the fresh narrow baseline.
* **E28:** [domain/src/tradex_domain/events.py:52](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/events.py#L52), [events.py:232](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/events.py#L232), existing charged-fill and reconciliation event seams.
* **E29:** [execution/src/tradex_execution/engine.py:1185](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/engine.py#L1185), [kill_switch.py:149](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/kill_switch.py#L149).
* **E30:** [execution/src/tradex_execution/sqlite_event_store.py:202](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/sqlite_event_store.py#L202), [sqlite_event_store.py:756](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/execution/src/tradex_execution/sqlite_event_store.py#L756), [runtime/src/tradex_runtime/startup.py:292](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/runtime/src/tradex_runtime/startup.py#L292).

* **E31:** [domain/src/tradex_domain/paths.py:33](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/domain/src/tradex_domain/paths.py#L33), [interfaces/src/tradex_interfaces/routes/lake_query.py:126](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/interfaces/src/tradex_interfaces/routes/lake_query.py#L126), [conftest.py:128](file:///var/folders/9m/345w0f8j731bn8s9g84d4l_r0000gn/T/tradex-blueprint-baseline-6b7o3efz/source/conftest.py#L128).

### Diagram coverage

Current architecture: 3.1. Target architecture and dependencies: 4.1/4.2. Ingestion and historical screening: 6.2. Screener to strategy: 6.3. Backtest/paper/live: 6.4/6.5/6.6. Execution/accounting and risk/reservations: 6.7. Recovery and parity: 6.8. Frontend/API: 6.9. Multi-agent orchestration: 10.1. Workstream dependencies: 10.2. Engineering sequence: 10.4. Integration flow: 13.4. Related flows share diagrams to avoid contradictory duplicated pictures.

### Blueprint self-check

The controller mechanically checked all 32 task cards and registry rows, required task fields, all dependency edges, acyclic ordering, same-owner schedule conflicts, 105 task engineer-days, the 61-day modeled critical path, all 20 finding rows, 10 contract sections, 10 ADRs and 10 acceptance criteria. All 74 local file links resolved and all source line anchors were in range. The 16 Mermaid blocks have balanced fences; their visual rendering was not tested. All 1,786 frozen source file hashes still matched after the narrow test run.

The count was raised from 19 to 20 on 2026-12-09 when F20 was added from the first batch's regression run. The finding row, its evidence anchor and the note about the missing task card were appended, and no existing row, card or dependency was renumbered.

These checks establish document consistency, not implementation correctness. Four independent read-only lanes rechecked source findings; no independent review of the finished blueprint has been performed. A8's contract and integrated-system review remains an execution gate.

### Delivery boundary

This planning exercise produced this master blueprint and the frozen source archive. It did not modify production code, start services, connect brokers, create test market data, commit or push. The narrow baseline failure, source drift and missing qualification evidence are recorded rather than hidden. The next action is approval of M0 and the explicitly scoped first batch, not automatic implementation.

## 16. Authorization and current state, added 2026-12-10

This section exists because the structural review of 2026-12-10 found this document and the execution ledger describing different worlds. Everything above that says no work is authorized, or that no status has advanced, was true when the document was written on 2026-12-09 and is now superseded. The ledger remains the only place a status is advanced; nothing in this section advances one.

**What was authorized, and where the evidence is.**

| Authorization | Evidence |
|---|---|
| Implementation of the blueprint, with the recommended option approved for each of D01 to D10 | `docs/architecture-review/2026-12-09-blueprint-rebaseline-t00.md` section 1, which records the engineer's instruction of 2026-12-09 to start working on it |
| The first milestone of section 10.4: T00 to T04, T07, T19, T20 and T31 | The batch text at section 10.4, including the 2026-12-09 batch adjustment, and the ledger's section 1 rows for those tasks |
| T08 option B, its three-way split, and T41 | Ledger section 26, which records the engineer's answer and states exactly what A0 read it as approving |
| The seven test guards behind decision D-F | Ledger section 40, which records the approval to proceed and the corrected premise |

**What is not authorized.** D09's numeric risk limits, which stay proposals. T42, the pytest configuration change. The `startup.py:1124` live decision clock opt in. The pytest configuration half of T31, written out as a proposal in ledger section 13. Commits, pushes, service starts, broker access and live money remain separately scoped approvals, and no gate is passed.

**Where the gateway lane came from.** T32 to T40 were not authorized by this document's batches. They come from `docs/architecture-review/2026-12-09-gateway-live-feed-architecture-review.md` and its workstream plan, four commits of which were already on `main` when the lane was folded into this programme at section 9.2. Their approval trail is that review and that plan, and it is not reconstructed here.

**Current state as of 2026-12-10, read from the ledger.** Twelve tasks are implemented: T00 to T04, T07, T19, T20, T31, T32, T33 and T34. Six review rows are verified. G0 is integrated. T34 carries an independent rejection because AC11 is not met, and its remainder sits with T36. T05, T11 and T13 are blocked on evidence that does not exist in this checkout. T06 is awaiting the engineer's decision. T08 is in progress with three slices. T35 and T38 are ready. T36, T37, T39 and T40 are planned. Gates 1, 2 and 3 are all unmet, and the reference workflow is not complete.

**Known gap this section does not close.** T41, T42 and T43 still have no card in this registry; they exist in the ledger and, for T41, in `docs/superpowers/plans/2026-12-10-t08-slices.md`. That is finding 4 of the 2026-12-10 review. **Closed 2026-12-10:** section 17 defines T41, T42, T43 and T44, so finding 4 is closed for identifiers, while their approvals and T44's owner remain owed.

## 17. Ledger-owned task appendix, added 2026-12-10

The registry in sections 9 and 10 was frozen on 2026-12-09. Tasks created after it, and one ownership collision found by the 2026-12-10 review (finding 4), are recorded here so every identifier the ledger uses has a definition in this document. None of these tasks has a full 12-field card; each cites the document that carries its scope, and the ledger carries its status. Nothing in this section advances a status.

| Task | Title and scope source | Owner | Status | Dependencies and gates |
|---|---|---|---|---|
| T41 | Replace the synthetic lake parity goldens with recorded bars. Scope: `docs/superpowers/plans/2026-12-10-t08-slices.md:249` and ledger sections 26 and 35 | interface lane | A0-verified against its card (ledger section 35) | none; six synthetic suites remain under T43 |
| T42 | Make per-package test runs hermetic. Scope: ledger section 23 | unassigned | PLANNED, needs engineer approval | pytest configuration change, approval owed (ledger sections 13 and 23) |
| T43 | Retire the remaining synthetic lake suites. Scope: ledger sections 35 and 44 | interface lane | PLANNED, needs engineer approval | T41; scope beyond T41's four files |
| T44 | Close the nifty500 three-symbol universe fallback. Scope: T08 readiness memo step 8 and ledger section 20 | engineer to assign; T08 proposed | PLANNED | owner decision owed |

**T44 resolves two identifier collisions.** The fallback was routed as "T38 versus T08" in the T08 readiness memo and in the T08 rows of the ledger, but T38 in this document is the gateway readiness task owned by A9 that writes `routes/health.py` and `routes/metrics.py`, never `scanner.py`. The ledger's earlier reference to a "T43 row" for the fallback collided with T43 above. The fallback now has the id T44, its ownership question is T44's, and the T08 slices plan names T44 rather than T38. The readiness memo's item 8 carries a dated correction too, and the ledger's section 47 records the fix.

## 18. Additional lease rows, added 2026-12-10

The lease matrix in section 8 was written on 2026-12-09 and does not carry every file the scanner and interface lanes have since written (review finding 10). These rows extend it in the same form, and the section 8 rule applies unchanged: a task owner may write a shared file only during its exclusive lease, with A0 approval and a recorded handoff.

| Shared path | Ordered write leases | Parallel restriction |
|---|---|---|
| `strategy/src/tradex_strategy/core/scanner.py` | A2 T07, then T08 | One writer at a time; chart, scanner and lake-query changes in this file are serialized |
| `interfaces/src/tradex_interfaces/contracts.py` | A2 T07 (optional `as_of` on the request, `coverage` on the response); later changes need a contract revision first | No independent contract writers |
| `interfaces/src/tradex_interfaces/spec_validator.py` | A2 T07 (decision comment only, no rule) | Read only for every other lane |
| `trading/tests/interface/golden/`, `trading/tests/interface/capture_lake_goldens.py` | T41 lane under A0's verification; the capture step is run by A0 | Golden bytes change only with recorded provenance; no other lane writes them |

The ledger rows that show these writes are T07's (row 25, `scanner.py`, `contracts.py`), its must-fix round (row 41, the same plus `spec_validator.py`), and T41's (row 40, the golden directory and capture script).
