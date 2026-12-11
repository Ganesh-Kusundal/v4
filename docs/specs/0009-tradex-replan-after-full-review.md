# TradeX v4 — Replan After Full-Tree Review

**Date:** 2026-12-10 · **Status:** IN PROGRESS: Waves 1 and 2 executed 2026-12-11, uncommitted, awaiting operator suite run (see 2.1) · **Supersedes nothing.**
This document re-sequences [0008](0008-tradex-convergence-execution-blueprint.md); it does not replace its contracts (C01–C12), its lease matrix or its review cycle. Where the two disagree on *status*, this one is newer and was derived from the working tree.

## 1. What this is and how far to trust it

Eight read-only reviewers each took one lane of the working tree (uncommitted changes included) and re-derived the status of every 0008 task from code, not from status tables. One independent skeptic then tried to refute the critical and high findings.

| Measure | Value |
|---|---|
| Lanes reviewed | 8 (contracts, brokers, data, selection, execution, runtime, gateway, API + Vibe) |
| Critical / high findings | 47 |
| Checked by the skeptic | 30: 26 confirmed, 4 plausible, 0 refuted |
| Not checked by the skeptic | 17 (runtime, gateway, API lanes) — 3 criticals among them were checked by hand against the code and hold |
| Tests run by reviewers | Almost none; findings are from reading, a few from small read-only probes |

Limits that matter:

* **14 high findings in runtime, gateway and API are unverified.** They are listed in section 3.3 and marked. Treat them as leads until reproduced.
* **Not read at all:** broker auth internals (by rule), indicator math and its goldens, the fundamentals layer, most of `reconciliation.py`, the agent routes, frontend components. Each lane's gaps are in section 9.
* **Line numbers are from a tree with ~100 uncommitted files.** They will drift.

## 2. Where the programme actually stands

Status re-derived from the tree. "Partial" means code exists but the card's acceptance is not met.

| Task | 0008 title (short) | Actual | What is left |
|---|---|---|---|
| T01 | Shared schemas | partial | Schemas exist (`domain/research.py`), but seven new events cannot be replayed and most C03–C08 shapes have no consumer |
| T02 | Real evidence inputs | partial | No membership, calendar, corporate-action or fee source captures in the checkout |
| T03 | Ingestion without invention | partial | Only `SyncService` uses the REJECT policy; three scripts write with REPLACE |
| T04 | Causal history | partial | The causal door (`history_as_of`) is built and unused; the served scanner bypasses it |
| T05 | Historical membership | blocked | Needs dated membership and action sources |
| T06 | Calendars and coverage | not started | Calendar covers 2026 only; weekday-only session rule |
| T07 | Scanner clock / warm buffer | partial | Engine done; route leaves four refusals as HTTP 500 |
| T08 | Unified screener, Top N | partial | Still ANY-match with coarse score; SQL screener has its own rules |
| T09 | Attributed strategy ownership | not started | — |
| T10 | Selection → bindings | not started | Blocked by two engine bugs (R03, R04) |
| T11–T12 | Logical orders; terminal policy | not started | — |
| T13 | Fee schedules | not started | Blocked on external rate evidence |
| T14–T15 | Fee conservation; equity/metrics | not started | — |
| T16 | Account risk + budgets | not started | Today a budget *replaces* the account caps (R05) |
| T17 | Reservation, dispatch, halt | not started | — |
| T18 | Durable corrections / recovery | not started | — |
| T19 | Order-stream initial silence | partial | No production caller of `record_readiness`; DEGRADED is one-way (R01) |
| T20 | Immutable experiment results | partial | Store exists, uncommitted, no producer or reader |
| T21–T23 | Reference pipeline; API migration; walk-forward | not started | — |
| T25, T29 | Vibe journey; retire duplicates | not started | — |
| T30 | Research worker | not started | — |
| T31 | Runtime root | partial | Per-package pytest runs do not load the root pin |
| T32 | C11/C12 timing table | done | Docs still say 15s; `failback_dwell_seconds` not in C12 text |
| T33 | Feed FSM | done | Two direct state writes bypass the transition function |
| T34 | Single-owner supervisor | partial | No supervisor before the first successful switch |
| T35 | Connection manager / budget | partial | Counts registrations, not sockets |
| T36 | Connector workers / lifecycle | partial | Reconnect cadence unchanged; flap guard wrong (R12) |
| T37 | Breaker, probe, dwell | partial | No HALF_OPEN in gateway; only the primary is probed |
| T38 | Readiness / observability | partial | No feed-state gauge, labels or tick-age metrics |
| T39 | Chaos / soak evidence | partial | Soak does not drive the actor or the shipped table |
| T40 | Gateway readiness gate | not started | Seven T35–T39 commits are on `main` unreviewed |

