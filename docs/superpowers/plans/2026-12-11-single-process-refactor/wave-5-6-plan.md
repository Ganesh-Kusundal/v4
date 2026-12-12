# Wave 5–6 remaining work — count, dependency graph, batch plan

Status written 2026-12-12 against `main` at `4bacf524`. Waves 0–4c are tagged
(`refactor-wave-4c` at `c522d6d8`). This file replaces the wave section of
`parallel-execution-map.md`, which still describes waves 3–4 as pending.

## 1. What is pending

Counted from the briefs in `ws/` and checked against the tree.

| Lane | Task | State | Evidence |
|---|---|---|---|
| W5A T1 | Pipeline metric names | **done** | `observability/src/tradex_observability/metrics.py` (commit `ba629152`) |
| W5A T1 (recording) | Stage latencies recorded on a golden day | **done** | `PipelineMetrics` + shape record in `docs/operations/metrics-catalog.md` |
| W5A T2 | Assert the latency budget on a golden day | **done (ruled: record, no budget)** | `ws/W5A.md` §9.1 ruled 2026-12-12 |
| W5A T3 | Structured logs with correlation id; remove `print` | **done as scoped** | no `print` in `observability/`; 20 runtime logging tests pass; call sites stay with their owners |
| W5A T4 | Keep `test_deploy_artifacts.py` true | **done** | `observability/tests` 110 passed |
| W5B T1 | `scripts/broad_handler_ratchet.py` | **done** | `scripts/broad_handler_ratchet.py` runs; 302 handlers now |
| W5B T2 | Clear the order path first, then owned `src/` | **done** | one fan-out helper + one armed-state helper; total 355 → 346 (brokers 51 → 44, execution 40 → 38) |
| W5B T3 | Commit the lower count and hold it | **done** | `scripts/broad_handler_baseline.json`, the CI step in `quality-gate.yml`, `predeploy_gate.sh`, and the `tests/test_broad_handler_baseline.py` pin |
| W5B T4 | `scripts/mypy_ratchet.py` target list | **done** | `:36` records the gateway removal; 101 errors at baseline |
| W5B T5 | Stale path comments | no-op | the four comments name tests that still exist (D9) |
| W5D T1–T5 | Living docs, `CLAUDE.md` path check, diagrams, removed mentions, mixin text | open (4); **T2 done** | `CLAUDE.md` paths and commands checked 2026-12-12 (§3b) |
| W3E T1–T3 | Set-wise screen, parity hold-together, universe label | open (3) | wave 6 |
| W3F T1–T3 | Sharded exact run, feature cache, baseline check | open (3) | wave 6 |
| W3G T1–T3 | Modelled-depth fills, `fill_model` label, spread property | open (3) | wave 6 |
| W6A sub-plan + T1–T3 | Broker coverage, derivative partitions, `MarketView.at` | open (4) | no manifest rows yet |
| W6B T1–T3 | Point-in-time universe | **deferred** (3) | owner deferral; source unverified |

**Total: 17 open tasks, plus 3 deferred.** Wave 5 owns 4 open (W5D T1, T3, T4,
T5); wave 6 owns 13 open and 3 deferred. W5B T2/T3 and W5A T1–T4 closed on
2026-12-12 (see §3a and §3b); nothing is partial any more.

Also pending, not tasks:

- 5 owner decisions: push (`main` is 181 ahead), T13 fee schedules,
  the circuit-prone predicate, provider-key storage, the 2027 holiday list.
- 6 carried red tests: 4 tape-parity (`W3A` lane), 2 fee/P&L property (T13).
- 1 order-dependent flake class (`t13` auth, momentum).

## 2. Dependency graph

```mermaid
graph TD
  W4C[refactor-wave-4c c522d6d8] --> W5B[W5B handlers + baseline]
  W4C --> W5A[W5A observability]
  W4C --> W5D[W5D docs]
  W5B --> W5A
  W5A --> W5D
  W5D --> T5[tag refactor-wave-5]
  T5 --> W3G[W3G fills]
  T5 --> W3E[W3E set-wise screen]
  T5 --> W3F[W3F shards + cache]
  W3G --> W3E
  W3G --> W3F
  INT1[INT: W6A rows + sub-plan] --> W6A[W6A derivatives]
  W3E --> W6A
  W6A --> T6[tag refactor-wave-6]
  W6B[W6B point-in-time] -.deferred.-> T6
```

Hard edges, from the briefs and §4 of the master plan:

