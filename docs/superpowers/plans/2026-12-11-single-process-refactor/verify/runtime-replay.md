# Verify: runtime / replay / application against the manifest

Scope: 187 manifest rows under `runtime/` (minus the six feed files), `replay/`, `application/`,
`trading/tests/{runtime,replay,parity,application}/`. Read against the working tree on 2026-12-11.
Every claim cites code. Short paths: `R/` = `runtime/src/tradex_runtime/`, `BT` = `replay/src/tradex_replay/backtest.py`,
`SU` = `R/startup.py`. Nothing was run; imports were read, not executed.

Note: the plan and `manifest.py` changed while this check ran (W3E/W3F/W3G added; `replay/` is now `W3A W3F`).
Findings below are against the manifest as of 10:06.

## Exceptions

### Source files: what each is, and where the rule is wrong

| File | Responsibility | Manifest | Verdict |
|---|---|---|---|
| `R/startup.py` (2133 lines) | Composition root `boot()` plus reconcile, OMS recovery, cold start | W1A W3A modify | Owner list is short: W3C needs it (see "day lifecycle" below) |
| `R/session_impl.py` | `TradingSession`: holds every component, starts/stops monitors | W3A W5B modify | Wiring + day lifecycle. W3C needs it (`start()` :218-244 starts the monitors) |
| `R/session.py` | 9-line re-export of `session_impl` | W3A modify | Fine; delete candidate once callers import one path |
| `R/context.py` | `RuntimeContext`: mode resolved into predicates | W3A modify | Should be **delete**: it exists only to carry mode checks (:33-66) |
| `R/environments.py` | `EnvironmentFactory`, a third wiring that nothing calls | W3A modify | **Dead → delete.** Only refs: lazy export `R/__init__.py:23-26,69-79`, tests `runtime/tests/test_environments.py`, `test_cross_env.py` |
| `R/clocks.py` | 5-line re-export of `tradex_domain.clocks` | W3A modify | **Dead → delete.** Only refs: `R/__init__.py:21,71-77` and three tests in `runtime/tests/` |
| `R/metrics.py` | Shim re-exporting `tradex_observability.metrics.MetricsRegistry` | W3A modify | Delete candidate; callers `SU:68`, `R/data_only.py:39`, `interfaces/.../fastapi_app.py:523` (INT file) |
| `R/logging_config.py` | Structured logging setup | W3A modify | Fine. Only caller `SU:67`. Layer is support, not application |
| `R/data_only.py` | Second composition root for the gateway process (broker + bus only) | W3A modify | Should be **delete** when the gateway shell goes. Imported by `gateway/src/tradex_gateway/brokers.py:243` (W3B) and `SU:567` |
| `R/live.py` | Broker construction from environment credentials | W3A modify | Wiring (infrastructure adapter factory). 13 scripts import it; all are W1B-delete. Imports `master_lifecycle` (:51), a W3C file |
| `R/live_fill_bridge.py` | Broker order stream → `OrderFilled` | W3A modify | Fine, but it is the live half of the event source; reads wall clock (:368) |
| `R/paper_book_fill_source.py` | Paper book-matching `FillSource` | W3A modify | Target layer should be **execution** (it is a `FillSource`); W3G (3b) edits fill sources and does not own it |
| `R/feed_integrity.py` | Feed gap/duplicate accounting | W3A modify | **Should be W3B.** Only consumers: `R/market_feed.py:64` (W3B, deleted) and `SU:165` inside `_compose_live_feed` |
| `R/replay_controller.py` | Replay run state machine over a `BarAggregator` | W3A modify | Becomes `tradex_replay.drivers.ReplayRun`; so **move/delete**, not modify. Imports `bar_aggregator` (:602) |
| `R/streaming.py` | RxPY subscription handle | W3A modify | Fine. Used by `session_impl.py:48`, `interfaces/.../routes/stream.py:792` |
| `R/writer_lock.py` | Single live writer lockfile | W3A modify | Fine |
| `R/master_lifecycle.py` | Master file cache + loader (:37, :106) **and** refresh thread (:130) | W3C modify | Only the scheduler is day lifecycle. `MasterFileCache`/`MasterLoader` are broker data, used by `R/live.py:51,226-266` (W3A, wave 3a) |
| `R/reconciliation_monitor.py` | Periodic reconcile thread (:99) **and** seam/factory wiring (:400, :421, :691) | W3C modify | Factory is wiring. `interfaces/.../safety.py:61` imports the seams (W1E W4A file) |
| `R/session_close.py` | 15:30 IST bar flush thread | W3C modify | Correct |
| `replay/.../backtest.py` (1972 lines) | Second wiring (:777-832, :1224-1258) + fill model for stops/targets/resting orders (:853-1169, :1590+) + metrics | W3A W3F modify | Correct owner. The fill model is not wiring and has no home in the plan (see Double wiring) |
| `replay/.../synthetic_ticks.py` | Candle → synthetic ticks; imports `FakeClock` (:39, :96) | W3A W3F | Fine |
| `replay/.../walk_forward.py`, `optimization.py`, `validation.py` | Take a `run_fn` callable; never build an engine (`walk_forward.py:212`, `optimization.py:63`, `validation.py:100`) | W3A W3F | Fine. `SU:367` imports `validation.rehydrate_report` |
| `replay/.../monte_carlo.py` | Bootstrap confidence intervals | W3A W3F modify | **Dead in source.** Only ref: `replay/tests/test_monte_carlo.py`. Uses module `random` when `seed is None` (:28) |
| `application/.../orders.py` | Order command handlers; only caller `interfaces/.../routes/orders.py:14-33` | W3A W4B modify | W3A has no task here. Drop W3A unless T10 needs it |