**Done in this session, uncommitted and outside the 0008 review cycle** (needs an A8 pass): scoped subscribe rollback in the Dhan and Upstox stream backends; `SubscriptionLedger.release(subscription_id=…)`; optional `subscription` on `unsubscribe_instruments`; gateway depth teardown and probe no longer drop other holders; gateway quote removal names its subscription. Tests: `brokers/tests/test_ws_subscription_state.py`, `gateway/tests/test_teardown_keeps_other_holds.py`.

## 2.1 Progress after Waves 1 and 2 (2026-12-11)

Snapshot, not a state machine: re-derive from the tree before relying on it. Everything below is in the working tree, uncommitted, and was verified only by per-package pytest runs inside a sandbox (no `.env.local`, no broker network, no `tsx`). The operator still has to run `.venv/bin/python -m pytest trading/tests -q` and `cd vibe-trading && npm run test:backend`.

| Item | State | Notes |
|---|---|---|
| R01–R11 (Phase 0) | done, reviewed | R01 trade-off (REST health versus order websocket) still needs a runbook entry; the REST probe runs on the poll thread |
| R12 flap guard | done | Dead `WS_RETRY_CONFIG` in `retry_config.py` is **not yet deleted** |
| R13 mixin fold | done | Order/portfolio rollback, shared receive loop and close; `subscribe_depth` and Upstox `subscribe_depth_30` raise when unbound |
| R14 calendar | not started | |
| R15 one ingest policy | partial | `backfill_parquet` conflict-reject, `reconcile_bars` partial flag, `sync_universe`/`seed_e2e` guards; `backfill_parquet.main()` untested |
| R16 causal scanner | partial | `history_causal` exists and the scanner uses it when present; parity test against `history_as_of` not confirmed |
| R17 | partial | `analytics/screening.py` and its test deleted in the tree but **not `git rm`'d** (index was locked); SQL screener tie-break and strict look-ahead (`entry_time > scan_time`) done, goldens recaptured |
| R18, R19, R20 | not started | `FeedState` still defined in both `runtime` and `gateway` |
| G1 | done | Teardown releases by named subscription; failed subscribe leaves no client state |
| G2 | not started | A8 review of T35–T39 commits |
| T19 | done by R01 | |
| A5 (BFF fees) | done | One fee calculator |
| Subscription API | done (extra) | `unsubscribe_instruments(instruments, subscription=None)` across protocol and adapters |

Open items: `test_an_unaffordable_order_is_422_with_the_typed_envelope` fails and is not caused by the Wave 1/2 execution edits (cause unknown); A6 frontend indicators, `mark_filled`, recovery-proof semantics, `check_order` removal, Dhan unsubscribe frames and tick filtering are deferred. Wave 3 is not started and is gated on the TradingLoop redesign decision (section 7).

## 3. Findings that change the plan

### 3.1 Critical (all confirmed)

