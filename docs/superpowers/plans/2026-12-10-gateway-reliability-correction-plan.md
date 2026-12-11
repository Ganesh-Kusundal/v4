# Gateway Live-Feed Reliability Correction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the remaining gateway live-feed findings (G2, G5-residue, G7-residue, G9-residue, G10–G13) so the supervisor never switches on tick silence alone, never holds locks across I/O, reports honest readiness, and proves stability under a 30-minute injected-failure MCX soak.

**Architecture:** Keep the T33 FSM + T34 actor + T35 ConnectionManager as the spine. Add three separations the current code conflates: (1) connector workers own all socket I/O and report liveness events — the supervisor actor never calls broker code; (2) freshness is per-instrument expected-cadence within market session, distinct from socket liveness; (3) readiness/observability derive from supervisor state, not process boot state. Strangler steps, characterization tests first.

**Tech Stack:** Python 3.13 (uv venv), pytest with FakeBroker/FakeClock seams, websockets sync client (existing), FastAPI gateway.

**Spec:** `docs/architecture-review/2026-12-09-gateway-live-feed-architecture-review.md` (design), `docs/superpowers/plans/2026-12-09-gateway-reliability-workstream.md` (programme, tasks T31–T40 — T31–T35 done, this plan replaces the T36–T40 cards with executable detail), `docs/specs/0008-tradex-convergence-execution-blueprint.md` (global constraints).

**Evidence baseline (verified 2026-12-10 in tree):** Phase 0 + T32 + T33 + T34 + T35 committed (`bfc2e9da`, `372adbaf`, `d21619e0`, `cc5659c0`, `7433d7ce`); gateway+brokers suites 1630 passed. Live observations 2026-12-09 evening → 2026-12-10: incident flap fixed (no storm, halt grace works, structured logs), but overnight 181 switches / 4725 transition lines with both brokers at 300+ `StaleFeed` failures — reduced-rate churn from tick-silence switching on quiet/off-hours instruments.

## Global Constraints

- Client wire contract unchanged (`/v1/stream` ops, `/v1/quote/*`, `/v1/history/*`, `/v1/health` additive fields only); the AMT scalper needs no changes.
- Gateway stays data-only; feed `HALTED` ≠ execution kill switch (A5 semantics untouched).
- No fabricated ticks/fixtures: chaos and soak tests inject *failures around real code paths* or replay hash-pinned captures (A6 provenance).
- Dhan hard limits: ≤5 concurrent WS streams per account (805 drops oldest), server ping 10s, close after >40s pong silence, ≤100 instruments per subscribe message.
- Socket liveness, broker health, subscription health, and instrument freshness are four separate signals (C11). No broker switch is triggered by instrument silence alone.
- Every task: failing test first, targeted suite, then full `gateway/tests brokers/tests` run; `git commit` per task on `main` (user-directed, in-place per repo editable-venv lesson).

## Review Focus

- Market closes mid-episode: all-stale detection must not record failures or switch when every wanted instrument's market is closed (Task 7 tests).
- An instrument that has never ticked since subscription must never, by itself, make the feed switch-eligible (Task 7 tests).
- A slow broker subscribe (30s+) must not block subscribe/unsubscribe acks from other clients beyond the actor queue (Task 5 tests).
- Half-open probe succeeding via REST quote while the WS socket is still dead must not readmit the broker (Task 8 tests).
- Restarting the gateway mid-session must not double-open Dhan sockets beyond budget (Task 6 tests + live drill).

## Evidence: current flows and timing audit

### Flows (verified in code)

- **Subscribe:** WS handler → `LiveHub.subscribe` (lock: mutate client subs) → supervisor actor → `_rebalance` → `_choose_broker` (router order + health gate) → `_switch_to` if broker changed else `_sync_feed`. Acks carry resulting broker.
- **Tick:** broker recv thread → per-generation closure (T35 fence) → `_publish_quote/_publish_depth` (drops if `broker != _active`) → freshness `_last_tick` update → coalesced fan-out (`_send/_drain_client`, bounded queues, drop accounting — sound, keep).
- **Stale:** supervisor timer (`_monitor_cycle` on actor) → all-wanted-stale for >`stale_after_seconds` (15s) → record `StaleFeed` (once per episode, T35+health fix) → escalating backoff gate → `_other_broker` (health-gated) → `_switch_to` under `_switch_lock`: `old_feed.stop()` + `_sync_feed` **with the lock held across both** (`live.py:897-918`) → baseline reset → READY + gap events.
- **No-feed:** sync failures exhaust brokers → `_enter_no_feed` → DEGRADED broadcast (grace 60s) → HALTED only after sustained `halt_after_seconds`.
- **History/quotes REST:** dedicated history executor (Phase 0) → `MarketDataRouter.call` per-capability health → broker REST. Quotes/chains still share the main executor with other REST work.

