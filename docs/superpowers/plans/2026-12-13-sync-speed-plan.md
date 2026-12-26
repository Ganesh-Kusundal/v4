# Datalake sync speed — analysis, benchmark and correction plan

Date: 2026-12-13. Status: steps 1-3 implemented and measured (see "Result"); 4 skipped, 5-6 open.
Scope: `tradex sync` (`SyncService.converge`), 1-minute bars, Nifty 500.

## How the sync is built today

```
tradex sync (interfaces/cli.py)          Dhan only, hard-coded
  -> SyncService.converge                up to 10 passes inside one budget (480s default)
       scan  (GapDetector)               holes per symbol, classified
       sync  (per pass)
         _clip_ranges                    splits every hole PER TRADING DAY
         batches of 20 symbols
           ParallelHistoryFetcher        2 workers for Dhan, one HTTP call per range
           _covers / _keep               validate + keep only the hole minutes
           upsert                        conflict policy: a stored bar is never overwritten
  exit 1 when the budget is spent; the operator reruns the process
```

Multi-broker failover and tail-merge were removed on purpose on 2026-09-22
(`docs/superpowers/specs/2026-09-22-dhan-only-sync-design.md`): split routing,
blacklists, clip-merge and primary-wins collisions were the failure modes.

## Why it is slow (measured 2026-12-13, 9-session gap, ~500 symbols)

1. **One request per missing session.** `_clip_ranges` turns a 9-day hole into 9
   ranges and the fetcher sends one call per range. One call can carry the
   whole span: Dhan returns 9 sessions in 1.8s, 30 days in 2.4s.
2. **Two workers against a slow endpoint.** A Dhan call takes 1.1–2.4s, so two
   workers reach ~1 request/s. The 4/s limiter is never the constraint.
3. **Restart per budget.** Each 480s exit costs a reconnect, an instrument
   master load and a rescan (~15–25s), and needs someone to rerun it.
4. **Upstox is unused** although it is ~10x faster per call.

## Benchmark (read-only history calls, nothing written)

Harness: scratch script `bench_sync.py` (to be moved to `trading/benchmarks/`).
40 fresh symbols per run, extrapolated to 500.

| Shape | Workers | Measured | 500 symbols |
|---|---|---|---|
| Dhan, per-day ranges (today) | 2 | 90 calls / 51.5s for 10 symbols | ~43 min |
| Dhan, one span per symbol | 2 | 38.6s | ~8 min |
| Dhan, one span per symbol | 4 | 20.1s | ~4.2 min |
| Dhan, one span per symbol | 8 | 12.5s (3.2 req/s, limiter-bound) | ~2.6 min |
| Dhan, one span per symbol | 12 | 12.5s (no gain) | ~2.6 min |
| Dhan, 30-day span | 8 | 17.1s, one HTTP 429 in 40 | ~3.6 min |
| Upstox, one span per symbol | 2 / 4 / 8 / 16 | 3.5 / 2.8 / 3.1 / 2.8s (~14 req/s) | ~35–45s |
| Upstox, 30-day span | 8 | 6.3s | ~80s |
| Both, 20/20 split | 8 + 8 | 7.6s (Dhan-bound) | ~95s |

Per-call latency (median of 3): Dhan 1.12s (1d), 1.56s (5d), 1.84s (10d),
2.44s (30d). Upstox 0.08s, 0.10s, 0.12s, 0.21s.

Live confirmation: a real sync pass that happened to run with span coalescing
did 20 symbols per ~21s at 2 workers, against ~104s per 20 before.

## Broker evaluation

| | Dhan | Upstox |
|---|---|---|
| Per-request cap (1m) | 90 days | 30 days |
| Documented rate | 5 req/s, 100k/day | 50 req/s, 500/min, 2000 per 30 min |
| Measured throughput | 3.2 req/s (limiter), 429s appear at 8 workers | ~14 req/s |
| 500 symbols, gap <= 30d | ~2.6–3.6 min | ~35–80s |
| One year, 500 symbols | 2,000 calls, ~10 min | 6,000 calls, ~90 min (30-min quota) |
| Session end served | 15:14 on older days, 15:29 on recent ones (see below) | 15:29 |

So: Upstox for short gaps, Dhan for deep history. Upstox's 30-minute quota
allows four full-universe passes; its 500/min and 2000/30min windows are not
enforced in the `historical` rate-table row today and must be before bulk use.

## Two findings that constrain the design

