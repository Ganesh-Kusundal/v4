# W2A — Domain types and ports (wave 2a, alone)

> Consolidated brief. Sources: master plan §5 W2A block, §0.3 rows W2A T4/T5,
> §0.4 row W2A T6, §4; `corrections.md` Part 1 (C3, ports/`instrument_from_id`
> T8, `fill_model` T9, domain purity T10, W2C T6 move, alias rule) and Part 2
> (R9 2a gate rewrite, R10 design-requirement assignments, R11 wall-clock
> defaults T12, journal-events rule, renumbering T7/T11/T12, W2D T3 → T10,
> D8 PlanSpec stays); `review.md` §A–§D; `verify/domain-support.md`,
> `verify/exec-strategy-analytics.md` (RiskDecision/journal parts). Part 2
> wins over Part 1/master (one line where it bites).

## Wave / gate / merge order / live trading (R6)

- **Wave:** 2a, **alone** (1 agent; W2A changes types every package imports —
  master §4). Depends on W1A + W1D + W1E merged (graph: W1A→W2A, W1D→W2A,
  W1E→W2A); feeds all of 2b (W2B, W2C, W2D) and W3B.
- **Gate to leave wave 2a (master §4 as rewritten by R9):** full suite green;
  ports importable; **old names kept as aliases, each removed by the wave
  owning its callers** (explicitly *not* "no caller changed" — Part 1 alias
  rule + R9 rewrite). INT wave-2a guards land with this wave: "one fee
  function" and "no wall clock in domain, strategy, execution" (R10).
- **Merge order:** single workstream; integrator merges, runs full suite +
  golden hashes, tags `refactor-wave-2a`.
- **Live trading (D7/R6):** after the 2a gate/tag and the owner's
  out-of-sandbox run, live strategy orders allowed (waves 0–2b row). W2A must
  not change trading behaviour: golden-day hashes may change only for a listed
  reason (none is listed for 2a except C6's one-time pipeline change, which is
  W3A's, not W2A's).

## Files

Manifest authority, counted by `owners_in_order` split. **72 rows. Final
action: 69 modify · 3 delete.**

| Group | Count |
|---|---|
| `domain/src/tradex_domain/` | 39 (36 modify · 3 delete) |
| `domain/pyproject.toml` | 1 |
| `domain/tests/` | 21 |
| `tests/domain/` | 11 |

- **Deletes (the 3):** `domain/src/tradex_domain/order_id.py`,
  `fill_references.py`, `fill_fingerprint.py` — test-only importers today
  (corrections "Dead code confirmed"; verify/domain-support E8–E10). Their
  `tests/domain/test_{order_id,fill_references,fill_fingerprint}.py` rows are
  W2A `modify` in the manifest and are removed/rewritten with them here, or
  listed for INT if the checker requires it.
- **Waves:** `2a` ×71; `1 2a` ×1 — `domain/src/tradex_domain/events.py`
  (owners W1A → W2A; W1A's wave-1 kill-switch events already landed, W2A
  extends it in T11).
- **Co-owners:** W1A ×1 (`events.py`, earlier wave only). No later-wave
  co-owner on any row — which is precisely why T11 (declare later waves'
  events here) and the shim/alias rule exist.
- **New files W2A creates** (under owned `domain/src/tradex_domain/`):
  `ports.py`, `trades.py` (master §5 Produces). Both are new-file-under-owned-
  directory cases for `check_ownership.py`.
- **Not owned but named in tasks:** `analytics/.../_round_trips.py` (W2B —
  W2A adds `tradex_domain.trades`, W2B deletes the analytics copy);
  `runtime/startup.py` SystemClock callers (W1A/W3A); `tests/test_unique_toplevel_names.py`
  (INT — must land with/before T1/T5, see OPEN).

## Consumes / Produces

**Consumes**

- W1A's merged `events.py` (kill-switch/live-arms events), W1D's
  `BaseBroker.limits` shape, W1E's merged routes (nothing to recompile against
  — W2A adds names, callers switch in their own waves).
- W0's golden-day harness, which until T12 passes every timestamp from its
  clock (R11: the digest fails loudly if an event carries a time later than
  the simulated day).

