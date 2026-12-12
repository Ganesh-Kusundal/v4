# Wave 5–6 remaining work — count, dependency graph, batch plan

Status written 2026-12-12 against `main` at `4bacf524`. Waves 0–4c are tagged
(`refactor-wave-4c` at `c522d6d8`). This file replaces the wave section of
`parallel-execution-map.md`, which still describes waves 3–4 as pending.

## 1. What is pending

Counted from the briefs in `ws/` and checked against the tree.

| Lane | Task | State | Evidence |
|---|---|---|---|
| W5A T1 | Pipeline metric names | **done** | `observability/src/tradex_observability/metrics.py` (commit `ba629152`) |
| W5A T1 (recording) | Stage latencies recorded on a golden day | partial | metric names exist, no record in `tests/golden/` |
| W5A T2 | Assert the latency budget on a golden day | open | open question 1 in `ws/W5A.md` is unruled |
| W5A T3 | Structured logs with correlation id; remove `print` | open | call sites outside `observability/` unowned (open question 2) |
| W5A T4 | Keep `test_deploy_artifacts.py` true | open | file exists, no wave-5 pass |
| W5B T1 | `scripts/broad_handler_ratchet.py` | **done** | `scripts/broad_handler_ratchet.py` runs; 302 handlers now |
| W5B T2 | Clear the order path first, then owned `src/` | open | 302 is unratcheted |
| W5B T3 | Commit the lower count and hold it | open | no `.broad_handler_baseline`; not in `quality-gate.yml` |
| W5B T4 | `scripts/mypy_ratchet.py` target list | **done** | `:36` records the gateway removal; 101 errors at baseline |
| W5B T5 | Stale path comments | no-op | the four comments name tests that still exist (D9) |
| W5D T1–T5 | Living docs, `CLAUDE.md` path check, diagrams, removed mentions, mixin text | open (5) | `branch refactor/W5D` holds no commits |
| W3E T1–T3 | Set-wise screen, parity hold-together, universe label | open (3) | wave 6 |
| W3F T1–T3 | Sharded exact run, feature cache, baseline check | open (3) | wave 6 |
| W3G T1–T3 | Modelled-depth fills, `fill_model` label, spread property | open (3) | wave 6 |
| W6A sub-plan + T1–T3 | Broker coverage, derivative partitions, `MarketView.at` | open (4) | no manifest rows yet |
| W6B T1–T3 | Point-in-time universe | **deferred** (3) | owner deferral; source unverified |

**Total: 24 open tasks + 1 partial, plus 3 deferred.**
Wave 5 owns 11 open and 1 partial; wave 6 owns 13 open and 3 deferred.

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

## 4. Open questions this plan does not settle

- W5B T1 open question 1: no wave-0 broad-handler count exists. Take the count at
  the wave-5 base (302 today) as the baseline.
- W5D open question 1: which docs are living. Start from the set in task 1 and
  leave audits, archives, past plans and this plan folder as records.
- W6A OPEN 2: no acceptance tests are named. The sub-plan must name them before
  code starts.
- Which environment runs the lanes: this session has no subagent tool, so the
  batches run either inline (one lane at a time) or in a client with subagents.
