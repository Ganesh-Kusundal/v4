# Verify: data layer and gateway file mapping

Checked 2026-12-11 against the working tree (uncommitted edits included). Read-only; no tests run.
Abbreviations: `G/` = `gateway/src/tradex_gateway/`, `R/` = `runtime/src/tradex_runtime/`,
`MD/` = `market_data/src/tradex_market_data/`, `I/` = `interfaces/src/tradex_interfaces/`,
`VT/` = `vibe-trading/backend/`. "Manifest" = `file-manifest.csv` row as generated.

**Three blockers that change the plan, not just a target path**

1. **`market_data` may not import `tradex_brokers` or `tradex_runtime`** (`pyproject.toml:222-236`), and the
   Global Constraints forbid `ignore_imports`. Four files the manifest moves into `MD/feed/` import them:
   `G/brokers.py:12` and `:243`, `G/directory.py:13`, `G/live.py:21`, `R/tape_recorder.py:80`. Three of the
   five edges are one function, `instrument_from_id` (`brokers/src/tradex_brokers/common/instruments.py:152`,
   which itself imports only `tradex_domain`, `:21-26`). Moving it to `domain` in W2A removes them.
2. **`R/feed_supervisor.py` is marked delete but is the order gate.** `execution/src/tradex_execution/engine.py:706`
   refuses on `not self._feed_supervisor.ready`; `R/startup.py:1869` and `I/_helpers.py:59-77` read it; the two
   files the manifest *moves* import it (`R/feed_recovery.py:42`, `R/feed_monitor.py:49`). The gateway's
   `FeedSupervisor` (`G/feed_supervisor.py:30`) is a rebalance thread, not a duplicate. Review Focus 3 depends on
   the runtime one surviving.
3. **W3A and W3B are both wave 3a and both need `R/startup.py`** (manifest owner `W1A W3A`). It imports all six
   feed files (`R/startup.py:40-43`, `:165-176`, `:1164`, `:1371`, `:1579`). W3B cannot do T2 without it.

## Gateway and feed file fates

### `G/*.py` (27 files). Manifest moves 21 of them to `MD/feed/<same name>`: 5 are right, 2 need a rename, 14 are wrong.

