# W1E — Route correctness (wave 1)

> Consolidated brief. Sources: master plan §5 W1E block, §0.3 rows W1E T6–T8,
> §4; `corrections.md` Part 1 (registry move, journal/gate call sites) and
> Part 2 (R5 safety routes T10/T11, R10 T12–T14, R2–R4 ownership, shim rule,
> D10 auth stays); `review.md` §A–§D; `verify/interfaces.md`,
> `verify/routes-python.md`. Part 2 wins over Part 1/master (one line where it
> bites).

## Wave / gate / merge order / live trading (R6)

- **Wave:** 1. Same-wave edges: **W1A → W1E** (`orders_allowed()` must merge
  first — R5); **W1E owns `routes/lake_query.py` in wave 1** while W1B needs it
  for the gap-sync route (verify/interfaces C4) — W1B lists, W1E edits, or INT
  sequences the hunk at merge.
- **Gate to leave wave 1 (master §4):** each §1 correctness item has a test that
  failed before and passes now; golden hashes unchanged except listed reasons.
- **Merge order in wave 1:** W1D → W1A → W1B → **W1E** → W1C (master §4).
  W1A-before-W1E is load-bearing for T10/T11.
- **Live trading (D7/R6):** core live orders at tagged wave boundaries after
  the owner's out-of-sandbox run (waves 0–2b); **no live orders 3a–3b**;
  paper-only Node desk 3a–4c. W1E's T10/T11 close review §D1: after wave 1 the
  persisted kill switch must be resettable/armlable by route, and HTTP gates
  must fail closed — otherwise the switch becomes unresettable.

## Files

Manifest authority, counted by `owners_in_order` split. **133 rows. Final
action: 133 modify.** Waves: `1 4a` ×44, `1 4a 4c` ×85 (the interface tests),
`1 3c 4a` ×3, `1 3a 4a` ×1.

| Group | Count |
|---|---|
| `interfaces/src/tradex_interfaces/routes/` | 14 |
| `interfaces/src/tradex_interfaces/` (top level: `_helpers.py`, `contracts.py`, `queueing.py`, `replay_guard.py`, `safety.py`, `safety_report_store.py`, `workspace_store.py`, `__init__.py`, `py.typed`) | 9 |
| `interfaces/src/tradex_interfaces/agent/tools.py` | 1 (only agent file) |
| `interfaces/pyproject.toml` | 1 |
| `interfaces/tests/` (incl. `agent/` ×8, `agent_evals/` ×2, top-level test files) | 23 |
| `trading/tests/interface/` (incl. `golden/` ×13) | 85 |

- **Co-owners:** W4A ×131 (wave 4a re-owns nearly everything); W4F ×85 (the
  interface tests — note verify/interfaces E1 says 16 of them are auth-only and
  should be `delete`/W4F-owned, but **D10 leaves core auth in place**, so those
  rows stay `modify` and the tests stay; see Review disposition); W3D ×3
  (`contracts.py`, `replay_guard.py`, `routes/orders.py`); W4D ×2
  (`agent/tools.py`, `routes/agent.py`); W3B ×1 (`routes/_market_helpers.py`).
- **New file this wave:** `routes/safety.py` does not exist in the manifest or
  on disk (the existing `safety.py` is the top-level projection module). It is
  a new file under a W1E-owned directory (`routes/`), created by W1E T10 and
  **registered by INT** (router wiring in `fastapi_app.py` is INT-owned).
- **Not owned, needed by tasks below:** `agent/schemas.py` (W4D ×1 row),
  `strategy/.../extensions/` (W2C, wave 2b), `fastapi_app.py`/`cli.py` (INT),
  `routes/stream*.py` + `models.py` (W3D/W4A). Each is listed in its task.

## Consumes / Produces

**Consumes**

- W1A (merged first): `ExecutionEngine.orders_allowed() -> OrderGate`, the
  kill-switch/live-arms events, and W1A T8's `trip/reset/arm_live/disarm_live`
  engine commands (R5).
