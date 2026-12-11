# W1D — Broker adapters (wave 1)

> Consolidated brief. Sources: master plan §5 W1D block, §0.3 rows W1D T6/T7,
> §4; `corrections.md` Part 1 (StreamBackendMissing, limits, rate-limiter
> re-home, W1D T4/T5) and Part 2 (R2–R4 co-ownership, R6/D7, R9, R14-ratio,
> contract-suite path); `review.md` §A–§D; `verify/brokers.md`. Part 2 wins over
> Part 1/master where they differ (one line where it bites).

## Wave / gate / merge order / live trading (R6)

- **Wave:** 1 (parallel with W1A, W1B, W1C, W1E). Same-wave consumers inside
  wave 1: **W1B** needs `BaseBroker.limits` (T8 below; W1B T9), **W1E** needs
  nothing from W1D directly. Edge W0V → W1D (master §4 graph): T6/T7 proceed
  only if W0V confirms the leads.
- **Gate to leave wave 1 (master §4):** each §1 correctness item has a test that
  failed before and passes now; golden hashes unchanged except listed reasons.
- **Merge order in wave 1:** **W1D first** (master §4: W1D, W1A, W1B, W1E, W1C),
  so W1B's `SyncService` limits consumption lands on a merged `BaseBroker.limits`.
- **Live trading (D7/R6):** core live strategy orders only at a tagged wave
  boundary after the owner's out-of-sandbox run (waves 0–2b); **no live orders
  in 3a–3b**; yes at 3c/4a/4b tags. W1D's job in wave 1 is the precondition:
  a missing stream backend must raise, never silently no-subscribe (Review
  Focus 3), so no strategy believes it has a feed it does not have.

## Files

Manifest authority, counted by `owners_in_order` split. **124 rows. Final
action: 124 modify** (no delete/move in the manifest — internal deletions in
T1/T4 below are code-level, and any module-level delete needs a shim decision,
see Shims). Waves: `1 5` ×123, `1 2b` ×1 (`config/.../broker_limits.py`).

| Group | Count |
|---|---|
| `brokers/src/tradex_brokers/common/` | 30 |
| `brokers/src/tradex_brokers/dhan/` | 15 |
| `brokers/src/tradex_brokers/upstox/` | 15 |
| `brokers/src/tradex_brokers/paper/` | 3 |
| `brokers/src/tradex_brokers/proto/`, `__init__.py`, `py.typed` | 2 + 1 + 1 |
| `brokers/tests/common/` | 28 |
| `brokers/tests/` (top-level test files) + `support/` + empty `dhan|paper|upstox/` inits | 27 |
| `brokers/pyproject.toml` | 1 |
| `config/src/tradex_config/broker_limits.py` | 1 (co-owned W1D → W2D, wave 2b) |

- **Co-owners:** W5B ×123 (wave 5 broad-handler ratchet, `src/` scope per
  verify/brokers B — the manifest does not split `src`/`tests`, so W1D treats
  W5B as a later-wave owner only); W2D ×1 (the `broker_limits.py` row).
- **Not owned (master §5 W1D "Files" line is superseded by the manifest):**
  `trading/tests/contracts/**` (INT ×23), `trading/tests/sdk/**` (W3A ×8).
  Only 3 of the 31 files under those two dirs test brokers (verify/brokers A);
  the rest belong to their import owners. `.github/workflows/parity.yml:76`
  still targets `trading/tests/contracts` — INT repoints it (OPEN below).

## Consumes / Produces

**Consumes**

- W0 recorded fixtures (wave 0) and the uncommitted stream fold from L0
  (backend-level `SubscriptionLedger`/`AutoReconnectMixin` already done in the
  tree — L0.3 reviews it; W1D T2 is the adapter-level remainder, corrections).
- W0V verdicts for T6/T7 (if W0V does not confirm, those tasks do not start).
- `BrokerUnavailableError` (`domain/.../errors.py:31`, W2A-owned file) — W1D
  subclasses it; it does not edit the domain file (see Shims/OPEN).
- W1B as same-wave consumer of `BaseBroker.limits` (T8).

**Produces**

