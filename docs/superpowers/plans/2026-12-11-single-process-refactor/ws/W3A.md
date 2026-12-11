# W3A — the single pipeline: `build_pipeline` and its drivers (consolidated brief)

Built from: master plan (§0.2–§0.4, §2, §4, §5 W3A), `corrections.md` Part 1 then Part 2 (Part 2 wins),
`review.md` A–D, `verify/runtime-replay.md` (main evidence), `verify/tests.md`,
`verify/exec-strategy-analytics.md`, `verify/domain-support.md`, `file-manifest.csv`, specs 0008/0009.
Short paths: `SU` = `runtime/src/tradex_runtime/startup.py`, `BT` = `replay/src/tradex_replay/backtest.py`,
`R/` = `runtime/src/tradex_runtime/`. All `file:line` references are the ones the sources cite.
Task numbers T1–T12 keep the master/corrections numbers because other briefs cite them (W2C→T10,
W3F→T11, W3G→T12, W3D→T13); T13–T15 are the additions.

## 1. Goal, wave, order

**Goal.** One function, `build_pipeline`, constructs the existing `ReactiveStrategyEngine`,
`ExecutionEngine` and `RiskManager` in one place; backtest, replay, paper and live are drivers of it.
The second wiring in `backtest.py` is removed, its stop/target/resting-order fill model moves into
`SimulatedFillSource`, and the stage chain (`PlanSpec`) runs inside the pipeline. No new engine.

| Item | Value |
|---|---|
| Wave | **3b, alone** (3a W3B → 3b W3A → 3c W3C + W3D) |
| Depends on | W1A (journal, `orders_allowed`), W2A (ports, `PlanSpec`, events), W2B, W2C, W2D (`RiskLimits`), W3B (`FeedService`, `FeedReadiness`, `HistoryService`) |
| Before W3A starts (INT, R7) | Two import-contract edits, `lint-imports` green: (1) `application` may import `tradex_strategy` and `tradex_analytics`; (2) `replay` may import `tradex_application`. If either makes a cycle: new leaf package `tradex_pipeline`, same rules. Not green → stop and report |
| Merges | After the 3a tag, before W3C and W3D. `startup.py` passes W1A → W3B → **W3A** → W3C; `session_impl.py` passes **W3A** → W3C |
| Live trading (R6/D7) | None in 3a–3b. Live strategy orders return at the 3c tag; Node desk paper-only until 4c |

## 2. Files (manifest: 187 rows — 181 modify, 5 delete, 1 move)

| Directory | Rows | Owners in order |
|---|---|---|
| `application/` (`pyproject.toml`, `src/tradex_application/{__init__,orders,py.typed}`, 2 tests) | 6 | W3A → W4B |
| `execution/src/tradex_execution/` | 2 | see below |
| `replay/` (`pyproject.toml`, 7 src, 12 tests) | 20 | W3A → W3F (wave 6) |
| `replay/` deletes | 2 | W3A |
| `runtime/pyproject.toml`, `R/` (11 files), `runtime/tests/` (10) | 22 | W3A → W5B |
| `R/` deletes (3), move (1), shared (2) | 6 | see below |
| `trading/tests/application/` 2, `parity/` 26 + `parity/goldens/` 1, `replay/` 18, `sdk/` 8 | 55 | W3A |
| `trading/tests/runtime/` | 74 | W3B → **W3A** → W3C |

Listed individually:

