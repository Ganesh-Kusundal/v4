# Verify: execution / strategy / analytics (+ their trading/tests)

Scope: 556 manifest rows under `execution/`, `strategy/`, `analytics/`, `trading/tests/{execution,strategy,analytics}/`.
Read against the working tree on 2026-12-11. Evidence is code `file:line`; nothing was run.
The manifest was regenerated while this check ran (10:06): analytics is now `W2B W3E W4C`,
`fill_sources.py`/`slippage.py` are `W1A W3G W5B`. Rows below use the regenerated values.

## Exceptions

| Path | Manifest says | Should be | Evidence |
|---|---|---|---|
| `analytics/src/tradex_analytics/goldens/**` (90 json) | W2B W3E W4C, modify, layer strategy | **delete** (W2B) | No reader: `git grep "tradex_analytics/goldens\|tradex_analytics.goldens"` → 0 hits outside docs. Every parity test reads `Path(__file__).parent / "goldens"` under `trading/tests/analytics` (`test_golden_parity.py:20`, `_profiles.py:10`, `_transforms.py:9`, `test_goldens_provenance.py:44`). Content has drifted from the live set (`adx.json` differs at line 25; 17 live entries missing). Not in the wheel's reason to exist either (`analytics/pyproject.toml:16`). |
| `analytics/src/tradex_analytics/screening.py`, `analytics/tests/test_screening.py` | modify | **delete in L0** (already ` D` in the tree; plan L0.6) | `git status`: both ` D`. Rows exist only because `manifest.py` reads `ls-files --cached`. |
| `analytics/src/tradex_analytics/sensitivity.py` (+ `analytics/tests/test_sensitivity.py`) | modify | **delete**, or W3A/W3F adopts it | `git grep sensitivity_scan` → only its own test. Not exported from `__init__.py`. |
| `analytics/src/tradex_analytics/breadth.py`, `footprint.py`, `orderflow.py`, `volume/volume_profile.py`, `volatility/volatility.py` | modify | decide: **delete** or mark test-only | Only importer in any `src/` is `tradex_analytics/__init__.py:6,8,21,69`. Names `advance_decline, trin, breadth_indicator, Footprint, classify_aggressor, cvd_from_quotes, imbalance, poc, value_area, realized_vol` have 0 hits in strategy/execution/runtime/replay/application/interfaces/gateway/services `src`; only `trading/tests/analytics/test_{breadth_indicator,footprint,cvd,volume_profile_extended,analytics}.py`. |
| `analytics/src/tradex_analytics/_round_trips.py` | W2B…, modify, stays | **move to domain** (`tradex_domain/trades.py`), owner W2A then W2B deletes | Holds `Trade` (`:52`) and `round_trips_from_fills` (`:388`). W2A "Produces" `Trade` + `pair_round_trips` in `tradex_domain.trades`; design text says "Move to domain". W2A does not own this file, so wave 2a would create a second pairing function. Importers to repoint: `trade_metrics.py`, `validation_report.py`, `interfaces/agent/tools.py:14`, `replay/backtest.py:21`, `replay/validation.py:48`. |
| `analytics/src/tradex_analytics/registry.py` class `IndicatorSpec` (`:27`) | survivor (plan W2B: "One `IndicatorSpec` (in `registry.py`)") | the class at `indicators.py:883` survives (moved into `registry.py`); the `:27` class + `ParamSpec` (`:19`) + decorator `register_indicator` (`:153`) are deleted | Production registers only the `indicators.py:883` shape (`indicators.py:902-913`, `1072-1075`, all `SPEC_*`). The `registry.py:27` shape is constructed only in `trading/tests/analytics/test_indicator_registry.py:1296-1356`. `IndicatorRegistry.compute` already has to duck-type both (`registry.py:135`). |
| `execution/src/tradex_execution/research_run_store.py` (+ `execution/tests/test_research_run_store.py`) | W1A W5B, modify, layer execution | owner **W3A** (T8 experiment store), target `replay/` or `application/` | Untracked, no caller: `git grep "research_run_store\|ResearchRunStore"` → only its own test. It imports nothing from the order path; W3A T8 is its only planned user and W3A does not own `execution/`. |
| `execution/src/tradex_execution/validation_report_store.py` | W1A W5B, execution | note: research artefact store in the execution layer | Callers are `replay/validation.py:60`, `interfaces/safety_report_store.py:34`, `runtime/startup.py:366`. Shares the journal DB file (`:5`). Leave, but W3A needs it (same DB path as W1A's `default_persistence_path`). |
| `execution/src/tradex_execution/risk.py` | W1A W2D | add **W1A-only until W2D**, plus W2D needs 3 callers (see Cross-ownership) | constructor is 18 keyword args (`risk.py:49-87`); built at `runtime/startup.py:1192`, `interfaces/routes/chart.py:259`, `replay/backtest.py` (via engine). |
| `strategy/src/tradex_strategy/core/signal_builder.py` class `StrategyRegistry` (`:35`) | W2C T3: "delete the second class" | keep `register_strategy`/`get_strategy` (`:52,:56`) or hand `runtime/startup.py:63,925` to W2C | Not a duplicate of `registry.py:16`: `:35` maps name → strategy *instance* (used by 5 extension modules and `startup.py:925`); `registry.py:16` maps id → `StrategyRuntime` lifecycle wrapper (`startup.py:876-890`). See Merges. |
| `strategy/pyproject.toml` | modify | drop `tradex-market-data` dependency (`:14`) | `strategy/src` imports only `tradex_domain` and `tradex_analytics` (import census). |
| `*/py.typed` (3 rows) | modify | untouched | empty marker files. |
| `trading/tests/strategy/test_registry.py` | move → `strategy/tests/test_registry.py` | **rename on move** (e.g. `test_runtime_registry.py`) | Target already exists and is a different test (`strategy/tests/test_registry.py:3` tests the `register/create/get` functions; the trading one tests the `StrategyRegistry` class). Only target collision in scope. |
| `trading/tests/analytics/goldens/**` (145 files: 137 json + `profiles/`, `settings2/`, `transforms/`, `fixtures.json`, `PROVENANCE.json`) | W2B W5C, move → `analytics/tests/goldens/` | data; target is right, but the move also needs 7 files the manifest marks **untouched** | Hard-coded path `trading/tests/analytics/goldens` in `scripts/generate_goldens.mjs:20`, `generate_goldens_profiles.mjs:14`, `generate_goldens_transforms.mjs:14`, `goldens-provenance.mjs:26`, `generate_fixtures.py:14`, `regenerate-goldens.sh`, `hash-tree.mjs` (comment). `test_goldens_provenance.py` uses `parents[3]` for the repo root. A move without them breaks the provenance gate. |
| `trading/tests/analytics/engine-inputs-2_1_0.json` | move → `analytics/tests/` | data, fine | read by `test_tier2_contract_2_1_0.py`. |
| ~30 tests under `trading/tests/{execution,strategy,analytics}` that import upper layers | move beside the package | `runtime/tests`, `interfaces/tests`, `replay/tests` or `tests/integration` | Already itemised in `verify/tests-wrong-home.csv` (37 rows in this scope: 14 runtime, 5 interfaces, 2 replay, 1 application, 1 strategy; 12 same-wave collisions). Confirmed by import census here, e.g. `test_public_module_surface.py` imports config+interfaces+runtime and nothing from execution. |
| `trading/tests/risk_support.py` | INT W5C, move → `tests/risk_support.py` | must move in the same commit as its 8 importers, or stay importable as `trading.tests.risk_support` | Imported by `trading/tests/execution/test_{c3_metrics,cash_anchor_integrity,engine_risk_gaps,execution_engine_edges,risk_budget_and_marks,risk_baseline_restart}.py` and `trading/tests/strategy/test_{extensions_discovery,strategy_spec}.py`. |
| `trading/tests/strategy/_ac22_recorder.py` | move | helper, moves with `test_ac22*`; fine | non-test module in the directory. |
| target_layer for `analytics/**` = `strategy` | — | research/reporting modules are not on the trading path | `reports.py`, `trade_metrics.py`, `validation_report.py`, `research_validity.py`, `profiles.py`, `transforms.py`, `seasonality.py` are imported only by `replay/` and `interfaces/` (census). Layer label is cosmetic; no move needed. |

Dead-module greps used (non-test = every `*/src`, `services/`, `scripts/`):
`git grep -nE "sensitivity_scan|research_run_store|ResearchRunStore" -- '*.py' '*.ts'` and
`grep -rnE "\b(advance_decline|trin|Footprint|classify_aggressor|cvd_from_quotes|imbalance|poc|value_area|realized_vol)\b" */src services`.

Layering is otherwise clean: `analytics/src` imports only `tradex_domain`; `execution/src` imports
`tradex_domain`, `tradex_observability`, `tradex_reactive`; `strategy/src` imports `tradex_domain`, `tradex_analytics`.

## Indicators

Registry: `analytics/src/tradex_analytics/registry.py:61` (`IndicatorRegistry`), instance `REGISTRY` `:150`.
Registration: `indicators.py:1072-1075` (20 built-ins from `indicator_specs.py`), `:1099-1108`, `:1184-1238`, `:1271-1295`.
102 ids, pinned by `analytics/tests/data/indicator_catalogue.json`.

**Existing streaming forms: 5 ids, 6 classes** — `analytics/src/tradex_analytics/incremental.py`, wired in `views.py:75-81` (`_INCREMENTAL`).
Close source only; any other `source` falls back to batch (`views.py:141-148`).

| id | spec | streaming class |
|---|---|---|
| sma | `indicator_specs.py:96` | `StreamingSMA` `incremental.py:88` |
| ema | `indicator_specs.py:102` | `StreamingSmaSeededEma` `:194` (via `views.py:52-55`; `StreamingEMA` `:55` is first-value seeded and is NOT what the registry computes) |
| rsi | `indicator_specs.py:176` | `StreamingRSI` `:128` |
| bollinger | `indicator_specs.py:206` | `StreamingBollinger` `:231` |
| macd | `indicator_specs.py:190` | `StreamingMacd` `:276` |

None of the six matches the planned protocol (see Contract conflicts): `update(value: float)`, no `warmup`, no `snapshot/restore`.
`interfaces/routes/stream_indicators.py:459` `IncrementalIndicator` is not incremental math: it keeps a bounded bar window and calls batch `compute_indicator` (`:439`).

**Hard to make incremental (4 certain, 3 conditional)**

| id | spec | why |
|---|---|---|
| williams-fractals | `studies/studies_signals.py:713` | value is written on the candidate bar, known only `periods` bars later (`:428-449`): output at index i changes after bar i+2. `update()` emitting once per candle cannot equal the golden. |
| ichimoku | `studies/studies_trend.py:624` | lagging span is close shifted *back* by `displacement`; leading spans shifted forward past the last bar (`:262-286`). Retroactive and beyond-the-end slots. |
| seasonality | `seasonality.py:381` | the plot is all-`None` by design (`:370-378`); the real output is a whole-history table (`compute_seasonality` `:274`). Not a per-bar indicator; exclude from the harness. |
| rsi-divergence | `studies/studies_signals.py:687` | pivots are confirmed `lb_r` bars late (`_pivot` `:156-168`, causal), but marker columns exist "for parity" (`:316-318`); placement not verified — check before committing. |
| dpo (centered mode) | `oscillators/oscillators_range_a.py:429` | `is_centered=True` reads `sma[i+barsback]` (`:294-304`). Default `False` is causal. |
| twap, cpr, range-analysis | `ma_vol.py:210`, `studies/studies_complex.py:700`, `:720` | session starts are inferred from the **median bar gap of the whole series** (`ma_vol.py:46-84`; `studies_complex.py:250-290`, used `:410-421`). A global statistic; incremental form needs W2A `Candle.session_date`, and equality with the golden must then be re-proven. The helper is also duplicated (`ma_vol.py:46` vs `studies_complex.py:268`). |
| any id with a negative plot `offset` | `band_overlays.py:63`, `volatility/volatility_chop.py:67`, `studies_complex.py:158-163` | default 0 is fine; a negative offset is look-ahead. |

**Batch only, straightforward recursive or bounded-window state (the other 90)**

- `indicator_specs.py`: wma `:108`, hma `:114`, dema `:120`, tema `:126`, alma `:132`, smma `:138`, t3 `:144`, linreg-slope `:155`, hull-suite `:162`, roc `:183`, atr `:219`, vwap `:225` (calendar-date anchor `indicators.py:747-790`, fine), obv `:251`, stochastic `:267`, supertrend `:274`.
- `ma_vol.py`: vwma `:203`, mcginley-dynamic `:217`, lsma `:225`. `band_overlays.py:140-154`: envelope, donchian, keltner-channel. `median_study.py:91`: median.
- `oscillators/oscillators_trend.py`: adx `:370`, aroon `:385`, aroon-oscillator `:398`, awesome-oscillator `:409`, cci `:420`.
- `oscillators/oscillators_strength.py`: mfi `:387`, ppo `:398`, trix `:419`, tsi `:430`, smi `:448`, smi-ergodic-indicator `:466`, smi-ergodic-oscillator `:483`.
- `oscillators/oscillators_range_a.py`: stochastic-rsi `:362`, williams-percent-r `:385`, ultimate-oscillator `:400`, coppock-curve `:414`.
- `oscillators/oscillators_range_b.py`: fisher-transform `:234`, chande-momentum `:254`, connors-rsi `:265`, balance-of-power `:284`.
- `volatility/volatility_bands.py`: bollinger-percent-b `:332`, bollinger-bandwidth `:346`, bb-trend `:365`, kama `:380`, standard-error-bands `:522`, ma-channel `:541`.
- `volatility/volatility_chop.py`: standard-deviation `:325`, standard-error `:335`, chaikin-volatility `:345`, choppiness-index `:357`, historical-volatility `:368`, average-daily-range `:378`, chop-zone `:388`.
- `volatility/volatility_stops.py`: volatility-stop `:285`, chandelier-exit `:302`, chande-kroll-stop `:321`.
- `volume/volume_simple.py`: adl `:76`, volume `:86`, pvt `:96`, net-volume `:126`.
- `volume/volume_flow.py`: chaikin-money-flow `:236`, chaikin-oscillator `:247`, ease-of-movement `:261`, elder-force-index `:274`, ulcer-index `:285`.
- `volume/volume_indices.py`: nvi `:413`, pvi `:427`, pvo `:441`, mass-index `:460`, know-sure-thing `:470`, klinger-oscillator `:494`.
- `studies/studies_simple.py`: momentum `:370`, ma-cross `:381`, ma-ribbon `:398`, woodies-cci `:426`, special-k `:444`.
- `studies/studies_trend.py`: alligator `:589` (forward shift, causal `:16`), parabolic-sar `:610`, halftrend `:645`, alphatrend `:666`.
- `studies/studies_complex.py`: vortex `:736`, relative-vigor-index `:750`, relative-volatility-index `:767`.
- `studies/studies_signals.py`: consolidation-breakout `:670`, trend-strength-index `:702`, williams-vix-fix `:723`, wavetrend `:745`.

Per-id algorithms in this list were classified from the function shape, not each read line by line.

**Indicator math outside analytics (W2B cannot reach it).** Six strategies call batch functions directly:
`bollinger_breakout.py:11`, `macd_cross.py:11`, `supertrend_flip.py:11`, `rsi_reversal.py:12`, `regime_filtered_supertrend.py:26`, `ema_ribbon_pullback.py:13`.
Two carry private copies that differ from the registry on purpose: RSI in `mean_reversion.py:145`, ATR in `bracket_breakout.py:233`.
All are `strategy/` files (W2C, same wave as W2B).

## Merges

| Concept | Sources (file:line) | Survivor |
|---|---|---|
| `IndicatorSpec` | `analytics/.../registry.py:27` (test-only shape) ; `analytics/.../indicators.py:883` (production) | the `:883` shape, relocated to `registry.py`. `tests/test_unique_toplevel_names.py:23` currently allow-lists the duplicate; INT must drop the name there. |
| `StrategyRegistry` (class name ×2) | `strategy/.../registry.py:16` (id → `StrategyRuntime`) ; `strategy/.../core/signal_builder.py:35` (name → instance) | `registry.py:16`. But the two do different jobs; and there are four more name→strategy tables the plan does not list: `strategy/.../registry.py:84` `_SIMPLE_REGISTRY` (used by `runtime/environments.py:60`), `strategy/.../extensions/__init__.py:45` `all_definitions` (used by `runtime/startup.py:1040`, `interfaces/agent/tools.py:207`), `domain/.../constants.py:606` `STRATEGY_FACTORIES`, `interfaces/.../routes/chart.py:152` `_STRATEGY_FACTORIES`. The design's "strategy registry ×2" is the last pair in `interfaces/`, not the pair W2C T3 names. Survivor for name lookup: `all_definitions`. |
| `RiskDecision` | `domain/.../events.py:182` (journal event; built at `execution/engine.py:795,815`; in the unpickle allow-list `sqlite_event_store.py:380`) ; `domain/.../research.py:1172` (C05 contract verdict; no user outside `domain/`) | `events.py:182` must keep its module and name: stored journals name `tradex_domain.events.RiskDecision`. Rename or delete the `research.py` one. A third verdict type exists: `execution/.../risk.py:39` `RiskCheckResult` (what `RiskManager.check` returns, `engine.py:769`). |
| Fee function | `execution/.../fees.py:245` `FeeCalculator` (+ `FeeSchedule` `:124`) ; accrual wrapper `fee_processor.py:27` ; `interfaces/.../routes/lake_simulator.py:538,572,650,934-1007` (flat `fee_rate`) ; `vibe-trading/backend/services/intradayFees.ts:52,102` | `fees.py`. `lake_simulator` economics go in W4A T6; TS in W4F. No other Python fee arithmetic found in analytics/strategy/replay/runtime/application. |
| Sizing | `strategy/.../core/sizing.py:395` `PositionSizer`, `:175` `account_sizer`, `:242` `unconfigured_sizer`, `:320` `HeldClampSizer` ; second construction site `replay/backtest.py:656` (own `PositionSizer(...)` vs `runtime/startup.py:861` `account_sizer(...)`) | `sizing.py`. One class already; the duplication is the two wirings (W3A T10). |
| Kill-switch state | `execution/.../kill_switch.py:91` (`threading.Event`, `reason` `:97`) — the only holder in Python; seeded from config at `runtime/startup.py:1288`; tripped at `engine.py:365,431,494,973,2116`, `startup.py:1664,2044,2088` ; Node: `vibe-trading/backend/services/state.ts:429` `global_halted` | `KillSwitch`, state rebuilt from W1A's events. No event class exists today. |
| "Live orders allowed" gates | (1) `execution/.../risk.py:93,777` `_live_orders_enabled` → deny `live_orders_disabled`; (2) `execution/.../engine.py:690,1991` kill-switch check; (3) `runtime/session_impl.py:523-531` `_make_order_gate` — closure over the constructor bool, never updated; (4) `interfaces/.../routes/orders.py:150-160,212,256` + `fastapi_app.py:230` `app.state.live_orders_enabled` — read once, defaults `True`; (5) `brokers/.../common/base.py:154,395` `_allow_order_operations`; (6) `interfaces/_helpers.py:98,117`; (7) `gateway/brokers.py:228`; (8) `runtime/data_only.py:88,142` | `ExecutionEngine.orders_allowed()`. (5) is a different thing (adapter capability) and can stay. (1)+(2) fold into the engine; (3), (4), (6) become readers. |
| Round-trip pairing | `analytics/.../_round_trips.py:388` ; planned `tradex_domain.trades.pair_round_trips` (W2A) | one function in domain; see Exceptions. |
| Session-start helper | `analytics/.../ma_vol.py:46` ; `analytics/.../studies/studies_complex.py:268` | one, in `_math.py` (W2B). |

## Contract conflicts

| Planned name | Exists today | Conflict |
|---|---|---|
| `KillSwitchTripped/Reset`, `LiveOrdersArmed/Disarmed` | none (`git grep` → 0). Events live in `domain/.../events.py`; decode allow-list is explicit `(module, qualname)` pairs (`sqlite_event_store.py:308-322,380`), guarded by `execution/tests/test_event_allowlist_closure.py` | No signature conflict. Each new event must be added to the allow-list in the same commit or replay raises `UnpickleSecurityError` (`:460`). `KillSwitch.active = False` clears the event but deliberately does not re-enable risk (`kill_switch.py:127-145`): `KillSwitchReset` and `LiveOrdersArmed` are two steps today; keep them two. `KillSwitch.set()` is also called by `engine.shutdown` (`engine.py:577`) and must not journal a trip. |
| `ExecutionEngine.orders_allowed() -> OrderGate` | none. Nearest: `engine.kill_switch` property `engine.py:2139`, `kill_switch_reason` `:2155`, `RiskManager.live_orders_enabled` `risk.py:584` | `OrderGate` name is close to `Session.order_gate` (`session_impl.py:404`, a callable that raises). Pick one name. Non-live modes force the risk flag true (`startup.py:1220,1556`: `cfg.live_orders_enabled or cfg.mode != Mode.LIVE`) — a `mode ==` check that W1A can only remove in `startup.py`. |
| `default_persistence_path(mode, broker) -> Path` | inline in `config/.../env.py:193-199` (`serve_config`): `<runtime_dir>/live/<broker>.sqlite`, **live only**; docstring `:187` says paper/backtest never get a path. `_compose_durability` `runtime/startup.py:337-345` builds the store only when `cfg.persistence.path` is set | Signature takes no `runtime_dir`; today's path depends on `config.runtime_dir` (`env.py:196`), which W2D T3 re-anchors. Either pass `runtime_dir` or call `default_runtime_dir()` (`domain/paths.py:38`, W2A). Backtest has its own engine construction (`replay/backtest.py:814`) and the chart route another (`interfaces/routes/chart.py:259-272`): "every mode" needs W3A and W1E/W4A files. |
| `JournalUnavailable(SDKError)` | none. Today an append failure is logged and swallowed unless `require_durable_events` (`engine.py:409-435`); deferred failures trip the switch (`:484-500`). Existing error family is `EventDecodeError(RuntimeError)` `sqlite_event_store.py:154` | New base class differs from the existing journal errors (RuntimeError). `SDKError` is `domain/errors.py:11`; if the new class goes in `domain/errors.py` W1A does not own it — put it in `execution/`. |
| `Indicator` protocol `update(c: Candle) -> IndicatorValue \| None`, `warmup`, `snapshot`, `restore` | `StatefulIndicator` `incremental.py:38-52`: `update(value: float) -> float \| None`, `reset()`, `value` | Different input (float vs Candle) and no snapshot. **`IndicatorValue` is defined nowhere** and is not in W2A's Produces. Multi-output ids return `dict[str, list]` (e.g. `bollinger` `indicators.py:503`), some with non-numeric marker columns (`studies_signals.py:316`) — the type must cover that. Values are `float`; the "prices are Decimal" constraint needs an explicit exemption for indicators. |
| `build_indicator(spec: IndicatorSpec) -> Indicator` | `_INCREMENTAL[name](params)` `views.py:75-81,152` | Today's `IndicatorSpec` (`indicators.py:883`) carries defaults, not a bound parameter set; `build_indicator` needs resolved params (`_resolve_indicator_params` `indicators.py:952`). Signature should be `(spec, params)` or a bound-spec type. |
| `fold(indicator, candles)` | batch entry `compute_indicator(id, candles, params, registry)` `indicators.py:1023` | Goldens are compared per plot key with name mapping (`test_golden_parity.py:232`); `fold` returns a flat list, so the harness needs the same plot mapping. |
| `Signal.bracket` read by `protective_request()` | `protective_request(*, signal, entry, quantity, …)` `strategy/.../core/brackets.py:120`; levels from `signal.metadata['stop_loss_price'/'target_price']` (`:47-48,:100-101`); writer `signal_builder.py:23-24` | `Bracket.target: Decimal \| None` contradicts today's rule that levels are a **pair** (`brackets.py:174`; `BracketOrderRequest` raises without both, `domain/execution.py:126-130`). Decide: stop-only bracket is new behaviour. Levels are `Price` today, `Decimal` planned. `replay/backtest.py:81` already has `_OpenBracket` with `.stop/.target/.trailing_jump`. Only **one** of ten extension strategies declares levels (`bracket_breakout.py:226,269-270`); W2C T2 "every strategy emits `bracket`" would add stops to nine strategies — a trading-behaviour change and a golden-hash change, not plumbing. Read T2 as "emits via the typed field when it emits at all". |
| `load_risk_limits(env) -> RiskLimits`; `RiskManager(RiskLimits)` | `RiskConfig` `config/.../schema.py:138-175` (limits + `kill_switch_default` + `cash_provider` callable + `budgets`); loaded in `config/.../env.py:104-163`; `RiskManager.__init__` 18 kwargs `risk.py:49-87`; `RiskBudget` `domain/risk_budget.py` | `RiskLimits` would be the third limits holder unless `RiskConfig`'s limit fields are removed in the same change. `RiskManager` defaults differ from `RiskConfig` defaults on purpose (`allow_short` True vs False, `risk.py:56-62`); "documented defaults" must say which. The constructor also takes providers, clock, metrics, stores — keep those as keywords beside `limits`. |
| `RiskManager.check_order` (W2D T4 delete if test-only) | `risk.py:1325` | Confirmed test-only: callers are `trading/tests/execution/test_{c3_metrics,engine_gaps,exposure_limits,risk_reservations}.py`. Deleting it edits 4 test files' assertions' call sites (rule: existing assertions are not edited — name them in the report). |
| `JournalPort`, `Clock` ports (W2A, consumed here) | `EventStore` Protocol `domain/protocols.py:388` (used `engine.py:234`, `recovery.py:245`); `Clock` `domain/protocols.py:257` | Second name for an existing protocol; alias, do not fork. |

## Cross-ownership needs

**W1A (wave 1) needs but does not own**
- `runtime/src/tradex_runtime/session_impl.py:523-531` — static order gate (W3A). T4 "one gate" is incomplete while it stands.
- `interfaces/src/tradex_interfaces/routes/orders.py:150-160` and `fastapi_app.py:230` — HTTP gate that fails open (W1E **same wave** / INT). Needs an agreed read API (`orders_allowed`) before either starts.
- `replay/src/tradex_replay/backtest.py:814` and `interfaces/.../routes/chart.py:259-272` — engines built without a journal (W3A / W1E). T1 "every mode" covers paper/live boot only unless these are named.
- `runtime/src/tradex_runtime/context.py:64` `needs_durable_guard` (W3A) — mode predicate that decides the store.
- `config/src/tradex_config/schema.py:324` `PersistenceConfig` (W2D) — only if its default changes.
- `interfaces/_helpers.py:98,117`, `routes/stream.py:634` — report `live_orders_enabled` to the UI (W1E, W3D).
- T5–T7 (0.3 rows): `execution/.../risk_baseline_store.py`, `recovery.py`, `reconciliation.py` are owned. `runtime/reconciliation_monitor.py` (W3C) and `startup.py:2007-2126` (owned) call them.

**W2B / W2C / W2D (wave 2b, parallel)**
- W2B ↔ W2C: indicator call sites and two private indicator copies live in `strategy/` (list under Indicators). W2B T4 (delete the version-keyed path: `cache.py:78`, `views.py:102-183`) breaks `strategy/core/engine.py:30,817` and `replay/backtest.py:1228` (`AnalyticsRuntime`). Plan already defers T4 past W3A; keep it deferred and name those three lines.
- W2C ↔ W2B: `strategy/core/scanner.py:259,351` and `spec_validator.py:7` call `get_indicator_spec` / `AnalyticsEngine`. If W2B relocates `IndicatorSpec` or renames these, W2C breaks. Freeze: `tradex_analytics.indicators.get_indicator_spec`, `compute_indicator`, `tradex_analytics.engine.AnalyticsEngine`, `tradex_analytics.runtime.AnalyticsRuntime` keep their import paths through wave 2b.
- W2C needs `domain/`: `StrategyContext.positions/balance` (`domain/strategy.py:63,66`, T6) and `Signal` are W2A files; wave 2a is over by then. T6 must move to W2A or be handed over. Same for `ScreenSpec` (`domain/research.py`, T4) if its shape changes.
- W2C needs `runtime/startup.py:63,919-925` (`get_strategy`) and `runtime/environments.py:60` to delete either registry (W3A). Keep the function shims.
- W2C T5 (own lots): attribution exists on `Position.strategy_id` (`execution/position_accountant.py:103,207`); views are built in `strategy/core/views.py:63-86` from what `runtime` hands in. Likely needs `runtime/startup.py` (W3A) — not verified.
- W2D needs `runtime/startup.py:1192-1225` (the only production `RiskManager(...)` call), `interfaces/routes/chart.py:259`, and the config→manager mapping. Keep the old keywords working for one wave, or give W2D `startup.py` for that hunk.
- W2D T3 (`runtime_dir` anchored) touches `domain/paths.py:38` (W2A) — in the working tree it is already modified (L0).
- W2D and W1A both edit `trading/tests/execution/` (different waves; fine). Risk test files for W2D: `test_risk_*.py`, `test_exposure_limits.py`, `test_short_gate.py`, `test_engine_risk_gaps.py`.

**W4C**
- New directory only; no conflict in `analytics/`. Source to port is `vibe-trading/backend/services/optionsMath.ts` (W1C/W4F own it; read-only for W4C).

**New rows seen in the regenerated plan (not in the brief; flagged only)**
- W3E `tradex_analytics.research.evaluate_screen(spec, lake, window)` "over DuckDB": the import contract `analytics layer` forbids `tradex_market_data` (`pyproject.toml:312-318`) and `analytics/pyproject.toml:11-13` depends on `tradex-domain` only. Needs a `LakePort` argument or an INT contract change.
- W3G "every fill event carries `fill_model`": no such field (`grep fill_model domain/src` → 0). Needs `domain/` (W2A) in wave 3b.
- W3A T8 experiment store: see `research_run_store.py` in Exceptions.

## Options math (W4C)

No pricing code in Python. `grep -rniE "black.?scholes|norm_cdf|erf\(|implied_vol|def (delta|gamma|theta|vega|payoff)"` over every `*/src` → 0 hits.
Python only relays vendor Greeks: `brokers/.../common/option_legs.py:36` `greeks_block`, `brokers/.../dhan/_marketdata.py:50`; shapes in `domain/options.py:15-67`.
The implementation is TypeScript: `vibe-trading/backend/services/optionsMath.ts` — `normCdf` `:16`, `bsmPriceAndGreeks` `:27` (with dividend yield; rho scaled /100 `:64`),
`analyzeOptionsPayoff` `:93`, `compareOptionsStrategies` `:301`, `computeVolatilitySurface` `:362`, `diagnoseVolatilitySurface` `:463`.
W4C T1 names price, Greeks and payoff only; strategy comparison and the two surface functions have no Python owner.
`options.json` does not exist yet (W0 output). `vibe-trading/frontend/lib/options.ts` is request builders and presets, no pricing.

## Not checked

- Per-line algorithms of the 90 "straightforward" indicators; whether each existing streaming class equals its golden.
- rsi-divergence and consolidation-breakout marker placement; `average-daily-range` day handling.
- Test bodies: the 167 files under `trading/tests/{execution,strategy,analytics}` were checked by imports and path literals only.
- `execution/tests/*` and `strategy/tests/*` (29 files): assumed correctly homed; not opened.
- Golden json content (data; only names, counts and one byte-compare).
- Whether W2C T5 needs `execution/` or only `runtime/`.
- The design HTML beyond a text grep; `leads.md` (W0V) does not exist yet.
- TS sizing/fee duplicates beyond file-level (`intradayFees.ts`, `intradayAnalytics.ts`).
- Nothing was executed: no import of the registry, no tests, no `manifest.py --check`.
