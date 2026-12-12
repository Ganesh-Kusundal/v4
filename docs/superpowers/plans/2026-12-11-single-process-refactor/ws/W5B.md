# W5B — Broad-handler ratchet (wave 5)

Consolidated from: master plan §4, §5 (W5B); `corrections.md` Part 1 and Part 2 (R2–R4 ownership of `fill_sources.py`, D8, D9, D10); `review.md` A–D, F; `verify/brokers.md`, `verify/data-gateway.md`, `verify/domain-support.md`, `verify/exec-strategy-analytics.md`, `verify/runtime-replay.md`, `verify/tests.md`; `file-manifest.csv`. Later source wins.

## 1. Goal and wave

Add a ratchet that counts broad exception handlers and can only go down, then lower the count, starting with the order path. Fix the existing ratchet scripts so they name packages that still exist.

- **Wave:** 5. **Depends on:** W4F (4c tag).
- **Merge order in wave 5:** **W5B**, W5A, W5D. Wave 6 (W3E, W3F, W3G, AI tier, W6A) starts after W5B.
- **Live trading:** allowed at a tag. Changes here touch the order path, so each is behaviour-preserving.

## 2. Files

256 manifest rows, all modify.

| Directory | Rows | Owners |
|---|---|---|
| `brokers/` (`pyproject.toml` 1, `src` 67, `tests` 54) | 122 | W1D then W5B |
| `execution/` (`pyproject.toml` 1, `src` 24, `tests` 20) | 45 | W1A then W5B, except the three below |
| `strategy/` (1, `src` 38, `tests` 9) | 48 | W2C then W5B |
| `runtime/` (1, `src` 11, `tests` 10) | 22 | W3A then W5B |
| `reactive/` (1, `src` 4, `tests` 4) | 9 | W5B |
| `trading/tests/reactive/` | 8 | W5B |
| `scripts/` | 2 (`ruff_ratchet.py`, `mypy_ratchet.py`) | W5B |

Listed individually:

- **shared with more than one earlier owner:** `execution/src/tradex_execution/fill_sources.py` (W1A, W3A, W3G, W5B), `slippage.py` (W1A, W3G, W5B), `sqlite_event_store.py` (W1A, W3B, W5B). W3G is wave 6, so it edits the first two after W5B, whatever the order in the manifest column.
- **manifest note:** `runtime/src/tradex_runtime/replay_controller.py` — "becomes ReplayRun (W3A T3)".
- No delete, no move. New directories: none. The new script goes in `scripts/`, which W5B already owns files in.

## 3. Consumes / Produces

**Consumes**
- The tree at the 4c tag (no gateway package).
- `scripts/ruff_ratchet.py` as the model for the new script.
- A broad-handler count taken at W0 (see open question 1).

**Produces**
- `scripts/broad_handler_ratchet.py` and its committed baseline.
- A broad-handler count lower than at W0.
- `scripts/mypy_ratchet.py` with a target list that matches the tree.

## 4. Tasks

1. **The ratchet script.** `scripts/broad_handler_ratchet.py`, modelled on `ruff_ratchet.py`: counts broad handlers per package, fails when a count rises. It skips generated code (`brokers/src/tradex_brokers/proto/*_pb2.py`). Files: `scripts/broad_handler_ratchet.py`, a baseline file beside the other baselines (INT owns root baselines: report the file for INT to add). Test: none named in the sources; proof is the script failing on an added handler. [plan W5B; `verify/brokers.md`]
2. **Clear the order path first.** Narrow or remove broad handlers in `execution/src/tradex_execution/engine.py`, then the stream modules and `pipeline.py` (see open question 2 for the two W5B does not own), then the rest of the owned `src/` trees. A change must not alter what the order path does on failure: kill-switch, journal and unknown-outcome behaviour are pinned by W1A's tests and stay green. Files: owned `src/` trees. Test: none named; the wave-5 gate (count lower than at W0) and the owned suites. [plan W5B]
3. **Lower the baseline.** Commit the lower counts so the ratchet holds them. Test: the ratchet script. [plan W5B; plan §4 wave 5 gate]
4. **Fix `scripts/mypy_ratchet.py`.** Line `:36` names `gateway/src/tradex_gateway`, deleted at 4c; update the target list to the packages that exist. Line `:38` (`httputil/src/tradex_http`) stays: `httputil` is kept (D10). Test: the script runs on the wave-5 tree and the baseline does not rise. [`verify/data-gateway.md`; `verify/domain-support.md` E24; D10]
5. **Stale path comments.** Fix comments that name a deleted or moved path in `strategy/src/tradex_strategy/core/scanner.py:184`, `sizing.py:61`, `spec_validator.py:112`, `runtime/src/tradex_runtime/replay_controller.py:24`. Tests stay under `trading/tests/` (D9), so a comment that names a test still there is left alone. Test: none. [`verify/tests.md`; D9]

## 5. Shims and hand-off notes

