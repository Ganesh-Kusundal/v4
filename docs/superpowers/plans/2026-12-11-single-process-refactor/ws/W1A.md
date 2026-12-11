# W1A — Execution safety (wave 1)

## Wave/gate

- **Wave:** 1, in parallel with W1B, W1C, W1D, W1E.
- **Gate to leave the wave (§4):** each §1 correctness item has a test that failed before and passes now; golden hashes unchanged except listed reasons. Corrections R9 adds: issue 6 (circuit mapping) is confirmed or refuted by W0V first — if not a defect, dropped, and the gate does not count it.
- **Merge order (§4):** W1D, **W1A**, W1B, W1E, W1C — W1A merges second. Consequence: W1A merges before W1E, which consumes `orders_allowed()` (corrections R5).
- **Live trading (corrections R6 / D7):** after wave 1's gate, core live orders allowed at the tagged wave boundary after the owner's out-of-sandbox run; Node desk live orders allowed after wave 1's gate. No live strategy orders during 3a–3b (later waves).

## Files

Authority: `file-manifest.csv` (computed 2026-12-11). W1A is first owner on all 160 rows.

| final_action | Count |
|---|---:|
| modify | 160 |
| move | 0 |
| delete | 0 |
| untouched | 0 |

Grouped by directory (co-owner order in brackets):

| Directory | n | final_action | Owners in order (top) |
|---|---:|---|---|
| `trading/tests/execution/` | 111 | modify | W1A W2D |
| `execution/src/tradex_execution/` (`engine.py`, `kill_switch.py`, `sqlite_event_store.py`, `recovery.py`, `reconciliation.py`, `risk_baseline_store.py`, `fill_sources.py`, etc.) | 25 | modify | W1A W5B (21); `fill_sources.py` W1A W3A W3G W5B; `risk.py` W1A W2D; `slippage.py` W1A W3G W5B; `sqlite_event_store.py` W1A W3B W5B |
| `execution/tests/` | 20 | modify | W1A W5B |
| `execution/` (package root file) | 1 | modify | W1A W5B |
| `config/src/tradex_config/env.py` | 1 | modify | W1A W2D |
| `domain/src/tradex_domain/events.py` | 1 | modify | W1A W2A |
| `runtime/src/tradex_runtime/startup.py` | 1 | modify | W1A W3B W3A W3C |

- No NEW_DIRS entry for W1A (none needed; all files exist). `startup.py` passes W1A → W3B → W3A → W3C (corrections "Wave 3 is a sequence").
- Test-home note (from `verify/tests.md` / `tests-wrong-home.csv`, not a move — D9 drops W5C): 18 of the 111 `trading/tests/execution/` files import a higher layer (11 runtime, 4 interfaces, 1 each replay/application/strategy); 4 same-wave collisions in wave 1 (3 → W1D sources, 1 → W1E `routes/orders.py`). Per corrections' no-overlap rule, W1A never edits a test it does not own; broken owned tests are listed in the hand-off for the integrator.
- Master §5 Files line (`execution/**`, `domain/.../events.py`, `config/.../env.py`, `runtime/.../startup.py`, `trading/tests/execution/**`) matches the manifest groups above, plus `execution/tests/` (20) which §5 does not name.

## Consumes / Produces

**Consumes**

- `domain/src/tradex_domain/events.py` (W1A-owned this wave; W2A next) — new kill-switch/live-orders events are declared here and added to the unpickle allowlist in the same commit (corrections Part 1 contract row; verify exec-strategy-analytics).
- `config/src/tradex_config/env.py` (default persistence path input; see OPEN-2).
- Downstream consumers named in corrections: W1E (routes), W3A (backtest, session) and INT close the remaining gate/journal call sites — W1A delivers the engine side only.

**Produces (master §5 + corrections R5/R10)**

- Events `KillSwitchTripped(reason, at)`, `KillSwitchReset(at)`, `LiveOrdersArmed(at)`, `LiveOrdersDisarmed(at)` — each added to the unpickle allowlist in `sqlite_event_store.py` in the same commit.
- `ExecutionEngine.orders_allowed() -> OrderGate`, `OrderGate(allowed: bool, reason: str | None)`.
- `ExecutionEngine.trip(reason)`, `.reset()`, `.arm_live()`, `.disarm_live()` — each writes its event; shutdown stops order entry without journaling a trip (R5).
- `default_persistence_path(mode: str, broker: str) -> Path` — a path in every mode (signature as in master §5; see OPEN-2).
- `JournalUnavailable(SDKError)` (see OPEN-2 for placement).
- Durable account baseline / daily-loss guard, one-admission reserve-then-dispatch, dispatch-intent recovery (T5–T7, §0.3 — signatures not given in sources beyond the task text).

