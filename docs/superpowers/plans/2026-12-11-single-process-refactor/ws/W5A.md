# W5A — Observability / performance (wave 5)

Consolidated brief. Sources: master plan §4/§5 (W5A), §2 (handoff), `corrections.md` Part 1
(INT/D2 row for `test_deploy_artifacts.py`) and Part 2 (R10: structured logs assignment),
`review.md` §A/§F, `verify/domain-support.md` (E20), `verify/data-gateway.md` (deploy parts),
`file-manifest.csv`. Part 2 wins.

## Wave / gate / merge order / live trading

| Item | Value |
|---|---|
| Wave | 5 |
| Gate to leave the wave (§4) | Stage latencies recorded on a golden day (shared wave-5 gate with W5B/W5D) |
| Merge order | W5B, **W5A**, W5D (§4). `test_deploy_artifacts.py` arrives already edited at 4c (W4F/INT, D2) |
| Live trading (R6/D7) | After the 4c gate: **yes, at a tag** (R6 table ends at 4c; wave 5 follows it) |

## Files (manifest counts by action, grouped by dir; co-owners)

10 rows, all `modify`, W5A sole owner except one:

| Dir | modify | Co-owners |
|---|---|---|
| `observability/` (package root) | 1 (`pyproject.toml`) | — |
| `observability/src/tradex_observability/` | 4 (`__init__.py`, `metrics.py`, `tracing.py`, `py.typed`) | — |
| `observability/tests/` | 5 (`test_alert_rules.py`, `test_metrics_labels_buckets.py`, `test_metrics_thread_safety.py`, `test_observability_package_import.py`, `test_deploy_artifacts.py`) | `test_deploy_artifacts.py`: W4F (4c) then W5A (5) |

No other workstream owns observability files; nothing outside `observability/` is W5A's to edit
(see OPEN 1 on where structured logging/`print` removal actually lands).

## Consumes / Produces

**Consumes:** the single pipeline (`build_pipeline`, W3A) and its stage boundaries; the golden-day
harness (W0) for the latency recordings; W4F's edited `test_deploy_artifacts.py`; W3B T8's feed-state
gauge / tick-age metrics and soak report (wave 3a — consumed, not redone here).

**Produces:** per-stage latency histograms; counters for dropped frames, rejected stages and journal
lag; structured logs with a correlation id; `print` removed from the observability surface
(corrections R10 assignment — scope in OPEN 1).

## Tasks

- [ ] **T1** Per-stage latency histograms and counters (dropped frames, rejected stages, journal lag)
  in `tradex_observability.metrics`, recorded on a golden day. *Test: no named test — gate: the §4
  wave-5 gate (latencies recorded on a golden day) plus existing `test_metrics_labels_buckets` /
  `test_metrics_thread_safety` passing. Review §F's "latency budgets in CI" is **not** built: budgets
  are recorded, not CI-asserted (see disposition).*
- [ ] **T2** Structured logs with correlation id, and removal of `print` (design §9 phase 5 via
  corrections R10, which assigns both to W5A). *Test: no named test — gate: `grep -rn "print("
  observability/src` returns nothing; a golden-day run emits logs carrying the correlation id into
  `test_metrics_*`/`test_alert_rules` surfaces.*
- [ ] **T3** Keep `test_deploy_artifacts.py` truthful after the 4c INT edit (no gateway service,
  `httputil` retained per D10): update any remaining assertions to the post-4c deploy shape.
  *Test: `test_deploy_artifacts` passes (existing file, edited).*
- [ ] **T4** Feed metrics continuity: confirm W3B T8's feed-state gauge and tick-age metrics surface
  through `tradex_observability` (counters/labels) rather than a second registry.
  *Test: no named test — gate: `test_metrics_labels_buckets` covers the feed-state gauge labels.*

## Shims

None planned. `runtime/src/tradex_runtime/metrics.py` is a shim re-exporting
`tradex_observability.metrics.MetricsRegistry` (`verify/runtime-replay.md` calls it a delete
candidate with callers in `startup.py`, `data_only.py`, `fastapi_app.py`) — that deletion belongs to
its owner (W3A/INT), not W5A; W5A lists it in the hand-off if it still exists at wave 5.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §A design §9: structured logs with correlation id, removal of `print` — no task | Fixed R10: assigned to W5A (T2). Scope limit is OPEN 1 |
| §B domain-support E20: `test_deploy_artifacts.py` is a deploy test sitting in observability, conflicts with "deploy untouched" | Fixed D2 + Part 2 manifest fix: W4F edits it at 4c, W5A owns it from wave 5 (T3) |
| §B data-gateway: gateway `_Metrics` (`G/app.py:51`) has no home | Fixed upstream: counters fold into core metrics at W3B/W4A; T1/T4 expose them, W5A does not re-home them |
| §C2 dead manifest rule hid the `test_deploy_artifacts` row | Fixed (Part 2 R2–R4): row now W4F→W5A |
| §F W5A latency budgets in CI; T38/T39 soak | Dropped as CI budgets: master §5 says "budget asserted on a golden day" and the §4 gate only requires recording — T1 follows the gate. T38/T39 soak is W3B T8 (wave 3a), not W5A |

**OPEN 1** — R10 assigns "structured logs with correlation id and removal of `print`" to W5A, but
W5A owns only `observability/**`; `print` calls in brokers/execution/runtime/strategy trees are
W5B's files. Needed: INT decides whether W5A ships the logging surface + a ratchet and W5B removes
the call sites, or the assignment narrows to `observability/` only. Until decided, T2 is scoped to
`observability/src` and the rest is listed in the hand-off.

## Handoff checklist (master §2)

- [ ] Own environment: worktree + `uv sync --frozen`; `tradex_domain.__file__` path assert passes.
- [ ] `check_ownership.py W5A <base-commit>` clean; `lint-imports` 0 violations.
- [ ] `scripts/ruff_ratchet.py` / `scripts/mypy_ratchet.py` not raised.
- [ ] `pytest observability/tests tests/golden -q -m "not live"` green, incl. the golden-day latency
  recording (T1 gate); fresh reviewer before merge.
- [ ] Hand-off lists: tests broken but not owned, the `runtime/metrics.py` shim status, and OPEN 1.
  No file outside `observability/` edited.