- **The brokers do not return identical bars.** Over 21 sessions on 3 symbols:
  close identical in 63–97% of minutes, p95 difference <= 3 bps, max 16–24 bps;
  volume identical in 12–93% of minutes, totals within ~1%. Good enough for
  research, not byte-identical. Because the lake refuses to overwrite a stored
  bar with different content, **one broker must own a whole (symbol, day)**.
  No within-day merge, no failover mid-symbol.
- **Dhan's 15:14 ceiling is not constant** (n=3 symbols, one measurement).
  RELIANCE and ABCAPITAL: last 5 sessions served to 15:29, the 16 older ones to
  15:14. ATGL: all 21 sessions to 15:29. `BROKER_LIMITS.dhan_last_1m` and the
  CLAUDE.md claim treat 15:14 as fixed, so the lake drops minutes Dhan now
  serves. Needs a wider measurement before the constant is changed.

## Plan (each step ships alone, behind the same benchmark)

1. **Coalesce fetch spans.** Send one request per symbol when its holes fit the
   broker's cap; keep `_covers`/`_keep` on the per-day holes so the written rows
   do not change. Gate: rows written to a scratch lake are identical to the
   per-day path. Expected: 43 min -> ~8 min.
2. **Raise Dhan concurrency to 6.** 8 reached the limiter but drew a 429; 6
   keeps margin and `fetch_with_backoff` already retries. Expected: ~3 min.
3. **Add `--broker upstox` to `tradex sync`.** `SyncService` already takes
   `broker_name` and resolves Upstox's 15:29 ceiling. Enforce the 500/min and
   2000/30min windows first. Route by need: gap <= 30 days and within quota ->
   Upstox (~1 min); deeper -> Dhan in 90-day windows. Expected: ~40–80s.
4. **Do not rebuild "both" as failover.** If wanted, only as a static partition
   (each symbol owned by one broker for the run, split ~80/20 by throughput).
   Estimated ~35–40s, i.e. at most ~10s better than Upstox alone, for the
   complexity that was removed in September. Recommendation: skip; keep Dhan as
   the operator's fallback when Upstox is down or over quota.
5. **Finish in one process.** Once a full catch-up takes under 3 minutes the
   480s budget stops mattering; no code needed beyond steps 1–3.
6. **Re-measure the Dhan ceiling** over ~50 symbols x 30 days, then correct
   `dhan_last_1m` handling and CLAUDE.md.

## Result (steps 1-3, real `tradex sync` on an empty scratch lake)

500 symbols, 9 sessions, 1,619,640 rows each, no rate-limit errors:

| Command | Elapsed |
|---|---|
| before (per-day requests, 2 workers) | ~43 min |
| `tradex sync --broker dhan` (6 workers) | 250s |
| `tradex sync --broker upstox` (4 workers) | 103s |

Gate: on 8 symbols the span path wrote rows identical to what the old per-day
path had written to the real lake. Upstox-sourced days have the same stamps as
Dhan's (to 15:14), because `GapDetector` hard-codes Dhan's ceiling, so the
"complete day" question below is not forced yet.

Follow-up, same day: the next batch is now fetched while the current one is
written (writes stay on the lock-holding thread). Measured gain was small:

| Command | Elapsed | Rate-limit lines |
|---|---|---|
| `--broker dhan` (6 workers, batch 20) | 226s | 2 |
| `--broker dhan --workers 8 --batch-size 40` | 209s | 5 |
| `--broker upstox` | 94s | 0 |

The ~170s estimate for Dhan was wrong. A Dhan call is ~1.9s of server wait, so
throughput is workers/latency, and pushing it toward the limiter draws 429s and
backoff: Dhan settles near 3 calls/s in practice, i.e. about 3 minutes for 500
symbols. 100s is not reachable on Dhan; it is on Upstox. Defaults were left at
6 workers / batch 20.

What is left of the time on Upstox is the lake write: ~3s per 20-symbol batch, ~75s of
each run. On Upstox that is now most of the run; it is the next thing to fix.

## Decisions needed

- Should Upstox become the default source for recent days? Its days carry
  375 bars (to 15:29) while Dhan-sourced days carry 360 (to 15:14), so the
  lake's "complete day" definition has to follow the choice.
- Skip step 4?

## Known loose end

`SPLPETRO` fails on every pass with an empty series. Per the contested-symbol
lesson this is probably a wrong resolution, not missing data; not investigated.