**Produces (exact names, master §5 as corrected)**

- `Bracket(stop: Price, target: Price, trail: Price | None)` — stop/target are
  a **pair** (C3; lone leg stays invalid), prices are `Price` not `Decimal`.
- `Signal.bracket: Bracket | None`, `Signal.strategy_id`, `Signal.candle_ts`
  (old `metadata` price keys still read for one wave, with a deprecation test).
  Note verify/domain-support C2/C3: `Signal.timestamp` already exists with the
  same role, and strategy identity is also read from the order — W2A must not
  leave two timestamp fields or a third identity carrier unremarked; the
  deprecation test names the migration.
- `Candle.closed: bool`, `Candle.session_date: date` (defaults needed to keep
  2a caller-free are a stated tension with "nothing is defaulted into a
  number" — verify/domain-support C4; W2A records the choice in hand-off,
  does not silently default).
- `Trade` (round trip) in `tradex_domain.trades`; `pair_round_trips(fills) -> list[Trade]`.
- `RiskLimits` (frozen), `TradingDay`, `DayState` (`PRE_OPEN`, `OPEN`,
  `CLOSING`, `CLOSED`, `RECONCILED`), `KillState` — `KillState` must match
  what W1A's kill-switch events rebuild (W1A lands first).
- Ports in `tradex_domain.ports`: `Clock`, `MarketDataPort`, `BrokerOrdersPort`,
  `JournalPort`, `LakePort`, `EventSource`; plus `IndicatorValue` (corrections:
  "IndicatorValue must be defined (W2A)"). Existing protocols in
  `protocols.py` (`MarketDataProvider`, `OrderGateway`, `EventStore`) are
  folded/aliased, not forked (verify/domain-support M5–M7).
- Clocks: `LiveClock`, `SimClock`, `ReplayClock` only (new names; `SystemClock`
  survives as alias — see T3).
- `fill_model` field on fills (T9), `Fill.fees: Money`, and `Quote.metadata`
  dropped (R10 → W2A T1).
- Journal events for later waves (T11): `DayAdvanced`, `DayTransitionBlocked`,
  `ProposalCreated/Confirmed/Expired/Uncertain`,
  `PlanPromotionRequested/Confirmed` — declared in `events.py` in wave 2a
  because later consumers (W3C, W4B, W4D, W3G) do not own that file (R2–R4
  journal-events rule; review §B domain-support E4).
- `PlanSpec(universe, screen, scan, strategy, risk, sizing, fill_model)` —
  frozen, `spec_hash()` (§0.4 T6; stays in 2a per D8).

## Tasks

Merged numbering: master §5 T1–T3, §0.3 T4/T5, §0.4 T6, corrections T8/T9/T10,
Part 2 renumbering (T7 = ex-W2C-T6, T11 = events, T12 = wall-clock defaults).

- [ ] **T1 — Add the types and ports; nothing else changes** (master T1),
  including the corrections/R10 additions: `Bracket` pair rule + `Price`
  (C3), `IndicatorValue` definition, `Fill.fees: Money`, drop
  `Quote.metadata`, `Fill.fill_model` field shape (T9 detail below). Aliases
  kept for every renamed/old name (alias rule). No named test — gate: full
  suite green with aliases in place + deprecation test for the old `metadata`
  price keys still being read. `tests/test_unique_toplevel_names.py` (INT)
  must land its allow-list changes with this task or the guard goes red on
  `Trade`/`Clock` (verify E13) — **OPEN item for INT**, listed below.
- [ ] **T2 — Property tests**: position equals fold of fills;
  `pair_round_trips` conserves quantity and PnL net of fees. No exact test
  function names in sources — gate: both properties hold under hypothesis
  (property-test dependencies already in the stack). Note availability of
  MAE/MFE excursions is **not** in the `pair_round_trips(fills)` signature
  (verify C11) — W2A does not invent a bars parameter.
- [ ] **T3 — Clocks consolidated (as amended)**: introduce `LiveClock`,
  `SimClock`, `ReplayClock`; `SystemClock` remains as `SystemClock = LiveClock`
  alias in 2a because its six callers live in `runtime/startup.py` (W1A/W3A).
  Removal moves to W3A (verify E1/M2). `FakeClock` stays in `replay/` for W3A
  T4. No named test — gate: suite green, alias exported, `datetime.now` still
  only behind `LiveClock` (see T12 for the remaining defaults).
