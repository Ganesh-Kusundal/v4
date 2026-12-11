# INT — Integrator (between waves)

## Wave/gate

- **Wave:** none — serial, between waves (master §2: "Integrator, between waves (serial)"; the lead session). Acts at every wave boundary from L0 through 4c/5, and at the start of wave 3b for contract edits (R7).
- **Gate to leave a wave (INT's own exit condition, §2):** the wave's branches merged in §4 order, wiring files edited, full suite + golden-day hashes run, manifest regenerated (`manifest.py --check`), tag `refactor-wave-N` applied. INT also runs one owner run of `trading/tests` outside the sandbox (§0.3 rules) in its gate.
- **Merge order:** INT executes the §4 merge order per wave (wave 1: W1D, W1A, W1B, W1E, W1C; wave 0: none listed). New routes/CLI modules are created by their workstream and **registered by INT** (§2).
- **Live trading (corrections R6 / D7):** INT enforces the R6 table at each tag — waves 0–2b: core live only at a tagged boundary after the gate + owner's out-of-sandbox run, Node desk live after wave 1; **3a–3b: no live orders anywhere (paper only)**; 3c gate: core live at the tag, Node paper-only; 4a–4b: core live at a tag, Node paper-only; 4c gate: core (now Python desk) live.

## Files

Authority: `file-manifest.csv` (computed 2026-12-11). INT is first owner on all 68 rows.

| final_action | Count |
|---|---:|
| modify | 68 |
| move | 0 |
| delete | 0 |
| untouched | 0 |

Grouped by directory (co-owner order):

| Directory | n | final_action | Owners in order |
|---|---:|---|---|
| `trading/tests/contracts/` | 23 | modify | INT |
| `tests/` (root guards incl. `tests/regression/`, `tests/runtime_audit/`) | 21 | modify | INT |
| `trading/tests/integration/` | 4 | modify | INT |
| `trading/tests/fixtures/recorded/` | 3 | modify | INT |
| `trading/tests/` (`conftest.py`, `risk_support.py`) | 2 | modify | INT |
| `.github/workflows/` (`parity.yml`, `quality-gate.yml`) | 2 | modify | INT |
| `deploy/` (`Dockerfile`, `Dockerfile.vibe`) | 2 | modify | INT |
| `interfaces/src/tradex_interfaces/` (`cli.py`; `fastapi_app.py`) | 2 | modify | INT; `fastapi_app.py` INT W3D W4F |
| `scripts/` (`coverage_floors.py`, `dev_stack.sh`, `predeploy_gate.sh`) | 3 | modify | INT |
| Repo root (`pyproject.toml`, `uv.lock`, `conftest.py`, `.ruff_baseline`, `.mypy_baseline`, `.pre-commit-config.yaml`) | 6 | modify | INT |

- INT is position 1 in `owners_in_order` on 68/68 rows; the only co-owned row is `fastapi_app.py` (INT W3D W4F).
- No NEW_DIRS entry for INT in `check_ownership.py`; new files are allowed under directories INT already owns at least one file in (e.g. `tests/`, `interfaces/src/tradex_interfaces/`, `scripts/`).
- Not INT-owned despite INT tasks below (integrator edits at merge per §2, ownership stays with the named owner — see OPEN items): `startup.py`, `routes/chart.py`, `domain/.../events.py`, `execution/.../sqlite_event_store.py`, `observability/tests/test_deploy_artifacts.py` (W4F W5A), `scripts/mypy_ratchet.py` (W5B).
- `manifest.py`, `check_ownership.py`, `file-manifest.csv` and the plan folder itself are unlisted tooling beside the master plan; INT regenerates the manifest (`manifest.py --check`) after any move or delete (§2).

## Consumes / Produces

**Consumes**

- Every wave's workstream branches, merged in §4 order; each hand-off's listed broken tests (no-overlap rule, corrections Part 1) and listed shims (R2–R4).
- Golden-day hashes from `tests/golden` (W0) — run at every integrator gate (§2).

**Produces**

- Tags: `refactor-base` (L0, §0.1 L0.7) and `refactor-wave-N` per wave (§2).
- Registrations: new route/CLI modules created by workstreams (incl. W3B T10 core market routes, `cli_lake.py`) registered in `fastapi_app.py`/`cli.py` (§2; corrections R2–R4).
- Import-contract edits in `pyproject.toml` where a wave's merge notes name them (Part 1 contract row; R7's two wave-3b edits), `ignore_imports` stays empty.
- Shim deletions when the last use is gone, latest at the 4c merge (R2–R4).
- Fixes, at merge, to tests whose owner is inactive that wave (verify/tests.md structural case 2; corrections no-overlap rule: "the integrator (or the test's owner in a later wave) fixes it at merge").