### Day lifecycle that sits in W3A files

W3C (wave 3b) owns three files, but the lifecycle it must take over is in files it may not edit:

- Start sites: `SU:1751` `session.start()`, `SU:1754` `strategy_registry.start_all()`, `SU:1756` `master_scheduler.start()`, `SU:1758` `session_close.start()`; `session_impl.py:231-234` starts `feed_monitor` and `reconciliation_monitor`.
- Stop sites: `session_impl.py:276-327`; stop hooks `SU:1686-1709`.
- Open/reconcile preconditions: `_run_startup_reconciliation` `SU:2007` (called `SU:1667`), `_recover_oms_from_events` `SU:2097` (called `SU:1311`), `_reconcile_cash` `SU:1885`, `_install_post_reconnect_reread` `SU:1950`, `_cold_start_feed` `SU:1805` (called `SU:1740`), cash anchor `SU:1340-1350`.

W3C T2 ("monitors become tasks owned by the machine") and T3 (restart mid-day) cannot be done without `startup.py` and `session_impl.py`. Add W3C to both (wave 3b, no same-wave conflict with W3A).

### Tests: owner follows the directory, not the subject

- **36 test files owned by W3A import the six feed files** that W3B deletes or moves in the same wave. W3B cannot update them; W3A's suite goes red at the W3B merge. Pure feed tests (no other runtime import), which should be W3B with target `market_data/tests/feed/`:
  `trading/tests/runtime/test_bar_aggregator.py`, `test_bar_aggregator_late_ticks.py`, `test_bar_frame_source.py`, `test_feed_monitor.py`, `test_feed_recovery.py`, `test_feed_recovery_delivery.py`, `test_feed_recovery_epoch_alignment.py`, `test_feed_recovery_gap_count.py`, `test_feed_registry_boot_tape.py`, `test_feed_supervisor.py`, `test_feed_integrity.py`, `test_market_feed.py`, `test_market_feed_reconnect_wire.py`, `test_market_feed_thread_safety.py`, `test_order_stream_degraded_recovers.py`, `test_symbol_cadence.py`, `test_tape_feed_attachment.py`, `test_tape_recorder.py`, `test_tape_replay.py`; `runtime/tests/test_feed_recovery_epoch.py`, `test_feed_state_machine.py`, `test_zero_parity_source_agnostic.py`; `trading/tests/parity/test_tape_roundtrip.py`.