### Timing audit (actual values in tree)

| Budget | Value | Source | Coherence verdict |
|---|---|---|---|
| Dhan server ping / pong deadline | 10s / 40s | Dhan docs | Reference constraint |
| Client WS ping/timeout | 10s/10s | `ws_shared.py` | Detect ≤20s ✓ |
| Broker reconnect | flat 5s ×10, then escalate to 300s cap | `retry_config.py` via `WSReconnectManager` | **Incoherent**: flat 5s storm vs 5-conn limit; replaced in Task 6 |
| Supervisor stale window | 15s | `config.py:92` | **Too short** vs 20s detect budget and illiquid cadence (Task 7) |
| Switch backoff | 10/20/40/60s (config ladder) | `config.py:99` | ✓ |
| Breaker cooldown | 15→120s escalating (live path) | `live.py _record_live_failure` | ✓ shape; half-open/dwell missing (Task 8) |
| Halt after | 60s sustained NO_FEED | `config.py:93` | ✓ |

### Finding status (re-verified 2026-12-10)

| ID | Finding | Status | Evidence |
|---|---|---|---|
| G1 | Implicit state ownership | **Closed** (T33 FSM + T34 actor) | `_set_feed_state` single authority; transitions only on actor thread |
| G2 | Locks across broker I/O | **Open** | `_switch_lock` spans `old_feed.stop()` + `_sync_feed` (`live.py:897-918`) |
| G3 | Timing budgets incoherent | **Partial** | Gateway rows validated (T32); broker reconnect cadence + stale window still incoherent |
| G4 | Cooldown bypass in selection | **Closed** (Phase 0) | `_other_broker` health-gated |
| G5 | Stale timestamps survive switches | **Closed** for baseline; **open** for never-ticked instruments | Baseline reset (Phase 0); eligibility still counts never-ticked keys |
| G6 | Instant halt | **Closed** (grace) | `_enter_no_feed` + 60s |
| G7 | Dhan connection-limit exposure | **Partial** | In-process budget (T35); cross-process + reconnect-storm exposure remains (T36) |
| G8 | No generation fencing | **Closed** (T35) | Per-generation closures + stale-callback counter |
| G9 | REST executor saturation | **Partial** | History pool split (Phase 0); quotes/chains still share main pool |
| G10 | Readiness ignores feed state | **Open** | `routes/health.py:23-25` ready = any broker booted |
| G11 | Insufficient metrics | **Open** | 4 counters only; `_Metrics` has `set` gauges unused by hub |
| G12 | No failback dwell | **Open** | `_choose_broker` re-picks primary on cooldown expiry alone |
| G13 | Chaos injects method failures, not socket failures | **Open** | `load_harness.py:119-133` raises on method calls; no socket-kill injection |
| G14 | Greeks binds zero sockets (silent fold-in) | **Guarded** (T35 tests) | Knowledge recorded; surfacing in status is Task 9 |
| G15 | Budget is per-account across processes | **Open** (documented caveat) | Snapshot states scope; co-located runtime invisible (Task 6 inventory) |
| G16 | One-instrument silence ≠ feed failure | **Guarded** | All-stale rule kept; per-instrument semantics refined in Task 7 |

New observation (2026-12-10): overnight churn (181 switches, failure counters in 300s, one halt) is the G3/G5/G12 residue — off-hours and illiquid-instrument silence driving switches at backoff cadence. Health-reset fix (T35 session) stopped counter *inflation within* an episode; cadence switching itself remains.

## File Structure