- **W5B → W5A → W5D** is the wave-5 merge order (`ws/W5A.md` §1, `ws/W5B.md` §1).
- **W5B → W3G** exists because both edit `execution/src/tradex_execution/fill_sources.py`
  and `slippage.py` (`ws/W3G.md` §2). W3G is wave 6, so it rebases onto the wave-5 tag.
- **W3E and W3F are disjoint**: `analytics/**` against `market_data/**` + `replay/**`.
  They can run in parallel.
- **W6A needs INT first**: it has 0 manifest rows (`ws/W6A.md` OPEN 1), so it cannot
  pass `check_ownership.py` until rows are registered.

## 3. Batch plan

Each implementer gets: its own worktree `../wt-<WS>` from the stated base,
`uv sync --frozen`, the `tradex_domain.__file__` path assert, then `ws/<WS>.md`
as its only requirements file. A fresh reviewer follows each lane before merge.

### Batch 1 — wave 5, three lanes in parallel, base `4bacf524`

| Lane | Workstream | Files it may touch | First task |
|---|---|---|---|
| A | W5B | `execution/src/**`, `brokers/src/**`, `strategy/src/**`, `runtime/src/**`, `reactive/src/**`, `scripts/` | T2, order path first (`engine.py`) |
| B | W5A | `observability/**` | T1 recording, then T2 and T3 |
| C | W5D | `docs/**`, `CLAUDE.md`, `README.md` | T2 (path check) can start read-only now |

Merge is serial, in the order **A → B → C**. Lane C rebases onto B's merge
before it is merged, because its proof is "every path in `CLAUDE.md` exists".

Rulings needed before dispatch, both already listed as open questions:

1. **W5A T2 assert or record** (`ws/W5A.md` §9.1). Rule: record, no CI budget.
   A budget on a shared runner is a flake source, and no number in the plan
   justifies one.
2. **W5A T3 call sites** (`ws/W5A.md` §9.2). Rule: W5A ships the logging API and
   removes `print` inside `observability/`; every `print` outside it is listed in
   its hand-off, and W5B clears the ones in its own trees. Lane A and B report,
   INT edits the rest at the merge.

### Batch 2 — wave 5 close

INT: add `.broad_handler_baseline` to the ratchet run in
`.github/workflows/quality-gate.yml` and `scripts/predeploy_gate.sh`, run the
full suite, tag `refactor-wave-5`.

### Batch 3 — wave 6, base = wave-5 tag

| Order | Workstream | Depends on | Why this order |
|---|---|---|---|
| 1 | W3G | wave-5 tag (W5B touched its two files) | smallest lane, 3 files, unblocks nothing else |
| 2a | W3E | W3G merged | disjoint `analytics/**` |
| 2b | W3F | W3G merged | disjoint `market_data/**` + `replay/**` |
| 3 | INT | — | register W6A rows, re-run `manifest.py --check` |
| 4 | W6A | W3E/W3F merged, rows registered, sub-plan reviewed | needs `MarketView` and options math |

W6B stays deferred. It un-defers only on a written source/coverage verdict
(`ws/W6B.md` T1) and an owner decision.

### Batch 4 — wave 6 close

Full suite, `manifest` regen, tag `refactor-wave-6`, then the owner's push decision.

## 3a. Wave 5 lane A (W5B) — closed 2026-12-12

- **The ratchet now runs in the gate.** `quality-gate.yml` and
  `scripts/predeploy_gate.sh` both run `--check scripts/broad_handler_baseline.json`.
  It was a script with no caller before; a count nothing enforces is not a ratchet.
- **The baseline is a recording, and a test holds it.**
  `tests/test_broad_handler_baseline.py` fails when the file and the tree
  disagree, the same pin `.ruff_baseline` has. Proof the ratchet bites: one
  injected `except Exception:` in `execution/src` took the count 38 → 39 and
  the check exited 1.
- **The count fell by behaviour-preserving extraction, not by narrowing.**
  Eight copies of the stream fan-out became one `fan_out_handlers` in
  `brokers/common/ws_shared.py`, and three copies of the risk armed-state push
  became `ExecutionEngine._publish_live_orders_flag`. Both keep the broad
  handler, deliberately: subscriber isolation and a risk double that refuses
  the set are the documented contract.
- **The `interfaces` row rose 74 → 96, and that is recorded, not hidden.** The
  file was last written at wave 3a; waves 3c and 4 added routes whose handlers
  are HTTP error translation. W5B does not own those files. The rise is in the
  commit message; the pin holds 96 from now on.

