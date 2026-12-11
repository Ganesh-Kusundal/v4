# Runbook: OMS recovery (restart & event replay)

**Scope:** Rebuilding the in-memory OMS projection (`TradingCache`) from durable storage and broker truth after process crash, deploy, or split-brain.

**Severity:** CRITICAL when live trading resumes without verified projection.

## When this applies

- Process restart with `PersistenceConfig.path` pointing at the SQLite event log.
- Empty or partial order list in UI/API after restart while broker shows working orders.
- Boot replay through `recover_trading_cache()` (event log → `TradingCache`).
- Startup logs from live reconciliation (`startup drift`, order-book refresh).

## Detection

| Signal | How to check |
|--------|----------------|
| API | `GET /orders` / CLI `orders` empty or stale vs broker portal. |
| Startup | `_run_startup_reconciliation` warnings; session stuck in `NEW` if reconcile tripped kill switch. |
| Persistence | SQLite file at configured path (default opt-in — in-memory if unset). |
| Events | The engine appends every order-lifecycle event to `SQLiteEventStore` at `PersistenceConfig.path`. |
| Recovery result | `recover_trading_cache` → `events_replayed`, `orders_recovered` (boot log line `OMS event-sourced recovery complete`). |

```bash
# After serve boot (example)
curl -sS -H "X-API-Key: $TRADEX_SERVE_API_KEY" http://127.0.0.1:8000/orders
python -m tradex_interfaces.cli orders   # or: tradex orders
RUNTIME_ROOT="$(python -c 'from tradex_domain.paths import default_runtime_dir; print(default_runtime_dir(create=False))')"
ls -la "$RUNTIME_ROOT"  # runtime + optional DB path from config
```

The runtime root is `$TRADEX_RUNTIME_DIR` when it is set and `<repo>/runtime`
otherwise. A relative value is anchored to the repository root at boot and
reported; an absolute value is used exactly as written. Resolve it rather than
guessing, because the two are no longer the same thing:

```bash
python -c "from tradex_domain.paths import default_runtime_dir; print(default_runtime_dir(create=False))"
```

## Halt (immediate)

1. **Live mode:** If reconciliation trips kill switch at startup, session **does not** call `start()` — treat as halted until drift resolved ([reconciliation-drift.md](./reconciliation-drift.md)).
2. Do not enable strategies or arm UI until OMS matches broker orderbook.
3. Trip kill switch manually if you must restart twice without confirming book state.

## Diagnose

1. **Persistence enabled?** If `path` is None, OMS is in-memory only — restart loses local state; broker is truth.
2. **SQLite integrity:** File readable, no corruption errors on boot; check idempotency table for stuck reservations ([unknown-submission.md](./unknown-submission.md)).
3. **Event replay then broker reconcile:** the event log is the sole persistence authority; boot replays it before reconciling with the broker orderbook.
4. **Bracket legs:** Verify protective fields (`stop_loss_price`, `target_price`) restored from the event log.
5. **Writer lock:** Live mode single-writer — ensure no second live process shares SQLite.

## Recover

### A. Standard live restart (wired in `startup.py`)

1. Boot session; `_run_startup_reconciliation` pulls broker orderbook + positions.
2. `engine.reconcile` compares local vs broker (side-effect free).
3. Status refresh: cache updated from broker rows when status differs.
4. If no HIGH/CRITICAL drift → `session.start()` → READY.
5. If drift → kill switch trip → **do not** start; fix drift first.

### B. Manual reconcile (running session)

1. Fetch broker orderbook and positions.
2. Call `engine.reconcile(broker_orders=book, broker_positions=positions)`.
3. Apply intentional cache updates from broker for status mismatches.
4. Resolve UNKNOWN orders before clearing kill switch.

### C. Event-backed rebuild (`recover_trading_cache`)

1. `recover_trading_cache(event_store, cache)` — boot calls this before broker reconciliation.
2. Verify the boot log's `events_replayed` / `orders_recovered` against the expected event count.
3. Still run broker reconcile before live admission — projection alone is not sufficient for money.

### D. Feed + OMS

OMS recovery does **not** replace feed recovery. After restart, wait for `feed_status.ready` before live orders ([stale-feed.md](./stale-feed.md)).

### E. Order-stream DEGRADED (R01)

1. The order-stream watchdog (`FeedStaleMonitor`, `runtime/feed_monitor.py`) may mark readiness DEGRADED when the order stream looks dead while REST still answers. DEGRADED caused by the watchdog is recoverable: on reconnect, its `reset()` is wired into the reconnect hook (`startup.py`) and re-proves readiness — do **not** work around it by restarting into a fresh session unless recovery stalls.
2. Known limits (recorded at L0 review, fixes tracked in wave 1): readiness evidence in production is currently REST-health only (`SUBSCRIPTION_ACK`/`HEARTBEAT` have no caller), so a dead order websocket with healthy REST may never go DEGRADED; the probe runs synchronously on the poll thread with no timeout, so a hung REST call can stall polling.
3. After any DEGRADED episode, confirm the order stream actually recovered (not just REST) before admitting live orders, and note the episode in the incident audit below.

## Audit (post-incident)

1. Diff local orders vs broker export at T0 (restart) and T1 (ready).
2. List idempotency keys replayed (`orders.idempotency_replay` metric).
3. Confirm no orders submitted while session state was not READY.
4. Archive SQLite copy before manual edits.
5. Record deploy version and config hash (`AppConfig`).

## Related metrics & alerts

| Metric | Suggested alert |
|--------|-----------------|
| `kill_switch.tripped` at boot | immediate page |
| `orders.idempotency_replay` | spike after restart |
| `engine.errors.total` | persistence/subscriber errors |

See [metrics-catalog.md](../metrics-catalog.md).
