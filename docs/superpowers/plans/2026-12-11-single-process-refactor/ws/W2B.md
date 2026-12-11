# W2B — Incremental indicators (wave 2b)

Sources, in precedence order: `corrections.md` Part 2 > Part 1 > master plan §5/§0.3/§0.4 > `verify/exec-strategy-analytics.md`. D7–D11 accepted. This brief overrides master §5 W2B wherever they differ (gate rewritten, R9).

## Wave / gate / merge order / live trading

- **Wave:** 2b, parallel with W2C and W2D. Consumes W2A (wave 2a finished first).
- **Merge order:** W2D, **W2B**, W2C. W2C must land after W2B in the merge because the strategy indicator call sites are W2C files (Part 1, Indicator contract row; `verify/exec-strategy-analytics.md` "Cross-ownership").
- **Gate (rewritten, R9 — replaces master §5 T1/T2 wording and §4 wave-2b gate):** every indicator *used by a registered strategy, a `StrategySpec` condition, or the chart default set* has an incremental form whose fold equals its golden fixture; all other registered indicators stay batch behind the same protocol through a bounded-window adapter; the four hard indicators are adapter-only. Plus (§4 as amended R8/R9): `test_every_configured_limit_reaches_risk_manager` green at the wave merge (INT wires callers — see W2D brief; W2B does not own those files).
- **Live trading (R6/D7):** L0 through wave 2b — live strategy orders allowed only at a tagged wave boundary, after the gate and the owner's out-of-sandbox run. Live through the Node desk allowed after wave 1's gate. No live order may be taken from an untagged 2b branch.

## Files (from `file-manifest.csv`, computed 2026-12-11; 316 rows where W2B is an owner)

All 316 rows have W2B as **first** owner. Later owners on the `analytics/src` files are W3E then W4C (57 files; waves `2b 6 4a`) — neither runs in 2b, so no same-wave conflict.

| Group | Count | Actions |
|---|---|---|
| `analytics/pyproject.toml` | 1 | modify |
| `analytics/src/tradex_analytics/**` | 134 | modify 43, delete 91 (90 files under `goldens/` + `sensitivity.py`) |
| `analytics/tests/**` | 14 | modify 13, delete 1 (`test_sensitivity.py`) |
| `trading/tests/analytics/**` | 167 | modify |
| **Total** | **316** | **modify 224, delete 92** |

In-scope source files (modify): `__init__.py`, `_math.py`, `_round_trips.py` (see T7), `band_overlays.py`, `breadth.py`, `cache.py`, `engine.py`, `footprint.py`, `incremental.py`, `indicator_specs.py`, `indicators.py`, `ma_vol.py`, `median_study.py`, `orderflow.py`, `oscillators/{oscillators_range_a,oscillators_range_b,oscillators_strength,oscillators_trend}.py`, `probability.py`, `profiles.py`, `py.typed`, `registry.py`, `reports.py`, `research_validity.py`, `runtime.py`, `screening.py`, `seasonality.py`, `studies/{studies_complex,studies_signals,studies_simple,studies_trend}.py`, `trade_metrics.py`, `transforms.py`, `validation_report.py`, `views.py`, `volatility/{volatility,volatility_bands,volatility_chop,volatility_stops}.py`, `volume/{volume_flow,volume_indices,volume_profile,volume_simple}.py`. Delete: `goldens/*.json` (90, no reader — parity tests read `trading/tests/analytics/goldens/`), `sensitivity.py` (+ its test).

- **NEW_DIRS:** none. (`analytics/src/tradex_analytics/options/` is W4C in 4a; `analytics/research/` is W3E in wave 6 per D8.)
- **Co-owners (later waves only):** W3E (wave 6), W4C (4a) on 57 `analytics` files; W5C does not exist (D9) — `trading/tests/analytics/**` stays put.
- **Out of scope / foreign importers that break if paths move:** `strategy/core/{engine,scanner,spec_validator}.py`, `replay/backtest.py`, `interfaces/routes/{chart,stream_indicators}.py` — see Shims. Never edit a test you do not own (corrections, "What 'no overlap' means now"); list breakage in the hand-off.

## Consumes / Produces

**Consumes:** `Candle` (W2A, incl. `Candle.closed`, `Candle.session_date`); `IndicatorValue` — must be defined in W2A (Part 1 contract row: "defined nowhere" today, `verify/exec-strategy-analytics.md` contract table). Values stay **`float`** (R9 exemption; the `Decimal` rule covers money and prices only). Multi-output indicators (e.g. `bollinger` returning `dict[str, list]`, marker columns) must fit whatever `IndicatorValue` W2A declares — if it cannot, that is an OPEN item to the integrator before T2, not a local redesign.