| File | Manifest | Correct fate | Evidence |
|---|---|---|---|
| `__init__.py` | delete | delete | re-exports `create_app` (`:3`) |
| `__main__.py` | move | **delete** | only `from tradex_gateway.cli import main` (`:1`); `cli.py` is deleted |
| `app.py` | delete | delete **after** `_wire` (`:239`) and `_Metrics` (`:51`) are re-homed | `_wire` is the only place the data services are composed; W3B needs it in wave 3a, W4F owns it in 4c |
| `auth.py` | delete | delete | `check_api_key` `:18`, `TokenBucket` `:34`, `SlidingWindow` `:75`; importers are `app.py`, `routes/health.py`, `routes/stream.py` only |
| `brokers.py` | move feed/ | **split**: `BrokerHealth` `:53`, `BrokerRuntime` `:105` -> `MD/feed/broker_runtime.py`; `_session_config` `:221`, `_boot_session` `:231`, `build_runtimes` `:249` -> merge into `R/data_only.py` | boot half imports `tradex_runtime.data_only` (`:243`) and `tradex_config.env` (`:224`): composition, forbidden in `market_data` |
| `budget.py` | move feed/ | `MD/budget.py` | `Budget` `:41`; importers are `history.py`, `market.py`, `yahoo.py`; nothing in the feed uses it |
| `cache.py` | move feed/ | `MD/cache.py` | `TTLCache` `:12`, `SingleFlight` `:45`; importers: fundamentals, market, yahoo, history, portfolio |
| `cli.py` | delete | delete | `main` `:14`; still launched by `scripts/dev_stack.sh:64` and imported by `observability/tests/test_deploy_artifacts.py:1851` |
| `config.py` | move feed/ | **split**: shell fields deleted, the rest -> `MD/config.py` | `GatewayConfig` `:77` mixes `host, port, api_key, allow_anon, rest_rate_per_second, rest_burst, rest_per_minute, max_ws_connections` (delete) with feed and router timings (keep); `FundamentalsConfig` `:255` keep; `load_local_env` `:302` delete (wraps `tradex_config.env`, `:304`) |
| `connection_manager.py` | move feed/ | as manifest | `ConnectionManager` `:60`; only importer `live.py` |
| `connector_workers.py` | move feed/ | as manifest | `ConnectorWorkers` `:23`; only importer `live.py` |
| `directory.py` | move feed/ | `MD/directory.py` | `InstrumentDirectory` `:91`, `parse_canonical` `:40`; 9 importers, 8 not feed; imports `tradex_brokers` at `:13` (blocker 1) |
| `errors.py` | move feed/ | **split**: `Unauthorized` `:37`, `Forbidden` `:42`, `ConsumerRateLimited` `:67` deleted; rest -> `MD/errors.py`; HTTP status mapping -> `I/` | 16 importers across every service; the envelope is HTTP shell (`:8`) |
| `expired.py` | move feed/ | `MD/expired.py` | `ExpiredService` `:69`; expired F&O contracts and candles, a history concern |
| `feed_supervisor.py` | move feed/ | `MD/feed/rebalance_actor.py`, class renamed | `FeedSupervisor` `:30` collides with `R/feed_supervisor.py:40`; plan §0 requires distinct names |
| `freshness.py` | move feed/ | as manifest | `FreshnessTracker` `:26`; only importer `live.py` |
| `fundamentals.py` | move feed/ | `MD/fundamentals/service.py` | `FundamentalsService` `:59`; imports `MD/fundamentals/{providers,store}` (`:29-30`); that package already exists |
| `history.py` | move feed/ | `MD/history.py` | `HistoryService` `:82`; plan W3B T1 names `market_data/history.py`; manifest contradicts the plan |
| `live.py` | move feed/ | `MD/feed/hub.py` | `LiveHub` `:347`, `FeedState` `:321`; imports `tradex_runtime.bar_aggregator` (`:21`), legal only once the aggregator has moved |
| `market.py` | move feed/ | `MD/quotes.py`; wire serializers -> `I/` | `QuoteService` `:151`, `DepthService` `:383`, `ChainService` `:444`; `quote_payload` `:53`, `depth_payload` `:85`, `serialize_chain` `:123` overlap `I/routes/_market_helpers.py:48` |
| `models.py` | delete | delete | pydantic request models; importers are `routes/quotes.py`, `routes/stream.py`, `routes/history.py` only |
| `news.py` | move feed/ | `MD/news.py` | `NewsService` `:25` |
| `portfolio.py` | move feed/ | **not data layer.** Proposed `R/broker_portfolio.py`, or delete if W4B's desk reads the journal book. Owner decision | `PortfolioService` `:249` reads holdings, positions and funds per broker (`_account` `:144`); the core already serves `/positions`, `/holdings` (`I/routes/portfolio.py:21`, `:60`) and `/account` (`I/routes/account.py:16`) |
| `router.py` | move feed/ | as manifest (plan T1) | `MarketDataRouter` `:69`; note 6 of its 7 importers are not feed code |
| `snapshots.py` | move feed/ | as manifest | `QuoteSnapshots` `:11`; written by the feed, read by `market.py` |
| `yahoo.py` | move feed/ | `MD/yahoo.py`, one file | `YahooBroker` `:391`, `YahooRuntime` `:623`; imports only `tradex_domain` and gateway-internal modules (`:38-46`), so it needs no contract change. A second Yahoo client exists at `MD/fundamentals/providers/yahoo.py:52` |

### `G/routes/*.py` (14 files): all delete with W4F, as manifest. Logic that must be re-homed first:

| File | Keep what | Evidence |
|---|---|---|
| `deps.py` | separate history executor so feed storms cannot starve history; tz-aware timestamp rule | `_run_history` `:32`, `_query_moment` `:39` |
| `stream.py` | per-client writer queue and close polling | `:83-265`; the core socket (`I/fastapi_app.py:467`) is the survivor |
| `health.py` | per-broker, per-capability health | `:17`, `:56` |
| `fundamentals.py` | batch body validation | `_BatchBody`, `:61` |
| others (`chains, depth, expired, history, instruments, metrics, news, portfolio, quotes, __init__`) | nothing beyond the route table below | thin wrappers over `request.app.state` services |

### Six runtime feed files

| File | Manifest | Correct fate | Evidence |
|---|---|---|---|
| `market_feed.py` | delete | merge into `MD/feed/service.py`, then delete | `MarketFeed` `:98`, `FeedRegistry` `:736`, `normalize_depth` `:88`; non-test importers `R/startup.py:43`, `:171` and `I/fastapi_app.py:362`, `:376`; 14 test files |
| `feed_monitor.py` | move feed/ | **split**: `FeedStaleMonitor` `:70` and `SymbolCadenceMonitor` `:777` -> `MD/feed/monitor.py`; `OrderStreamWatchdog` `:375` stays in `R/` | the watchdog monitors the *order* stream (`R/startup.py:1371`), not market data |
| `feed_recovery.py` | move feed/ | `MD/feed/recovery.py` | `FeedRecoveryCoordinator` `:167`; `ParquetHistoryProvider` `:655` is a fourth history path and is replaced by `HistoryService` |
| `feed_supervisor.py` | **delete** | **move** -> `MD/feed/readiness.py` | blocker 2. `FeedState` `:23`, `FeedSupervisor` `:40`; about 25 test files import it |
| `bar_aggregator.py` | move feed/ | `MD/aggregator.py`; `BarFrame` `:127` -> `domain` | used without any feed by `R/replay_controller.py:602` and `I/routes/stream.py:115`, `:904`, `:1102`. **The journal allowlist names the module path as a string**: `execution/src/tradex_execution/sqlite_event_store.py:422-424`. Moving it without an alias makes stored `BarRevised` events unreadable |
| `tape_recorder.py` | move feed/ | `MD/feed/tape.py` | `TapeRecorder` `:226`; imports `tradex_brokers` at `:80` (blocker 1) |

## Gateway routes

20 routes in 12 route modules. Every caller is the Node backend, which W4F deletes; nothing in `interfaces/` or
any Python package calls them (grep for `/v1/` and `GATEWAY_URL` over `interfaces runtime market_data
application services brokers config`: no hits). Core routes come from `I/routes/market_data.py`, a router with
no prefix.