- Mixed (feed + boot), need both workstreams: `trading/tests/runtime/conftest.py` (:25-26 import `bar_aggregator`, `feed_recovery`; autouse fixture patches `startup` :155), `test_boot_cold_start_wiring.py`, `test_boot_rollback.py`, `test_feed_cold_boot.py`, `test_feed_instruments_boot.py`, `test_feed_recovery_path.py`, `test_order_stream_watchdog.py`, `test_replay_controller.py`, `runtime/tests/test_domain_constant_adoption.py`; parity: `test_backtest_live_tape_parity.py`, `test_mode_clock_and_timestamps.py`, `test_sba_late_tick_parity.py`, `test_slippage_vs_book_parity.py`.
- **5 lifecycle tests owned by W3A, subject is W3C:** `test_master_lifecycle.py`, `test_master_refresh_wiring.py`, `test_reconciliation_monitor.py`, `test_reconciliation_wiring.py`, `test_session_close.py`.
- **Subject is another package:** `trading/tests/runtime/test_calendar.py` (imports only `tradex_domain.market_calendar`; W2A T4 rewrites the calendar in wave 2a and cannot touch this file), `test_instrument_bootstrap.py` (domain only); parity `test_cross_provider.py` and `test_paper_fill_convergence.py` (brokers + execution), `test_mode_parity_across_paths.py` and `test_recon_golden.py` (execution only), `test_next_open_multistrategy_parity.py` (strategy only), `test_projection_is_api_contract.py` (execution + interfaces).
- **Tests of dead code** (delete with their subject): `runtime/tests/test_clocks.py`, `test_environments.py`, `test_cross_env.py`, `replay/tests/test_monte_carlo.py`.
- **`conftest.py` move changes scope.** `trading/tests/runtime/conftest.py` → `runtime/tests/conftest.py`: its autouse fixture (:137) would start applying to the ten files already in `runtime/tests/`, which have no conftest today.
- No target-path collision in scope. (One outside it: `trading/tests/strategy/test_registry.py` → `strategy/tests/test_registry.py` already exists.)

## Double wiring table