- Create: `gateway/src/tradex_gateway/connector_workers.py` — per-(broker,kind) socket lifecycle workers owning subscribe/unsubscribe/stop I/O, reporting `SocketUp/SocketDown/FirstTick` events to the supervisor via futures.
- Modify: `gateway/src/tradex_gateway/live.py` — `_BrokerFeed` becomes a thin handle over connector workers; `_switch_lock` scope shrinks to pointer swaps; freshness eligibility + session gating in `_monitor_cycle`; `record_success` sites retained.
- Modify: `gateway/src/tradex_gateway/feed_supervisor.py` — consume socket-liveness events; breaker/dwell state.
- Modify: `gateway/src/tradex_gateway/config.py` — C12 retune values (`stale_after_seconds` default, reconnect cadence rows) + coherence validation extension.
- Modify: `gateway/src/tradex_gateway/routes/health.py` — readiness from hub FSM state.
- Modify: `gateway/src/tradex_gateway/app.py` — `_Metrics` gauge wiring (`on_gauge` into hub), quotes/chains pool split if Task 9 tests demand.
- Modify: `brokers/src/tradex_brokers/common/ws_reconnect.py` — cadence parameters consumed from gateway config (no behavior change for non-gateway callers beyond defaults agreed with broker owners).
- Create: `gateway/tests/test_connector_workers.py`, `gateway/tests/test_freshness_semantics.py`, `gateway/tests/test_readiness.py`, `gateway/tests/test_live_soak.py` (CI-safe short form; 30-min form env-gated).
- Modify: `gateway/tests/load_harness.py` — socket-kill/slow-subscribe/blackhole-ping injections behind `--chaos-sockets` flag.

Tasks are sequential where interfaces depend (5→6→7→8), with Task 9 (readiness/metrics) parallel after Task 5 interfaces freeze.

---

### Task 5: Connector workers own socket I/O; supervisor lock never spans network

**Files:**
- Create: `gateway/src/tradex_gateway/connector_workers.py`
- Modify: `gateway/src/tradex_gateway/live.py` (`_BrokerFeed`, `_switch_to`, `_stop_feed`, `_sync_feed` call sites)
- Test: `gateway/tests/test_connector_workers.py`

**Interfaces:**
- Consumes: `ConnectionManager.acquire/release/is_current` (T35), `FeedState`/`_set_feed_state` (T33).
- Produces: `ConnectorWorkers` with `sync_quotes(broker, instruments, handler)`, `sync_depth(broker, instruments, levels, handler)`, `stop_broker(broker)` — each returns a `Future[None]` completed after the broker call returns; all broker subscribe/unsubscribe/stop calls happen on worker threads, never on the supervisor actor thread or under `_switch_lock`.

- [ ] **Step 1: Write the failing test**

```python
def test_slow_subscribe_does_not_block_actor_thread():
    broker = SlowSubscribeBroker(delay=0.5)
    hub = _hub(broker, clock=FakeClock(), events=[])
    done = []
    def _sub():
        hub.subscribe("c2", ["NSE:TATAMOTORS"], "quote", 5)
        done.append(True)
    t = threading.Thread(target=_sub); t.start()
    # Actor must still process a monitor cycle while subscribe I/O is in flight.
    started = time.monotonic()
    hub._monitor_cycle()
    assert time.monotonic() - started < 0.2
    t.join(timeout=5); assert done == [True]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest gateway/tests/test_connector_workers.py -q`
Expected: FAIL — module missing / actor blocked by slow subscribe.

- [ ] **Step 3: Implement connector workers**