| Method, path | Gateway `file:line` handler | Caller today | Fate |
|---|---|---|---|
| GET `/v1/health` | `routes/health.py:17` `health` | `VT/services/gateway.ts:403`, `VT/routes/portfolioRoutes.ts:256` | merge into core `/health` (`I/routes/health.py:16`); core lacks per-broker capability health |
| GET `/v1/brokers` | `routes/health.py:56` `brokers` | `gateway.ts:437` | add to core (feed and broker health view) |
| GET `/v1/quote/{id}` | `routes/quotes.py:14` `quote` | `gateway.ts:450` | served: `GET /quotes/{exchange}:{symbol}` (`I/routes/market_data.py:27`) |
| POST `/v1/quotes` | `routes/quotes.py:26` `quotes` | `gateway.ts:469` | add to core (no batch quote route) |
| GET `/v1/history/{id}` | `routes/history.py:16` `history` | `gateway.ts:534` | served twice: `I/routes/market_data.py:115`, `I/routes/chart.py:478`; see Merges |
| POST `/v1/history/batch` | `routes/history.py:41` `history_batch` | `gateway.ts:559` | add to core only if the Python desk (W4B) needs it over HTTP; otherwise in-process call, delete |
| GET `/v1/depth/{id}` | `routes/depth.py:14` `depth` | `gateway.ts:776` | add to core (depth is socket-only today, `I/routes/stream.py:471`) |
| GET `/v1/option-chain/{u}` | `routes/chains.py:12` `option_chain` | `gateway.ts:758` | served: `I/routes/market_data.py:165` |
| GET `/v1/futures/{u}` | `routes/chains.py:29` `futures` | `gateway.ts:834` | served: `/future-chain/{underlying}` (`I/routes/market_data.py:216`) |
| GET `/v1/instruments/search` | `routes/instruments.py:14` `search` | `gateway.ts:801` | served: `/search` (`I/routes/market_data.py:89`) |
| GET `/v1/instruments/resolve` | `routes/instruments.py:29` `resolve` | `gateway.ts:822` | add to core |
| GET `/v1/news` | `routes/news.py:12` `news` | `gateway.ts:633` | add to core |
| GET `/v1/fundamentals/{id}` | `routes/fundamentals.py:42` `fundamentals` | `gateway.ts:693` | add to core |
| POST `/v1/fundamentals/batch` | `routes/fundamentals.py:61` `fundamentals_batch` | `gateway.ts:712` | add to core |
| GET `/v1/portfolio` | `routes/portfolio.py:12` `portfolio` | `gateway.ts:681` | partly served: `/positions`, `/holdings` (`I/routes/portfolio.py:21`, `:60`), `/account`; the multi-broker shape is not. Decision with `portfolio.py` above |
| GET `/v1/expired/options/{u}` | `routes/expired.py:24` `expired_options` | `gateway.ts:848` | add to core |
| GET `/v1/expired/futures/{u}` | `routes/expired.py:36` `expired_futures` | `gateway.ts:862` | add to core |
| GET `/v1/expired/candles` | `routes/expired.py:48` `expired_candles` | `gateway.ts:882` | add to core |
| WS `/v1/stream` | `routes/stream.py:83` `stream` | `VT/services/wsTickRelay.ts:34` | served: `/ws/stream` (`I/fastapi_app.py:467`); gateway modes `quote, depth, option_greeks, bars` (`G/models.py:38`) must all exist there |
| GET `/metrics` | `routes/metrics.py:11` `metrics` | none found in `vibe-trading/` | served: `I/fastapi_app.py:537`; fold `_Metrics` (`G/app.py:51`) counters in, then delete |

Totals: 7 already served, 10 to add, 2 merge or decide (`/v1/health`, `/v1/portfolio`), 1 delete-or-add (`/v1/history/batch`).
The ten additions land in `I/routes/` (owners W1E, W4A), not in W3B's files.

## Merges

**Two feed stacks.** Sources: `R/market_feed.py:98` `MarketFeed` and `:736` `FeedRegistry`,
`R/feed_supervisor.py:40`, `R/feed_monitor.py:70`; against `G/live.py:347` `LiveHub`,
`G/feed_supervisor.py:30`, `G/connection_manager.py:60`, `G/router.py:69`, `G/freshness.py:26`.
Survivor: `LiveHub` as `FeedService` (design names it). What the runtime stack has that the hub lacks
(`grep -c "tape|integrity|recover|epoch|publish(" G/live.py` = 0):
- publishing onto the reactive bus (`R/market_feed.py:518`, `:532`, `:566`, `:732`). The hub fans out to socket clients only (`add_client` `:403`);
- tape recording (`R/market_feed.py:66`) and the integrity tracker (`:64`, `R/feed_integrity.py`);
- reconnect recovery with history backfill and epochs (`set_recovery` `:278`, `request_recovery` `:298`);
- the readiness flag the engine gates on (blocker 2).

What the hub has that the runtime lacks: multi-broker failover and dwell, socket budget with generations,
per-instrument freshness, option-greeks sync (`G/live.py:162`), refcounted clients.
**Open decision:** the gateway boots one data-only session per configured broker (`G/brokers.py:249-278`),
while the core boots one trading session. Merged naively, the core's broker gets two sessions, two token
mints and two sockets. `build_runtimes` must take the core's adapter for that broker.

