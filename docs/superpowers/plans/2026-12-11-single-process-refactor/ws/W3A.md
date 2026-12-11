# W3A — `build_pipeline` and drivers (consolidated brief)

Sources merged: master plan §5 W3A + §0.3/§0.4 rows, `corrections.md` Part 1 + Part 2 (Part 2 wins),
`review.md` §A/§B/§C/§D, `verify/runtime-replay.md` (primary), `verify/tests.md` (conftest scope),
`file-manifest.csv`. Nothing here overrides Part 2.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **3b**, alone. Sequence per corrections "Wave 3 is a sequence": **3a W3B → 3b W3A → 3c W3C+W3D**. |
| Merge order | Single workstream in 3b; merges on top of the 3a tag. `startup.py` passes W1A → W3B → W3A → W3C. |
| Gate to leave 3b (master §4) | Backtest equals replay on stored bars; one construction site for the engines. |
| Gate tests added by R8 (3b) | `test_live_pipeline_has_every_guard`; `test_startup_reconciliation_runs_before_entry`; `test_oms_recovery_runs_on_boot`; four batch aggregators agree on one tape (no exact test name given in R8 — see T13). |
| Live trading (R6/D7) | **No live strategy orders in 3a–3b; no live orders through the Node desk 3a–4c (paper only).** Live resumes at the 3c tag after the 3c gate. This gate is what makes the 3b wiring rewrite safe to land without live exposure. |

### Consumed INT deliverables at the start of 3b (not W3A tasks — R7)

`build_pipeline` lives in `application/src/tradex_application/pipeline.py` (R7; overrides master §5's
`runtime/.../pipeline.py`). **Two INT contract edits land before W3A begins, both checked by
`lint-imports`:**

1. `application` may import `tradex_strategy` and `tradex_analytics`. It still may **not** import
   `market_data`, `brokers`, `config`, `runtime`, `interfaces` — those arrive as ports/plain values.
2. `replay` may import `tradex_application` (backtest/replay drivers call the pipeline).

Fallback if either edit creates a cycle: new leaf package `tradex_pipeline` with the same rules (R7).
If `lint-imports` is not green on those two edits, stop and report — do not work around it (master §2
stop conditions). Also consumed from INT between waves: any new journal event not pre-declared by
W2A T11 is requested from INT (R "Journal events"); the T5 guard file is integrator-added (master T5).

## Files (from `file-manifest.csv`: 187 rows — 181 modify · 5 delete · 1 move)

Grouped by directory, counts by final action:

| Directory | Modify | Delete | Move | Notes |
|---|---|---|---|---|
| `application/` (pyproject) | 1 | – | – | co-owner order W3A → W4B |
| `application/src/tradex_application/` | 3 | – | – | `__init__.py`, `orders.py`, `py.typed`; **create `pipeline.py` here (new file, no manifest row)** |
| `application/tests/` | 2 | – | – | |
| `execution/src/tradex_execution/` | 2 | – | – | `fill_sources.py` (co-owners **W1A → W3A → W3G → W5B**, waves 1/3b/6/5 — W3A is second), `research_run_store.py` (W3A only). Target of the `paper_book_fill_source.py` move. |
| `replay/` (pyproject) | 1 | – | – | co-owners W3A → W3F |
| `replay/src/tradex_replay/` | 7 | 1 | – | delete `monte_carlo.py` (dead: only ref its own test; unseeded `random` at `:28`). **Create `drivers.py` here (new file)** for `run_backtest`/`ReplayRun`. |
| `replay/tests/` | 12 | 1 | – | delete `test_monte_carlo.py` with its subject |
| `runtime/` (pyproject) | 1 | – | – | co-owners W3A → W5B |
| `runtime/src/tradex_runtime/` | 13 | 3 | 1 | delete `clocks.py` (5-line re-export), `context.py` (mode predicates, root-only per verify), `environments.py` (dead third wiring, 0 production callers). Move `paper_book_fill_source.py` → `execution/src/tradex_execution/paper_book_fill_source.py` (it is a `FillSource`; W3G edits it in wave 6). |
| `runtime/tests/` | 10 | – | – | includes the feed tests W3B cannot edit (review §B) |
| `trading/tests/application/` | 2 | – | – | |
| `trading/tests/parity/` (+`goldens/`) | 27 | – | – | 26 + 1 golden file |
| `trading/tests/replay/` | 18 | – | – | |
| `trading/tests/runtime/` | 74 | – | – | co-owners in order **W3B → W3A → W3C** (W3A is second; includes `conftest.py`, see T14) |
| `trading/tests/sdk/` | 8 | – | – | every file imports `tradex_runtime` (verify/tests.md) |
| **Total** | **181** | **5** | **1** | |