| Part | `startup.py` | `backtest.py` | Differs |
|---|---|---|---|
| Bus | `ReactiveBus(metrics)` :636, wrapped thread-safe for paper/live :637-639; injectable :432 | `ReactiveBus()` :777 | No metrics, never thread-safe, not injectable in backtest |
| Metrics | `MetricsRegistry()` :628 | none | Missing in backtest |
| Broker | built :613-625; `connect()` :1319; auth probe :1322-1327 | none | Missing in backtest |
| Slippage | `PercentageSlippageModel` from config :644-648 | constructor arg :515 | Source of the value |
| Fees | `FeeCalculator()` if `fees_enabled` :649-651 → engine :1249 | constructor arg :514 → engine :819 | Both optional |
| Fill source | `_compose_fill_source` :264-291, four-way mode switch; paper `bind_cache` :1277 | `SimulatedFillSource(slippage, max_fill_fraction, volume_provider)` :804-812, or injected :813 | Partial-fill args exist only in backtest; `startup`'s BACKTEST branch builds a plain one :286 |
| Clock | `SystemClock()` five times: :278, :1122, :1207, :1457, :1471; `paper_clock` callable :441 | `FakeClock()` default :596; `set()` per event :1622, :1646; `risk.set_clock` :1257 | No single clock object in `startup` |
| Idempotency guard | memory or SQLite :335-356 → engine :1249 | none | Missing in backtest |
| Event store | `SQLiteEventStore` :343 → engine :1251; recovery :1311 | none | Backtest has no journal today. "Journal always on" adds one and may move golden hashes |
| Fill dedup | `DurableFillDedup` :1243 → engine :1252 | none | Missing in backtest |
| Risk baseline store | :362 → `RiskManager` :1229 | none | Missing in backtest |
| RiskManager | always built :1192-1230 from `cfg.risk.effective_limits()` :1189; clock `SystemClock()` :1207 | injected or **None** :517, :600 | Backtest default is no risk gate at all |
| Risk providers | positions :1260, orders :1266, price :1267, broker cash :1286, `fail_closed_cash` :1287 | positions :1250 and engine-ledger cash :1254 only if unbound; `reset_rate_window` :1258 | Orders and price providers never bound in backtest |
| Trading cache | created inside the engine (`engine.cache`) | `TradingCache()` :778 passed as `cache=` :818 | Who owns it |
| ExecutionEngine | :1247-1256: bus, fill source, risk, metrics, guard, fees, `feed_supervisor`, `event_store`, `fill_dedup`, `require_risk`, `require_feed`, `require_durable_events` | :814-832: bus, fill source, risk, cache, fees, `cash`, `allow_negative_cash`; or a whole injected engine :525, :601 | Keyword sets overlap only on bus, fill source, risk, fees |
| Cash | broker cash read after connect, `restore_cash(..., re_anchor=True)` :1340-1350 | `cash=initial_capital` :830; `allow_negative_cash = risk_manager is None` :831; `_apply_cash_delta` :845 | Source and floor policy |
| Kill switch | `engine.kill_switch = cfg.kill_switch_default` :1288 | none | Missing in backtest |
| Order gate | `live_orders_enabled` into risk :1220 and session :1556 | none | Missing in backtest |
| Feed readiness | `FeedSupervisor()` :1175 → engine :1250 | none | Missing in backtest |
| Mark to market | `MarkToMarketService(cache, bus, metrics)` :1272 | own `_mark_to_market` :1913 using `MarkToMarketService.select_mark` :1968; equity curve :1631-1639 | Two implementations |
| Position accountant | engine-internal | `PositionAccountant(cache)` :779 | Extra in backtest |
| Corporate actions | none | store :516; applied :1263-1270, :1827 | Missing in live/paper |
| Sizer | `account_sizer(equity=0, equity_source=broker cash for paper/live)` :861-870 | `PositionSizer(equity=initial_capital, label="backtest")` :656-662, or injected :522 | Equity source (plan A2) |
| Indicators | not passed at :879-889; engine creates `AnalyticsRuntime` lazily (`strategy/.../core/engine.py:814-819`) | `AnalyticsRuntime()` eager :1229 → :1235 | Eager vs lazy |
| ReactiveStrategyEngine | :879-889: `fill_reference=cfg.execution.fill_reference`, `pending_max_age_bars` | :1230-1242: `fill_reference="next_open"` hard-coded, `fill_delay_bars` | Three knobs differ |
| Strategy registration | selection :893; `StrategyRegistry` + `StrategyRuntime` with pause/resume/stop :890-1014; per-instrument definitions :984-1014; spec validation :1024-1046 | `strategy_engine.register(strategy)` :1243 | Backtest: one strategy, no lifecycle, no validation |
| Scanner | `ScannerEngine` :1124; bus subscription :1132; data source by mode :1087-1101 | none | Missing in backtest |
| Market events in | `_compose_live_feed` :1486; `wire_bar_aggregation` :1583; cold start :1740 | `for event in data` :1613; `bus.publish` :1630, :1647 | Push vs pull |
| Fills in | `LiveFillBridge` :1445-1458 | `Fill` items in data → `OrderFilled` :1655 | Second event source in live |
| Protective exits, resting orders | none (venue bracket) | registry :853-1169; `advance_resting` :1597; exit tag `backtest-protective-exit` :1479 | Backtest only, ~700 lines inside `run()` |
| Error policy | `ErrorOccurred` → log + counter :1294-1302 | `ErrorOccurred` → abort run :1205-1211, :1614 | Opposite |
| Reconciliation | monitor :1532-1537; startup reconcile :1667 | none | — |
| Teardown | stop hooks :1686-1709 | `engine.shutdown()`, `dispose_all()` :1680-1681 | — |

**Planned signature `build_pipeline(source, clock, fill_source, journal, limits, strategies)` is missing what the code needs:**

