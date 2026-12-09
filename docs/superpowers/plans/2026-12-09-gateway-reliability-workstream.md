# TradeX Gateway Live-Feed Reliability Workstream (Agent 9)

**Date:** 2026-12-09
**Status:** PROPOSED companion workstream to spec 0008. Awaiting A0 contract/lease approval. No task in this document is READY until its dependencies, leases and evidence exist.
**Goal:** Make the gateway live feed a production-grade, single-owner supervised system: explicit feed state machine, budgeted and fenced broker sockets, coherent timing budgets, honest readiness, and chaos/soak evidence — without replacing the existing LiveHub, broker adapters, routing, or client backpressure where they are correct.
**Architecture:** `FeedSupervisor (actor, sole owner of feed state/broker selection) → ConnectionManager (socket budget + generations) → Broker Connector Workers (all network I/O) → Broker WebSocket Adapters (existing Dhan/Upstox streams)`. Events flow up; commands flow down; no supervisor lock is ever held across network operations. Migration is strangler-style: contracts + characterization first, FSM extraction second, actor/budget third.
**Spec:** `docs/specs/0008-tradex-convergence-execution-blueprint.md` (programme, agents A0–A8, tasks T00–T30, contracts C01–C10) and `docs/architecture-review/2026-12-09-gateway-live-feed-architecture-review.md` (incident evidence and gap analysis). This document adds Agent 9, contracts C11–C12, acceptance AC09–AC12, and tasks T31–T40. A0 folds these into the 0008 registry at approval; until then this file is the coordination source for the workstream.

> For future agentic workers: read the 0008 global constraints, C11/C12 below, your task card and your ownership lease before coding. Test-first, independent A8 verification, no self-approval. Nothing here authorizes broker connections beyond the existing read-only gateway session, service restarts, or commits (A0 integration only).

## 1. Global constraints (inherited + workstream-specific)

Inherited from 0008 §1, unchanged. Additionally:

* The gateway stays **data-only**. This workstream never adds order placement, mandate, or execution semantics to the gateway; A5's kill switch / halt semantics are a different `halted` and must never be conflated with feed `HALTED` (see C11).
* Client wire contract is preserved: `/v1/stream` ops (`ack`, `quote`, `depth`, `status`, `gap`, `error`), `/v1/quote/*`, `/v1/history/*`, `/v1/health`, `/v1/brokers` shapes stay additive-only. The AMT scalper and BFF consume these; a breaking change requires an A7-coordinated revision.
* No fabricated market observations anywhere in tests: recorded sessions are unmodified captures with hashes (A6 provenance rules from 0008 apply). Simulated broker failures are injections around real code paths, never invented ticks presented as data.
* Upstream socket limits are hard constraints, not tuning targets: Dhan ≤5 WS connections per account (exceeding drops the first socket, code 805), ≤100 instruments per subscribe message, server ping 10s with close after >40s pong silence.
* Missing evidence blocks qualification. A workstream task whose acceptance needs a live session cannot be marked VERIFIED on unit tests alone (see T39/T40).
* Single-process gateway remains the deployment shape for this workstream (rationale in 0008/review: per-process limiters). HA/active-passive is an explicit open decision (§9), not assumed.

## 2. Phase 0 verification (done by controller, 2026-12-09 — re-verify at T31 dispatch)

Interim mitigations from the incident response are **present in the working tree** (uncommitted on `main` after the 2026-12-09 merge; T31 freezes them as baseline). Verified by symbol search + targeted tests (`test_live_stability.py` + `test_live_failover.py` + `test_ws_heartbeat.py`: 10 passed):