| # | Where | Defect | Consequence |
|---|---|---|---|
| F1 | `strategy/core/sizing.py:586` | Exit signals are sized as fresh entries; the sizer has no position input | An exit can be the wrong size or open the opposite side |
| F2 | `strategy/core/engine.py:871` | Deferred `next_open` orders of a stopped, paused or unregistered strategy are still submitted | Stopping a strategy does not stop its orders |
| F3 | `strategy/core/engine.py:359` | Each candle is ingested into the shared BarStore once per strategy handler | Duplicated bars corrupt indicators when two strategies share a symbol |
| F4 | `execution/risk.py:198` | A strategy budget replaces the account risk caps | An attributed strategy trades outside account limits |
| F5 | `replay/backtest.py:1756` | Win rate, profit factor and expectancy are gross of fees but documented and consumed as net | Reported edge is overstated |
| F6 | `runtime/feed_monitor.py:527` | Order-stream DEGRADED has no path back to READY; a quiet account triggers it by itself | After ~90s of no order activity every submit, exits included, is refused |
| F7 | `runtime/market_feed.py:850` | A WebSocket client unsubscribing a symbol removes the strategy's boot-tape instrument from the live feed | Closing a chart silently stops ticks for a traded symbol |
| F8 | `vibe-trading/backend/services/coreClient.ts:1070` | A risk-rejected order returns HTTP 200; the BFF records any 2xx with an order id as accepted | The workspace shows a live, protected trade that does not exist |

F6–F8 were not in the skeptic's batch; I checked them directly. F8 and F7 are visible in the code as described. For F6, the absence of any production caller of `record_readiness` is confirmed; the one-way DEGRADED behaviour rests on the reviewer's reproduction.

### 3.2 High, confirmed or plausible

| Lane | Where | Defect |
|---|---|---|
| contracts | `execution/sqlite_event_store.py:352` | Seven new domain events append to the durable store but cannot be replayed (allowlist) |
| contracts | `trading/pyproject.toml:49` | Per-package pytest runs write into the operator runtime tree |
| brokers | `common/ws_reconnect.py:318` | Flap guard measures time since the previous *open*, so backoff resets itself |
| brokers | `common/client_shared.py:109` | One circuit breaker per client spans history, quotes and order mutations *(plausible)* |
| brokers | `dhan/depth_parser.py:51`, `dhan/ws_streams.py:329` | Depth socket ignores disconnect frames; Dhan never sends unsubscribe frames *(plausible)* |
| data | `market_data/market_provider.py:406` | Served scanner admits the bar still forming at the decision |
| data | `market_data/parquet_storage.py:325` | Weekday-only rule deletes real special sessions at write and read |
| data | `trading/scripts/sync_universe.py:97` | `--dry-run` moves symbol directories out of the lake |
| data | `trading/scripts/seed_e2e_datalake.py:139` | Defaults to the production lake; `--force` overwrites real bars with synthetic ones |
| data | `trading/scripts/backfill_parquet.py:322` | Writes outside the ingestion contract; can store a forming bar |
| data | `domain/market_calendar.py:65` | Holiday calendar covers 2026 only; sync stops on 2027-01-01 |
| data | `domain/universe.py:86` | Universe is one snapshot; `membership_asof` is never read |
| selection | `strategy/core/scanner.py:696`, `:923` | Top N is mostly alphabetical; streamed and provider paths give different indicator values |
| selection | `interfaces/routes/lake_query.py:652` | SQL screener uses the decision minute's close and allows same-bar entry |
| selection | `strategy/core/engine.py:251` | Every strategy sees the account-net position; unowned fills go to all |
| execution | `execution/engine.py:1071`, `:762` | Cash-refused sync fill strands a working order; risk check, dispatch and halt are not one admission |
| execution | `execution/risk.py:809`, `:1122` | Cash gate ignores pending buys and fees; daily-loss guard resets on restart |
| execution | `execution/recovery.py:273`, `reconciliation.py:954` | Recovery ignores dispatch intents; venue adoption is not durable |

### 3.3 High, unverified (leads)