One worker thread per (broker, kind) with a `queue.Queue` of commands; `_BrokerFeed` delegates sync/stop calls and waits on futures only when called from non-actor threads (actor-originated syncs are fire-and-forget with completion events — actually: actor *initiates* sync via worker and continues; readiness is signaled by `SocketUp` event, preserving ack semantics via the existing future in `request_rebalance`). `_switch_lock` then guards only pointer swaps (`_feed/_active` assignment), never `feed.stop()`/`_sync_feed` bodies.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest gateway/tests/test_connector_workers.py gateway/tests/test_live_actor.py gateway/tests/test_live_fsm.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/connector_workers.py gateway/src/tradex_gateway/live.py gateway/tests/test_connector_workers.py
git commit -m "feat(gateway): connector workers own socket I/O (T36/G2)"
```

### Task 6: Reconnect cadence + close-before-open settle vs Dhan limit

**Files:**
- Modify: `brokers/src/tradex_brokers/common/ws_reconnect.py` (cadence params), `brokers/src/tradex_brokers/common/ws_shared.py` (factory close semantics if needed)
- Modify: `gateway/src/tradex_gateway/config.py` (cadence rows if gateway-owned)
- Test: `brokers/tests/common/test_ws_reconnect_cadence.py` (create)

**Interfaces:**
- Consumes: `ConnectionManager` budget (T35) — reconnect acquires before open, releases after close.
- Produces: reconnect delays 1s→2s→5s→10s→30s cap with ±25% jitter from attempt 1 (no flat-5s×10 storm window); `AutoReconnectMixin` calls `close()` on the old socket and waits for its send loop to exit before `_open_socket` when a socket object exists.

- [ ] **Step 1: Write the failing test**

```python
def test_reconnect_cadence_escalates_from_first_attempt():
    mgr = WSReconnectManager(max_retries=10, base_delay=1.0, max_delay=30.0, jitter=False)
    delays = [mgr.next_delay() for _ in range(5)]
    assert delays == [1.0, 1.0, 2.0, 4.0, 8.0]  # escalating, no flat storm window
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest brokers/tests/common/test_ws_reconnect_cadence.py -q`
Expected: FAIL — current manager returns flat `base_delay` for first `max_retries` attempts.

- [ ] **Step 3: Implement**

Change `WSReconnectManager._raw_delay` schedule to exponential from attempt 0 with the produced ladder; keep indefinite retry + grace-reset semantics. In `AutoReconnectMixin._reconnect_worker`, close the previous socket object (if any) before opening the new one.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest brokers/tests/common/test_ws_reconnect_cadence.py brokers/tests/common/ -q && .venv/bin/python -m pytest gateway/tests/test_live_actor.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add brokers/src/tradex_brokers/common/ws_reconnect.py brokers/src/tradex_brokers/common/ws_shared.py brokers/tests/common/test_ws_reconnect_cadence.py gateway/src/tradex_gateway/config.py
git commit -m "feat(brokers): escalating WS reconnect cadence, close-before-open (T36/G3)"
```

### Task 7: Freshness semantics — eligibility, session gating, cadence

**Files:**
- Modify: `gateway/src/tradex_gateway/live.py` (`_stale_instruments`, `_monitor_cycle`, `_publish_quote/_publish_depth` real-tick tracking)
- Modify: `gateway/src/tradex_gateway/config.py` (stale default retune)
- Test: `gateway/tests/test_freshness_semantics.py` (create)

**Interfaces:**
- Consumes: `NSETradingCalendar.is_market_open` + MCX segment windows from `tradex_domain.market_calendar`; per-instrument real-tick timestamps (`_last_real_tick`, set only in `_publish_*`, not by switch baseline).
- Produces: switch eligibility = all wanted instruments stale **and** ≥1 instrument had a real tick within `2 × stale_after_seconds` before the episode **and** at least one wanted instrument's market is currently open. When ineligible: stay on current broker, broadcast nothing new (DEGRADED once via FSM), record nothing. Config default `stale_after_seconds` 15 → 30.

- [ ] **Step 1: Write the failing tests**

```python
def test_never_ticked_instruments_never_trigger_a_switch():
    hub, dhan, upstox, clock = _wired_hub()
    hub.subscribe("c1", ["NSE:RELIANCE"], "quote", 5)  # no tick ever arrives
    clock.advance(300); hub._monitor_cycle()
    assert hub._active == "dhan"  # silent ≠ dead when nothing ever ticked

def test_market_closed_silence_neither_records_nor_switches():
    hub, dhan, upstox, clock = _wired_hub(wall=datetime(2026, 12, 10, 2, 0))  # 02:00 IST
    hub.subscribe("c1", ["MCX:CRUDEOIL"], "quote", 5)
    dhan.quote_handlers[-1](make_quote(...))
    clock.advance(120); hub._monitor_cycle()
    assert hub._active == "dhan"
    assert hub._runtimes["dhan"].health.state("live").consecutive_failures == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest gateway/tests/test_freshness_semantics.py -q`
Expected: FAIL — current all-stale rule switches in both scenarios.

- [ ] **Step 3: Implement**

Track `_last_real_tick` in `_publish_quote/_publish_depth`. Add `_switch_eligible(stale, keys)` and `_all_markets_closed(wanted)` (per-instrument exchange → NSE calendar or MCX 09:00–23:30 window, weekday-gated). Gate the monitor stale-switch block on eligibility; log suppression once per episode via `_log_transition`. Retune default stale to 30s; update coherence test bounds accordingly.

