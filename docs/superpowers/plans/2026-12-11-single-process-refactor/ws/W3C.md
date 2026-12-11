# W3C — Trading-day lifecycle (consolidated brief)

Sources merged: master plan §5 W3C, `corrections.md` Part 1 + Part 2 (Part 2 wins, esp. R13, R8, R10,
journal-events rule), `review.md` §A/§B/§C/§D, `verify/runtime-replay.md` (Day lifecycle, Clocks,
periodic-tasks table), `verify/tests.md`, `verify/domain-support.md` E4. Wave 3c is W3C+W3D only (D8).

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **3c**, parallel with W3D only. Predecessors: 3a W3B, 3b W3A (`startup.py` W1A → W3B → W3A → **W3C**). |
| Merge order | **W3C before W3D** (master §4). W3D's day-state query consumes W3C's machine after W3C merges. |
| Gate to leave 3c (master §4) | Taped paper day replays to the same journal hash; restart mid-day passes; cancels and reductions legal in every day state. |
| Gate tests (R8, 3c) | `test_restart_mid_day_rebuilds_state` (master T3); `test_cancel_and_reduce_legal_in_every_day_state` (R13). The taped-paper-day hash is the wave gate (no exact test name in §4 — see T4). |
| Live trading (R6/D7) | **No live orders during 3a–3b and until the 3c gate passes. Yes at the 3c tag** (R6 table: "3c gate passed → Yes, at the tag"), after the gate and the owner's out-of-sandbox run. Node desk stays paper-only until 4c. |

## Files (from `file-manifest.csv`: 79 rows — 79 modify · 0 delete · 0 move)

| Directory | Modify | Notes |
|---|---|---|
| `runtime/src/tradex_runtime/` | 5 | `master_lifecycle.py`, `reconciliation_monitor.py`, `session_close.py` (W3C only); `session_impl.py`, `startup.py` (co-owned below). **Create `day.py` here (new file, master §5)** — directories a workstream owns may receive new files (master §2). |
| `trading/tests/runtime/` | 74 | co-owners in order **W3B → W3A → W3C** for every file (W3C is last, in 3c). Includes `conftest.py` and the 5 lifecycle-subject files verify/runtime-replay lists under W3A: `test_master_lifecycle.py`, `test_master_refresh_wiring.py`, `test_reconciliation_monitor.py`, `test_reconciliation_wiring.py`, `test_session_close.py` — W3C edits them in 3c as last owner. |
| **Total** | **79** | Tests stay under `trading/tests/` (D9: W5C dropped) — no test moves. |

Co-owned wiring files (W3C is last owner):

- `runtime/src/tradex_runtime/startup.py` — **W1A → W3B → W3A → W3C** (waves 1, 3a, 3b, 3c).
- `runtime/src/tradex_runtime/session_impl.py` — **W3A → W3C** (waves 3b, 3c).

Master §5 listed only 3 files; the manifest adds `startup.py` + `session_impl.py` — required because
the lifecycle start/stop sites live there (verify/runtime-replay "Day lifecycle that sits in W3A files":
starts SU:1751/1754/1756/1758, `session_impl.py:231-234`; stops `session_impl.py:276-327`, hooks
SU:1686-1709). No other workstream owns these two files in 3c, so there is no same-wave conflict.

## Consumes / Produces

### Consumes

- `DayState` (`PRE_OPEN`, `OPEN`, `CLOSING`, `CLOSED`, `RECONCILED`), `TradingDay`, `KillState` from
  W2A (master §5 W2A Produces). `KillState` must match what W1A's kill-switch events rebuild
  (verify/domain-support C9; W1A lands first).
- Journal events `DayAdvanced` and `DayTransitionBlocked` — **declared by W2A in wave 2a (T11)** under
  the R journal-events rule: events are declared by the workstream that owns `domain/events.py` at
  the time, not by the consumer. W3C does not own `events.py` or the allowlist in
  `sqlite_event_store.py` (verify/domain-support E4); the allowlist guard derives its closure from
  `events.py`, so declaring is enough. An event discovered in 3c is requested from INT, who adds it
  between waves — W3C does not edit `events.py`.
- W3A's rewired session/startup (3b): `TradingSession` start/stop of monitors
  (`session_impl.py:218-244` start, `:276-327` stop), startup preconditions
  (`_run_startup_reconciliation` SU:2007 called :1667, `_recover_oms_from_events` SU:2097 called
  :1311, `_reconcile_cash` SU:1885, `_cold_start_feed` SU:1805 called :1740, cash anchor :1340-1350,
  `_install_post_reconnect_reread` SU:1950) as wired by W3A T1/T13.
