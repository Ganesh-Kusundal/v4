# TradeX v4 — Metrics & alerts catalog

**Exposition:** `GET /metrics` (Prometheus text format from `MetricsRegistry.render_prometheus()`).

**Health:**

| Endpoint | Meaning |
|----------|---------|
| `GET /health` | Process up |
| `GET /health/live` | Liveness |
| `GET /health/ready` | Session + feed readiness (503 when not ready) |
| WS `/ws/stream` `feed_status` | Same data-feed facts as `/health/ready` (`ready`); the UI order gate is `live_orders_enabled` |

**Checklist source:** Operations requirements and live gates in [`ARCHITECTURE.md`](../ARCHITECTURE.md), plus the Phase 10 observability list (feed age, gaps, drops, resync duration, order latency, rejection reasons, unknown outcomes, slippage, exposure, drawdown, reconciliation drift).

Legend: **Implemented** = emitted in code today; **Planned** = required by checklist, not yet wired or partial.

---

## Feed health & recovery

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `feed_age_seconds` | gauge | Implemented | Seconds since last quote/event on supervisor | > `stale_after` (default 30s) for 2 scrapes | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_state` | gauge | Implemented | Encoded supervisor state: 0=new, 1=connecting, 2=resynchronizing, 3=ready, 4=degraded, 5=halted | ≠ 3 during market session | [stale-feed.md](./runbooks/stale-feed.md), [broker-disconnect.md](./runbooks/broker-disconnect.md) |
| `feed_generation` | gauge | Implemented | Reconnect generation counter | Changes without return to 3 within SLA | [broker-disconnect.md](./runbooks/broker-disconnect.md) |
| `feed_resync_duration_seconds` | histogram | Implemented | Wall time for one `FeedRecoveryCoordinator.recover()` | p95 > 60s | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_recovery_failures_total` | counter | Implemented | Recovery returned not-ok / halted | rate > 0 | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_gaps_total` | counter | Implemented | Aggregate integrity + recovery gap signals | spike | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_duplicate_events_total` | counter | Implemented | Duplicate tick keys | sustained rate | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_out_of_order_events_total` | counter | Implemented | Out-of-order events | sustained rate | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_large_jumps_total` | counter | Implemented | Large time jumps on tape | any during session | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_missing_bars_total` | counter | Implemented | Missing closed bars in integrity/recovery | > 0 on live | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_duplicate_closed_bars_total` | counter | Implemented | Duplicate closed bar stamps | low-rate warn | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_session_boundary_violations_total` | counter | Implemented | Events outside cash session bounds | off-hours noise vs leak | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_queue_drops_total` | counter | Implemented | WS outbound queue drops (`stream.py` `_track_drop`) | rate > 0 | [broker-disconnect.md](./runbooks/broker-disconnect.md) |
| `feed_depth_transitions_total` | counter | Implemented | Order-book depth stream turning on or off (`FeedService`). Labels: `action` ∈ `started`, `stopped`; the reason and client name are in the log | `stopped` during session with no matching `started` | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_broker_streams` | gauge | Implemented | Broker stream subscriptions held by the feed (0 to 2: quote, depth). Counts streams, not sockets | — | [broker-disconnect.md](./runbooks/broker-disconnect.md) |
| `feed_subscribed_instruments` | gauge | Implemented | Instruments the feed holds. Labels: `channel` ∈ `quote`, `depth` | approaching the broker's instrument cap | [stale-feed.md](./runbooks/stale-feed.md) |
| `stream_clients` | gauge | Implemented | `/api/stream` sockets attached to the shared feed (passive `run:` replay attaches are not counted) | — | [broker-disconnect.md](./runbooks/broker-disconnect.md) |
| `feed_liveness_silent_symbols` | gauge | Implemented | Subscribed symbols that produced no tick in any 3-minute session-anchored window (`feed_monitor.SymbolCadenceMonitor`). Labels: none (a count, deliberately — the per-symbol detail is in the log, and a per-symbol metric would multiply series by tape size) | `> 0` for 5m during session → `TradeXFeedSymbolSilent` | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_liveness_exempt_total` | counter | Implemented | Per-symbol cadence exemptions applied, counted once per `(symbol, state)`. Labels: `state` ∈ `halted`, `delisted` | `increase(...[30m]) > 0` → `TradeXFeedLivenessExemptions` | [stale-feed.md](./runbooks/stale-feed.md) |
| `feed_liveness_exempt_symbols` | gauge | Implemented | Symbols exempt from the cadence contract *right now* — the size of the current blind spot, as distinct from the lifetime total | `> 0` is information, not a page; read with the counter above | [stale-feed.md](./runbooks/stale-feed.md) |

