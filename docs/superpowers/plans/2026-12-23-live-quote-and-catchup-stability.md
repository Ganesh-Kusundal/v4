# Live Quote and Catch-up Stability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** During market hours every closed minute reaches the lake within two minutes, and one broker hiccup no longer starts a chain that stops everything else.

**Architecture:** Live work comes first. A repair fetches only the stocks that lost bars and never holds the lake while it waits on the network. Interactive broker calls fail fast; background calls wait their turn. One flush writes everything that is waiting and touches only the rows it needs.

**Tech Stack:** Python 3.13, pandas/pyarrow, FastAPI, pytest; TypeScript, vitest.

**Spec:** the "Root cause" and "Design" sections of this file.

---

## Root cause (2026-12-23, measured)

One small fault feeds the next:

```
UI reconnect loop + one quote call per instrument per reconnect
  → Dhan answers 429 → our own limiter blocks Dhan quotes for 130 s
  → the index quote group is silent
  → the live syncer refetches history for ALL 500 stocks from Upstox
  → Upstox budget spent (500/min, 2,000/30 min) → our own refusals open the circuit breaker
  → the refetch fails and is retried
  → meanwhile the refetch holds the lake lock, so live bars cannot be written
```

| # | Cause | Evidence | Status |
|---|---|---|---|
| 1 | `StreamClient` opens a new socket while a reconnect timer waits, and a replaced socket reconnects on close | Replay of the real client: 1 open/min healthy, 59/min after a drop plus one mount, 178/min after the third; log: up to 513 `/api/stream` accepts a minute | Proven |
| 2 | `_snapshot` asks for quotes one instrument at a time | 60 instruments → 120 `get_quote` calls for one reconnect | Proven |
| 3 | A Dhan 429 stops all Dhan quotes for 130 s | One fake 429 → zero calls for 135 s. Dhan says retry after 1 second | Proven offline |
| 4 | Any silent quote group, even the 11 indices, refetches every stock | Every trigger since 11:38 IST was index-only; each started a 500-stock run | Proven |
| 5 | Stored live bars never count as present: the gap detector drops `provisional` rows, so one stock losing one minute means every stock is fetched | 5 stocks, one lost a minute: 5 fetched; same bars marked authoritative: 1 fetched | Proven |
| 6 | `converge` holds the lake lock for its whole run, network waits included | A waiting write went from 0.03 s to 4.03 s behind a 4 s run; live process sample: 72 of 72 in the lock | Proven |
| 7 | The write path walks every stored row of the month for each stock | 500 stocks, one minute: 21.4 s, 73% in `_merge_partition`. Narrowed prototype about halves the write with identical results | Proven |
| 8 | Our own "budget spent" refusals count as broker failures and open the breaker | 475 calls fine, 5 local refusals, then "breaker open" with no venue failure | Proven |
| 9 | Waiting minutes are written one per call, and minutes that history already stored are offered again and refused as conflicts | One minute 21.4 s, ten minutes in one call 29.1 s. Status at 12:09 IST: 447 bars refused in one write, 3,267 refused in total, 8,615 waiting | Measured; refusals seen live |

Seen but not proven: the exact share of each cause in the 11:04–11:09 IST event-loop stall, and who sent signal 9 to the backend at 11:38 IST.

**Venue rules** (read 2026-12-23):

- Dhan: quotes 1 request a second, up to 1,000 instruments in one request, shared by LTP/OHLC/Quote; data APIs 5 a second; option chain one per 3 s for each underlying and expiry; after a breach, retry after 1 second. No long lockout is documented. <https://docs.dhanhq.co/api/v2/rate-limits>
- Upstox: 50/s, 500/min, 2,000/30 min per API per user; one bulk quote request takes up to 500 keys; repeated breaches can lead to a temporary suspension; at most two feed connections per user. <https://upstox.com/developer/api-documentation/rate-limiting/>

## Design

**Chosen:** fix each link of the chain in the module that owns it. No new process, store or dependency.

**Considered:**