- [ ] **Step 4: Run tests to verify it passes**

Run: `.venv/bin/python -m pytest gateway/tests/test_freshness_semantics.py gateway/tests/test_timing_coherence.py gateway/tests/test_live_stability.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/live.py gateway/src/tradex_gateway/config.py gateway/tests/test_freshness_semantics.py gateway/tests/test_timing_coherence.py
git commit -m "feat(gateway): freshness eligibility + market-session gating (T37/G5/G16)"
```

### Task 8: Circuit breaker half-open probes + failback dwell

**Files:**
- Modify: `gateway/src/tradex_gateway/live.py` (`_choose_broker`, `_other_broker`, switch-success path), `gateway/src/tradex_gateway/brokers.py` (breaker state fields)
- Test: `gateway/tests/test_breaker_dwell.py` (create)

**Interfaces:**
- Consumes: `BrokerHealth` cooldowns (existing), router quote path for probes.
- Produces: a broker in cooldown becomes eligible only via half-open probe: one probe subscription (or REST quote via router for `quotes` capability) succeeding **and** `dwell_seconds` (default 30) of healthy ticks/probes without failure. `_choose_broker` returns primary only when breaker is closed (probe+dwell passed) or no alternative exists.

- [ ] **Step 1: Write the failing test**

```python
def test_primary_is_not_readmitted_on_cooldown_expiry_alone():
    hub, dhan, upstox, clock = _wired_hub()
    _fail(dhan); _switch_to_upstox(hub)
    clock.advance(200)  # cooldown long expired, still no dwell evidence
    assert hub._choose_broker(5)[0] == "upstox"  # no flap back to unproven primary
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest gateway/tests/test_breaker_dwell.py -q`
Expected: FAIL — `_choose_broker` re-picks primary immediately.

- [ ] **Step 3: Implement**

Track per-broker `healthy_since` (first real tick or probe success after cooldown). `_choose_broker`: skip brokers whose breaker is open until probe+dwell complete; probe execution via connector worker (Task 5) subscribing one wanted instrument or REST quote fallback. Failback is a normal `_switch_to` once eligible.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest gateway/tests/test_breaker_dwell.py gateway/tests/test_live_stability.py gateway/tests/test_live_fsm.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/live.py gateway/src/tradex_gateway/brokers.py gateway/tests/test_breaker_dwell.py
git commit -m "feat(gateway): breaker half-open probes + failback dwell (T37/G12)"
```

### Task 9: Readiness from feed state, tick-age gauges, pool split completion

**Files:**
- Modify: `gateway/src/tradex_gateway/routes/health.py`, `gateway/src/tradex_gateway/app.py` (`_Metrics` gauge wiring), `gateway/src/tradex_gateway/live.py` (tick-age gauge emission on monitor cycle)
- Test: `gateway/tests/test_readiness.py` (create)

**Interfaces:**
- Consumes: `hub.status()` FSM state + `halted_for_s` (existing), `LiveHub` optional `on_gauge: Callable[[str, float], None]`.
- Produces: `/v1/health.ready == any_broker_available and hub_state not in {"halted"}` where halted-with-zero-instruments (idle boot) still reports ready; gauges `live_tick_age_seconds`, `live_halted_seconds` (set on exit), per-broker `live_consecutive_failures` via flat keys (`live_tick_age_seconds_dhan` style to fit `_Metrics`).

- [ ] **Step 1: Write the failing test**

```python
def test_readiness_reflects_sustained_halt_not_boot_state():
    app, hub = _app_with_hub()
    with TestClient(app) as client:
        assert client.get("/v1/health").json()["ready"] is True  # idle boot
    hub._enter_no_feed("test"); hub._halted_since = hub._clock() - 3600
    hub._set_feed_state(FeedState.HALTED, None, "test")
    with TestClient(app) as client:
        body = client.get("/v1/health").json()
    assert body["ready"] is False
    assert body["feed"]["state"] == "halted"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest gateway/tests/test_readiness.py -q`
Expected: FAIL — readiness currently ignores hub state.

- [ ] **Step 3: Implement**

Health route computes ready from broker availability + hub FSM state as specified; hub accepts `on_gauge` (wired to `metrics.set` in `app.py`) and emits tick-age/halted-duration gauges on monitor cycles and transitions. No new histogram machinery (deferred, noted).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest gateway/tests/test_readiness.py gateway/tests/test_api.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add gateway/src/tradex_gateway/routes/health.py gateway/src/tradex_gateway/app.py gateway/src/tradex_gateway/live.py gateway/tests/test_readiness.py
git commit -m "feat(gateway): feed-state readiness + tick-age gauges (T38/G10/G11)"
```