| Mitigation | Present | Anchor |
|---|---|---|
| Health-gated `_other_broker` re-selection | yes | `live.py` `_other_broker` skips `not health.available("live")` |
| Escalating live cooldown 15→30→60→120s | yes | `live.py` `_record_live_failure` |
| Freshness baseline reset on switch | yes | `live.py` `_switch_to` success sets `_last_tick[key]=now` |
| Escalating switch backoff 10/20/40/60s, reset on fresh ticks | yes | `live.py` `_switch_delay`, `_monitor_cycle` |
| Halt grace 60s (`GATEWAY_HALT_AFTER_SECONDS`), degraded serving, `halted_for_s` in status | yes | `config.py:78,114`, `live.py` `_enter_no_feed`, `status()` |
| `live_halted_total` counter on leaving halted | yes | `live.py` `_leave_no_feed` |
| Structured `live_state_change` logs (state/broker/reason/stale/halted_for_s/ts) | yes | `live.py` `_log_transition` |
| WS ping 10s/10s | yes | `brokers/common/ws_shared.py:21-23` |
| Dedicated history executor (`run_history`, separate pool) | yes | `app.py`, `routes/deps.py`, `routes/history.py` |
| Regression harness (FakeClock supervisor tests) | yes | `gateway/tests/test_live_stability.py` |
| Full gateway/brokers suite green with Phase 0 | **not yet verified** | interrupted before redirect; T31 completes it |
| Running gateway serves Phase 0 code | **no** | process started 19:40, pre-dates Phase 0 edits; restart at T31 |

No Phase 0 item is reimplemented by later tasks; T33+ refactor *around* them under characterization tests.

## 3. Findings → task map

| Review finding (2026-12-09 incident) | Task(s) |
|---|---|
| Implicit feed state ownership; multiple transition owners (`_rebalance`, recursive `_switch_to`, `_monitor_cycle`) | T33, T34 |
| Supervisor locks held across broker I/O (`_switch_lock` spans subscribe) | T34 |
| Inconsistent timeout/retry budgets (ping 20+20 vs stale 15s vs flat reconnect 5s×10) | T32 (C12), T37 |
| Cooldown bypass during broker selection (`_other_broker` ignored health) — Phase 0 mitigated | T31 verify, T37 breaker |
| Stale timestamps surviving switches — Phase 0 mitigated at hub level | T35 generations (durable fix) |
| Instant halt on dual failure — Phase 0 grace mitigated | T33 FSM, T38 readiness |
| Dhan connection-limit exposure (≤5/account, 805 cascade, churn) | T35, T36 |
| No connection generation fencing (superseded-socket callbacks) | T35 |
| Shared REST executor saturation coupling history to live storms — Phase 0 mitigated | T31 verify, T38 bulkheads complete |
| Incorrect readiness (`any broker booted`) | T38 |
| Insufficient metrics (counters only, no labels/gauges/histograms) | T38 |
| No failback dwell (primary re-selected on cooldown expiry alone) | T37 |
| Insufficient supervisor chaos testing (harness exists, no socket-kill/coherence gates) | T39 |
| One-instrument silence treated as feed failure (all-stale rule is correct today; per-instrument inactivity must stay distinct) | T32 (C12), T37, T39 |

Existing programme findings touched: F16 (liveness/watchdog boundary with runtime `feed_monitor` — A5 owns runtime liveness, A9 owns gateway feed supervision; interface in C11), F19 (parity/test honesty — A6/A8 gates).

## 4. Contracts (proposed; A0 approves at T32 before writers begin)

### C11. Feed state, events and socket budget

- `FeedState`: `INIT | CONNECTING | READY | DEGRADED | SWITCHING | NO_FEED | HALTED`. Exactly one owner (FeedSupervisor). `HALTED` only from `NO_FEED` after `halt_after_seconds`. Client-visible `status.state` values today (`ready|degraded|switching|halted`) map: READY→ready, DEGRADED/NO_FEED→degraded, SWITCHING→switching, HALTED→halted. No new client op is introduced by Part A tasks.
- Supervisor events (internal, versioned): `ClientSubscribed`, `ClientUnsubscribed`, `SocketUp{broker,kind,generation}`, `SocketDown{broker,kind,generation,reason}`, `FirstTick{broker,instrument,generation}`, `Tick{broker,instrument,generation,received_at}`, `StaleWindowElapsed`, `CooldownExpired{broker,capability}`, `HalfOpenProbeResult`. Connector workers translate adapter callbacks into events carrying `(broker, kind, generation)`; the supervisor drops any event whose generation is not current for that (broker, kind) — fencing rule, tested at T35.
- Socket budget (hard): per broker account, live upstream sockets ≤ provider limit (Dhan 5 total across order/market/depth kinds; Upstox per its documented limit, confirmed at T35 from adapter docs). `ConnectionManager` owns the registry; open requires a free slot; reconnect is close-before-open with settle ≥0 additional sockets at any instant beyond budget. Gateway-only deployments may disable the Dhan order stream to bank budget — decision recorded at T35 with A5 (execution safety) concurrence, since order-stream absence affects session capabilities.
- Separation of concerns (normative): *socket liveness* (ping/pong + recv errors, broker layer), *broker health* (per-capability cooldown bookkeeping), *subscription health* (subscribed set acked/replayed), *instrument freshness* (per-instrument last-tick age vs `stale_after_seconds`). Broker switching may only be triggered by socket/broker-level signals or all-instruments-stale; a single instrument's silence degrades that instrument only.