- L0's landed `BacktestEngine` call sites as they stand (`routes/chart.py:269`
  engine build — `:259` is the `RiskManager()` call, review §E correction;
  `agent/tools.py:130`).

**Produces**

- `BacktestConfig` (typed) in `contracts.py`; one backtest entry
  `run_backtest(strategy, candles, config: BacktestConfig)` with costs and risk
  on by default, unknown keys rejected (master §5). The final survivor is
  W3A's driver (wave 3b) reached through this entry; W1E merges chart + agent
  entries now (verify/interfaces M2 entries 1–2; lake-simulator/SQL entries
  are W4A T6).
- `routes/safety.py`: `POST /safety/kill-switch` (trip, reset),
  `POST /safety/live-orders` (arm, disarm), `GET /safety` (R5). Created by
  W1E, registered by INT.
- Fail-closed HTTP gates: route-layer checks call `orders_allowed()` and deny
  when the engine denies (T11).
- **Not produced here** (corrections, Part 1 "Tasks removed or moved"): the
  one strategy registry. Only `sma_cross` has a `StrategyDefinition` today;
  definitions are written by **W2C** (2b) and routes consume them in **W4A**.
  Master §5's W1E "Produces: one strategy registry" is struck.

## Tasks

Numbering merges master §5 (T1–T5), §0.3 (T6–T8) and Part 2 R5/R10 (T10–T14).
**T9 is vacant in all sources** — kept vacant so numbers stay aligned with
corrections.md; no task is invented for it.

- [ ] **T1 — Bracket route maps key-reuse mismatch to 409.** Test:
  `test_bracket_key_reuse_is_409`.
- [ ] **T2 — Modify resolves the instrument exactly or rejects** (`:299` picks
  the first search hit today). Test: `test_modify_rejects_ambiguous_symbol`.
- [ ] **T3 — Backtest with no bars is an error, not 200 with empty metrics.**
  Test: `test_backtest_without_bars_is_404`.
- [ ] **T4 — One backtest entry with typed config; unknown keys rejected.**
  Test: `test_agent_backtest_applies_costs_by_default`. Needs
  `agent/schemas.py:151-162` allowed-keys change — that file is **W4D-owned**
  in the manifest (verify/interfaces C2, §A issue 10). **OPEN:** INT must
  co-own it to W1E for wave 1 or sequence the hunk; W1E does not edit it
  unowned. The chart duplicate (`routes/chart.py:152` factories) is W1E's.
- [ ] **T5 — Socket snapshot no longer writes paper quotes: marker only.**
  Here only add the failing-test marker and the issue note; the fix is W3D's
  (wave 3c, `routes/stream.py:1189,1238`). No named test — gate: marker +
  note present, no behaviour change in wave 1.