## 3b. Wave 5 lane C (W5D T2) — the `CLAUDE.md` check, 2026-12-12

The check is mechanical, so it is a record rather than a claim. Two findings,
both fixed in `CLAUDE.md`:

- **9 paths did not resolve**, and 3 of them were real: `analytics/profiles.py`,
  `datalake/paths.py` (twice) and `extensions/strategies/bracket_breakout.py`.
  All 17 repo paths named in the file now exist.
- **Five documented commands did not exist at all.**
  `python trading/scripts/{backfill_parquet,clean_datalake,datalake_stats,
audit_symbol_resolution,reconcile_bars}.py` are `FileNotFoundError`: W1B moved
  them into `tradex_market_data.{backfill,lake_stats,lake_writer,reconcile}` and
  `tradex_interfaces.cli_lake`. The file now documents `tradex lake
  stats|audit|clean|reconcile|backfill`, and all six were run (`--help`, plus a
  real `tradex lake stats --json` against the live lake: 27,129 files, 501
  symbols).
- **Every `path:NNN` was dropped.** Six line numbers had drifted by 100+ lines
  (`boot` claimed `:158`, real `:454`). The file now names the symbol and leaves
  the line to `git grep` — the standing lesson is that a line number is true for
  one commit.
- **One claim was simply false.** `_DHAN_INTRADAY_MAX_DAYS = 90` never existed;
  the cap is `_chunk_cap_for()` over `BROKER_LIMITS.dhan_max_days`.

## 4. Open questions this plan does not settle

- W5B T1 open question 1: no wave-0 broad-handler count exists. Take the count at
  the wave-5 base (302 today) as the baseline.
- W5D open question 1: which docs are living. Start from the set in task 1 and
  leave audits, archives, past plans and this plan folder as records.
- W6A OPEN 2: no acceptance tests are named. The sub-plan must name them before
  code starts.
- Which environment runs the lanes: this session has no subagent tool, so the
  batches run either inline (one lane at a time) or in a client with subagents.

## 5. Close-out record (2026-12-12)

Waves 5 and 6 are complete except the owner-only items listed in §3b. Both lanes ran inline in
one session (`executing-plans`; no sub-agent tool was available).

**Wave 5** — `refactor-wave-5` tagged at the W5D closeout commit. W5A recorded stage latency
(`PipelineMetrics`, 12 tests) and deliberately asserts no CI latency budget: a timing gate on a
shared runner measures the runner. W5B took the broad-handler count from 355 to 346 by
extraction and wired the ratchet into the gate, proved by an injected handler failing it. W5D
fixed three real paths and five dead commands in `CLAUDE.md`, dropped every `path:NNN`, and
removed the false `_DHAN_INTRADAY_MAX_DAYS` claim; `README`, `ARCHITECTURE` and the diagrams
lost the gateway rows that no longer exist. The three red root tests were fixed properly (a
declared `duckdb` dependency, a public `FeedService` seam instead of a foreign private write,
and a packaging-authority skip for `.worktrees/`).

**Wave 6** — three platform features and derivatives:
- W3G (`65b85a5a`) — `ModelledDepthFillSource` and `fill_model_name` stamped on every fill;
  the golden digests were re-pinned with the reason written down (event counts identical, only
  `Fill.fill_model` became non-null).
- W3E (`f4095713`) — set-wise research screen, held equal to the pipeline stage by a parity test
  that runs both implementations on the same bars, including a moving-average feature. The lake
  arrives through a `BarHistoryPort` because `analytics` may not import `market_data` (the port was
  called `LakePort` until §6.3; `domain.ports.LakePort` already owns that name and has a different
  surface).
- W3F (`5b2ce546`) — `run_sharded` returns results in shard order, never completion order, and
  refuses to pretend a shared-cash book can be split; `FeatureCache` keys on every input
  including a digest of the bars. **The timing check does not support sharding yet**: four
  golden days took 43.8 ms with 4 workers against 39.2 ms serially (0.90x). Recorded, not
  hidden.
- W6A (`wave-6a-derivatives.md`) — derivative lake partitions keyed by the full contract id,
  expired contracts included, and `MarketView.at(ts)` enforcing causality by construction. Its
  T1 coverage check first **ran and was blocked at resolution**: a contract id minted from a
  guessed expiry does not exist in Dhan's master (`InstrumentNotFoundError`), and the instrument
  registry exposed no way to list the contracts it does know. That gap was then closed (see §6),
  and the check measured derivative history on Dhan.