1. **Opening cash and its live source** (`cash=`, broker cash provider, sizer equity source): :830, :861-870, :1286, :1340-1350.
2. **Fee calculator** (optional in both today): :649, :514.
3. **Metrics registry**: threaded into bus, engine, risk, MTM, feed.
4. **Bus or its threading policy**: plain for backtest, serialized for paper/live :637.
5. **Feed readiness port** for `require_feed` :1250-1254, and W3B T3 "stale feed blocks entries".
6. **A second event source for order updates/fills**, plus the broker for cancel and reconcile: :1445, :1655.
7. **Execution knobs**: `fill_reference`, `pending_max_age_bars`, `fill_delay_bars`, kill-switch default, `live_orders_enabled`.
8. **Corporate actions store**: :516.
9. **"No limits" must be expressible** in `RiskLimits`. Backtest default is `risk_manager=None` with unlimited buying power (:831). A mandatory `limits` changes golden hashes unless W0 captures them with a manager.
10. **Idempotency guard, fill dedup, risk baseline store**, unless `JournalPort` is defined to supply all three.

The stop/target/resting-order fill model (`BT:853-1169`, `:1590-1610`) is in neither `fill_source` nor any planned file. T4 "delete the second wiring" cannot delete it; it needs a named destination (a `FillSource`, or the driver).

## Mode branches

All mode checks in scope are in composition-root modules. None is in a class that runs per event. Mode still reaches lower layers as booleans.

| Where | Lines | Root? |
|---|---|---|
| `SU boot()` | :555, :582, :584, :586, :601, :603, :614, :637, :692 | root |
| `SU _compose_fill_source` | :271, :285, :287, :289 | root |
| `SU _compose_durability` | :345 | root |
| `SU _select_strategies` | :393 | root |
| `SU _compose_strategies` | :867, :1051 | root |
| `SU _compose_scanner` | :1087, :1116 | root |
| `SU _boot_tail` | :1175, :1220, :1222, :1233, :1234, :1276, :1282, :1322, :1340, :1364, :1485, :1556, :1637, :1657 | root |
| `SU _broker_matches_config` | :109 (`name == "paper"`) | root |
| `R/context.py` | :34, :38, :42, :46, :51, :61, :66 | helper for root |
| `R/data_only.py` | :142, :156, :177, :182 | second root |
| `R/environments.py` | :67, :69, :71, :73 | dead third root |
| `R/session_impl.py` | :109 stores mode, :519 exposes it, :616 and :728 set it in `paper()`/`live()` | session object; the stored mode is read below the root by `interfaces/.../routes/orders.py:131` (`mode == "replay"`) |
| `BT` | :831 `allow_negative_cash=self._risk_manager is None`; tag checks :891, :1061, :1137 | implicit mode in the second wiring |

Mode passed down as a flag (the check moves, the dependence stays): `live_orders_enabled` → `RiskManager` `SU:1220`; `require_fresh_marks` `SU:1222`; `require_risk`/`require_feed`/`require_durable_events` → `ExecutionEngine` `SU:1253-1255`; `fail_closed_cash` `SU:1287`.

## Clocks

Clock classes:
- `tradex_domain.protocols`: `Clock` :257, `SystemClock` :267, `TradingClock` :453.
- `tradex_domain.clocks`: `LiveClock` :20, `SimClock` :34, `ReplayClock` :61. In scope they are used only by dead `R/environments.py:81,93,105,117` and re-exported by `R/clocks.py`.
- `FakeClock` `BT:387`.
- Callables used as clocks: `paper_clock` `SU:441`; `R/session_close.py:54`; `R/reconciliation_monitor.py:140`; token `clock`/`sleeper` `R/live.py:325-326, 373, 490-491, 566`; `R/master_lifecycle.py:53`.

Direct wall-clock reads in scope:

| File:line | Read |
|---|---|
| `SU:278, 1122, 1207, 1457, 1471` | `SystemClock()` constructed five times |
| `R/live_fill_bridge.py:368` | `datetime.now(UTC)` fallback fill time (documented as deliberate, :41) |
| `R/reconciliation_monitor.py:140, 521` | `datetime.now(UTC)` default |
| `R/session_close.py:54` | `datetime.now(IST)` default |
| `R/logging_config.py:81, 95` | `datetime.now(UTC)` log timestamps |
| `R/live.py:325-326, 373, 490-491, 566` | `time.time`, `time.sleep` defaults for token refresh |
| `R/master_lifecycle.py:53` | `time.time` default; file mtime compare :100 |
| `BT:401` | `FakeClock()` with no start reads `datetime.now(UTC)`; this is the default at `BT:596` and `synthetic_ticks.py:96` |
| `BT:1180, 1578` | `self._clock.now()` stamps rejected orders and resting orders (wall time until the first event sets the clock) |

