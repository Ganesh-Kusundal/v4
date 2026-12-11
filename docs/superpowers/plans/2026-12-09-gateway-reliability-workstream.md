# TradeX Gateway Live-Feed Reliability Workstream (Agent 9)

**Date:** 2026-12-09 (rev 2, same day — status re-derived from the tree, not from rev 1)
**Status:** ACTIVE. Folded into spec 0008 by A0 (roster §8, contracts C11/C12 §5, tasks §9, acceptance §11) and into the execution ledger `docs/architecture-review/2026-12-09-blueprint-task-ledger.md` §16. T33–T34 are landed on `main`; **T32 is complete**, its reopen has been reviewed by A8; **T35–T40 have no A8 verdict yet, though seven commits naming T35 to T39 landed on `main` on 2026-12-10 (`7433d7ce` to `bea79115`, 11:59 to 12:37 IST), unreviewed and not advanced in the ledger; their NOT STARTED cards below remain the 2026-12-09 planning claims**. **No task below is READY until its dependencies, leases and evidence exist**; a card's `Status` here is a planning claim, the verdict stamps below are pointers to ledger §19 and are not status advances, and only the ledger advances a status.
**Goal:** Make the gateway live feed a production-grade, single-owner supervised system: explicit feed state machine, budgeted and fenced broker sockets, coherent timing budgets, honest readiness, and chaos/soak evidence — without replacing the existing LiveHub, broker adapters, routing, or client backpressure where they are correct.
**Architecture:** `FeedSupervisor (actor, sole owner of feed state/broker selection) → ConnectionManager (socket budget + generations) → Broker Connector Workers (all network I/O) → Broker WebSocket Adapters (existing Dhan/Upstox streams)`. Events flow up; commands flow down; no supervisor lock is ever held across network operations. Migration is strangler-style: contracts + characterization first, FSM extraction second, actor/budget third.
**Spec:** `docs/specs/0008-tradex-convergence-execution-blueprint.md` (programme, agents A0–A9 after the fold-in below, tasks T00–T31 plus this lane's T32–T40, contracts C01–C12, acceptance AC01–AC14) and `docs/architecture-review/2026-12-09-gateway-live-feed-architecture-review.md` (incident evidence and gap analysis). This document adds Agent 9, contracts C11–C12, acceptance AC11–AC14, and tasks T32–T40.

**Identifier collision, resolved at fold-in (2026-12-09).** Rev 1 claimed `T31` and `AC09`/`AC10` for this lane. All three are already in use by 0008 with different meanings — 0008 `T31` is *Anchor the runtime root* (A0), `AC09` is the Vibe-consumer journey, `AC10` is live-workload isolation — and 0008 `C11`/`C12` are free, so those stand. Mapping applied, chosen so the commits already in git history (`T33`, `T34`) keep their meaning:

| Rev 1 id | Meaning | Rev 2 id | Why |
|---|---|---|---|
| T31 | Freeze Phase 0 baseline | **retired → `G0`** | The work completed and was committed (`bfc2e9da`, `372adbaf`); it is pre-workstream baseline, not a lane task, and 0008 owns `T31`. |
| T32…T40 | C11/C12 → programme gate | **unchanged** | Free in 0008, and already cited in `test_timing_coherence.py` and the `T33`/`T34` commit messages. |
| AC09 | Single-owner feed state | **AC11** | 0008 AC09 is the Vibe journey. |
| AC10 | Socket budget + fencing | **AC12** | 0008 AC10 is live-workload isolation. |
| AC11, AC12 | Timing coherence, operational readiness | **AC13, AC14** | Shifted with the pair to keep the ordering. |

Every `AC09`–`AC12` reference rev 1 used is rewritten to its AC11–AC14 successor throughout this file; §7 carries the final text. No source file or test cites an AC id from this lane, so the rename is documentation-only.

> For future agentic workers: read the 0008 global constraints, C11/C12 below, your task card and your ownership lease before coding. Test-first, independent A8 verification, no self-approval. Nothing here authorizes broker connections beyond the existing read-only gateway session, service restarts, or commits (A0 integration only).

## 1. Global constraints (inherited + workstream-specific)

Inherited from 0008 §1, unchanged. Additionally:

* The gateway stays **data-only**. This workstream never adds order placement, mandate, or execution semantics to the gateway; A5's kill switch / halt semantics are a different `halted` and must never be conflated with feed `HALTED` (see C11).
* Client wire contract is preserved: `/v1/stream` ops (`ack`, `quote`, `depth`, `status`, `gap`, `error`), `/v1/quote/*`, `/v1/history/*`, `/v1/health`, `/v1/brokers` shapes stay additive-only. The AMT scalper and BFF consume these; a breaking change requires an A7-coordinated revision.
* No fabricated market observations anywhere in tests: recorded sessions are unmodified captures with hashes (A6 provenance rules from 0008 apply). Simulated broker failures are injections around real code paths, never invented ticks presented as data.
* Upstream socket limits are hard constraints, not tuning targets: Dhan ≤5 WS connections per account (exceeding drops the first socket, code 805), ≤100 instruments per subscribe message, server ping 10s with close after >40s pong silence.
* Missing evidence blocks qualification. A workstream task whose acceptance needs a live session cannot be marked VERIFIED on unit tests alone (see T39/T40).
* Single-process gateway remains the deployment shape for this workstream (rationale in 0008/review: per-process limiters). HA/active-passive is an explicit open decision (§9), not assumed.

## 2. Landed baseline (re-verified against the tree, 2026-12-09 22:5x IST)

Rev 1 recorded Phase 0 as *present but uncommitted*, with the full suite unrun. That is now superseded: the mitigation set is committed on `main` and the whole gateway suite passes.

**Commits.** `bfc2e9da` Phase 0 anti-thrash supervisor, halt grace, structured transitions · `372adbaf` C12 timing coherence validation · `d21619e0` (T33) explicit `FeedState` FSM as single transition authority · `cc5659c0` (T34) actor-based `FeedSupervisor` owns transitions.

**Measured.** `gateway/tests` — **514 passed** in 44.9s against the live tree (`.venv/bin/python -m pytest gateway/tests -q`). No failures to attribute, so the repo's in-place pre-existing-failure comparison was not needed. Re-measured after T32's reopen landed: **526 passed** in 23.3s, the +12 being T32's own tests and no other file moving.

Each Phase 0 mitigation, re-grepped rather than re-read from rev 1:

| Mitigation | Present | Anchor verified in tree |
|---|---|---|
| Health-gated `_other_broker` re-selection | yes | `live.py:781-790` skips `not health.available("live")` |
| Escalating live cooldown 15→30→60→120s | yes | `live.py:674-683` `_record_live_failure` |
| Freshness baseline reset on switch | yes | `live.py:844-853` post-switch reset; `_prune_state` at `live.py:617-631`, called from `_rebalance` at `live.py:751` |
| Escalating switch backoff 10/20/40/60s, reset on fresh ticks | yes | `live.py:668-672` `_switch_delay` over the C12 ladder, `_leave_no_feed` zeroes `_switch_level` |
| Halt grace (`GATEWAY_HALT_AFTER_SECONDS`), degraded serving, `halted_for_s` | yes | `config.py:93,137`, `live.py:726-739` `_enter_no_feed` |
| `live_halted_total` counter on leaving halted | yes | `live.py:741-745` |
| Structured `live_state_change` log (state/broker/reason/stale/halted_for_s/ts) | yes | `live.py:685-695` `_log_transition` |
| WS ping 10s/10s, pinned centrally | yes | `brokers/src/tradex_brokers/common/ws_shared.py:22-23`, applied in `default_ws_factory` for every broker socket |
| Dedicated history executor | yes | `app.py`, `routes/deps.py`, `routes/history.py` |
| Regression harness (FakeClock supervisor tests) | yes | `gateway/tests/test_live_stability.py` |
| Full gateway suite green with the baseline | **yes — now measured** | 514 passed at the Phase 0 check; 526 after T32's remainder |
| Running gateway serves this code | **not verified this pass** | operator action, unchanged from rev 1; belongs to T40's evidence packet, not to a unit claim |

No later task reimplements a Phase 0 item; T35+ refactor *around* these under characterization tests.

### 2a. What rev 1 could not know: the real state of T32, T33, T34

Rev 1 listed all tasks PLANNED. Three have since landed, and two landed **partially** — the open half is now backlog, not history:

- **T33 — complete.** `FeedState` (`live.py:211`), the `_CLIENT_STATE` map (`live.py:226-233`), and `_set_feed_state` (`live.py:697-720`) as the only broadcast site. `gateway/tests/test_live_fsm.py` covers the table.
- **T34 — partial.** `feed_supervisor.py` serializes rebalance and the monitor cycle onto one thread (96 lines, `gateway/tests/test_live_actor.py`). Its own docstring states the remainder: *"Connector I/O still happens inside the hub's rebalance implementation on this thread for now."* Verified: `_switch_lock` is still taken across `old_feed.stop()` and the subscribe sync at `live.py:812` and `live.py:872`. The **state** lock `_lock` is correctly never held across I/O (`live.py:813-820`), so the incident's blocking shape is reduced but not removed — a client `subscribe` still blocks for the whole switch, because it waits on the actor's future. Closing this is a named half of T36, not an assumption inside T34.
- **T32 — complete; this pass closed its reopen.** The gateway rows of the C12 table are now one env-configurable set: `switch_delays_seconds`, `breaker_base_cooldown_seconds`, `breaker_max_cooldown_seconds` joined the existing `stale_after_seconds`/`halt_after_seconds` at `config.py:92-101`, `_SWITCH_DELAYS` was deleted from `live.py`, and both `_switch_delay` and `_record_live_failure` read the table (behaviour identical at defaults; `test_live_stability.py` proves they follow *configured* values, not shipped ones). Twelve new tests, 514 → **526 passed**. The sixth row — broker reconnect backoff — was **deliberately not** moved; see §6 T32 for the three deviations from this card's original wording.

### 2b. Two new findings from this pass, absent from the review

These came out of grepping for the symbols the plan assumes exist. Both change task scope, so they are recorded before any writer starts.

- **G14 — option-greeks subscription binds nothing.** `live.py:102-103` gates on `callable(getattr(self.broker, "subscribe_option_greeks", None))`, and no adapter in `brokers/src/tradex_brokers/` defines that method — only the fake in `gateway/tests/test_stream_greeks_bars.py:28` does. Against a real broker `sync_option_greeks` returns without subscribing, `supports_option_greeks()` is false, yet the hub still records the client's greeks keys in `_wanted()`. Consequences: greeks must count as **zero** sockets in the T35 budget (not one per stream kind); C11's *subscription health* must distinguish "requested" from "bound", or a client can hold a subscription the supervisor believes is live; and T39's "no unexplained switching" run must not treat a greeks-only window as a silent feed. Routed to T35 (budget accounting) and T37 (subscription health semantics), with the wire behaviour left additive.
- **G15 — the Dhan order socket is lazy, so the rev-1 budget decision was framed wrong.** `DhanOrderStreamBackend` is constructed only on demand (`brokers/src/tradex_brokers/dhan/client.py:443-445`), and the gateway never calls `subscribe_orders` — `live.py` uses only `subscribe_quotes`, `subscribe_depth`/`subscribe_depth_30`. A gateway-only process therefore holds at most two Dhan sockets per account, not three-plus. The interesting constraint is the opposite one: a co-located runtime process *does* open the order socket on the same account, so the budget that matters is **per account across processes**, which a single-process in-memory registry cannot see. T35 must state the cross-process assumption explicitly instead of silently under-counting; §10 decision 2 is re-framed accordingly.

## 3. Findings → task map

Every review finding is mapped, with the landed half marked so no writer redoes it. `Status` is the tree state, verified by grep above; `Open` names where the remainder now lives.

| # | Review finding | Task(s) | Status | Open |
|---|---|---|---|---|
| G1 | Implicit feed state ownership; multiple transition owners (`_rebalance`, recursive `_switch_to`, `_monitor_cycle`) | T33, T34 | **closed by `d21619e0`** | — |
| G2 | Supervisor locks held across broker I/O (`_switch_lock` spans subscribe) | T34 → **T36** | partial | `live.py:812,872` still hold `_switch_lock` across stop+sync; actor thread performs I/O |
| G3 | Inconsistent timeout/retry budgets (ping 20+20 vs stale 15s vs flat reconnect 5s×10) | T32 (C12), T37 | gateway rows **closed** | `stale`/`halt`/`switch_delays`/`breaker_base`/`breaker_max` are one config table; `WS_RETRY_CONFIG` remains a broker-layer constant by design (T36) |
| G4 | Cooldown bypass during broker selection | G0, T37 | **closed by `bfc2e9da`** | durable breaker in T37 |
| G5 | Stale timestamps surviving switches | G0, T35 | mitigated | no *connection* generation fencing; note `generation` is **not** an unused word — it is the auth mint gate at `brokers/common/token_lifecycle.py:238`, see T35 |
| G6 | Instant halt on dual failure | G0, T33 | **closed** | — |
| G7 | Dhan connection-limit exposure (≤5/account, 805 cascade, churn) | T35, T36 | open | no registry, no close-before-open, per-account cross-process count unknown (G15) |
| G8 | No connection generation fencing (superseded-socket callbacks) | T35 | open | fences today are `broker == active` only |
| G9 | Shared REST executor saturation coupling history to live storms | G0, T38 | mitigated | quotes/chains pools unseparated; no saturation test |
| G10 | Incorrect readiness (`any broker booted`) | T38 | open | `routes/health.py:23-25` — `ready` never consults `hub.status()` |
| G11 | Insufficient metrics (counters only) | T38 | partial | `live_switches_total`, `live_halted_total` exist; no tick-age gauge, switch-duration histogram, labelled feed state |
| G12 | No failback dwell (primary re-selected on cooldown expiry alone) | T37 | open | — |
| G13 | Insufficient supervisor chaos testing | T39 | open | `load_harness.py` injects method-level failures only (`ChaosBroker._maybe_fail`); no socket kill, blackhole ping, slow subscribe, or soak gate |
| G14 | Option-greeks subscription binds nothing (§2b) | T35, T37 | **new this pass** | budget accounting + subscription-health semantics |
| G15 | Socket budget is per account across processes, not per gateway process (§2b) | T35, T40 | **new this pass** | registry scope must be stated, not assumed |
| G16 | One-instrument silence treated as feed failure | T32 (C11), T37, T39 | open as a *guard*, not a defect | the all-stale rule is correct today; T37/T39 must keep per-instrument staleness distinct |

Existing programme findings touched: F16 (liveness/watchdog boundary with runtime `feed_monitor` — A5 owns runtime liveness, A9 owns gateway feed supervision; interface in C11) and F19 (parity/test honesty — A6/A8 gates). Cross-lane edge: 0008 **T19** (`OrderStreamWatchdog`, A5, IMPLEMENTED in the ledger) has no production `reset()` caller precisely because the reconnect path sits in the adapters this lane leases — see T36.

## 4. Contracts C11/C12 (ratified into 0008 §5 by A0; this section is the normative text)

### C11. Feed state, events and socket budget

- `FeedState`: `INIT | CONNECTING | READY | DEGRADED | SWITCHING | NO_FEED | HALTED`. Exactly one owner (FeedSupervisor). `HALTED` only from `NO_FEED` after `halt_after_seconds`. Client-visible `status.state` values today (`ready|degraded|switching|halted`) map: READY→ready, DEGRADED/NO_FEED→degraded, SWITCHING→switching, HALTED→halted. No new client op is introduced by Part A tasks.
- Supervisor events (internal, versioned): `ClientSubscribed`, `ClientUnsubscribed`, `SocketUp{broker,kind,generation}`, `SocketDown{broker,kind,generation,reason}`, `FirstTick{broker,instrument,generation}`, `Tick{broker,instrument,generation,received_at}`, `StaleWindowElapsed`, `CooldownExpired{broker,capability}`, `HalfOpenProbeResult`. Connector workers translate adapter callbacks into events carrying `(broker, kind, generation)`; the supervisor drops any event whose generation is not current for that (broker, kind) — fencing rule, tested at T35.
- Socket budget (hard): live upstream sockets ≤ provider limit **per broker account** (Dhan 5 total across order/market/depth kinds; Upstox per its documented limit — still unconfirmed, §10.4). `ConnectionManager` owns the registry; open requires a free slot; reconnect is close-before-open with a settle, so the instantaneous count never exceeds budget. Two amendments from §2b: the gateway never opens the Dhan order stream (`dhan/client.py:443` is lazy and `live.py` calls only quotes/depth), so the live risk is not gateway self-starvation but a **co-located runtime process sharing the same account**, which one in-process registry cannot see — the registry must publish its own count and declare its scope; and **option-greeks binds no socket** (no adapter implements `subscribe_option_greeks`), so greeks enters the budget as zero, not as a fourth kind.
- Separation of concerns (normative): *socket liveness* (ping/pong + recv errors, broker layer), *broker health* (per-capability cooldown bookkeeping), *subscription health* (subscribed set acked/replayed), *instrument freshness* (per-instrument last-tick age vs `stale_after_seconds`). Broker switching may only be triggered by socket/broker-level signals or all-instruments-stale; a single instrument's silence degrades that instrument only. Subscription health must further distinguish **requested** from **bound**: a client holding a greeks key that no adapter subscribed to is not evidence of feed liveness.

### C12. Timing budget

One reviewed table, env-configurable (`GATEWAY_*`), validated as a coherent set:

| Budget | Proposed value | Rationale | In the tree today |
|---|---|---|---|
| WS ping interval / timeout | 10s / 10s | Matches Dhan server ping 10s; detect ≤20s | **yes**, but a module constant `ws_shared.py:22-23`, not config |
| Broker reconnect backoff | 1s→2s→5s→10s… cap 30s, jitter, grace-reset | Replaces flat 5s×10 | **no** — `retry_config.py:18-20` is flat 5s for 10 attempts, ceiling 300s (T36) |
| Supervisor stale threshold | 30s default (per-feed tunable) | ≥2× worst dead-socket detection | **partly** — config exists, default is still 15.0s (§10.3) |
| Switch backoff | 10/20/40/60s escalating, reset on fresh ticks | Anti-thrash | **yes** — `config.py:99` `switch_delays_seconds`, `GATEWAY_SWITCH_DELAYS_SECONDS` (closed at T32; the `live.py` constant is gone) |
| Breaker cooldown | 15/30/60/120s escalating, half-open probe | Escalation | **config half closed** — `config.py:100-101` base/cap, `GATEWAY_BREAKER_*_COOLDOWN_SECONDS`; the doubling still derives in `live.py:674-683`, and the *live* breaker still has no probe (`BrokerHealth` re-admits at `cooldown_until`) although the REST path has one at `resilience.py:234` (T37) |
| Halt after | 60s sustained NO_FEED | Transient double-failure ≠ halted | **yes** — `config.py:93` |

Validation: a coherence test asserts the ordering invariants so future edits cannot silently reintroduce timescale incoherence. **Rev 2's list of four was written without checking it against the shipped defaults, and one of them cannot hold**: `halt_after > max cooldown` is false at 60s/120s, and `ping_timeout <= stale_after/2` is false at 10s/15s. What landed instead, and why, is in the T32 card; the two remaining claims live in `test_timing_coherence.py::test_shipped_budget_is_coherent_across_the_layers`, over the table the gateway actually boots with.

## 5. Ownership, leases and shared contracts

| Agent | Gateway-reliability responsibility | Boundary |
|---|---|---|
| **A9** | `gateway/src/tradex_gateway/live.py`, `feed_supervisor.py` (landed at T34), `connection_manager.py` **(new, T35)**, `config.py` (gateway timing knobs), `routes/health.py` readiness, `routes/deps.py` executors, `brokers/src/tradex_brokers/common/ws_reconnect.py`, `common/ws_shared.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py` (stream lifecycle only) | Exclusive writer for the gateway live path. No execution/order semantics. |
| A1 (market data) | Reviews C11 freshness semantics + history separation; owns lake/history data contracts | A9 does not change history payloads; A1 does not edit supervisor files. |
| A5 (risk/execution safety) | Concurs on feed-HALTED vs kill-switch semantics, the per-account socket scope (G15), the runtime `feed_monitor` interface, and grants T36 the `startup.py` handoff for the watchdog reset | A9 never writes `runtime/feed_monitor.py` or execution paths. |
| A6 (replay/parity) | Recorded-session fixture provenance/format for T39; parity regression ownership | A9 consumes fixtures; A6 owns capture integrity. |
| A8 (independent QA) | Acceptance files AC11–AC14, chaos gate verdicts; never edits implementer assertions | Separate test files per 0008 §8. |
| A0 | Lease approval, C11/C12 contract sign-off, integration, programme registry fold-in | Existing authority. |
| A7 (transport) | BFF `coreClient.ts` gateway-health consumption if readiness shape changes | Additive-only health fields; A9 notifies, A7 migrates. |

Current lease state, after the T33/T34 landing: `live.py` is A9 and **must stay single-writer** — the lane split in §5.1 (T35 feed construction, T38 status export) is the only sanctioned concurrency and neither side may move a transition; `config.py` A9 T32 then T37; `brokers/.../ws_streams.py` A9 T36 only (no concurrent A1 edits); `routes/health.py` and `routes/metrics.py` A9 T38; `gateway/tests/load_harness.py` A9 T39 with an A6 fixture lease. `runtime/src/tradex_runtime/startup.py` stays A5 — T36 requests a handoff rather than editing it. No other agent edits these paths during the workstream.

### 5.1 Dependency graph and dispatch plan (current tree)

```
G0 baseline (committed bfc2e9da, 372adbaf)
  └─ T32 C12 budget table .......... LANDED (reopen closed in the tree, uncommitted)
       └─ T33 feed FSM ............. LANDED d21619e0 — closed
            ├─ T34 actor supervisor  LANDED cc5659c0 — partial, I/O remainder → T36
            │    └─ T35 ConnectionManager + generations ..... NOT STARTED
            │         └─ T36 connector workers + budgets .... NOT STARTED
            │              └─ T37 breaker + probe + dwell ... NOT STARTED
            └─ T38 readiness + metrics + bulkheads .......... NOT STARTED
                 (needs only T33, so it is open now)
                 T37 + T38 ──► T39 chaos, soak, 30-min MCX ──► T40 programme gate
```

Two lanes are genuinely independent and can run in parallel **today**, on disjoint files:

- **Lane α — T38** (`routes/health.py`, `routes/metrics.py`, `app.py`, tick-age export in `live.py`). Touches none of T35's new files.
- **Lane β — T35** (`connection_manager.py` new, feed construction in `live.py`).

Both touch `live.py`, so the lease rule is: T38 edits only the status/metric *export* surface, T35 only the feed *construction* path, and neither moves a transition. T32's reopen landed first, as planned, because T37 and T36 both consume the table. T36 → T37 is strictly serial. A8 writes the acceptance files in §8 alongside their task and executes them at the gate, never in the implementer's file.

## 6. Task registry

Estimates are focused engineer-days. `Status` is measured against the tree (§2), not asserted by a card.

### G0. Freeze the Phase 0 baseline (was rev 1 "T31" — retired id)
**Status: DONE, committed `bfc2e9da` + `372adbaf`. A8 reviewed: APPROVE, G0 Phase 0 (ledger §19).** No card remains. Recorded so the id is not reused by another lane and so the four commits above are attributable to this workstream. The one unfinished half of rev 1's T31 — restarting the running gateway onto baseline code — moves to T40's evidence packet, since it is an operator action and not something a test can attest.

### T32. Publish C11/C12 contracts and the timing budget
**Owner:** A9, approved by A0; A1/A5/A6/A8 review. **Findings:** G3, G16. **AC:** AC11, AC13. **Effort:** 2 days. **Risk:** high. **Dependencies:** G0. **Contracts:** C11, C12. **Parallel:** foundation gate for T33–T38.
**Status: DONE. A8 reviewed and A0 verified: APPROVE WITH FINDINGS; the five `config.py` guards stand structurally verified rather than mutation-proved (ledger §19).** The gateway half of the C12 table is one reviewed, env-readable set with shape guards that hold for *every* config, and the hub reads it instead of constants. Twelve tests added, each seen red before implementation; 526 passed.

**Three deviations from this card's rev-2 wording, recorded rather than silently changed:**
1. **`halt_after > max breaker cooldown` is not enforced, at boot or in a test.** It is false at the shipped defaults (60s vs 120s), and the ordering is correct as shipped: HALTED is a client-visible degradation, a cooldown is a broker bench expiry. Enforcing it would have pushed the shipped Phase 0 grace past 120s — a behaviour change to a mitigation G0 froze. This is a **contract amendment to C12**, not an omission.
2. **Cross-layer ordering is asserted over production defaults, not rejected at boot.** `ping + timeout <= 2 × stale` and `switch_delay[0] >= stale / 3` hold for the boot table, but a boot-time rejection would break every harness config (`gateway_support.gateway_config` builds a deliberate 3600s stale window so tests step without sleeping). Per-knob guards *are* boot-rejected: empty ladder, non-positive entry, descending ladder, non-positive base, cap below base — each names the offending `GATEWAY_*` variable. Note the rev-2 wording `ping_timeout <= stale_after / 2` cannot hold at all (10s vs 15s); the invariant the tree actually encodes is on the *detection round trip* (20s) against twice the window.
3. **The reconnect ladder was NOT moved into `GatewayConfig`.** The rev-2 card asked for it. `WS_RETRY_CONFIG` is owned by `brokers/`, and copying a broker timer into gateway config creates the second copy of a timer that the review named as the root cause. It stays a **T36** change in `brokers/src/tradex_brokers/common/retry_config.py:18-20`, where one edit moves every adapter that shares it.

**Files:** `gateway/src/tradex_gateway/config.py` (three rows + `_as_float_ladder` + five guards), `live.py` (constant deleted, two methods read config).
**Tests/acceptance:** `test_timing_coherence.py` (10 cases) and `test_live_stability.py` (2 cases). A bad table refuses to boot and names the offending pair; a partial environment does not zero a rung; an unparseable ladder degrades whole.

### T33. Extract the explicit feed FSM (characterization-preserving)
**Owner:** A9. **Findings:** G1, G6. **AC:** AC11. **Effort:** 3 days. **Dependencies:** T32. **Contracts:** C11.
**Status: DONE, committed `d21619e0`. A8 reviewed and A0 verified: APPROVE WITH FINDINGS, two bypasses of single authority and no edge table (ledger §19, row 29).** `FeedState` + `_CLIENT_STATE` + `_set_feed_state` as the single broadcast site; `test_live_fsm.py` pins the table. No further work — do not reopen. Characterization value for later tasks: `test_live_stability.py`, `test_live_failover.py` and `test_live.py` must stay green across T34–T38 without edited assertions.

### T34. Actor-based single-owner supervisor; no locks across I/O
**Owner:** A9. **Findings:** G1, G2. **AC:** AC11. **Effort:** 4 days. **Dependencies:** T33. **Contracts:** C11.
**Status: PARTIAL, remainder reassigned to T36 rather than reopening this card, because the fix requires the connector workers that do not exist yet. A8 reviewed and A0 verified: REJECT, AC11 is not met; the two must-fix items are the bootstrap rebalance hole in `_supervisor_rebalance` and the success-shaped ack on a failed switch (ledger §19).** Landed (`cc5659c0`): one thread runs rebalance and the monitor cycle; the state lock is never held across I/O; `test_live_actor.py` covers it. **Remaining, and it is the substance of the finding:** the actor thread still performs broker I/O itself, and `_switch_lock` is still held across `old_feed.stop()` plus the subscribe sync (`live.py:812`, `live.py:872`), so a client `subscribe` blocks for the full switch. Splitting that is T36.
**Files:** `feed_supervisor.py`, `live.py`.
**Tests/acceptance:** landed — concurrent subscribe/unsubscribe storm, consistent state, FakeClock suite green.

### T35. ConnectionManager: socket budgets and generation fencing
**Owner:** A9 (A5 concurrence on order-stream budget). **Findings:** G5, G8, **G14, G15**. **AC:** AC12. **Effort:** 4 days. **Risk:** high. **Dependencies:** T32 (design), T34 (integration). **Contracts:** C11 budget. **Parallel:** design parallel with T36; integration after.
**Status: NOT STARTED — ready to dispatch, and rev 2's absence check was wrong.** There is no `connection_manager.py` and no connection-generation fence, but `generation` is **already load-bearing vocabulary in this repo**: `brokers/src/tradex_brokers/common/token_lifecycle.py:238` declares `generation: int` as the mint gate (generation-aware mode at `:195` and `:459`), and `gateway/src/tradex_gateway/brokers.py:108,257` use the word for token generation. A grep for `generation` therefore returns hits and proves nothing. Two consequences: **reuse** the existing generation idiom instead of inventing a second one, and call the socket fence something distinct (`conn_generation`), or a reviewer six months from now will read auth-mint staleness as socket staleness.
**Files:** `gateway/src/tradex_gateway/connection_manager.py` **(new)**, `live.py` (feed construction), `brokers.py` (runtime inventory).
**Problem/change:** Central registry of upstream sockets keyed `(broker, kind, generation, opened_at)`; hard per-provider budget; close-before-open reconnect; every adapter callback carries a generation and the hub drops superseded ones. Two corrections this pass forces on the design: **greeks binds no socket** (G14), so it must enter the budget as zero and not as a fourth kind; and the limit that actually binds is **per account across processes** (G15) — a co-located runtime opens the Dhan order socket on the same credentials, so the registry must state its scope and expose its count in `/v1/health` rather than assume it owns the whole account.
**Tests/acceptance:** open rejected at the limit; instantaneous count never exceeds it under reconnect; a delayed tick from generation N−1 after a switch is dropped and counted, never published; duplicate-connection test under reconnect storm; greeks-only subscription windows consume zero budget.

### T36. Connector workers and per-stream lifecycle
**Owner:** A9. **Findings:** **G2 (T34 remainder)**, G7, G13-adjacent. **AC:** AC11, AC12. **Effort:** 4 days. **Risk:** high. **Dependencies:** T34, T35. **Contracts:** C11 events, C12's reconnect row *as cited by* the contract but owned in `brokers/` (T32 deviation 3). **Parallel:** after T35 lands; A1 reviews market-data stream semantics.
**Status: NOT STARTED.** This card now carries two explicit debts: delete `_switch_lock`-across-I/O left open by T34, and honour the **existing broker-layer contract** that reconnect "retries indefinitely" with a delay ceiling (`ws_reconnect.py` docstring cites AC-12/3b) — the reconnect ladder, which T32 deliberately left in `brokers/` rather than mirroring into `GatewayConfig` (§6 T32 deviation 3) — changes the *cadence* of `WS_RETRY_CONFIG` (`common/retry_config.py:18-20`) from flat 5s×10/300s to 1→2→5→10 capped 30s with jitter, and never the no-give-up property, or `brokers/tests` will legitimately fail.
**Handoff inbound:** 0008 T19's ledger entry records that `OrderStreamWatchdog.reset()` has no production caller because the order-stream reconnect path lives in the adapters this card edits. T36 must wire that reset on reconnect, or say why not — otherwise A5's T19 stays "implemented, not qualified" for a reason owned by this lane.
**Files:** `brokers/src/tradex_brokers/common/ws_reconnect.py`, `common/ws_shared.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py` — **lifecycle only, parsing untouched**; `runtime/src/tradex_runtime/startup.py` is A5's file and needs a lease handoff, not an edit.
**Tests/acceptance:** fake-socket drop storm (attempts within backoff+jitter bounds, resubscribe replays the exact live set, no duplicate socket per stream); a depth-socket death does not restart the market subscription; existing broker WS suites green.

### T37. Circuit breaker, failback dwell and timing retune
**Owner:** A9. **Findings:** G3, G4, G12, G14, G16. **AC:** AC13. **Effort:** 3 days. **Risk:** high. **Dependencies:** T34, T35, T36. **Contracts:** C12. **Parallel:** T38 may overlap.
**Status: NOT STARTED.** Phase 0's escalation is live-path-only; T32 made its base and cap config (`config.py:100-101`, doubling still derived inline at `live.py:674-683`). **Correction to rev 2's wording, which claimed "no half-open probe anywhere in the tree" — that is false.** `brokers/src/tradex_brokers/common/resilience.py:234` (`CircuitBreaker`, states at `:219`, `half_open_max` at `:231`, transition at `:282`) already ships a CLOSED/OPEN/HALF_OPEN breaker, reached from the REST path via `client_shared`/`provider_client`. What is missing is a probe on the **live-feed** breaker: `gateway/src/tradex_gateway/brokers.py::BrokerHealth` goes OPEN → available straight out of `cooldown_until`, with no trial. And no failback dwell exists anywhere (`dwell` has no match in `gateway/`, `brokers/` or `runtime/`). **T37 therefore reuses or aligns with `resilience.py` rather than writing a second breaker** — inventing a parallel one is the same duplicate-timer mistake this workstream exists to remove.
**Files:** `live.py`/`feed_supervisor.py`, `brokers.py` (breaker state), `config.py` (C12 values from T32).
**Problem/change:** Per broker×capability breaker with escalating cooldown, half-open probe (one trial subscription, readmitted on first ticks), primary failback only after a dwell-stable probe. Add subscription health as a distinct signal (G14): a client may hold a subscription no adapter bound, which must not read as feed liveness.
**Tests/acceptance:** FakeClock coherence suite — simulated silent upstream yields ≤1 switch per genuine drop, no loop over 10 simulated minutes, recovery <10s after first post-probe tick; **one silent instrument never switches brokers**; a greeks-only window never degrades the quote feed.

### T38. Readiness semantics, bulkheads completion, observability
**Owner:** A9. **Findings:** G9, G10, G11. **AC:** AC14. **Effort:** 3 days. **Risk:** medium. **Dependencies:** T33 (done — may start now). **Contracts:** C11 (health fields additive). **Parallel:** with T35/T36.
**Status: NOT STARTED — `routes/health.py:23-25` still computes `ready` as `any(runtime.available ...)` and never reads `hub.status()`.** Only two unlabelled counters exist.
**Files:** `routes/health.py`, `app.py`, `live.py` (tick-age export), `routes/metrics.py`.
**Problem/change:** readiness reflects supervisor state (READY, or DEGRADED/NO_FEED inside grace → ready; HALTED or NO_FEED past grace → not ready) while liveness stays process-up and unauthenticated. Add `feed_state` gauge, per-broker `tick_age_seconds`, `switch_duration` histogram, `halted_seconds_total`, reconnect attempts by `(broker, reason)`. Keep every health field additive; A7 consumes them.
**Tests/acceptance:** one health test per state; bulkhead test proving `/v1/history` stays 200 while blocking fake subscribes saturate the main pool; metrics presence and cardinality tests.

### T39. Chaos, soak and recorded-session evidence
**Owner:** A9 with A6 (fixtures) and A8 (verdict). **Findings:** G13, G16. **AC:** AC13, AC14. **Effort:** 4 days + session window. **Risk:** high. **Dependencies:** T37, T38. **Parallel:** harness work may start at T36.
**Status: NOT STARTED.** `load_harness.py` `ChaosBroker._maybe_fail` raises at method level; there is no socket kill, blackhole ping, slow subscribe or token-refresh failure, and no `test_live_soak.py`.
**Files:** `gateway/tests/load_harness.py`, **new** `gateway/tests/test_live_soak.py`, recorded fixtures under the A6-owned path.
**Problem/change:** Add realistic connection failures and recorded replay (unmodified captures, hash-pinned — A6 provenance, never invented ticks). Define the 30-minute MCX acceptance: injected Dhan drop mid-session ⇒ no `halted` broadcast while clients stay connected, ≤1 switch, gap events emitted, fresh ticks <10s after the drop, `/v1/history` stays 200, `live_switches_total` flat in steady state, and **zero superseded-generation events**.
**Tests/acceptance:** CI-safe chaos suite green; recorded replay deterministic; the live-session evidence packet (transition logs, metrics export, switch counter) reviewed by A8. Unit tests alone never mark this VERIFIED.

### T40. Programme integration and production-readiness gate
**Owner:** A0 (integrates), A8 (verifies), A9 (evidence). **Findings:** all. **AC:** AC11–AC14. **Effort:** 2 days + gate runs. **Risk:** high. **Dependencies:** T39.
**Status: NOT STARTED.** Carries the G0 leftover: restart the gateway onto current code and record steady state.
**Problem/change:** Fold the lane into the 0008 registry with lease handoffs, run the consumer checks that must not break (canonical backtest, paper trading, live execution per 0008 T26–T28), resolve G15's cross-process budget statement, and issue the gateway verdict. Production-ready requires T39's live-session packet plus A8 sign-off; missing evidence yields NOT QUALIFIED with reasons, never a default pass.
**Tests/acceptance:** integrated suites (gateway, brokers, interfaces smoke, vibe contract tests touching gateway health) and a verified rollback (previous build restarts against the same config and data).

## 7. Acceptance criteria (AC11–AC14; numbers after the collision fix in §"Spec")

- **AC11** Single-owner feed state: every client-visible transition is emitted by the supervisor FSM; deterministic transition tests pass; no other component broadcasts feed state; no supervisor lock is held across a broker network call. **Status: partially met** — FSM ownership yes (`d21619e0`), lock-across-I/O no (`live.py:812,872`), closes with T36.
- **AC12** Socket budget + fencing: provider connection limits never exceeded under reconnect storms (instrumented fake sockets), the per-account cross-process assumption is stated and monitored, and superseded-generation callbacks are dropped and counted, never published. **Status: not met** — T35/T36.
- **AC13** Timing coherence: the whole C12 table is config and boot-validated; under simulated silent upstream, ≤1 switch per genuine drop, no switch loop over 10 simulated minutes, halt only after sustained `halt_after_seconds`, recovery <10s after first post-drop tick; one silent instrument never triggers a switch. **Status: partly met** — the timing half closed at T32 (one config table, five boot-rejected shape guards, coherence asserted over the shipped defaults). Of the behavioural clauses, `≤1 switch per genuine drop` and `halt only after the sustained window` are already pinned in `test_live_stability.py`; still open are the 10-simulated-minute no-loop run, the sub-10s recovery bound, and the one-silent-instrument guard — all T37/T39 evidence.
- **AC14** Operational readiness: `/v1/history` stays available during switch storms (bulkhead test); `/v1/health` readiness reflects feed state; one structured log line per transition; the 30-min MCX session with injected failure meets the T39 packet criteria. **Status: not met** — structured transitions yes, readiness and soak evidence no; T38/T39/T40.

## 8. Required acceptance tests, by task

The programme's test list for this lane, mapped to the file that will hold it. Each row must fail before its implementation lands; a test added after the code and passing on first sight is not evidence.

| Required test | Task | File | State |
|---|---|---|---|
| Deterministic supervisor state machine | T33 | `gateway/tests/test_live_fsm.py` | landed |
| Actor single-owner, concurrent subscribe storm | T34 | `gateway/tests/test_live_actor.py` | landed |
| FakeClock timing (stale, backoff, halt grace) | T33/T37 | `gateway/tests/test_live_stability.py` | landed, extend in T37 |
| C12 budget as one config table + coherence | T32 | `gateway/tests/test_timing_coherence.py` | **landed** (10 cases, each guard mutation-tested) |
| Hub reads the table, not constants | T32 | `gateway/tests/test_live_stability.py` | **landed** (2 cases) |
| Broker socket-budget enforcement | T35 | `gateway/tests/test_connection_budget.py` (new) | absent |
| Generation fencing | T35 | `gateway/tests/test_generation_fencing.py` (new) | absent |
| Reconnect storm (adapter cadence, no duplicate socket) | T36 | `brokers/tests/common/test_ws_reconnect_cadence.py` (new) | absent |
| REST bulkhead isolation under switch storm | T38 | `gateway/tests/test_bulkheads.py` (new) | absent |
| Dual-broker outage → NO_FEED → HALTED → recovery | T33/T38 | `gateway/tests/test_live_failover.py` | landed, extend |
| Instrument inactivity ≠ feed failure | T37 | `gateway/tests/test_instrument_inactivity.py` (new) | absent |
| Failback dwell | T37 | `gateway/tests/test_failback_dwell.py` (new) | absent |
| Recorded-session recovery | T39 | `gateway/tests/test_live_soak.py` (new) | absent |
| Chaos: socket kill, blackhole ping, slow subscribe | T39 | `gateway/tests/load_harness.py` | method-failure injection only |

## 9. Integration with the wider programme

- Gateway readiness feeds 0008 T28 (live qualification) and does not substitute for it; T28 still needs execution-side evidence, and T39's live session needs operator authorization handled the same way.
- A9 must not break: canonical backtest (replay package untouched), paper trading (non-stream adapter surface untouched), live execution (order/portfolio adapters untouched except the T36 stream lifecycle, leased and A5-reviewed).
- Inbound dependency this lane owes A5: 0008 T19 shipped `OrderStreamWatchdog.reset()` with no production caller because the order-stream reconnect path sits in the adapters T36 edits. T36 either wires that reset or records why not.
- Outbound notification to A7: T38's health fields are additive only; if the readiness shape changes beyond that, A7 migrates `coreClient.ts` rather than A9 editing it.
- Registry fold-in: A0 records the A9 roster row, the C11/C12 contracts, the AC11–AC14 rows and the lease matrix in 0008, and the live status of T32–T40 in the execution ledger. Estimates here are planning inputs, not statuses.

## 10. Open decisions (record at T32/T35)

1. **HA posture:** remain single-process (recommended for this workstream) vs design active-passive fencing now. Unchanged, and now better informed: G15 shows the binding constraint is per *account*, so active-passive without a shared socket ledger would breach Dhan's 5 before it failed over.
2. **Dhan order-stream budget** — **reframed, not decided, at this pass.** Rev 1 asked "disable the gateway's order stream to bank budget". Verified: the gateway never opens it (`DhanOrderStreamBackend` is lazy, `dhan/client.py:443`, and `live.py` calls only quotes/depth). The live question is instead how the gateway's registry accounts for a *co-located runtime process* holding that socket on the same credentials. T35 states the assumption; A5 concurs.
3. **Stale default under C12:** 30s budget vs keeping 15s with baseline grace. Today's default is 15.0 (`config.py:92`, parsed at `config.py:136`). Needs A1's MCX tick-cadence data before changing; raising it silently trades detection latency for flap resistance. **This is now the live C12 tension, not the missing rows:** the table's own rationale column wants stale ≥ 2× dead-socket detection (20s ⇒ 40s), and 15.0s satisfies only the shipped `ping + timeout <= 2 × stale` reading. T32 left the default alone deliberately.
4. **Upstox connection limit:** still unconfirmed. Do not substitute Dhan's 5. T35 must cite provider documentation in the card, and until it does, the Upstox budget is unenforced and AC12 cannot pass for that broker.
5. **C12 amendment recorded at T32:** `halt_after > max breaker cooldown` is dropped from the contract (false at shipped 60s/120s, and HALTED vs bench expiry are different subjects), and the reconnect ladder stays broker-layer config rather than mirroring into `GatewayConfig`. Full wording in §6 T32.