## Tasks

Conflict (one line): Part 1 (auth stripped in 4a, W4F deletes the package, 11 auth tests) is overridden by Part 2 D10 — core auth and `httputil/` stay untouched; Part 2 wins.

1. **Wave merges, tags, full gate** (§2, every wave): merge in §4 order; edit only wiring files INT owns (`pyproject.toml`, `uv.lock`, `conftest.py`, `interfaces/.../fastapi_app.py`, `interfaces/.../cli.py`, `.github/`, root `tests/`); run full suite + golden-day hashes; `manifest.py --check` after any move/delete; tag `refactor-wave-N`; include one owner run of `trading/tests` outside the sandbox (§0.3). Files: INT rows above. Test: no named test — gate: the wave gate (§4) of the wave being merged, every wave.
2. **T31 — pytest root pin** (§0.3): per-package runs never write the operator runtime tree. Files: root `conftest.py`, `pyproject.toml`. Test: `test_package_run_uses_tmp_runtime_dir`.
3. **Loopback assert in every mode** (corrections R2–R4, ex-W0 T4): files `interfaces/src/tradex_interfaces/fastapi_app.py`, `cli.py`. Lands in the wave-0 gate, before W4A would strip auth dependencies (D10 now leaves auth in place, but the assert is still required). Tests: `test_loopback_assert_in_every_mode` (R8); master §5 name `test_refuses_non_loopback_bind`.
4. **End-of-wave-1 fixture capture** (corrections C11): capture sizing, gates and fees TS fixtures after W1C merges, for the 4a gate (R9). Files: `tests/golden/fixtures/ts_parity/*.json` — see OPEN-1 (that directory is W0's NEW_DIRS, not INT's). Test: no named test — gate: wave 1 (fixtures for the 4a gate per R9).
5. **Wave-1 merge wiring for safety routes** (R5 context): W1A merges before W1E (§4 order already); INT registers W1E T10's `routes/safety.py` if it arrives as a new module. Test: no named test — gate: wave 1.
6. **Wave-2a guards** (corrections R10): guard "one fee function" and guard "no wall clock in domain, strategy, execution" (INT, wave 2a). Files: root `tests/` (INT-owned). Test: no named test — gate: wave 2a (full suite green, §4).
7. **Unique-names guard coordination** (verify domain-support E13; exec-strategy-analytics): INT runs/updates `tests/test_unique_toplevel_names.py` before/with W2A T1 (new `Trade`/`Clock` names) and drops allow-listed duplicates when their owner deletes them. Files: `tests/test_unique_toplevel_names.py` (INT row). Test: no named test — gate: wave 2a.
8. **Wave-2b limits wiring** (corrections R8): INT wires `startup.py:1192` and `routes/chart.py:259` at the 2b merge so the gate test can pass. Files: those two call sites (not INT-owned rows — see OPEN-2). Test: `test_every_configured_limit_reaches_risk_manager`.
9. **Remaining contract edits named in merge notes** (Part 1 contract row): any import-contract change a wave cannot avoid is an INT task named in that wave's merge notes; `ignore_imports` stays empty. Files: `pyproject.toml`. Test: no named test — gate: the gate of the wave introducing the edit (`lint-imports` clean).
10. **Wave-3b contract edits** (corrections R7): (1) `application` may import `tradex_strategy` and `tradex_analytics` (still not market_data/brokers/config/runtime/interfaces); (2) `replay` may import `tradex_application`. Both checked by `lint-imports` before W3A begins; if either creates a cycle, fallback is a new leaf package `tradex_pipeline` with the same rules. Files: `pyproject.toml`. Test: no named test — gate: wave 3b entry (`lint-imports` passes before W3A).
11. **Register W3B T10 routes + compatibility router handling** (R2–R4, R6): W3B creates the core market routes (co-owns `routes/_market_helpers.py`) and mounts the gateway's `/v1/*` paths as a compatibility router for 3a–4c; INT registers the routes and points the Node backend's gateway base URL at the core (one setting). The compatibility router is deleted in 4c. Files: `fastapi_app.py`, `cli.py`, Node backend setting (one setting, owner file per R6). Test: no named test — gate: wave 3a (router mounted); deletion gated at 4c.
12. **Register `cli_lake.py`** (§2 new-CLI rule; W1B T3): INT registers the module W1B creates. Creation ownership is OPEN-1 in the W1B brief. Files: `interfaces/.../cli.py` (registration site per §2). Test: no named test — gate: wave 1.
13. **Journal-event additions on request** (R2–R4 journal-events paragraph): an event discovered after wave 2a is requested from INT, who adds it between waves. Files: `domain/src/tradex_domain/events.py` + allowlist in `execution/.../sqlite_event_store.py` (neither INT-owned — see OPEN-2). Test: no named test — gate: the next wave gate after the addition.
14. **Shim deletion** (R2–R4 shim rule): INT deletes each listed shim when its last use is gone, latest at the 4c merge. Known shim sites named in sources: `fastapi_app.py:362,376`, `routes/stream.py:115,904,1102`, `interfaces/_helpers.py:59-77` (after W3B), `BacktestEngine(` callers `routes/chart.py:269`, `agent/tools.py:130` (after W3A), plus the `tradex_runtime.bar_aggregator` allowlist alias (C2 — alias lives in the allowlist, owned by W1A/W3B). Test: no named test — gate: 4c (latest); earlier when last use is gone.
15. **Fix same-wave collisions at merge** (corrections no-overlap rule; verify/tests.md: 42 wave-1 collisions, 85 files importing same-wave-changed sources): tests a workstream breaks but does not own are fixed by INT (or the test's later-wave owner) at merge. Files: the test files named in hand-offs. Test: no named test — gate: each wave's gate.
16. **One-error-shape registration at the 4a merge** (R2–R4: W4A T4 relocates to INT at the 4a merge): one error shape in `fastapi_app.py`. Files: `interfaces/src/tradex_interfaces/fastapi_app.py` (INT first owner). Test: no named test — gate: wave 4a.
17. **D2 minimal deploy edits at the 4c merge** (Part 1 INT row + D2): `deploy/Dockerfile:61-62`, `scripts/predeploy_gate.sh`, `scripts/coverage_floors.py`, `scripts/dev_stack.sh`, and `observability/tests/test_deploy_artifacts.py` reference the gateway/`httputil` — minimal edits only. Files: also note `scripts/mypy_ratchet.py:36,38` names moved/deleted packages (verify data-gateway/domain-support E24) — that file is W5B-owned (wave 5), see OPEN-3. Test: no named test — gate: wave 4c.
18. **4c package removal from build wiring** (master W4F T2 parenthetical): INT removes the Node backend and gateway shell packages from `pyproject.toml`, the import contracts and CI; core auth and `httputil` **stay** (D10). Files: `pyproject.toml`, `.github/workflows/*`, baselines. Test: no named test — gate: wave 4c (suite green with shell removed, §4 4c gate, as amended by D10).
19. **Extend `tests/test_removed_surfaces.py`** (master W4F T3, marked "(integrator)"): hold the 4c deletions. Files: `tests/test_removed_surfaces.py` (INT row). Test: no named test — gate: wave 4c.
20. **L0 merge/tag mechanics** (§0.1 L0.7, §2): commit series per package is L0's; INT's part is re-running `manifest.py` from the repo root and tagging `refactor-base` once L0.2/L0.3 evidence is recorded, with `ruff check` brought to the baseline (P2). Test: no named test — gate: L0 complete (P0) before wave 0.

## Shims

INT is the deleter, not the creator: delete each workstream-listed shim when the last importer outside the mover's ownership is gone, and at the latest at the 4c merge (R2–R4). Sites are listed in Task 14. INT must not delete the `tradex_runtime.bar_aggregator` allowlist alias (C2) while stored `BarRevised` events may still name it — the alias is removed by its file owners; INT's deletion duty covers re-export modules.

## Review disposition

| Finding (`review.md`) | Disposition |
|---|---|
| §C.2: `manifest.py` dead rules (first match wins) — `observability/tests/test_deploy_artifacts.py`, `replay/.../monte_carlo.py` rows wrong | Fixed in corrections R2–R4: rule order fixed; `sensitivity.py`, `ConfirmDialog.tsx`, `runtime/context.py`, `gateway/tests/test_auth.py` now delete; `feed_integrity.py` is W3B's. INT re-runs `manifest.py --check` at every merge (Task 1) so regressions surface. |
| §C.3: tasks assigned to files the workstream does not own (C8/C9→W1C, W3A T12, replay guard→W3D, W3B T10, W4C T2→W4A T7, W4A T1/T4→INT/W4D, W2D T3→W2A T10, W0 T4→INT) | Fixed in corrections R2–R4 table (each re-homed; W4A T4 re-homed to INT = Task 16). Residual gaps are OPEN-1/OPEN-2/OPEN-3 below. |
| §C.9: stale §3 numbers (files and action counts) | Fixed — manifest regenerated after Part 2 (master §3: 2,144 files; 1,699 modify · 70 move · 257 delete · 118 untouched, after D9/D10). INT keeps it regenerated per Task 1. |
| §B (tests) "Pytest config": `pyproject.toml` testpaths/pythonpath/markers, `.github/workflows/parity.yml` paths, `tests/test_removed_surfaces.py` references must change with any test move | Dropped by decision D9 for the move itself (tests stay); residual INT items are T31 root pin (Task 2), 4c wiring removal (Task 18) and `test_removed_surfaces.py` (Task 19). |
| §B (tests) "Conftest and fixtures": `trading/tests/conftest.py` websocket shim would be lost by a move; `risk_support.py` (63 importers) move breaks imports | Dropped by decision D9 (no move). `risk_support.py` and `trading/tests/conftest.py` are INT rows (modify) if a same-commit import change is ever needed; no task is created by D9. |
| §D.1–D.9 (ordering risks, collectively INT's gate duty) | Fixed in corrections: D.1→R5 (W1A T8/W1E T10); D.2→R6 (compatibility router + Node paper-only, Task 11); D.3→R8 wave-3a gate tests (W3B brief); D.4→R7+R8 wave-3b guards/test (Tasks 10, W3A brief); D.5→R8 (Task 8); D.6→R13 (W3C brief); D.7→R2–R4 (Task 3); D.8→R5 (W4E halt control, later brief); D.9→R5/R8. INT enforces each at its wave tag (Wave/gate above). |
| §A §8: guards "one fee function" and "no wall clock in domain/strategy/execution" — no task | Fixed in corrections R10: INT, wave 2a (Task 6). |
| Must-fix 3 (manifest rule order + §3/§5 alignment), 6 (live column + gateway state), 7 (contract edits), 8 (gate tests at merges) | Fixed in corrections R2–R4 (3), R6/D7 (6, Task 11), R7 (7, Task 10), R8 (8, Tasks 3, 8). |
| OPEN-1: Task 4 (C11 capture) writes into `tests/golden/` — W0's NEW_DIRS, not INT's; `check_ownership.py INT` would reject the fixture files | OPEN — needs brief-level resolution: extend INT's NEW_DIRS (or assign capture files to W0 under INT direction) before end of wave 1. Same pattern as W1B's `cli_lake.py` (W1B brief OPEN-1). |
| OPEN-2: INT tasks 8, 13 edit files INT does not own (`startup.py:1192`, `routes/chart.py:259`, `events.py`, allowlist) — §2 integrator privilege vs `check_ownership.py` | OPEN — needs brief-level resolution: sources explicitly assign these edits to INT at merge (R8, R2), but the checker will flag them. Brief must state the exception mechanism (owning workstream merges the hunk, or INT is added to those manifest rows for that wave). |
| OPEN-3: Task 17's `observability/tests/test_deploy_artifacts.py` is W4F W5A-owned and `scripts/mypy_ratchet.py` is W5B-owned (wave 5), yet both name gateway/`httputil` packages removed/moved at 4c/3a | OPEN — needs brief-level resolution: assign the 4c minimal edits on those two files to INT (with rows added) or to W4F/W5B in their waves; sources split between Part 1 INT row, domain-support E20/E24 (INT/W4F at 4c) and the manifest. D10 (`httputil` stays) narrows but does not close this. |

## Handoff checklist (master §2, copied)

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py INT <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest tests trading/tests/contracts trading/tests/integration tests/golden -q -m "not live"
```

(INT's gate is broader than the template line: full suite + golden-day hashes + `manifest.py --check` + one out-of-sandbox `trading/tests` owner run, Task 1. The template's `<owned test paths>` for INT are the paths shown.) Plus master §2 isolation prerequisite and stop conditions, which INT adjudicates: a golden hash change without a listed reason, an import-contract failure, or a task needing a same-wave file owned by another workstream stops the merge.
