# Gateway Live-Feed Architecture Review — Production-Grade Assessment

**Date:** 2026-12-09 · **Scope:** `tradex_gateway` live path (`live.py`, `router.py`,
`brokers.py` health, `routes/{stream,history,health}.py`) and broker WS adapters
(`brokers/src/tradex_brokers/{common/ws_reconnect.py,common/ws_shared.py,dhan/ws_streams.py,upstox/ws_streams.py`).
**Incident:** 2026-12-09 19:48–19:56 IST feed flap (ready↔switching↔degraded↔halted, 27 switches/50 min,
Dhan `StaleFeed`, `/v1/history` 503s), self-recovered.

## 0. Verdict

The bones are production-shaped — capability routing with per-capability health
cooldowns, failure policies per error class, bounded/coalescing client queues,
broker-layer reconnect with grace-period backoff, a chaos/load harness — but the
**live supervisor layer is an implicit state machine**, and its timers were never
designed as one coherent timescale budget against the upstream (Dhan) protocol.
The 19:48 flap was not bad luck; it was the predictable output of five timers
that disagree with each other. Interim mitigations for the sharpest edges are
already in the working tree (§7 Phase 0); the durable fix is the target
architecture in §5, landed by strangler migration (§6), not more patching.

## 1. Current architecture (as built)

```
AMT scalper ──WS──► routes/stream ──► LiveHub ──► _BrokerFeed(broker) ──► broker adapter
                                       │  ▲              subscribe_quotes/depth/greeks
                                       │  └──── tick/depth/greeks callbacks (broker recv threads)
                                       │         │
REST clients ──► routes/{quote,history,chains,depth} ──► MarketDataRouter.call (per-capability health)
                                       │
Dhan servers: ping every 10s; close client if no pong >40s; max 5 WS conns/account (805 = first socket dropped)
Upstox servers: analogous streaming endpoints
```

Threading/locking today: WS handler threads call `subscribe/unsubscribe → _rebalance`;
broker recv threads call `_publish_quote/_publish_depth`; a monitor thread
(`_monitor_loop`, 1–2s cadence) calls `_monitor_cycle`; reconnect worker threads
live in the broker adapters. Coordination uses `_lock` (state), `_switch_lock`
(serializes `_switch_to`, **held across broker subscribe I/O**), `_bar_lock`,
per-client `send_lock`, and `BrokerHealth._lock`. There is no single owner of
feed state: transitions are broadcast from `_rebalance`, `_switch_to` (recursive),
and `_monitor_cycle` independently.

Strengths worth keeping:

- **Capability routing + per-capability health** (`router.py`): live/quotes/history/depth
  bench independently; error-class policy table (rate-limit 30s, timeout/unavailable 15s,
  auth 60s, SDK 5s, stated Retry-After honored ≤300s).
- **Broker-layer reconnect** (`AutoReconnectMixin`): exponential backoff with jitter,
  flap grace (backoff only resets after the socket survives 30s), full resubscribe replay.
- **Client backpressure** (`live.py:_send`): per-instrument quote coalescing, one
  scheduled drain per client, bounded queues (4096 data / 256 control), evict-oldest with
  `dropped` accounting, control-overflow closes the client.
- **Test seams**: `FakeBroker`/`FakeClock` + a randomized load/chaos harness
  (`gateway/tests/load_harness.py`) — the right substrate for supervisor tests.
- **Broker preference knobs exist**: `primary_live/quotes/history/depth` env config,
  honored by `router.order()`.

## 2. Incident reconstruction against the code