**Why per-symbol cadence is a separate check from `feed_age_seconds`:** neither
wire format carries a sequence number, so a dropped frame is byte-for-byte
indistinguishable from a minute in which nothing traded. `feed_age_seconds` and
`check_stale` answer "is the tape producing at all" on a 30 s threshold, and they
can only see instruments that have already ticked at least once — a symbol the
wire stops delivering for is *absent* from that state, not stale in it. The
cadence check reads the *wanted* set and asks a different question per symbol:
does this scrip print at least once in any 3-minute window, on the same
09:15-anchored grid the bars are cut on, during 09:15-15:30 IST?

**Why the exemption is counted, loudly:** a halted or delisted security produces
no ticks by design, and held to the same contract it would alarm every poll for
the rest of the session, every session — an alert that always fires is an alert
nobody reads, which defeats the check entirely. So the instrument master's
lifecycle state exempts it. Applied silently, that exemption is a blind spot
with a plausible name: a dead symbol gets quietly reclassified "halted" and is
never looked at again. Hence the counter, and hence the alert on it. A *rising*
exemption count is coverage being withdrawn; a *sudden jump* is far more likely a
truncated or mis-parsed master than a genuinely halted universe.

---

## Order execution & OMS

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `orders.submit_latency_seconds` | histogram | Implemented | End-to-end sync submit | p99 > SLO | [unknown-submission.md](./runbooks/unknown-submission.md) |
| `orders.process_latency_seconds` | histogram | Implemented | Pipeline processing segment | p99 > SLO | [unknown-submission.md](./runbooks/unknown-submission.md) |
| `orders.submitted` | counter | Implemented | Orders reaching submitted state | anomaly vs baseline | [oms-recovery.md](./runbooks/oms-recovery.md) |
| `orders.filled` | counter | Implemented | Filled orders | — | [oms-recovery.md](./runbooks/oms-recovery.md) |
| `orders.rejected` | counter | Implemented | Terminal rejects (risk, venue, feed) | spike | [risk-halt.md](./runbooks/risk-halt.md) |
| `orders.idempotency_replay` | counter | Implemented | Duplicate cid replays | spike after incident | [unknown-submission.md](./runbooks/unknown-submission.md) |
| `kill_switch.tripped` | counter | Implemented | Kill switch activations | any increment | [risk-halt.md](./runbooks/risk-halt.md) |
| `orders.unknown_outcome_total` | counter | Implemented | Explicit unknown submission outcomes (boundary-crossed fill errors) | > 0 | [unknown-submission.md](./runbooks/unknown-submission.md) |
| `orders.rejection_reason.<code>` | counter | Implemented | Per-gate reason counters (`live_orders_disabled`, `order_value_exceeded`, `kill_switch_active`, `feed_not_ready`, `daily_loss_exceeded`, `drawdown_exceeded`, `marks_not_fresh`, …) | by reason spike | [risk-halt.md](./runbooks/risk-halt.md) |
| `reconciliation_drift_total.<severity>.<kind>` | counter | Implemented | Drift items keyed by severity + kind (e.g. `low.position`, `high.order`) | HIGH/CRITICAL > 0 | [reconciliation-drift.md](./runbooks/reconciliation-drift.md) |

---

## Risk & exposure

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `risk.rejected` | counter | Implemented | Risk gate denials | rate spike | [risk-halt.md](./runbooks/risk-halt.md) |
| `exposure_notional` | gauge | Implemented | Absolute position notional (qty × mark/avg) after each risk check | policy limit | [risk-halt.md](./runbooks/risk-halt.md) |
| `drawdown_pct` | gauge | Implemented | Session drawdown vs peak (fraction) after each risk check | > `max_drawdown_pct` | [risk-halt.md](./runbooks/risk-halt.md) |
| `daily_loss` | gauge | Implemented | Session daily loss (positive when net PnL below day baseline) | > `max_daily_loss_amt` | [risk-halt.md](./runbooks/risk-halt.md) |
| `mark_age_seconds` | gauge | Implemented | Age of last applied mark on quote-driven MTM | > `max_mark_age_seconds` when `require_fresh_marks` | [stale-feed.md](./runbooks/stale-feed.md) |

---

## Execution quality

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `slippage_bps` | histogram | Planned | Fill vs reference | tail breach | — |
| `fill_reference` | info | Implemented | Config: `next_open` / `signal_close` | — | — |

---

## Event bus & engine

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `bus.messages.published` | counter | Implemented | Bus publish count | — | — |
| `bus.messages.dropped` | counter | Implemented | Backpressure drops | rate > 0 | [database-failure.md](./runbooks/database-failure.md) |
| `bus.drain.exceeded` | counter | Implemented | Drain budget exceeded | rate > 0 | — |
| `bus.messages.subscriber_errors` | counter | Implemented | Handler exceptions | rate > 0 | [database-failure.md](./runbooks/database-failure.md) |
| `bus.applied_fills.evicted` | counter | Implemented | Fill dedup evictions | — | — |
| `engine.errors.total` | counter | Implemented | Engine error hook | rate > 0 | [database-failure.md](./runbooks/database-failure.md) |