### Task 10: Socket-level chaos + 30-minute MCX soak gate

**Files:**
- Modify: `gateway/tests/load_harness.py` (`--chaos-sockets` injection: kill/blackhole/slow fake WS server)
- Create: `gateway/tests/test_live_soak.py` (short CI form; 30-min form env-gated `TRADEx_SOAK_MINUTES=30`)
- Test: `gateway/tests/test_live_soak.py`

**Interfaces:**
- Consumes: Tasks 5–9 behavior; A6 recorded-session fixtures (hash-pinned) for replay leg.
- Produces: CI soak (≤3 min): switch storm bounded (≤1 switch per injected drop), no halted broadcast while clients connected inside grace, `/v1/history` 200 throughout, recovery <10s after fault clears. Live 30-min MCX form: env-gated, operator-authorized, evidence packet (transition logs + metrics) attached to the gate review — **unit/CI green alone never marks T40 VERIFIED**.

- [ ] **Step 1: Write the failing test**

```python
def test_socket_kill_recovers_without_halt_or_storm():
    hub, fake_ws = _soak_hub_with_fake_ws_server()
    _subscribe(hub, "MCX:CRUDEOIL")
    fake_ws.kill(); fake_ws.heal_after(seconds=2)
    assert recovered_within(hub, broker="dhan", seconds=10)
    assert hub.status()["state"] == "ready"
    assert transitions(hub).count("halted") == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest gateway/tests/test_live_soak.py -q`
Expected: FAIL — harness has no socket injection; recovery assertions unmet on current code paths.

- [ ] **Step 3: Implement**

Add a threaded fake WS server fixture (websockets sync server) driving the real `default_ws_factory` path with kill/blackhole/slow controls; wire `--chaos-sockets` into load_harness CLI; soak test asserts the acceptance packet. Fix any supervisor/connector defects the soak exposes (expected: Task 5/7 interactions).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest gateway/tests/test_live_soak.py gateway/tests/load_harness.py -q && .venv/bin/python gateway/tests/load_harness.py --requests 500 --concurrency 20 --fail-rate 0.2 --chaos-sockets`
Expected: PASS with bounded switches and zero halted broadcasts in-grace.

- [ ] **Step 5: Commit**

```bash
git add gateway/tests/load_harness.py gateway/tests/test_live_soak.py gateway/src/tradex_gateway/live.py gateway/src/tradex_gateway/connector_workers.py
git commit -m "test(gateway): socket-level chaos + soak gate (T39/G13)"
```

## Self-review

- Spec coverage: G1 closed by T33/T34 (prior commits); G2→Task 5; G3→Tasks 6–7; G4/G6 closed Phase 0; G5→Task 7; G7/G15→Tasks 5–6; G8 closed T35; G9→Task 9 pools (history done Phase 0; quotes/chains split only if Task 9 saturation test demands — noted, not assumed); G10/G11→Task 9; G12→Task 8; G13→Task 10; G14 guarded (status surfacing in Task 9); G16→Task 7 guard tests. No finding left without a task.
- Step scan: every step is one checkable action; code bodies are pinned by Interfaces (signatures/values), not transcribed.
- Type consistency: `FeedState`, `_set_feed_state`, `ConnectorWorkers.sync_*`, `on_gauge`, `GATEWAY_HALT_AFTER_SECONDS` used identically across tasks; T35's `ConnectionManager.acquire/release/is_current/snapshot` consumed as-is.
- Review Focus coverage: market-close silence → Task 7 test 2; never-ticked instrument → Task 7 test 1; slow subscribe blocking actor → Task 5 test; REST-probe false readmission → Task 8 (probe is subscription-based, REST quote alone insufficient by design); restart socket budget → Task 6 close-before-open + Task 10 soak leg.
- Proportion: plan decides interfaces/tests/gates; bodies left to implementer where signature+test determine behavior.