**Full suite at close-out**: 8 failed, 9443 passed, 19 skipped, 40 xfailed, 21 xpassed in 10:07.
Every failure is a carried one: four tape-parity, two fee/P&L property (T13, owner), and two
lake-momentum parity that pass alone and fail in-module — an order-dependent flake, not a
regression from these waves. §6 below fixes that flake, so it is no longer pending.

## 6. Post-close-out — the two items §5 left open (2026-12-12)

The table in §1 is a pre-close snapshot; this section and §5 are the state.

**6.1 The momentum flake was a real defect, not a test-order accident.** The two red
`test_lake_momentum_parity` cases had one cause, decision **D-E** in
`docs/architecture-review/2026-12-10-t08-review-decisions.md`: `POST /api/lake/momentum` ordered by
`momentum_score` alone, so a `LIMIT` landing on a rounded-score tie kept whichever tied row DuckDB's
physical order reached first. Two identical calls over byte-identical parquets returned different
5th rows (`RRKABEL` vs `KIRLOSENG`, both `-28.36`). The fix is a second sort key,
`l.symbol ASC`; the two other `ORDER BY` sites already had one.
- New tests: `test_identical_calls_return_identical_bodies` (two uncached calls, byte-equal) and
  `test_tied_scores_are_ordered_by_symbol`. Suite: 10 passed (was 8 passed, 2 failed).
- `golden/momentum.json` re-captured. The diff is exactly the tied row (`RRKABEL` → `KIRLOSENG`,
  the deterministic winner) plus `lake_query_sha256`. Nothing else in the payload moved.

**6.2 W6A T1 is measured on Dhan.** `InstrumentRegistry.instruments()` was added — a read-only
listing ordered by `str(id)`, because `provider_key`/`resolve`/`meta` could answer only "is this
guessed contract registered", never "what does this master know".
`scripts/check_derivative_coverage.py` now takes every contract id from that list, chooses the
nearest listed expiry, and refuses a `--day` outside the master's contract horizon instead of
printing a bare `0 bars`. Measured 2026-12-12 against Dhan for `--day 2026-12-11`:

```
master carries 87926 NFO contracts, expiries 2026-12-15 .. 2036-11-27
index future  NFO:NIFTY:20261229:FUT       -> 376 bars
index option  NFO:NIFTY:20261215:25600:CE  -> 376 bars
stock future  NFO:RELIANCE:20261229:FUT    -> 376 bars
stock option  NFO:RELIANCE:20261229:1340:CE -> 376 bars
```

Dhan serves 1m derivative history on the same intraday path as equities. **Expired contracts remain
unmeasured**: the master is live-only (earliest listed expiry 2026-12-15), so no expired contract can
be named through this seam. That is the one W6A item still open, and it needs a master source rather
than code.

**6.4 The four red tape-parity tests were a test-wiring gap, not a fill-path defect.**
`trading/tests/parity/test_backtest_live_tape_parity.py` built its live-shaped engine as
`ReactiveStrategyEngine(bus, submit, fill_reference="next_open", sizer=sizer)` — without
`positions_provider`. Production (`build_pipeline`, `application/src/tradex_application/pipeline.py`)
always binds it, and `ReactiveStrategyEngine._sizer_for` wraps the sizer in `HeldClampSizer` **only when
that provider is bound**: a reversing exit is then capped at the held quantity. So on bar 6 (BUY 3
against a held short of 2) the backtest sent BUY 2 and the test's live path sent BUY 3 and flipped the
position. Measured: terminal quantity backtest 3 vs live 4, total fees 1.27 vs 1.31 — one cause for all
four red cases. The fix is in the test: the live engine now gets the same two providers the pipeline
wires (`positions_provider`, `balance_provider`). No production code changed. 8 passed.
The same experiment on `test_property_parity.py` (adding the provider there too) left its two failures
with identical numbers, so those are **not** this cause and stay the T13 owner item.

**6.3 W3E had two duplicate top-level names, and `tests/test_unique_toplevel_names.py` caught it.**
`analytics/…/research/screen.py` defined `LakePort` while `domain/src/tradex_domain/ports.py`
already owned that name with a different surface (`read`/`symbols`/`date_range`, not `bars`), and
`Candidate` while `application/src/tradex_application/desk/types.py` already owned it. The port is
now `BarHistoryPort` and the row is `ScreenCandidate`; `analytics` must not import `application`, so
sharing was not an option. The gate was red at close-out and the §5 breakdown of "8 failed" did not
name it — a reminder that a count is not a list. `analytics/tests` 184 passed.