- [ ] **T6 — A REJECTED receipt is HTTP 422 with the typed envelope** (§0.3;
  replaces Node's classification, which dies in W4F). Test:
  `test_rejected_receipt_is_422`.
- [ ] **T7 — Scanner refusals map to 4xx, not 500** (§0.3, card T07). No single
  named test — gate: one test per refusal class, all returning 4xx.
- [ ] **T8 — SQL screener uses the same predicates and tie-break as the engine**
  (§0.3, card T08, in `routes/lake_query.py`). Test:
  `test_sql_and_engine_screeners_agree`. Caveat (verify/interfaces conflict
  10): W2C T4 changes the tie-break in wave 2b — re-run this test then; the
  wave-1 version pins today's engine behaviour.
- [ ] **T10 — Safety routes** (R5; "R5 safety routes W1E T10/T11" in the brief
  commission). Create `routes/safety.py` with `POST /safety/kill-switch`
  (trip, reset), `POST /safety/live-orders` (arm, disarm), `GET /safety`,
  delegating to W1A T8 engine commands (each writes its event; shutdown does
  not journal a trip). No named tests given in sources — gate: one test per
  command (trip, reset, arm, disarm, status). INT registers the router.
- [ ] **T11 — HTTP gates fail closed** (R5; issue 9 route half). The gates at
  `routes/orders.py:150-160` and `_helpers.py:98,117` call
  `orders_allowed()` and fail closed when the engine denies. Test:
  `test_route_denies_when_engine_denies`. (Other gate sites —
  `runtime/session_impl.py:523-531`, `fastapi_app.py:230` — are W3A's/INT's;
  corrections assign call-site closure across W1E routes, W3A backtest/session,
  INT.)
- [ ] **T12 — Simulator silent substitution → 400** (R10, issue 11 Python
  copy): `routes/lake_simulator.py:752,755` replaces a bad symbol with
  `RELIANCE.NS` and a bad strategy with `sma_crossover`. Test:
  `test_simulator_rejects_unknown_symbol_and_strategy`.
- [ ] **T13 — Lake-route failures are not HTTP 200** (R10; 15 returns in
  `lake_query.py`, 2 in `lake_simulator.py` answer `{"ok": false}` with 200).
  No single named test — gate: one test per failure class, none returning 200.
- [ ] **T14 — One order-status vocabulary** (R10): `routes/orders.py:177,195`
  use `str(o.status)` while `:308,343` use `map_order_status(...)`. Test:
  `test_order_status_is_one_vocabulary`.

Auth note (D10, accepted): `interfaces/auth/` stays, unconfigured; W1E does
**not** strip auth dependencies in wave 1 (that was the pre-D10 plan; W4A/W4F
no longer do it either). Route edits above keep existing dependencies intact.

## Shims

Per Part 2 shim rule (move/rename ⇒ re-export at old path when an importer is
outside ownership; INT deletes at last use, latest 4c):

- W1E moves/renames no module in wave 1, so it **creates no shims**. Its
  route edits are in-place.
- **Owed by others, consumed here:** `BacktestEngine(` callers after W3A
  (`routes/chart.py:269`, `agent/tools.py:130` — both W1E-owned files) keep a
  shim from W3A; W1E's T4 entry point must call through the then-current name
  and list the shim in hand-off if it still exists at merge.
- **Received:** W3B's wave-3a moves (`bar_aggregator`, `market_feed` imports in
  W3D/INT files) are not W1E's to shim; if a W1E file imports a moved module,
  W1E lists it for INT rather than editing the other owner's file.

## Review disposition