## Tasks

Conflict (one line): master §5 has W1A producing only events + gate; corrections R5 adds the trip/reset/arm/disarm commands because no route or CLI exists anywhere — Part 2 wins, T8 is in scope.

1. **T1 — Journal on in every mode.** Files: `execution/src/tradex_execution/` (engine/store), `runtime/.../startup.py` (W1A hunk). Test: `test_paper_boot_has_event_store`.
2. **T2 — Kill switch as events, rebuilt on boot.** Files: `domain/.../events.py`, `execution/.../kill_switch.py`, `engine.py`, allowlist in `sqlite_event_store.py`. Test: `test_kill_switch_survives_restart`.
3. **T3 — Append failure on the unknown-outcome path stops entry** (Review Focus 2). Files: `engine.py`, journal store. Tests: `test_append_failure_on_unknown_outcome_stops_entry`; plus `test_broker_timeout_keeps_record_and_trips` (assigned to W1A T3 by corrections R10).
4. **T4 — One live-orders gate, in the engine.** Files: `engine.py`, `risk.py` (W1A hunk; W2D later). Test: `test_orders_allowed_is_false_when_disarmed_or_tripped`.
5. **T5 — Durable account baseline; daily-loss guard survives restart** (§0.3, T16 rest; §0.2 row is already "confirmed"). Files: `risk_baseline_store.py`, `risk.py`, `trading/tests/execution/**`. Test: `test_daily_loss_guard_survives_restart`.
6. **T6 — One admission: reserve, then dispatch, in-flight registry, halt check after ACK** (§0.3, T17). Files: `engine.py`, `order_manager.py`/`idempotency.py` as needed within owned `execution/**`. Test: `test_halt_between_reserve_and_ack_leaves_no_orphan`.
7. **T7 — Recovery reads dispatch intents; venue adoption is a durable event** (§0.3, T18). Files: `recovery.py`, `reconciliation.py`, `engine.py`. Test: `test_recovery_replays_uncertain_dispatch`.
8. **T8 — Kill-switch / live-arming commands** (corrections R5): `trip(reason)`, `reset()`, `arm_live()`, `disarm_live()` on `ExecutionEngine`, each writing its event; `shutdown()` stops order entry without journaling a trip; reset and arm stay two steps. Files: `engine.py`, `kill_switch.py`, events + allowlist. Tests: `test_shutdown_is_not_a_trip`, `test_reset_requires_explicit_command_after_restart`, `test_reset_and_arm_are_two_steps`. Route half is W1E T10 (separate brief).
9. **Property tests — cash conservation, idempotent re-apply** (corrections R10 assigns both to W1A alongside W3B T5 aggregator and W2C bracket geometry). Files: owned `trading/tests/execution/**` / `execution/tests/`. Test: no named test — gate: wave 1 (each §1 correctness item has a test that failed before and passes now).
10. **Allowlist closure for new events** (Part 1 contract row + R10 journal-events rule): every event W1A adds goes into the unpickle allowlist in the same commit; if a needed event is not W1A's to declare, request it from INT between waves (R2) rather than editing `events.py` out of turn — W1A does own `events.py` this wave. Test: no named test — gate: wave 1 (existing allowlist-closure guard in `execution/tests/`).

Note (not a W1A task): §0.2 records R05/R06/R11 execution work as "done, uncommitted" in L0 and "Stays as is" — T5–T8 above are the wave-1 additions to it.

## Shims

None identified for W1A: it modifies in place and moves/renames no module. The shim rule (R2–R4) applies only if a task ends up moving/renaming one — then leave a re-export at the old path for importers outside W1A's ownership, list it in the hand-off, and INT deletes it when the last use is gone (latest 4c). The known remaining gate call sites (`session_impl.py:523-531`, `routes/orders.py:150-160`, `fastapi_app.py:230`, `_helpers.py:98,117`) are closed by W1E/W3A/INT, not shimmed by W1A.

## Review disposition

