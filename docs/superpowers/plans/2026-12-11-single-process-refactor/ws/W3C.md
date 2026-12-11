# W3C — trading-day lifecycle (consolidated brief)

Built from: master plan (§4, §5 W3C, Review Focus 1), `corrections.md` Part 1 then Part 2 (R8, R13,
"Journal events", D8; Part 2 wins), `review.md` A–D, `verify/runtime-replay.md` ("Day lifecycle that
sits in W3A files", "Clocks", "Replay and lifecycle"), `verify/tests.md`, `verify/domain-support.md`
(E4, C9), `verify/exec-strategy-analytics.md`, `file-manifest.csv`.
Short paths: `SU` = `runtime/src/tradex_runtime/startup.py`, `R/` = `runtime/src/tradex_runtime/`.
All `file:line` references are the ones the sources cite.

## 1. Goal, wave, order

**Goal.** One `TradingDayMachine` owns the day: it advances through `DayState`, holds the state when
a precondition fails, and owns the monitors that today are started from several places. A restart
mid-day rebuilds positions, orders and kill-switch state from the journal and reconciles with the
broker before entries reopen. Cancels and risk-reducing orders are legal in every state (R13).

| Item | Value |
|---|---|
| Wave | **3c**, in parallel with W3D only (D8) |
| Depends on | W3A (3b: `build_pipeline`, rewired `startup.py` / `session_impl.py`), W3B (3a: `FeedService`, `FeedReadiness`), W2A (`DayState`, `TradingDay`, `KillState`, day events), W1A (journal, kill switch as events, recovery) |
| Merges | After the 3b tag; **before W3D** (W3D's day-state query reads the machine) |
| Wave gate | Taped paper day replays to the same journal hash; restart mid-day passes; cancels and reductions legal in every day state |
| Live trading (R6/D7) | None until the 3c gate passes; live strategy orders allowed at the 3c tag after the owner's out-of-sandbox run. Node desk paper-only until 4c |

## 2. Files (manifest: 79 rows, all modify)

| Directory | Rows | Owners in order |
|---|---|---|
| `runtime/src/tradex_runtime/` | 3 | W3C only: `session_close.py`, `master_lifecycle.py`, `reconciliation_monitor.py` |
| `runtime/src/tradex_runtime/` (shared) | 2 | below |
| `trading/tests/runtime/` | 74 | W3B → W3A → **W3C** (every file) |

Listed individually (shared):

| Path | Action | Owners / note |
|---|---|---|
| `R/startup.py` | modify | W1A → W3B → W3A → **W3C** (waves 1, 3a, 3b, 3c) |
| `R/session_impl.py` | modify | W3A → **W3C** (3b, 3c) |

No deletes, no moves, no manifest notes. New file: `R/day.py` (plan §5; a directory W3C owns). No new
directories. The master plan's "Files" line lists three files; the manifest adds the two shared ones
because the start and stop sites live there.

Not W3C's: `runtime/tests/**` (W3A → W5B); the feed files, including `feed_monitor.py`, now under
`market_data/feed/` (W3B); `execution/**` (the engine and its order gate); `domain/events.py`;
`interfaces/**` (W3D owns the day-state query; `routes/safety.py` is W1E/W4A's).

## 3. Consumes / Produces

**Consumes.**
- W2A: `DayState` (`PRE_OPEN`, `OPEN`, `CLOSING`, `CLOSED`, `RECONCILED`), `TradingDay`, `KillState`,
  `Clock`; journal events `DayAdvanced` and `DayTransitionBlocked`, declared by W2A T11 in wave 2a.
  W3C does not edit `domain/events.py` or the unpickle allowlist; an event found missing in 3c is
  requested from INT.
- W1A: kill switch and live-arm state rebuilt from the journal; OMS recovery from dispatch intents;
  `ExecutionEngine.orders_allowed() -> OrderGate`.
- W3A: `boot()` calling `build_pipeline`; `Pipeline.snapshot()` / `restore()`; the 3b tests
  `test_startup_reconciliation_runs_before_entry` and `test_oms_recovery_runs_on_boot`, which must
  still pass.
- W3B: `FeedService`, `FeedReadiness`; the feed monitor and watchdog.

**Produces.**
- `TradingDayMachine.advance(to: DayState) -> DayEvent` in `R/day.py`. A failed precondition raises
  `DayTransitionBlocked` and holds the state. (Naming: Q2.)
- The monitors as tasks the machine starts and stops (list in 3.1).
- Rule (R13): only risk-increasing entries need `OPEN`. Cancels and risk-reducing orders are legal in
  every `DayState`. A restart with an open position and a failed reconcile holds in `PRE_OPEN` with
  exits and cancels allowed.
- The machine's current state, readable by W3D's day-state query (R10).

### 3.1 Periodic tasks and threads started at boot (verify/runtime-replay, whole table)

| Task | Defined | Constructed | Started | Stopped | In 3c |
|---|---|---|---|---|---|
| `SessionCloseFlush` (thread) | `R/session_close.py:28, 93` | `SU:1629` | `SU:1758` | stop hook `SU:1687` | machine task (T2) |
| `InstrumentRefreshScheduler` (thread) | `R/master_lifecycle.py:130, 152` | `SU:252` | `SU:1756` | `session_impl.py:322-327` | machine task (T2) |
| `ReconciliationMonitor` (thread) | `R/reconciliation_monitor.py:99, 176` | `SU:1532-1537` | `session_impl.py:231-234` | `session_impl.py:285-290` | machine task (T2) |
| `FeedStaleMonitor` (thread) | `R/feed_monitor.py:152` (W3B) | `SU:241` | `session_impl.py:231-234` | `session_impl.py:276-281` | W3B's class; started and stopped by the machine (Q3) |
| `OrderStreamWatchdog` | `R/feed_monitor.py` (W3B) | `SU:1372` | polled by `FeedStaleMonitor` (`SU:244`) | with the monitor | with the feed monitor |
| `MarketFeed` (reconnect thread `R/market_feed.py:606`) | W3B | `SU:190` | `_cold_start_feed` `SU:1740` | `session_impl.py:291-293` | W3B's `FeedService`; cold start is a precondition (T1) |
| `LiveFillBridge` (order stream subscription) | `R/live_fill_bridge.py:298` | `SU:1445` | on construction (not verified) | `session_impl.py:308-310` | W3A's (pipeline `order_events`); not a machine task |
| `MarkToMarketService` (bus subscriber) | `execution/.../mark_to_market.py` | `SU:1272` | on construction | `session_impl.py:296-298` | pipeline-internal (W3A) |
| `StrategyRegistry.start_all` | strategy | `SU:890` | `SU:1754` | stop hook `SU:1689` | pipeline bindings (W3A); start is gated by `OPEN` (Q1) |
| Bar aggregator | W3B | `SU:1583` | on construction | stop hook `SU:1699` | W3B |
| Tape recorder | W3B | `SU:183` | on open | stop hook `SU:1709` | W3B |
| Writer lock `atexit` release | `R/writer_lock.py:59` | `SU:695` | `SU:705-706` | `session_impl.py` stop, last | stays last |
| Post-reconnect re-read hook | `SU:1950` | `SU:1678` | on reconnect | — | stays |
| Replay feed loop (asyncio task) | `R/replay_controller.py:476` | per WS command | — | `:739` | W3A / W3D; not the day machine |

Line numbers are from before waves 3a and 3b; both rewrite these functions. Re-locate by name.

### 3.2 Start sites, stop sites and preconditions (verify/runtime-replay)

- **Start:** `SU:1751` `session.start()`, `SU:1754` `strategy_registry.start_all()`, `SU:1756`
  `master_scheduler.start()`, `SU:1758` `session_close.start()`; `session_impl.py:231-234`
  (`feed_monitor`, `reconciliation_monitor`); `session_impl.py:218-244` is `start()`.
- **Stop:** `session_impl.py:276-327`; stop hooks `SU:1686-1709`.
- **Preconditions to open:** `_run_startup_reconciliation` `SU:2007` (called `SU:1667`),
  `_recover_oms_from_events` `SU:2097` (called `SU:1311`), `_reconcile_cash` `SU:1885`,
  `_install_post_reconnect_reread` `SU:1950`, `_cold_start_feed` `SU:1805` (called `SU:1740`),
  cash anchor `SU:1340-1350`.

### 3.3 Clocks and timers in W3C's files (verify/runtime-replay)

| File:line | Read |
|---|---|
| `R/session_close.py:54` | `datetime.now(IST)` default callable |
| `R/reconciliation_monitor.py:140, 521` | `datetime.now(UTC)` default |
| `R/master_lifecycle.py:53` | `time.time` default; file mtime compare `:100` |
| `R/session_close.py:106`, `R/reconciliation_monitor.py:262`, `R/master_lifecycle.py:187` | `Event.wait(interval)` — sleeps on real time |

These are injectable defaults today. No source adds a task to change them (section 6).

### 3.4 What in the three files is not day lifecycle (verify "Exceptions")

- `master_lifecycle.py`: only the refresh thread (`:130`) is lifecycle. `MasterFileCache` /
  `MasterLoader` (`:37`, `:106`) are broker data, used by `R/live.py:51, 226-266` (W3A). Leave them.
- `reconciliation_monitor.py`: the periodic thread (`:99`) is lifecycle; the seams and factory
  (`:400`, `:421`, `:691`) are wiring, imported by `interfaces/.../safety.py:61` (W1E/W4A). Keep the names.
- `session_close.py`: all lifecycle.

## 4. Tasks

- [ ] **T1 — `TradingDayMachine`.** `advance(to: DayState) -> DayEvent`; the transitions' preconditions
  are the ones in 3.2; a failed precondition raises `DayTransitionBlocked`, journals it, and holds
  the state. Each advance is a journal event. Time comes from the `Clock` passed in.
  Files: new `R/day.py`.
  Tests: no test is named in the sources for the transition table itself; proven by T3 and T4's
  named tests plus one test per transition in `trading/tests/runtime/` (names for the lead to set).
  [plan W3C T1; corr "Journal events"; verify domain-support C9]
- [ ] **T2 — Monitors become tasks owned by the machine.** The start and stop sites in 3.2 go through
  the machine; the three threads in W3C's files are constructed, started and stopped by it; stop
  order is kept (writer lock last). The five lifecycle test files follow:
  `trading/tests/runtime/test_master_lifecycle.py`, `test_master_refresh_wiring.py`,
  `test_reconciliation_monitor.py`, `test_reconciliation_wiring.py`, `test_session_close.py`.
  Files: `R/session_close.py`, `R/master_lifecycle.py`, `R/reconciliation_monitor.py`, `SU`, `R/session_impl.py`.
  Tests: those five files pass; W3A's `test_startup_reconciliation_runs_before_entry` and
  `test_oms_recovery_runs_on_boot` still pass.
  [plan W3C T2; verify runtime-replay "Day lifecycle", start-site table; manifest shared rows; review C10]
- [ ] **T3 — Restart mid-day.** With an open position and a working order: positions, orders and
  kill-switch state are rebuilt from the journal and reconciled with the broker before order entry
  reopens. If reconcile fails, the machine holds `PRE_OPEN`; exits and cancels stay allowed.
  Files: `R/day.py`, `SU`, `R/session_impl.py`.
  Test: `test_restart_mid_day_rebuilds_state` (uses W0's "restart mid-day" golden day).
  [plan W3C T3; Review Focus 1; R13]
- [ ] **T4 — Exits are legal in every state.** Cancels and risk-reducing orders pass in each of the
  five `DayState`s; only risk-increasing entries need `OPEN`.
  Files: `R/day.py`, `R/session_impl.py` (where the day state meets the order gate: Q1).
  Test: `test_cancel_and_reduce_legal_in_every_day_state`.
  [R13; R8 wave 3c; review D6, must-fix 13]

## 5. Shims and hand-off notes

- No module moves, so no shim is required by default. If T2 renames a seam or factory in
  `reconciliation_monitor.py`, leave the old name in the same module (`interfaces/.../safety.py:61`
  imports it) and list it.
- `SessionState` (`session_impl.py:53`) is the nearest existing type to `DayState`. If the machine
  replaces it, keep `SessionState` as an alias while any importer is outside W3C's files; list it.
- `Session.order_gate` keeps its name (corrections, "Numbering and names fixed").
- `R/reconciliation_monitor.py:11` mentions `feed_monitor` in a docstring only; fix the path if W3B moved it.

**Tests of other owners expected to break (report file and reason; integrator fixes at merge):**
- `runtime/tests/**` (W3A's) where they import `startup` or `session_impl`.
- verify/tests.md, wave 3c group: 5 `runtime/` tests listed against W3C are the five in T2, which
  W3C now owns. Outside ownership, by verify's import lists: `trading/tests/interface/`
  `test_safety_wiring.py`, `test_serve_strategy_wiring.py`, `test_cli_serve.py`,
  `test_live_bind_policy.py` (all import `startup`); `trading/tests/execution/` files that boot
  `tradex_runtime` (11 by verify's count); `trading/tests/integration/` (3, INT).
- `trading/tests/runtime/conftest.py` has an autouse fixture that patches `startup` (`:155`): a
  change to how `boot()` starts strategies shows up suite-wide. W3C owns the file in 3c; do not
  change its meaning silently.

**Also report:** any journal event requested from INT; any golden hash that moved, with its reason;
confirmation that no cancel or reduce path reads `DayState`.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review D6 / must-fix 13: the day machine is a new way to block exits; restart + failed reconcile sits in `PRE_OPEN` | T4, T3 (R13) |
| Review A §7: `day state` and `job status` queries | W3D (R10); W3C exposes the state (section 3) |
| Review A §4: "a stage that cannot proceed emits a rejection event" — no test | T1 covers the day machine's part (`DayTransitionBlocked` journalled); the pipeline part is OPEN in W3A's brief |
| Review A §2: "limits loaded once per trading day, a change is an event" — no task | **OPEN** — no source assigns it; a day-open hook would be the natural place but nothing says so |
| Review B runtime-replay "Clocks": clock callables in the W3C files — no task | **OPEN** — list carried in 3.3; no source adds a task. T1 only requires that the machine's own decisions use `Clock` |
| Review B domain-support E4: `events.py` is W1A/W2A only; W3C adds `DayEvent` | Resolved: W2A T11 declares; later ones via INT |
| Review C1: W3C labelled "wave 3b" in plan §5 | Resolved: 3c (plan §4, manifest) |
| Review C10: plan lists 3 files; manifest adds `startup.py`, `session_impl.py` | Resolved: manifest wins (section 2) |
| Review C6: 3c gate and `test_replay_does_not_block_live_orders` | W3D's test; INT at the 3c merge |
| Review D3 (feed gate can vanish) | Wave 3a (W3B); W3C must not unbind readiness when it takes over start/stop — covered by `test_live_and_paper_boot_bind_readiness_with_require_feed` still passing |
| Review D4 (guards, startup reconcile, OMS recovery) | W3A T13; W3C keeps both tests green (T2) |
| verify runtime-replay "Day lifecycle that sits in W3A files": W3C needs `startup.py`, `session_impl.py` | Resolved in the manifest; T2, T3 |
| verify "Exceptions": `master_lifecycle.py` cache/loader are broker data used by `R/live.py` | Section 3.4; left in place |
| verify "Exceptions": `reconciliation_monitor.py` factory is wiring; `safety.py:61` imports the seams | Section 3.4; shim note in section 5 |
| verify "Tests": 5 lifecycle tests owned by W3A | Resolved: W3C is last owner; T2 |
| verify "Tests": `trading/tests/runtime/conftest.py` move changes fixture scope | Dropped: nothing moves (D9) |
| verify "Not checked": `SU:1788-2133` (cold start, reconcile, OMS recovery) located by `def` line, not read | T1 starts by reading them |
| verify "Not checked": whether `LiveFillBridge` subscribes in its constructor | W3A T1; affects only whether it can be a machine task (it is not, 3.1) |
| verify data-gateway cross-ownership: `R/reconciliation_monitor.py:11` references `feed_monitor` (docstring) | Section 5 note |
| verify exec-strategy-analytics: W1A T5–T7 code (`risk_baseline_store`, `recovery`, `reconciliation`) is called from `reconciliation_monitor.py` and `SU:2007-2126` | T3 consumes it; signatures are W1A's |
| verify domain-support C9: `KillState` must match what W1A's events rebuild; nearest types `SessionState`, `KillSwitch` | T3; alias note in section 5 |
| verify domain-support M16: weekday-rule copies | Not W3C: W3B T9 |
| verify tests.md: wave-3c source owner with no test owner (W3C: 5 runtime tests) | Resolved by the manifest order |

## 7. Out of scope / moved elsewhere

- Day-state and job-status queries, replay stop command, replay guard removal,
  `test_replay_does_not_block_live_orders` → W3D.
- Declaring `DayAdvanced` / `DayTransitionBlocked` → W2A T11; later events → INT.
- `build_pipeline`, `Guards`, startup reconciliation and OMS recovery ordering tests → W3A (3b).
- Feed monitor, watchdog, bar aggregator, tape recorder internals → W3B.
- Kill-switch trip/reset and live arm commands → W1A T8, W1E T10. The UI halt control → W4E.
- `MasterFileCache` / `MasterLoader` behaviour → not changed by anyone in this plan.
- W3E, W3F, W3G → wave 6 (D8); they are no longer in 3c.

## 8. Gate to hand off

1. Worktree from the 3b tag with its own environment; the import-location assert passes (plan §2).
2. `check_ownership.py W3C <3b-tag>`; `lint-imports` (0 violations, 0 `ignore_imports`); ruff and mypy ratchets.
3. `pytest trading/tests/runtime tests/golden -q -m "not live"`; also run `runtime/tests` and report (not owned).
4. Named tests pass: `test_restart_mid_day_rebuilds_state`, `test_cancel_and_reduce_legal_in_every_day_state`.
   Still green: `test_startup_reconciliation_runs_before_entry`, `test_oms_recovery_runs_on_boot`,
   `test_stale_feed_blocks_entries`, `test_live_and_paper_boot_bind_readiness_with_require_feed`.
5. Wave gate (integrator, after W3D merges): taped paper day replays to the same journal hash.
6. Hand-off lists: aliases left, broken tests of other owners, events requested, hashes moved.
   Fresh reviewer reads the diff against section 3.

## 9. Open questions

- **Q1. Where "entries need `OPEN`" is enforced, and who classifies an order as risk-reducing.**
  The plan keeps one order gate, in the engine (`ExecutionEngine.orders_allowed()`, W1A T4), and
  `ExecutionEngine.submit` is the only path to a venue. `execution/engine.py` is W1A → W5B; W3C
  cannot edit it. The session-side gate (`session_impl.py:523-531`) is W3C's in 3c, but W3A T15
  turns it into a call to `orders_allowed()`. Telling an entry from a reduction needs the position,
  which the engine and risk manager hold. No source says how the day state reaches the gate. This
  decides whether T4 can be built inside W3C's files at all.
- **Q2. `DayTransitionBlocked` is two things.** Plan T1: an exception raised by `advance`.
  Corrections ("Journal events"): a journal event declared by W2A. `advance` returns `DayEvent`,
  while the declared event is `DayAdvanced`. Either `DayEvent` is the union of the two events and
  the exception needs another name, or the event does. `tests/test_unique_toplevel_names.py`
  (INT) will reject one name used for two classes.
- **Q3. Feed monitor ownership at run time.** `FeedStaleMonitor` and `OrderStreamWatchdog` are
  W3B's classes, started today from `session_impl.py:231-234` beside the reconciliation monitor.
  Plan T2 says "monitors become tasks owned by the machine" without saying whether that includes
  the feed monitor, or whether `FeedService` starts its own after 3a.
- **Q4. Machine vs `boot()` order after 3b.** The preconditions in 3.2 run inside `boot()` today,
  before a session exists; W3A's 3b tests pin "reconcile before entry" and "OMS recovery on boot"
  there. No source says whether the machine calls these steps (so they move out of `boot()`), or
  `boot()` runs them and the machine only records the result. The first changes what W3A's tests
  observe.
