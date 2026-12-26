# Brain removal footprint

Read-only study. Evidence is grep and file reads. No tests or servers were run, so every "green" below is a prediction.

## Totals
- Brain-only: 69 files, 14,311 lines (Python source 5,399; frontend source 1,303; Python tests 6,703; frontend tests 906).
- Brain docs: 6 files, 2,013 lines.
- Edits in shared files (estimate): i18n about 1,950 lines over 11 locales; generated `schema.json` about 1,350 lines plus its share of `api.ts`; a few hundred lines of registration and boot code.
- Rough total removed: about 20,000 lines.

## 1. Inventory

### 1a. Brain-only files (delete whole)

| group | files | lines |
|---|---|---|
| agent | 5 | 1097 |
| application | 2 | 312 |
| domain | 3 | 461 |
| execution | 3 | 632 |
| analytics | 1 | 321 |
| market_data | 1 | 545 |
| replay | 3 | 871 |
| runtime | 2 | 393 |
| strategy | 1 | 292 |
| interfaces | 1 | 475 |
| frontend (source) | 10 | 1303 |
| tests (python) | 27 | 6703 |
| tests (frontend) | 10 | 906 |
| **total** | **69** | **14311** |

**agent** (1097): `agent/src/tradex_agent/brain_cli.py` 429, `agent/src/tradex_agent/brain_reviewer.py` 232, `agent/src/tradex_agent/brain_runs.py` 166, `agent/src/tradex_agent/brain_tools.py` 156, `agent/src/tradex_agent/brain_validate.py` 114

**application** (312): `application/src/tradex_application/rule_set_files.py` 217, `application/src/tradex_application/rule_set_strategy.py` 95

**domain** (461): `domain/src/tradex_domain/rule_set.py` 349, `domain/src/tradex_domain/regime.py` 58, `domain/src/tradex_domain/brain_jobs.py` 54

**execution** (632): `execution/src/tradex_execution/brain_ledger.py` 453, `execution/src/tradex_execution/brain_jobs.py` 126, `execution/src/tradex_execution/read_only.py` 53

**analytics** (321): `analytics/src/tradex_analytics/diagnostics.py` 321

**market_data** (545): `market_data/src/tradex_market_data/regime.py` 545

**replay** (871): `replay/src/tradex_replay/brain.py` 613, `replay/src/tradex_replay/brain_final.py` 142, `replay/src/tradex_replay/brain_worker.py` 116

**runtime** (393): `runtime/src/tradex_runtime/rule_set_loader.py` 287, `runtime/src/tradex_runtime/bar_rollup.py` 106

**strategy** (292): `strategy/src/tradex_strategy/core/rule_gate.py` 292

**interfaces** (475): `interfaces/src/tradex_interfaces/routes/brain.py` 475

**frontend (source)** (1303): `vibe-trading/frontend/components/brain/BrainHeader.tsx` 136, `vibe-trading/frontend/components/brain/BrainReplay.tsx` 74, `vibe-trading/frontend/components/brain/DataPanel.tsx` 99, `vibe-trading/frontend/components/brain/DecisionGraph.tsx` 86, `vibe-trading/frontend/components/brain/ReviewPanel.tsx` 136, `vibe-trading/frontend/components/brain/RuleDiffView.tsx` 48, `vibe-trading/frontend/components/brain/StartRunForm.tsx` 102, `vibe-trading/frontend/components/brain/useBrainJob.ts` 91, `vibe-trading/frontend/lib/brain.ts` 284, `vibe-trading/frontend/pages/BrainLab.tsx` 247