Co-owned wiring files (W3A's turn in order):

- `runtime/src/tradex_runtime/startup.py` — **W1A → W3B → W3A → W3C** (waves 1, 3a, 3b, 3c). W3A rewires
  `boot()` to build adapters and call `build_pipeline`; W3B's 3a feed block lands first.
- `runtime/src/tradex_runtime/session_impl.py` — **W3A → W3C** (waves 3b, 3c). W3A switches the
  duck-typed `market_feed`/`feed_supervisor`/`feed_monitor`/`feed_recovery` attributes to the W3B
  `FeedService`/`FeedReadiness` surface; W3C then takes the lifecycle start/stop sites.

Not W3A's (verify corrections to the old list): `runtime/feed_integrity.py` is **W3B's** (R dead-rules fix);
the process-wide replay guard is **W3D's** (3c), not W3A T4 (see T4). Tests stay under `trading/tests/`
(D9: W5C dropped) — no test files move in this wave.

## Consumes / Produces

### Consumes

From earlier waves: W2A ports/types (`EventSource`, `Clock`, `JournalPort`, `PlanSpec` W2A T6,
`DayState`/`DayAdvanced`/`DayTransitionBlocked` declared by W2A T11, `fill_model` field W2A T9 —
declared by the `events.py` owner at the time, **not** by W3A); W1A journal/`ExecutionEngine` safety
(journal in every mode, `orders_allowed()`); W2B indicators; W2C strategies/`StrategyBinding`
mechanics + definitions; W2D `RiskLimits` (`load_risk_limits`, fail-closed — corrections C5: no defaults);
W3B `FeedService`, `HistoryService.history(...) -> HistoricalSeries`, `FeedReadiness`
(`market_data/feed/readiness.py`, renamed order gate — `Session.order_gate` keeps its name).

**Exact `build_pipeline` inputs.** Corrections C-table + R7 + verify/runtime-replay "Double wiring
table" items 1–10. W3A T1 starts by turning that table into the signature (corrections); param names
below are the ones the sources name. Anything in the table that differs between `startup.py` and
`backtest.py` must appear here — no common-denominator omissions (review §D4):

| Input | Why (table row / evidence) |
|---|---|
| `source: EventSource` | Market events in: `_compose_live_feed`/`wire_bar_aggregation`/cold start (push, SU:1486/1583/1740) vs `for event in data; bus.publish` (pull, BT:1613/1630) |
| order-update event source (+ broker for cancel/reconcile) | Second event source: `LiveFillBridge` (SU:1445) vs `Fill` items in data → `OrderFilled` (BT:1655) |
| `clock: Clock` | One clock object: `SystemClock()` ×5 + `paper_clock` callable (SU:278/441/1122/1207/1457/1471) vs `FakeClock` + `set()` per event (BT:596/1622/1646, `risk.set_clock` :1257) |
| `fill_source: FillSource` | `_compose_fill_source` four-way switch + `bind_cache` (SU:264-291/1277) vs `SimulatedFillSource(slippage, max_fill_fraction, volume_provider)` (BT:804-812); slippage value source differs (config SU:644-648 vs ctor BT:515) |
| `journal: JournalPort` | `SQLiteEventStore` → engine + recovery (SU:343/1251/1311) vs none in backtest — journal now always on (W1A); may move golden hashes (listed reason required) |
| `limits: RiskLimits` | **Mandatory** (corrections C6): always-built `RiskManager` from `cfg.risk.effective_limits()` (SU:1189-1230) vs injected-or-`None` (BT:517/600, `:831` `allow_negative_cash = risk is None`). Golden hashes change once, reason recorded (C6). |
| `strategies=` / `plan: PlanSpec` | Master §0.4 T11: `build_pipeline(..., plan: PlanSpec)`; stages run inside the pipeline in order, scan produces the `StrategyBinding`s, `strategies=` derived from `plan`. Registration: `StrategyRegistry`/`StrategyRuntime` pause/resume/stop + spec validation (SU:890-1046) vs single `register()` (BT:1243) |
| opening cash and its live source | `cash=initial_capital` (BT:830) vs broker cash read + `restore_cash(..., re_anchor=True)` (SU:1340-1350); sizer equity source: broker cash paper/live (SU:861-870) vs `initial_capital` (BT:656-662) — A2 |
| fee calculator | `FeeCalculator()` if `fees_enabled` (SU:649-651→:1249) vs ctor arg (BT:514→:819); one fee function (`execution/fees.py`) |
| metrics sink | `MetricsRegistry()` threaded into bus/engine/risk/MTM/feed (SU:628) vs none in backtest |
| bus threading mode | Bus or its threading policy: `ReactiveBus(metrics)` thread-safe-wrapped paper/live, injectable (SU:636-639/432) vs plain `ReactiveBus()` (BT:777) |
| feed-readiness port (inside `Guards`, below) | `FeedSupervisor()` → engine `feed_supervisor`/`require_feed` (SU:1175/1250) vs none; now W3B's `FeedReadiness` |
| corporate actions | Store `:516`, applied `:1263-1270/:1827` (BT) vs none in live/paper (SU) |
| execution knobs | `fill_reference` (config SU:879-889 vs hard-coded `"next_open"` BT:1230-1242), `pending_max_age_bars` (live only), `fill_delay_bars` (backtest only), kill-switch default (SU:1288 vs none), `live_orders_enabled` (SU:1220/1556 vs none) |
| `Guards` value (R7) | **Live-only parts are explicit inputs, none may be `None`:** idempotency guard (SU:335-356 vs none), durable fill dedup `DurableFillDedup` (SU:1243 vs none), risk baseline store (SU:362→:1229 vs none), feed-readiness port, durable-event requirement (`require_durable_events` SU:1253-1255), fail-closed cash (`fail_closed_cash` SU:1287). Backtest passes in-memory versions; live passes durable ones. |
| `on_handler_error` | One error-policy parameter (R7): `"abort"` (backtest, replay — BT:1205-1211/1614) or `"count_and_continue"` (paper, live — SU:1294-1302 log+counter), set by the composition root. |
| risk providers, scanner, MTM, indicators, caches | Table rows that must collapse to one wiring in T1: risk providers positions/orders/price/broker-cash (SU:1260-1287) vs positions/cash-only (BT:1250-1258); `ScannerEngine` + bus subscription + by-mode data source (SU:1124/1132/1087-1101) vs none; two mark-to-market impls (SU:1272 service vs BT:1913 own `_mark_to_market` via `select_mark`) → one service; `TradingCache` ownership (engine-internal vs BT:778) + extra `PositionAccountant` (BT:779); indicators eager `AnalyticsRuntime()` (BT:1229) vs lazy in strategy engine (SU:879-889) |

Composition root rule: `runtime` stays the composition root that builds adapters (broker, bus, clocks)
and calls `build_pipeline` in `application` (corrections contract row). `application/orders.py:197,254`
already builds/submits brackets — reuse that path; do not write a second bracket path in the pipeline
(review §B). W4B's desk receives `MarketView`, indicator values and `RiskLimits` as arguments (R7);
W3F's `run_sharded` lives in `replay` and is wave 6 (D8).

### Produces

- `build_pipeline(...)` in `application/src/tradex_application/pipeline.py` with the inputs above
  (incl. `Guards`, `on_handler_error`, `plan: PlanSpec` per T11). Constructs the existing
  `ReactiveStrategyEngine`, `ExecutionEngine`, `RiskManager` in one place — no new engine (master §0).
- `Pipeline.step(event) -> list[DomainEvent]`, `Pipeline.run()`, `Pipeline.snapshot() -> bytes`,
  `Pipeline.restore(state: bytes)` (master §5 signatures; unchanged names).
- `tradex_replay.drivers.run_backtest(pipeline) -> BacktestResult`.
- `tradex_replay.drivers.ReplayRun(run_id)` with `play()`, `pause()`, `set_speed(x)`, `seek(ts)`
  (seek = restore snapshot + fold forward). `runtime/replay_controller.py` becomes `ReplayRun`
  (manifest note; final action modify).
- Fill model relocated: stop/target/resting-order model (`backtest.py:853-1169`, `:1590+`) now inside
  `SimulatedFillSource` (`execution/fill_sources.py`) — T12. Every fill carries `fill_model`
  (field declared by W2A T9; set by the fill source).
- One construction site: `ReactiveStrategyEngine(` constructed only in `pipeline.py`
  (guard names `application/.../pipeline.py`, R7; guard file integrator-added).
- Experiment store keyed by `spec_hash` + lake snapshot id + fill model (T8 extended, §0.4).

Stage chain / `PlanSpec` stay in core waves even though W3E/F/G move to wave 6 (D8).

## Tasks

Numbering: master §5 T1–T5, extended by §0.3/§0.4 rows and corrections Part 2. Each task: exact
named test, or explicit fallback.

- [ ] **T1 — `build_pipeline` signature from the double-wiring table.** Turn verify/runtime-replay
  "Double wiring table" + items 1–10 into the `application` signature above; `runtime/startup.py`
  (and `session_impl.py`) rewired to build adapters and call it; second wiring in `backtest.py`
  deleted as part of T2. No `mode ==` below the composition root — mode reaches the pipeline only as
  root-set values (`Guards`, `on_handler_error`, knobs). Test: `test_backtest_and_paper_use_same_pipeline_object_graph`.
- [ ] **T2 — Backtest as a driver on the pipeline** (extends R09/T21; includes deleting the second
  wiring `backtest.py:777-832/:1224-1258`). No named test in master for T2 itself beyond T3's —
  gate: `test_replay_equals_backtest_on_stored_bars` (T3) + golden hashes equal W0's except the
  C6/journal-once reasons recorded in the commit.
- [ ] **T3 — Replay as a driver in its own run scope** (T24/T30; `ReplayRun`, seek = restore+fold).
  Tests: `test_replay_equals_backtest_on_stored_bars`. **`test_replay_does_not_block_live_orders`
  is NOT a 3b test** — moved to the 3c gate (R8/R9); W3D removes the guard in 3c.
- [ ] **T4 — Delete `FakeClock` and the second wiring's clock hacks; delete dead modules.**
  `FakeClock` (BT:387; users BT:596, `synthetic_ticks.py:39,96`) removed — W2A T3 left it for W3A;
  wall-clock reads at BT:401/1180/1578 go with the `Clock` port (A2–A4, T10). Delete
  `runtime/{environments,clocks,context}.py`, `replay/monte_carlo.py` + its test (fresh grep first,
  corrections "Dead code confirmed"). **The process-wide replay guard is not deleted here** —
  it moves to W3D (corrections; `interfaces/replay_guard.py` is not W3A's file). No named test —
  gate: owned suites green + `test_replay_equals_backtest_on_stored_bars`.
- [ ] **T5 — Single-construction guard.** `ReactiveStrategyEngine(` only in
  `application/src/tradex_application/pipeline.py` (R7 path). Guard file is integrator-added
  (master "(integrator adds)"); W3A's deliverable is the single site. No named test in W3A's files —
  gate: integrator guard + `test_backtest_and_paper_use_same_pipeline_object_graph`.
- [ ] **T6 — Selection → `StrategyBinding`, entry-only draining** (§0.3, T10; R03/R04/R08 re-run on
  the pipeline). Tests: the three strategy tests named in §0.3 (re-asserted on `build_pipeline`)
  + `test_binding_drains_entries_only`.
- [ ] **T7 — Fee conservation, timestamped equity, net metrics** (§0.3, T14/T15). **Blocked on T13**
  evidence — do not fabricate fee schedules. Proof when unblocked: fold of fills equals reported fees.
  Until then: no named test can pass — gate: task stays blocked; 3b gate does not count it
  (report BLOCKED per §0.3 rules if attempted).
- [ ] **T8 — Backtest driver writes the immutable experiment store** (§0.3 T20, extended §0.4: keyed
  by `spec_hash` + lake snapshot id + fill model). Tests: `test_run_result_is_immutable`,
  `test_same_spec_same_data_reuses_result`.
- [ ] **T9 — Walk-forward as repeated driver runs** (§0.3, T23; `walk_forward.py` takes `run_fn`,
  never builds an engine — verify). Test: `test_walk_forward_windows_do_not_overlap`.
- [ ] **T10 — Backtest/paper agreement** (§0.3, A2–A4): one sizer equity source, no negative cash
  by default (C6 mandatory limits), fill time from `Clock` (incl. `live_fill_bridge.py:368`
  wall-clock fallback). Test: `test_backtest_and_paper_same_journal_on_golden_day`.
  **OPEN sub-item:** whether paper simulates protective exits is unchecked (verify "Not checked";
  startup has none — venue bracket). If paper's fill source does not get the T12 model, this test
  cannot pass on the gap-through-stop day. Needed resolution before T10 is marked done: confirm
  paper fill source receives the relocated protective model via `SimulatedFillSource`, or record
  the golden-day exclusion with reason. Do not edit the test to pass.
- [ ] **T11 — Stage chain in the pipeline** (§0.4 Q1/Q2/Q4): `build_pipeline(..., plan: PlanSpec)`,
  stages inside the pipeline in order (universe → screen → scan → strategy → risk → execution);
  scan produces `StrategyBinding`s (T10's mechanism); `strategies=` derived from `plan`.
  Test: `test_stage_order_is_universe_screen_scan_strategy_risk`; golden hash includes screen/scan events.
- [ ] **T12 — Fill model into `SimulatedFillSource`** (corrections contract row; co-owns
  `execution/fill_sources.py`, order W1A → W3A → W3G → W5B). Move stop/target/resting-order model
  (`backtest.py:853-1169`, `:1590-1610`, `:1479` exit tag) into `SimulatedFillSource`, behaviour
  unchanged. No new named test — gate: golden hashes equal (T2/T3 tests) with no hash change.
- [ ] **T13 — 3b gate tests (R8).** `test_live_pipeline_has_every_guard` (enumerates `Guards` —
  none `None`, durable in live / in-memory in backtest); `test_startup_reconciliation_runs_before_entry`
  (SU:1667/2007 ordering preserved through the rewire); `test_oms_recovery_runs_on_boot`
  (SU:1311/2097); four batch aggregators agree on one tape — **no named test given in R8 for the
  last one; gate: aggregator parity run over the four batch implementations named in
  verify/data-gateway (domain `market.py:235`, `ohlcv.py:11`, `market_provider.py:113`,
  duckdb `resample.py:101`) — INT/integrator to name the test file at merge.**
- [ ] **T14 — Tests/conftest follow the W3B move, without moving files.** `trading/tests/runtime/conftest.py`
  imports `bar_aggregator`/`feed_recovery` (:25-26) and patches `startup` (:155); update imports to
  the W3B `market_data.feed` paths (W3B leaves shims in 3a — see Shims). Do **not** move the conftest
  into `runtime/tests/` (D9 drops W5C; moving it would widen its autouse fixture to the 10 files
  already in `runtime/tests/` — verify/runtime-replay + verify/tests.md). The 36 W3A-owned test files
  importing the six feed files and the 10 `runtime/tests/test_feed_*.py` files are W3A's to update in
  3b. No named test — gate: owned suites collect and pass; list any non-owned broken test in handoff.
- [ ] **T15 — Journal call-site closure (session side).** Engines without a journal at
  `replay/backtest.py:814` and the session boot path are closed by W3A (corrections journal row;
  routes side is W1E, INT closes the rest). No named test in W3A's block — gate: T1/T2 tests +
  `test_paper_boot_has_event_store` (W1A's, consumed).

## Shims

Shim rule (R2–R4, all waves): a workstream that moves/renames a module leaves a re-export at the old
path when any importer is outside its ownership, lists each shim in handoff; the importer's owner
removes the use in its own wave; INT deletes the shim when the last use is gone, at latest at 4c.

**Shims W3A must leave:**

- `BacktestEngine` — the second wiring is deleted, but `BacktestEngine(` is constructed at
  `routes/chart.py:269` (W1E/W4A) and `agent/tools.py:130` (W1E/W4D), plus test dirs W3A cannot edit
  (`trading/tests/contracts/` ×2 W1D, `execution/` ×1, `integration/` ×1 INT, `interface/` ×1,
  `strategy/` ×1 W2C; 34 in-scope test files construct it — verify/runtime-replay). Leave a
  `BacktestEngine` shim delegating to the driver/pipeline until those owners switch (W1E in wave 1
  for its routes/agents where possible, W4A/W4D in 4a); INT deletes it at latest 4c. Note
  `routes/chart.py:259` is the `RiskManager()` call, `:269` the engine (review §E correction).
- `runtime/paper_book_fill_source.py` re-export → `execution/.../paper_book_fill_source.py` for
  importers outside W3A (its move target is execution; W3G co-owns from wave 6).

**Shims W3A consumes and removes its own uses of:** W3B's 3a re-export shims for the six feed files
(`bar_aggregator`, incl. the journal-allowlist string alias `tradex_runtime.bar_aggregator`/
`BarFrame` at `sqlite_event_store.py:422-424` — corrections C2, alias stays until INT deletes it),
`feed_monitor`, `feed_recovery`, `market_feed`, `feed_supervisor`→`readiness`, `tape_recorder`.
W3A removes its uses in `startup.py`, `session_impl.py`, `replay_controller.py:602`, `backtest.py:43`;
shim deletion itself is INT's at last use. `interfaces/_helpers.py:59-77`,
`fastapi_app.py:362,376`, `routes/stream.py:115,904,1102` are other owners' uses (W1E/W4A, INT,
W3D-3c) — listed in handoff, not edited by W3A.

## Review disposition

| Review item (section) | Disposition |
|---|---|
| §A design §2: "limits loaded once per trading day, a change is an event" — no task | **OPEN** — no correction assigns it. Needed: INT/owner decide whether the daily-load event is W2D or W3C work; `Guards` risk-baseline store (R7) carries the store, not the event. |
| §A §4: "one thread advances a pipeline", stage-rejection event — no test; no `mode ==` guard though `routes/orders.py:131` reads `mode == "replay"` | **OPEN** (partially) — R7 fixes error policy + root-set values; no named test/guard for stage rejection or `mode ==` below root is assigned. Needed: INT guard decision (wave-2a guards cover fee/wall-clock only). The `orders.py:131` read itself is W3D's file in 3c. |
| §B runtime-replay: double-wiring table items 7/10 not named in C-table (`fill_reference` hard-coded, `pending_max_age_bars`, `fill_delay_bars`, error policy opposite, scanner, lifecycle/validation, two MTM) | **Fixed R7 + corrections C-table** (Guards, `on_handler_error`, full input list above; T1). |
| §B runtime-replay: contract conflicts 1–3 (`build_pipeline` in `application` breaks `pyproject.toml:409-417` / `:277-282`) | **Fixed R7** — two INT edits at start of 3b + `tradex_pipeline` fallback; W3F `run_sharded` stays in `replay` (wave 6, D8). |
| §B runtime-replay: paper protective exits unchecked; T10 cannot pass gap-through-stop day | **OPEN** — see T10. Needed resolution recorded there. |
| §B runtime-replay: exceptions (`context.py` delete, `data_only.py`, `feed_integrity.py` → W3B, `replay_controller.py` → `ReplayRun`) | **Fixed** manifest/corrections (deletes in T4; `feed_integrity.py` W3B's; replay_controller note). `data_only.py` manifest action is modify (W3A/W5B) — **Deferred** to 4c shell deletion; verify's "delete with the shell" is not a 3b action. |
| §B runtime-replay: mode passed down as flags (`startup.py:1220,1556`) | **Fixed R7** insofar as flags become named root-set inputs (`Guards` fields, `live_orders_enabled` knob, `on_handler_error`); guard test **OPEN** as above. |
| §B runtime-replay: clocks (`live_fill_bridge.py:368`, `backtest.py:401,1180,1578`) | **Fixed** brief T4/T10 (Clock port; §0.2 A2–A4). W3C-file clocks are W3C T5. |
| §B runtime-replay: `BacktestEngine(` callers W3A cannot edit; no shim rule | **Fixed R shim rule** — see Shims. |
| §B runtime-replay: conftest move widens autouse to 10 `runtime/tests/` files; `runtime/tests/test_feed_*.py` are W3A's (3b) | **Fixed D9 + brief T14** — conftest does not move; W3A updates its 3b imports. |
| §B runtime-replay: `application/orders.py:197,254` already builds/submits brackets | **OPEN for W4B** — noted in Consumes (reuse, no second path); no W3A task uses it beyond T1's wiring. |
| §B interfaces E2 / tests.md: wave-3a 35 collisions, conftest imports feed files | **Fixed** by wave sequence (3a→3b, corrections) + T14 handoff listing; non-owned tests fixed by integrator at merge (corrections "What no overlap means"). |
| §C1 wave labels disagree (W3A "3a" in §5 vs 3b elsewhere) | **Fixed** — corrections sequence + manifest `WAVE`: W3A = 3b. |
| §C3/C4: T12 owner, `build_pipeline` two homes | **Fixed R2–R4 + R7** (fill_sources co-owned W1A→W3A→W3G→W5B; application home). |
| §C6/§D4: 3b gate rewards common denominator; live guards can drop; `test_replay_does_not_block_live_orders` sits in 3b while guard goes in 3c | **Fixed R7/R8/R9** — `Guards` none-`None`, `test_live_pipeline_has_every_guard` etc. (T13); replay-guard test moved to 3c (W3D). |
| §D9: removing `NullStreamBackend` makes `runtime/live.py:603` raise for HTTP-only Upstox until W3A owns the file in 3b | **Fixed Cx** (`StreamBackendMissing` row) — W3A owns `live.py` in 3b; live ban 3a–3b (R6) covers the gap. |
| §F: W3E/F/G + modelled fills are new product | **Dropped from 3b — D8** (wave 6); stage chain/`PlanSpec` stay (T11). |

## Handoff checklist (master §2)

- [ ] Worktree isolation: `git worktree add ../wt-W3A -b refactor/W3A <3a-tag>`, `uv sync --frozen`,
      assert imports resolve inside the worktree (`tradex_domain.__file__` under cwd) before any test run.
- [ ] Red/green per task T1–T15: failing test first, see it fail, implement, see it pass, commit.
- [ ] Before hand-off, all pass in the worktree: `check_ownership.py W3A <base>`; `.venv/bin/lint-imports`
      (both R7 edits green, `ignore_imports` empty); `ruff_ratchet.py` + `mypy_ratchet.py` (no rise);
      `pytest` over owned paths (`application/tests`, `replay/tests`, `runtime/tests`,
      `trading/tests/{application,parity,replay,runtime,sdk}`) + `tests/golden -q -m "not live"`.
- [ ] Fresh reviewer reads the diff against this brief's Consumes/Produces block.
- [ ] Handoff lists: every shim left (BacktestEngine, paper_book re-export) and every non-owned test
      broken + reason (integrator fixes at merge); golden-hash changes with written reason
      (C6 mandatory limits, journal-on) and updated fixtures in the same commit; T7 BLOCKED-on-T13
      status; T10 paper-protective OPEN resolution or explicit deferral to integrator.
- [ ] Stop conditions honoured: golden hash change without listed reason, import-contract failure,
      or a needed file owned by another workstream in 3b → report to integrator, do not work around.