| Lane | Where | Claim |
|---|---|---|
| runtime | `feed_recovery.py:571`, `:376`, `:560` | Missing-bar count is wall-clock; 20-bar allowance is summed across instruments; recovery "proves" continuity with zero bars |
| runtime | `market_feed.py:728`, `:721` | One quiet instrument degrades the whole feed; a socket that never ticks stays READY |
| gateway | `live.py:965`, `:1124`, `:975` | Subscribe during cooldown is acked but never bound; no supervisor before the first switch; a depth failure fails over the quote feed |
| gateway | `connector_workers.py:38` | Broker I/O waits are unbounded |
| API | `routes/orders.py:335` | A chart replay disables cancel and modify for the whole live process |
| API | `routes/lake_query.py:1230`, `lake_simulator.py:500`, `chart.py:1090` | Screener look-ahead; portfolio simulate aligns by position, not date; equity curve one bar late |
| API | `vibe-trading/backend/services/intradayEdge.ts:377` | CNC sizing uses the intraday fee schedule |

## 4. Architecture as built

### 4.1 Processes and stores

```mermaid
flowchart LR
  UI[Vibe frontend] --> BFF[Vibe BFF node]
  BFF -->|orders, charts, lake| CORE[Core API tradex_interfaces]
  BFF -->|quotes, history, stream| GW[Gateway tradex_gateway]
  CORE --> SESS[TradingSession via runtime boot]
  GW --> DSESS[Data-only session per broker]
  SESS --> BRK[Broker adapters]
  DSESS --> BRK
  BRK --> DHAN[Dhan REST and 3 sockets]
  BRK --> UPX[Upstox REST and 2 sockets]
  SESS --> ES[(SQLite event store)]
  CORE --> LAKE[(Parquet lake)]
  SYNC[tradex sync and scripts] --> LAKE
  SYNC --> BRK
  CORE --> DUCK[DuckDB read-only SQL]
  DUCK --> LAKE
```

Two processes hold broker sockets with the same credentials (core trading session and gateway). Dhan allows five sockets per account across processes; nothing measures that today (T35).

### 4.2 Package layering

Edges are the `tradex_*` imports found in each package's `src/` on 2026-12-10, with edges implied by a longer path left out. `market_data` does not import `brokers`; it receives a broker through `runtime`. `tests/test_import_boundaries.py` pins the allowed edges.

```mermaid
flowchart TD
  DOM[domain: entities, events, protocols, research contracts]
  LEAF[config, reactive, observability, httputil]
  BRK[brokers: adapters, streams, resilience]
  MD[market_data: lake, sync, causal door]
  AN[analytics: indicators, runtime views]
  STR[strategy: scanner, engine, sizing, brackets]
  EXE[execution: engine, OMS, risk, cash, event store]
  REP[replay: backtest, walk-forward]
  RT[runtime: boot, session, feed, monitors]
  APP[application: order shaping]
  IF[interfaces: FastAPI, WS, CLI]
  GWY[gateway: router, LiveHub]
  LEAF --> DOM
  BRK --> DOM
  BRK --> LEAF
  MD --> DOM
  MD --> LEAF
  AN --> DOM
  STR --> AN
  EXE --> DOM
  EXE --> LEAF
  REP --> EXE
  REP --> STR
  REP --> MD
  RT --> BRK
  RT --> MD
  RT --> STR
  RT --> EXE
  RT --> REP
  APP --> EXE
  IF --> RT
  IF --> APP
  IF --> REP
  IF --> BRK
  GWY --> RT
  GWY --> BRK
  GWY --> MD
```

### 4.3 Where the same logic lives more than once

| Logic | Copies | Plan item |
|---|---|---|
| Backtest economics | canonical `BacktestEngine`; `lake_simulator.py`; SQL CTEs in `lake_query.py`; BFF `backtestData.ts` | T22, T29 |
| Screening predicates | `ScannerEngine`; SQL screener; `analytics/screening.py` (dead); BFF | T08, R17 |
| Bar aggregation | four implementations | R18 |
| Fee schedule | core `fees.py`; BFF (two calculators) | T13, R15 |
| Feed supervisor / FeedState | runtime and gateway, different vocabularies | Keep both; name them apart (R20) |
| Stream receive loop, close, authorize | five, five and two copies in `brokers/` | R13 |
| Lake / repo root resolution | three or more | R19 |
| Adding a domain event | four unlinked edits (event, bus lane, allowlist, decoder) | R06 |