- *Fix only the UI loop.* Removes today's largest trigger, but any other index outage still starts a 500-stock refetch.
- *WebSocket feed as the main quote source.* The right long-term direction, but it needs stable feed logins first (Dhan's feed login fails today with "Invalid TOTP").
- *An append-only file for today's bars.* Fastest writes, but every reader must learn a second source. Not needed if Task 10 passes.

**Rules that stay:**

- `GapDetector` keeps ignoring provisional rows, and `CONFLICT_REJECT` keeps its meaning. Both are pinned by tests.
- Interactive calls keep the 2 s wait limit.

## Global Constraints

- Work in place on the current branch. The shared `.venv` imports this checkout, so tests run from a git worktree test the wrong code.
- `live_sync.py`, `test_live_sync.py` and `resilience.py` hold uncommitted earlier work. Commit it on its own before Task 1, with the user's approval. Never stage other sessions' files.
- Tests make no real broker call and never write to the real lake (`tmp_path` only).
- New tests go into the existing test files named below.
- Test command: `PYTHONDONTWRITEBYTECODE=1 TRADEX_LIVE_SYNC_ENABLED=0 .venv/bin/python -B -m pytest -c pyproject.toml -q -p no:cacheprovider <files>`
- Before each commit: `.venv/bin/ruff check <changed files>` and `.venv/bin/lint-imports` (15 kept, 0 broken).
- Log broker failures by class name only; messages can carry URLs or tokens.
- Commit trailer: `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`. Push only when the user asks.
- Do not restart the backend without the user's approval.

## Review Focus

1. A refetch and the live writer write the same minute at once → both finish, the history bar wins, nothing is lost (Task 4).
2. Both brokers are silent for an hour → repairs stay under 1,900 Upstox calls per 30 minutes (Task 5).
3. One stock always fails (BOSCHLTD returns HTTP 400 today) → its retries do not stop the next morning's full run (Task 5).
4. The market closes with provisional bars stored → one full run after the close replaces them (Task 5).
5. A 429 from the venue itself → still counts against the breaker (Task 6).

## File map

| File | Change |
|---|---|
| `vibe-trading/frontend/lib/stream.ts` | one socket, one timer |
| `market_data/src/tradex_market_data/sync_service.py` | no lake lock around a whole run |
| `market_data/src/tradex_market_data/parquet_storage.py` | merge only the rows that collide |
| `market_data/src/tradex_market_data/live_sync.py` | one flush for all waiting bars; narrow repairs; own health key |
| `market_data/src/tradex_market_data/parallel_fetcher.py` | background calls wait for budget |
| `market_data/src/tradex_market_data/feed/router.py` | log when a broker is benched |
| `domain/src/tradex_domain/{errors,rate_limiting}.py`, `brokers/src/tradex_brokers/common/{resilience,rate_table}.py` | local refusals, cooldown length |
| `interfaces/src/tradex_interfaces/routes/{stream,lake_query}.py` | batch snapshot; `sync_lock` on gap sync |

---

### Task 1: One socket and one timer in the UI stream client

**Files:**
- Modify: `vibe-trading/frontend/lib/stream.ts` (`StreamClient`)
- Test: `vibe-trading/frontend/lib/__tests__/stream.subscriptions.test.ts`

**Interfaces:**
- Consumes: the file's `FakeWS` (`made`, `open()`, `drop()`, `receive()`) and `client()`.
- Produces: no public API change.

- [ ] **Step 1: Write the failing tests** (fake timers)

```ts
it("a subscribe during backoff does not open a second socket", () => {
  // open, drop, subscribe again before the timer fires
  expect(FakeWS.made.length).toBe(1);
  // run the backoff timer once
  expect(FakeWS.made.length).toBe(2);
});

it("a replaced socket does not reconnect when it closes", () => {
  // drop #1, let #2 open, then fire #1's onclose again and advance 60 s
  expect(FakeWS.made.length).toBe(2);
});

it("backoff grows until a message arrives", () => {
  // three rounds of open + drop with no message: delays strictly increase
  // a round with receive() before drop: the next delay is back to the first one
});
```

- [ ] **Step 2: Run them, expect FAIL**

`cd vibe-trading && npm run test:frontend -- frontend/lib/__tests__/stream.subscriptions.test.ts`

- [ ] **Step 3: Implement in `StreamClient`**
  - `ensureConnected()` returns if disposed, or if `ws` or `reconnectTimer` is set.
  - `connect()` clears `reconnectTimer` first and returns if `ws` is set.
  - `onclose` returns at once when `this.ws !== ws`.
  - Move `attempt = 0` from `onopen` to the first `onmessage`.

- [ ] **Step 4: Run the test above and `stream.feedlive.test.ts`, expect PASS**

- [ ] **Step 5: Commit** `fix(ui): keep one stream socket and one reconnect timer`

---

### Task 2: A sync no longer holds the lake lock while it waits

**Files:**
- Modify: `market_data/src/tradex_market_data/sync_service.py` (`converge`, `_converge_unlocked`, the comment in `sync`)
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_run_catchup`)
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py` (gap-sync route)
- Test: `trading/tests/datalake/test_sync_service.py`, `market_data/tests/test_live_sync.py`, `interfaces/tests/test_w1e_route_correctness.py`

**Interfaces:**
- Consumes: `sync_lock(root)`, which raises `SyncLocked`; `upsert` already takes `lake_lock` for each write.
- Produces: `converge(...)` with the same signature and no lock of its own. Callers take `sync_lock(root)`. `cli.py` and `universe_sync.py` already do; do not put it inside `converge`, or those callers refuse themselves.

- [ ] **Step 1: Write the failing tests**

```python
def test_live_write_finishes_while_a_sync_waits_on_the_broker(tmp_path):
    # the broker's history() blocks on an Event; converge runs in a thread
    # upsert one bar for another symbol from the test thread, in a second thread
    writer.join(timeout=2)
    assert not writer.is_alive()

def test_catchup_reports_sync_locked_when_another_sync_runs(tmp_path):
    with sync_lock(tmp_path):
        syncer._run_catchup(NOW)
    assert syncer.status()["catchup_error"].startswith("sync_locked:")
    assert syncer.status()["catchup_retry_at"] is not None

def test_gap_sync_refuses_while_another_sync_runs(...):
    assert body["error"] == "sync_locked"
```

- [ ] **Step 2: Run them, expect FAIL** (the first one times out)

- [ ] **Step 3: Implement.** Merge `_converge_unlocked` into `converge` without `lake_lock`. Wrap only the `svc.converge(...)` call in `with sync_lock(root):` in `_run_catchup` and in the gap-sync route; both already handle `SyncLocked`. Correct the docstrings and the comment that name the old lock. Known effect: a `tradex sync` started while a live catch-up runs is now refused with "another sync is running"; rerun it.

- [ ] **Step 4: Run, expect PASS**, plus `market_data/tests/test_lake_writer.py`, `market_data/tests/test_lake_atomicity.py`, `trading/tests/interface/test_lake_gap_sync_parity.py`

- [ ] **Step 5: Commit** `fix(sync): stop holding the lake lock for a whole sync`

---

### Task 3: Merge only the rows that collide

**Files:**
- Modify: `market_data/src/tradex_market_data/parquet_storage.py` (`_merge_partition`)
- Test: `trading/tests/datalake/test_ingestion_contract.py`

**Interfaces:**
- Produces: `_merge_partition(self, existing, incoming, *, conflict: str, symbol: str) -> _MergeOutcome`, unchanged signature and counts. Row order inside a file may change; `read()` sorts by symbol and timestamp.

- [ ] **Step 1: Write the tests**

```python
@pytest.mark.parametrize("policy", [CONFLICT_REPLACE, CONFLICT_REJECT])
@pytest.mark.parametrize("case", ["new", "duplicate", "conflict", "promotion", "mixed"])
def test_merge_outcome_is_the_same_beside_a_full_month(policy, case):
    # same incoming rows, merged into (a) only the colliding rows, (b) a full month
    assert (big.written, big.duplicates, big.conflicts) == (small.written, small.duplicates, small.conflicts)
    assert len(big.merged) == len(month) + new_rows

def test_one_new_bar_does_not_inspect_the_whole_month(monkeypatch):
    # count rows passed to _value_signature / _signatures
    assert inspected <= 2
```

- [ ] **Step 2: Run them.** The first passes today and guards the behaviour; the second FAILS.

- [ ] **Step 3: Implement**

```python
hit = existing["timestamp"].isin(incoming["timestamp"])
# run the existing logic on existing[hit] only, giving `out`
merged = existing if out.written == 0 else pd.concat([existing[~hit], out.merged], ignore_index=True)
```

- [ ] **Step 4: Run, expect PASS**, plus all of `trading/tests/datalake` and `market_data/tests/test_lake_writer.py`

- [ ] **Step 5: Commit** `perf(lake): merge only the rows an upsert collides with`

---

### Task 4: One flush writes everything that is waiting

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_drain_pending`)
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Consumes: `_drop_stored(df) -> DataFrame`, `_write_rows(df) -> bool`, `_catchup_cutoff_ist`. `_drop_stored` costs 0.7 s for 500 stocks.
- Produces: `_pending_flushes` holds one merged entry after a drain starts.

- [ ] **Step 1: Write the failing tests**

```python
def test_waiting_minutes_are_written_in_one_upsert():
    # queue 3 minutes, drain once
    assert store.upsert.call_count == 1
    assert syncer.status()["bars_pending"] == 0

def test_bars_history_already_stored_are_dropped_before_the_write(tmp_path):
    # real store: authoritative 09:20 stored, live 09:20 (other price) and 09:21 queued
    assert closes == {"09:20": HISTORY_CLOSE, "09:21": LIVE_CLOSE}
    assert syncer.status()["bars_rejected"] == 0
    assert quarantine_files(tmp_path) == []

def test_failed_merged_flush_keeps_every_bar_for_the_retry():
    # the first upsert raises OSError, the second works
    assert written_minutes == {"09:20", "09:21", "09:22"}

def test_bars_given_up_on_are_scheduled_for_repair():
    # upsert always fails, _MAX_FLUSH_ATTEMPTS drains
    assert syncer._repair_at is not None

def test_history_write_racing_a_live_flush_loses_nothing(tmp_path):
    # history stores 09:20 between _drop_stored and upsert; 09:21 must still be written
    assert closes == {"09:20": HISTORY_CLOSE, "09:21": LIVE_CLOSE}
```

- [ ] **Step 2: Run them, expect FAIL** (the race test may pass already through `_write_unstored`; keep it)

- [ ] **Step 3: Implement.** At the top of each loop in `_drain_pending`, under `_lock`, replace all entries with one: `pd.concat` of the frames, the highest `attempts`, no `next_attempt`. Keep the current back-off check on the first entry before merging. Then drop rows at or before `_catchup_cutoff_ist`, call `_drop_stored`, and pass the rest to `_write_rows`. Keep `bars_pending` counting the queued rows, not the reduced ones. When attempts run out, call `_schedule_repair(latest minute in the batch)`.

- [ ] **Step 4: Run all of `test_live_sync.py`, expect PASS** (`test_flush_queue_is_bounded` and `test_flush_retries_stop_after_max_attempts` included)

- [ ] **Step 5: Commit** `fix(live-sync): write all waiting bars in one flush`

---

### Task 5: Repairs fetch only the stocks that lost bars

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py`
- Test: `market_data/tests/test_live_sync.py`

**Interfaces:**
- Produces (`symbols=None` means every stock; an empty set means the benchmarks only):
  - `_schedule_repair(self, lost: datetime, symbols: set[str] | None = None) -> bool`
  - `_start_catchup(self, now_ist: datetime, symbols: set[str] | None = None) -> None`
  - `_run_catchup(self, now_ist: datetime, symbols: set[str] | None = None) -> None`
  - `_full_run_due(self, now_ist: datetime) -> bool`
  - state: `_repair_symbols: set[str] | None`, `_retry_symbols: set[str] | None`, `_full_run_at: datetime | None` (replaces `_last_catchup_success_date`), `_large_run_at: datetime | None`
  - constants: `_LARGE_REPAIR = 100`, `_REPAIR_SPACING = timedelta(minutes=10)`, `_CLOSE_RUN = dt_time(15, 36)`
  - A run is *large* when it would fetch more than `_LARGE_REPAIR` stocks (`None` counts as `len(self._instruments)`). Three large runs of 500 stocks in 30 minutes are 1,500 calls, under Upstox's 2,000.

- [ ] **Step 1: Write the failing tests**

```python
def test_silent_index_source_repairs_no_stocks(): 
    assert started == [(datetime(2026, 12, 16, 12, 58), set())]

def test_benchmark_only_repair_makes_no_stock_history_call():
    # _run_catchup(NOW, symbols=set())
    assert converge_calls == []
    assert benchmark_calls == 1

def test_repair_fetches_only_the_stocks_with_a_lost_bar():
    # 3 stocks, one bar with volume None
    assert started[0][1] == {"RELIANCE"}

def test_waiting_repairs_add_their_stocks_together():
    # {"TCS"} then {"INFY"} -> {"TCS", "INFY"}; then None -> None

def test_retry_covers_only_the_stocks_that_failed():
    # report.failed == {"TCS": "budget_exhausted"}
    assert started[-1][1] == {"TCS"}

def test_hour_long_outage_stays_inside_the_upstox_window():
    # 500 stocks, every poll silent for 60 minutes, every run fails and is retried
    assert max_large_runs_in_any_30_minutes <= 3

def test_backoff_still_holds_a_due_full_run():
    # retry_at in the future, new trading day
    assert started == []

def test_narrow_run_does_not_move_the_cutoff():
    assert syncer.status()["catchup_cutoff_ist"] == before

def test_always_failing_stock_does_not_block_the_next_days_full_run():
    # a retry for {"BOSCHLTD"} is pending at 09:15 the next trading day
    assert started[-1][1] is None

def test_one_full_run_after_the_close():
    # loop checks at 15:35, 15:36, 15:40 on a trading day, then on a holiday
    assert full_runs == 1
```

- [ ] **Step 2: Run them, expect FAIL**

- [ ] **Step 3: Implement**
  - `_poll_once`: for each silent source, pass the symbols of `self._instruments` whose ids are in that quote group. The index group gives an empty set.
  - `_submit_flush`: pass the symbols of the rows with no volume. `_drain_pending` (the give-up from Task 4): pass the batch's symbols.
  - `_schedule_repair`: join with the waiting set; `None` wins.
  - `_full_run_due`: false when `_full_run_at` is `None` (the boot run in `_run_loop` sets it) or the day is not a trading day. True when `_full_run_at` is on an earlier date and the live session has started. True at or after `_CLOSE_RUN` when `_full_run_at` is before today's `_CLOSE_RUN`.
  - `_maybe_retry_catchup`: the in-progress and back-off checks stay first, so a back-off still holds every trigger. Then decide first and change state after:
    1. A full run is due → start it to `now` with `symbols=None`, set `_full_run_at`, clear `_retry_symbols`. Reset the aggregator only when `_full_run_at` was on an earlier date (today's new-day rule).
    2. Otherwise a retry is waiting → start it for `_retry_symbols`, joined with the symbols of a due repair (today's retry also covers the waiting repair).
    3. Otherwise a repair is due → start it to its end time with `_repair_symbols`.
    For 2 and 3: a large run that would start less than `_REPAIR_SPACING` after `_large_run_at` does not start and leaves the waiting retry and repair untouched. Set `_large_run_at` whenever a large run starts, the boot run and full runs included.
  - `_run_catchup`: filter `self._instruments` by symbol; skip `converge` when nothing is left; always run the benchmarks. Stocks to retry after an incomplete run: `set(report.failed)`; the same `symbols` again when the report names none or the run raised; an empty set when only the benchmarks failed. Move `_catchup_cutoff_ist` only when `symbols is None`.
  - `_run_loop`: the boot run sets `_full_run_at`; delete the new-day block (rule 1 replaces it) and `_last_catchup_success_date`.
  - The three existing repair tests replace `_start_catchup` with a one-argument stub; give the stub a second parameter. Their expected times stay the same.

- [ ] **Step 4: Run all of `test_live_sync.py`, expect PASS**

- [ ] **Step 5: Commit** `fix(live-sync): repair only the stocks that lost bars`

---

### Task 6: Our own rate limit is not a broker failure

**Files:**
- Modify: `domain/src/tradex_domain/errors.py` (`RateLimitError`), `domain/src/tradex_domain/rate_limiting.py` (`acquire_detail`)
- Modify: `brokers/src/tradex_brokers/common/resilience.py` (`CircuitBreaker.request`, `ResiliencePipeline.send`)
- Modify: `market_data/src/tradex_market_data/parallel_fetcher.py` (`_stitch_windows`)
- Test: `brokers/tests/common/test_resilience.py`, `brokers/tests/common/test_rate_budget.py`, `brokers/tests/test_upstox_client.py`, `market_data/tests/test_parallel_fetcher_deadline.py`

**Interfaces:**
- Produces:
  - `RateLimitError(message, *, retry_after: float = 0.0, local: bool = False)`; existing one-argument calls keep working.
  - `is_local_refusal(exc: BaseException) -> bool` in `tradex_domain.errors` (the breaker and the fetcher both use it): true for `BudgetExhaustedError` or a `RateLimitError` with `local=True`.
  - `acquire_detail` returns the remaining cooldown seconds as `retry_after` for `reason == "cooldown"`; `send` passes it on with `local=True`.
  - `ParallelHistoryFetcher._history_within_budget(inst, ws, we)` and `_MAX_BUDGET_WAIT_S = 65.0` (one Upstox minute window plus 5 s).

- [ ] **Step 1: Write the failing tests**

```python
def test_local_refusals_never_open_the_breaker():
    # 20 BudgetExhaustedError through CircuitBreaker.request
    assert breaker.state == "closed"

def test_venue_rate_limit_still_opens_the_breaker():
    # failure_threshold times RateLimitError("429")
    assert breaker.state == "open"

def test_local_refusal_gives_back_the_half_open_probe():
    # half-open: one local refusal, then a good call
    assert result == "ok"

def test_cooldown_refusal_says_how_long():
    assert 0 < outcome.retry_after <= COOLDOWN

def test_spent_budget_reaches_the_caller_of_history():
    # UpstoxClient history with an exhausted limiter
    with pytest.raises(BudgetExhaustedError): ...

def test_history_waits_for_the_budget_then_succeeds(monkeypatch):
    # first call raises BudgetExhaustedError(retry_after=45.8), sleep is recorded
    assert slept == [45.8]
    assert "RELIANCE" in str(results)

def test_history_does_not_wait_past_the_deadline_or_the_cap(monkeypatch):
    # retry_after=600, and separately a deadline 10 s away with retry_after=45
    assert slept == []
```

- [ ] **Step 2: Run them, expect FAIL**

- [ ] **Step 3: Implement.** In `CircuitBreaker.request`, a local refusal is re-raised without recording a failure and lowers `_half_open_calls` again. `_history_within_budget` catches only local refusals with `retry_after > 0`: it sleeps for `retry_after` and calls again while the total wait stays within `_MAX_BUDGET_WAIT_S` and the deadline; otherwise it raises as today. `_stitch_windows` calls it instead of `self._broker.history`. Correct the Upstox `historical` comment in `rate_table.py`: the client waits 2 s, the fetcher waits for the window.

- [ ] **Step 4: Run, expect PASS**, plus `brokers/tests` and `market_data/tests/feed/test_router.py`

- [ ] **Step 5: Commit** `fix(brokers): stop counting our own rate limit as a broker failure`

---

### Task 7: Dhan cooldown that matches Dhan's rule

**Files:**
- Modify: `brokers/src/tradex_brokers/common/rate_table.py`
- Test: `brokers/tests/common/test_rate_budget.py`

- [ ] **Step 1: Write the failing test**

```python
from tradex_brokers.common.rate_table import DHAN_RATE_TABLE

@pytest.mark.parametrize("bucket", ["quotes", "option_chain", "options_historical"])
def test_dhan_data_cooldown_is_short(bucket):
    assert DHAN_RATE_TABLE[bucket]["cooldown_seconds"] == 5.0

@pytest.mark.parametrize("bucket", ["orders", "admin"])
def test_dhan_order_and_admin_cooldown_is_unchanged(bucket):
    assert DHAN_RATE_TABLE[bucket]["cooldown_seconds"] == 130.0
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Change the three values from 130 to 5.0.** Comment: Dhan asks for a retry after 1 second; 5 s leaves room for a second client on the same account.
- [ ] **Step 4: Run `brokers/tests`, expect PASS**
- [ ] **Step 5: Commit** `fix(dhan): shorten the quote cooldown to match Dhan's limits`

---

### Task 8: One batch call per stream snapshot

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/stream.py` (`_snapshot`, the socket loop)
- Test: `interfaces/tests/test_w3d_snapshot_readonly.py`, `interfaces/tests/test_stream_registry_resume.py`

**Interfaces:**
- Consumes: `data_broker(session).quote_batch(instruments) -> dict[InstrumentId, Quote]`. Dhan and Upstox support it; the paper broker raises, and some exchanges (MCX) may not be served by it.

- [ ] **Step 1: Write the failing tests**

```python
def test_snapshot_uses_one_batch_call():
    # 60 instruments, the batch returns all of them
    assert (broker.batch_calls, broker.quote_calls) == (1, 0)
    assert len(sent_quotes) == 60

def test_snapshot_asks_singly_only_for_what_the_batch_left_out():
    # 3 instruments, the batch returns 2
    assert (broker.batch_calls, broker.quote_calls) == (1, 1)
    assert len(sent_quotes) == 3

def test_snapshot_without_batch_support_asks_one_by_one():
    # quote_batch raises NotImplementedError, 3 instruments
    assert broker.quote_calls == 3
    assert len(sent_quotes) == 3

@pytest.mark.parametrize("error", [RateLimitError("x"), BudgetExhaustedError("x")])
def test_rate_limited_snapshot_does_not_fan_out(error):
    # quote_batch raises the error
    assert broker.quote_calls == 0

def test_large_selection_is_cut_into_calls_of_500():
    # 501 instruments
    assert broker.batch_calls == 2

def test_replaced_socket_ends_without_a_traceback(caplog):
    # same client id connects twice
    assert "Traceback" not in caplog.text
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement.** In `_snapshot`, one worker thread calls `quote_batch` for up to 500 instruments at a time (Upstox's limit for one request). A rate-limit or budget error ends the quote part with nothing sent. Any other error, or an instrument the batch did not return, goes to `get_quote` as today. Depth stays per instrument and optional, and the `iid in self.wanted` check before each send stays. In the socket handler, catch the `RuntimeError` whose text starts with `WebSocket is not connected` beside `WebSocketDisconnect` (289 of these tracebacks in today's log); re-raise any other `RuntimeError`.
- [ ] **Step 4: Run both files, expect PASS**
- [ ] **Step 5: Commit** `perf(stream): fetch snapshot quotes in one batch`

---

### Task 9: UI quote failures no longer bench the live syncer

**Files:**
- Modify: `market_data/src/tradex_market_data/live_sync.py` (`_collect_quotes`)
- Modify: `market_data/src/tradex_market_data/feed/router.py`
- Test: `market_data/tests/test_live_sync.py`, `market_data/tests/feed/test_router.py`

**Interfaces:**
- Consumes: `QuoteService.quotes(ids, broker=..., pin=True, health_key=...)`; `health_key` exists and has no caller yet.

- [ ] **Step 1: Write the failing tests**

```python
def test_live_poll_uses_its_own_health_key():
    assert {c["health_key"] for c in service.calls} == {"live_sync"}

def test_benching_a_broker_is_logged_by_class_name(caplog):
    # RateLimitError("secret-token") once, then a second call while benched
    assert caplog.text.count("RateLimitError") == 1
    assert "secret-token" not in caplog.text
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement.** Pass `health_key="live_sync"`. In the router, log one warning (broker, capability, class name, seconds) where `health.record_failure` benches a broker.
- [ ] **Step 4: Run both files, expect PASS**
- [ ] **Step 5: Commit** `fix(live-sync): keep its broker health apart from the UI's`

---

### Task 10: Check it live

Needs the user's approval to restart the backend, and an open market.

- [ ] **Step 1: Run the full suites of the touched packages.** `domain/tests brokers/tests market_data/tests interfaces/tests trading/tests/datalake`, then `cd vibe-trading && npm run test:frontend`. Expected: no new failure against the same run before Task 1.
- [ ] **Step 2: Restart the backend and reload every UI tab** (an open tab keeps running the old client).

```bash
launchctl kickstart -k gui/$(id -u)/com.tradex.backend
```

- [ ] **Step 3: Watch 30 minutes of market** through `/api/market/live-sync/status`, `/api/system/status` and the log. Pass:

| Measure | 2026-12-23, broken | Pass |
|---|---|---|
| `/api/stream` accepts per minute | up to 513 | under 5 per open tab |
| Age of `last_bar_minute` | 18 min | 2 min or less |
| `bars_pending` | 7,096 | back under 600 each minute |
| Upstox history calls in 30 min | 1,576 and rising | about 1,000 in the first 10 minutes (boot run plus one repair), then flat |
| 500-stock runs after boot | every 6–10 min | one, about 10 minutes after boot (the first bar of every stock has no volume), then none without an Upstox outage |
| "Circuit breaker is OPEN" for history | 180 | 0 |

- [ ] **Step 4: Check after 15:36 IST** that one full run finished and no provisional bar of today is left.
- [ ] **Step 5: Decide.** If the event loop still stalls while a run is on, plan moving catch-up into its own process. Otherwise stop here.

---

## Not in this plan

- A quote budget reserved for the live syncer, or a default cache age on `POST /market/quotes` (parity tests pin today's behaviour).
- OrderFlowScalper's use of this backend. It shares the same broker budget and is another project.
- Remembering used rate budget across a restart. A restart in mid-session can still meet the venue's own 30-minute limit.
- WebSocket feed as the main quote source, backend log rotation, the 8,518 old quarantine files, BOSCHLTD's HTTP 400, Dhan's "Invalid TOTP" on feed login.