| Path | Action | Owners / note |
|---|---|---|
| `replay/src/tradex_replay/monte_carlo.py`, `replay/tests/test_monte_carlo.py` | delete | W3A. Dead; unseeded `random` at `:28` |
| `R/clocks.py`, `R/environments.py`, `R/context.py` | delete | W3A. Re-export; dead third wiring; mode predicates |
| `R/paper_book_fill_source.py` | move → `execution/src/tradex_execution/paper_book_fill_source.py` | W3A → W3G (wave 6) |
| `R/replay_controller.py` | modify | W3A → W5B. Manifest note: "becomes ReplayRun (W3A T3)" |
| `R/startup.py` | modify | W1A → W3B → **W3A** → W3C |
| `R/session_impl.py` | modify | **W3A** → W3C |
| `execution/.../fill_sources.py` | modify | W1A → **W3A** → W3G → W5B (R2–R4) |
| `execution/.../research_run_store.py` | modify | W3A only (its test is not W3A's — Open questions Q3) |

New files allowed (directories W3A already owns): `application/src/tradex_application/pipeline.py`,
`replay/src/tradex_replay/drivers.py`, files under `execution/src/tradex_execution/`, `R/`, and its
test directories. No new directories. `check_ownership.py` has no `NEW_DIRS` entry for W3A and needs none.

Not W3A's: `R/feed_integrity.py` and the six feed files (W3B); `R/{session_close,master_lifecycle,reconciliation_monitor}.py`
(W3C); `interfaces/**` (replay guard is W3D's); `strategy/**`, `analytics/**`, `domain/**`,
`execution/**` other than the two files above; `pyproject.toml`, `tests/` (INT). Tests do not move (D9).

## 3. Consumes / Produces

**Consumes.** W2A: `Clock`, `EventSource`, `JournalPort`, `MarketDataPort`, `BrokerOrdersPort`,
`LakePort`, `RiskLimits`, `PlanSpec` (`spec_hash()`), `Bracket`, `Candle.closed`, `fill_model` field
(W2A T9), `SystemClock = LiveClock` alias. W1A: journal in every mode, `default_persistence_path`,
`ExecutionEngine.orders_allowed() -> OrderGate`, kill switch rebuilt from the journal. W2B:
`Indicator`, `build_indicator`. W2C: `protective_request()` reading `Signal.bracket`, `StrategyDefinition`s,
`ScannerEngine` over `ScreenSpec`. W2D: `load_risk_limits` (fail closed), `RiskManager(limits=...)`.
W3B: `FeedService`, `FeedReadiness` (`market_data/feed/readiness.py`), `HistoryService.history(...)`,
re-export shims at the six old `tradex_runtime.*` feed paths. INT: the two R7 contract edits.

**Produces.**

- `build_pipeline(...) -> Pipeline` in `application/src/tradex_application/pipeline.py` (R7). Proposed
  full signature in 3.2.
- `Guards` (R7): idempotency guard, durable fill dedup, risk baseline store, feed-readiness port,
  durable-event requirement, fail-closed cash. No field may be `None`; backtest passes in-memory
  versions, live the durable ones.
- `Pipeline.step(event) -> list[DomainEvent]`, `Pipeline.run() -> None`, `Pipeline.snapshot() -> bytes`,
  `Pipeline.restore(state: bytes) -> None`.
- `tradex_replay.drivers.run_backtest(pipeline) -> BacktestResult`.
- `tradex_replay.drivers.ReplayRun(run_id: str)` with `play()`, `pause()`, `set_speed(x: float)`, `seek(ts: datetime)`.
- `SimulatedFillSource` carrying the stop/target/resting-order model; fills carry `fill_model`.
- Experiment store results keyed by `spec_hash` + lake snapshot id + fill model.
- One construction site: `ReactiveStrategyEngine(` only in `pipeline.py` (INT adds the guard).

### 3.1 Double wiring table (verify/runtime-replay, whole) → where each part goes

"Param" = named parameter; "Guards" = field of `Guards`; "inside" = constructed inside `build_pipeline`;
"root" = stays in `runtime` (composition root), reaches the pipeline only through a port or value.

| # | Part | `startup.py` | `backtest.py` | Differs | Pipeline input and adopted behaviour |
|---|---|---|---|---|---|
| 1 | Bus | `ReactiveBus(metrics)` :636, thread-safe for paper/live :637-639; injectable :432 | `ReactiveBus()` :777 | No metrics, never thread-safe, not injectable in backtest | Inside, from param `bus_threading` + `metrics` (corr contract row). Fate of the injectable `bus=` on `boot()`: **OPEN** |
| 2 | Metrics | `MetricsRegistry()` :628 | none | Missing in backtest | Param `metrics` (corr: "metrics sink") |
| 3 | Broker | built :613-625; `connect()` :1319; auth probe :1322-1327 | none | Missing in backtest | Root. `application` may not import brokers (R7). Reaches the pipeline as `fill_source`, `order_events`, `cash_source`. Whether cancel/reconcile also needs a `BrokerOrdersPort` param (verify item 6): **OPEN** |
| 4 | Slippage | `PercentageSlippageModel` from config :644-648 | constructor arg :515 | Source of the value | Root builds it into `fill_source`; not a pipeline input |
| 5 | Fees | `FeeCalculator()` if `fees_enabled` :649-651 → engine :1249 | constructor arg :514 → engine :819 | Both optional | Param `fees` (corr). Whether it may be absent: **OPEN** (W1E T4 says costs on by default for the route entry; no source says so for the pipeline) |
| 6 | Fill source | `_compose_fill_source` :264-291, four-way mode switch; paper `bind_cache` :1277 | `SimulatedFillSource(slippage, max_fill_fraction, volume_provider)` :804-812, or injected :813 | Partial-fill args only in backtest; startup's BACKTEST branch builds a plain one :286 | Param `fill_source`. Mode switch stays in root. Pipeline binds the engine cache to the fill source. Whether paper gets partial-fill args: **OPEN** (with row 30) |
| 7 | Clock | `SystemClock()` five times :278, :1122, :1207, :1457, :1471; `paper_clock` callable :441 | `FakeClock()` default :596; `set()` per event :1622, :1646; `risk.set_clock` :1257 | No single clock object in startup | Param `clock`; one object everywhere (plan). `FakeClock` deleted (T4); fill time from `Clock` (A4) |
| 8 | Idempotency guard | memory or SQLite :335-356 → engine :1249 | none | Missing in backtest | Guards (R7) |
| 9 | Event store | `SQLiteEventStore` :343 → engine :1251; recovery :1311 | none | Backtest has no journal | Param `journal`; on in every mode (W1A; corr journal row names `BT:814`). Golden hash may move once, reason recorded. Recovery stays in root, before entry (R8 test) |
| 10 | Fill dedup | `DurableFillDedup` :1243 → engine :1252 | none | Missing in backtest | Guards (R7) |
| 11 | Risk baseline store | :362 → `RiskManager` :1229 | none | Missing in backtest | Guards (R7) |
| 12 | RiskManager | always built :1192-1230 from `cfg.risk.effective_limits()` :1189; clock `SystemClock()` :1207 | injected or **None** :517, :600 | Backtest default is no risk gate | Inside, from param `limits`, mandatory (C6). Golden hashes change once, reason recorded |
| 13 | Risk providers | positions :1260, orders :1266, price :1267, broker cash :1286, `fail_closed_cash` :1287 | positions :1250 and engine-ledger cash :1254 only if unbound; `reset_rate_window` :1258 | Orders and price providers never bound in backtest | Inside; cash from `cash_source`; fail-closed cash in Guards. Whether backtest gains the orders and price providers (and `require_fresh_marks` :1222): **OPEN** |
| 14 | Trading cache | created inside the engine (`engine.cache`) | `TradingCache()` :778 passed as `cache=` :818 | Who owns it | Inside. Which owner survives: **OPEN** (no source; T1 object-graph test must hold) |
| 15 | ExecutionEngine | :1247-1256: bus, fill source, risk, metrics, guard, fees, `feed_supervisor`, `event_store`, `fill_dedup`, `require_risk`, `require_feed`, `require_durable_events` | :814-832: bus, fill source, risk, cache, fees, `cash`, `allow_negative_cash`; or a whole injected engine :525, :601 | Keyword sets overlap only on bus, fill source, risk, fees | Inside (plan §0). `require_*` come from Guards being non-`None`. Injected whole engine is dropped (one construction site) |
| 16 | Cash | broker cash read after connect, `restore_cash(..., re_anchor=True)` :1340-1350 | `cash=initial_capital` :830; `allow_negative_cash = risk_manager is None` :831; `_apply_cash_delta` :845 | Source and floor policy | Params `opening_cash`, `cash_source` (corr). No negative cash (A3; C6 removes the `risk is None` case) |
| 17 | Kill switch | `engine.kill_switch = cfg.kill_switch_default` :1288 | none | Missing in backtest | Not a param: state is rebuilt from the journal (W1A T2/T8; R5 warns against re-seeding from config) |
| 18 | Order gate | `live_orders_enabled` into risk :1220 and session :1556 | none | Missing in backtest | Not a param: `ExecutionEngine.orders_allowed()` (W1A T4). W3A closes the session-side static gate (T15) |
| 19 | Feed readiness | `FeedSupervisor()` :1175 → engine :1250 | none | Missing in backtest | Guards: `FeedReadiness` from W3B; backtest passes an in-memory one |
| 20 | Mark to market | `MarkToMarketService(cache, bus, metrics)` :1272 | own `_mark_to_market` :1913 using `MarkToMarketService.select_mark` :1968; equity curve :1631-1639 | Two implementations | **OPEN**: no source picks the survivor |
| 21 | Position accountant | engine-internal | `PositionAccountant(cache)` :779 | Extra in backtest | Inside; goes with row 14: **OPEN** |
| 22 | Corporate actions | none | store :516; applied :1263-1270, :1827 | Missing in live/paper | Param `corporate_actions` (corr). What live and paper pass: **OPEN** |
| 23 | Sizer | `account_sizer(equity=0, equity_source=broker cash for paper/live)` :861-870 | `PositionSizer(equity=initial_capital, label="backtest")` :656-662, or injected :522 | Equity source (A2) | Inside, one equity source = `cash_source`/`opening_cash` (T10; A2) |
| 24 | Indicators | not passed at :879-889; engine creates `AnalyticsRuntime` lazily (`strategy/.../core/engine.py:814-819`) | `AnalyticsRuntime()` eager :1229 → :1235 | Eager vs lazy | Inside (R7 edit 1 allows the import). Keep the `AnalyticsRuntime` import path: W2B T4 is deferred until after W3A |
| 25 | ReactiveStrategyEngine | :879-889: `fill_reference=cfg.execution.fill_reference`, `pending_max_age_bars` | :1230-1242: `fill_reference="next_open"` hard-coded, `fill_delay_bars` | Three knobs differ | Inside, only here (T5). `fill_reference`, `pending_max_age_bars`, `fill_delay_bars`: each **OPEN** (param `execution` proposed; no source says which value each mode uses) |
| 26 | Strategy registration | selection :893; `StrategyRegistry` + `StrategyRuntime` with pause/resume/stop :890-1014; per-instrument definitions :984-1014; spec validation :1024-1046 | `strategy_engine.register(strategy)` :1243 | Backtest: one strategy, no lifecycle, no validation | Derived from param `plan` (T11): scan stage yields `StrategyBinding`s (T6). Lifecycle and spec validation apply in every mode (T10 card; §0.5 validate before run) |
| 27 | Scanner | `ScannerEngine` :1124; bus subscription :1132; data source by mode :1087-1101 | none | Missing in backtest | Inside, as the scan stage (T11). The port that carries its data source: **OPEN** (not in the corrections' list) |
| 28 | Market events in | `_compose_live_feed` :1486; `wire_bar_aggregation` :1583; cold start :1740 | `for event in data` :1613; `bus.publish` :1630, :1647 | Push vs pull | Param `source: EventSource`; drivers call `Pipeline.step` / `run` |
| 29 | Fills in | `LiveFillBridge` :1445-1458 | `Fill` items in data → `OrderFilled` :1655 | Second event source in live | Param `order_events` (corr: "order-update event source") |
| 30 | Protective exits, resting orders | none (venue bracket) | registry :853-1169; `advance_resting` :1597; exit tag `backtest-protective-exit` :1479 | Backtest only, ~700 lines inside `run()` | Into `SimulatedFillSource` (T12), behaviour unchanged. Whether paper simulates them: **OPEN** (serious; blocks T10's test on the gap-through-stop day) |
| 31 | Error policy | `ErrorOccurred` → log + counter :1294-1302 | `ErrorOccurred` → abort run :1205-1211, :1614 | Opposite | Param `on_handler_error`: `"abort"` (backtest, replay), `"count_and_continue"` (paper, live) (R7) |
| 32 | Reconciliation | monitor :1532-1537; startup reconcile :1667 | none | — | Root. Startup reconcile before entry (R8 test). Monitor is W3C's in 3c |
| 33 | Teardown | stop hooks :1686-1709 | `engine.shutdown()`, `dispose_all()` :1680-1681 | — | Root/driver; `Pipeline` has no close in "Produces". Stop ordering is W3C's in 3c |

### 3.2 Proposed signature (T1 confirms names and types; nothing here is a new input)

```python
def build_pipeline(
    *,
    plan: PlanSpec,                # T11; replaces strategies= (bindings derived by the scan stage)
    source: EventSource,           # row 28
    order_events: EventSource,     # row 29
    clock: Clock,                  # row 7
    fill_source: FillSource,       # rows 4, 6, 30
    journal: JournalPort,          # row 9
    limits: RiskLimits,            # row 12, mandatory (C6)
    guards: Guards,                # rows 8, 10, 11, 19 + durable-event requirement, fail-closed cash
    on_handler_error: Literal["abort", "count_and_continue"],   # row 31
    opening_cash: Money,           # row 16
    cash_source: CashSource,       # rows 13, 16, 23 (live source of cash and sizer equity)
    fees: FeeCalculator,           # row 5
    metrics: MetricsSink,          # row 2
    bus_threading: Literal["plain", "serialized"],              # row 1
    corporate_actions: CorporateActions,                        # row 22
    execution: ExecutionKnobs,     # row 25 — OPEN, see Q1
) -> Pipeline
```

Constructed inside: bus, `TradingCache`, `RiskManager` and its providers, `ExecutionEngine`,
position accountant, sizer, indicator runtime, `ReactiveStrategyEngine`, scan stage, mark-to-market.
Stays in the root: broker build/connect/auth probe, slippage model, fill-source choice, journal
recovery, startup reconciliation, cash re-anchor read, teardown. Not inputs: kill switch, order gate.
`CashSource`, `MetricsSink`, `CorporateActions`, `ExecutionKnobs` are placeholder type names; the
sources name the inputs, not their types.

### 3.3 Mode branches (verify/runtime-replay) — all in W3A's files unless noted

| Where | Lines | After 3b |
|---|---|---|
| `SU boot()` | :555, :582, :584, :586, :601, :603, :614, :637, :692 | stay (root) |
| `SU _compose_fill_source` | :271, :285, :287, :289 | stay (root) |
| `SU _compose_durability` | :345 | stay (root); builds `Guards` |
| `SU _select_strategies` | :393 | replaced by `plan` (T6, T11) |
| `SU _compose_strategies` | :867, :1051 | move behind `build_pipeline` inputs |
| `SU _compose_scanner` | :1087, :1116 | scan stage; data source chosen in root |
| `SU _boot_tail` | :1175, :1220, :1222, :1233, :1234, :1276, :1282, :1322, :1340, :1364, :1485, :1556, :1637, :1657 | root-only values handed to the pipeline |
| `SU _broker_matches_config` | :109 | stay (root) |
| `R/context.py` | :34, :38, :42, :46, :51, :61, :66 | file deleted (T4) |
| `R/data_only.py` | :142, :156, :177, :182 | second root; not changed by a W3A task (Q5) |
| `R/environments.py` | :67, :69, :71, :73 | file deleted (T4) |
| `R/session_impl.py` | :109, :519, :616, :728 | stored mode is read by `interfaces/.../routes/orders.py:131` (W3D's file, 3c) |
| `BT` | :831; tag checks :891, :1061, :1137 | :831 goes with C6; tags move with the fill model (T12) |

Mode passed down as flags today: `live_orders_enabled` → `RiskManager` `SU:1220`; `require_fresh_marks`
`SU:1222`; `require_risk` / `require_feed` / `require_durable_events` `SU:1253-1255`; `fail_closed_cash`
`SU:1287`. After 3b these are `Guards` fields or engine state, set once by the root.

### 3.4 Clocks in W3A's files (verify/runtime-replay)

| File:line | Read | Disposition |
|---|---|---|
| `SU:278, 1122, 1207, 1457, 1471` | `SystemClock()` five times | one `clock` (T1); alias uses removed (T4) |
| `SU:441` | `paper_clock` callable | folds into `clock` |
| `R/live_fill_bridge.py:368` | `datetime.now(UTC)` fallback fill time (deliberate, :41) | fill time from `Clock` (T10, A4) |
| `BT:387, 401, 596`; `synthetic_ticks.py:39, 96` | `FakeClock`, wall-clock default | deleted (T4) |
| `BT:1180, 1578` | `self._clock.now()` on rejected and resting orders | from `clock` (T10) |
| `R/logging_config.py:81, 95` | log timestamps | no task (logs; W5A owns structured logging) |
| `R/live.py:325-326, 373, 490-491, 566` | token refresh `time.time` / `sleep` defaults | no task (auth adapter, root) |
| `R/replay_controller.py:348` | `asyncio.sleep`, injectable | stays injectable in `ReplayRun` |
| `synthetic_ticks.py:100` | seeded randomness | stays |

Clock classes: `Clock` `protocols.py:257`, `SystemClock` `:267` (alias after 2a), `TradingClock` `:453`;
`LiveClock` / `SimClock` / `ReplayClock` in `tradex_domain.clocks`. A name-based `FakeClock` guard
would hit unrelated classes in `gateway/tests/gateway_support.py` and `trading/tests/runtime/test_live_token_path.py`.

## 4. Tasks

- [ ] **T1 — `build_pipeline` from the table.** Turn 3.1 into the signature in 3.2; define `Guards`
  and `on_handler_error`; construct the three engines here only. No `mode ==` inside. Reuse
  `application/orders.py:197,254` for brackets; no second bracket path. Confirm first whether
  `LiveFillBridge` subscribes in its constructor (verify did not).
  Files: new `application/.../pipeline.py`, `application/.../__init__.py`, `application/pyproject.toml`.
  Test: `test_backtest_and_paper_use_same_pipeline_object_graph`.
  [plan W3A T1; corr contract row `build_pipeline`; R7; review B, D4]
- [ ] **T2 — Backtest as a driver; T11/T12 acceptance.** `tradex_replay.drivers.run_backtest`; delete
  the second wiring (`BT:777-832`, `:1224-1258`); no separate remainder loop. If L0.4 dropped the
  unfinished T11 hunks, these tests are the acceptance.
  Files: new `replay/.../drivers.py`, `BT`, `replay/.../__init__.py`.
  Tests: the 15 tests in `replay/tests/test_recorded_order_lifecycle.py` and
  `test_recorded_terminal_calendar.py`; golden hashes equal W0's except the two recorded reasons
  (C6 mandatory limits; journal on).
  [plan W3A T2; §0.3 T2 extended; L0.4; C6; 0008 T11, T12, T21]
- [ ] **T3 — Replay as a driver in its own run scope.** `ReplayRun`; seek = restore snapshot and fold
  forward; the research worker is a replay or backtest run in its own run scope (T30).
  `ReplayRun` keeps accepting the injected guard (`R/replay_controller.py:333, 346, 464-466, 752-756, 779-783`)
  until W3D removes the guard in 3c.
  Files: `replay/.../drivers.py`, `R/replay_controller.py`.
  Test: `test_replay_equals_backtest_on_stored_bars`. (`test_replay_does_not_block_live_orders` is a 3c test, W3D.)
  [plan W3A T3; §0.2 T24, T30; corr "W3A T4 replay guard"; R8]
- [ ] **T4 — Deletions and the one move.** Delete `FakeClock`; remove every `SystemClock` use in `SU`
  (the alias itself is W2A's); delete `R/{environments,clocks,context}.py`, `replay/monte_carlo.py`
  and their tests after a fresh grep; fix `R/__init__.py` exports (`:21-26, :69-79`); move
  `paper_book_fill_source.py` to `execution`. The replay guard is **not** deleted here.
  Tests: owned suites green; `test_replay_equals_backtest_on_stored_bars`.
  [plan W3A T4; corr "Dead code confirmed", "W2A no caller changed"; manifest; verify domain-support E1, M3, M4]
- [ ] **T5 — One construction site.** `ReactiveStrategyEngine(` appears only in
  `application/.../pipeline.py`. INT adds the guard test. [plan W3A T5; R7]
- [ ] **T6 — Selection → `StrategyBinding`, entry-only draining.** R03, R04, R08 re-asserted on the
  pipeline. Tests: the three strategy tests + `test_binding_drains_entries_only`.
  [§0.3 W3A T6; §0.2 R03/R04/R08, T10; 0008 T10] — file ownership: Q2.
- [ ] **T7 — Fee conservation, timestamped equity, net metrics.** **BLOCKED on T13 evidence.** Do not
  start; report BLOCKED. Proof when unblocked: fold of fills equals reported fees. Until then
  results stay gross-labelled (R09). [§0.3 W3A T7; §0 "still blocked"; 0008 T14, T15]
- [ ] **T8 — Experiment store.** The backtest driver writes the immutable store; results keyed by
  `spec_hash` + lake snapshot id + fill model. Files: `execution/.../research_run_store.py`, `drivers.py`.
  Tests: `test_run_result_is_immutable`, `test_same_spec_same_data_reuses_result`.
  [§0.3 W3A T8; §0.4 T8 extended; 0008 T20; verify exec-strategy-analytics]
- [ ] **T9 — Walk-forward as repeated driver runs.** Files: `replay/.../walk_forward.py`, `validation.py`.
  Test: `test_walk_forward_windows_do_not_overlap`. [§0.3 W3A T9; 0008 T23] — see Q6.
- [ ] **T10 — Backtest and paper agree (A2–A4).** One sizer equity source, no negative cash, fill
  timestamp from `Clock`. Test: `test_backtest_and_paper_same_journal_on_golden_day`. Cannot pass on
  the gap-through-stop day until Q1(e) is answered. Do not edit the test to pass.
  [§0.3 W3A T10; §0.2 A2–A4; review B]
- [ ] **T11 — Stage chain.** `build_pipeline(..., plan: PlanSpec)`: universe → screen → scan →
  strategy → risk; the scan stage produces the bindings. Tests:
  `test_stage_order_is_universe_screen_scan_strategy_risk`; golden hash includes screen and scan events.
  [§0.4 W3A T11; D8 keeps it in 3b]
- [ ] **T12 — Fill model into `SimulatedFillSource`.** Move `BT:853-1169`, `:1590+` (incl. exit tag
  `:1479`) into `execution/fill_sources.py`, behaviour unchanged. Do this before T2 deletes the wiring.
  Test: golden hashes equal, no listed reason allowed for this task.
  [corr contract row "fill model"; R2–R4]
- [ ] **T13 — 3b gate tests.** `test_live_pipeline_has_every_guard` (enumerates `Guards`),
  `test_startup_reconciliation_runs_before_entry`, `test_oms_recovery_runs_on_boot`, and "four batch
  aggregators agree on one tape" (R8 gives no test name or file — Q4). [R8; review D4]
- [ ] **T14 — Owned tests follow the moves.** Repoint the W3A-owned tests that import the six feed
  files (36 files; `trading/tests/runtime/conftest.py:25-26, :155`) to the W3B paths; delete tests of
  modules deleted in T4 (`runtime/tests/test_clocks.py`, `test_environments.py`, `test_cross_env.py`;
  `test_runtime_context.py` tests `context.py`). `conftest.py` does not move.
  Test: owned suites collect and pass. [verify runtime-replay "Tests"; verify tests.md; D9; corr "no overlap"]
- [ ] **T15 — Root rewire and call-site closure.** `boot()` builds adapters and calls `build_pipeline`;
  `session_impl.py` uses `FeedService` / `FeedReadiness` (`:92-99, :231, :276-293, :631-682`);
  journal at `BT:814`; the static order gate at `session_impl.py:523-531` calls `orders_allowed()`.
  Tests: T13's three named tests; W1A's `test_paper_boot_has_event_store` still passes.
  [corr contract row "Journal in every mode, one order gate"; verify cross-needs; R7]

Suggested order: T12 → T1 → T15 → T2 → T3 → T4 → T5, then T6, T11, T10, T8, T9, T13, T14 throughout.

## 5. Shims and hand-off notes

**Leave (shim rule, R2–R4), list each in the hand-off:**
- `BacktestEngine` — keep the class as a thin caller of the driver. Constructed outside W3A at
  `interfaces/.../routes/chart.py:269` (W1E, W4A), `interfaces/.../agent/tools.py:130` (W1E, W4D), and
  tests in `trading/tests/contracts/` (2), `execution/` (1), `integration/` (1, INT), `interface/` (1),
  `strategy/` (1). INT deletes at last use, latest 4c.
- `tradex_runtime.paper_book_fill_source` → re-export of the `execution` path, if any importer is outside W3A.
- `tradex_runtime.replay_controller` stays importable (`routes/stream.py` is W3D's).
- `tradex_runtime.metrics`, `session.py`: delete candidates in verify, but `fastapi_app.py:523` (INT) imports `metrics`; leave.

**Remove own uses of W3B's shims:** `SU:40-43, 166-176, 1164, 1371, 1579`, `R/replay_controller.py:602`,
`BT:43`, and the owned tests (T14). Not W3A's to edit: `interfaces/_helpers.py:59-77`,
`fastapi_app.py:362,376`, `routes/stream.py:115,904,1102`. The journal allowlist alias for
`tradex_runtime.bar_aggregator` (C2) stays.

**Tests of other owners expected to break (report file + reason; integrator fixes at merge):**
verify/tests.md (counted when W3A was still labelled 3a): about 60 files import source W3A changes —
15 in `trading/tests/execution/`, 13 in `trading/tests/interface/` (those importing `startup`, e.g.
`test_serve_strategy_wiring`, `test_safety_wiring`, `test_cli_serve`, `test_live_bind_policy`), plus
the six `BacktestEngine(` test sites above and 2 files in `trading/tests/reactive/`
(`test_bus_backpressure`, `test_bus_partition`; W5B's, wave 5). Never edit them.

**Also report:** every golden hash that moved and its reason; T7 BLOCKED; manifest rows whose action
is now wrong (the four test files deleted in T14 are `modify` in the CSV) so INT regenerates it.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review A §4: "one thread advances a pipeline", "a stage that cannot proceed emits a rejection event" — no test | **OPEN** (no source adds a test) |
| Review A §4: no guard for "no `mode ==` below the root"; `routes/orders.py:131` | **OPEN** — no guard assigned; the read is W3D's file |
| Review A §2: "limits loaded once per trading day, a change is an event" | **OPEN** — no owner in any source |
| Review B: table items not in the C-table (guards, three knobs, error policy, scanner, lifecycle/validation, two MTM) | Guards, error policy: T1 (R7). Scanner, lifecycle: T6, T11. Knobs, MTM: **OPEN** (Q1) |
| Review B / C4: `build_pipeline` home breaks contracts | Resolved R7; INT edits before 3b |
| Review B: W3F `run_sharded`, W4B desk unresolved | Wave 6 (in `replay`); W4B gets values as arguments (R7) |
| Review B: paper protective exits unchecked; T10 test cannot pass | **OPEN** (Q1e) |
| Review B: `context.py` delete; `feed_integrity.py` → W3B; `replay_controller.py` → `ReplayRun` | T4; manifest fixed; T3 |
| Review B: `data_only.py` (delete with the shell vs gateway boot merged into it) | **OPEN** (Q5) |
| Review B: mode passed down as flags (`SU:1220, 1556`) | T1, T15 (Guards / engine state) |
| Review B: clocks `live_fill_bridge.py:368`, `BT:401, 1180, 1578` | T4, T10 |
| Review B: `BacktestEngine(` callers W3A cannot edit | Shim (section 5) |
| Review B: conftest move widens the autouse fixture; `runtime/tests/test_feed_*.py` are W3A's | Dropped: nothing moves (D9); T14 |
| Review B: `application/orders.py:197,254` reuse | T1 note; W4B's own task for the desk |
| Review B (exec): `research_run_store.py` owner; `validation_report_store.py` shares the journal DB path | T8 (manifest fixed for the source file; test: Q3); note for T15 |
| Review B (exec): W2D needs `SU:1192-1225` | INT at the 2b merge (R8); W3A keeps `limits` through T15 |
| Review B (exec): W2B T4 breaks `BT:1228`, `strategy/core/engine.py:30,817` | Deferred past W3A; W3A keeps the path (row 24) |
| Review C1 wave labels; C10 "Files" line lists `trading/tests/runtime/**` first | Resolved: 3b; manifest order W3B → W3A → W3C |
| Review C3: T12 file not owned; replay guard not owned | Resolved R2–R4; guard → W3D |
| Review C6: `test_replay_does_not_block_live_orders` in 3b | Moved to 3c (R8) |
| Review D4: pipeline can drop live-only guards | T13 |
| Review D9: `R/live.py:603` raises for HTTP-only Upstox once `NullStreamBackend` goes | **OPEN** — W3A owns `live.py` from 3b but no task changes `:603`; W3B's brief also holds it open |
| Review F: W3E/F/G | Wave 6 (D8) |
| verify "Exceptions": `R/metrics.py`, `session.py` delete candidates | Dropped: outside importers; left as is |
| verify "Exceptions": `paper_book_fill_source.py` layer | T4 (move) |
| verify "Exceptions": `R/live.py` imports `master_lifecycle` (:51) | Dropped: allowed; cache/loader stay (W3C brief) |
| verify "Exceptions": `application/orders.py` — W3A has no task here | Dropped: touched only if T1 needs it |
| verify "Tests": subject is another package (`test_calendar.py`, `test_instrument_bootstrap.py`, six parity files) | INT at merge; W3A is the owner of record from 3b and fixes what its wave breaks |
| verify "Tests": 5 lifecycle tests | W3C in 3c (last owner) |
| verify "Cross-needs": `SU` imports of six feed files, `BT:43`, `replay_controller.py:602` | T15, T14 |
| verify "Contract conflicts" 1–3, 6 | R7 (INT). 4: W3B. 5 (layer labels): T4 for the fill source; rest cosmetic, dropped |
| verify "Contract conflicts": `application/pyproject.toml` deps, `uv.lock` | T1 edits `application/pyproject.toml`; `uv.lock` INT at merge |
| verify "Replay and lifecycle": start-site table | W3C brief |
| verify domain-support E1 (`SystemClock` removal) | T4 |
| verify domain-support E17 (`RiskManager` both shapes until W3A) | T15 passes `limits`; removing old keywords is `risk.py`'s owner |
| verify domain-support E28 (`benchmarks/bench_order_path.py` unowned, builds `ExecutionEngine`) | **OPEN** — untouched in the manifest |
| verify tests.md: `trading/tests/sdk/` is runtime tests | Resolved: manifest gives `sdk/` to W3A |
| verify "Not checked": `LiveFillBridge` subscribes in ctor; `SU:756-819, 1788-2133` and `BT:1330-1590, 1700-1972` not read in full | T1 and T12 start by reading them |

## 7. Out of scope / moved elsewhere

- Process-wide replay guard removal and `test_replay_does_not_block_live_orders` → W3D, 3c.
- Six feed files, `feed_integrity.py`, 23 pure feed tests' subjects → W3B, 3a.
- Day lifecycle, monitors, stop hooks, restart mid-day → W3C, 3c.
- Import-contract edits, the T5 guard file, `uv.lock`, `fastapi_app.py`, `cli.py` → INT.
- Declaring journal events or `fill_model` → W2A (T9, T11); later ones via INT.
- `run_sharded`, feature cache (W3F), fast screen (W3E), `ModelledDepthFillSource` (W3G) → wave 6.
- W2B T4 (delete the version-keyed recompute path) → after W3A, W2B's marker test.
- Research routes (202 + run id), deleting `lake_simulator` economics → W4A T5, T6.
- T14/T15 → blocked on T13; T05 point-in-time universe → W6B (deferred).

## 8. Gate to hand off

1. Worktree with its own environment; the import-location assert passes (plan §2).
2. `check_ownership.py W3A <3a-tag>`; `lint-imports` (0 violations, 0 `ignore_imports`); ruff and mypy ratchets.
3. `pytest application/tests replay/tests runtime/tests trading/tests/{application,parity,replay,runtime,sdk} tests/golden -q -m "not live"`.
4. Wave gate: backtest equals replay on stored bars; one construction site. T13's tests pass.
5. Golden hashes equal W0's except the listed reasons, fixtures updated in the same commit.
6. Hand-off lists: shims, broken tests of other owners, moved hashes, T7 BLOCKED, every OPEN below
   that was hit. Fresh reviewer reads the diff against section 3.

## 9. Open questions

- **Q1. Behaviour the table leaves undecided** (no source picks): (a) `fill_reference` — config in
  live, `"next_open"` hard-coded in backtest; (b) `pending_max_age_bars` — live only; (c)
  `fill_delay_bars` — backtest only; (d) which mark-to-market implementation survives; (e) whether
  paper simulates protective exits and resting orders (venue bracket today) — without it T10's test
  fails on the gap-through-stop day; (f) cache / position-accountant ownership; (g) whether backtest
  gains the orders and price risk providers; (h) what live and paper pass for corporate actions;
  (i) whether `fees` may be absent; (j) the scan stage's data-source port; (k) fate of `boot(bus=...)`;
  (l) whether the pipeline needs a `BrokerOrdersPort`. Each one can move a golden hash.
- **Q2. T6 files.** Spec 0008 T10 names `strategy/core/{orchestration,engine,definitions,routing}.py`
  and `trading/tests/strategy/test_selection_bindings.py`. W3A owns nothing under `strategy/` (W2C,
  wave 2b, then W5B). The R03/R04/R08 tests are also W2C's.
- **Q3. T8 files.** Spec 0008 T20 names `strategy/.../artifacts.py` (W2C) and
  `execution/tests/test_research_run_store.py` (W1A, W5B). W3A owns only `research_run_store.py`.
- **Q4. T13 aggregator parity.** R8 puts "four batch aggregators agree on one tape" in the 3b gate
  with no test name, file or owner; the four implementations are in domain, market_data and the
  duckdb service, none W3A's. W3D's brief assumes W3A writes it.
- **Q5. `R/data_only.py`.** verify says delete with the gateway shell; the manifest says W3A modify;
  W3B's brief merges the gateway boot half into it in 3a, when W3B does not own it.
- **Q6. T9 vs T15.** Spec 0008 T23 depends on T15, which is blocked on T13. The master plan lists
  T9 as unblocked. If T9 runs first, walk-forward scores on gross-labelled metrics.
- **Q7. `ReplayRun` home.** Plan: `tradex_replay.drivers.ReplayRun`. Manifest: `R/replay_controller.py`
  "becomes ReplayRun", action modify, same path. This brief assumes the class lives in `drivers.py`
  and the runtime module stays as its importable wrapper; nobody owns removing its `guard` parameter
  after W3D deletes the guard in 3c (the file is W3A → W5B).