---

## Datalake integrity

| Metric | Type | Status | Description | Suggested alert | Runbook |
|--------|------|--------|-------------|-----------------|---------|
| `datalake_quarantine_total` | counter | Implemented | Corrupt parquet partitions moved to `data/quarantine/<mtime>-<symbol>.parquet`; the affected symbol reads as an empty series. Labels: `symbol`, `file` (store-relative path of the failed partition) | `increase(...[15m]) > 0` → `TradeXDatalakeQuarantine` | — |

**Why a quarantine is a page and not a warning to ignore:** a corrupt partition is
moved out of the lake and counted, so the affected symbol returns an empty series
rather than raising `ArrowInvalid` at the chart, scanner, backtest, replay and
recovery paths. That trade is only safe while someone is looking — a silent skip
would let a symbol quietly read as "no data" forever. The alert is what closes
the loop: inspect `data/quarantine/<mtime>-<symbol>.parquet` for what the writer
produced, then rebuild the partition with a backfill. The next write into a
quarantined partition replaces it, so no manual delete is needed.

---

## Pipeline stage metrics (W5A)

Recorded by `tradex_observability.PipelineMetrics`. The stage names are the
pipeline's (`build_pipeline`), so this package holds no list of them: a second
declaration here would drift from the real sequence and show up as a split graph
instead of an error.

| Metric | Type | Labels | Meaning | Suggested alert |
|--------|------|--------|---------|-----------------|
| `pipeline_stage_latency_seconds` | histogram | `stage` | Seconds spent in one stage run; a run that raises is still timed | p95 per stage over its own baseline |
| `pipeline_frames_dropped_total` | counter | `reason` | Frames that never reached a stage | rate > 0 |
| `pipeline_stage_rejected_total` | counter | `stage`, `reason` | Items a stage refused | any rise gives the reason |
| `pipeline_journal_lag_seconds` | gauge | none | Seconds the journal trails the pipeline | > 5s sustained |

Recording API and the one rule it enforces: a stage label must be non-empty,
because `stage=""` renders as a legal line and matches no query afterwards.

**Golden-day record, 2026-12-12.** A modelled session — 375 one-minute bars
(09:15-15:29) through the six stages `universe`, `screen`, `scan`, `strategy`,
`risk`, `execution` — records 375 observations per stage and 2,250 in the family,
with no losses. The record is a **shape** record, not a latency claim: those
numbers come from a loop that does nothing, and a synthetic loop's p95 says
nothing about a live day. Production p95 per stage is whatever `/metrics` shows
on that day.

**No CI budget is asserted on latency** (W5A ruling, 2026-12-12). A timing
threshold on a shared runner is a flake source, and a speed gate that flakes is
a gate people stop running. The four series are recorded; the budget is read by
a human from `/metrics`.

---

## Alert routing (recommended)

| Priority | Condition | Action |
|----------|-----------|--------|
| P1 | `kill_switch.tripped` or `feed_state` == 5 | Page on-call; follow [risk-halt.md](./runbooks/risk-halt.md) |
| P1 | `orders.unknown_outcome_total` or confirmed `OrderSubmissionUnknownError` | Page; [unknown-submission.md](./runbooks/unknown-submission.md) |
| P2 | `feed_state` == 4 or `feed_age_seconds` high | Ticket; [stale-feed.md](./runbooks/stale-feed.md) |
| P2 | `feed_recovery_failures_total` | Ticket; feed recovery |
| P2 | `feed_liveness_silent_symbols` > 0 in session | Ticket; a subscribed symbol has gone dark — [stale-feed.md](./runbooks/stale-feed.md) |
| P2 | `feed_liveness_exempt_total` increases | Ticket; coverage is being withdrawn from symbols the master calls halted/delisted — check the master is not truncated before believing the exemptions |
| P2 | `reconciliation_drift_total.high.*` / `reconciliation_drift_total.critical.*` | Halt trading; [reconciliation-drift.md](./runbooks/reconciliation-drift.md) |
| P3 | `risk.rejected` / `orders.rejected` elevated | Review limits/strategy |
| P3 | `bus.messages.dropped` | Scale or reduce fan-out |
| P2 | `datalake_quarantine_total` increases | Ticket; inspect `data/quarantine/` and rebuild the partition |

---

## Operator scrape example

```bash
export TRADEX_BASE=http://127.0.0.1:8000
curl -sS "$TRADEX_BASE/metrics" | rg '^feed_|^orders\.|^kill_switch|^risk\.|^datalake_'
curl -sS -o /dev/null -w "ready_http=%{http_code}\n" "$TRADEX_BASE/health/ready"
```

For live API mutations, set `TRADEX_SERVE_API_KEY` and send `X-API-Key` (development loopback boundary only per remediation design).