**`FeedState` twice.** `R/feed_supervisor.py:23` (`StrEnum`: new, connecting, resynchronizing, ready, degraded,
halted) and `G/live.py:321` (`Enum`: init, connecting, ready, degraded, switching, no_feed, halted). Survivor:
one enum in `MD/feed/`, or `domain` if `execution` must type against it. The runtime one lacks `switching` and
`no_feed`; the gateway one lacks `resynchronizing`. Direct state write to remove for T6: `G/live.py:1131`
(`self._feed_state = FeedState.INIT`, bypassing `_set_feed_state`).

**Three history paths (four in code).**

| Path | Source | Has |
|---|---|---|
| Gateway | `G/history.py:102` `HistoryService.history` | `source` auto/datalake/broker, broker pin, start clip, TTL cache and single-flight (`:100-101`), tail fill (`_fill_tail` `:291`), chunking (`_fetch_chunks` `:410`), batch (`:168`), budget |
| Core REST | `I/routes/market_data.py:115` -> `_load_history_bars` -> `session.broker.history` (`:151`) | broker only, no lake, no cache |
| Chart | `I/routes/chart.py:478` -> `_bars_from_datalake` `:1287`, `_bars_from_broker` `:1303` | lake first, own cache, `last_closed`, times as UTC seconds of IST wall clock |
| Recovery | `R/feed_recovery.py:655` `ParquetHistoryProvider` | lake read for post-reconnect backfill |

Survivor: `HistoryService`, which already sits on `MD/window_loader.py:217` `MarketWindowLoader`. It lacks the
chart's `last_closed` and IST-wall-clock encoding (a presentation mapping; keep it in the route) and returns
dicts (`_bar_dict` `:525`), not the `HistoricalSeries` the plan's signature promises.

**Bar aggregation.** One streaming class, `R/bar_aggregator.py:351` `BarAggregator`, built at four sites:
`R/bar_aggregator.py:1158` (session, bus), `G/live.py:566` (hub), `I/routes/stream.py:906` and `:1104` (per
socket). Only the session site wires the fill ledger (`BookedFillLedger` `:244`, `mark_filled` `:620`); the hub
and socket sites pass no ledger, so T5 "real fills freeze their bar" holds on one of four. Survivor: one
instance per (instrument, timeframe) owned by `FeedService`. Batch aggregators that stay but must agree with it:
`domain/src/tradex_domain/market.py:235`, `domain/src/tradex_domain/ohlcv.py:11`, `MD/market_provider.py:113`,
`services/duckdb-analytics/src/duck_analytics/resample.py:101`.

**Rate limiters.** `domain/src/tradex_domain/rate_limiting.py:55` `TokenBucketRateLimiter` and `:242`
`MultiBucketRateLimiter` (upstream broker limits) survive. `G/auth.py:34` `TokenBucket`, `G/auth.py:75`
`SlidingWindow` and `I/auth/rate_limit.py:46` `InMemoryRateLimiter` are consumer admission: deleted with auth,
nothing to carry over. `strategy/.../scanner_limits.py:35` is out of scope.

**Datalake root resolvers.** Survivor `MD/paths.py:32` `datalake_root()`, but today it returns a constant read at
import (`_ENV_OVERRIDE` `:24`, `DATALAKE_ROOT` `:29`), which is what W1B T2 must change. Others to remove:
`I/routes/lake_query.py:120` and `:174` (own env read plus `parents[4]`), `services/duckdb-analytics/src/duck_analytics/config.py:32`
(cwd-relative `Path("data/ohlcv")`), `scripts/backfill_gap.py:26` and `scripts/sync_icicilife.py:26`
(`ParquetStorage('data')`), `scripts/backup.sh:46` (shell). Importers of the import-time constant that go stale
after T2: `I/routes/chart.py:425`, `I/routes/stream.py:197`, `:1200`, `I/routes/stream_indicators.py:146`,
`R/feed_recovery.py:679`. `FUND_STORE_DIR` (`G/config.py:288`) is a second root for the fundamentals store.

**Parquet write sites (non-test).**

