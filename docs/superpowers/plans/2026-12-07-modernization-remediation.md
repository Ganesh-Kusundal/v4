# Modernization Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Status update 2026-12-08 (evening):** Increments 0-5 code landed 2026-12-07/08 (commits b06d8ccb..28476f02); spec 0006 frontend remainder, spec 0007 P1 (lake door, bridge retired) and P2 (quant relocation, TS engines deleted) landed 2026-12-08 (HEAD accf4c84). Fresh battery at accf4c84: backend TS 276/276; frontend vitest 1059/1059; lake Python 63/63; lint-imports 16/16. Inc6 remains open by design (operator workload unrecorded). Inc7 code boxes stay checked; the browser golden-path, clean-clone compose, crash-drill, and Python 3.12 CI evidence runs remain operator-gated per `docs/architecture-review/2026-12-08-inc7-remainder-audit.md`. No live/broker exercise is authorized.

**Goal:** Close the confirmed-open findings from the second modernization review in dependency order, land the in-flight Finding 3 race slice cleanly, and make the full application reproducible from this repository, without optimising or replacing infrastructure before correctness gates pass.

**Architecture:** Report 1's target stands (keep modular Python core, broker ports, durable SQLite execution, separate data gateway). This plan is the remediation sequence from Report 2 section 8, expanded into independently reviewable increments. Each increment lands with failing regressions first, then the fix, then the exit gate evidence. No increment changes public behaviour except the explicitly corrected defects.

**Inputs:**

- `docs/architecture-review/2026-12-07-platform-modernization-assessment.md` (Report 1: topology, target architecture, ranked findings 1-16)
- `docs/architecture-review/2026-12-07-platform-modernization-assessment-2.md` (Report 2: re-audit verdicts, errata, new findings X1-X8, recommended sequence)

**Tech Stack:** Python 3.13 (`uv run pytest -c pyproject.toml`, never bare pytest), TypeScript (`cd vibe-trading && npm run lint`, `./node_modules/.bin/tsx --test`), `.venv/bin/lint-imports`, `.venv/bin/ruff`.

## Global Constraints

- Work in the main checkout on branch `feat/intraday-edge-rebuild`. No git worktree for Python tasks (editable venv `.pth` files point at the main checkout).
- No service is started or restarted, no broker is contacted, and no order is sent to a venue during any increment in this plan unless that increment's exit gate explicitly requires a recorded-feed or paper exercise. Venue writes disabled during validation.
- One defect per change inside an increment where practical; every fix lands with its regression test first (red), then green.
- Evidence discipline (Report 2 X2): every count, median and total quoted in a commit message, PR or doc update is date-stamped, states dirty-tree scope, and is re-run at that slice boundary. Never carry forward Report 1 E5/C4 numbers.
- Rollback for code-only increments is revert to the preceding increment. Rollback for durable schema/state changes requires the tested migration/backup path first. Never roll back by deleting durable state, dropping unknown orders, weakening a gate, or blindly resubmitting.
- HTTP errors must distinguish validation, unsupported capability, temporary unavailability, and uncertain order outcome (Report 1 B2). Research outputs must carry real provenance and gaps; absent validation stays absent.
- Scope is the single-operator, single-host deployment. No distributed transport, Redis/Kafka, new OMS, or SQLite replacement is in scope for this plan.

## Increment Map

| # | Increment | Closes | Depends on |
|---|---|---|---|
| 0 | Land Finding 3 slice (fix N1, route status, ack-failure coverage) | F3 fully; X1, N4 | - |
| 1 | Reproducibility and launch contract (Vibe ownership, restrictions route, bridge, CI) | F14; errata 6 | 0 recommended first (clean base) |
| 2 | Order intent and admission safety (uncertain state, reservations, resolver exclusion, fail-closed startup) | F1, F2, F4; X3 | 0 |
| 3 | Feed and stream correctness (recovery epoch, WS writer, LiveHub backlog) | F6, F7; X5 | 0 |
| 4 | Shared data and research semantics (scanner identity/clock, bucket parity, protection conservation, honest research) | F8-F13; X6, X7 | 1 for TS work in-repo |
| 5 | BFF and WS relay authentication | X4 | 1 |
| 6 | Profile-led optimisation (only on measured evidence) | C3 contract | 0-5 gates green |
| 7 | Release verification (browser, recorded-feed E2E, crash/restart, deployment) | Report 1 D2 increment 7 | 0-5 |