## 5. Flows as built

### 5.1 Live tick to order

```mermaid
sequenceDiagram
  participant V as Venue socket
  participant B as Stream backend
  participant F as MarketFeed
  participant A as Bar aggregator
  participant S as Strategy engine
  participant E as ExecutionEngine
  participant R as RiskManager
  participant O as Broker adapter
  V->>B: tick frame
  B->>F: Quote to every handler, unfiltered
  F->>F: drop if instrument not wanted
  F->>A: publish Quote on bus
  A->>S: closed Candle
  S->>S: ingest candle once per handler - F3
  S->>E: OrderRequest via protective_request
  E->>E: kill switch, feed gate, idempotency
  E->>R: check - budget replaces account caps - F4
  E->>O: dispatch after durable intent
  O-->>E: ACK or sync fill
  E->>E: OMS, cash, position update
```

The feed gate reads one runtime supervisor that three writers move: the market feed, the recovery coordinator and the order-stream watchdog. That shared write is what makes F6 possible.

### 5.2 Subscription and reconnect in a stream backend

```mermaid
sequenceDiagram
  participant C as Consumer
  participant K as Backend
  participant L as SubscriptionLedger
  participant W as Socket
  C->>K: subscribe_quotes instruments, handler
  K->>L: register under id of handler
  K->>K: ensure socket
  alt first open
    K->>W: open, replay whole ledger
  else socket live
    K->>W: send delta frame
  end
  Note over K,L: on failure undo only what this call added
  W--xK: recv fails or ping times out
  K->>W: close dead socket
  K->>K: schedule reconnect with backoff
  K->>W: reopen with fresh token
  K->>W: replay ledger
  K->>C: reconnect hook
```

Open defects on this path: flap guard (R12), no unsubscribe frame on Dhan, depth socket ignores disconnect frames, order and portfolio subscribe have no rollback (R13).

### 5.3 Gateway feed states

```mermaid
stateDiagram-v2
  [*] --> INIT
  INIT --> CONNECTING: first client subscribe
  CONNECTING --> READY: first tick
  READY --> DEGRADED: some instruments stale
  DEGRADED --> READY: ticks resume
  READY --> SWITCHING: all wanted stale or socket signal
  DEGRADED --> SWITCHING: all wanted stale
  SWITCHING --> READY: other broker ticks
  SWITCHING --> NO_FEED: no broker choosable
  NO_FEED --> CONNECTING: cooldown expiry or probe success
  NO_FEED --> HALTED: halt_after elapsed
  HALTED --> CONNECTING: operator or recovery
```

The code has the seven states and one transition function but no edge table, so the arrows above are the transitions the reviewers traced, not an enforced set. Socket death is still *inferred from silence*; C11's event model (`SocketUp`, `SocketDown`, generation on every event) is not implemented.

### 5.4 Research today versus target

```mermaid
flowchart LR
  subgraph Today
    U1[Vibe UI] --> B1[BFF metrics and pseudo walk-forward]
    B1 --> S1[lake_simulator own economics]
    B1 --> Q1[SQL screener and backtest CTEs]
    U1 --> C1[chart backtest canonical engine]
  end
  subgraph Target
    U2[Vibe UI] --> B2[BFF transport only]
    B2 --> R2[research routes 202 plus run status]
    R2 --> W2[research worker]
    W2 --> P2[one pipeline: causal door, ScreenSpec, bindings, BacktestEngine, net metrics]
    P2 --> ST[(immutable run store)]
  end
```

### 5.5 Ingest

```mermaid
flowchart TD
  CLI[tradex sync] --> SCAN[GapDetector scan]
  SCAN --> FETCH[ParallelHistoryFetcher holes only]
  FETCH --> VAL[validate coverage, clip to last closed minute]
  VAL --> UP[ParquetStorage.upsert REJECT policy]
  UP --> LAKE[(lake)]
  SCRIPTS[backfill, reconcile, seed scripts] -->|REPLACE policy, no clip| UP2[upsert]
  UP2 --> LAKE
```