- [ ] **T4 — Multi-year NSE calendar with special sessions; `is_session(ts)`
  is the one session predicate** (§0.3; R14/T06). Test:
  `test_calendar_covers_2027`. Circular-sourced dates blocked on T02 evidence
  — recorded `unverified`, not fabricated. Keep `NSE_HOLIDAYS_2026` and
  `is_trading_day` exported through 2a; callers in brokers/interfaces/runtime
  switch in their own waves (verify E2). Weekday-rule copies in
  `market_data` sync/gap files and `gateway/freshness.py` are **not** W2A's
  files (verify M16) — listed for their owners, W3B T9 names only
  `parquet_storage.py`.
- [ ] **T5 — One `RiskDecision`** (§0.3; R20). `events.py:182` keeps module
  and name (journal allowlist names it as a string); the second class in
  `domain/research.py:1172` is renamed/deleted. Proof: import guard
  (`tests/test_unique_toplevel_names.py`) green. Timing: L0.8 already requires
  the rename **before** L0.7 commits `research.py`, or L0 lands red (Part 2
  R1) — if L0 has not done it, W2A T5 is blocked on L0.8, not a substitute.
  The third verdict type `execution/.../risk.py` `RiskCheckResult` is W2D's.
- [ ] **T6 — `PlanSpec(universe, screen, scan, strategy, risk, sizing,
  fill_model)`** frozen with `spec_hash()`; reuses `ScreenSpec`, no new stage
  types where one exists (§0.4). Test:
  `test_plan_spec_hash_is_stable_and_order_independent`.
- [ ] **T7 — Delete unread `StrategyContext.positions` / `balance`** if unread
  (ex-W2C T6, moved to W2A because the fields live in
  `domain/src/tradex_domain/strategy.py:45`; corrections + Part 2 numbering).
  No named test — gate: fresh grep shows no production reader, suite green.
- [ ] **T8 — `instrument_from_id` moves to `domain`** (corrections; clears
  three gateway import edges when W3B later consumes it). No named test —
  gate: function importable from `tradex_domain`, existing callers untouched
  in 2a (they switch in their waves), suite green.
- [ ] **T9 — `fill_model` field on fills** so W3G (wave 6) can set/label it
  (corrections). No named test — gate: field exists on the fill type and
  round-trips through serialization; no default value is invented where the
  sources name none.
- [ ] **T10 — Domain purity: wall-clock/env/file reads out of `domain`**
  (corrections): `paths.py:66` (env read + `mkdir`), `rate_limiting.py:95`
  (`time.monotonic`/`sleep`, locks, process registry — the three rate-limiter
  classes merge here, **not** in W1D), `universe.py:58` (file I/O),
  `clocks.py:24` move behind ports or out of `domain`. Includes R19:
  `AppConfig.runtime_dir` anchored, never cwd-relative — the code is
  `domain/paths.py:38`, moved here from W2D T3 (Part 2 R2–R4). Test:
  `test_runtime_dir_is_absolute_from_any_cwd` (named under W2D T3 in §0.3,
  now executed here). Other files in this task: no named tests — gate: INT's
  wave-2a guard "no wall clock in domain, strategy, execution" passes;
  `LiveClock` behind the port is the one sanctioned wall-clock home and is
  recorded as such. Dead-code deletions (`order_id.py`, `fill_references.py`,
  `fill_fingerprint.py`, corrections list) ride along here: fresh grep first,
  summary of removed importers in hand-off.
- [ ] **T11 — Declare every later-wave journal event in `events.py`** (Part 2
  journal-events rule): `DayAdvanced`, `DayTransitionBlocked`,
  `ProposalCreated`, `ProposalConfirmed`, `ProposalExpired`,
  `ProposalUncertain`, `PlanPromotionRequested`, `PlanPromotionConfirmed`.
  No named test — gate: events importable, and the allowlist guard derives
  its closure from `events.py` so declaring suffices (0009 R06); an event
  discovered later is requested from INT between waves, not added ad hoc.
