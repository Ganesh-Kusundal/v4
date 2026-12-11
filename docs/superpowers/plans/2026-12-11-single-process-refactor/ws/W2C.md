# W2C — Typed bracket in strategies (wave 2b)

Sources, in precedence order: `corrections.md` Part 2 > Part 1 (C3, C4, D3) > master plan §5/§0.3/§0.5 > `verify/exec-strategy-analytics.md`. D7–D11 accepted.

## Wave / gate / merge order / live trading

- **Wave:** 2b, parallel with W2B and W2D. Consumes W2A (2a) and, at merge, W2B's indicator surface.
- **Merge order:** W2D, W2B, **W2C last** — W2C adopts W2B's incremental indicators (T6 below), so its adoption edits must not be written against the pre-W2B surface.
- **Gate (rewritten, R9, §4 wave-2b row):** required-set indicators incremental-and-equal (W2B's gate, not re-proven here) **and** `test_every_configured_limit_reaches_risk_manager` (R8, INT-wired at merge). W2C additionally: `protective_request()` reads the typed `Signal.bracket` with the pair rule intact, no strategy's behaviour changes except a listed reason.
- **Live trading (R6/D7):** live through wave 2b only at a tagged wave boundary after the gate + owner's out-of-sandbox run; core live yes at gate, Node desk live yes after wave 1. No new stops may reach live in 2b (D3).

## Files (from `file-manifest.csv`, computed 2026-12-11; 82 rows where W2C is an owner)

All 82 rows have W2C as first owner; all are `modify`. Later owner on 48 files: W5B (wave 5).

| Group | Count | Actions |
|---|---|---|
| `strategy/pyproject.toml` | 1 | modify |
| `strategy/src/tradex_strategy/**` | 38 | modify |
| `strategy/tests/**` | 9 | modify |
| `trading/tests/strategy/**` | 34 | modify |
| **Total** | **82** | **modify 82, move 0, delete 0** |

Source files include: `core/brackets.py`, `core/signal_builder.py`, `core/engine.py`, `core/scanner.py`, `core/spec_validator.py`, `core/sizing.py`, `core/definitions.py`, `registry.py`, `extensions/strategies/*.py` (10 strategies: `bollinger_breakout`, `bracket_breakout`, `ema_ribbon_pullback`, `macd_cross`, `mean_reversion`, `multi_symbol_sma_cross`, `regime_filtered_supertrend`, `rsi_reversal`, `sma_cross`, `supertrend_flip`, plus `study_base.py`), `extensions/scanners/{momentum,nifty500_technical,pullback}.py`.

- **NEW_DIRS:** none.
- **Co-owners:** W5B (wave 5) on `strategy/src/**` + `strategy/tests/**` + `pyproject.toml` (48 files). No same-wave co-owner.
- **Known manifest/verify hygiene (not a 2b task unless touched):** drop the unused `tradex-market-data` dependency in `strategy/pyproject.toml:14` (verify Exceptions — imports census says only `tradex_domain` + `tradex_analytics`; confirm with a grep before touching, INT owns `uv.lock`); `trading/tests/strategy/test_registry.py` target-collision note applies only if a move is ever proposed — D9 drops test moves, so nothing to do.
- **Out of ownership, needed but not W2C's:** `domain/strategy.py` (`Signal`, `StrategyContext` — W2A), `runtime/startup.py:63,919-925` (`get_strategy` caller — W3A), `runtime/environments.py:60` (`_SIMPLE_REGISTRY` user — W3A), `interfaces/routes/chart.py` + `agent/tools.py` registries (W4A/W1E). See Shims; never edit foreign tests.

## Consumes / Produces

**Consumes:** `Bracket(stop: Price, target: Price, trail: Price | None)` and `Signal.bracket`/`Signal.strategy_id`/`Signal.candle_ts` from W2A T1 (C3: stop/target are a **pair** — `strategy/core/brackets.py:164-168`, `domain/execution.py:126-130` — and prices are `Price`, not `Decimal | None`; a lone leg stays invalid); W2A T5 `ScreenSpec` shape (unchanged assumed — confirm before T4); W2B's frozen indicator paths + incremental forms (merge-order dependency).

**Produces:**
- `protective_request()` reading `Signal.bracket` instead of `signal.metadata['stop_loss_price'/'target_price']` (`brackets.py:47-48,100-101` today), same signature family `protective_request(*, signal, entry, quantity, …)` (`brackets.py:120`).
- Declaration sites: strategies that declare levels today emit the typed `bracket`; `signal_builder.py:23-24` is the writer to convert.
- `StrategyDefinition` for every strategy the chart and agent offer (T3); `all_definitions()` (`extensions/__init__.py:45`) is the survivor name→definition lookup (verify Merges).
- `ScannerEngine` evaluating `ScreenSpec` with Top-N by score (T4); per-strategy attributed position view (T5).

## Tasks

- **T1 — `protective_request()` reads `Signal.bracket` (master T1).** Test: `test_protective_request_uses_bracket`. Keep the §2/§8 geometry rules (CLAUDE.md): pair required, geometry checked against actual fill price, lone leg dropped loudly, never infer a level. Property test for bracket geometry is assigned here by Part 2 R10 — no named test in the plan — **gate:** lead-named property test in `trading/tests/strategy/` (valid pair passes at fill price; lone/inverted leg degrades to unprotected, never raises mid-run).
- **T2 — Emit typed bracket only where strategies declare levels today (master T2 as corrected by C4/D3).** Exactly **1 of 10** strategies declares a stop today (`bracket_breakout.py:226,269-270`). The other nine keep today's behaviour — **D3 (accepted): no new stops in 2b**; adding one later is per-strategy with its own backtest. No named test — **gate:** one table-driven fixture per strategy (lead-named) asserting emitted signals: bracket present iff it was present via metadata before, all other signal fields unchanged.
- **T3 — `StrategyDefinition` for every offered strategy (master T3, Part 1 "Tasks removed or moved").** Only `sma_cross` has one today; routes consume definitions in W4A (chart's duplicate `_STRATEGY_FACTORIES` at `routes/chart.py:152` vs `agent/tools.py:207` is closed there, not here). No named test — **gate:** lead-named consistency test that every name offered by chart/agent paths resolves via `all_definitions()` in `trading/tests/strategy/`; route-side adoption is W4A's task.
- **T4 — `ScannerEngine` evaluates `ScreenSpec`; Top N by score, stable tie-break (§0.3, T08 core).** Test: `test_top_n_is_by_score_not_name` (exact name per §0.3 proof column). Cross-wave note: W1E T8 (wave 1) matches a tie-break this task changes in 2b — list the affected W1E test in the hand-off for the integrator; do not edit it.
- **T5 — Attributed ownership (§0.3, T09).** Test: `test_two_strategies_one_symbol_see_own_position` (exact name per §0.3). Attribution exists on `Position.strategy_id` (`execution/position_accountant.py:103,207`); views are built in `core/views.py:63-86` from what runtime hands in. **Pre-check required:** verify whether `runtime/startup.py` must change (verify: "not verified") — if it must, STOP and report the foreign file; do not work around it. Unowned fills go to none.
- **T6 — Adopt W2B incremental indicators; remove private copies' divergence only where proven equal.** Six strategies call batch functions directly: `bollinger_breakout.py:11`, `macd_cross.py:11`, `supertrend_flip.py:11`, `rsi_reversal.py:12`, `regime_filtered_supertrend.py:26`, `ema_ribbon_pullback.py:13`. Two carry private copies that differ from the registry *on purpose*: RSI in `mean_reversion.py:145`, ATR in `bracket_breakout.py:233`. W2B lands first (merge order); W2C adopts. No named test — **gate:** per-strategy golden-day/journal-hash equality before/after adoption (lead-named test in `trading/tests/strategy/`); a private copy that cannot be proven equal stays private and is reported with the numeric difference — do not silently change a strategy's signal. `scanner.py:259,351` and `spec_validator.py:7` call `get_indicator_spec`/`AnalyticsEngine` — frozen paths (W2B brief) must keep resolving.
- **T7 — Generic `RuleStrategy` over a declarative `StrategySpec` (§0.5): DEFERRED to wave 6 by D8.** Not executed in 2b. Its named acceptance test for wave 6: `test_rule_strategy_equals_sma_cross_on_golden_day`. `PlanSpec` shape itself stays W2A T6 in 2a (D8).
- **Removed from W2C — master §0.3 "T6 delete `StrategyContext.positions`/`balance`"** edits `domain/strategy.py`, which W2C does not own. **Fixed by moving it to W2A T7** (Part 2, "Numbering and names fixed"). W2C consumes the result; if fields are unread, W2A's deletion is the proof. No W2C task, no W2C test.

## Shims (corrections Part 2 shim rule)

- **Metadata price keys (transition):** W2A keeps old `metadata` price keys readable for one wave with a deprecation test (master W2A Produces). W2C's `protective_request` must prefer `Signal.bracket`; any fallback read of `metadata['stop_loss_price'/'target_price']` during 2b is a listed shim — its removal belongs to the wave that owns the last writer (`signal_builder`), integrator deletes by 4c at latest. List every such fallback in the hand-off.
- **Registry names:** `signal_builder.py:35 StrategyRegistry` (name→instance, used by 5 extension modules + `startup.py:925`) and `registry.py:16` (id→`StrategyRuntime`) do different jobs — do **not** delete either in 2b on the mistaken belief they duplicate. Keep `register_strategy`/`get_strategy` (`signal_builder.py:52,56`) importable; W3A repoints `startup.py`/`environments.py:60`. Survivor for name lookup is `all_definitions`.
- **`Bracket` construction sites outside W2C:** `application/orders.py:197,254` already builds/submits brackets (`build_bracket_request`/`submit_bracket_order`, verify runtime-replay) — reuse, do not write a second path (that instruction binds W4B's desk; W2C must not fork a third). `replay/backtest.py:81 _OpenBracket` is W3A's.
- INT deletes every shim when its last outside-owner use is gone, at latest at the 4c merge.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §B exec contract: `Bracket.target: Decimal \| None` contradicts pair rule; levels are `Price`; only 1/10 strategies declares levels | **Fixed C3/C4 + D3** — pair of `Price`; typed bracket only where declared (T1/T2) |
| §A §8: property test for stop/target geometry — none | **Fixed R10** — assigned to W2C (T1 gate) |
| §B exec Merges: two `StrategyRegistry` classes do different jobs; four more name→strategy tables unlisted; survivor `all_definitions` | **Fixed in part** — survivor named (T3); the two registry classes are explicitly not duplicates (Shims). Closing `chart.py:152`/`tools.py:207` duplicates is W4A's — **Deferred** to 4a |
| §B exec Cross: W2B↔W2C indicator call sites + private RSI/ATR copies in `strategy/`; freeze four import paths | **Fixed** — merge order W2B→W2C + T6 adoption gate; freeze owned by W2B brief |
| §B exec Cross: W2C T6 edits `domain/strategy.py` (not owned); T5 may need `runtime/startup.py` (unverified); `environments.py:60`/`startup get_strategy` are W3A's | T6: **Fixed** — moved to W2A T7. T5 startup need: **OPEN** — needed resolution: T5 pre-check confirms; if needed, integrator re-homes that hunk to W3A. Registry callers: **Deferred** to W3A with shims kept |
| §B domain E3/C3: `Signal.strategy_id` is a third carrier (`resolve_strategy_id` reads request id, else tag before `@`, `risk_budget.py:77`) | **OPEN** — needed resolution: W2A/T5 state the precedence (typed field vs request vs tag) in the hand-off; test `test_two_strategies_one_symbol_see_own_position` must cover the fallback or the fallback is removed by its owner |
| §C3: task assigned to a file the workstream does not own (W2C T6 → `domain/strategy.py`) | **Fixed** — moved to W2A T7 (Part 2 numbering) |
| §C5: same-wave dependency W2B→W2C omitted from graph | **Fixed** — §4 merge order W2D, W2B, W2C (T6) |
| §B runtime-replay: `application/orders.py:197,254` brackets — "reuse, do not write a second path" not in W4B | Not a W2C task — **Deferred** to W4B (recorded under Shims so W2C does not fork a path) |
| §F/§0.5: `RuleStrategy` (W2C T7) is new product | **Deferred D8** — wave 6 (see T7) |
| §B exec Merges sizing: two construction sites (`sizing.py` survivor; duplication is the wirings) | **Deferred** to W3A T10 — W2C does not touch sizer wiring in 2b |

## Handoff checklist (master §2)

- [ ] `check_ownership.py W2C <base-commit>` clean; worktree venv assertion passed before first test run.
- [ ] Shims listed with foreign importers (metadata fallback, registry names kept, frozen indicator paths); foreign tests broken by this change listed with reason — none edited.
- [ ] `.venv/bin/lint-imports` 0 violations; ruff + mypy ratchets not above baseline.
- [ ] `pytest <owned strategy tests> tests/golden -q -m "not live"` green, incl. `test_protective_request_uses_bracket`, `test_top_n_is_by_score_not_name`, `test_two_strategies_one_symbol_see_own_position`, and the T1 property + T6 adoption gates.
- [ ] Per-strategy behaviour table (T2 fixture) attached: nine strategies byte-identical signals, one typed-bracket strategy unchanged in values.
- [ ] Fresh reviewer read the diff against this brief's Produces block.
- [ ] STOP and report if: T5 needs `runtime/startup.py`; a private RSI/ATR copy cannot be proven equal yet a caller forces adoption; `Signal.strategy_id` precedence (OPEN above) is unresolved; a golden hash changes without a listed reason.