- W3B's `FeedReadiness` (cold-start precondition input) and the `Clock` port (W2A) replacing the
  wall-clock callables in W3C's files (verify Clocks: `session_close.py:54` `datetime.now(IST)`,
  `reconciliation_monitor.py:140` `datetime.now(UTC)`, `master_lifecycle.py:53` `time.time`).

### Produces

- `TradingDayMachine.advance(to: DayState) -> DayEvent` in new `runtime/src/tradex_runtime/day.py`;
  a failed precondition raises `DayTransitionBlocked` and **holds the current state** (master T1).
- Monitors as tasks owned by the machine (master T2): `SessionCloseFlush` (`session_close.py:28,93`),
  `InstrumentRefreshScheduler` (`master_lifecycle.py:130,152`), `ReconciliationMonitor`
  (`reconciliation_monitor.py:99,176`) — constructed/started/stopped through the machine instead of
  ad-hoc start sites (verify periodic-tasks table: SU:1629/252/1532-1537 construction,
  SU:1756/1758 + `session_impl.py:231-234` starts, hooks SU:1686-1709 stops).
- Day events emitted to the journal (`DayAdvanced` / `DayTransitionBlocked`, declared by W2A T11).
- Scope split (verify exceptions — do not over-claim): in `master_lifecycle.py` only the refresh
  **scheduler** is day lifecycle; `MasterFileCache`/`MasterLoader` (:37/:106) are broker data used by
  `live.py:51,226-266` (W3A) and stay. In `reconciliation_monitor.py` the monitor (:99) and its
  thread (:262) are W3C's; the seam/factory wiring (:400/:421/:691) is wiring (W3A's shape), and
  `interfaces/.../safety.py:61` imports those seams (W1E/W4A file — see Shims).

The **day-state query** itself is W3D's (R10 assigns queries to W3D); W3C produces the machine state
W3D reads. **R13 invariant:** cancels and risk-reducing orders are legal in **every** `DayState`;
only risk-increasing entries need `OPEN`. A restart with an open position and a failed reconcile
holds in `PRE_OPEN` with exits/cancels allowed — the machine must never gate exits.

## Tasks

- [ ] **T1 — `TradingDayMachine.advance`** (`day.py`): transition table over `DayState`, preconditions
      checked before advancing; failure raises `DayTransitionBlocked`, state held (master T1).
      No named test for the transition table itself in the sources — gate:
      `test_restart_mid_day_rebuilds_state` (T3) + `test_cancel_and_reduce_legal_in_every_day_state` (T4)
      + owned lifecycle tests.
- [ ] **T2 — Monitors become tasks owned by the machine** (master T2; scope split above). Start/stop
      sites in `startup.py`/`session_impl.py` route through the machine; the three monitor threads
      above are machine tasks. No named test — gate: owned lifecycle tests
      (`test_session_close`, `test_reconciliation_monitor`, `test_master_lifecycle` subject files)
      + T3/T4.
- [ ] **T3 — Restart mid-day** (master T3, Review Focus 1): positions/orders/kill-switch rebuilt
      from the journal and reconciled before entry reopens. Test: `test_restart_mid_day_rebuilds_state`.
- [ ] **T4 — R13: exits never blocked.** Cancels/reductions legal in every `DayState`; failed
      reconcile after restart holds `PRE_OPEN` with exits allowed. Test:
      `test_cancel_and_reduce_legal_in_every_day_state` (R8 3c gate). Also verify the 3c wave gate
      (taped paper day → same journal hash) at merge — **no named test in master §4; gate: integrator
      golden-hash run** (depends on W3A replay + W3D stream, hence merge order W3C → W3D).
- [ ] **T5 — Clock injection in W3C files** (verify Clocks): replace wall-clock defaults
      (`session_close.py:54`, `reconciliation_monitor.py:140,521`, `master_lifecycle.py:53` mtime
      compare :100) with the injected `Clock` port so `advance()` decisions are deterministic;
      live timers (`Event.wait(interval)` at `session_close.py:106`, `reconciliation_monitor.py:262`,
      `master_lifecycle.py:187`) remain machine tasks. No named test in sources — gate: T1/T3/T4
      tests + owned lifecycle tests. (The wave-2a "no wall clock" guard covers domain/strategy/
      execution only, R10 — it does not cover `runtime/`.)
- [ ] **T6 — Precondition wiring through the machine** (brief task from verify "Day lifecycle"):
      startup reconciliation (SU:1667/2007), OMS recovery (SU:1311/2097), cash reconcile (SU:1885)
      and cold-start feed (SU:1740/1805) become named preconditions of the transitions they gate,
      in the order W3A T13 already proves (`test_startup_reconciliation_runs_before_entry`,
      `test_oms_recovery_runs_on_boot` — consumed, 3b). No new named test — gate: those two tests
      still pass + T3.

