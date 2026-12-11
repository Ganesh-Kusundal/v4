# W3F — Shards + feature cache (wave 6, short brief)

Consolidated brief. Sources: master plan §0.4 (W3F row, two-speed rule), §0.4 W0 T5 baseline, §4
(wave 6), `corrections.md` Part 2 (R7: `run_sharded` lives in `replay`; INT contract edits at wave
3b; **D8: wave 6**), `review.md` §B (runtime-replay contracts), §F (defer; no target), manifest.
Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **6** (D8; W0 T5 baseline in wave 0 decides how much of W3F is needed) |
| Gate | Sharded hash equals single process (§4 wave-6 gate), compared against the recorded baseline |
| Merge order | After wave 5 (`W5B → W3F` edge, §4 graph); INT sets intra-wave-6 order |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag**. Sharding is a research/backtest path, never live order entry |

## Files (manifest counts by action, grouped by dir; co-owners)

60 rows list W3F, all `modify`:

| Dir | modify | Co-owners (earlier) | Waves |
|---|---|---|---|
| `market_data/` (1 + `src` 19 + `tests` 20) | 40 | W1B, W3B | 1 3a 6 |
| `replay/` (1 + `src` 7 + `tests` 12) | 20 | W3A | 3b 6 |

Created by W3F (no manifest rows yet): `replay/src/tradex_replay/shards.py`
(`run_sharded(plan, window, workers)`, R7 home) and
`market_data/src/tradex_market_data/features.py` (indicator feature cache keyed by indicator spec
hash, written through `LakeWriter` — never a second parquet write site).

## Consumes / Produces

**Consumes:** `build_pipeline` + `PlanSpec` (W3A T11/W2A T6); W0 T5 baseline timings
(`tests/golden/baseline_timings.json` —size decision input, D8); `LakeWriter` (W1B); INT's wave-3b
contract edit letting `replay` import `tradex_application` (R7 — must already be in place).

**Produces:** `tradex_replay.shards.run_sharded(plan, window, workers) -> BacktestResult` with a
deterministic merge (same journal hash as one process); the lake feature cache.

## Tasks

- [ ] **T1 (wave 6)** Sharded exact run: `build_pipeline` over the candidate set, sharded by day and
  symbol group across processes; merge is deterministic. *Test: `test_sharded_hash_equals_single_process`.*
- [ ] **T2 (wave 6)** Indicator feature cache in the lake keyed by indicator spec hash, written
  through `LakeWriter`. *Test: `test_feature_cache_hit_equals_recompute`.*
- [ ] **T3 (wave 6)** Baseline check: compare wall-clock against W0 T5's recorded baseline and
  report whether the speed-up justifies the machinery (§0.4: "targets are set from this"; review §F:
  "no target"). *Test: no named test — gate: baseline comparison recorded in the hand-off; hashes
  from T1/T2 are the correctness gate regardless of speed.*

## Shims

None planned. `run_sharded` calls the one pipeline; a sharded-only economics path would violate Q4
(§0.4 "not adding" — no vectorised engine with its own fills). Any shim found on owned files is
listed for INT.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §F W3F new product; no target (W0 T5 recorded, not targeted) | Deferred wave 6 (D8); T3 makes the baseline the size decision before building beyond the hash-proven core |
| §B runtime-replay contracts 1–3: W3F `run_sharded` unresolved under import contracts | Fixed R7: `run_sharded` lives in `replay`; INT's wave-3b contract edit (replay may import application) precedes it; fallback is a leaf `tradex_pipeline` package if a cycle appears |
| §C1 wave labels | Fixed by D8: wave 6 |

**OPEN 1** — How much of W3F gets built is decided by the W0 T5 baseline (D8). If one process is
already fast enough on the recorded baseline, T1/T2 still land hash-proven or not at all — INT and
the owner set the threshold from `baseline_timings.json` before W3F starts. Nothing to resolve now.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W3F <base-commit>` clean; `lint-imports` 0 violations.
- [ ] `ruff_ratchet`/`mypy_ratchet` not raised; `pytest replay/tests market_data/tests tests/golden -m "not live"`.
- [ ] Fresh reviewer before merge. Hand-off lists the T3 baseline comparison, tests broken but not
  owned, and any shim found.