- W5B leaves no shim. If narrowing a handler needs a change to a function another workstream owns, stop and report.
- Tests of other owners: `verify/tests.md` counts 1,018 test-to-source import pairs on the trees W5B edits. Under D9 the tests do not move, so nothing rebases. A narrowed handler can turn a swallowed error into a raised one; report every test outside W5B's rows that fails for that reason, with the handler, and do not edit it.
- `trading/tests/reactive/` had no owner before wave 5 while W1A and W3A changed code four of its files import; report its state at the start of the wave.
- W5B is the last owner before wave 6 on `fill_sources.py` and `slippage.py`; hand W3G the handler count for both.
- Report to INT: the baseline file to add, and any broad handler found in a file W5B does not own.

## 6. Findings in this area

| Finding | Disposition |
|---|---|
| Review B data-gateway: `scripts/mypy_ratchet.py:36,38` names moved or deleted packages and is W5B's | task 4; the break between 4c and wave 5 is INT at merge |
| Review B brokers: generated `proto/*_pb2.py` must be skipped | task 1 |
| Review B brokers: shims `dhan|upstox/{instruments,master,auth_flow}.py` and docstring-only mixins carry the wrong action | W1D (wave 1); W5B treats whatever remains as ordinary source |
| Review B exec-strategy-analytics: live-orders gates at `risk.py:93,777` | W1A / W1E (wave 1); no handler change may weaken them (task 2) |
| Review B runtime-replay: `feed_integrity.py` and `data_only.py` listed as W3A, W5B | fixed in the manifest for `feed_integrity.py` (W3B); `data_only.py` fate is W3A/W3B's; W5B edits only what exists at wave 5 |
| Review B runtime-replay: `replay_controller.py` becomes `ReplayRun` | W3A T3; manifest note; task 5 touches its comment only |
| Review B runtime-replay: opposite error policy (live counts and continues, backtest aborts) | fixed in R7 (`on_handler_error`); task 2 must not change either policy |
| Review C3: `fill_sources.py` owners | fixed in the manifest (W1A, W3A, W3G, W5B) |
| Review F: a fresh reviewer per workstream is heavy | not a W5B matter; protocol stays as in plan §2 |
| `verify/brokers.md`: all `brokers/tests/**` rows carry W5B although its scope is `src/` and scripts | INT at merge (manifest rule); W5B edits tests only where a narrowed handler changes an owned test |
| `verify/exec-strategy-analytics.md`: `research_run_store.py` and `validation_report_store.py` are W1A, W5B rows that W3A needs | INT at merge; not changed here |
| `verify/tests.md` wave 5: W5B edits `src/` under moved tests | dropped: D9 removed the move |
| `verify/tests.md`: `trading/tests/reactive/` has no owner before wave 5 | section 5 |
| `verify/tests.md`: source comments naming `trading/tests` paths | task 5 |

## 7. Out of scope / moved elsewhere

- W5C (moving tests): dropped by D9.
- Handlers in `interfaces/`, `application/`, `market_data/`, `analytics/`, `replay/`, `config/`, `domain/`: not W5B's files.
- `print` removal and structured logs: assigned to W5A by R10 (see W5A open question 2).
- Modelled-depth fills in `fill_sources.py` and `slippage.py`: W3G, wave 6.
- Any change to error policy, kill-switch or journal semantics.

## 8. Gate to hand off

- Broad-handler count lower than at W0 (wave-5 gate), held by the new ratchet.
- `scripts/ruff_ratchet.py`, `scripts/mypy_ratchet.py` and `scripts/broad_handler_ratchet.py` pass; no baseline rises.
- `check_ownership.py W5B <base>` passes; `lint-imports` 0 violations.
- Owned suites (`brokers/tests`, `execution/tests`, `strategy/tests`, `runtime/tests`, `reactive/tests`, `trading/tests/reactive`) and `tests/golden` pass with `-m "not live"`; golden hashes unchanged.

## 9. Open questions

1. **No W0 count exists.** The gate is "lower than at W0", but no wave-0 task records a broad-handler count. Either INT records it at wave 0 with the definition of "broad", or the baseline is taken at the 4c tag.
   **Ruled 2026-12-12:** no W0 count exists, so the wave-5 base count is the
   reference. Measured 355 at `eee17845`; W5B took it to 346 and recorded that.
   The `interfaces` row went 74 → 96 because the file was last written at wave
   3a and waves 3c/4 added route handlers W5B does not own; that rise is stated
   in the commit, and `tests/test_broad_handler_baseline.py` holds 96 from now on.
2. **"Stream modules" and `pipeline.py`.** Plan §5 names them as the order path to clear first. `application/src/tradex_application/pipeline.py` is W3A's and `interfaces/.../routes/stream*.py` are W3D's and W4A's. Does "stream modules" mean the broker socket modules W5B owns (`brokers/.../common/streaming.py`, `dhan/ws_streams.py`, `upstox/ws_streams.py`), and who clears `pipeline.py`?
   **Ruled 2026-12-12:** yes — the broker socket modules W5B owns. `pipeline.py`
   and the route modules stay with their owners (W3A, W3D, W4A); W5B did not
   edit them, so their handlers remain in the baseline as recorded.
