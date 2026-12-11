# W2D — Risk limits (wave 2b)

Sources, in precedence order: `corrections.md` Part 2 (R2–R4, R8) > Part 1 (C5) > master plan §5/§0.3 > `verify/exec-strategy-analytics.md`, `verify/domain-support.md` (E17, M12, C5, C6). D7–D11 accepted.

## Wave / gate / merge order / live trading

- **Wave:** 2b, parallel with W2B and W2C. Consumes W2A (2a: `RiskLimits` type, `domain/paths.py` work) and W1A/W1D outputs from wave 1.
- **Merge order:** **W2D first** in 2b (W2D, W2B, W2C) — but its production wiring lands at the merge by INT (below), so "first" does not mean "live-wired first".
- **Gate:** `test_every_configured_limit_reaches_risk_manager` (R8) — added in Part 2 precisely because review §D5 found no test that every configured limit reaches the manager after 2b. INT wires `startup.py:1192` and `routes/chart.py:259` at the 2b merge; W2D owns neither file.
- **Live trading (R6/D7):** live at a tagged wave boundary after the 2b gate + owner's out-of-sandbox run. Fail-closed is the live-safety property of this workstream: a missing limit must refuse boot in every mode that builds a `RiskManager` (C5) — never a defaulted limit reaching a live engine.

## Files (from `file-manifest.csv`, computed 2026-12-11; 127 rows where W2D is an owner)

All 127 rows are `modify`. W2D is first owner on only 13; it is a later owner (after W1A) on 114 `trading/tests/execution/**` files (waves `1 2b`) — those files were W1A's in wave 1 and are W2D's to adjust in 2b only where T4's deleted API is called (see T4).

| Group | Count | Actions |
|---|---|---|
| `config/pyproject.toml` | 1 | modify |
| `config/src/tradex_config/**` | 6 | modify |
| `config/tests/**` | 8 | modify |
| `execution/src/tradex_execution/risk.py` | 1 | modify |
| `trading/tests/execution/**` | 111 | modify |
| **Total** | **127** | **modify 127, move 0, delete 0** |

Source files: `config/src/tradex_config/{__init__,broker_limits,env,permissions,py.typed,schema}.py` (owners: `broker_limits.py` = W1D→W2D; `env.py` = W1A→W2D; rest W2D alone), `execution/src/tradex_execution/risk.py` (owners W1A→W2D).

- **NEW_DIRS:** none.
- **Co-owners:** W1A (wave 1, already merged before 2b) on `env.py`, `risk.py`, and the 111 execution tests; W1D (wave 1) on `broker_limits.py`. No same-wave (2b) co-owner.
- **Not owned, required (integrator/INT at merge):** `runtime/src/tradex_runtime/startup.py:1192-1225` (the only production `RiskManager(...)` call, built from `cfg.risk.effective_limits()`), `interfaces/src/tradex_interfaces/routes/chart.py:259` (`RiskManager()` with no limits today). Also `domain/src/tradex_domain/paths.py` / `risk_budget.py` are W2A's — consumed, not edited.

## Consumes / Produces

**Consumes:** W2A's frozen `RiskLimits` type (domain, wave 2a) and its T10 `domain/paths.py` anchoring (the code behind master §0.3 W2D T3 — moved, see below); `REQUIRED_RISK_LIMITS` / `resolve_strategy_id` (`domain/risk_budget.py:45,77`); today's loader behaviour: `RiskConfig.from_env()` (`env.py:55`, risk parsing `env.py:108-130`) and boot refusal without limits (`config/schema.py:295-312`, raise at `:292` — review §E confirms, range off by 3).