**Produces (exact names, master §5 + contract corrections):**
- `Indicator` protocol: `warmup: int`, `update(c: Candle) -> IndicatorValue | None`, `snapshot() -> bytes`, `restore(state: bytes) -> None` — replacing/extending today's `StatefulIndicator` (`incremental.py:38`, `update(value: float)`, no snapshot).
- `build_indicator(spec) -> Indicator` and `fold(indicator, candles) -> list[IndicatorValue | None]` in the analytics package. **Signature caveat (OPEN, see disposition):** today's `IndicatorSpec` (`indicators.py:883`) carries defaults, not bound params; the registry resolves params via `_resolve_indicator_params` (`indicators.py:952`). `build_indicator` therefore needs resolved params (bound-spec type or `(spec, params)`). Do not start T2 until the integrator confirms the form.
- One `IndicatorSpec`: the `indicators.py:883` shape survives, relocated into `registry.py`; the `registry.py:27` class, its `ParamSpec` (`:19`) and `register_indicator` decorator (`:153`) are deleted (test-only shape; `tests/test_unique_toplevel_names.py` allow-list entry for the duplicate is INT's to drop).

## Tasks

Acceptance for each task is §0.3/0008/0009 card acceptance where cited; otherwise the named test/gate below. Master §0.3 adds no W2B row; §0.4's two-speed rule extends W2B's fold-equals-batch test to W3E/W1E in wave 6 (not this wave).

- **T1 — Freeze the surface and build the equivalence harness for the required set only (R9).** Determine the required set from evidence, not the catalogue: indicators imported/called by registered extension strategies, named in any `StrategySpec`/`Condition`, and the chart default set. No named test in the plan — **gate:** the lead adds one harness test (fold of `build_indicator` vs the golden fixture per plot key, with the goldens' name mapping as in `test_golden_parity.py:232`) inside `trading/tests/analytics/`, and the required-set list is recorded in the hand-off. Registry catalogue must stay stable: regression gate `test_indicator_catalogue_stable` (102 ids, `analytics/tests/data/indicator_catalogue.json`).
- **T2 — Incremental forms for the required set; bounded-window adapter for the rest (R9).** Adapt the 5 existing streaming ids (`sma`, `ema`, `rsi`, `bollinger`, `macd` — `incremental.py`, wired at `views.py:75-81`; note `StreamingEMA` is *not* what the registry computes, `StreamingSmaSeededEma` is) to the `Candle` protocol; implement straightforward recursive/bounded forms for required indicators among the ~90 batch-only (verify list, `exec-strategy-analytics.md` lines 71–88); every non-required indicator gets the bounded-window adapter behind the same protocol (cf. `stream_indicators.py:439` pattern — bounded window + batch `compute_indicator`). **Hard four are adapter-only, never incremental:** `williams-fractals` (value written `periods` bars late), `ichimoku` (lagging/leading spans), `seasonality` (whole-history table, all-`None` plot — exclude from harness), `rsi-divergence` (pivots confirmed late; placement unverified — verify before classifying). Conditional three (`dpo` centered, `twap`/`cpr`/`range-analysis` session inference) must be classified per-indicator before any incremental claim. No named test in the plan — **gate:** T1 harness green for the required set; adapter equality (adapter output == batch output) for every non-required id the harness samples.
- **T3 — Snapshot/restore mid-series (master T3).** No named test — **gate:** property test (own `trading/tests/analytics/` file, lead-named in the red step): snapshot at k, restore, tail equals uninterrupted fold. Applies to every incremental form produced in T2.
- **T4 — Session-start helper dedup (verify: `ma_vol.py:46` vs `studies_complex.py:268`).** One helper in `_math.py`; `twap`/`cpr`/`range-analysis` session starts then need W2A `Candle.session_date` and equality with their goldens re-proven. No named test — **gate:** golden equality re-run for the three ids after the switch; if equality fails, keep the adapter form and report (do not silently change values).
- **T5 — Delete dead data/code (Part 1 "Dead code confirmed", after a fresh grep).** Delete `analytics/src/tradex_analytics/goldens/**` (90 stale files, 0 readers) and `sensitivity.py` + `analytics/tests/test_sensitivity.py` (only importer is its own test). No named test — **gate:** grep shows 0 non-test importers/readers; `test_sensitivity` deletion is the visible diff.
- **T6 — Five no-production-importer modules: `breadth.py`, `footprint.py`, `orderflow.py`, `volume/volume_profile.py`, `volatility/volatility.py`.** Verify says delete or mark test-only; **no Part 2 decision records which** — OPEN (see disposition). Until ruled: leave in place, do not convert to incremental, do not delete. No named test — **gate:** integrator ruling recorded in hand-off.
- **T7 — `_round_trips.py` leaves analytics (verify Exceptions; W2A produces `tradex_domain.trades.Trade` + `pair_round_trips`).** W2A (2a) creates the domain function; W2B repoints its own importers (`trade_metrics.py`, `validation_report.py`) and then removes the analytics copy. Foreign importers (`interfaces/agent/tools.py:14`, `replay/backtest.py:21`, `replay/validation.py:48`) are repointed by their owners — leave the shim (below). No named test — **gate:** package property tests in W2A T2 (`pair_round_trips` conserves quantity/PnL net of fees) pass against the domain function; two pairing functions must not both survive past the 2b merge.
- **T8 — Version-keyed recompute path: deferred (master T4).** Deleting `cache.py:78` / `views.py:102-183` breaks `strategy/core/engine.py:30,817` and `replay/backtest.py:1228` (`AnalyticsRuntime`) — it can only happen after W3A. No named test — **gate:** marker test in `trading/tests/analytics/` asserting the old path's behaviour is still reachable, removed by W3A when T4 executes there. Do not delete in 2b.

## Shims (corrections Part 2 shim rule)

- **Frozen import paths through wave 2b** (verify cross-ownership): `tradex_analytics.indicators.get_indicator_spec`, `tradex_analytics.indicators.compute_indicator`, `tradex_analytics.engine.AnalyticsEngine`, `tradex_analytics.runtime.AnalyticsRuntime`. If `IndicatorSpec` relocates to `registry.py`, leave a re-export at the old `indicators.py` name until W2C (same-wave merge after W2B) and W3A repoint; list each shim in the hand-off. INT deletes shims when the last use is gone, at the latest at the 4c merge.
- `_round_trips` (T7): re-export shim at `tradex_analytics._round_trips` for `agent/tools.py`, `replay/backtest.py`, `replay/validation.py` until their owners switch to `tradex_domain.trades`.
- No shim for the 90 `goldens/` files: verified 0 readers.
- `tests/test_unique_toplevel_names.py:23` currently allow-lists the duplicate `IndicatorSpec` — INT-owned guard file; report in hand-off, do not edit.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §B exec "Indicators": williams-fractals/ichimoku/seasonality cannot equal golden with one emit per candle; wave-2b gate unmeetable | **Fixed R9** — required-set-only gate; hard four adapter-only |
| §B exec contract: `IndicatorValue` undefined; values `float` vs Decimal rule; multi-output shapes | **Fixed R9** (float exemption) + Part 1 contract row (W2A defines `IndicatorValue`). Multi-output fit: **OPEN** — needed resolution: W2A confirms the type covers `dict[str, list]`/marker outputs before T2 |
| §B exec contract: `build_indicator(spec)` needs resolved params | **OPEN** — needed resolution: integrator confirms `(spec, params)` vs bound-spec before T2 |
| §B exec "Cross-ownership": freeze four import paths through 2b; T4 breaks `engine.py:30,817`, `backtest.py:1228` | **Fixed** — freeze listed under Shims; T4 deferred past W3A (T8 above) |
| §B exec Exceptions: `_round_trips.py` must move to domain; manifest `modify` would leave two pairing functions | **Fixed** C-contract/verify fate — W2A creates, W2B deletes (T7) |
| §B exec Exceptions: five analytics modules, no production importer; `sensitivity.py` delete-vs-modify | `sensitivity.py`: **Fixed** (Part 1 dead-code list + manifest delete, T5). Five modules: **OPEN** — needed resolution: owner ruling delete vs test-only (T6) |
| §B exec Exceptions: surviving `IndicatorSpec` is `indicators.py:883`, not `registry.py:27` | **Fixed** — adopted in Produces/T1 |
| §C6: wave-2b gate cannot be met as written | **Fixed R9** |
| §F: "W2B for all 102 indicators … convert ~8, delete five modules, leave rest batch" | **Fixed R9** for scope (required set + adapters); the five-module deletion part is **OPEN** per T6 row above |
| §B runtime-replay: `runtime` may not import `analytics` (pipeline composition) | Not W2B's file — **Deferred** to W3A/R7 (`application` pipeline + INT contract edits at 3b). W2B only guarantees the frozen paths above |
| §A design §8 property tests (aggregator tick-split, cash, idempotent re-apply, bracket geometry) | None are W2B's — assigned W3B T5 / W1A / W2C (Part 2 R10). No W2B row |

## Handoff checklist (master §2)

- [ ] `check_ownership.py W2B <base-commit>` clean; worktree venv assertion passed before first test run (editable-install trap, §2).
- [ ] Every shim listed (frozen paths, `_round_trips` re-export) with its foreign importer(s); every foreign test this change breaks listed with reason — test files not owned are **not** edited.
- [ ] `.venv/bin/lint-imports` 0 violations; `ruff_ratchet.py` + `mypy_ratchet.py` not above baseline.
- [ ] `pytest <owned analytics tests> tests/golden -q -m "not live"` green; T1 harness + T3 property gate results recorded; required-set list attached.
- [ ] Fresh reviewer (`requesting-code-review`) read the diff against this brief's Produces block.
- [ ] Any golden-hash change carries a written reason + updated fixtures in the same commit (Global Constraints); none expected in 2b — values must not change.
- [ ] STOP and report if: T2 cannot make a required indicator equal its golden incrementally (report it, keep adapter, do not edit the golden); `IndicatorValue`/param signature OPEN items are unresolved; a task needs a file W2C/W2D own in this wave.
