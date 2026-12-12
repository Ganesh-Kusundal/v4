# W5A — Observability (wave 5)

Consolidated from: master plan §4, §5 (W5A); `corrections.md` Part 1 (INT row, D2) and Part 2 (R10, R2–R4 manifest fix); `review.md` A–D, F; `verify/domain-support.md`, `verify/data-gateway.md`, `verify/runtime-replay.md`, `verify/tests.md`; `file-manifest.csv`. Later source wins.

## 1. Goal and wave

Measure the one pipeline: latency per stage, and counters for dropped frames, rejected stages and journal lag, recorded on a golden day. Add structured logs that carry a correlation id and remove `print`.

- **Wave:** 5. **Depends on:** W4F (4c tag), W3A (`build_pipeline` and its stages), W0 (golden-day harness).
- **Merge order in wave 5:** W5B, **W5A**, W5D.
- **Live trading:** allowed at a tag (after the 4c gate).

## 2. Files

10 manifest rows, all modify.

| Directory | Rows | Owners |
|---|---|---|
| `observability/` | 1 (`pyproject.toml`) | W5A |
| `observability/src/tradex_observability/` | 4 (`__init__.py`, `metrics.py`, `tracing.py`, `py.typed`) | W5A |
| `observability/tests/` | 5 | W5A; `test_deploy_artifacts.py` is W4F (4c) then W5A |

- **shared, W4F then W5A:** `observability/tests/test_deploy_artifacts.py`.
- The other four tests: `test_alert_rules.py`, `test_metrics_labels_buckets.py`, `test_metrics_thread_safety.py`, `test_observability_package_import.py`.
- No delete, no move, no manifest note. New directories: none; new files go inside `observability/`.

## 3. Consumes / Produces

**Consumes**
- `build_pipeline` in `application/src/tradex_application/pipeline.py` and its stage order (universe, screen, scan, strategy, risk, execution).
- The golden-day harness under `tests/golden/` (W0).
- Feed-state gauge and tick-age metrics from W3B T8; the gateway `_Metrics` counters W3B folded into the core.
- `correlation_id` as carried in the core error shape (W4A T4).
- `test_deploy_artifacts.py` as W4F left it.

**Produces**
- Per-stage latency histograms; counters for dropped frames, rejected stages and journal lag, in `tradex_observability.metrics`.
- A golden-day latency record.
- Structured logging with a correlation id.

## 4. Tasks

1. **Stage metrics.** Per-stage latency histograms and counters for dropped frames, rejected stages and journal lag. Files: `observability/src/tradex_observability/metrics.py`, `tracing.py`, `observability/tests/test_metrics_labels_buckets.py`, `test_metrics_thread_safety.py`. Test: none named in the sources; the two existing metrics tests cover labels, buckets and thread safety for the new series. [plan W5A]
2. **Golden-day latency.** Record stage latencies on a golden day and assert the budget there. Files: `observability/tests/`. Test: none named; this is the wave-5 gate. See open question 1 for "assert" versus "record". [plan W5A; plan §4 wave 5 gate]
3. **Structured logs and no `print`.** Logs carry a correlation id; `print` is removed. Files: `observability/src/tradex_observability/`. Test: none named. See open question 2 for the call sites outside `observability/`. [R10; design §9 phase 5]
4. **Keep the deploy-artifact test true.** After W4F's edit at 4c, own `test_deploy_artifacts.py` for the rest of the plan; no new assertion about `deploy/` is added. Test: `test_deploy_artifacts`. [manifest W4F then W5A; D2]

## 5. Shims and hand-off notes

- W5A moves nothing and leaves no shim.
- `runtime/src/tradex_runtime/metrics.py` is a shim that re-exports `tradex_observability.metrics.MetricsRegistry`, with callers in `startup.py`, `data_only.py` and `fastapi_app.py:523`. It is W3A's file; report whether it still exists.
- Tests of other owners that import `tradex_observability` (13 import pairs per `verify/tests.md`): adding series should not break them; renaming a metric would. Report any rename with the tests it breaks.
- Emitting the new metrics needs calls in `application/.../pipeline.py` (W3A), `execution/` and `runtime/` (W5B in this wave). W5A does not edit them; see open question 2.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review A, design §9 phase 5: structured logs with correlation id and removal of `print` have no task | task 3 (R10) |
| Review A, design §4: "a stage that cannot proceed emits a rejection event" has no test | task 1 counts rejected stages; the event and its test are W3A's: INT at merge |
| Review B data-gateway: gateway `_Metrics` (`gateway/.../app.py:51`) has no home | W3B T10 (3a); W5A consumes the result |
| Review B domain-support E20: `test_deploy_artifacts.py` is a deploy test owned by W5A in wave 5 but must change at 4c | fixed in the manifest (W4F then W5A); task 4 |
| Review C2: dead manifest rule hid that row | fixed (Part 2) |
| Review F: latency budgets in CI are over-scoped | OPEN (question 1); no decision D7–D11 covers it |
| Review F: T38/T39 soak | W3B T8, not W5A |
| `verify/runtime-replay.md`: no metrics registry in the backtest wiring | W3A (`build_pipeline` takes a metrics sink); consumed by task 1 |
| `verify/runtime-replay.md`: `runtime/metrics.py` shim | INT at merge; reported in section 5 |
| `verify/tests.md`: 13 test-to-source import pairs on observability in wave 5 | section 5 |

## 7. Out of scope / moved elsewhere

- Feed-state gauge, tick-age metrics and the soak run: W3B T8.
- Moving tests beside packages (W5C): dropped by D9.
- Deploy files and alert rules under `deploy/`: untouched; INT's minimal edits only (D2).
- Call sites in packages W5A does not own.

## 8. Gate to hand off

- Stage latencies recorded on a golden day (wave-5 gate).
- `check_ownership.py W5A <base>` passes; `lint-imports` 0 violations; ratchets not raised.
- `observability/tests` and `tests/golden` pass with `-m "not live"`.
- Hand-off lists any metric renamed, the state of the `runtime/metrics.py` shim, and the open questions.

## 9. Open questions

1. **Assert or record.** Plan §5 says the budget is "asserted on a golden day"; the wave-5 gate in §4 says "recorded"; the review calls CI budgets over-scoped and no decision settles it. Which one is the gate, and what is the budget?
   **Ruled 2026-12-12: record, no CI budget.** A timing threshold on a shared
   runner is a flake source, and a speed gate that flakes is a gate people stop
   running. The record is a shape record (375 bars x 6 stages, no losses) in
   `docs/operations/metrics-catalog.md`; a production p95 is read by a human
   from `/metrics`. Cost if wrong: nobody is alerted automatically to a slow
   stage, so a regression is found by an operator reading the dashboard.
2. **Who edits the call sites.** R10 gives "structured logs with correlation id and removal of `print`" to W5A, but W5A owns `observability/**` only. `print` calls and the stage instrumentation points sit in files of W3A, W5B, W3D and INT. Either W5A ships the logging and metrics API and the owners call it, or the manifest grants W5A those files.
   **Ruled 2026-12-12: W5A ships the API; owners call it.** W5A changed no file
   outside `observability/**`. `PipelineMetrics` and the correlation-id filter
   are the surface; the call sites in `application/.../pipeline.py` (W3A),
   `execution/` and `runtime/` (W5B) remain unwired, and that is the hand-off.
   Cost if wrong: the four series stay at zero in production until a caller
   exists, which reads as "nothing happening" rather than as "not wired" —
   hence this note.
