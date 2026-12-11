# W1A — Execution safety (wave 1)

Consolidated from: master plan §0.2, §0.3, §2, §4, §5 W1A; `corrections.md` Part 1 and Part 2 (Part 2 wins); `verify/exec-strategy-analytics.md`, `verify/domain-support.md`, `verify/tests.md`; `review.md` A–D; `file-manifest.csv`. Specs 0008/0009 give the acceptance of T16/T17/T18.

**Status in the tree (checked 2026-12-11).** Commit `7ec24bf5` ("journal-always, persisted kill switch with trip/reset/arm, single orders gate (W1A, wave 1)") already landed this workstream. Line numbers quoted from the sources below predate that commit and have shifted (for example `engine.shutdown` was cited at `engine.py:577`; it is at `engine.py:772` now). This brief stays the statement of what W1A owes; section 9 lists what the commit leaves to confirm.

## 1. Goal, wave, order

**Goal.** Every mode boots with a journal. The kill switch and the live-orders arming are journal events, rebuilt on boot, changed only by explicit trip / reset / arm / disarm commands. The engine is the one place that answers "are orders allowed". Admission reserves before it dispatches, and recovery replays what was in flight (0008 T16 rest, T17, T18).

- **Wave:** 1, parallel with W1B, W1C, W1D, W1E.
- **Depends on:** W0 (golden days). Nothing in wave 1.
- **Merge order:** W1D, **W1A**, W1B, W1E, W1C. W1A merges before W1E because W1E T10/T11 call `orders_allowed()` and the commands (R5; review C5).
- **Feeds:** W1E (routes), W2A (`KillState` must match these events; W2A owns `events.py` next), W2D (`risk.py`, `env.py` next), W3B → W3A → W3C (`startup.py` passes in that order), W3A (journal for the backtest engine).
- **Live trading (R6 / D7):** after the wave-1 gate, core live orders at the tagged boundary after the owner's out-of-sandbox run.

## 2. Files

Manifest: 160 rows with W1A as first owner, all `modify`. No move, no delete, no note on any row. No `NEW_DIRS` entry; new files are allowed only inside directories W1A already owns.

| Directory | Rows | Owners in order | Waves |
|---|---:|---|---|
| `trading/tests/execution/` | 111 | W1A, W2D | 1, 2b |
| `execution/src/tradex_execution/` | 21 | W1A, W5B | 1, 5 |
| `execution/tests/` | 20 | W1A, W5B | 1, 5 |
| `execution/pyproject.toml` | 1 | W1A, W5B | 1, 5 |

Shared with a workstream other than W5B (each listed):

| File | Owners in order | Note |
|---|---|---|
| `execution/src/tradex_execution/risk.py` | W1A, W2D | W1A only until 2b; W2D then changes the constructor |
| `execution/src/tradex_execution/fill_sources.py` | W1A, W3A, W3G, W5B | W3A T12 moves the fill model in here in 3b |
| `execution/src/tradex_execution/slippage.py` | W1A, W3G, W5B | |
| `execution/src/tradex_execution/sqlite_event_store.py` | W1A, W3B, W5B | holds the unpickle allowlist; W3B adds the `bar_aggregator` alias (C2) |
| `config/src/tradex_config/env.py` | W1A, W2D | `default_persistence_path` lives here |
| `domain/src/tradex_domain/events.py` | W1A, W2A | W1A declares its own events this wave; W2A declares all later ones |
| `runtime/src/tradex_runtime/startup.py` | W1A, W3B, W3A, W3C | W1A's hunks: journal on, switch seeded from the journal |

Not W1A's although under `execution/`: `execution/src/tradex_execution/research_run_store.py` is W3A only (3b). Its test `execution/tests/test_research_run_store.py` is still a W1A/W5B row (section 9).

## 3. Consumes / Produces