Timers that sleep on real time: `R/session_close.py:106`, `R/reconciliation_monitor.py:262`, `R/master_lifecycle.py:187` (`Event.wait(interval)`); `R/replay_controller.py:348` (`asyncio.sleep`, injectable).
Randomness: `replay/.../monte_carlo.py:28` (unseeded module `random`); `synthetic_ticks.py:100` (seeded).

## Replay and lifecycle

**Process-wide replay guard.** Defined in `interfaces/src/tradex_interfaces/replay_guard.py:6` (`ReplayGuard`, one run id process-wide, :21-23). It is not in W3A's files:

| Use | File:line | Manifest owner |
|---|---|---|
| Definition | `interfaces/.../replay_guard.py` | W1E W4A |
| Created on the app | `interfaces/.../fastapi_app.py:45, 212, 227-228, 402` | INT W3D W4F |
| Blocks order mutations while any replay is active | `interfaces/.../routes/orders.py:126-141, 208, 252, 287, 384` | W1E W4A |
| Module lock and lazy create; handed to the controller | `interfaces/.../routes/stream.py:83, 322-327, 1284` | W3D (wave 3b) |
| Acquire/release (injected `guard`) | `R/replay_controller.py:333, 346, 464-466, 752-756, 779-783` | W3A |
| Test | `trading/tests/interface/test_replay_guard.py` | W1E W4A W5C |

W3A T4 "delete the process-wide replay guard" and T3 `test_replay_does_not_block_live_orders` need `replay_guard.py`, `orders.py`, `stream.py` and `fastapi_app.py`. W3A owns none. Either hand those edits to W3D/INT, or W3A only stops passing a guard and the class is deleted in 3b.

**FakeClock.** Defined `BT:387`. Users: `BT:596`, `synthetic_ticks.py:39, 96`; tests `trading/tests/replay/test_replay_backtest.py`, `test_synthetic_ticks.py`. Comments only: `SU:1205`, `domain/.../protocols.py:270` (W2A file). Unrelated classes with the same name exist in `gateway/tests/gateway_support.py` and `trading/tests/runtime/test_live_token_path.py`; a name-based guard will hit them.

**BacktestEngine callers outside W3A's files.** T4 removes the wiring inside `BacktestEngine.run`. Direct constructions W3A cannot edit: `interfaces/.../routes/chart.py:269` (W1E W4A), `interfaces/.../agent/tools.py:130` (W1E W4D), and tests in `trading/tests/contracts/` (2 files, W1D), `execution/` (1), `integration/` (1, INT), `interface/` (1), `strategy/` (1, W2C). In scope: 34 test files construct it.

**Periodic tasks and threads started at boot:**

| Task | Defined | Constructed | Started | Stopped |
|---|---|---|---|---|
| `SessionCloseFlush` (thread) | `R/session_close.py:28, 93` | `SU:1629` | `SU:1758` | stop hook `SU:1687` |
| `InstrumentRefreshScheduler` (thread) | `R/master_lifecycle.py:130, 152` | `SU:252` | `SU:1756` | `session_impl.py:322-327` |
| `ReconciliationMonitor` (thread) | `R/reconciliation_monitor.py:99, 176` | `SU:1532-1537` | `session_impl.py:231-234` | `session_impl.py:285-290` |
| `FeedStaleMonitor` (thread) | `R/feed_monitor.py:152` (W3B) | `SU:241` | `session_impl.py:231-234` | `session_impl.py:276-281` |
| `OrderStreamWatchdog` | `R/feed_monitor.py` (W3B) | `SU:1372` | polled by `FeedStaleMonitor` (`SU:244`) | with the monitor |
| `MarketFeed` (reconnect thread `R/market_feed.py:606`) | W3B | `SU:190` | `_cold_start_feed` `SU:1740` | `session_impl.py:291-293` |
| `LiveFillBridge` (order stream subscription) | `R/live_fill_bridge.py:298` | `SU:1445` | subscribes on construction (not verified) | `session_impl.py:308-310` |
| `MarkToMarketService` (bus subscriber) | `execution/.../mark_to_market.py` | `SU:1272` | on construction | `session_impl.py:296-298` |
| `StrategyRegistry.start_all` | strategy | `SU:890` | `SU:1754` | stop hook `SU:1689` |
| Bar aggregator | W3B | `SU:1583` | on construction | stop hook `SU:1699` |
| Tape recorder | W3B | `SU:183` | on open | stop hook `SU:1709` |
| Writer lock `atexit` release | `R/writer_lock.py:59` | `SU:695` | `SU:705-706` | `session_impl.py` stop, last |
| Post-reconnect re-read hook | `SU:1950` | `SU:1678` | on reconnect | — |
| Replay feed loop (asyncio task) | `R/replay_controller.py:476` | per WS command | — | `:739` |