| Time | External observation | Code path that produces it |
|---|---|---|
| Dhan socket dies silently (broken pipe / 1011 ping timeout in logs) | — | `ws_streams.py` recv raises only after websockets ping fails: client ping 20s + timeout 20s ⇒ detection up to ~40s. Broker reconnect scheduled with flat 5s base delay. |
| ≤15s of tick silence | `degraded(dhan)` | `_monitor_cycle`: all wanted keys stale > `stale_after_seconds` (15s) ⇒ broadcast degraded. |
| Immediately after | `switching(upstox) → ready(upstox)` | `_monitor_cycle` records `StaleFeed` (flat 15s cooldown) and calls `_switch_to(_other_broker(...))` — which **ignored health cooldowns entirely** and returned the other broker unconditionally. |
| +10s, no first ticks from Upstox yet | flap back toward dhan | `_last_tick` is keyed by instrument only and **survives the switch**; after the flat 10s `_next_switch_at` gate, every instrument is instantly "all stale" again ⇒ switch back. Period ≈10–25s. Matches the 27 switches. |
| Both syncs fail in the same window | `halted(broker=null)` | `_switch_to` recursion exhausts brokers ⇒ broadcast halted immediately; no duration threshold, no degraded grace. `status()` derives `halted` from `_active is None` alone. |
| Concurrently | `/v1/history` 503, quote timeouts >12s | All REST broker work shares one 8-worker executor; switch/reconnect storms saturate it; history calls time out (30s), record per-capability failures, and bench both brokers ⇒ 503 cascade. History health is per-capability (good), but the *threads* were coupled. |
| Reconnect churn at Dhan | repeated drops | Each switch/reconnect opens new sockets while half-dead ones may still count against Dhan's 5-connection/account limit server-side until its 40s pong deadline — exceeding it makes Dhan drop the *first* socket (805), feeding the storm. |

Root cause statement: **five timers designed independently** — Dhan server ping 10s /
close-after-40s, client ping 20s+20s, broker reconnect flat-5s, supervisor stale 15s,
switch cooldown flat-10s, health cooldown flat-15s, halt at 0s — compose into a
positive-feedback loop. No single timer is "the bug."

## 3. Gap analysis vs production-grade practice

| Area | Production-grade pattern (Google/market-data infra) | This gateway | Verdict |
|---|---|---|---|
| Feed state machine | Explicit FSM, one owner, transition table, named states | Implicit: 4 broadcast sites, state derived ad hoc in `status()` | **Gap — core issue** |
| Supervisor concurrency | Single-threaded actor/event-loop owns selection; I/O offloaded, never under lock | Multi-threaded; `_switch_lock` held across subscribe I/O blocks subscribe/unsubscribe paths during slow syncs | **Gap** |
| Timescale coherence | One budget: upstream ping < broker detect < supervisor stale < switch backoff < halt | Five independent constants, mutually inconsistent (§2) | **Gap — incident root cause** |
| Circuit breaking | Per-dependency breaker, escalating cooldown, half-open probe, failure budget | Fixed cooldowns; `consecutive_failures` counted but unused for escalation (live path); `_other_broker` ignored cooldowns | **Gap (interim patch addresses live path)** |
| Connection budgeting | Registry of upstream sockets vs provider limits, close-before-open, generation fencing | Each stream reconnects independently; no global count vs Dhan's 5/account; stale-generation ticks fenced only by `broker == active` check | **Gap** |
| Failback | Sticky primary + dwell: fail back only after primary proves stable (probe ticks for N sec) | `primary_live` honored for initial choice; reselection is cooldown-only | Partial |
| Graceful degradation | Serve last-known with explicit staleness; halted reserved for sustained loss | Degraded/stale broadcast exists; halt fires instantly on double failure | **Gap (interim patch: 60s grace)** |
| Bulkheads | Separate pools/queues per dependency class | Shared 8-worker executor for all broker REST (batch already split out as precedent) | **Gap (interim patch: history pool)** |
| Backpressure | Bounded, coalescing, drop accounting, slow-consumer isolation | Implemented well (§1 strengths) | **Meets bar** |
| Readiness semantics | Liveness ≠ readiness; readiness reflects feed state + SLOs | `/v1/health.ready` = any broker booted (feed state not consulted for the summary flag) | Gap |
| Observability | Labeled metrics, tick-age gauges, switch/halt histograms, structured transition logs | Counters only (`inc(name)`), logs unstructured (pre-patch), no tick-age/last-tick export | **Gap (transition logs patched)** |
| HA / scale-out | Active-passive with fencing; split-brain impossible vs provider conn limits | Single process by design (`--workers` refused, documented rationale: per-process limiters). No fencing story if ever scaled | Accepted constraint, undocumented risk |
| Testing | Chaos/soak gates in CI, recorded-trace replay, timescale coherence tests | Strong fakes + chaos harness exist; supervisor tested via privates; no coherence/soak gate | Partial |

## 4. What production-grade looks like here (target design)

