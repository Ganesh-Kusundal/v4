# W1B — Lake single writer (wave 1)

## Wave/gate

- **Wave:** 1, in parallel with W1A, W1C, W1D, W1E.
- **Gate to leave the wave (§4):** each §1 correctness item has a test that failed before and passes now; golden hashes unchanged except listed reasons. Corrections R9: issue 6 counted only if W0V confirms it (not a W1B item).
- **Merge order (§4):** W1D, W1A, **W1B**, W1E, W1C — W1B merges third, after W1D (T9 needs W1D's `BaseBroker.limits` merged first, corrections R10) and after W1A.
- **Live trading (corrections R6 / D7):** after wave 1's gate, core live orders allowed at the tagged wave boundary after the owner's out-of-sandbox run; Node desk live orders allowed after wave 1's gate. No live orders during 3a–3b (later waves); between 3a and 4c the Node desk reads quotes/bars/depth through W3B T10's compatibility router (R6).

## Files

Authority: `file-manifest.csv` (computed 2026-12-11). W1B is first owner on all 85 rows.

| final_action | Count |
|---|---:|
| modify | 66 |
| move | 0 |
| delete | 19 |
| untouched | 0 |

Grouped by directory (co-owner order in brackets):

| Directory | n | final_action | Owners in order |
|---|---:|---|---|
| `market_data/tests/` | 20 | modify | W1B W3B W3F |
| `trading/tests/datalake/` | 20 | modify | W1B W3B |
| `market_data/src/tradex_market_data/` (`parquet_storage.py`, `paths.py`, `sync_service.py`, `universe_sync.py`, `gap_detector.py`, `parallel_fetcher.py`, `fundamentals/store.py`, …) | 19 | modify | W1B W3B W3F |
| `market_data/` (package root file) | 1 | modify | W1B W3B W3F |
| `trading/scripts/` | 15 | delete 14, modify 1 | W1B |
| `scripts/` (5 root lake scripts: `backfill_gap.py`, `sync_icicilife.py`, `check_icici_isin.py`, `check_icicipruli_master.py`, `investigate_icicipruli.py`) | 5 | delete | W1B |
| `trading/tests/scripts/` | 5 | modify | W1B |

- The one `modify` under `trading/scripts/` is `seed_e2e_datalake.py` (kept, corrections R2–R4 — W0 T1's generator). The other 14 `trading/scripts/` rows delete.
- Created: `interfaces/src/tradex_interfaces/cli_lake.py` (master §5) — **not** in the manifest and **not** a NEW_DIRS grant for W1B (see OPEN-1). Master §2: a new CLI module is created by its workstream and registered by INT.
- No NEW_DIRS entry for W1B in `check_ownership.py`.
- Test-home note (verify/tests.md; D9 drops the move): `trading/tests/datalake/` has 3 wrong-home files (→ strategy, runtime, domain by imports) and `trading/tests/scripts/test_audit_symbol_resolution.py` imports only brokers; same-wave collisions: W1B→W1D (2 files) and W1D→W1B (1 file). Per the no-overlap rule these are listed in the hand-off, not edited across ownership.

## Consumes / Produces

**Consumes**

- `BaseBroker.limits` (W1D, merges first in wave 1) for T9; limits come from the adapter actually used.
- Existing `SyncService.converge` and the `sync_lock` in `sync_service.py` (base for `lake_lock`, verify data-gateway).
- `seed_e2e_datalake.py` consumers: W0's golden-day generator (kept modify, above).

**Produces (master §5 + corrections)**

- `lake_lock(root: Path)` — cross-process and re-entrant; taken inside `ParquetStorage.upsert` and `SyncService.converge`.
- `datalake_root() -> Path` — the only resolver, evaluated at call time (replaces import-time constant + cwd-relative `'data'` defaults; see Shims for stale importers).
- `LakeWriter.clean_phantom(symbols: Sequence[str] | None) -> CleanReport`, `LakeWriter.rename_symbol(old: str, new: str) -> RenameReport`, `LakeWriter.reconcile(symbols, *, apply: bool) -> ReconcileReport`, plus backfill as a `LakeWriter` operation exposed through `cli_lake.py` (T3), and `sync_universe` / `sync_fundamentals` as `LakeWriter` operations (T8).
- `SyncService(..., broker_name: str)` — limits come from the adapter named; with T9, from the broker actually used.

## Tasks

Conflict (one line): master §5 T3 lists four `LakeWriter` ops and §6 claims W1B T1 covers issue 14; corrections Part 2 R10 adds T9 for issue 14 and Part 1 adds T8 — Part 2/Part 1 win over the §5 block, all three are in scope below.

1. **T1 — Lock inside the writer** (Review Focus 5): `lake_lock` taken inside `ParquetStorage.upsert` and `SyncService.converge`. Files: `market_data/src/tradex_market_data/parquet_storage.py`, `sync_service.py`. Tests: `test_upsert_takes_lake_lock`, `test_concurrent_writer_and_reader_see_whole_partitions`.
2. **T2 — One root resolver; delete the cwd-relative `'data'` defaults.** Files: `market_data/src/tradex_market_data/paths.py`, `parquet_storage.py` defaults. Test: `test_root_follows_env_set_after_import`. (Stale importers of the old import-time constant live in other owners' files — see Shims.)
3. **T3 — Clean, rename, reconcile, backfill as `LakeWriter` operations** exposed through `cli_lake.py`; delete the scripts (`trading/scripts/clean_datalake.py`, `rename_symbol.py`, `reconcile_bars.py`, `backfill_parquet.py`, and the remaining delete rows other than `seed_e2e_datalake.py`). Files: `market_data/src/...`, create `interfaces/src/tradex_interfaces/cli_lake.py` (OPEN-1), delete rows in Files table. Tests that execute the deleted scripts by path (`trading/tests/scripts/test_backfill_parquet.py`, `test_datalake_stats.py`, `test_reconcile_bars.py` and `trading/tests/datalake/test_destructive_tools_refuse.py`, `test_lake_writer_scripts.py`, per verify/tests.md) are rewritten against `LakeWriter`/`cli_lake.py` or deleted in wave 1 — those test files are W1B-owned. Test: no named test — gate: wave 1.
4. **T4 — Budget expiry and rate-gate timeout reported as failed symbols.** Files: `sync_service.py`. Test: `test_budget_expiry_reports_failed_not_skipped`.
5. **T5 — Single-writer guard.** Guard file `tests/test_single_lake_writer.py` is added by the integrator (master §5); W1B's obligation is that parquet write calls exist only in `parquet_storage.py` and `fundamentals/store.py` (with `universe_sync.py:34` routed through the writer under T8). Test: no named test function — gate: wave 1 (guard file named in sources; function name is not).
6. **T7 — Scanner reads through the causal door; parity with `history_as_of`** (§0.3, R16/T04). Files: W1B-owned `market_data/**` and `trading/tests/datalake/**` (the served-scanner causal test is among the wrong-home files — see Files note). Test: `test_scanner_never_sees_forming_bar`.
7. **T8 — `sync_universe.py` and `sync_fundamentals.py` become `LakeWriter` operations; `market_data/universe_sync.py:34` (a third parquet write site) goes through the writer** (corrections Part 1). Files: `trading/scripts/sync_universe.py`, `sync_fundamentals.py` (delete), `market_data/src/tradex_market_data/universe_sync.py`, `fundamentals/**`. Test: no named test — gate: wave 1.
8. **T9 — Fallback broker uses its own limits** (corrections R10, issue 14): `SyncService` takes the limits of the broker actually used (`BaseBroker.limits`; W1D merges first). Files: `sync_service.py`, `parallel_fetcher.py`/`gap_detector.py` limit readers as needed within W1B files. Test: `test_fallback_broker_uses_its_own_limits`.
9. **Keep `seed_e2e_datalake.py`** (corrections R2–R4): modify, not delete — W0 T1's generator and the E2E fixture seeder. Files: `trading/scripts/seed_e2e_datalake.py`. Test: no named test — gate: wave 0 (W0 consumption) / wave 1.

## Shims

W1B moves/renames no module in wave 1, so no re-export shim is created. Two deletions need hand-off listing under the no-overlap/shim rules:

- **Deleted scripts are executed by path** from tests outside W1B's ownership (verify/tests.md: `runtime/tests/test_domain_constant_adoption.py` loads `seed_e2e_datalake.py` and `datalake_stats.py` by path; six script tests are W1B-owned and covered by T3). List each out-of-ownership caller in the hand-off; its owner (or INT at merge) fixes it.
- **`datalake_root()` replaces the import-time constant**: verify data-gateway lists importers that go stale after T2 in other owners' files — `routes/chart.py:425`, `routes/stream.py:197,1200`, `routes/stream_indicators.py:146`, `feed_recovery.py:679`, `duck_analytics/config.py:32` (plus a second root, `FUND_STORE_DIR`). W1B lists them in its hand-off per the no-overlap rule; each file's owner switches in its own wave. If W1B leaves any alias at the old path, it must list it as a shim for INT to delete (latest 4c).

## Review disposition

| Finding (`review.md`) | Disposition |
|---|---|
| §A issue 13: lake written while read — task + test ok | Covered by T1 (`test_concurrent_writer_and_reader_see_whole_partitions`). No change. |
| §A issue 14: fallback broker keeps primary's limits — **no task, no test**; §6 falsely claims W1B covers it | Fixed in corrections R10: new W1B T9 with `test_fallback_broker_uses_its_own_limits` (Task 8). |
| §B (data-gateway) "Datalake root resolvers": after T2 the import-time constant goes stale in 5 non-W1B files; `FUND_STORE_DIR` is a second root | OPEN — needs brief-level resolution: corrections assign `datalake_root()` to W1B T2 but name no task for switching those five importers or the `FUND_STORE_DIR` second root. Brief must list each file, its owner and wave (no-overlap rule), or assign the switch to INT at the wave-1 merge. |
| §B (data-gateway) "Parquet write sites": `duck_analytics/testing.py:66` violates the T5 guard as written | OPEN — needs brief-level resolution: that file is W4D-owned; guard must exempt or move it (W4D/INT), W1B cannot edit it. State the exemption in the guard (INT-added, T5) or drop the disposition to W4D. |
| §B (data-gateway) "Lake scripts": `datalake_stats.py` and `audit_symbol_resolution.py` need read-only `cli_lake` ops; T3/T8 name none | OPEN — needs brief-level resolution: both scripts are `W1B delete` rows loaded by path in `runtime/tests` (other owner's tests). Brief must either add read-only `stats`/`audit` ops to T3/T8 scope or record their deletion as accepted with the runtime test routed to its owner/INT. |
| §B (data-gateway) "Lake scripts": `seed_e2e_datalake.py` marked delete but is W0 T1's generator | Fixed in corrections R2–R4: kept, W1B modify (Task 9). |
| §B (data-gateway) "Cross-ownership needs" (feed-file importers): not a W1B wave-1 item | Fixed in corrections R2–R4 shim rule: the moving workstream (W3B, wave 3a) leaves shims; INT deletes them (latest 4c). W1B's wave-1 duty is only the hand-off listing in Shims above. |
| §B (tests) same-wave collisions W1B→W1D (2 files), W1D→W1B (1 file); wrong-home datalake/scripts files | Fixed in corrections Part 1 no-overlap rule + D9 (tests stay put, no move): W1B lists broken tests in its hand-off; INT/test owners fix at merge. |
| §C.5: same-wave dependency W1D→W1B (`BaseBroker.limits`) omitted from graph | Fixed in corrections R10 (T9: "W1D merges first") and §4 merge order W1D, W1A, W1B, …. |
| §C.10: §5 "Files" lines vs manifest (W1B lines) | Fixed — manifest is authority (§3): W1B rows are exactly the Files table above; `cli_lake.py` creation is the residual gap (OPEN-1). |
| OPEN-1 (from §C.3 pattern): `cli_lake.py` under `interfaces/src/tradex_interfaces/` is outside every directory W1B owns and not in W1B's NEW_DIRS, so `check_ownership.py W1B` rejects the file master §5 tells W1B to create | OPEN — needs brief-level resolution: add `interfaces/src/tradex_interfaces` (or the single file) to W1B's NEW_DIRS/manifest, or have INT create the stub (INT owns `cli.py` in that directory) for W1B to fill. Until resolved, do not create it under W1B. |
| Must-fix 10 (issue 14 task + test) | Fixed in corrections R10: T9 + named test (Task 8). |

## Handoff checklist (master §2, copied)

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W1B <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest market_data/tests trading/tests/datalake trading/tests/scripts tests/golden -q -m "not live"
```

Plus master §2 isolation prerequisite (own worktree, `uv sync --frozen`, path assert before first test run), the no-overlap hand-off listing (Shims section), and INT registering `cli_lake.py` (§2: new CLI modules are created by the workstream, registered by the integrator).