### C12. Timing budget

One reviewed table, env-configurable (`GATEWAY_*`), validated as a coherent set:

| Budget | Proposed value | Rationale |
|---|---|---|
| WS ping interval / timeout | 10s / 10s (Phase 0 done) | Matches Dhan server ping 10s; detect ≤20s |
| Broker reconnect backoff | 1s→2s→5s→10s… cap 30s, jitter, grace-reset | Replaces flat 5s×10 (T36) |
| Supervisor stale threshold | 30s default (per-feed tunable) | ≥2× worst dead-socket detection |
| Switch backoff | 10/20/40/60s escalating, reset on fresh ticks (Phase 0 done) | Anti-thrash |
| Breaker cooldown | 15/30/60/120s escalating, half-open probe | T37 |
| Halt after | 60s sustained NO_FEED (Phase 0 done) | Transient double-failure ≠ halted |

Validation: a coherence test asserts the ordering invariants (ping_timeout ≤ stale/2, switch_delay[0] ≥ stale/3, halt_after > max cooldown) so future edits cannot silently reintroduce timescale incoherence.

## 5. Ownership, leases and shared contracts

| Agent | Gateway-reliability responsibility | Boundary |
|---|---|---|
| **A9** | `gateway/src/tradex_gateway/live.py`, new `gateway/src/tradex_gateway/feed_supervisor.py` **(new)**, `connection_manager.py` **(new)**, `config.py` (gateway timing knobs), `routes/health.py` readiness, `routes/deps.py` executors, `brokers/.../common/ws_reconnect.py`, `ws_shared.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py` (stream lifecycle only) | Exclusive writer for gateway live path. No execution/order semantics. |
| A1 (market data) | Reviews C11 freshness semantics + history separation; owns lake/history data contracts | A9 does not change history payloads; A1 does not edit supervisor files. |
| A5 (risk/execution safety) | Concurs on feed-HALTED vs kill-switch semantics, order-stream budget decision, runtime `feed_monitor` interface | A9 never writes `runtime/feed_monitor.py` or execution paths. |
| A6 (replay/parity) | Recorded-session fixture provenance/format for T39; parity regression ownership | A9 consumes fixtures; A6 owns capture integrity. |
| A8 (independent QA) | Acceptance files AC09–AC12, chaos gate verdicts; never edits implementer assertions | Separate test files per 0008 §8. |
| A0 | Lease approval, C11/C12 contract sign-off, integration, programme registry fold-in | Existing authority. |
| A7 (transport) | BFF `coreClient.ts` gateway-health consumption if readiness shape changes | Additive-only health fields; A9 notifies, A7 migrates. |

Lease additions to the 0008 matrix (A0 records at T32): `live.py` A9 T33→T34→T37 sequential; `config.py` A9 T32 then T37; `brokers/.../ws_streams.py` A9 T36 only (no concurrent A1 edits); `routes/health.py` A9 T38; `gateway/tests/load_harness.py` A9 T39 with A6 fixture lease. No other agent edits these paths during the workstream.

Parallel lanes after T32: T33 (FSM extraction) → T34 and T38 can proceed in parallel (T38 readiness reads FSM state); T35 (ConnectionManager) designs/contracts in parallel with T34, integrates after; T36 after T35; T37 after T34+T35; T39 after T37+T38; A8 acceptance files written alongside each task, executed at its gate.

## 6. Task registry (all PLANNED; estimates are focused engineer-days)