Increments 2 and 3 are independent of each other and may run in parallel lanes once Increment 0 lands. Increment 4's Python parts are independent; its TS parts need Increment 1's tracking decision. Increment 5 may merge into Increment 1 or stand alone, but must be an explicit decision before any live reliance.

---

## Increment 0: Land the Finding 3 race slice

**Scope:** Close N1, fix route status reporting, add append-failure coverage, re-verify, commit the existing uncommitted slice as one reviewed increment.

Files (already dirty, plus tests):

- `execution/src/tradex_execution/engine.py` (per-order lock commits, deferred append/publish, cancel/modify latest-re-read)
- `execution/src/tradex_execution/order_manager.py`, `recovery.py`, `trading_cache.py`
- `interfaces/src/tradex_interfaces/routes/orders.py` (status passthrough)
- `trading/tests/execution/test_order_mutation_races.py` (untracked, 347 lines)
- `trading/tests/execution/test_kill_switch_cancels_unknown.py`, `test_order_recovery_ordering.py` (dirty)

Tasks:

- [x] Reproduce N1 deterministically: fill thread parked in durable append holding the per-order lock, cancel blocks committing, append fails, deferred trip re-cancels a still-ACK order (duplicate venue cancel `['race-order', 'race-order']`). Pin with the two failing parametrizations.
- [x] Decide and implement the append-failure policy for cancel/modify acknowledgements: commit must converge live projection and durable replay when the ack append fails, without re-dispatching a second venue cancel for a still-working order. Mirror the modify path's append-before-project asymmetry deliberately; document the chosen semantics in code.
- [x] Fix the test design whose release path depends on the blocked thread (release must be reachable while the lock is held).
- [x] Add append-failure regression coverage for both cancel and modify acknowledgements (live projection == replayed projection, venue call count == 1).
- [x] Route status passthrough: `routes/orders.py` returns the engine's actual order status instead of hardcoded `CANCELLED_STATUS`/`MODIFIED_STATUS`, so a terminal-fill-wins outcome reads FILLED to the client. Regression test per route.
- [x] Re-run exit gate (below) and commit. If N1 cannot be closed cleanly in this increment, revert the slice instead of carrying uncommitted drift forward (Report 2 section 8, step 0).

Exit gate:

```bash
.venv/bin/python -m pytest -c pyproject.toml trading/tests/execution/test_order_mutation_races.py -q -p no:cacheprovider -m 'not live' --timeout=30
.venv/bin/python -m pytest -c pyproject.toml trading/tests/execution/test_kill_switch_cancels_unknown.py trading/tests/execution/test_order_recovery_ordering.py trading/tests/runtime/test_boot_reconcile_before_start.py -q -p no:cacheprovider -m 'not live' --timeout=30
.venv/bin/lint-imports --no-cache
.venv/bin/ruff check --no-cache execution/src/tradex_execution/engine.py trading/tests/execution/test_order_mutation_races.py
git diff --check
```

Expected: race suite 20/20 (currently 18 passed, 2 failed deterministic). Related suites currently 31 passed. Record fresh counts in the commit message with tree scope stated.

Also in this increment (cheap, same files):

- [x] Clear `_order_locks` entries with their orders in `trading_cache.py` `clear()` (X8 leak), or document why retention is required.
- [x] Note the overfill clamp asymmetry (X8) as a tracked follow-up issue in the commit body; do not fix silently inside this slice.

---

## Increment 1: Reproducibility and launch contract

**Closes:** Finding 14, Report 2 errata 6 (undocumented wired route).

Decision first (explicit, recorded in the commit/PR): track `vibe-trading/` in this repo, or restore a nested repo/submodule at a fork commit with the local patch series. The exclude-plus-bootstrap half-state does not survive either way.

Tasks:

- [x] Inventory before any `git add`: `vibe-trading/` (349 TS/TSX, `node_modules` 541M untracked), `scripts/dev_stack.sh`, `scripts/duckdb_bridge.py` (1,471 lines), `interfaces/src/tradex_interfaces/routes/restrictions.py` + its tests, `tests/test_bench_order_path.py`.
- [x] Secret scan and generated-asset review (filenames and key names only in logs; never print values). `.env` exists locally; confirm it stays untracked and gitignored.
- [x] Extend ignore rules before adding: `.data/`, `.uploads/`, `*.log`, `node_modules/`, `dist/`. Keep exactly one lockfile (`package-lock.json`); remove stale `bun.lock`. Pin `packageManager` and `engines` in `vibe-trading/package.json`.
- [x] Remove `.git/info/exclude:51` vibe rule (or, for the submodule option, vendor the fork and record the patch series).
- [x] Commit the launch contract as one unit: `vibe-trading/`, `scripts/dev_stack.sh`, `scripts/duckdb_bridge.py`, `routes/restrictions.py` with the `fastapi_app.py:331-333` mount and its test file. Fix `dev_stack` readiness to poll `/api/health` instead of `sleep 1`; bind Vibe loopback by default (port 3090); note compose core is 8080 while the dev script assumes 8000 and reconcile.
- [x] Update tracked runbook/bootstrap docs that still describe a read-only upstream clone (X8 stale runbook).
- [x] Add `deploy/compose.yml` profile-gated Vibe service (build from `vibe-trading/`, loopback 3090, `GATEWAY_URL=http://gateway:8100`, `CORE_API_URL=http://api:8080`), off by default.
- [x] CI gate: Node job running `npm ci`, `npm run lint`, the tsx backend suite, and frontend vitest. Python job unchanged. Verify from a clean clone that the full stack builds and the tier tests pass.

Exit gate:

```bash
git ls-files vibe-trading | wc -l   # > 0, or submodule recorded
(cd vibe-trading && npm ci && npm run lint)
(cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/gateway.test.ts backend/__tests__/gateway.batch.test.ts backend/__tests__/intradayOrders.test.ts backend/__tests__/portfolio.test.ts backend/__tests__/wsTickRelay.test.ts)
.venv/bin/lint-imports --no-cache
```

Expected: clean-checkout build/test contract green with no secrets or generated assets included; independent config review recorded.

---

## Increment 2: Order intent and admission safety

**Closes:** Findings 1, 2, 4; X3 (partial-snapshot startup). Largest increment; land as ordered sub-slices 2a-2d, each separately reviewable.

### 2a. Uncertain submission identity (Finding 1)

- [x] Persist one economic-intent identity per candidate from propose through confirm to core submission (survives process restart). The key is minted once per economic intent, never per attempt.
- [x] Represent uncertain outcomes explicitly end to end: core distinguishes accepted / rejected / unknown; BFF surfaces `uncertain` instead of generic 502 for timeout/transport/no-id cases (`coreClient.ts:255-256,290-291`); do not delete-then-await blindly (`orderProposals.ts:64-68`, `intradayEdge.ts:1795-1802`).
- [x] Block any replacement intent while an outcome is uncertain; reconcile the original operation against core before a permitted retry. Never blindly retry placement.
- [x] Regression matrix: lost response after core accept, timeout, process restart between propose and confirm, explicit rejection, confirmed success. Second client attempt must never become a second venue order.

### 2b. Pending-exposure reservations (Finding 2)

- [x] Account for accepted/in-flight exposure inside the existing risk admission operation (`risk.py:217-261,574-588` currently filled-only; startup binds only `all_positions` at `startup.py:1225`).
- [x] Transfer reservation to position on fill; release only on confirmed terminal outcomes; adjust on modify; restore on restart; ambiguous orders retain reservations.
- [x] Regression matrix: two concurrent ACK-only orders under cap (Report 1 probe: 2 x 1,000 vs cap 1,500 must admit one), partial fill, cancel rejection, unknown venue outcome, restart restore.

### 2c. Resolver durable-identity exclusion (Finding 4)

- [x] Exclude already-durable trade identities before applying the quantity allowance (`live_fill_bridge.py:191,236-265`), using the execution identity authority.
- [x] Combined restart/resolver/durable-dedup test with trade-book ordering variations (old-then-new, new-then-old, equal lots).

### 2d. Fail-closed startup snapshots (X3)

- [x] Startup refuses new exposure when any required broker snapshot (positions, orderbook, cash) is unavailable, not only when both orders and positions are missing (`startup.py:1916`, `startup.py:1817-1819`, `engine.py:1585ff`).
- [x] Availability-matrix tests: each snapshot missing/unavailable/partial independently and in combination, switch on and off.

Exit gate (per sub-slice, then all together):

```bash
.venv/bin/python -m pytest -c pyproject.toml execution/tests trading/tests/execution trading/tests/runtime -q -p no:cacheprovider -m 'not live' --timeout=30
```

Venue writes disabled throughout validation. No live/broker exercise in this increment.

---

## Increment 3: Feed and stream correctness

**Closes:** Findings 6, 7; X5. Files are at HEAD today (untouched by dirty diff), so regressions land first against clean code.

### 3a. Recovery epoch (Finding 6)