## W3A/W3B cross-needs

Every import between W3A-owned source and the six feed files, gateway, or market_data:

| From (owner) | Line | Imports | Problem in wave 3a |
|---|---|---|---|
| `SU` (W3A) | :40-43 (TYPE_CHECKING) | `FeedStaleMonitor`, `FeedRecoveryCoordinator`, `FeedSupervisor`, `MarketFeed` | Both W3B targets are deleted (`market_feed`, `feed_supervisor`) |
| `SU` | :166 | `feed_monitor.FeedStaleMonitor, SymbolCadenceMonitor` | moved |
| `SU` | :167-170 | `feed_recovery.FeedRecoveryCoordinator, ParquetHistoryProvider` | moved |
| `SU` | :171 | `market_feed.MarketFeed` | deleted |
| `SU` | :176 | `tape_recorder.open_tape_recorder` | moved |
| `SU` | :1164 | `feed_supervisor.FeedSupervisor` | deleted |
| `SU` | :1371 | `feed_monitor.OrderStreamWatchdog` | moved; it is an order-stream watchdog, not a market-data class |
| `SU` | :1579 | `bar_aggregator.wire_bar_aggregation` | moved |
| `SU` | :1088-1089 | `tradex_market_data.market_provider`, `window_loader` | W3B edits `market_data/**` |
| `R/replay_controller.py` (W3A) | :602 | `bar_aggregator.bucket_start` | moved |
| `BT` (W3A) | :43 | `tradex_market_data.corporate_actions.CorporateActionStore` | W3B edits `market_data/**` |
| `R/market_feed.py` (W3B) | :64 | `feed_integrity.FeedIntegrityTracker` (W3A file) | reverse edge |
| `gateway/.../brokers.py` (W3B) | :243 | `tradex_runtime.data_only.boot_data_only` (W3A file) | reverse edge; forbidden once gateway code lives in `market_data` |
| `gateway/.../live.py` (W3B) | :21 | `tradex_runtime.bar_aggregator` | inside W3B |
| `R/session_impl.py` (W3A) | :92-99, :231, :276-293, :631-682 | no import; duck-typed `market_feed`, `feed_supervisor`, `feed_monitor`, `feed_recovery` (`.start()`, `.stop()`, `.recover()`) | W3B T2 replaces these with `FeedService`; the session attributes and `start_market_feed` are W3A's to change |

Result: W3A and W3B both need `startup.py` in the same wave. W3B T2 ("core consumes `FeedService`; delete `runtime/market_feed.py`") cannot land without rewriting `_compose_live_feed` (`SU:154-261`), the supervisor line `SU:1175`, the watchdog block `SU:1364-1374`, the aggregator block `SU:1577-1617`, and `_cold_start_feed` (`SU:1805`). W3A rewrites the same function body for `build_pipeline`. The merge order "W3B, then W3A" does not help: W3B may not edit the file at all.

Ways out (pick one before wave 3a):
- Split 3a: W3B first (owns the feed block of `startup.py` and `session_impl.py` for that wave), W3A after.
- Or W3B keeps old module paths alive as re-export shims in wave 3a; W3A switches `startup.py` to `FeedService`; the integrator deletes the shims.
- In both cases move `feed_integrity.py` and the 23 pure feed tests to W3B.

## Contract conflicts