### T31. Freeze Phase 0 baseline and complete verification
**Owner:** A9. **Findings:** G2–G7 mitigations above. **AC:** AC09 (baseline). **Effort:** 1 day. **Risk:** medium. **Dependencies:** programme T00 enumeration. **Contracts:** none new. **Parallel:** first task; blocks T32.
**Files:** `gateway/tests/test_live_stability.py` (exists), evidence note **new** under `docs/architecture-review/`.
**Problem/change:** Phase 0 mitigations are present but uncommitted and the full gateway/brokers suite was interrupted mid-run. Land them as an A0-integrated baseline commit, restart the gateway onto Phase 0 code, and record steady-state behaviour (switch counter flat over a normal session window, health snapshot).
**Tests/acceptance:** full `gateway/tests` + `brokers/tests` green (or failures proven pre-existing by in-place HEAD comparison per repo lesson); stability suite green; gateway restarted and `/v1/health` shows new `halted_for_s` field. **Integration:** A0 owns the baseline commit; no behavior change beyond Phase 0.

### T32. Publish C11/C12 contracts and timing budget
**Owner:** A9, approved by A0; A1/A5/A6/A8 review. **Findings:** all. **AC:** AC09, AC11. **Effort:** 2 days. **Risk:** high. **Dependencies:** T31. **Contracts:** C11, C12 (new). **Parallel:** foundation gate for T33–T38.
**Files:** this document §4 (ratified into 0008 by A0), `gateway/src/tradex_gateway/config.py` (budget fields only).
**Problem/change:** No written contract separates socket liveness, broker health, subscription health and freshness, and no coherent timing table exists. Ratify C11/C12, the Dhan/Upstox socket-limit facts (with doc citations), and the client-wire compatibility rule.
**Tests/acceptance:** contract schema tests for supervisor events (generation fencing fields, ordering); config coherence validation test (budget ordering invariants). **Integration:** A0 records lease matrix §5 into 0008.

### T33. Extract explicit feed FSM (characterization-preserving)
**Owner:** A9. **Findings:** implicit state ownership, multiple transition owners, instant halt. **AC:** AC09. **Effort:** 3 days. **Risk:** high. **Dependencies:** T32. **Contracts:** C11. **Parallel:** serializes T34/T38.
**Files:** `live.py` (new `FeedState` enum + transition helper; **new** `feed_supervisor.py` initially holding only the FSM), tests in `gateway/tests/test_live_fsm.py` **(new)**.
**Problem/change:** Transitions are broadcast ad hoc from `_rebalance`, recursive `_switch_to`, `_monitor_cycle`. Introduce the FSM as the single transition authority while keeping LiveHub as executor (strangler step 1); all existing broadcasts become FSM outputs.
**Tests/acceptance:** deterministic transition-table tests (every C11 transition + illegal-transition rejection); existing stability/failover suites pass unchanged; client-visible message sequences identical on recorded scenarios. **Integration:** A8 verifies message-sequence equivalence before T34.

### T34. Actor-based single-owner supervisor; no locks across I/O
**Owner:** A9. **Findings:** multiple owners, locks across broker I/O (`_switch_lock` spans subscribe). **AC:** AC09, AC11. **Effort:** 4 days. **Risk:** high. **Dependencies:** T33. **Contracts:** C11. **Parallel:** after T33; T35 design may overlap, integration after.
**Files:** `feed_supervisor.py`, `live.py` (hub becomes eventstrand/adapter), connector result plumbing in `live.py`.
**Problem/change:** Move broker selection/state into the supervisor actor consuming C11 events via queue; connector workers perform subscribe/sync I/O and report results. `_switch_lock` across I/O is deleted; state lock becomes actor-private.
**Tests/acceptance:** concurrent subscribe/unsubscribe storm (no lost subs, no deadlock, ack ordering preserved); switch during in-flight subscribe returns consistent state; FakeClock timing tests from Phase 0 still green. **Integration:** A1/A5 review event contract adherence; no wire change.