## 6. Revised plan

New items are numbered **R**; 0008 task numbers are kept where the card still fits. Sizes are S (under a day), M (a few days), L (a week or more). Every item still goes through the 0008 cycle: failing regression first, change inside its lease, A8 review, A0 integration.

### Phase 0 — Safety fixes (do before anything else trades live)

Small, independent, each closes a confirmed critical or a destructive tool.

| ID | Change | Files | Size | Closes |
|---|---|---|---|---|
| R01 | Order-stream DEGRADED becomes recoverable; watchdog restores what it took; wire `reset()` to the reconnect hook | `runtime/feed_monitor.py`, `startup.py` | M | F6, T19 remainder |
| R02 | Seed `FeedRegistry` with the boot tape; never unsubscribe what the registry did not add | `runtime/market_feed.py` | S | F7 |
| R03 | Purge deferred orders on stop, pause and unregister | `strategy/core/engine.py` | S | F2 |
| R04 | Ingest each candle once | `strategy/core/engine.py` | S | F3 |
| R05 | Account caps and strategy budgets both apply | `execution/risk.py` | M | F4, first half of T16 |
| R06 | Add the seven events to the unpickle allowlist; guard test derives the closure from `events.py` | `execution/sqlite_event_store.py` | S | T01 remainder |
| R07 | REJECTED receipt is a refusal end to end (core returns 422; BFF reads status) | `interfaces/routes/orders.py`, `coreClient.ts` | S | F8 |
| R08 | Interim position-aware exit sizing: never size an exit above the held quantity | `strategy/core/sizing.py` | M | F1 |
| R09 | Label gross metrics as gross now; net versions arrive with T14/T15 | `replay/backtest.py`, report consumers | S | F5 (honesty half) |
| R10 | `sync_universe --dry-run` read-only; `seed_e2e_datalake` refuses the default lake | `trading/scripts/` | S | two destructive tools |
| R11 | Sync fill refused for cash ends in a terminal REJECTED; cash gate counts pending buys and fees | `execution/engine.py`, `risk.py` | S | two execution highs |

### Phase 1 — Foundations the blueprint tasks stand on

| ID | Change | Depends | Size |
|---|---|---|---|
| R12 | Fix the flap guard; decide and apply reconnect cadence in `ws_reconnect.py`; delete dead `WS_RETRY_CONFIG` | — | S |
| R13 | Fold receive loop, close, disconnect handling and authorize into the mixin; rollback on order/portfolio subscribe; `subscribe_depth` raises like `subscribe_quotes` | R12 | M |
| R14 | Multi-year NSE calendar with special sessions; one session predicate (T06 core) | recorded circulars (T02) | M |
| R15 | Every lake writer goes through one ingest policy (T03 remainder) | — | M |
| R16 | Served scanner reads through the causal door; parity test against `history_as_of` (T04 consumer) | — | M |
| R17 | Delete `analytics/screening.py`; SQL screener causality and tie-break fixes | lease on `lake_query.py` | S |
| R18 | One bar-aggregation implementation | R16 | M |
| R19 | One datalake/repo root resolver; anchor `AppConfig.runtime_dir`; T31 pytest half | engineer approval (ledger §13) | M |
| R20 | Rename one of the two `RiskDecision` classes and the two `FeedState` vocabularies before they gain consumers | A0 contract note | S |
| G1 | Gateway: supervisor before first rebalance; keep the current feed when no broker is choosable; bound broker I/O waits; delete the anonymous unsubscribe in `_BrokerFeed.stop()` | verify 3.3 leads first | M |
| G2 | A8 review of the seven unreviewed T35–T39 commits and of this session's stream fixes | G1 | M |

### Phase 2 — Blueprint mechanics (0008 cards, re-ordered)

