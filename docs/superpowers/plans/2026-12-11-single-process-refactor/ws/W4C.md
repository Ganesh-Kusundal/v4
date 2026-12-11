# W4C — Options math in Python (wave 4a)

> Consolidated brief. Sources merged: master plan §5 (W4C block), §0.4 (W6A row consuming W4C), §0.5, §2, §3, §4; `corrections.md` Part 1 and Part 2 (**Part 2 wins**); `review.md` §A/§B/§C/§D/§F; `verify/node-backend.md` (port inventory B: items 11–13), `verify/routes-node.md` (options #91–99), `verify/routes-python.md` (`/option-chain`, `/future-chain` routes), `verify/frontend.md` (`lib/options.ts` browser math that moves here/W4E); `file-manifest.csv` (counts derived with python3). Invents no formula, route, tolerance or test name.

## Wave / gate / merge order / live trading

- **Wave:** 4a, parallel with W4A/W4B/W4D. Depends on W2B (incremental indicators, 2b) per master §4 graph (`W2B → W4C`).
- **Merge order (R2–R4):** **W4C first**, then W4B, W4D, W4A. Because W4C merges first, its math exists before W4A T7 writes the `/options/*` routes that call it ("W4C T2 options routes … Written by W4A T7 after W4C and W4B merge"). W4C owns **no route files** (analytics only — review §C3) and creates none.
- **Gate to leave 4a (R9):** options outputs equal the **end-of-wave-1** `options.json` fixture (C11 capture timing applies to all W0 fixtures used at 4a); property tests hold (below). Fee labelling (`fee_schedule: unverified` until T13, no waiting) binds desk/backtest results, not pure option maths, but **no 4a work waits on T13** (R9).
- **Live trading (R6):** 4a row — core live **yes at a tag**, Node desk **paper-only until 4c**. W4C maths is read-side computation (prices/Greeks/payoffs/surfaces); it places no orders and has no live-trading effect of its own. Any future order path through options maths is wave 6 (W6A derivatives sub-plan consumes "options math from W4C", §0.4).

## Files (manifest counts, grouped by dir; co-owners)

57 manifest rows list W4C; **all 57 are `modify`**, all co-owned `W2B → W3E → W4C`, waves `2b 6 4a` (W3E is wave 6 per D8 and has not run yet):

| Directory | Rows | Final action | Co-owners |
|---|---|---|---|
| `analytics/` (root file) | 1 (`analytics/pyproject.toml`) | modify ×1 | W2B → W3E → **W4C** |
| `analytics/src/tradex_analytics/` | 43 (incl. subdirs `oscillators/` ×4, `studies/` ×4, `volatility/` ×4, `volume/` ×4, plus 27 top-level modules) | modify ×43 | W2B → W3E → **W4C** |
| `analytics/tests/` | 12 test files | modify ×12 | W2B → W3E → **W4C** |
| `analytics/tests/data/` | 1 (`indicator_catalogue.json`) | modify ×1 | W2B → W3E → **W4C** |

**NEW_DIRS grant (`check_ownership.py`):** `W4C: ["analytics/src/tradex_analytics/options"]` — W4C creates `analytics/src/tradex_analytics/options/` (master §5 W4C: "create `analytics/src/tradex_analytics/options/`"). It does not exist today; **no Black–Scholes exists in Python today** (corrections Part 1, W4C T2 row; `verify/node-backend.md` item 11: Python today = none). The only existing Python options surface is the chain route `interfaces/.../routes/market_data.py:165` (`OptionChainResponse`) and `:216` futures — route files owned by W1E/W4A, not W4C.

Scope discipline inside the 57 rows: W4C is last owner in the manifest's order, so `check_ownership.py` permits editing any of the 57 — but its **tasks** touch only (a) the new `options/` package, (b) the export wiring needed for (a) (`analytics/src/tradex_analytics/__init__.py` and/or `pyproject.toml` if the package must be declared), and (c) new tests for (a) under `analytics/tests/` (owned dir) or inside `options/`. The other ~40 indicator/study modules are W2B's completed 2b work and W3E's wave-6 surface; W4C does not modify them in 4a. Two manifest rows need care: `analytics/src/tradex_analytics/screening.py` and `analytics/tests/test_screening.py` are deleted by **L0.6** (master §0.1: `git rm` before wave 0), yet the CSV still lists them `modify, W2B W3E W4C` — W4C must not resurrect or edit them (see disposition, review §B exec-strategy-analytics "Exceptions").

## Consumes / Produces

**Consumes:** `options.json` fixture (Black–Scholes functions over a fixed input table captured from TypeScript `bsmPriceAndGreeks`/`analyzeOptionsPayoff`, W0 T3 as re-timed by C11 to end of wave 1); Node source of truth `vibe-trading/backend/services/optionsMath.ts` (`bsmPriceAndGreeks :27`, `analyzeOptionsPayoff :93`, `compareOptionsStrategies :301`, `computeVolatilitySurface :362`, `diagnoseVolatilitySurface :463`, `generateOptionsChain :721` — read-only until W4F deletes the backend at 4c, after the 4a gate); W2B analytics package state (the package W4C extends); expiry/chain *data* seams already in core — expired-contract history services move into `market_data` under W3B (3a) with core routes per W3B T10, chain rows from `routes/market_data.py:165` via W4A. Browser-side helpers that must **stop** computing in 4b (`lib/options.ts:640-645` `bidAskSpreadPct`, `:474-483` strike rounding, `:404` `pctToFraction`; `VolSurfaceWidget` IV averaging) are W4E's removal list — W4C provides the server maths they will call, it does not edit frontend files.

**Produces** (all inside the new `analytics/src/tradex_analytics/options/` package; exact function names beyond the Node ports are **not named in any source** — the brief therefore names the ported operations, and signature naming is settled when the workstream's own red/green plan is written, not invented here):

- Black–Scholes price and Greeks (`bsmPriceAndGreeks` port, item 11).
- Payoff analysis (`analyzeOptionsPayoff` port: payoff curve, breakevens, Greeks — Node route #91).
- Strategy compare (`compareOptionsStrategies` port — Node route #92), volatility surface (`computeVolatilitySurface` — #93) and surface diagnostics (`diagnoseVolatilitySurface` — #94): corrections Part 1 **W4C T2** ("Strategy compare and volatility surface/diagnostics (3 live routes)").
- Greeks for chain rows: the existing core chain route (`/option-chain/{underlying}`) joins gateway/core chain data with W4C-computed Greeks — the **join happens in the W4A-owned route file** (item 13: "No workstream owns the route that joins them" was the gap; R2–R4 assign route-writing to W4A T7, maths to W4C). `generateOptionsChain` fabrication (item 13, ~70 lines) is **not** ported as a data source — chain rows come from broker/core data; W4C supplies only the Greek columns.

## Tasks

Numbering: master §5 T1, corrections Part 1 T2, R2–R4 route reassignment, D1 expired-contracts reflection.

- [ ] **T1 — Black–Scholes price, Greeks and payoff in Python.** Master §5 T1: "Black–Scholes price, Greeks and payoff against `options.json`. Property tests: put-call parity; delta bounds." Port `bsmPriceAndGreeks` + `analyzeOptionsPayoff` from `optionsMath.ts` (item 11, ~270 lines) into `analytics/src/tradex_analytics/options/`. Volatility/rate/dividend inputs are fixture inputs, never invented defaults (Global Constraints: invalid input rejected; nothing defaulted into a number). Exact named tests: **no named test — gate:** (a) fixture parity against end-of-wave-1 `options.json` over the fixed input table, and (b) the two named-in-prose property tests from master T1 (put-call parity; delta bounds) — master gives no exact test function names, so this brief records them as unnamed property tests, gate = both properties hold over the fixture table.
- [ ] **T2 — Strategy compare, volatility surface and surface diagnostics maths.** Corrections Part 1 W4C T2 (item 12, ~420 lines: `compareOptionsStrategies`, `computeVolatilitySurface`, `diagnoseVolatilitySurface`; Node routes #92–94, all live with frontend callers `lib/api.ts:912,918,924`). Master T1's "price, Greeks and payoff" did not name these; T2 is the correction. **Routes are not W4C's:** core `/options/*` routes for T1+T2 are written by **W4A T7** after W4C merges (R2–R4; review §C5 same-wave dep `W4C→W4A`). W4C's deliverable is the maths + its tests; W4C flags to INT the exact callables W4A T7 must wire (names settled in W4C's own plan, handed off, not invented here). Exact named test: **no named test — gate:** parity against the `optionsMath.gateway` Node test behaviour over the same inputs (surface/diagnostics outputs equal Node's over fixture inputs); route-level proof belongs to W4A T7's snapshot, not to W4C.
- [ ] **T3 — Package wiring (minimal touch of the 57 rows).** Declare/export the new `options/` package from `analytics/src/tradex_analytics/__init__.py` (and `analytics/pyproject.toml` only if packaging requires it — INT owns root `pyproject.toml`/`uv.lock`). No other analytics module changes. Exact named test: **no named test — gate:** `analytics/tests/test_package_exports.py` and `test_analytics_package_import.py` (existing W4C-owned rows) green with the new subpackage importable as `tradex_analytics.options`.
- [ ] **D1 reflection — expired contracts.** Expired contracts are a D1 **port** (Node routes #97–99). The port's home per corrections is **W3B T10** (core routes for instrument resolve, depth, fundamentals, news, expired contracts, batch quotes/history — created by W3B in 3a, registered by INT), serving data W3B moved out of the gateway; W4C consumes expired-contract data only as input rows for payoff/Greeks in T1/T2 and creates no expired-contract route or lake partition. Lake partitions for futures/options incl. expired contracts are **W6A, wave 6, own sub-plan** (§0.4) — explicitly not 4a.
- [ ] **WAVE 6 (not this wave) — §0.4/§0.5 rows:** W6A derivatives (`Instrument.underlying`, `MarketView.at(ts)` causally aligned bars, options math from W4C) is **wave 6 per D8** — W4C T1/T2 maths is built in 4a precisely so W6A consumes it later; W4C owns no W6A task now. No §0.5 (AI-tier) task touches W4C in any wave in the sources. The fast screen W3E (wave 6) also lists W4C as a later co-owner of `analytics/**` — out of scope here.

## Shims

- **General rule (Part 2):** move/rename ⇒ re-export at old path for outside importers, listed in hand-off; INT deletes when last use is gone, at latest 4c.
- W4C **moves nothing and renames nothing** — it adds a new package. Expected shims: **none**.
- One reverse obligation: W2B frozen import paths through 2b (`verify/exec-strategy-analytics.md` cross-ownership: "W2B must freeze four import paths through 2b") are W2B's; W4C must not break them. If T3 wiring requires touching an `__init__` re-export that W2B froze, W4C lists it for INT rather than silently changing its meaning.
- The Node `optionsMath.ts` stays in place until W4F (4c) — it is the fixture source until the 4a gate passes (`verify/node-backend.md` Exceptions: delete only after the 4a gate). W4C creates no Python shim for it; route compatibility during 4a is W4A T7's / R6 compat-router concern, not a maths shim.

## Review disposition

| # | Review item (source) | Disposition |
|---|---|---|
| B-node Gap 4 / item 12 | Options scope wider than W4C T1: strategy compare + vol surface/diagnostics (~420 lines, routes #92–94) not in task or fixture | Fixed Cx → **W4C T2** here (maths); fixture coverage for these three functions is **OPEN**: `options.json` per W0 T3 captured "the Black–Scholes functions" — resolution: INT confirms at the end-of-wave-1 capture (C11) whether compare/surface/diagnostics inputs+outputs are in `options.json`; if not, T2's gate is Node-test parity (as written) and INT records the addition |
| B-node Gap 4 / item 13 | No workstream creates core `/options/*` routes; W4C owns `analytics/` only (`generateOptionsChain` has no join owner) | Fixed R2–R4: routes written by **W4A T7** after W4C merges; chain-Greeks join in the W4A-owned route file |
| C3 | "W4C T2 core `/options/*` routes → W4C owns `analytics/` only" (checker would reject) | Fixed R2–R4 (same row as above) |
| C5 | Same-wave dep `W4C→W4A` (routes) omitted from graph | Fixed R2–R4 merge order (W4C first, W4A last) |
| C6 | 4a gate unmeetable as written (W0 fixtures vs C11; T13 wait) | Fixed R9 + C11 (end-of-wave-1 fixtures; no T13 wait) |
| B-exec-strategy-analytics "Exceptions" | `sensitivity.py` is "delete" in corrections but `modify` in the manifest; `_round_trips.py` must move to domain (manifest: W2B modify) | Fixed R2–R4 "Two dead manifest rules fixed": `sensitivity.py` now deletes (owner W2B, not W4C). For W4C: current CSV still lists `screening.py`/`test_screening.py`/`_round_trips.py` under `W2B W3E W4C modify` — **OPEN manifest residue:** L0.6 deletes screening before wave 0 and W2A moves pairing to domain; resolution: INT verifies the CSV rows reflect both before 4a, W4C simply never edits those files |
| B-frontend (`lib/options.ts`) | Browser opts math: spread %, strike rounding, pct↔fraction; VolSurfaceWidget averages IV in browser | Fixed by assignment: maths → W4C T1/T2 (server), browser removal → W4E (4b). W4C produces no frontend change |
| D2 | (4a error-shape/202 change while Node classifies responses) | Not W4C's: options routes don't exist in core until W4A T7 (after 4a merges), so no Node classifier depends on them in 4a — R6 paper-only rule unaffected |
| F | "W4C T2 (surface diagnostics, strategy compare): port only if used" (reviewer) | **Not changed — owner decided otherwise:** corrections Part 1 assigns W4C T2 explicitly and review §F's D1-drop-all proposal was rejected in Part 2 ("Not changed: the owner decided D1"; the three routes have live frontend callers per `routes-node.md` #92–94, i.e. used). Recorded here so the T2 scope is not re-litigated at merge |
| F (W6A) | Reviewer: remove W6A/W6B from plan | Decided D8: kept in grand plan as **wave 6**, own sub-plan — W4C's wave-6 consumption noted under Tasks, no 4a work |

## Handoff checklist (master §2)

Worktree first: `git worktree add ../wt-W4C -b refactor/W4C <base-commit>`, `uv sync --frozen`, import-path assert passes before any test run.

```bash
python docs/superpowers/plans/2026-12-11-single-process-refactor/check_ownership.py W4C <base-commit>
.venv/bin/lint-imports
.venv/bin/python scripts/ruff_ratchet.py && .venv/bin/python scripts/mypy_ratchet.py
.venv/bin/python -m pytest <owned test paths> tests/golden -q -m "not live"
```

W4C-specific hand-off:

- [ ] `check_ownership.py` passes including `NEW_DIRS` `analytics/src/tradex_analytics/options/`; list every new file and every existing file touched (expected: `__init__.py` wiring only, per T3).
- [ ] List shims (expected: none) and any broken test in files W4C does not own (e.g. stale `tests/golden` fixture paths), with reason — never edit them.
- [ ] Hand INT the exact callable names/signatures of T1+T2 for **W4A T7** route-wiring, and state whether `options.json` covered T2 (the OPEN fixture question) or T2 shipped on Node-test parity.
- [ ] Explicitly confirm: no Black–Scholes existed in Python before (grep evidence), no route files created, no frontend file edited, `screening.py` untouched.
- [ ] Fresh reviewer reads the diff against this brief; stop conditions honoured (fixture difference without written ruling, import-contract failure, or needing another 4a workstream's file → report to integrator).