### T35. ConnectionManager: socket budgets and generation fencing
**Owner:** A9 (A5 concurrence on order-stream budget). **Findings:** Dhan limit exposure, missing fencing, stale callbacks. **AC:** AC10. **Effort:** 4 days. **Risk:** high. **Dependencies:** T32 (design), T34 (integration). **Contracts:** C11 budget. **Parallel:** design parallel with T34.
**Files:** `connection_manager.py` **(new)**, `live.py` feed construction, `brokers.py` runtime inventory exposure.
**Problem/change:** Central registry of upstream sockets per broker account (kind, generation, opened_at); hard budget per provider limit; close-before-open reconnect; every adapter callback carries generation and the hub drops superseded generations. Decide and record the Dhan order-stream budget allocation with A5.
**Tests/acceptance:** budget tests (open rejected at limit; reconnect never exceeds limit instantaneously); fencing tests (delayed tick from generation N−1 after switch is dropped, counted, never published); duplicate-connection test under reconnect storm. **Integration:** broker adapters unchanged in this task (manager wraps factories).

### T36. Connector workers and per-stream lifecycle
**Owner:** A9. **Findings:** reconnect thrash at adapter layer, resubscribe guarantees. **AC:** AC10, AC11. **Effort:** 4 days. **Risk:** high. **Dependencies:** T35. **Contracts:** C11 events. **Parallel:** after T35; A1 reviews market-data stream semantics.
**Files:** `brokers/.../common/ws_reconnect.py`, `ws_shared.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py` (lifecycle only; parsing untouched).
**Problem/change:** Connector workers (one per broker×kind) own socket lifecycle: connect, subscribe replay, ping supervision, close-before-open via ConnectionManager, backoff per C12 (replace flat-5s×10 cadence). Market/depth/greeks generations independent; a depth-socket death does not restart market subscription.
**Tests/acceptance:** fake-socket unit tests (drop storm: attempts respect backoff+jitter bounds, resubscribe replays exact live set, no duplicate sockets per stream); existing broker WS suites green. **Integration:** leased files per §5; A8 socket-budget acceptance runs here.

### T37. Circuit breaker, failback dwell and timing retune
**Owner:** A9. **Findings:** cooldown bypass residue, no failback dwell, incoherent budgets. **AC:** AC11. **Effort:** 3 days. **Risk:** high. **Dependencies:** T34, T35. **Contracts:** C12. **Parallel:** after T34/T35; T38 may overlap.
**Files:** `live.py`/`feed_supervisor.py`, `brokers.py` (breaker state), `config.py` (C12 values).
**Problem/change:** Per broker×capability breaker with escalating cooldown (Phase 0 live-path escalation generalized), half-open probe (single trial subscription; readmit on first ticks), primary failback only after dwell-stable probe, C12 defaults applied and coherence-validated at boot.
**Tests/acceptance:** FakeClock coherence suite: silent-upstream simulation yields ≤1 switch per genuine drop, no loop over 10 simulated minutes, recovery <10s after first tick post-probe; one-instrument silence never switches brokers (freshness ≠ liveness). **Integration:** A5 reviews breaker interaction with kill-switch semantics (distinct signals documented).

### T38. Readiness semantics, bulkheads completion, observability
**Owner:** A9. **Findings:** readiness, metrics, executor coupling residue. **AC:** AC12. **Effort:** 3 days. **Risk:** medium. **Dependencies:** T33. **Contracts:** C11 (health fields additive). **Parallel:** with T35/T36 after T33.
**Files:** `routes/health.py`, `app.py` (executors/metrics wiring), `live.py` (tick-age export), `config.py` if needed.
**Problem/change:** `/v1/health.ready` reflects supervisor state (READY/DEGRADED-in-grace = ready; NO_FEED beyond grace/HALTED = not ready) while liveness stays process-up. Labeled metrics: feed-state gauge, per-broker tick-age gauge, switch-duration histogram, halted duration, reconnect attempts by (broker, reason). History bulkhead (Phase 0) verified under load; quotes/chains pools separated if saturation test demands.
**Tests/acceptance:** health-semantics tests per state; bulkhead test (history stays 200 while live switches saturate main pool with blocking fake subscribes); metrics presence/cardinality tests. **Integration:** A7 notified of additive health fields; A8 verifies no client breakage.