- `StreamBackendMissing(BrokerUnavailableError)` raised by
  `subscribe_quotes` / `subscribe_depth` when no socket backend is bound —
  subclass of the existing `BrokerUnavailableError`, **not** a direct
  `SDKError` subclass, because existing tests pin that type (`dhan/adapter.py`
  tree already raises it; `test_stream_lifecycle_shared.py:81,86`,
  `test_dhan_adapter.py:1055`). Corrections Part 1 wins over master §5's
  `StreamBackendMissing(SDKError)` wording.
- `BaseBroker.limits -> BrokerIntradayLimits` with a **per-broker shape**
  (`max_intraday_days`, `last_1m`), split per adapter first; no adapter returns
  the other broker's fields, and paper has its own (corrections). The type
  lives in `config/src/tradex_config/broker_limits.py` (W1D co-owns that row).
- Adapter methods lifted into `BaseBroker` (T2 list): `subscribe_quotes`,
  `unsubscribe`, `unsubscribe_instruments`, `from_fetch` skeleton — plus the
  verify/brokers merges W1D owns: `__init__`+rate-limiter lookup,
  `stream_backend` lazy init, `market_/depth_stream_backend`, `registry`
  overrides, `_cached_instrument`, Dhan backend unsubscribe base,
  `_handle_server_disconnect` lift, fallback-universe constant. Backend-level
  fold (`AutoReconnectMixin`, `SubscriptionLedger`, `authorize_ws_url`) is
  already in the tree (L0) and is **not** redone.
- A fixture-driven contract suite parametrized over `["dhan", "upstox", "paper"]`
  cases: order lifecycle, rejection mapping, partial fill, token expiry + one
  replay, rate-limit response, reconnect/resubscribe. On path, see OPEN.

## Tasks

- [ ] **T1 — Raise when no socket backend is bound; close both silent paths**
  (Review Focus 3; issue 15). Test: `test_subscribe_without_backend_raises`.
  Scope: define `StreamBackendMissing(BrokerUnavailableError)`; `subscribe_quotes`/
  `subscribe_depth` raise it in dhan, upstox **and paper** (paper inheriting the
  raise deliberately breaks `brokers/tests/common/test_broker_contracts.py:162-169`,
  which is updated deliberately and named in hand-off); delete `NullStreamBackend`
  returns at `upstox/client.py:407,431` so `_ws_backend is None` reaches the guard.
  The unchecked binding at `runtime/live.py:603` is W3A's file (wave 3b) — W1D
  lists it, does not edit it (see Review disposition §D9).