- [ ] **T12 — Remove wall-clock timestamp defaults from domain types**
  (Part 2 R11; verify E11): `events.py:42`, `execution.py:287`,
  `market.py:137`, `market_builder.py:109` (verify additionally lists
  `market_calendar.py:121`, `clocks.py:24,71`, `protocols.py:275` — same
  task, same rule). Until T12, W0's harness passes all timestamps explicitly
  and its digest fails on any event later than the simulated day (R11). No
  named test — gate: after T12, constructing these types without a timestamp
  is a type error, and the W0 determinism tests stay green with explicit
  timestamps.

## Shims

2a is the shim-heavy wave (Part 2 shim rule + Part 1 alias rule). W2A **keeps
old names as aliases; each alias is removed by the wave that owns its
callers; INT deletes the shim when the last use is gone, at latest at 4c.**

- `SystemClock = LiveClock` (callers: `startup.py` ×6 — W3A removes).
- `protocols.py` re-exports for the new `ports.py` names for one wave
  (verify M1; `TradingClock.advance/is_live` folds in or is dropped, recorded).
- `NSE_HOLIDAYS_2026`, `is_trading_day` stay exported (callers: paper adapter,
  `lake_query.py`, `cli.py`, `feed_recovery.py` — each switches in its wave).
- Old `Signal.metadata` stop/target price keys still read for one wave, with
  the deprecation test (T1); W2C T1 reads `Signal.bracket` from 2b.
- `tradex_domain.events.RiskDecision` keeps its exact module+name forever
  (journal allowlist string) — this is **not** a removable shim.
- Analytics `_round_trips.Trade` stays until W2B deletes it after W2A's
  `tradex_domain.trades` lands (two pairing functions coexist during 2a–2b by
  design, verify/exec-strategy).
- Every shim W2A leaves is listed in its hand-off with the removing wave.

## Review disposition