| Site | Lock today | Fate |
|---|---|---|
| `MD/parquet_storage.py:771`, `:1078` | in-process partition locks only (`:337`, `:376`) | survivor; `lake_lock` goes here (T1) |
| `MD/fundamentals/store.py:395` | not checked | survivor (allowed by T5) |
| `MD/universe_sync.py:34` `df.to_parquet`, plus `shutil.move` of a partition at `:240` | `sync_lock` at `:214` on one path | **violates the T5 guard as written**; route through `ParquetStorage` |
| `trading/scripts/clean_datalake.py:44` | none | `LakeWriter.clean_phantom` |
| `trading/scripts/rename_symbol.py:70`, `rmtree` `:71` | none | `LakeWriter.rename_symbol` |
| `services/duckdb-analytics/src/duck_analytics/testing.py:66` | none | test helper inside `src/`; the guard must exempt or move it (owner W4D) |

The only cross-process lock is `MD/sync_service.py:121` `sync_lock` (non-blocking `flock`, POSIX only); it is the
base for `lake_lock`.

## Lake scripts

Manifest: all 15 `trading/scripts/*` and 5 root scripts are `W1B delete`.

| Script | Writes parquet | Fate |
|---|---|---|
| `trading/scripts/backfill_parquet.py` | yes, `store.upsert` `:339` | `LakeWriter` backfill op |
| `trading/scripts/clean_datalake.py` | yes, direct `pq.write_table` `:44` | `LakeWriter.clean_phantom` |
| `trading/scripts/reconcile_bars.py` | yes, `store.upsert` `:243` | `LakeWriter.reconcile` |
| `trading/scripts/rename_symbol.py` | yes, `to_parquet` `:70` | `LakeWriter.rename_symbol` |
| `trading/scripts/sync_universe.py` | yes, via `UniverseSyncManager` `:95`, `:109` | **needs a `LakeWriter` op; missing from W1B "Produces"** |
| `trading/scripts/sync_fundamentals.py` | yes (fundamentals store), `.sync` `:79` | **needs a `cli_lake` op; missing from W1B "Produces"** |
| `trading/scripts/seed_e2e_datalake.py` | yes, `store.upsert` `:177`, into `--root` (fixture) | keep as a test fixture helper, not a lake op; loaded by path in `runtime/tests/test_domain_constant_adoption.py:89` |
| `trading/scripts/datalake_stats.py` | no | read-only `cli_lake stats`; loaded by path in `runtime/tests/test_domain_constant_adoption.py:62` |
| `trading/scripts/audit_symbol_resolution.py` | no (broker fetch at `:269`) | read-only `cli_lake audit` |
| `trading/scripts/e2e_smoke.py` | no | delete; HTTP smoke of a running server, no importers. Not a lake script |
| `trading/scripts/live_feed_smoke.py` | no | delete; broker socket smoke (`:204`). Not a lake script |
| `trading/scripts/quick_start_live.py` | no | delete; boots a live session (`:103`). Named in comments only (`R/startup.py:1732`) |
| `trading/scripts/test_broker_data_endpoints.py`, `test_depth_levels.py`, `test_options_and_feeds.py` | no | delete; manual broker probes, no importers |
| `scripts/backfill_gap.py` | yes, `SyncService.sync` `:52` into cwd-relative `'data'` `:26` | delete (one-off, hardcoded dates) |
| `scripts/sync_icicilife.py` | yes, `:51`, cwd-relative `:26` | delete (one-off) |
| `scripts/check_icici_isin.py`, `check_icicipruli_master.py`, `investigate_icicipruli.py` | no | delete (one-off probes) |

**Scripts marked untouched.** None writes to the lake (grep for upsert, `to_parquet`, `write_table`, rsync into
the lake: none). `scripts/backup.sh:77` reads the lake outward. But three untouched scripts break when the
gateway goes and need an owner:
- `scripts/dev_stack.sh:54-65`, `:127`, `:143` starts `python -m tradex_gateway serve` and exports `GATEWAY_URL` (`:95`);
- `scripts/predeploy_gate.sh:39` lists `tradex_gateway`;
- `scripts/coverage_floors.py:151-155` requires a `tradex_gateway` coverage row.

`scripts/mypy_ratchet.py:36` names `gateway/src/tradex_gateway` and is owned by W5B (wave 5), after the delete in 4c.