**tests (python)** (6703): `domain/tests/test_brain_jobs.py` 47, `domain/tests/test_rule_set.py` 135, `domain/tests/test_rule_set_regime.py` 56, `domain/tests/test_rule_set_selector.py` 114, `execution/tests/test_brain_ledger.py` 283, `analytics/tests/test_diagnostics.py` 379, `market_data/tests/test_regime.py` 251, `replay/tests/test_brain_final_parallel.py` 438, `replay/tests/test_brain_loop.py` 636, `replay/tests/test_brain_proposer.py` 189, `application/tests/test_rule_set_files.py` 260, `application/tests/test_rule_set_strategy.py` 121, `runtime/tests/test_bar_rollup.py` 212, `runtime/tests/test_boot_rule_sets.py` 254, `runtime/tests/test_rule_set_loader.py` 289, `strategy/tests/test_rule_gate.py` 343, `strategy/tests/test_rule_gate_regime.py` 159, `interfaces/tests/agent/test_brain_cli.py` 519, `interfaces/tests/agent/test_brain_reviewer.py` 322, `interfaces/tests/agent/test_brain_runs.py` 215, `interfaces/tests/agent/test_brain_selector_run.py` 264, `interfaces/tests/agent/test_brain_tools.py` 327, `interfaces/tests/agent/test_brain_validate.py` 104, `interfaces/tests/test_brain_routes.py` 452, `interfaces/tests/test_safety_rule_sets.py` 212, `interfaces/tests/test_serve_rule_sets.py` 105, `config/tests/test_rule_sets_env.py` 17

**tests (frontend)** (906): `vibe-trading/frontend/pages/__tests__/BrainLab.test.tsx` 215, `vibe-trading/frontend/pages/__tests__/BrainLabJobs.test.tsx` 285, `vibe-trading/frontend/lib/__tests__/brain.test.ts` 59, `vibe-trading/frontend/lib/__tests__/brainApi.test.ts` 18, `vibe-trading/frontend/components/brain/__tests__/BrainReplay.test.tsx` 20, `vibe-trading/frontend/components/brain/__tests__/DataPanel.test.tsx` 64, `vibe-trading/frontend/components/brain/__tests__/DecisionGraph.test.tsx` 28, `vibe-trading/frontend/components/brain/__tests__/ReviewPanel.test.tsx` 67, `vibe-trading/frontend/components/brain/__tests__/StartRunForm.test.tsx` 58, `vibe-trading/frontend/components/brain/__tests__/fixtures.ts` 92

Docs (2,013): `docs/superpowers/plans/2026-12-17-strategy-brain.md`, `plans/2026-12-18-brain-to-algo.md`, `plans/2026-12-19-brain-regime-diagnostics-and-proposer.md`, `plans/2026-12-19-intraday-selector-and-brain-v2.md`, `specs/2026-12-17-strategy-brain-design.md`, `specs/2026-12-18-brain-to-algo-design.md`. The selector-and-brain-v2 plan also describes the Intraday screener selector, which stays.

### 1b. Shared files that reference the brain (edit, do not delete)