| Review item | Disposition |
|---|---|
| §A issue 2 demo half / issue 5 | Not W1E — W1C T4 dropped (D11) → W4B |
| §A issue 9 (HTTP gate fails open; route half has no task/test) | Fixed R5/R10 — W1E T11, `test_route_denies_when_engine_denies` |
| §A issue 10 (backtest without costs/risk; needs `agent/schemas.py` W1E doesn't own) | Fixed as T4 for the entry point; **OPEN** on `schemas.py` ownership (W4D row) — INT co-ownership needed before T4's unknown-key rejection can land |
| §A issue 11 Python copy (`lake_simulator.py:752,755`) | Fixed R10 — W1E T12 with named test |
| §A design §6/§7 (arm/disarm, trip/reset — no route/CLI/task) | Fixed R5/D1 — W1E T10 `routes/safety.py` + W1A T8 engine commands |
| §A design §2/§4 (Fill.fees, Quote.metadata, guards; `mode ==` at `orders.py:131`) | Deferred — `Fill.fees`/`Quote.metadata` are W2A T1; the `mode ==` guard is INT wave 2a; W1E T11 removes the route-side gate reliance but does not add the guard |
| §A design §7 (day-state/job-status queries, replay stop) | Deferred — W3D (wave 3c); not wave-1 route work |
| §B interfaces conflict 2 (lake failures as HTTP 200, no task) | Fixed R10 — W1E T13 |
| §B interfaces conflicts 5–8, 10 (two version fields; two "run"s; agent SSE second stream; no stop; T8 tie-break churn) | Deferred — W3D/W4A own envelope/run-naming; T8 caveat recorded in its task (re-run after W2C T4) |
| §B interfaces cross-ownership C2 (`agent/schemas.py`), C3 (registry definitions), C4 (`lake_query.py` W1B same-wave) | C2 **OPEN** (above); C3 Fixed by re-homing registry to W2C→W4A (corrections) — W1E produces no registry; C4 owned by W1E in manifest — sequence with W1B at merge, listed in both hand-offs |
| §B interfaces E1 (16 auth-only tests `move`/W4F; manifest vs D10) | Fixed by D10 — auth stays, tests stay `modify`; the E1 "delete" recommendation is superseded. (Review §C8's "16 not 11" is noted for INT.) |
| §B interfaces E1/E2 (`lake_simulator` mostly deleted later; `interfaces/tests/agent/*` needed by W4D; stream tests owned by W3D's rewrite) | Deferred — `lake_simulator` economics deleted by W4A T6 (wave 4a); agent tests re-owned at 4a by manifest order (W1E → W4A, then W4D's wave); W3D tests are W3D's problem in 3c, listed not edited |
| §B interfaces M4 (same order, two status strings) | Fixed R10 — W1E T14 |
| §B interfaces M1/M2/M3 (three registries; four backtest entries; three history routes + `/api/lake/candles`) | Partially Fixed — T4 merges entries 1–2 now; simulator/SQL entries → W4A T6; history-route merge → W3B `HistoryService` (surviving chart route). Registry → W2C/W4A (above) |
| §B routes-python "(P)" fates (duplicate account/search/book/screener routes, `stats` message) | **OPEN** — no owner decision in any source; W1E keeps all routes (no deletion in wave 1) and INT must rule before W4A merges duplicates |
| §B duckdb section (`lake_query.py` runs its own SQL beside the service) | Deferred — W4D T3 reworded task (parse in service); W1E T8 touches `lake_query.py` predicates only |
| §C1 wave labels | Fixed — W1E is wave 1 in all layers |
| §C3 (W1E-relevant: T4 `fastapi_app.py` INT; W4B/W4C routes W4A owns) | Fixed R2–R4 — error-shape task is INT at 4a merge; desk/options routes written by W4A T7 after merges; W1E's own new `safety.py` is registered by INT |
| §C5 same-wave edge W1A→W1E omitted from graph | Fixed R5 — merge order W1A before W1E, T10/T11 depend on it |
| §C6 gates (wave-1 gate re issue 6) | Fixed R9 — issue 6 excluded (W1C D11) |
| §C8 names (`all_definitions()` function vs tuple) | Fixed by re-homing — verify/interfaces M1: it is a tuple; W2C/W4A use the real shape, W1E does not cite it |
| §C10 (§5 Files vs manifest) | Fixed by manifest authority — counts above |
| §D1 (after wave 1 kill switch unresettable; no trip/reset/arm anywhere) | Fixed R5 — W1E T10 + W1A T8, with `test_shutdown_is_not_a_trip`, `test_reset_requires_explicit_command_after_restart`, `test_reset_and_arm_are_two_steps` (W1A's tests, consumed here) |
| §D2 (4a error-shape/202 change while Node still parses core responses) | Deferred — W4A T7/INT at 4a merge; W1E T6 (422) is the wave-1 piece Node must tolerate; INT to confirm Node classification at wave-1 merge |

## Handoff checklist (master §2)

- [ ] Own-environment check passes before any test run.
- [ ] `check_ownership.py W1E <base-commit>` clean; specifically no edit to
  `agent/schemas.py` (until INT co-owns it), `fastapi_app.py`, `cli.py`,
  `routes/stream*.py`, `models.py`, `strategies/**`.
- [ ] `.venv/bin/lint-imports` 0/0; ruff + mypy ratchets not risen.
- [ ] `.venv/bin/python -m pytest <owned test paths> tests/golden -q -m "not live"`
  green, plus the interface tests under `trading/tests/interface/`.
- [ ] Hand-off lists: every outside-owned test broken (with reason) for the
  integrator; T5 marker location; the `routes/safety.py` registration request
  for INT; the T4 `schemas.py` OPEN item; any shim relied on (BacktestEngine).
- [ ] Fresh reviewer pass against this brief before merge; merge after W1A,
  before W1C.
- [ ] Stop conditions: golden hash change without listed reason, import
  contract failure, or needing a same-wave neighbour's file ⇒ report to INT,
  do not work around.
