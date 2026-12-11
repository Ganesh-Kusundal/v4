# Verify: test-file mapping (`trading/tests/**` → per-package `tests/`)

Checked 2026-12-11 against the working tree (uncommitted state included), read-only. Method: one AST pass over the 425 `.py` files the manifest lists under `trading/tests/` (591 manifest rows including goldens and fixtures; 1,865 of the repo's 3,498 `def test_` functions). "Home" = the highest-layer `tradex_*` package a file imports, order `domain < http < config < reactive < observability < brokers < market_data < analytics < execution < strategy < replay < application < runtime < gateway < interfaces`. Imports are resolved to the source file (one hop through package `__init__` re-exports) and that file's owners are read from `file-manifest.csv`. Row-level data for every list here: `tests-wrong-home.csv` (column `check` = `wrong_home` 81 rows, `same_wave_collision` 175 rows, `imports_delete*` / `imports_move*` 186 rows).

## Directory map check

| Directory | Files (py) | Owners | Manifest target | No tradex import | Home differs | higher / lower | Import-derived homes of the differing files |
|---|---|---|---|---|---|---|---|
| `(top-level)` | 2 (2) | INT W5C | `tests/` | 1 | **1** | 0 / 0 | config 1 |
| `analytics` | 167 (21) | W2B W5C | `analytics/tests` | 2 | **1** | 1 / 0 | interfaces 1 |
| `application` | 2 (2) | W3A W5C | `application/tests` | 1 | **0** | 0 / 0 | - |
| `contracts` | 23 (23) | W1D W5C | `brokers/tests/contracts` | 3 | **17** | 12 / 5 | domain 5, strategy 4, runtime 3, replay 2, analytics 2, execution 1 |
| `datalake` | 20 (20) | W1B W3B W5C | `market_data/tests` | 2 | **3** | 2 / 1 | strategy 1, runtime 1, domain 1 |
| `execution` | 111 (111) | W1A W2D W5C | `execution/tests` | 1 | **18** | 18 / 0 | runtime 11, interfaces 4, replay 1, application 1, strategy 1 |
| `fixtures` | 3 (0) | INT W5C | `tests/fixtures` | 0 | **0** | 0 / 0 | - |
| `integration` | 4 (4) | INT W5C | `tests/integration` | 1 | **3** | 0 / 0 | runtime 3 |
| `interface` | 85 (69) | W1E W4A W5C | `interfaces/tests` | 2 | **0** | 0 / 0 | - |
| `parity` | 27 (26) | W3A W5C | `replay/tests/parity` | 1 | **17** | 12 / 5 | runtime 11, execution 3, brokers 1, strategy 1, interfaces 1 |
| `reactive` | 8 (8) | W5C | `reactive/tests` | 1 | **4** | 4 / 0 | runtime 2, execution 2 |
| `replay` | 18 (18) | W3A W5C | `replay/tests` | 1 | **0** | 0 / 0 | - |
| `runtime` | 74 (74) | W3A W5C | `runtime/tests` | 2 | **5** | 3 / 2 | interfaces 3, domain 2 |
| `scripts` | 5 (5) | W1B W5C | `market_data/tests/scripts` | 2 | **1** | 0 / 1 | brokers 1 |
| `sdk` | 8 (8) | W1D W5C | `brokers/tests/sdk` | 1 | **7** | 7 / 0 | runtime 7 |
| `strategy` | 34 (34) | W2C W5C | `strategy/tests` | 2 | **4** | 4 / 0 | runtime 3, replay 1 |

- The directory-name rule holds for `analytics`, `application`, `interface`, `replay`, `datalake`, `runtime` (≤ 5 exceptions each). `interface` and `runtime` cannot fail this test by construction (they are the top layers), so "0 differ" there is weak evidence.
- It does **not** hold for four directories: `sdk` (7 of 7 are runtime tests, 0 import `tradex_brokers`), `contracts` (17 of 23; only 4 import brokers), `parity` (17 of 26; 11 need runtime, which sits above replay), `reactive` (4 of 7 tests import execution or runtime).
- `execution`: 18 of 111 reach above execution (11 boot `tradex_runtime`, 4 drive `tradex_interfaces` routes). Placed in `execution/tests` they make the execution suite depend on two higher layers.
- One exact path collision: `trading/tests/strategy/test_registry.py` → `strategy/tests/test_registry.py`, which already exists (5 tests there, 14 in the source). The manifest lists both rows with the same `target_path`; `manifest.py --check` does not test for duplicate targets. A plain move overwrites one file and breaks W5C's "test count before and after must match".

## Files in the wrong home

81 of 425 files (full list with imported packages: `tests-wrong-home.csv`, `check=wrong_home`). "higher" = imports a package above the target package; "lower" = does not import the target package at all.

Proposed corrections, by size of effect:

| Source | Manifest says | Evidence | Proposed home | Owner effect before W5C |
|---|---|---|---|---|
| `sdk/` (8 files) | `brokers/tests/sdk`, W1D | every file imports `tradex_runtime` (session/boot); none imports brokers; `sdk/conftest.py` patches `tradex_runtime.startup` | `runtime/tests/sdk` | owner should be W3A (runtime), not W1D |
| `contracts/` (23) | `brokers/tests/contracts`, W1D | homes: domain 5, strategy 4, runtime 3, replay 2, analytics 2, execution 1, brokers 3; CI runs the directory as one unit (`.github/workflows/parity.yml:76`) | `tests/contracts` (cross-package, integrator) — or split per home | W1D owns tests of strategy/execution/runtime it cannot run meaningfully |
| `parity/` (27) | `replay/tests/parity`, W3A | 11 need runtime, 1 interfaces, 5 do not import replay at all | `tests/parity` (cross-package) or `runtime/tests/parity` | none: W3A owns replay and runtime |
| `reactive/` 4 files | `reactive/tests`, W5C only | `test_bus_backpressure`, `test_bus_partition` → runtime; `test_bus_error_isolation`, `test_reactive_regression` → execution | home package of each | no owner before wave 5 (see next section) |
| `execution/` 18 files | `execution/tests` | 11 runtime, 4 interfaces, 1 each replay/application/strategy | leave in place but record as cross-layer, or move the 4 interfaces ones to `interfaces/tests` | W1A/W2D own tests that W1E/W3A changes can break |
| `strategy/` 4, `datalake/` 2, `analytics/` 1, `runtime/` 3 | package dir | import runtime/replay/strategy/interfaces above the target | leave, record | minor |
| domain-only files: `contracts/` 5, `runtime/` 2, `datalake/test_universe.py` | package dir | import only `tradex_domain` | `domain/tests` (`tests/domain` is W2A's) | W2A changes domain types but owns none of these |
| `scripts/test_audit_symbol_resolution.py` | `market_data/tests/scripts` | imports only brokers; tests `trading/scripts/*` | see Unmapped directories | — |

## Same-wave collisions

A collision = a test file owned by workstream X in wave N imports a source file that a different workstream Y changes in the same wave N. **85 files** (80 by import statement, 5 more by string reference such as a monkeypatch target, marked `*`). Wave 5 is excluded from the list and described below.

**Wave 1 — 42 files**

| Test owner → colliding owner | Files | Test files (`trading/tests/…`) → source modules imported |
|---|---|---|
| W1D → W1A | 14 | sdk/conftest, sdk/test_session_edges, sdk/test_session_provider_data, sdk/test_session_readiness → *startup*; contracts/test_ac22_single_path_to_venue, contracts/test_cqrs_signal_to_order, contracts/test_execution_boundary_contracts → *engine, events, fill_sources*; contracts/test_replay_isolation_contract, contracts/test_session_smoke → *events, startup*; contracts/test_cache_interface_unification → *trading_cache*; contracts/test_extension_contracts → *__init__**; contracts/test_research_contracts → *events*; sdk/test_live_fill_bridge_index → *engine, fill_sources*; sdk/test_session_lifecycle → *engine, fill_sources, startup* |
| W1E → W1A | 12 | interface/test_cli_serve, interface/test_interface_modules, interface/test_live_bind_policy → *startup**; interface/test_account_route_projection → *engine, fill_sources, projection*; interface/test_chart_backtest → *fees, risk, slippage*; interface/test_chart_backtest_cash_gate → *engine, fees, fill_sources, risk*; interface/test_fastapi_app → *engine, events, fill_sources, trading_cache*; interface/test_safety_adoption → *reconciliation*; interface/test_safety_route → *events, reconciliation, validation_report_store*; interface/test_safety_wiring → *events, reconciliation, sqlite_event_store, startup, validation_report_store*; interface/test_serve_strategy_wiring → *startup*; interface/test_ws_feed_status → *engine* |
| W1E → W1B | 12 | interface/test_chart_backtest_cash_gate, interface/test_chart_indicators, interface/test_datalake_root → *parquet_storage, paths*; interface/test_ws_indicator_push, interface/test_ws_indicator_tail_cache → *paths*; interface/test_chart_backtest → *market_provider, parquet_storage, paths*; interface/test_chart_history → *parquet_storage, paths, window_loader**; interface/test_interface_modules → *sync_service*; interface/test_intraday_restrictions → *corporate_actions*; interface/test_lake_gap_sync_parity → *parquet_storage*, symbol_resolve*, sync_service*; interface/test_t13_off_loop → *window_loader**; interface/test_ws_bars_replay → *market_provider, parquet_storage* |
| W1E → W1D | 4 | interface/test_safety_wiring, interface/test_ws_feed_status → *adapter*; interface/test_fastapi_app → *capabilities*; interface/test_lake_gap_sync_parity → *adapter** |
| W1A → W1D | 3 | execution/test_fill_product_type_backfill → *adapter*; execution/test_fill_sources_v3_port → *base*; execution/test_remaining_gaps → *provider_client* |
| W1B → W1D | 2 | datalake/test_parallel_fetcher → *resilience*; scripts/test_audit_symbol_resolution → *adapter* |
| W1D → W1E | 1 | contracts/test_extension_contracts → *__init__** |
| W1D → W1B | 1 | contracts/test_session_anchored_buckets → *market_provider, parquet_storage* |
| W1A → W1E | 1 | execution/test_live_cancel_reaches_venue → *orders* |

**Wave 2b — 6 files**

| Test owner → colliding owner | Files | Test files (`trading/tests/…`) → source modules imported |
|---|---|---|
| W2C → W2B | 3 | strategy/test_analytics_wiring, strategy/test_strategy_analytics_parity → *runtime*; strategy/test_strategy_spec → *registry* |
| W2D → W2B | 2 | execution/test_engine_gaps → *engine*; execution/test_strategy_id_attribution → *trade_metrics* |
| W2C → W2D | 2 | strategy/test_extensions_discovery, strategy/test_strategy_spec → *schema* |
| W2D → W2C | 1 | execution/test_strategy_id_attribution → *__init__* |

**Wave 3a — 35 files**

| Test owner → colliding owner | Files | Test files (`trading/tests/…`) → source modules imported |
|---|---|---|
| W3A → W3B | 35 | parity/test_mode_clock_and_timestamps, parity/test_sba_late_tick_parity, runtime/test_bar_aggregator, runtime/test_bar_aggregator_late_ticks, runtime/test_bar_frame_source, runtime/test_feed_integrity, runtime/test_replay_controller → *bar_aggregator*; runtime/test_boot_cold_start_wiring, runtime/test_feed_cold_boot, runtime/test_feed_instruments_boot, runtime/test_market_feed → *bar_aggregator, feed_recovery, feed_supervisor, market_feed*; parity/test_backtest_live_tape_parity, parity/test_slippage_vs_book_parity, runtime/test_tape_replay → *bar_aggregator, tape_recorder*; parity/test_corporate_action_parity, parity/test_golden_all_costs_parity, replay/test_backtest_corporate_actions → *corporate_actions*; runtime/test_feed_monitor, runtime/test_order_stream_watchdog, runtime/test_symbol_cadence → *feed_monitor, feed_supervisor, market_feed*; runtime/test_feed_recovery, runtime/test_feed_recovery_delivery, runtime/test_feed_recovery_epoch_alignment → *bar_aggregator, feed_recovery, feed_supervisor*; parity/test_tape_roundtrip, runtime/test_tape_recorder → *tape_recorder*; runtime/test_feed_registry_boot_tape, runtime/test_market_feed_reconnect_wire → *feed_supervisor, market_feed*; runtime/conftest → *bar_aggregator, feed_recovery*; runtime/test_boot_rollback → *market_feed*, tape_recorder**; runtime/test_feed_recovery_gap_count → *feed_recovery, feed_supervisor*; runtime/test_feed_recovery_path → *feed_monitor, feed_recovery, feed_supervisor, market_feed, parquet_storage*; runtime/test_feed_supervisor → *bar_aggregator, feed_supervisor*; runtime/test_market_feed_thread_safety → *market_feed*; runtime/test_order_stream_degraded_recovers → *feed_monitor, feed_supervisor*; runtime/test_tape_feed_attachment → *market_feed, tape_recorder* |

**Wave 4a — 5 files**

| Test owner → colliding owner | Files | Test files (`trading/tests/…`) → source modules imported |
|---|---|---|
| W4A → W4C | 5 | interface/test_safety_route, interface/test_safety_wiring → *validation_report*; interface/test_profiles_route → *profiles*; interface/test_transforms_route → *transforms*; interface/test_ws_indicator_tail_cache → *indicators* |

Three structural cases the per-file list does not show:

1. **Wave 3a is the hard one.** W3B moves or deletes six `runtime/` feed files; the 35 tests that import them (and `trading/tests/runtime/conftest.py`, which imports `bar_aggregator` and `feed_recovery` at module level, so the whole 74-file directory fails collection when they move) are owned by W3A. W3B's own Files line lists `trading/tests/datalake/**` only. Either the feed tests are reassigned to W3B, or W3B must leave import shims until W3A merges (merge order is W3B first).
2. **Source owner with no test owner in its wave** (not a collision, but the same stop condition). Files importing a source file whose owner cannot edit the test, and no test owner is active in that wave: wave 1 → 85 files (W1A changes `startup.py`/`engine.py`/`events.py`; 43 `runtime/`, 21 `parity/` tests are W3A's); wave 2a → 306 (W2A, expected: the gate says "no caller changed yet"); wave 2b → 78 (38 `runtime/` tests import W2D's `config`/`risk`); wave 3a → 60 (W3A changes break 15 `execution/`, 13 `interface/`, 7 `sdk/` tests); wave 3b → 64 (**W3D owns `routes/stream*.py`, `contracts.py`, `models.py` and no tests at all; 52 `interface/` tests import them**; W3C: 5 `runtime/` tests); wave 4a → 38 (W4C: 19 `analytics/` tests are W2B's); wave 4c → 64 (W4F: 59 `interface/` tests). Only the integrator can fix these, between waves.
3. **Wave 5.** Every moved file is W5C's while W5B edits `src/` in execution, brokers, strategy, reactive, runtime (1,018 test→source import pairs) and W5A edits observability (13). W5C moves files that W5B's changes may need edited; merge order (W5C first) covers it only if W5B rebases onto the new paths. `trading/tests/reactive/` has **no owner before wave 5** although W1A (engine) and W3A (runtime) change code 4 of its files import.

## Unmapped directories

Everything under `trading/tests/` not named in `TEST_HOME` (falls to `tests/<same path>`, INT then W5C):

| Path | Files | What it is | Used by | Proposed home |
|---|---|---|---|---|
| `trading/tests/conftest.py` | 1 | websocket receive-deadline shim (monkeypatches `WebSocketTestSession.receive` at import; no fixtures) | 10 `interface/` files and 1 `runtime/` file use `websocket_connect`; `interface/test_ws_receive_deadline.py:76` asserts the path string | **not** `tests/conftest.py` (it would cover only root `tests/`, where no websocket test lives): merge into root `conftest.py` (INT) or copy to `interfaces/tests/conftest.py` + `runtime/tests/conftest.py` |
| `trading/tests/risk_support.py` | 1 | shared `AppConfig`/risk-limit builders | imported as `trading.tests.risk_support` by 60 files in 8 test dirs, plus `config/tests/test_secret_file_permissions.py:127,143,163` and `tests/runtime_audit/test_phase1_bootstrap.py:14` | `tests/risk_support.py` works only if all 63 import lines change in the same commit; W2D (risk limits) will want to edit it in wave 2b and does not own it |
| `trading/tests/fixtures/recorded/` | 3 | recorded ITC 1m parquet ×2 + `manifest.json` | `datalake/` ×4 via `parents[1]/"fixtures"/"recorded"`; `contracts/test_recorded_provenance.py:37` via `REPO_ROOT/"trading"/"tests"/"fixtures"` and a hard-coded directory list at `:86-88` | `market_data/tests/fixtures/recorded` (4 of 5 users land in `market_data/tests`) |
| `trading/tests/integration/` | 4 | boot parity, extension wiring, full stack (all runtime-level) | — | `tests/integration` as mapped is fine |
| `trading/tests/<area>/__init__.py` | 14 | package markers | `runtime/test_feed_registry_boot_tape.py:12` (`from .test_market_feed`), `runtime/test_data_only_boot.py:20` and `contracts/test_indicator_parity_gate.py:40` (dotted `trading.tests.…` imports of other test modules) | they land as `<pkg>/tests/__init__.py`; no existing package `tests/` dir has one today, so the dotted names change |

Mapped by name but the mapping is moot or incomplete:

- `trading/tests/scripts/` (5) → `market_data/tests/scripts`. These tests execute `trading/scripts/*.py` by path (`test_backfill_parquet.py:11`, `test_datalake_stats.py:28`, `test_reconcile_bars.py:26`, `test_audit_symbol_resolution.py:27`), and `datalake/test_destructive_tools_refuse.py:12`, `datalake/test_lake_writer_scripts.py:14` do the same. W1B T3 deletes those scripts in wave 1, so these six files are rewritten against `LakeWriter`/`cli_lake.py` or deleted in wave 1 — there is nothing left for W5C to move to a `scripts/` directory.
- `trading/tests/analytics/goldens/` (145 files) moves with `analytics/`, but it is also read by `contracts/test_indicator_parity_gate.py:49`, `contracts/test_strategy_parity_gate.py:63`, `interface/test_profiles_route.py:24`, `interface/test_transforms_route.py:21` (all `parents[1]/"analytics"/"goldens"`), and written by `scripts/generate_goldens.mjs:20`, `scripts/generate_goldens_profiles.mjs:14`, `scripts/generate_goldens_transforms.mjs:14`, `scripts/goldens-provenance.mjs:26`, `scripts/generate_fixtures.py:11`, `scripts/regenerate-goldens.sh:57,64,65`. The manifest marks `scripts/` **untouched (no owner)**, so no workstream may fix those paths; `openalgo-charts.pin:6,9` and root `CLAUDE.md:223,242,253,254` name the path too.
- `trading/tests/interface/capture_lake_goldens.py` (not a test) hard-codes `trading/tests/interface` at `:45,47` and `trading/src` at `:46`.
- `trading/tests/strategy/_ac22_recorder.py` is imported as `strategy._ac22_recorder` by 3 files (`test_pending_durability.py:43`, `test_position_sizing.py:59`, `test_signal_strength_is_not_a_size.py:38`); that name stops resolving once the file is `strategy/tests/_ac22_recorder.py`.
- `trading/pyproject.toml`, `trading/benchmarks/` (2 files, `parents[2]` repo root, import analytics/domain): "untouched". After W5C `trading/pyproject.toml` configures a `tests` directory that no longer exists, yet `tests/test_removed_surfaces.py:24` still opens it — delete both the file and that reference, or keep the file.

## Conftest and fixtures

| conftest | Defines | Used by | After the move |
|---|---|---|---|
| `conftest.py` (root, INT) | hooks `pytest_configure`/`unconfigure`/`sessionfinish` (pin `TRADEX_RUNTIME_DIR` to a temp dir, fail the session if `<repo>/runtime` changed); autouse `_release_leaked_writer_locks`; session `tradex_runtime_dir` (no user in `trading/tests`) | every directory, root-dir runs only | unchanged; still applies to all targets |
| `trading/tests/conftest.py` | no fixtures; import-time websocket deadline patch | `interface/` (10 files, 2 set `_receive_timeout`), `runtime/` (1) | lost by all 11 unless merged into root `conftest.py`; mapped target `tests/conftest.py` covers none of them |
| `trading/tests/runtime/conftest.py` | `named_tape` (15 files), `no_tape` (2), autouse `_register_test_strategy`, hook registering marker `no_test_strategy` (2 files) | `runtime/` only | becomes `runtime/tests/conftest.py`: its autouse fixture then also patches `tradex_runtime.startup.all_strategies` for the 10 files already in `runtime/tests` (whether any of them needs the real strategy list was not checked); imports two modules W3B moves |
| `trading/tests/sdk/conftest.py` | autouse `_register_test_strategy` (same patch, no opt-out marker) | `sdk/` (6 tests) | `brokers/tests/sdk/conftest.py` — a brokers-tests conftest importing `tradex_runtime.startup` |
| `gateway/tests/conftest.py`, `services/duckdb-analytics/tests/conftest.py` | autouse `_no_live_yahoo_transport`; `lake`, `catalog`, `service` | their own dirs (the `lake`/`service` names in 3 `interface/` files are module-local fixtures, not these) | not affected by W5C |

Helper and data modules a moved test loses unless they move with it:

- `risk_support.py` (63 importers, 10 directories), `strategy/_ac22_recorder.py` (3), `tests/test_import_boundaries.py` imported by `contracts/test_extension_contracts.py:35-40` through `sys.path.insert(parents[3]/"tests")`.
- Data: `analytics/goldens` (6 analytics + 2 contracts + 2 interface readers), `interface/golden` (13 files; 10 interface tests and the capture script read it, same directory), `parity/goldens` (1 file, 1 reader), `fixtures/recorded` (5 readers in 2 directories).
- Path arithmetic: 37 files compute paths from `__file__`. 16 use `Path(__file__).resolve().parents[3]` as the repo root and move to a shallower directory (interface 8, datalake 3, strategy 2, analytics 1, replay 1, runtime 1) — each silently points one level above the repo after the move. `contracts/`, `parity/`, `sdk/`, `scripts/` keep depth 3 under the current mapping, which hides the same assumption.
- Same-basename check: no other target path already exists and no two sources share a target (all 2,130 manifest rows checked), apart from `test_registry.py` above.

## Pytest config

Must change with the move (integrator files unless noted):

- `pyproject.toml:9` — `"trading/tests"` in `testpaths`; remove. All target package dirs are already listed (`:7-31`); `tests/integration`, `tests/fixtures` fall under `"tests"` (`:6`).
- `pyproject.toml:4` — `--import-mode=importlib`: duplicate basenames across packages are safe, but helper imports by bare or dotted name are not (see `risk_support`, `_ac22_recorder`, `trading.tests.*`).
- `pyproject.toml:34-52` — `pythonpath`; `"brokers/tests"` (`:51`) is the only test dir on it. If `gateway/src`, `httputil/src` (`:49-50`) go in W4F they leave here and `testpaths` `:27,31`.
- `pyproject.toml:59-61` — `markers` declares only `live`; `no_test_strategy` is registered from `trading/tests/runtime/conftest.py` and travels with that file.
- `pyproject.toml:451-453`, `:482`, `:509-511` — comments describing `trading/` as "only tests/ and scripts/"; stale after W1B + W5C.
- `trading/pyproject.toml:49-56` — its own `[tool.pytest.ini_options]` (`:54` `testpaths = ["tests"]`, `:56` `pythonpath = ["src", "../domain/src", "../brokers/src"]`), `:44` mypy `files = ["src"]`; all point at nothing after the move. Manifest: untouched, no owner.
- `.github/workflows/parity.yml:76,79,82` — runs `trading/tests/parity`, `trading/tests/contracts`, `trading/tests/parity/test_recon_golden.py`, `trading/tests/execution/test_position_math.py` by path.
- `.github/workflows/quality-gate.yml:84-95` — coverage by package name, not path: unaffected by the move, but `--cov=tradex_gateway --cov=tradex_http` go with W4F.
- `tests/test_removed_surfaces.py:17,24` — names `trading/tests/research` and `trading/pyproject.toml`.
- `scripts/regenerate-goldens.sh:57,64,65` and the five generator scripts above (unowned).
- Docs: 547 mentions of `trading/tests` in 61 files under `docs/`, `CLAUDE.md`, `README.md` (W5D, same wave as W5C); plus source comments in `config/src/tradex_config/schema.py:355,365`, `strategy/src/tradex_strategy/core/{scanner.py:184,sizing.py:61,spec_validator.py:112}`, `runtime/src/tradex_runtime/replay_controller.py:24`, `interfaces/src/tradex_interfaces/safety_report_store.py:16` (W5B's trees in wave 5).

Writes outside `tmp_path` (grep only):

- Root `conftest.py:105-165` already pins `TRADEX_RUNTIME_DIR` and fails a session that changes `<repo>/runtime`; that guard is root-conftest-only, so it survives the move.
- `trading/tests/runtime/test_writer_lock_path.py:19,25,32` — constructs `SingleWriterLock(Path("runtime/live/test.writer.lock"))`, a cwd-relative path.
- `trading/tests/interface/test_lake_coverage_gate.py:40,143,160`, `test_lake_candles_parity.py:55`, `test_lake_intraday_parity.py:70`, `test_lake_momentum_parity.py:67` — point `TRADEX_DATALAKE_ROOT` at the real `<repo>/data` (read path; all four compute it from `parents[3]`).
- No test file was found that calls a write API without also using `tmp_path`/`tempfile`.

## Tests of deleted modules

33 test files import a module the plan deletes, and 1 more names one in a string (line numbers; `str` = string reference only): 11 for auth/gateway shell, 23 for the two runtime feed modules. `tradex_http`: 0 importers under `trading/`. Gateway service shell: 1.

| Deleted module (owner) | Files | Test files (`trading/tests/…`:line) |
|---|---|---|
| `gateway/src/tradex_gateway/models.py` (W4F) | 1 | interface/test_t13_bounds.py:204 |
| `interfaces/src/tradex_interfaces/auth/csrf.py` (W4F) | 2 | interface/test_csrf_non_ascii.py:2, interface/test_csrf_tokens.py:6 |
| `interfaces/src/tradex_interfaces/auth/deps.py` (W4F) | 5 | interface/test_api_key_header_constant.py:20, interface/test_lake_candles_parity.py:51, interface/test_lake_coverage_gate.py:284, interface/test_lake_intraday_parity.py:66, interface/test_lake_momentum_parity.py:63 |
| `interfaces/src/tradex_interfaces/auth/origin.py` (W4F) | 1 | interface/test_cors_csrf_origin_parity.py:26 |
| `interfaces/src/tradex_interfaces/auth/rate_limit.py` (W4F) | 2 | interface/test_rate_limit_money.py:20/330, interface/test_t13_bounds.py:266 |
| `interfaces/src/tradex_interfaces/auth/session_store.py` (W4F) | 2 | interface/test_session_store.py:6, interface/test_t13_bounds.py:235/245/255/278 |
| `runtime/src/tradex_runtime/feed_supervisor.py` (W3B) | 19 | execution/test_execution_engine.py:69/83, interface/test_error_contract.py:110/143, interface/test_ws_feed_status.py:15, runtime/test_boot_cold_start_wiring.py:71, runtime/test_feed_cold_boot.py:47, runtime/test_feed_instruments_boot.py:52, runtime/test_feed_monitor.py:11, runtime/test_feed_recovery.py:13, runtime/test_feed_recovery_delivery.py:29, runtime/test_feed_recovery_epoch_alignment.py:34, runtime/test_feed_recovery_gap_count.py:21, runtime/test_feed_recovery_path.py:41, runtime/test_feed_registry_boot_tape.py:9, runtime/test_feed_supervisor.py:7, runtime/test_market_feed.py:591/606/619/734, runtime/test_market_feed_reconnect_wire.py:20, runtime/test_order_stream_degraded_recovers.py:15, runtime/test_order_stream_watchdog.py:32, runtime/test_symbol_cadence.py:56 |
| `runtime/src/tradex_runtime/market_feed.py` (W3B) | 14 | interface/test_fastapi_app.py:815/1111, runtime/test_boot_cold_start_wiring.py:73, runtime/test_boot_rollback.py:str, runtime/test_feed_cold_boot.py:48, runtime/test_feed_instruments_boot.py:53, runtime/test_feed_monitor.py:12, runtime/test_feed_recovery_path.py:42, runtime/test_feed_registry_boot_tape.py:10, runtime/test_market_feed.py:15/674, runtime/test_market_feed_reconnect_wire.py:21, runtime/test_market_feed_thread_safety.py:21, runtime/test_order_stream_watchdog.py:506, runtime/test_symbol_cadence.py:57, runtime/test_tape_feed_attachment.py:39 |

Moved (not deleted) feed files the same suites import — import path changes to `tradex_market_data.feed.*`: `bar_aggregator.py` 24 files; `feed_monitor.py` 5 files; `feed_recovery.py` 11 files; `tape_recorder.py` 7 files.

- The 11 `interface/` files that import `tradex_interfaces.auth.*` (one of them also `tradex_gateway.models`) are W1E/W4A-owned; W4F (wave 4c) deletes the module and owns none of them. Six test auth itself (`test_api_key_header_constant`, `test_cors_csrf_origin_parity`, `test_csrf_non_ascii`, `test_csrf_tokens`, `test_rate_limit_money`, `test_session_store`) and die with it; four lake suites only override `require_auth` and need an edit; `test_t13_bounds.py` has 6 function-level import sites of deleted modules. By text search a wider set exercises auth behaviour without importing it: API key 19 files, CSRF 11, `/auth/` or `require_auth`/`require_session` 14.
- The 23 files importing `market_feed`/`feed_supervisor` are owned by W3A (19 `runtime/`), W1A (`execution/test_execution_engine.py`) and W1E (3 `interface/`); the deleting workstream is W3B.
- W5C's "test count before and after must match" cannot be measured against today's count: these deletions, the six script tests and W4F's removals change it first. Take the "before" count at `refactor-wave-4c`.

## Not checked

- Nothing was executed: no pytest collection, so fixture resolution, marker registration and the real test count per directory are inferred from source text.
- Imports are static. `importlib.import_module`, plugin discovery and names re-exported through more than one `__init__` hop resolve to the package `__init__.py`, which under-reports collisions (e.g. `from tradex_runtime import boot` is attributed to `startup.py` only when `__init__` imports it directly).
- "Home = highest layer" is a rule of thumb; a test that imports a higher package only to build a fixture is still counted as differing. No file was read to judge intent.
- Fixture use was matched by parameter name with a regex; a fixture requested through `usefixtures` or `request.getfixturevalue` is missed.
- Existing per-package suites (`*/tests`, `gateway/tests`, root `tests/`) were checked only for path collisions and for imports of `trading.tests.*`; the `gateway/tests` → `market_data/tests/feed` move (42 tracked files, including tests of the deleted service shell) was not analysed.
- Whether a test writes outside `tmp_path` at run time (through `AppConfig` defaults, `datalake_root()`, sqlite stores) was not traced beyond the grep above.
- Untracked and ignored trees under `trading/` (`.venv`, caches, `runtime/`) are outside the manifest and were ignored.
- The plan file was being edited while this ran; workstream line references are to its section headings, not line numbers.