**Produces:**
- `load_risk_limits(env: Mapping[str, str]) -> RiskLimits` in `tradex_config` — **no defaults** (C5). `RiskManager` takes `RiskLimits` (plus its existing keyword providers/clock/metrics/stores — the 18-kwarg constructor's non-limit arguments stay keywords beside `limits`).
- `RiskConfig`'s limit fields removed in the same change, so `RiskLimits` is not a third limits holder (`RiskConfig` `schema.py:138-175`, `RiskBudget`, manager kwargs — verify M12). `RiskConfig` becomes the loader input or is removed; `from_env()` must call `load_risk_limits` or two parsers exist (domain-support C6).
- `RiskManager.check_order` deleted if test-only (§0.3 A7; verify confirms test-only) — T4.

**Explicitly not `BrokerIntradayLimits`:** `config/broker_limits.py:12` (per-broker intraday caps for `BaseBroker.limits`, W1D/W1B) is a different concept from `RiskLimits`. W2D co-owns the file in the manifest; do not merge the two types.

## Tasks

- **T1 — `load_risk_limits(env) -> RiskLimits`, fail closed (master T1 as corrected by C5).** No defaults: a missing required limit refuses boot, exactly as today (`MissingRiskLimitError`). The `cash_provider` callable and `budgets` dict on `RiskConfig` (`schema.py:166,171`) cannot live in a frozen value type (domain-support C5) — they stay loader/constructor concerns, not `RiskLimits` fields. No named test in the plan — **gate:** existing owned config tests (`config/tests/test_env_strict.py`, `test_broker_limits.py`) plus a lead-named test that each missing `REQUIRED_RISK_LIMITS` entry refuses; final proof is the R8 2b gate test at merge.
- **T2 — `RiskManager` takes `RiskLimits`.** Master proof: property test, no approval above any limit — no named test in the plan — **gate:** lead-named property test in `trading/tests/execution/` (for random limit sets, `check` never approves beyond any single limit). **Pre-decision required (OPEN below):** `RiskManager` and `RiskConfig` disagree on `allow_short` (True vs False, `risk.py:56-62`). One source must win; the brief does not choose it. Until the integrator rules, keep both constructors accepting their current values (shim below) and flag every divergence found.
- **T3 — Remove the third holder (verify M12).** Delete `RiskConfig`'s limit fields in the same commit as T1/T2, or record `RiskConfig` purely as loader input. No named test — **gate:** grep shows exactly one definition site for each limit's default/requiredness (`risk_budget.REQUIRED_RISK_LIMITS` in domain, parsing in `load_risk_limits`).
- **T4 — Delete `RiskManager.check_order` if test-only (§0.3 A7).** Verified test-only: callers are `trading/tests/execution/test_{c3_metrics,engine_gaps,exposure_limits,risk_reservations}.py` (`risk.py:1325`). Deleting it touches those call sites — they are in W2D's 2b ownership of `trading/tests/execution/**`, but Global Constraints bar editing existing assertions: name each changed call site in the hand-off. No named test — **gate:** `git grep check_order` in `*/src` = 0 production callers before deletion; the four test files pass against `check`.
- **T5 — `runtime_dir` anchoring (§0.3 "W2D T3", R19): NOT a W2D task.** Part 2 (R2–R4) moves it: the code is `domain/paths.py`, handled by **W2A T10** in 2a. W2D consumes the anchored resolver (its named proof `test_runtime_dir_is_absolute_from_any_cwd` belongs to W2A). W2D touches only `config/schema.py:26,134,541` delegation if the resolver signature changed — confirm, do not re-implement.
- **T6 — Merge wiring (not W2D's files; INT at the 2b merge).** `startup.py:1192` and `chart.py:259` are switched to pass the loaded `RiskLimits`; gate test `test_every_configured_limit_reaches_risk_manager`. W2D's obligation: the T1/T2 shapes must make that wiring a two-line change, and the hand-off must state the exact call-site diffs for INT. Until INT lands it, live boot still passes 18 kwargs — the shim below keeps that working, and the 2b tag must not be cut before the wiring lands.

## Shims (corrections Part 2 shim rule)

- **Dual constructor:** keep `RiskManager`'s existing 18 keyword arguments working for one wave (verify E17: "must accept both shapes until W3A"), with `limits=` taking precedence where both are given. `startup.py`/`chart.py` keep working unmodified throughout 2b; INT removes the old keywords when it wires the callers at the merge. List the shim in the hand-off; INT deletes it.
- **`from_env()` delegation:** if `env.py` keeps `RiskConfig.from_env`, it must delegate to `load_risk_limits` (single parser) — that delegation is W2D's own file, not a shim, but the old entry point name stays importable until W1A-era callers repoint.
- No shim for `check_order` (T4): test-only, callers are owned.

## Review disposition

| Item (review.md) | Disposition |
|---|---|
| §D5: only production `RiskManager` call (`startup.py:1192`) and `chart.py:259` are not W2D's; no test that every configured limit reaches the manager | **Fixed R8** — gate test `test_every_configured_limit_reaches_risk_manager`, INT wires both callers at the 2b merge (T6). Residual: tag must wait for INT wiring — stated as a merge precondition |
| §B exec contract: `RiskLimits` would be a third holder unless `RiskConfig` fields removed; `allow_short` defaults disagree; providers/clock stay beside `limits` | Third holder: **Fixed** (T3). `allow_short` winner: **OPEN** — needed resolution: integrator rules config-vs-manager default before T2 lands; brief invents neither |
| §B exec contract / §B domain C5–C6: `from_env()` takes no arg and reads `os.environ`; `cash_provider` callable cannot be frozen | **Fixed** — T1 keeps callable/budgets out of `RiskLimits`; delegation required (C6) |
| §B exec: `check_order` confirmed test-only; deletion edits 4 test files | **Fixed** — T4 with call sites named in hand-off |
| §B domain E5/E17/M12/M17: `runtime_dir` code is `domain/paths.py` (W2A), not `config/`; manager must accept both shapes until 3a | **Fixed R2–R4** — W2D T3 moved to W2A T10 (T5 above); dual-constructor shim (Shims) |
| §C3: W2D T3 assigned to a file W2D does not own | **Fixed R2–R4** — moved to W2A T10 |
| §A design §2: "limits loaded once per trading day, a change is an event" — no task | **OPEN** — needed resolution: no Part 1/Part 2 row assigns it (W2A declares later-wave events per Part 2 journal-events rule, but no `RiskLimitsChanged`-style event is named). Integrator must assign an owner/wave or record it dropped; W2D does not invent the event in 2b |
| §B brokers cross-ownership 5: limits consumers in `market_data` read the singleton until W1B switches | Not `RiskLimits` — **Deferred** (W1D/W1B in wave 1); noted only to prevent type conflation (see Consumes) |

## Handoff checklist (master §2)

- [ ] `check_ownership.py W2D <base-commit>` clean; worktree venv assertion passed before first test run.
- [ ] Shims listed (dual constructor, `from_env` delegation) with their foreign callers; INT's two wiring diffs (`startup.py:1192`, `chart.py:259`) written out exactly for the merge.
- [ ] Foreign tests broken listed with reason — in particular any `trading/tests/execution/` assertion changed for T4, named file-by-file (assertions are not silently edited).
- [ ] `.venv/bin/lint-imports` 0 violations; ruff + mypy ratchets not above baseline.
- [ ] `pytest <owned config + execution-risk tests> tests/golden -q -m "not live"` green; T2 property gate green; missing-limit refusals demonstrated per required limit.
- [ ] OPEN items carried with owners: `allow_short` ruling, §2 daily-limits-event assignment. Neither is papered over with a default.
- [ ] Fresh reviewer read the diff against this brief's Produces block.
- [ ] STOP and report if: a limit can be defaulted anywhere in the new path; the dual constructor would let old kwargs silently override `limits=`; INT wiring cannot be expressed as the stated two-site change.