| file | reference |
|---|---|
| `agent/pyproject.toml` | script `tradex-brain` |
| `agent/src/tradex_agent/schemas.py` | 6 names in `ALLOWED_TOOL_NAMES` (`brain_list_runs`, `brain_get_run`, `rule_set_list/get/save/validate`), `MCP_ONLY_TOOL_NAMES`, args models, `TOOL_ARG_MODELS`, `TOOL_SPECS`, comment block |
| `agent/src/tradex_agent/server.py` | `brain_tools` import, `_call_brain`, 6 `TOOL_DISPATCH` entries, `allow_mcp_only` |
| `interfaces/src/tradex_interfaces/agent_bridge.py` | 6 names in `LOCAL_TOOLS` |
| `interfaces/src/tradex_interfaces/fastapi_app.py` | `brain_router` import and `include_router`; `rule_sets` in the serve factory `wire` condition |
| `interfaces/src/tradex_interfaces/cli.py` | `RuleSetRefusal` import and `except`; `rule_sets` in `cmd_serve` `wire_strategies` (file has someone else's uncommitted changes) |
| `interfaces/src/tradex_interfaces/safety.py` | brain store imports, `_RULE_SET_ID`, `_BRAIN_READ_ERRORS`, `_open_brain_reports`, `_rule_set_standing`, `brain` argument on strategy rows |
| `runtime/src/tradex_runtime/startup.py` | `rule_sets` branch in `_select_strategies`; `load_rule_set_strategies` call in strategy wiring |
| `config/src/tradex_config/env.py`, `schema.py` | `TRADEX_RULE_SETS` parsing; `rule_sets` field and its validator loop |
| `runtime/tests/test_boot_lifecycle_and_recovery.py` | `rule_sets=()` in a fake config |
| `interfaces/tests/agent/test_tool_registry.py`, `test_typed_args.py`, `test_agent_bridge.py`, `test_mcp_route.py` | brain tool cases |
| `replay/tests/test_bracket_breakout_single_exit.py` | `RuleSet`/`RuleGate` only for the `gated=True` case. Keep the test, drop the parametrize |
| `interfaces/contracts/schema.json`, `vibe-trading/shared/generated/api.ts` | generated: regenerate, do not hand edit |
| `vibe-trading/frontend/router.tsx` | lazy `BrainLab`, route `/brain-lab` |
| `frontend/components/layout/navigation.ts` | `brainLab` id, `BrainCircuit` icon, nav item |
| `frontend` `Navigation.test.tsx` | expected route list contains `/brain-lab` |
| `frontend/lib/api.ts` | import from `./brain`, `getBrain*`, `postBrainJob`, `discardBrainProposal` |
| `frontend` i18n, 11 locales | `brainLab` block, `navigation.descriptions.brainLab`, `navigation.instructions.brainLab`, `layout.brainLab` |
| `CLAUDE.md` | "Rule-set files" section |
| `docs/ARCHITECTURE.md`, `docs/README.md`, `vibe-trading/README.md` | matched the wide grep; not read |

False positives, keep: `RegimeTimeline`, `VolatilityRegimeChart`, `ValidationPanel`/`WalkForwardChart`, market overview "regime", lake simulator regime, `ma_regime` in `lake_query`, strategy `RegimeFilter`, `PlanPromotion*` events, `domain/research.py` promotion keys, `spec_validator.py`, `OrderProposalCard`, desk "propose", duckdb `check_read_only`, `--allow-split-brain-workers`.

## 2. Inbound coupling from kept features

| kept feature | calls into brain | change |
|---|---|---|
| `boot()` | `_select_strategies` and strategy wiring load rule sets when `TRADEX_RULE_SETS` is named, and refuse on a bad file | delete both branches. `_compose_durability` builds `ValidationReportStore` into the session persistence DB; that is shared safety, see section 3 |
| `tradex serve` | `cli.py` catches `RuleSetRefusal`; `cli.py` and `fastapi_app.py` wire strategies if rule sets are named | condition becomes `mode == "live" and strategy_ids` |
| Config | `rule_sets` field and env var | remove. A leftover `TRADEX_RULE_SETS` would then be ignored silently |
| Chat agent (in app, `CHAT_TOOL_SPECS`) and `POST /api/mcp` | `brain_list_runs`, `brain_get_run`, `rule_set_list`, `rule_set_get` | remove the tools; no brain text found in the system prompt |
| Stdio MCP server (`tradex-agent`) | the four above plus `rule_set_save`, `rule_set_validate` | remove. These two are the only `MCP_ONLY` members, so that mechanism is then dead |
| Trading-status / safety surface | promotion read for `ruleset:` ids from the brain store | remove only that branch; keep the session-store `promotion_status` |
| API app | brain router, 9 `/api/brain/*` paths, 26 schemas used by nothing else | remove router, regenerate contracts |
| UI shell | route, nav item, API functions, i18n | remove |
| Intraday Edge | no import of a brain module found | none. Its screener shares selector code, see section 3 |
| Strategy engine (plain `TRADEX_STRATEGY_IDS`) | none; `is_promotable` is called only by the rule-set loader | none |

## 3. Shared pieces and the line

The line: brain is whatever reads or writes a `RuleSet`, a rule-set file or `brain.sqlite`. The strategy engine, `BacktestEngine`, `protective_request`, square-off and `bracket_breakout` are strategy/backtest and stay.

Keep:
- `domain/selector.py` and `market_data/intraday_selector.py`: `lake_query.py` imports `build_intraday_feature_ctes` for the screener.
- `strategy/core/square_off.py`: used by `application/backtest_runs.py`.
- `analytics/_round_trips.py`: `round_trips_from_fills` is used by the chat agent backtest and others.
- `analytics/research_validity.py`: used by `walk_forward`.

`BarRollup` and `rule_gate` have no user outside the brain and are in the delete list. `RuleSet` types too.

Owner decides (recommendation: keep all in this pass):
1. Validation report and promotion surface: `analytics/validation_report.py` (434), `execution/validation_report_store.py` (496), the startup store wiring, the safety surface, `replay/validation.py`, `safety_report_store.py`. The only production writers found are `brain_validate` and `brain_final`, so afterwards every strategy reads `not_evaluated`. If `validation_report.py` is deleted, `replay/drivers.py` must import from `_round_trips` first.
2. `replay/walk_forward.py` (838) and `optimization.py`: backtest tools whose production callers are all brain or `validation.py`.
3. Brain-only functions left inside the kept selector modules (`load_prior_day_stats`, `build_candidates_from_bars`, `select_daily_watchlists`, `rank_intraday_candidates`, `SelectorSpec`): trim or leave. Trimming also touches selector tests, including `trading/tests/parity/test_selector_parity.py`.
4. Leftover `TRADEX_RULE_SETS`: ignore, or refuse boot with one clear message.
5. Existing `brain.sqlite` data: keep on disk (recommended) or archive.

## 4. Data and state

- `<runtime dir>/brain/brain.sqlite`: tables `brain_run`, `brain_version`, `brain_cycle`, `brain_proposal`, `brain_trial`, `brain_job`, `tradex_validation_report`. Readers: brain route, brain tools, brain CLI, `safety.py`, rule-set loader. All go.
- A table named `tradex_validation_report` also lives in the session persistence DB. That one is not brain.
- `<runtime dir>/brain/rule_sets/`: does not exist in this checkout's `runtime/`, so no saved rule-set files here.
- Present: `brain.sqlite`, `-shm`, `-wal`, `brain.sqlite.worker.lock` (contents not read). Do not delete them as part of the code change.
- Not checked: whether a `tradex-brain worker` process is running; `TRADEX_RUNTIME_DIR` override.

## 5. Removal order

Run tests in the main checkout: the editable venv does not exercise worktree source.

0. Owner checks `TRADEX_RULE_SETS` is unset in `.env.local` and the launchd service, and stops any `tradex-brain` worker. Take a baseline test run.
1. UI: route, nav, `components/brain`, `BrainLab`, `lib/brain.ts`, `api.ts` block, i18n, brain frontend tests; fix `Navigation.test`. Proof: vitest, `tsc`, lint. About 4,200 lines.
2. Tools: schemas, server, bridge, `brain_tools.py`, `MCP_ONLY` mechanism; edit the four agent tests; delete `test_brain_tools`. Proof: `interfaces/tests`. About 550 lines.
3. API, CLI, research loop: brain route and its tests, router registration, regenerate contracts, `tradex-brain` script (reinstall the editable package), `brain_cli/reviewer/runs/validate`, `replay/brain*`, brain ledger and jobs, diagnostics, and their tests. Also delete or trim in this step the tests that import these: `application/test_rule_set_strategy`, `runtime/test_boot_rule_sets`, `interfaces/tests/agent/test_brain_selector_run`. Proof: schema snapshot test, replay, execution, domain, analytics, interfaces.
4. Boot and live: cli, app factory, startup, config, safety branch, loader, `bar_rollup`, rule-set files and strategy, `read_only`, `rule_gate`, domain `rule_set`/`regime`, `market_data/regime`, their tests, the gated test case and the fake config. Proof: runtime, config, strategy, replay, `trading/tests` (safety route and wiring, CLI serve), and a paper boot.
5. Docs: `CLAUDE.md` section, brain plans and specs.
6. Separate change after the owner answers section 3.

Tests deleted with each step are those listed in 1a for the modules in that step.

## 6. Risks

- Live loses rule-set trading, the 1m to 5m/15m roll-up in front of it, and selector watchlist trading.
- Live loses its only report-gated start. Plain strategy ids are not gated by reports today, so nothing changes for them.
- Nothing in production would write validation reports any more.
- Chat agent loses 4 tools in app, 6 over stdio.
- Intraday Edge: no loss found, provided the two selector modules stay.
- If `TRADEX_RULE_SETS` is still set, paper silently stops trading those rule sets, and live would need `TRADEX_STRATEGY_IDS`.

## Not verified
`.env*` files (including `.env.example`), the launchd plist, running processes, `brain.sqlite` contents, the three README/architecture docs, and any test result.
