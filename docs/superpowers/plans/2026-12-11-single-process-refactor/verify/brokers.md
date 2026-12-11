# Verify: brokers (W1D, then W5B / W5C)

Scope: 154 manifest rows — `brokers/` 123, `trading/tests/contracts/` 23, `trading/tests/sdk/` 8.
State checked: the working tree (uncommitted stream fold included), 2026-12-11. Read-only; no tests run.
Rows not listed below were checked at import / top-level-def level and the manifest is right for them.

## Exceptions

### A. Tests filed under brokers by directory name, not by what they import

`manifest.py` `TEST_HOME` sends `contracts` and `sdk` to `brokers/tests/`. Only 3 of the 31 files test brokers.
`brokers/pyproject.toml:48-55` gives the package a self-contained pytest config (`pythonpath = ["src", "../domain/src", "tests"]`);
`brokers/pyproject.toml:10-17` depends on domain + config only. Every row below imports a package brokers may not see.

| path (`trading/tests/…`) | manifest says | should be | evidence (imports) |
|---|---|---|---|
| `contracts/test_adapter_protocol.py`, `test_order_write_contract.py`, `test_principal_fixes.py` | W1D → `brokers/tests/contracts/` | correct owner; target dir should be `brokers/tests/contract/` (plan §5 W1D names `contract/`, manifest writes `contracts/`) | `tradex_brokers.*` + `tradex_domain` only |
| `contracts/test_cache_interface_unification.py` | W1D, brokers | W1A, `execution/tests/` | `tradex_execution.trading_cache` + `tradex_brokers.paper.adapter` |
| `contracts/test_domain_contract.py`, `test_historical_series.py`, `test_instruments_options.py`, `test_side_enum_identity.py`, `test_value_objects_serialization.py` | W1D, brokers | W2A, `domain/tests/` (or `tests/domain/`) | `tradex_domain` only; no broker import |
| `contracts/test_indicator_parity_gate.py`, `test_pending_edges.py` | W1D, brokers | W2B, `analytics/tests/` | `tradex_analytics.indicators`, `.runtime`, `.reports`; `test_indicator_parity_gate.py:49` reads `parents[1]/analytics/goldens` |
| `contracts/test_strategy_parity_gate.py` | W1D, brokers | W3A, `replay/tests/parity/` | `tradex_replay.backtest`, `tradex_strategy.core.*`; `:63` reads `parents[1]/analytics/goldens` |
| `contracts/test_strategy_correlation_scope.py`, `test_research_contracts.py` | W1D, brokers | W2C, `strategy/tests/` | `tradex_strategy.core.engine`, `.sizing`; `tradex_strategy.artifacts` |
| `contracts/test_ac22_single_path_to_venue.py`, `test_cqrs_signal_to_order.py`, `test_execution_boundary_contracts.py` | W1D, brokers | INT, `tests/` (cross-package guards) or W1A | `tradex_execution.engine`, `.fill_sources`, `tradex_strategy.*`, `tradex_replay.backtest`; `:308` / `:38` use `parents[3]` as repo root |
| `contracts/test_replay_isolation_contract.py`, `test_session_smoke.py` | W1D, brokers | W3A, `runtime/tests/` | `tradex_runtime.startup`, `.session_impl`, `tradex_config.schema` |
| `contracts/test_session_anchored_buckets.py` | W1D, brokers | W3B, `market_data/tests/feed/` | `tradex_runtime.bar_aggregator` (W3B moves it), `tradex_market_data.parquet_storage` |
| `contracts/test_extension_contracts.py` | W1D, brokers | INT, `tests/` | `:40` `from test_import_boundaries import …` (a root `tests/` module); `:35` `parents[3]` |
| `contracts/test_recorded_provenance.py` | W1D, brokers | INT (or W0), `tests/` beside `tests/fixtures/recorded/` | no `tradex_*` import; `:36` `parents[3]`; checks `trading/tests/fixtures/recorded/manifest.json`, which the manifest gives to INT |
| `sdk/conftest.py`, `test_session_edges.py`, `test_session_factories.py`, `test_session_lifecycle.py`, `test_session_provider_data.py`, `sdk/__init__.py` | W1D, brokers | W3A, `runtime/tests/sdk/` | `tradex_runtime.startup`, `.session_impl`, `.streaming`; conftest `:30-33` patches `tradex_runtime.startup` |
| `sdk/test_session_readiness.py` | W1D, brokers | W3A then W3B, `runtime/tests/sdk/` | `tradex_runtime.feed_recovery`, `.bar_aggregator`, `.live` |
| `sdk/test_live_fill_bridge_index.py` | W1D, brokers | W3A, `runtime/tests/` | `tradex_runtime.live_fill_bridge`, `tradex_execution.engine` |