| # | Contract today | Plan needs | Evidence |
|---|---|---|---|
| 1 | `tradex_replay` may not import `tradex_runtime` | `build_pipeline` lives in runtime; `tradex_replay.drivers.run_backtest(pipeline)` must receive a built pipeline. `BacktestEngine` cannot stay as a thin wrapper that calls `build_pipeline`. W3F's `tradex_replay.shards.run_sharded(plan, ...)` builds pipelines per shard, so it needs the forbidden edge or an injected factory | `pyproject.toml` "replay layer" contract; `tests/test_import_boundaries.py` `_ALLOWED["replay"]` |
| 2 | `tradex_application` may import only `tradex_domain`, `tradex_execution` | W4B desk needs a market view, indicators (VWAP, opening range, beta) and config; plan §0.5 puts "application services: research, desk, lake" above `build_pipeline`. Forbidden today: runtime, market_data, analytics, brokers, config | `pyproject.toml` "application layer" contract; `_ALLOWED["application"]`; `application/pyproject.toml` deps |
| 3 | `tradex_runtime` may not import `tradex_analytics` directly | `pipeline.py` constructs the indicator engine (W2B) that `backtest.py:1229` builds today. Live avoids the edge only because the strategy engine builds it lazily (`strategy/.../core/engine.py:814-819`) | `_ALLOWED["runtime"]`; comment at `SU:323-324` |
| 4 | `tradex_market_data` may import only `tradex_domain`, `tradex_config` | Moved feed files import more: `tape_recorder.py:80` imports `tradex_brokers`; `market_feed.py:64` imports `tradex_runtime.feed_integrity`. (Other agent's scope; listed because it decides item above) | `_ALLOWED["market_data"]`; "market_data layer" contract |
| 5 | `manifest.py` `LAYER`: runtime, replay, application all → `application` | `paper_book_fill_source.py` is an execution `FillSource`; `logging_config.py`, `metrics.py`, `writer_lock.py` are support; `live.py` is infrastructure | file headers; `R/paper_book_fill_source.py:105` |
| 6 | Global Constraint: "0 `ignore_imports`", contracts stay green | Items 1-3 need `pyproject.toml` and `tests/test_import_boundaries.py` edits. Both are INT files; no INT task lists them before wave 3a/4a | plan §2 "Integrator" |

**`application/` today vs the plan.** Six files: `pyproject.toml`, `__init__.py` (exports six order functions), `orders.py`, `py.typed`, two test files. No `desk/` directory or name exists, so creating `application/src/tradex_application/desk/` collides with nothing. Conflicts are the import contract (item 2), the package dependencies (`application/pyproject.toml` lists only domain and execution; `uv.lock` is INT), and one overlap: `orders.py:197` `build_bracket_request` and `:254` `submit_bracket_order` already shape and submit bracket orders, which is what desk `confirm` does. Reuse them; do not write a second bracket path.

## Not checked

- Nothing was executed: no tests, no `lint-imports`, no import of any module. Dead-module verdicts are from text search over tracked and untracked `*.py` (docs excluded); dynamic imports and entry points in `pyproject.toml` scripts were not searched.
- The six feed files, `gateway/**` and `market_data/**` internals (another agent). Only their import lines toward W3A files were read.
- `startup.py` lines 756-819 (`_safe_teardown`) and 1788-2133 (cold start, reconcile, OMS recovery) were located by `def` line, not read line by line.
- `backtest.py` lines 1330-1590 and 1700-1972 (bridge, protective exit engine, metrics) were sampled, not read in full. The unfinished T11 hunk (plan L0.4) was not separated from the rest.
- Whether paper mode simulates protective exits anywhere (needed for "backtest and paper same journal").
- Whether `LiveFillBridge` subscribes in its constructor.
- Mode checks inside `execution`, `strategy`, `brokers`, `interfaces` (outside scope). A text search found `mode` comparisons only in `analytics` (likely indicator parameters) and `domain/enums.py`; not opened.
- Test files were classified by which modules they import, not by reading assertions. The 34 in-scope tests that build `BacktestEngine(` were counted, not reviewed for what must change.
- The design HTML was text-searched for six terms, not read in full.