- [x] Capture a recovery epoch when recovery starts; invalidate on stop/disconnect/reconnect; condition success, failure and every replay side effect (history seeding, `FeedRecovered` publish) on the epoch still being current (`feed_supervisor.py:76-107`, `feed_recovery.py:257-346`, `market_feed.py:437-450,583-594,645-671`).
- [x] Regression: blocked recovery completing after stop, after disconnect, and after a subsequent reconnect. Success must not set READY, seed, or publish. Late failure must not HALT the new generation. Probes P1/P2 in Report 2 section 3 are the acceptance scenarios.

### 3b. WS writer frame delivery (Finding 7, X5)

- [x] Deliver every completed read each wakeup, with defined control priority; cancel and await remaining read tasks on all exits (`stream.py:54-67,61-62,136-144`). Keep deliberate quote coalescing separate from acknowledgement delivery.
- [x] Fix teardown to await writer/reader tasks; make `close_requested` wake an idle writer promptly instead of up to 20s (`stream.py:51-60`).
- [x] Regression: simultaneous data+control readiness (both frames delivered, ack never starved), disconnect mid-wait, no orphan get tasks after teardown. Probe P3 is the acceptance scenario.

### 3c. Backlog and overflow policy (A5, X5)

- [x] Bound `LiveHub._send` scheduling backlog upstream of the queue bound, with coalescing for quotes (`live.py:434-454`). Probe P5 (10 sends, 10 pending callbacks, 0 drops) must show a bound.
- [x] Critical bus overflow fails closed (halt new exposure, reconcile from venue/durable evidence); below-cap nested delivery behaviour documented. Correct the `bus.py` R2 comment overclaiming isolation.
- [x] Remove dead `_TICK_QUEUE_MAX`/`_CONTROL_QUEUE_MAX` constants in `live.py:29-30` or wire them as the single source of queue sizes.

Exit gate:

```bash
.venv/bin/python -m pytest -c pyproject.toml runtime/tests gateway/tests reactive/tests trading/tests/runtime/test_feed_supervisor.py -q -p no:cacheprovider -m 'not live' --timeout=30
```

---

## Increment 4: Shared data and research semantics

**Closes:** Findings 8-13; X6, X7. Python parts independent; TS parts after Increment 1 lands tracking.

### 4a. Scanner identity, timeframe and clock (Findings 8, 9; X7)

- [x] Key streaming buffers by instrument + timeframe; require sufficient warmup; fetch/merge matching history when the buffer cannot serve the requested timeframe (`scanner.py:204,270,489-507`; validate candle timeframe in `HistoricalSeries`, `market.py:175-182`).
- [x] Anchor snapshot history to bar/replay time, never `datetime.now(UTC)` (`scanner.py:512-513`).
- [x] Evaluate condition/value pairs or key computations by normalized name + parameters; reject or disambiguate repeated names (`scanner.py:566-583`, `spec_validator.py:92-151`); fix matched-conditions score inflation.
- [x] Regressions: mixed-timeframe streaming, insufficient warmup, SMA(20)/SMA(50) order independence (probe: 149.5 vs 134.5 must not collapse), replay-clock determinism.

### 4b. Single intraday bucket policy (Finding 10)

- [x] Derive SQL intraday origin from the same 09:15 IST session policy as the domain (`timeframe.py:150-182` vs `resample.py:46`, `rs_score.py:52`, `scripts/duckdb_bridge.py:751`); keep daily semantics; add missing `1w` to `TF_TO_INTERVAL` or document the honest error as the contract.
- [x] Parity fixtures: bucket membership, OHLCV and labels across domain, bulk provider and SQL around session open and bucket seams (09:20 -> 09:15 for M30/H1 in all three).

### 4c. Backtest protection conservation (Finding 11)

- [x] Track pending protective submission; shrink protection only for confirmed filled quantity, never for requested quantity (`backtest.py:1258-1290,945-958`).
- [x] Preserve/re-arm remaining protection after rejection or zero fill without double-decrementing later fills (`backtest.py:1002-1024,989-998`).
- [x] Regressions: rejected protective exit, zero-fill exit, partial-fill continuation with original stop/target levels intact.

### 4d. Honest Vibe research (Findings 12, 13; X6)