Consequences for the plan text: `.github/workflows/parity.yml:76` runs `trading/tests/contracts` as one target (INT must repoint it);
the design's "Broker contract … `trading/tests/contracts`" row describes 3 files, not the directory.
Seven files hard-code path depth (`parents[3]` / `parents[1]`) and break on any move that changes depth.

### B. Rows whose action is wrong

| path | manifest says | should be | evidence |
|---|---|---|---|
| `brokers/tests/common/test_streaming.py` | modify | drop row (already deleted in the tree) | ` D` in `git status`; file absent |
| `brokers/src/tradex_brokers/common/mixins/orders.py`, `mixins/marketdata.py` | modify | delete (text to docs, W5D) | docstring-only, no code; 0 importers: `git grep -nE "mixins\.(orders|marketdata)|mixins import .*(orders|marketdata)" -- '*.py'` → only their own docstrings and `mixins/__init__.py:11` (prose) |
| `brokers/src/tradex_brokers/dhan/instruments.py`, `upstox/instruments.py` | modify | delete (re-export shims) | 0 non-test importers: `git grep -n "tradex_brokers\.\(dhan\|upstox\)\.instruments" -- '*.py'` → `brokers/tests/test_dhan_exchange_segments.py:27`, `test_master_parsers.py:17,23`, `test_v3_port.py:162-245` only |
| `brokers/src/tradex_brokers/dhan/master.py`, `upstox/master.py` | modify | delete after callers repoint to `common/instrument_loader.py` | pure re-exports; callers `runtime/src/tradex_runtime/live.py:37-38` (W3A), `trading/scripts/audit_symbol_resolution.py:53,55` (W1B) |
| `brokers/src/tradex_brokers/dhan/auth_flow.py`, `upstox/auth_flow.py` | modify | delete (5-line re-exports) | only importer `common/auth.py:160,163,166` — a `common → provider` edge that `mixins/__init__.py:13-14` says must not exist. Not opened further (auth) |
| `brokers/src/tradex_brokers/common/retry_config.py` | modify | modify: delete `WSRetryConfig` (`:15`) and `WS_RETRY_CONFIG` (`:64`) | `git grep -nE "WSRetryConfig|WS_RETRY_CONFIG" -- '*.py'` → definitions plus one docstring (`brokers/tests/common/test_infra_core.py:5`). Plan L0.6 already names it |
| `brokers/src/tradex_brokers/proto/MarketDataFeed_pb2.py` | modify, W1D W5B | untouched | checked-in protoc output (`pyproject.toml:137-141`); W5B's handler ratchet must skip it |
| `brokers/src/tradex_brokers/py.typed`, `brokers/tests/{dhan,paper,upstox,support,common}/__init__.py`, `proto/__init__.py` | modify | untouched (the three empty test packages `dhan/ paper/ upstox/` hold nothing — delete) | 0-byte files; `ls brokers/tests/dhan` → `__init__.py` only |
| `brokers/tests/common/test_runtime_root.py` | W1D, layer test (brokers) | W2A / W2D, `domain/tests/` | imports `tradex_domain.paths` only (`:13`); no `tradex_brokers` import; tests the R19 anchor W2D T3 owns |
| all 55 `brokers/tests/**` rows | owners `W1D W5B` | `W1D` (W5B's scope is package `src/` trees and ratchet scripts, plan §5 W5A–W5D) | rule `("brokers/", "W1D W5B", "modify")` in `manifest.py` does not split `src/` from `tests/` |

## Merges

"Done" = already in the uncommitted working tree.

| symbol | sources | survivor |
|---|---|---|
| `ReconnectingStreamBackend` | class already removed (`common/streaming.py:3-6` is the tombstone); test file deleted. **Left over:** `common/__init__.py:110` still lists it in `__all__` with no import — a star-import `AttributeError` | Done except that one line. T4's first half is a one-line delete |
| `NullStreamBackend` | `common/streaming.py:13`; returned by `upstox/client.py:407,431` | Delete with T1 (see Contract conflicts 2) |
| per-instrument refcount / wire set | was three copies; now `SubscriptionLedger` `common/ws_subscriptions.py:46`, used by `dhan/ws_streams.py` (market, depth) and `upstox/ws_streams.py:205` | Done. Ledger survives |
| receive loop, `_ensure_ws`, `close`, flap guard | `AutoReconnectMixin` `common/ws_reconnect.py:139` (`_receive_loop :204`, `close :225`, `_ensure_ws :233`, `_reconnect_worker :334`) | Done |
| `authorize_ws_url` | `common/ws_reconnect.py:381`; thin callers `upstox/ws_streams.py:122`, `:354` | Done |
| `subscribe_quotes` (adapter) | `dhan/adapter.py:281-290` ≡ `upstox/adapter.py:263-272` (differ in the message string); `paper/adapter.py:723` returns `None` | Not done. One body in `BaseBroker` raising the new error; paper inherits it or binds a real in-memory backend |
| `unsubscribe` (adapter) | `dhan/adapter.py:310-315` (two backends), `upstox/adapter.py:304-307` (one), `paper/adapter.py:731` | Not done. Dhan's loop over `(_ws_backend, _depth_backend)` is the general form |
| `unsubscribe_instruments` (adapter) | `common/base.py:356` (no-op), `dhan/adapter.py:317-333`, `upstox/adapter.py:309-320`, `paper/adapter.py:734` | Not done (the tree only added the `subscription` argument to all four). Dhan's loop survives in base; the other three go |
| `from_fetch` | `dhan/adapter.py:85-117`, `upstox/adapter.py:93-127` — same skeleton, differing in client class and base-URL keywords | Not done. Base classmethod + a per-adapter `_client_cls` and URL kwargs |
| `__init__` + `rate_limiter` lookup | `dhan/adapter.py:65-83` ≡ `upstox/adapter.py:73-91` | Not done. Base, with `_capabilities_factory` |
| `stream_backend` (double-checked lazy init) | `dhan/adapter.py:401-409` ≡ `upstox/adapter.py:396-404` | Not done. Base; adapter keeps `_create_order_backend` |
| `market_stream_backend`, `depth_stream_backend` | `dhan/adapter.py:411-425`, `upstox/adapter.py:406-424` | Not done. Base guard on `_transport is None`, adapter supplies the factory |
| `registry` property | `common/base.py:784`, `dhan/adapter.py:336`, `upstox/adapter.py:323` | Base. Delete both overrides |
| `convert_position` | `dhan/adapter.py:141`, `upstox/adapter.py:133`, `paper/adapter.py:448` | Keep per adapter (Dhan takes `position_type`) — not one of the 15 |
| `_cached_instrument` | `dhan/ws_streams.py:598-606` ≡ `upstox/ws_streams.py:425-433` byte for byte; `dhan/ws_streams.py:354-377` is the segment-aware superset | Not done. One helper in `common/ws_shared.py`; the segment-aware one survives |
| `unsubscribe` / `unsubscribe_instruments` (Dhan backends) | `dhan/ws_streams.py:302-317` ≡ `:546-561` (handler dict name differs) | Not done. A small base between `AutoReconnectMixin` and the two Dhan backends |
| `_handle_server_disconnect` | `dhan/ws_streams.py:402-417`, market backend only; called at `:431-435` | Lift into `AutoReconnectMixin`; the depth backend (`:469-652`) has no disconnect handling — confirms the T7 lead |
| fallback universe constant | `dhan/adapter.py:46` ≡ `upstox/adapter.py:50` | One constant in `common/base.py` |
| `WsReconnectManager` alias | `common/ws_reconnect.py:136`; used only by `brokers/tests/common/test_infra_core.py:14,23,27` | Delete alias; `WSReconnectManager` (`:26`) survives. The test pins the alias (name it in the report, per the 0009 rule) |
| `RetryConfig` alias | `common/retry_config.py:61`, re-aliased at `common/resilience.py:59` | `HTTPRetryConfig` |
| `TokenRefreshScheduler` | `common/token_lifecycle.py:280`; 0 non-test constructions (`git grep -n "TokenRefreshScheduler(" -- '*.py'` → `brokers/tests/common/test_token_lifecycle.py:140,151,162` only). Runtime builds `MintTokenManager` (`runtime/src/tradex_runtime/live.py:359,415,434`) and never a scheduler | Decision still open. Not opened further (auth internals out of bounds). `TokenBroadcast` (`:250`) has the same shape: 0 non-test constructions |
| rate limiter family | classes: `domain/src/tradex_domain/rate_limiting.py:55` (`TokenBucketRateLimiter`), `:175` (`RollingWindowCounter`), `:242` (`MultiBucketRateLimiter`), `:390-406` (process registry). Tables: `brokers/…/common/rate_table.py`, wiring `common/resilience.py:176-179`. Separate: `gateway/src/tradex_gateway/budget.py:41` (`Budget`, a deadline, not a limiter) | One family already — and it is not in brokers (see Cross-ownership 1) |
| circuit breaker | one class `common/resilience.py:234`; one instance per provider client, `common/client_shared.py:106-110` | Confirms the T6 lead: history, quotes and order mutations share one breaker per client |

## Contract conflicts

1. **`StreamBackendMissing(SDKError)` does not exist** (`git grep -n StreamBackendMissing -- '*.py'` → nothing). The tree raises
   `BrokerUnavailableError` instead: `dhan/adapter.py:288-289`, `upstox/adapter.py:270-271`, `:287`, `:302`. Tests already pin that type:
   `brokers/tests/test_stream_lifecycle_shared.py:81,86`, `brokers/tests/test_dhan_adapter.py:1055`. If the new class derives from
   `SDKError` directly, those assertions fail and may not be edited (0009 rule). Make it a subclass of `BrokerUnavailableError`
   (`domain/src/tradex_domain/errors.py:31`) and the plan's signature and the existing tests both hold.
2. **Two silent paths survive the "raise" fix.**
   (a) `upstox/client.py:406-407` and `:430-431` return `NullStreamBackend()` when no WS transport is wired, and
   `runtime/src/tradex_runtime/live.py:603` binds whatever `market_stream_backend()` returns. `_ws_backend` is then not `None`,
   so the adapter guard passes and `subscribe_quotes` returns `"null-subscription"` (`common/streaming.py:10,23-24`) — a strategy believes it has a feed.
   `trading/tests/contracts/test_adapter_protocol.py:244-256` pins `NullStreamBackend` as a valid port.
   (b) Dhan has no such fallback: `dhan/client.py:485-493` always builds a real backend with `token_provider … or (lambda: "")`.
3. **Paper is required to return `None`.** `paper/adapter.py:706-729` returns `None` from every stream method and
   `brokers/tests/common/test_broker_contracts.py:162-169` (`test_paper_streaming_is_safe_noop`) asserts it. A contract suite
   parametrized over `paper` with `test_subscribe_without_backend_raises` contradicts that test. The task plan must pick one:
   paper raises (the pinned test is named as pinning a defect), or paper is excluded from that case by capability.
4. **`subscribe_depth_30` has three behaviours.** `common/base.py:369-385` returns `None`; the port docstring blesses that
   (`domain/src/tradex_domain/protocols.py:172-184`, "return an inert subscription (None)"); `upstox/adapter.py:289-302` raises.
5. **`BaseBroker.limits` does not exist** (`git grep -nE "\.limits\b|def limits" -- 'brokers/src'` → nothing). `BrokerIntradayLimits`
   (`config/src/tradex_config/broker_limits.py:12`) is one object holding both brokers' numbers as `dhan_*` / `upstox_*` fields, with a
   module singleton at `:29`. Returning it from an adapter gives every adapter every broker's limits and paper has no fields at all.
   The design's fix ("limits come from the adapter in use") needs a per-broker shape — `max_intraday_days`, `last_1m` — which is a change
   to a file W2D owns.
6. **A contract suite already exists four times.** `brokers/tests/common/test_broker_contracts.py:100-151` (capability matrix,
   `ALL_BROKERS`), `brokers/tests/test_broker_contracts.py:105-147` (Dhan↔Upstox surface lockstep), `brokers/tests/test_broker_port_contract.py:58-67`
   (port conformance), `trading/tests/contracts/test_adapter_protocol.py`. None is driven by recorded request/response fixtures; there is no
   broker fixture directory (`ls brokers/tests` → `common dhan paper support upstox` + test files). T3 is new work plus a fold of these four,
   not an extension of one. Two basenames collide inside `brokers/tests` already (`test_broker_contracts.py`, `test_token_lifecycle.py`, each at
   top level and under `common/`).
7. **The "one mode branch" in `upstox/ws_streams.py` is not a run-mode branch.** Working tree: no `mode ==` / `mode !=` in the file
   (`git grep -nE "\bmode *(==|!=)" -- 'brokers/src'` → nothing). Every `mode` there is the Upstox *subscription* mode: `_QUOTE_MODE = "full"` (`:47`),
   `_DEPTH_30_MODE = "full_d30"` (`:48`), passed by the three subscribe methods (`:238`, `:249`, `:261`) into `_subscribe_mode` (`:265-271`) and
   replayed per mode (`:379-388`). At `HEAD` the only literal was `for mode in ("full", "full_d30")` (`HEAD:…/upstox/ws_streams.py:385`), which the
   ledger replaced. T5 has nothing to move; the design's count of "1 in a broker socket module" is a false positive of a text search.
8. **Global Constraints vs the limiter.** "No wall clock … in `domain`" — `domain/src/tradex_domain/rate_limiting.py:95-341` calls
   `time.monotonic()` and `time.sleep()` (`:162`, `:296`). The only environment read in brokers is `common/resilience.py:143`.
9. **Dangling reference.** `paper/adapter.py:157` cites `brokers/tests/conftest.py` as where the paper clock is pinned; no such file exists.

## Cross-ownership needs

Files W1D must change, or have changed, that it does not own in wave 1.

| need | file:line | owner | why |
|---|---|---|---|
| 1. Rate limiter family lives in domain | `domain/src/tradex_domain/rate_limiting.py:55,175,242,390` | W2A (wave 2a) | "one rate limiter family" cannot be done inside `brokers/**`; other users are `gateway/src/tradex_gateway/brokers.py:14,203`, `gateway/…/yahoo.py:31-33,413`, `market_data/…/parallel_fetcher.py:18,189` |
| 2. New error class | `domain/src/tradex_domain/errors.py:31` (+ export `domain/…/__init__.py:27,140`) | W2A | `StreamBackendMissing` beside `BrokerUnavailableError`, unless W1D defines it in `brokers/common` (then callers import from brokers) |
| 3. Port docstrings and stream ports | `domain/src/tradex_domain/protocols.py:151-184` (subscribe contract), `:310-320` (names `NullStreamBackend`) | W2A | The port still documents `None` as a valid result. The file also carries uncommitted edits (58+/4-) from the stopped session |
| 4. Limits type | `config/src/tradex_config/broker_limits.py:12-29` | W2D (wave 2b) | per-broker shape for `BaseBroker.limits` |
| 5. Limits consumers | `market_data/…/parallel_fetcher.py:50-57,253,265`; `gap_detector.py:43`; `market_provider.py:76`; `sync_service.py:40`; `gateway/…/history.py:506` | W1B / W3B | they read the singleton by broker name; `limits` on the adapter is unused until they switch |
| 6. Backend binding | `runtime/src/tradex_runtime/live.py:529,603` | W3A | binds the result of `market_stream_backend()` unchecked — the entry point of conflict 2(a) |
| 7. Master shims | `runtime/src/tradex_runtime/live.py:37-38`; `trading/scripts/audit_symbol_resolution.py:53,55` | W3A; W1B | repoint before the shims go |
| 8. Callers that read the subscribe result | `runtime/src/tradex_runtime/market_feed.py:382-388` (W3B, file slated for delete); `gateway/src/tradex_gateway/live.py:204-218,270,856` (W3B) | W3B | both treat `None` as "no subscription"; the gateway catches by class in `gateway/…/router.py:42,214` — fine if the new error subclasses `BrokerUnavailableError` |
| 9. CI target | `.github/workflows/parity.yml:76` | INT | runs `trading/tests/contracts` as a directory |
| 10. Breaker wiring | `brokers/…/common/client_shared.py:106-110` is W1D's own; the route-level bucket names come from `domain/…/rate_limiting.py:36` (`bucket_for_path`) | W2A | T6 keys breakers by the same buckets |
| 11. Lockstep guard | `tests/test_guardrails.py:341-346` asserts `mixins/orders.py` and `mixins/marketdata.py` exist | INT | deleting the two docstring-only modules fails this guard; its assertion must change in the same merge |

## Not checked

- Auth, TOTP and token internals: `common/auth.py`, `common/auth_flow.py`, `common/token_lifecycle.py`, `common/totp_cooldown.py`,
  `dhan/auth_flow.py`, `upstox/auth_flow.py` — listed and import-graphed only, by instruction. Whether `TokenRefreshScheduler` should be
  started or deleted is therefore undecided here.
- No test was run. "Pins", "breaks" and "passes" above are read from assertions, not observed.
- The T7 leads beyond what the code shows: that Dhan's venue accepts an unsubscribe frame is a venue fact, not in the repo
  (`dhan/ws_streams.py:310-314` only says the code sends none).
- Bodies of `_marketdata.py`, `_orders.py`, `_portfolio.py`, `client.py` (both brokers), `tick_parser.py`, `depth_parser.py`, `ws_decoder.py`,
  `instrument_loader.py`, `paper/adapter.py` order book: top-level defs and importers only. The design's "15 repeated adapter methods" was
  checked for the stream / factory methods listed under Merges, not re-counted.
- `.env*` files not read. Whether the uncommitted stream fold is correct (L0.3) was not reviewed — only what it already covers.
- The plan file changed on disk during this check (W1D's block moved from about line 362 to about line 470); section names are cited, not line numbers.