**Consumes.** W0 golden days (`tests/golden`, read-only). Existing `EventStore` protocol (`domain/protocols.py:388`), `SDKError` (`domain/errors.py:11`), the existing allowlist guard `execution/tests/test_event_allowlist_closure.py`, `default_runtime_dir()` in `domain/paths.py` (W2A's file, read only).

**Produces (after all corrections).**

- Events in `tradex_domain.events`: `KillSwitchTripped(reason, at)`, `KillSwitchReset(at)`, `LiveOrdersArmed(at)`, `LiveOrdersDisarmed(at)`. Each is in the unpickle allowlist in the same commit. `at` is passed in, never defaulted (R11).
- `OrderGate(allowed: bool, reason: str | None)` and `ExecutionEngine.orders_allowed() -> OrderGate`.
- `ExecutionEngine.trip(reason)`, `.reset()`, `.arm_live()`, `.disarm_live()`. Each writes its event. Reset and arm are two steps. Shutdown stops order entry and writes no trip (R5).
- `default_persistence_path(mode: str, broker: str) -> Path`: a path in every mode. The runtime root input is not settled by the sources (section 9, Q1).
- `JournalUnavailable(SDKError)`, defined in `execution/` (not `domain/errors.py`, which is W2A's).
- Durable account baseline; one admission path (reserve, then dispatch, in-flight registry, halt check after ACK); recovery that reads dispatch intents; venue adoption as a durable event. The sources give no signatures for these three beyond the task text and the 0008 cards.

## 4. Tasks

1. **Journal on in every mode.** `default_persistence_path` returns a path for paper and live alike; boot builds the store whenever it is called. Engine and boot side only; the two engines built elsewhere are not W1A's (section 6). Files: `config/.../env.py`, `execution/.../sqlite_event_store.py`, `engine.py`, W1A's hunk of `runtime/.../startup.py`. Test: `test_paper_boot_has_event_store`. [plan W1A T1; corr Part 1 contract row "Journal in every mode"; verify exec contract row `default_persistence_path`]
2. **Kill switch as events, rebuilt on boot.** Declare the four events; add each to the allowlist in the same commit; rebuild `KillSwitch` state from the journal instead of seeding from config. Files: `domain/.../events.py`, `execution/.../kill_switch.py`, `engine.py`, `sqlite_event_store.py`, `startup.py`. Tests: `test_kill_switch_survives_restart`; `execution/tests/test_event_allowlist_closure.py` stays green. [plan W1A T2; verify exec contract row kill-switch; corr R2–R4 "Journal events"]
3. **Append failure on the unknown-outcome path stops entry.** A journal write that fails while an order outcome is unknown stops order entry, and the unknown submission is still recorded for reconciliation. Raise `JournalUnavailable`. Files: `engine.py`, `sqlite_event_store.py`. Tests: `test_append_failure_on_unknown_outcome_stops_entry`, `test_broker_timeout_keeps_record_and_trips`. [plan W1A T3; Review Focus 2; R10]
4. **One live-orders gate, in the engine.** Fold the risk flag (`risk.py:93,777`) and the kill-switch check (`engine.py:690,1991`) into `orders_allowed()`. Other sites become readers and are closed by their owners. Files: `engine.py`, `risk.py`. Test: `test_orders_allowed_is_false_when_disarmed_or_tripped`. [plan W1A T4; corr Part 1 contract row; verify exec Merges "Live orders allowed gates"]
5. **Trip / reset / arm / disarm commands.** The four engine methods, each writing its event. Shutdown does not journal a trip. After a restart a tripped switch stays tripped until an explicit reset; reset does not arm. Files: `engine.py`, `kill_switch.py`. Tests: `test_shutdown_is_not_a_trip`, `test_reset_requires_explicit_command_after_restart`, `test_reset_and_arm_are_two_steps`. [corr R5 "W1A T8"; review D1; verify exec contract row kill-switch]
6. **Durable account baseline; daily-loss guard survives restart.** Files: `execution/.../risk_baseline_store.py`, `risk.py`. Test: `test_daily_loss_guard_survives_restart`. Acceptance: 0008 T16 ("restart cannot reset a tripped baseline"; missing durability fails closed). [plan §0.3 W1A T5; §0.2 "daily-loss guard resets on restart: confirmed"; 0008 T16 rest; 0009 remaining-order table, row 3]
7. **One admission: reserve, then dispatch, in-flight registry, halt check after ACK.** Files: `engine.py`, `risk.py`, `kill_switch.py`, `sqlite_event_store.py`. Test: `test_halt_between_reserve_and_ack_leaves_no_orphan`. Acceptance: 0008 T17. [plan §0.3 W1A T6; 0008 T17]
8. **Recovery reads dispatch intents; venue adoption is a durable event.** Files: `execution/.../recovery.py`, `reconciliation.py`, `engine.py`, `sqlite_event_store.py`, W1A's hunk of `startup.py`. Test: `test_recovery_replays_uncertain_dispatch`. Acceptance: 0008 T18. The card also names `runtime/reconciliation_monitor.py`, which W1A does not own (section 9, Q3). [plan §0.3 W1A T7; 0008 T18]
9. **Property tests: cash conservation and idempotent re-apply.** Files: `trading/tests/execution/` or `execution/tests/`. The sources name no test; the wave-1 gate is the proof. [R10 "design requirements with no task"; review A §8]

Rules that apply to every task (master §0.3): a regression that cannot be made to fail is reported BLOCKED; existing assertions are not edited; a test that pins a defect is named in the report.

## 5. Shims and hand-off notes

**Shims.** None to leave: W1A moves and renames no module. None to remove.

**Tell the next owners.**
- W2A: `KillState` must match what these events rebuild (verify domain C9). `events.py:182` `RiskDecision` keeps its module and name (R1). W2A T12 removes wall-clock defaults; the four new events must already take `at` explicitly.
- W1E: `orders_allowed()` and the four commands are the read and write API for T10 (`routes/safety.py`) and T11 (route gates).
- W3A: `validation_report_store.py` shares the journal DB file, so it follows `default_persistence_path` (verify exec Exceptions). `backtest.py:814` still builds an engine with no journal.
- W2D: `risk.py` and `env.py` pass to W2D in 2b.

**Tests of other owners W1A is expected to break** (`verify/tests.md`; W1A edits none of them and lists each with the reason):
- W1D-owned, 14 files import `startup`, `engine`, `events`, `fill_sources`, `trading_cache`: `trading/tests/sdk/{conftest,test_session_edges,test_session_provider_data,test_session_readiness,test_live_fill_bridge_index,test_session_lifecycle}`, `trading/tests/contracts/{test_ac22_single_path_to_venue,test_cqrs_signal_to_order,test_execution_boundary_contracts,test_replay_isolation_contract,test_session_smoke,test_cache_interface_unification,test_extension_contracts,test_research_contracts}`.
- W1E-owned, 12 files: `trading/tests/interface/{test_cli_serve,test_interface_modules,test_live_bind_policy,test_account_route_projection,test_chart_backtest,test_chart_backtest_cash_gate,test_fastapi_app,test_safety_adoption,test_safety_route,test_safety_wiring,test_serve_strategy_wiring,test_ws_feed_status}`.
- No test owner active in wave 1: 85 files import `startup.py` / `engine.py` / `events.py`, of which 43 `trading/tests/runtime/` and 21 `trading/tests/parity/` are W3A's. `trading/tests/reactive/` (4 files import the engine) has no owner before wave 5. Only the integrator can fix these.
- Journal-always changes boot expectations in `trading/tests/runtime/` (live boot derives a default path; paper requires durable events).

**W1A-owned tests that other wave-1 workstreams can break:** `test_fill_product_type_backfill`, `test_fill_sources_v3_port`, `test_remaining_gaps` (W1D sources); `test_live_cancel_reaches_venue` (W1E `routes/orders.py`). `test_execution_engine.py` imports the feed supervisor that W3B moves in 3a.

**Cross-layer tests stay where they are** (D9): 18 of the 111 files import a higher layer (11 runtime, 4 interfaces, 1 each replay, application, strategy).

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| review A issue 7: kill switch lost on restart | task 2 |
| review A issue 8: unknown-outcome record lost | tasks 1, 3 |
| review A issue 9: HTTP gate fails open; route half had no task | engine half task 4; route half W1E T11 (R5), `test_route_denies_when_engine_denies` |
| review A issue 10: backtest over HTTP without costs/risk gate | not W1A: W1E T4 |
| review A §6/§7: arm/disarm, trip/reset have no route, CLI or task | task 5; routes W1E T10; UI halt control W4E (R5) |
| review A §8: property tests for cash conservation and idempotent re-apply | task 9 |
| review A §8: failure injection "broker timeout keeps its record and trips" | task 3 |
| review A §4: no guard for "no `mode ==` below the root" | OPEN (Q4): no owner in any layer |
| review A §2: "limits loaded once per trading day, a change is an event" | not W1A; carried in W2D brief as OPEN |
| review B exec, kill-switch row: shutdown calls `KillSwitch.set()` and must not journal a trip; reset and arm are two steps | task 5 |
| review B exec, gates: 8 sites, corrections listed 3 | (1) `risk.py:93,777` and (2) `engine.py:690,1991`: task 4. (3) `session_impl.py:523-531`: W3A, wave 3b. (4) `routes/orders.py:150-160`, (6) `_helpers.py:98,117`: W1E T11. `fastapi_app.py:230`: INT at merge. (5) `brokers/common/base.py:154,395`: dropped, adapter capability, stays. (7) `gateway/brokers.py:228`: moves with W3B in 3a. (8) `runtime/data_only.py:88,142`: OPEN (Q5), no task names it |
| review B exec, `RiskDecision`: `events.py:182` keeps module and name | dropped as a W1A item: done by L0.8 (R1) and W2A T5 |
| review B exec contracts: `default_persistence_path(mode, broker)` lacks `runtime_dir` | OPEN (Q1) |
| review B exec contracts: `JournalUnavailable` in `domain/errors.py` is not W1A's | task 3: defined in `execution/` |
| verify exec contract row: `JournalUnavailable(SDKError)` differs from the existing journal error family (`EventDecodeError(RuntimeError)`) | dropped: master plan fixes the base class as `SDKError` |
| verify exec contract row / review C8: `OrderGate` vs existing `Session.order_gate` | dropped: corrections "Numbering and names fixed" keeps `Session.order_gate`; no layer renames `OrderGate`, so both names stand |
| verify exec contract row: non-live modes force the risk flag true (`startup.py:1220,1556`, `live_orders_enabled or mode != LIVE`); review B runtime-replay "Mode branches: no task" | OPEN (Q4) |
| verify exec cross-ownership: `session_impl.py:523-531` static order gate | wave 3b (W3A) |
| verify exec cross-ownership: `routes/orders.py:150-160`, `fastapi_app.py:230` | W1E T11; INT at merge |
| verify exec cross-ownership: engines built without a journal at `replay/backtest.py:814`, `routes/chart.py:259-272` (engine at `:269`) | `backtest.py`: wave 3b (W3A; `Guards` durable-event requirement, R7). `chart.py`: OPEN (Q2) |
| verify exec cross-ownership: `runtime/context.py:64` `needs_durable_guard` | wave 3b: W3A deletes the file |
| verify exec cross-ownership: `config/schema.py:324` `PersistenceConfig` (W2D) only if its default changes | INT at merge if W1A needs the default changed; otherwise none |
| verify exec cross-ownership: `_helpers.py:98,117`, `routes/stream.py:634` report `live_orders_enabled` to the UI | W1E T11; `stream.py` W3D in 3c |
| verify exec cross-ownership: `runtime/reconciliation_monitor.py` (W3C) calls the owned recovery modules | OPEN (Q3) |
| verify exec Exceptions: `research_run_store.py` should be W3A's | fixed in the manifest (W3A); its test row is OPEN (Q6) |
| verify exec Exceptions: `validation_report_store.py` shares the journal DB | hand-off note to W3A (section 5) |
| verify exec Exceptions: `risk.py` "W1A-only until W2D" | as the manifest has it |
| verify exec Exceptions: ~30 tests importing upper layers | dropped: D9, tests stay in place |
| verify exec Exceptions: `trading/tests/risk_support.py` must move with its importers | dropped: D9, no move; file is INT's |
| verify domain E4: `events.py` owned by W1A, W2A only while later waves add events | fixed by R2–R4 "Journal events": W2A declares them in 2a |
| verify domain E11: wall-clock default at `events.py:42` | W2A T12 (R11); W1A's events pass `at` |
| verify domain E15: `tests/domain/test_order_status.py` tests the kill switch, owned by W2A | OPEN (Q7) |
| verify domain E28: `benchmarks/bench_order_path.py` builds `ExecutionEngine`, has no owner | OPEN (Q8) |
| verify domain C9: `KillState` must match W1A's events | hand-off note to W2A |
| verify domain C10: `default_persistence_path` needs the runtime root from `domain/paths.py` | OPEN (Q1) |
| verify domain M8: third verdict type `RiskCheckResult` in `risk.py` | not W1A; carried in W2D brief |
| review C3: W3A T12 targets `fill_sources.py` | fixed in the manifest (W1A, W3A, W3G, W5B) |
| review C5: same-wave dependency W1A → W1E not in the graph | fixed by merge order (R5) |
| review C10: plan §5 "Files" line omits `execution/tests/` | dropped: the manifest is the truth |
| review D1: kill switch can become unresettable after wave 1 | task 5 + W1E T10 |
| review D8: no halt control in the UI in 4b | W4E (R5) |
| review D9: route half of issue 9 stays fail-open until wired | W1E T11, same wave |
| verify tests: same-wave collisions and unowned importers | INT at merge (list in section 5) |

## 7. Out of scope / moved elsewhere

- Route and CLI surface for the commands: W1E T10 (`routes/safety.py`), registered by INT.
- Route gates reading `orders_allowed()`: W1E T11.
- `session_impl.py` order gate, journal for the backtest engine, `Guards`: W3A (3b).
- Limits type and loader, `RiskManager` constructor, `check_order` deletion: W2D (2b).
- The second `RiskDecision`: L0.8 and W2A T5.
- Feed readiness gate at `engine.py:706` (C1, R8 3a tests): W3B. W1A does not touch it.
- R05/R06/R11 execution work from 0009: landed in L0, "stays as is".
- Moving tests beside packages: dropped (D9).

## 8. Gate to hand off

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W1A <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest execution/tests trading/tests/execution tests/golden -q -m "not live"
```

- Own worktree, `uv sync --frozen`, and the path assert from master §2 pass before the first test run.
- Every named test in section 4 failed before its task and passes after.
- Golden-day hashes unchanged, or each change listed with its reason.
- Hand-off lists: every test outside W1A's ownership that now fails, with the reason; every existing assertion that pinned a defect.
- A fresh reviewer has read the diff against section 3.
- Stop and report if a task needs a file in section 9.

## 9. Open questions

- **Q1. `default_persistence_path` and the runtime root.** Master plan: `(mode, broker) -> Path`. Verify (exec contract row, domain C10): today's path depends on `config.runtime_dir`; pass it or call `default_runtime_dir()`. No correction picks. The tree has `(mode, broker, *, runtime_dir=None)`; that shape needs to be ratified as the contract or changed.
- **Q2. Journal for the chart-route engine.** Corrections say the call sites are "closed by W1E (routes), W3A and INT", but no numbered W1E task covers the engine built at `routes/chart.py:269`. Until one does, "journal in every mode" holds for boot only. The W1A commit message tracks this as a minor.
- **Q3. T18 names a file W1A does not own.** 0008 T18 lists `runtime/.../reconciliation_monitor.py`; the manifest gives it to W3C. If periodic adoption must write the durable event from that file, the change waits for 3c or goes through INT.
- **Q4. Mode passed down as a flag.** `startup.py:1220,1556` (`live_orders_enabled or mode != LIVE`). Verify says W1A can only remove it in `startup.py`; review says "no task". No layer assigns it.
- **Q5. `runtime/data_only.py:88,142` gate.** Listed among the 8 gate sites; no task or owner decision. The file is W3A/W5B in the manifest.
- **Q6. `execution/tests/test_research_run_store.py`** is a W1A/W5B row while its subject is W3A-only. W3A cannot edit its own module's test in 3b.
- **Q7. `tests/domain/test_order_status.py`** imports `tradex_execution.kill_switch` and is W2A's row. Task 2 changes what it tests; W1A may not edit it. No source re-homes it.
- **Q8. `benchmarks/bench_order_path.py`** builds `ExecutionEngine` directly and is `untouched` with no owner; `tests/test_bench_order_path.py` is INT's.
- **Q9. Two L0 review findings "recorded for wave 1 (W1A/W1E)"** in `L0-checklist.md` have no task in the three source layers: the cache upserts REJECTED before the durable append, so an append failure leaks the idempotency reservation; and `advance_resting` cash refusal strands the order with no terminal event. Same for the R08 note (exit clamp bypassed for unattributed positions).
- **Q10. Check against the landed commit.** Every named test in tasks 1–8 exists in the tree. Not checked here: whether task 9's property tests exist, and whether the hand-off list of broken foreign tests was written.