| Finding (`review.md`) | Disposition |
|---|---|
| §A issue 7 (kill switch lost on restart) / issue 8 (unknown-outcome record lost): task + test ok | Covered by T2/T3 above (master §5). No change. |
| §A issue 9: HTTP gate fails open — engine test only; route side has no task/test | Fixed in corrections R5: W1E T11 (route half: `routes/orders.py:150-160`, `_helpers.py:98,117` call `orders_allowed()`, fail closed; test `test_route_denies_when_engine_denies`). Engine half is W1A T4. |
| §A design §6/§7: arm/disarm + trip/reset commands — no route, CLI or task anywhere | Fixed in corrections R5: W1A T8 (engine commands) + W1E T10 (`routes/safety.py`). |
| §A design §8: property tests (cash conservation, idempotent re-apply) and failure-injection test — none | Fixed in corrections R10: property tests assigned to W1A (Task 9, no named test — gate: wave 1); `test_broker_timeout_keeps_record_and_trips` assigned to W1A T3. |
| §B (exec) kill-switch row: `engine.shutdown()` calls `KillSwitch.set()` (`engine.py:577`) and must not journal a trip; reset and arm are two steps | Fixed in corrections R5: T8, tests `test_shutdown_is_not_a_trip`, `test_reset_and_arm_are_two_steps`, `test_reset_requires_explicit_command_after_restart`. |
| §B (exec) "Merges", live-orders gates: 8 sites; corrections listed only 3 | Fixed in corrections Part 1 contract row + R5/R10: W1A delivers the engine side (covers `risk.py:93,777` and `engine.py:690,1991` within W1A files); call sites at `session_impl.py` (W3A), `routes/orders.py`/`_helpers.py` (W1E T11), `fastapi_app.py` (INT) are closed by their owners. (`brokers/.../base.py` gate is adapter capability and stays — verify note.) |
| §B (exec) `RiskDecision`: `events.py:182` must keep module and name (journal allowlist) | Fixed in corrections R1: L0.8 renames the second `RiskDecision` in `domain/research.py:1172`; `events.py:182` keeps its module and name. |
| §B (exec) cross-ownership: W1A needs `session_impl.py`, routes, `backtest.py:814`, `chart.py:259-272`, `context.py` — none owned | Fixed in corrections Part 1 contract row: W1A delivers engine side; W1E (routes), W3A (backtest, session) and INT close call sites. W1A must list any test it breaks in its hand-off (no-overlap rule). |
| §B (exec) contract conflicts: `default_persistence_path(mode, broker)` lacks `runtime_dir`; `JournalUnavailable` in `domain/errors.py` is not W1A's file | OPEN — needs brief-level resolution: sources give `default_persistence_path(mode, broker)` (master §5) but verify shows today's path depends on `config.runtime_dir` (`env.py:196`, W2D T3 re-anchors it) — brief must state whether to pass `runtime_dir` or call `default_runtime_dir()`. Likewise state `JournalUnavailable`'s home (verify suggests `execution/` since `domain/errors.py` is not W1A's). Do not invent either here. |
| §B (exec) contract conflicts: `OrderGate` name vs existing `Session.order_gate` callable | OPEN — needs brief-level resolution: pick one name (corrections "Numbering and names fixed" settles the *feed* gate name `FeedReadiness` and keeps `Session.order_gate`, but does not settle W1A's `OrderGate` return type vs that callable). |
| §B (domain-support) E15: `tests/domain/test_order_status.py` tests the kill switch (W1A T2 rewrites it) but is W2A-owned | OPEN — needs brief-level resolution: reassign that one test file to W1A for wave 1 (then `execution/tests/`) or leave it to W2A/INT at merge. No source assigns it; W1A must not edit it under current ownership. |
| §C.5: same-wave dependency W1A→W1E (`orders_allowed`) omitted from the graph | Fixed in corrections R5: "W1A merges before W1E (already the order)" — §4 merge order W1D, W1A, W1B, W1E, W1C satisfies it. |
| §D.1: after wave 1 the kill switch can become unresettable (no trip/reset/arm command exists) | Fixed in corrections R5: W1A T8 + W1E T10, tests named there. |
| §D.9 (lesser): route half of issue 9 stays fail-open until wired | Fixed in corrections R5: W1E T11 in the same wave (engine still denies meanwhile — no regression). |
| Must-fix 5, 10 (route half), 12 (journal events) | Fixed in corrections R5 (5), R10/R5 (10), R2 journal-events paragraph (12): W2A declares later-wave events in wave 2a; W1A declares its own this wave and requests later discoveries from INT. |

## Handoff checklist (master §2, copied)

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W1A <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest execution/tests trading/tests/execution tests/golden -q -m "not live"
```

Plus master §2 isolation prerequisite (own worktree, `uv sync --frozen`, path assert before first test run) and the no-overlap rule: list every test outside W1A's ownership that its changes break, with the reason, in the hand-off.