### T39. Chaos, soak and recorded-session evidence
**Owner:** A9 with A6 (fixtures) and A8 (verdict). **Findings:** insufficient supervisor chaos testing. **AC:** AC11, AC12. **Effort:** 4 days + session window. **Risk:** high. **Dependencies:** T37, T38. **Contracts:** C11, C12. **Parallel:** harness work parallel from T36; live-session evidence is externally blocked on operator authorization (like 0008 T28).
**Files:** `gateway/tests/load_harness.py` (socket-kill/stale/slow-subscribe injections), **new** `gateway/tests/test_live_soak.py`, recorded-session fixtures under A6-owned path.
**Problem/change:** Extend the harness with realistic connection failures (kill socket mid-burst, blackhole pings, slow subscribe, token-refresh failure) and recorded-session replay (unmodified captures, hash-pinned). Define the 30-minute MCX acceptance run: injected dhan drop mid-session ⇒ no halted broadcast while clients connected, ≤1 switch, gap events emitted, fresh ticks <10s after drop, `/v1/history` stays 200, `live_switches_total` flat in steady state.
**Tests/acceptance:** CI-safe chaos suite green; recorded replay deterministic; live 30-min session evidence packet (transition logs, metrics export, switch counter) reviewed by A8. **Integration:** A6 owns fixture provenance; A8 owns the verdict — unit tests alone never mark this task VERIFIED.

### T40. Programme integration and production-readiness gate
**Owner:** A0 (integrates), A8 (verifies), A9 (evidence). **Findings:** all. **AC:** AC09–AC12. **Effort:** 2 days + gate runs. **Risk:** high. **Dependencies:** T39, programme gates T26–T28 awareness. **Contracts:** C11, C12. **Parallel:** final task.
**Files:** this workstream's registry entries in 0008 (A0), evidence packet.
**Problem/change:** Fold T31–T39 into the 0008 registry with lease handoffs, run affected consumer checks (backtest/paper/live paths per 0008 T26–T28 suites), and issue the gateway readiness verdict. Production-ready requires T39's live-session packet plus A8 sign-off; any missing evidence keeps the verdict at NOT QUALIFIED with reasons, never a pass by default.
**Tests/acceptance:** integrated suites (gateway, brokers, interfaces smoke, vibe backend/foreground contract tests touching gateway health), rollback verified (previous gateway build restarts cleanly against same config/data).

## 7. Acceptance criteria (proposed additions to 0008 ACs)

- **AC09** Single-owner feed state: every client-visible transition is emitted by the supervisor FSM; deterministic transition tests pass; no other component broadcasts feed state.
- **AC10** Socket budget + fencing: provider connection limits never exceeded under reconnect storms (instrumented fake sockets); superseded-generation callbacks are dropped and counted, never published.
- **AC11** Timing coherence: under simulated silent upstream, ≤1 switch per genuine drop, no switch loop over 10 simulated minutes, halt only after sustained `halt_after_seconds`, recovery <10s after first post-drop tick; one silent instrument never triggers a switch.
- **AC12** Operational readiness: `/v1/history` stays available during switch storms (bulkhead test); `/v1/health` readiness reflects feed state; one structured log line per transition; 30-min MCX session with injected failure meets the T39 packet criteria.

## 8. Integration with the wider programme

- T31 depends on 0008 T00's rebaseline enumeration (Phase 0 diff is part of the baseline) and lands before T01 contract freeze completes for C11/C12 review by A0.
- A9 work must not break: canonical backtest (replay package untouched), paper trading (broker adapters' non-stream surface untouched), live execution (orders/portfolio adapters untouched except stream lifecycle in T36, leased and A5-reviewed).
- Gateway readiness is an input to 0008 T28 (live qualification), not a substitute: T28 still requires execution-side evidence. Conversely T39's live session needs operator authorization handled like T28's.
- Registry fold-in: A0 assigns branch/worktree, leases (§5) and statuses for T31–T40 in the 0008 ledger at approval; this document's estimates are planning inputs, not statuses.

## 9. Open decisions (record at T32)

1. HA posture: remain single-process (recommended for this workstream) vs design active-passive fencing now.
2. Dhan order-stream sockets in gateway-only mode: disable to bank budget (A5 concurrence)?
3. Stale threshold default under C12: 30s budget vs retaining 15s with baseline grace (data: MCX tick cadence per instrument class from A1).
4. Upstox connection limit figure (confirm from provider docs at T35; do not assume Dhan's 5).