| Review item | Disposition |
|---|---|
| §A design §2 (`Fill.fees: Money`; drop `Quote.metadata`; limits-load event — no task) | Fixed R10 — first two in W2A T1; "limits loaded once per day, change is an event" has no task in any source — **OPEN** for INT to assign (not silently absorbed) |
| §A design §8 guards ("one fee function", "no wall clock in domain/strategy/execution" — no task) | Fixed R10 — INT wave-2a guard tasks; W2A T10/T12 are the code half that makes the second guard pass |
| §B domain-support E11 (wall-clock defaults; W2A T10 names four other files; event `now()` breaks journal hash) | Fixed R11 — W2A T12 (all eight sites listed); W0 harness mitigation recorded until T12 |
| §B domain-support E12/E13 (second `RiskDecision` on L0 commit; unique-name guard is INT's, `Trade`/`Clock` collide) | Fixed R1/L0.8 for the rename-before-commit half; **OPEN** for INT — `tests/test_unique_toplevel_names.py` allow-list must land with W2A T1/T5, W2A does not own that file |
| §B domain-support E1/E2 (SystemClock 6 callers in `startup.py`; holiday names have 3-package callers — "no caller changed" impossible) | Fixed Part 1 alias rule + R9 — T3/T4 keep aliases, removal by caller-owning waves |
| §B domain-support E3 (`strategy.py` needs W2C as later owner) | Fixed — T7 executed by W2A in 2a (corrections move); W2C consumes the result |
| §B domain-support E4 (`events.py` owners W1A/W2A only; W3C/W4B/W4D/W3G add events) | Fixed — T11 declares all later-wave events in 2a; later discoveries via INT |
| §B domain-support E5–E7 (`paths.py`/`rate_limiting.py`/`universe.py` impurity, wrong layer) | Fixed — T10 (move behind ports/out; INT records any layer exemption) |
| §B domain-support E8–E10 (dead `order_id`/`fill_references`/`fill_fingerprint`) | Fixed — manifest `delete` ×3, executed in T10 with fresh grep |
| §B domain-support E15 (`tests/domain/test_order_status.py` tests the kill switch, W2A-owned) | **OPEN/Deferred** — file is W2A's in the manifest but tests W1A's kill switch; INT/W1A to re-home at merge (W2A lists, does not silently move another wave's subject) |
| §B domain-support E30/E31 (`constants.py` layer-mixed; `market_builder.py` defaults volume 0 / ts now) | Partially Fixed — `market_builder` defaults are in T12's scope; `constants.py` split/exemption is **OPEN** for INT (no task in sources assigns the split) |
| §B domain-support M1–M18 (port/clock/trade/limits/bracket merges; `_round_trips` to domain; session predicate copies) | Fixed as T1/T3/T9/T11 + alias plan; weekday-rule copies outside `domain/` listed per-owner in T4 |
| §B domain-support contracts C1–C11 (Bracket pair/`Price`; `candle_ts` vs `timestamp`; third identity carrier; `closed` default; frozen `RiskLimits` with callable; ports-vs-protocols; `LiveClock` exemption; `pair_round_trips` drops MAE/MFE bars) | Fixed where sources decide: C1→C3 pair rule in T1; C5→C5 corrections (fail-closed, no defaults — W2D); C7→ports fold in T1. **OPEN/recorded:** C2/C3 (rename vs second field — W2A records the migration in T1's deprecation test), C4 (`closed`/`session_date` defaults — recorded choice, T1), C8 (`LiveClock` exemption — recorded in T10), C11 (no bars parameter — T2 note). W2A must not invent resolutions beyond recording them |
| §B exec-strategy: `RiskDecision` row (`events.py:182` must keep module/name; rename `research.py` one; third copy in `risk.py`) | Fixed — T5 (allowlist name preserved; `risk.py` copy is W2D's) |
| §B exec-strategy: `IndicatorValue` defined nowhere; `build_indicator(spec)` needs params | Fixed — `IndicatorValue` in W2A Produces/T1; params signature is W2B's task |
| §B exec-strategy: W3G "every fill carries `fill_model`" — no such field | Fixed Part 1 — W2A T9 (in wave 2a, well before wave 6) |
| §C3 (W2D T3 implemented in `domain/paths.py`, W2A's file) | Fixed R2–R4 — task moved into W2A T10 |
| §C6 (2a gate "no caller changed" vs T3 removing SystemClock callers) | Fixed R9 — gate rewritten to aliases + green suite |
| §C7 (W2A numbering gaps: T1–T6, T8–T10, no T7) | Fixed Part 2 numbering — T7/T11/T12 assigned as above; no gaps remain |
| §C10 (§5 Files lines vs manifest) | Fixed by manifest authority — counts above |
| §D5 (2b risk-limits wiring; `chart.py:259` builds `RiskManager()` bare) | Not W2A — gate test is 2b's (`test_every_configured_limit_reaches_risk_manager`, R8); W2A's `RiskLimits` type is a Produces input. The `:259` line correction (review §E) is noted for INT |

## Handoff checklist (master §2)

- [ ] Own-environment check passes before any test run (editable-venv assert).
- [ ] `check_ownership.py W2A <base-commit>` clean — only `domain/**` plus
  `tests/domain/**` changed; `events.py` touched only as the W2A (second)
  owner after W1A's merge.
- [ ] `.venv/bin/lint-imports` 0/0 with **empty** `ignore_imports`; ruff and
  mypy ratchets not risen; coverage floor 85% held.
- [ ] Full suite green (`pytest trading/tests tests/golden -q -m "not live"`)
  plus `domain/tests` + `tests/domain`; golden hashes unchanged (no listed
  reason exists for 2a).
- [ ] Hand-off lists **every shim/alias left** with its removing wave
  (SystemClock, protocols re-exports, holiday names, metadata keys,
  `_round_trips` coexistence), every outside-owned test broken with reason,
  and the INT-owned items W2A depends on (`test_unique_toplevel_names.py`
  allow-list, the two wave-2a guards, `constants.py` split ruling, E15
  re-home).
- [ ] Dead-code deletions (`order_id`, `fill_references`, `fill_fingerprint`
  + their tests) each backed by a fresh grep recorded in the hand-off.
- [ ] Fresh reviewer pass against this brief; integrator merges alone in 2a,
  runs the full suite + golden hashes, tags `refactor-wave-2a`.
- [ ] Stop conditions: golden hash change without a listed reason, import
  contract failure, or needing another wave's file ⇒ report to INT.