- [ ] **T2 — Lift repeated adapter methods into `BaseBroker`** (adapter-level
  remainder only; backend-level fold done in tree, corrections). No new named
  test — gate: `brokers/tests/**` green and the T3 contract suite green for all
  three adapters; each lifted method keeps identical behaviour per adapter
  (Dhan's two-backend unsubscribe loop is the general form that survives).
- [ ] **T3 — Shared contract suite from recorded fixtures** (fold of the four
  existing suites: `brokers/tests/common/test_broker_contracts.py`,
  `brokers/tests/test_broker_contracts.py`, `test_broker_port_contract.py`,
  `trading/tests/contracts/test_adapter_protocol.py` — the last is INT-owned,
  so W1D folds the three it owns and lists the fourth for INT). No named test
  beyond the suite itself — gate: suite passes parametrized over dhan/upstox/paper
  on recorded fixtures, including the T6/T7 cases when confirmed.
- [ ] **T4 — Delete the dead remainder** (corrections): remove the stale
  `ReconnectingStreamBackend` entry from `common/__init__.py:110` `__all__`
  (class already gone; star-import currently raises `AttributeError`); delete
  `TokenRefreshScheduler` (0 non-test constructions; runtime builds
  `MintTokenManager`). No named test — gate: `import tradex_brokers.common`
  (star-import) succeeds and `brokers/tests` is green. `WsReconnectManager`
  alias and `RetryConfig` alias deletions follow verify/brokers merges; the
  test pinning the alias (`test_infra_core.py`) is named in hand-off.
- [ ] ~~T5~~ **Removed** (corrections): the `mode` in `upstox/ws_streams.py` is
  the Upstox subscription mode (`full`/`full_d30`), not a run-mode branch.
- [ ] **T6 — Separate circuit breakers for history, quotes and order mutations**
  (§0.3; only if W0V confirms — verify/brokers confirms one breaker per client
  at `common/client_shared.py:106-110`, keyed route buckets from
  `domain/.../rate_limiting.py:36` `bucket_for_path`, W2A-owned). Test:
  `test_history_failures_do_not_open_order_breaker`.
- [ ] **T7 — Depth socket handles disconnect frames; Dhan sends unsubscribe
  frames** (§0.3; only if W0V confirms — market backend handles server
  disconnect at `dhan/ws_streams.py:402-417`, depth backend has none).
  No named test — gate: contract-suite cases covering market **and** depth
  disconnect + Dhan unsubscribe frame. Whether the venue accepts an unsubscribe
  frame is a venue fact not in the repo; if unconfirmable, record BLOCKED per
  §0.3 rules rather than inventing it.
- [ ] **T8 — `BaseBroker.limits` per-broker shape** (master "Produces" +
  corrections; splits `BrokerIntradayLimits` per adapter in the co-owned
  `config/.../broker_limits.py`, wave-1 half; W2D owns the row from 2b).
  No named test in W1D — gate: W1B T9 `test_fallback_broker_uses_its_own_limits`
  passes after W1B switches its consumers (same wave, W1B merges after W1D);
  existing `config/tests/test_broker_limits.py` behaviour preserved for readers
  that still use broker-name lookup until W1B/W3B switch them.

Explicitly **not** W1D (corrections): the three rate-limiter classes live in
`domain/.../rate_limiting.py` and merge in **W2A T10**, not here; the
`subscribe_depth_30` port docstring blessing `None`
(`domain/.../protocols.py:151-184`) is W2A's file (see OPEN).

## Shims

Per Part 2 shim rule: a workstream that moves/renames/deletes a module leaves a
re-export at the old path when any importer is outside its ownership, listed in
hand-off; INT deletes the shim when the last use is gone.

- **No module is moved/renamed by W1D in wave 1** (manifest: all `modify`), so
  the shim rule is triggered only if T1/T4 deletions remove a name importers
  outside `brokers/` use: `NullStreamBackend` (also pinned by INT-owned
  `trading/tests/contracts/test_adapter_protocol.py:244-256`) and
  `TokenRefreshScheduler`. W1D must either keep a one-wave re-export/alias or
  list the external importer for INT — it may not silently break them.
- **Receive:** none in wave 1. W1B (same wave) consumes `BaseBroker.limits`
  directly; no shim between them.

## Review disposition

| Review item | Disposition |
|---|---|
| §A issue 15 (silent non-subscription) | Fixed — T1, `test_subscribe_without_backend_raises` (ok in review) |
| §A issue 14 (fallback broker keeps primary's limits; no task/test) | Fixed R10 — task is W1B T9; W1D's half is T8 (`BaseBroker.limits`); test `test_fallback_broker_uses_its_own_limits` (W1B) |
| §A issue 9 route half / §D1 kill-switch | Not W1D — W1E T10/T11 (R5) |
| §B brokers conflict 4 (`subscribe_depth_30` three behaviours; port docstring blesses `None`) | **OPEN** — docstring is `protocols.py` (W2A, wave 2a); W1D aligns adapter behaviour to raise (T1) but cannot close the docstring half in wave 1; INT must schedule the W2A edit and the contract-suite case together |
| §B brokers conflict 6 (four suites, none fixture-driven, no fixture dir) | Fixed by T3 as scoped above (fold + new recordings, sized as new work, not an extension) |
| §B brokers cross-ownership 5 (limits consumers read singleton; `limits` unused until W1B switches) | Fixed — T8 + W1B same-wave switch; merge order W1D before W1B |
| §B brokers cross-ownership 9, 11 (`parity.yml:76`; `tests/test_guardrails.py:341-346` lockstep guard) | **OPEN for INT** — neither file is W1D's; INT repoints CI and updates the guard in the wave-1 merge if modules move |
| §B brokers "rows whose action is wrong" (shim modules `dhan|upstox/{instruments,master,auth_flow}.py`, docstring mixins, `proto/*_pb2.py`, empty `py.typed`/test inits, `test_runtime_root.py` home, deleted `test_streaming.py`) | Partially **Deferred/OPEN**: manifest keeps all rows `modify`, so module deletions of the re-export shims are **not** taken in wave 1 — callers `runtime/live.py:37-38` (W3A) and `trading/scripts/audit_symbol_resolution.py:53,55` (W1B) must repoint first (see Shims). `proto/*_pb2.py` untouched-in-effect: W1D does not edit generated files; W5B must skip them. `test_runtime_root.py` home is W2A/W2D's — listed, not edited here |
| §B brokers conflicts 1–3, 5 (`StreamBackendMissing` type, two silent paths, paper returns `None`, `BaseBroker.limits` missing) | Fixed — corrections wording adopted in T1/T8 (subclass `BrokerUnavailableError`; paper raises, pinned test named) |
| §B brokers conflict 7 + §C (T5 "one mode branch") | Fixed — T5 removed (subscription mode, false positive) |
| §B brokers conflict 8 (rate limiter wall clock in `domain`) | **Deferred** — W2A T10 (domain purity), explicitly not W1D |
| §B exec-strategy: shared circuit breaker lead (§0.2 → W0V → W1D T6–T7) | Fixed as conditional T6/T7 — proceed only on W0V confirmation, per 0009 rule |
| §C3 (tasks on files not owned: contract-suite path) | Fixed by manifest authority + **OPEN on path naming**: Part 2 says contract suite is `tests/contracts/` "(manifest)", master §5 says `brokers/tests/contract/...`, the actual manifest owns the suite's tests under `brokers/tests/**` (W1D) and `trading/tests/contracts/**` (INT), with no `tests/contracts/` rows. Resolution needed from INT: confirm the suite's home (recommend: inside W1D-owned `brokers/tests/`, INT repoints `parity.yml`) before T3 creates files. Conflict noted: manifest wins for ownership, Part 2 wins over master text |
| §C5 same-wave edges omitted (W1D→W1B `limits`) | Fixed — merge order + T8/W1B T9 |
| §C8 names two ways (`brokers/tests/contract/` vs `tests/contracts/`) | **OPEN** — same item as §C3 path row above |
| §C10 (§5 "Files" lists `trading/tests/contracts/**`, `sdk/**`; manifest: INT, W3A) | Fixed by manifest authority — Files section above |
| §D9 lesser (removing `NullStreamBackend` makes `live.py:603` raise for HTTP-only Upstox use until W3A in 3b) | **Deferred** — W3A owns `runtime/live.py` in 3b; W1D T1 lists the call site in hand-off and does not edit it. INT must decide HTTP-only boot behaviour at the wave-1 merge |

## Handoff checklist (master §2)

- [ ] Own-environment check passes (editable-venv worktree assert) before any
  test run.
- [ ] `check_ownership.py W1D <base-commit>` clean — including the co-owned
  `config/.../broker_limits.py`; no edit to `domain/.../errors.py`,
  `protocols.py`, `runtime/live.py`, `trading/tests/contracts/**` (INT) or
  `trading/tests/sdk/**` (W3A).
- [ ] `.venv/bin/lint-imports` at 0 violations / 0 `ignore_imports`; ruff and
  mypy ratchets not risen.
- [ ] `.venv/bin/python -m pytest brokers/tests trading/tests/contracts -q -m "not live"`
  — contracts dir run is expected to need INT's repoint; report, don't edit.
- [ ] Hand-off lists: the deliberately updated paper test
  (`test_broker_contracts.py:162-169`), any test pinning a defect that was
  renamed/removed, every shim kept (per shim rule), every outside-owned test
  W1D's change breaks (with reason, for the integrator), and the `live.py:603`
  call site for W3A.
- [ ] W0V verdicts for T6/T7 recorded; unconfirmed leads reported BLOCKED, not built.
- [ ] Fresh reviewer pass against this brief before merge; W1D merges **first**
  in wave 1 so W1B can consume `BaseBroker.limits`.