| Order | Task | Note |
|---|---|---|
| 1 | T11 then T12 | Logical orders across partial fills, then terminal policy |
| 2 | T14 then T15 | Fee conservation, then timestamped equity and net metrics; completes F5 |
| 3 | T16 remainder, T17 | Durable account baseline; admission coordinator (reserve before dispatch, in-flight registry, post-ACK halt check) |
| 4 | T18 | Recover dispatch intents; durable correction event for venue adoption |
| 5 | T08 core | `ScannerEngine` evaluates `ScreenSpec`; needs R14 and R16 |
| 6 | T09, T10 | Attribution, then bindings with entry-only draining; needs R03, R04, R08 |
| — | T13, T05 | Stay blocked on external evidence; do not fabricate inputs |

### Phase 3 — Composition and migration

T21 (reference pipeline) → T30 (research worker) → T22 (routes and BFF 202 envelope) → T23 (walk-forward) → T25 (Vibe journey) → T29 (delete `lake_simulator` economics, SQL backtest CTEs, BFF metrics).

### Gateway lane (parallel, single A9 writer)

G1 → G2 → T37 remainder (HALF_OPEN, probe every broker, market-gated) → broker-level drop signal into the actor (T36 remainder, needs R13) → socket budget decision (T35) → T38 metrics → T39 evidence on the shipped table → T40.

### Ordering

```mermaid
flowchart LR
  P0[Phase 0 safety R01-R11] --> P1[Phase 1 foundations R12-R20]
  P0 --> G1[G1 gateway fixes]
  G1 --> G2[G2 A8 review]
  G2 --> GL[T37 T36 T35 T38 T39 T40]
  P1 --> M1[T11 T12]
  M1 --> M2[T14 T15]
  P1 --> M3[T16 T17 T18]
  P1 --> M4[T08 core]
  M4 --> M5[T09 T10]
  M2 --> C1[T21]
  M3 --> C1
  M5 --> C1
  C1 --> C2[T30 T22 T23]
  C2 --> C3[T25 T29]
  R13[R13 stream fold] --> GL
```

## 7. Decisions needed from you

1. **Live trading while Phase 0 is open.** F1, F2, F4 and F6 each affect live order flow. Recommendation: no live strategy orders until R01, R03, R05 and R08 are integrated.
2. **Authorization.** 0008's global constraints still say no production code changes under the planning authorization, and section 16 records what has since been given. Phase 0 needs to be explicitly inside it.
3. **What recovery proves.** After a feed outage, either fetch broker history for the gap or state an honest bounded-outage timer. Today it reports continuity with zero bars (unverified lead).
4. **Socket budget meaning.** A fencing registry only, or measured sockets across both processes.
5. **Raw or vendor-adjusted lake.** Decides whether `source` and `fetched_at` columns are added and how splits are handled.
6. **Read endpoints.** `/orders`, `/positions`, `/account` and the chart book are unauthenticated even when an API key is set. Recommendation: require auth.
7. **This session's stream fixes.** They sit in leased files (`protocols.py`, `ws_streams.py`, `live.py`) without a contract revision. Accept through G2 or revert.

## 8. What was deliberately left alone

* No new engine, scanner framework, queue or service. The target is still 0008 section 4.
* The two feed supervisors stay separate: the runtime one gates orders, the gateway one chooses a broker. They need distinct names, not a merge.
* T13 and T05 remain blocked. Missing fee and membership evidence is not replaced with defaults.

## 9. Coverage gaps by lane

| Lane | Not read or not checked |
|---|---|
| contracts | No suites run; `research.py` read by class list and selected sections |
| brokers | Auth and token modules (by rule); REST mixins; paper adapter beyond streams |
| data | Fundamentals layer; parts of universe sync; stats and audit scripts |
| selection | Indicator math and goldens; trade metrics; `strategy/artifacts.py` |
| execution | Most of `reconciliation.py`; event-store internals; research run store |
| runtime | Replay controller, reconciliation monitor, tape recorder, writer lock, late-tick bar revision |
| gateway | Directory, market, history, portfolio, fundamentals, Yahoo and news routes |
| API + Vibe | Agent routes, stream indicators, auth routes, frontend components |
