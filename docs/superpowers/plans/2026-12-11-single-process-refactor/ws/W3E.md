# W3E — Fast set-wise screen (wave 6, short brief)

Consolidated brief. Sources: master plan §0.4 (W3E row, two-speed rule), §4 (wave 6), §5 (via §0.4 —
W3E has no §5 block), `corrections.md` Part 2 (R7 `LakePort`, R9 gate style, **D8: wave 6**),
`review.md` §F (defer) and §B (exec-strategy-analytics), `file-manifest.csv`. Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | **6** (D8 — moved out of 3c; wave 3c is W3C+W3D only, after the refactor is green) |
| Gate | Set-wise screen equals pipeline stage (§4 wave-6 gate) |
| Merge order | After wave 5 (`W5B → W3E` edge, §4 graph); §4 lists no intra-wave-6 order — INT sets it |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag**. Fast path never computes fills/fees/PnL (§0.4 rule) |

## Files (manifest counts by action, grouped by dir; co-owners)

57 rows list W3E, all `modify`, waves `2b 6 4a` — W3E is the wave-6 owner on each:

| Dir | modify | Co-owners (earlier) |
|---|---|---|
| `analytics/` (package root) | 1 | W2B, W4C |
| `analytics/src/tradex_analytics/` | 43 | W2B, W4C |
| `analytics/tests/` | 13 | W2B, W4C |

Created by W3E (no manifest rows yet — new files inside owned dirs per §2): `analytics/src/tradex_analytics/research/`
(`evaluate_screen`, `evaluate_scan`). Distinct from `analytics/.../screening.py`, deleted at L0.6.

## Consumes / Produces

**Consumes:** `PlanSpec`/`ScreenSpec` (W2A T6, stays in wave 2a per D8) and its `spec_hash()`;
`build_pipeline`'s screen/scan stages (W3A T11 — the set-wise result must equal them); indicator
definitions (W2B); lake access via a `LakePort` (Part 1 contract fix: W3E's fast screen takes a
`LakePort`); DuckDB/arrays already installed (no new dependency, §0.4).

**Produces:** `tradex_analytics.research.evaluate_screen(spec, lake, window) -> CandidateSet` and
`evaluate_scan(...)`; output labelled `screened`; every result records the universe snapshot date
and is labelled survivorship-biased until W6B is un-deferred (§0.4 W6B row).

## Tasks

- [ ] **T1 (wave 6)** Set-wise screen/scan over DuckDB/arrays using the **same** `ScreenSpec`
  predicates and indicator definitions as the pipeline; never computes fills, fees or PnL.
  *Test: `test_setwise_screen_equals_pipeline_stage` on golden days (§0.4 proof).*
- [ ] **T2 (wave 6)** Extend the parity hold-together tests: set-wise result equals the pipeline
  stage's result on the same bars for every stage (extends W2B fold-equals-batch and W1E T8
  `test_sql_and_engine_screeners_agree`). *Test: `test_setwise_screen_equals_pipeline_stage` (T1)*
- [ ] **T3 (wave 6)** Universe labelling: results carry the universe snapshot date and the
  survivorship-biased label until W6B lands (§0.4: "label test now (W3E)" — now = wave 6 under D8).
  *Test: no named test in the plan — gate: a golden-day screen result carries both fields; W6B brief
  owns removing the label.*

## Shims

None planned. If the SQL screener in `lake_query.py` (W1E/W4A) still exists in wave 6, W3E lists it
in the hand-off as the second implementation to retire — it does not shim it (that is the pattern
§0.4/Q2 removes; review §F flags W3E as "a second implementation held equal by tests", which is why
D8 defers it until one pipeline exists to equal against).

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §F W3E new product, second implementation of screen predicates | Deferred wave 6 (D8). Kept in the grand plan by owner decision; starts only after the refactor is green |
| §B exec-strategy-analytics: five analytics modules with no production importer | Not W3E's rows to delete (W2B's call at 2b); W3E imports only named indicator definitions |
| §C1 wave labels ("W3E wave 3b" in §0.4 vs §4/corrections 3c) | Fixed by D8: wave 6 now, in both |

No OPEN items beyond the wave-6 gate itself: if `test_setwise_screen_equals_pipeline_stage` cannot
be made to pass, §0.3's rule applies — report BLOCKED, do not weaken the pipeline stage.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W3E <base-commit>` clean; `lint-imports` 0 violations (analytics must not
  import `market_data` — lake arrives via `LakePort`).
- [ ] `ruff_ratchet`/`mypy_ratchet` not raised; `pytest analytics/tests tests/golden -m "not live"`.
- [ ] Fresh reviewer before merge. Hand-off lists tests broken but not owned and any shim found.