- [x] Seeded builder: return honest unavailable states when real data or validation is missing; carry actual source provenance; delete fabricated p-values, simulation counts, win rate 0.58 and Sortino multiplier (`backtestData.ts:56,186,194,322,324,412-424`, `marketData.ts:215-256,546-550`); stop marking synthetic runs report-worthy (`backtestRoutes.ts:56`).
- [x] Apply signals only after their information exists (no same-close signal earning the same-day return, `backtestData.ts:98-157`); deduct fees from equity (`:119,138` vs `:148-157`); sell the bought quantity, not a recomputed one (`:111` vs `:127`).
- [x] TS simulator chronology: define opening execution before subsequent intrabar protection, including same-bar entry risk, gaps, costs and conservative stop/target ambiguity (`backtestEngine.ts:406-484`); remove `*_usd` naming for `.NS` symbols and the 99.9 profit-factor sentinel (`:62,88,625`) or document them as display-only.
- [x] Validate TS vs Python parity on the divergence inventory (Report 2 section 7) before selecting an authoritative engine per workflow. Do not replace engines wholesale without the feature/parity inventory (Report 1 B1).

Exit gate:

```bash
.venv/bin/python -m pytest -c pyproject.toml trading/tests/strategy replay/tests services/duckdb-analytics/tests -q -p no:cacheprovider -m 'not live' --timeout=30
(cd vibe-trading && npm run lint)
```

---

## Increment 5: BFF and WS relay authentication (X4)

Decision-gated: either implement, or record an explicit accepted-risk statement for single-operator LAN exposure. Silence is not an option.

- [x] Bind Vibe to loopback by default (`server.ts:38` currently `0.0.0.0`; `dev_stack.sh` exposes 3090 on all interfaces).
- [x] Verify SSE tickets server-side or remove the ticket minting (`sessionRoutes.ts:32-34`); check the Bearer token the frontend already sends (`apiAuth.ts:18-35`) or stop sending it.
- [x] Authenticate the WS tick relay upgrade (ticket/origin check, `wsTickRelay.ts:276-288`) and credential the upstream gateway socket (`:117`).
- [x] Regressions: unauthenticated propose/session/upload attempts refused; authenticated golden path green.

Exit gate: backend suite plus new auth tests green; binding verified from `compose.yml` and `dev_stack.sh` defaults.

---

## Increment 6: Profile-led optimisation (evidence-gated)

No code changes until Report 1 C3's measurement contract is satisfied for the specific candidate:

- [ ] Record the operator workload (universe, timeframes, strategies, subscriptions, UI clients, bursts, hardware).
- [ ] Baseline with authorized recorded feeds and fingerprinted real partitions; label accelerated replay separately; correctness counters beside latency at every stage (ingest -> normalize -> bus wait -> signal -> risk/intent append -> dispatch -> venue ack -> durable outcome -> UI).
- [ ] Candidates in current evidence order: session-mask `.dt.time` extraction + repeated sort in the Parquet reader (`parquet_storage.py:134,143,627-628`), scanner batch-indicator reuse, gateway fan-out backlog (after 3c). Success threshold defined from measured baseline noise, never from a microbenchmark.

Exit gate: same immutable workload before/after, output parity, repeated runs, no tail or memory regression.

---

## Increment 7: Release verification

- [x] Browser golden paths and failure paths: propose -> confirm -> observed order, uncertain-submission recovery, cancel, stale-feed indicator, subscription acknowledgement, history gaps, honest research unavailable states.
- [x] Recorded-feed end-to-end run, crash/restart recovery (including Increment 2 reservation restore and Increment 3 epoch behaviour under kill), deployment from clean clone via compose.
- [x] Full selected-suite run with fresh counts (supersedes Report 1 E5); Python 3.12 CI/container parity check.
- [x] Explicit approval recorded before any live/broker exercise. This plan authorises no live trading.

---

## Out of Scope

- Distributed services, Redis/Kafka, new OMS, new universal broker abstraction, SQLite replacement.
- Moving every Vibe computation into Python before parity contracts exist (Report 1 B1).
- Performance work in Increments 0-5 beyond the correctness fixes named above.
- Live trading, broker writes, or production deployment changes.

## Verification Defaults (all increments)

```bash
.venv/bin/python -m pytest -c pyproject.toml <paths> -q -p no:cacheprovider -m 'not live' --timeout=30
.venv/bin/lint-imports --no-cache
.venv/bin/ruff check --no-cache <changed python files>
git diff --check
```

TypeScript increments add:

```bash
(cd vibe-trading && npm run lint)
(cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/<suites>)
```

Every increment closes only when its exit gate is green on a fresh run recorded in the commit/PR with date, HEAD, dirty scope and counts.