## Exceptions

`market_data/` (40 rows, all `W1B W3B modify`): owners are right. `MD/py.typed` is a marker file (effectively
untouched). No row is wrong; the new files (`history.py`, `feed/`, `quotes.py`, ...) have no rows yet, expected.

Tests:

| Row | Problem | Evidence |
|---|---|---|
| `gateway/tests/*` (44 rows, all `W3B W4F move` -> `market_data/tests/feed/`) | about 12 test the HTTP shell and must be deleted or rewritten against core routes, not moved | import `tradex_gateway.app`/`auth`/`routes`: `test_api.py`, `test_auth.py`, `test_chain_greeks_failover.py`, `test_fundamentals_route.py`, `test_readiness.py`, `test_real_server.py`, `test_stream_connection_cap.py`, `test_stream_greeks_bars.py`, `test_stream_timeout.py`, `test_stream_writer_inc3.py`, `load_harness.py`, and partly `test_portfolio.py`, `test_yahoo.py`, `test_history.py`, `test_config.py` |
| same | only the feed tests belong under `tests/feed/`; history, market, news, fundamentals, directory, cache, router, snapshots, yahoo tests follow their module | targets in the fate table |
| `gateway/tests/gateway_support.py`, `conftest.py` | shared fakes (`FakeBroker` `:149`, `FakeWindowLoader` `:278`) used by nearly every test; must move first and keep `GatewayConfig` (`:14`) working | imports `tradex_gateway.config` |
| `trading/tests/datalake/test_universe.py` | target `market_data/tests/`; it tests `tradex_domain.universe` only | imports `tradex_domain.instruments`, `tradex_domain.universe`; belongs in domain tests (W2A) |
| `trading/tests/datalake/test_served_scanner_causal.py` | imports `tradex_strategy.core`; `market_data` may not depend on `strategy` | W1B T7 (scanner causal door) is partly strategy/interfaces work |
| `trading/tests/datalake/test_session_grid_calibration.py` | imports `tradex_runtime.bar_aggregator` and loads `datalake_stats.py` by path | breaks on both the aggregator move and the script delete |
| `trading/tests/datalake/test_parallel_fetcher.py`, `trading/tests/scripts/test_audit_symbol_resolution.py` | import `tradex_brokers`; `market_data/pyproject.toml:15` states no market_data test imports brokers | target `market_data/tests/` contradicts that |
| `trading/tests/scripts/*` (4 tests), `trading/tests/datalake/test_rename_symbol_traversal.py`, `test_lake_writer_scripts.py`, `test_ingestion_contract.py`, `test_parquet_storage.py` | load the scripts by file path; they must be rewritten against `LakeWriter` in the same commit as the delete | e.g. `"rename_symbol.py"`, `scripts/reconcile_bars.py` strings |
| `market_data/tests/test_fundamentals_sync.py` | loads `trading/scripts/sync_fundamentals.py` by path | `:160-165` |

Layer: every `G/` move row has `target_layer = data`; for `portfolio.py` and the boot half of `brokers.py` the
correct layer is application.

## Cross-ownership needs

Files W1B or W3B must change (or have changed for them) but do not own:

| File | Owner (wave) | Needed by | Why |
|---|---|---|---|
| `R/startup.py` | W1A, W3A (3a) | W3B (3a) | blocker 3: imports all six feed files |
| `R/feed_integrity.py` | W3A, W5B | W3B | `MarketFeed` depends on it (`R/market_feed.py:64`); it moves with the feed or the feed imports upward |
| `R/data_only.py` | W3A, W5B | W3B | gateway session boot (`G/brokers.py:243`) |
| `R/replay_controller.py` | W3A | W3B | `:602` imports `bar_aggregator` |
| `R/reconciliation_monitor.py` | W3C | W3B | references `feed_monitor` (`:11`, docstring only) |
| `execution/src/tradex_execution/sqlite_event_store.py` | W1A (1), W5B | W3B | `:422-424` allowlist string; `execution/tests/test_event_allowlist_closure.py:53` |
| `execution/src/tradex_execution/engine.py` | W1A | W3B | `:233`, `:706` `FeedReady` protocol if the readiness type is renamed |
| `brokers/src/tradex_brokers/common/instruments.py` + a `domain` home | W1D (1) / W2A (2a) | W3B | blocker 1: `instrument_from_id` |
| `I/fastapi_app.py` | INT, W3D (3b) | W3B | `:362`, `:376` import `market_feed` |
| `I/_helpers.py` | W1E, W4A | W3B | `:59-77` read the supervisor |
| `I/routes/stream.py` | W3D (3b) | W3B | `:115`, `:904`, `:1102` import `bar_aggregator`; `:197`, `:1200` import `DATALAKE_ROOT` |
| `I/routes/chart.py`, `market_data.py`, `stream_indicators.py`, `lake_query.py` | W1E (1), W4A | W1B (T2), W3B | root resolver copies and the two history routes to delete |
| `I/routes/` new routes | W1E, W4A | W3B | ten routes to add (table above) |
| `G/app.py` | W4F (4c) | W3B (3a) | `_wire` must be extracted before the shell is deleted |
| `services/duckdb-analytics/src/duck_analytics/config.py`, `testing.py` | W4D | W1B | root resolver `:32`; parquet write `:66` |
| `runtime/tests/test_domain_constant_adoption.py` | W3A | W1B | loads two scripts by path (`:62`, `:89`) |
| `trading/tests/runtime/test_bar_aggregator_late_ticks.py` | W3A, W5C | W1B, W3B | asserts `reconcile_bars.py` exists (`:749-750`); imports `bar_aggregator` |
| `trading/tests/runtime/*` (about 30 files), `trading/tests/interface/test_ws_*.py`, `test_fastapi_app.py`, `test_error_contract.py`, `trading/tests/contracts/test_session_anchored_buckets.py`, `trading/tests/parity/test_*tape*.py`, `runtime/tests/test_feed_*.py`, `test_zero_parity_source_agnostic.py` | W3A, W1E, W1D | W3B | import the six feed modules by path |
| `pyproject.toml`, `tests/test_import_boundaries.py` (`:58`, `:93`, `:162`), `tests/test_coverage_floors.py` (`:46-77`), `tests/test_guardrails.py` (`:508`) | INT | W3B, W4F | contracts and guards name `tradex_gateway` and the `market_data` allowed edges |
| `observability/tests/test_deploy_artifacts.py` | W5A (5) | W4F (4c) | `:1816`, `:1851` import `tradex_gateway.cli` |
| `scripts/dev_stack.sh`, `predeploy_gate.sh`, `coverage_floors.py`, `mypy_ratchet.py` | none / W5B | W4F | see Lake scripts |

## Not checked

- Import-linter was not run; contract conclusions are read from `pyproject.toml`, not executed.
- Route parity is by path and purpose only. Request and response shapes, error codes, and the socket protocol
  (gateway ops against the core `/ws/stream` ops) were not compared field by field.
- Callers were found by grep for `/v1/` literals in `vibe-trading/` (non-test). Ten backend modules import
  `VT/services/gateway.ts`; which UI screen reaches each route was not traced. `vibe-trading/frontend/lib/liveIndices.ts`
  also matched and was not read.
- `G/live.py` (1,307 lines), `R/market_feed.py` (895) and `R/feed_monitor.py` (1,090) were read by symbol and
  grep, not line by line; the "survivor lacks" lists may be incomplete.
- Whether `MD/fundamentals/store.py:395` writes under a lock; the internals of `MD/universe_sync.py` beyond `:34`
  and `:214-240`.
- The 44 gateway tests were classified by their imports, not by reading each test.
- `scripts/*.mjs`, `regenerate-goldens.sh`, `bootstrap_vibe_trading.sh`, `generate_fixtures.py`: grep only.
- `.env*` files were not read. Docs and comments were not used as evidence.
- Whether stored journals actually contain `BarRevised` rows (which decides if the allowlist move needs a
  migration or only an alias).