Not tasks: weekday-rule copies (`sync_service.py`, `gap_detector.py`, `gateway/freshness.py` —
verify/domain-support M16) belong to W3B T9's adopter, not W3C; declaring new events (INT/W2A rule above).

## Shims

No module moves in W3C's manifest rows (all modify), so the general shim rule (R2–R4) is conditional:

- Reconciliation seams imported at `interfaces/.../safety.py:61` (W1E/W4A owner) — if T2 renames or
  re-homes any seam/factory symbol in `reconciliation_monitor.py`, leave a re-export at the old name
  in the same module and list it in handoff; W1E/W4A removes the use in 4a, INT deletes at last use.
- `SessionState` (`session_impl.py:53`, nearest existing type to W2A's `DayState` — verify/domain-support
  C9): if the machine replaces it, keep an alias until importers outside W3C's ownership switch;
  list in handoff.
- Consumed shim context: the 74 `trading/tests/runtime/` files still import W3B-moved feed modules
  via 3a shims — W3C does not own that cleanup (W3A T14 in 3b; remaining uses listed in handoff for INT).

## Review disposition

| Review item (section) | Disposition |
|---|---|
| §A §7: `day state` and `job status` queries, replay stop — no task | **Fixed R10** — queries assigned to **W3D**; W3C produces the machine state they read (Produces above). |
| §B runtime-replay: lifecycle sits in W3A files (`startup.py`, `session_impl.py` start/stop/preconditions); W3C needs both | **Fixed** manifest (co-owner order above) + brief T2/T6. Review §C10 (plan §5 lists 3 files, manifest adds 2) resolved the same way. |
| §B runtime-replay exceptions: `master_lifecycle.py` only scheduler is lifecycle; `reconciliation_monitor.py` factory is wiring; `session_close.py` correct | **Fixed** brief scope split (Produces/T2) from verify evidence. |
| §B runtime-replay: periodic tasks/threads table (construction/start/stop sites) | **Fixed** brief T2 (machine-owned tasks, sites enumerated). |
| §B runtime-replay Clocks: wall-clock defaults + sleeping timers in W3C files — no task | **Fixed** brief T5 (verify-sourced; no R-number assigns it — flagged here honestly). |
| §B domain-support E4: `events.py` is W1A/W2A only; W3C `DayEvent` owns neither `events.py` nor allowlist | **Fixed R** "Journal events" (item 12): W2A T11 pre-declares `DayAdvanced`/`DayTransitionBlocked`; later-discovered events via INT. |
| §C6/§D6: day machine is a new way to block exits; restart + failed reconcile sits in `PRE_OPEN` | **Fixed R13** — cancels/reductions legal in every `DayState`; test in T4 (R8 3c gate). |
| Must-fix #13 (review verdict list) | **Fixed R13** (same row). |
| §A §4: stage that cannot proceed emits a rejection — no test | **OPEN** (partial) — `DayTransitionBlocked` raised + held (T1) covers the day machine; no named test for the blocked transition itself. Needed: integrator accepts T1 gate (T3+T4) or names a blocked-transition test at merge. |
| §B tests: 5 lifecycle tests owned by W3A, subject W3C | **Fixed** manifest order W3B → W3A → W3C (W3C edits in 3c); D9 keeps them in place. |
| §F: scope — W3C not listed as deferrable; D8 keeps 3c = W3C+W3D | **Fixed D8** (wave-3c scope confirmed). |

## Handoff checklist (master §2)

- [ ] Worktree isolation: `git worktree add ../wt-W3C -b refactor/W3C <3b-tag>`, `uv sync --frozen`,
      assert imports resolve inside the worktree before any test run. (Parallel with W3D; disjoint
      files — `startup.py`/`session_impl.py` are W3C-only in 3c.)
- [ ] Red/green per task T1–T6: failing test first (`test_restart_mid_day_rebuilds_state`,
      `test_cancel_and_reduce_legal_in_every_day_state` written before the machine where new),
      see fail, implement, pass, commit.
- [ ] Before hand-off: `check_ownership.py W3C <base>`; `.venv/bin/lint-imports`;
      `ruff_ratchet.py` + `mypy_ratchet.py` (no rise); `pytest trading/tests/runtime runtime/tests tests/golden -q -m "not live"`
      (owned paths incl. the 74-file umbrella as last owner).
- [ ] Fresh reviewer reads the diff against this brief's Consumes/Produces block.
- [ ] Handoff lists: any shim left (reconciliation seams, `SessionState` alias); any new journal
      event needed → requested from INT, not declared locally; non-owned broken tests + reasons
      (integrator fixes at merge); confirmation that no exit path is gated by `DayState`.
- [ ] Stop conditions: golden hash change without listed reason, import-contract failure, or a
      needed file owned by W3D in 3c → report to integrator, do not work around. Merge **before W3D**.