1. **FeedSupervisor actor.** One thread owns feed state. Inputs are events
   (client subscribe/unsubscribe, tick, depth, broker socket up/down from adapter
   callbacks, timer ticks, health-cooldown expiries). Outputs are commands
   (open/close/subscribe socket, broadcast status). No lock is ever held across
   I/O because the actor never does I/O — a connector worker does.
   States: `INIT → CONNECTING → READY ⇄ DEGRADED → SWITCHING → NO_FEED → HALTED`,
   with the transition table in code review, not folklore. `HALTED` requires
   sustained `NO_FEED` ≥ `halt_after_seconds` (default 60s).
2. **ConnectionManager with a budget.** Every upstream socket is registered
   (broker, kind, generation, opened-at). Hard invariant for Dhan: ≤5 live
   sockets per account across market+depth+orders; close-before-open on
   reconnect (close frame + short settle) so server-side counting never spikes;
   generation numbers fence ticks from superseded sockets. Consider not opening
   the Dhan *order* stream in gateway-only deployments to bank budget.
3. **Timescale budget (one table, config-reviewed together):**
   server ping 10s → client ping 10s/timeout 10s (detect ≤20s) → broker reconnect
   backoff 1s→2s→5s… capped 30s with jitter (not flat 5s×10) → supervisor stale
   ≥ 2× detect (≥30s at MCX tick rates, tune per feed) → switch backoff
   10/20/40/60s escalating, reset on fresh ticks → circuit-breaker cooldown
   escalating 15→30→60→120s with half-open probe (one trial subscription,
   readmitted on first ticks) → halt after 60s sustained `NO_FEED`.
   Freshness baseline resets at every switch (generation-scoped `_last_tick`).
4. **Bulkheads everywhere:** dedicated executors for history (done in interim),
   quotes, chains; live switching never borrows REST workers; WS fan-out already
   isolated per client.
5. **Readiness honesty:** `/v1/health.ready` = supervisor state ∈ {READY, DEGRADED
   within grace}; liveness (`/v1/health` process-up) stays unauthenticated-separate.
6. **Observability:** labeled metrics — `feed_state` gauge, `tick_age_seconds` gauge
   per broker, `switch_duration` histogram, `halted_seconds_total` counter,
   reconnect attempts by (broker, reason); the structured `live_state_change`
   log line (already added) becomes the audit trail, with `ts`, `from→to`,
   `reason`, `stale_count`, `halted_for_s` on every transition.
7. **Failback dwell:** after a switch away from primary, readmit primary only after
   a half-open probe sustains ticks for a dwell window (e.g. 30s), preventing
   primary-preference ping-pong.

## 5. Migration (strangler, behavior-preserving where required)

- **Phase 0 — interim mitigations (already in working tree, uncommitted):**
  health-gated `_other_broker`, escalating live cooldowns (15→120s), freshness
  baseline reset on switch, escalating switch backoff with reset on fresh ticks,
  60s halt grace (`GATEWAY_HALT_AFTER_SECONDS`) with `degraded` serving,
  `live_halted_total` counter, structured `live_state_change` logs, ping 10s/10s,
  dedicated history executor. Regression suite: `gateway/tests/test_live_stability.py`
  (deterministic FakeClock harness) + updated `test_live_failover.py`.
- **Phase 1 — explicit FSM extraction:** wrap current `_rebalance/_switch_to/_monitor_cycle`
  transitions into a `FeedState` enum + transition function behind the same
  broadcasts; characterization tests from the stability suite + load harness must
  pass unchanged. No behavior change intended.
- **Phase 2 — actor supervisor + ConnectionManager:** move selection onto the
  actor; socket registry with Dhan ≤5 budget, close-before-open, generation fencing.
- **Phase 3 — breaker + failback dwell + timescale retune:** half-open probes,
  primary dwell, config table per §4.3 with coherence tests (property: no switch
  loop under simulated 40s-silent upstream; switches ≤1 per genuine drop).
- **Phase 4 — observability + gates:** labeled metrics, tick-age gauge, readiness
  semantics; chaos soak (load_harness with socket-kill injection) as a CI gate;
  30-min MCX session acceptance from the incident ticket as the release gate.

## 6. Decisions needed

1. HA: stay single-process (documented SPOF) or design active-passive now?
   (Dhan's 5-connection limit makes naive HA actively dangerous without fencing.)
2. Supervisor placement: gateway (Python, recommended — it owns the sockets) vs core.
3. Dhan order-stream sockets in gateway-only mode: disable to bank connection budget?
4. Stale threshold at MCX tick rates: keep 15s with baseline-reset grace, or raise
   to the §4.3 budget (≥30s) once the actor lands?
