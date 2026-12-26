# Intraday Edge Funnel (Phase 1: server and wiring) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Raw candidates are imported, measured and gated on the server, everything the user enters is saved durably, and the existing page reads and writes that state.

**Architecture:** The pure desk package (`tradex_application.desk`) gains user attestations, a day roll and a state codec. The interfaces layer gains an evidence gatherer over the market-data services already on `app.state`, a durable desk store, and three routes (import, refresh, state PUT). The frontend's placeholder import and no-op save are replaced by calls to those routes.

**Tech Stack:** Python 3.13, FastAPI, pydantic, sqlite (`WorkspaceStore`), pytest; React 19 + TypeScript, vitest.

**Spec:** `docs/superpowers/specs/2026-12-18-intraday-edge-framework-conformance-design.md` (phase 1). Source framework: `docs/superpowers/specs/2026-12-18-intraday-edge-framework-source.md`. Phases 2 (the four screens) and 3 (demo days) get their own plans after this one lands, because they are written against the wire shapes this plan creates.

## Global Constraints

- Gate thresholds and the sizer do not change. `evaluate_gates` and `plan_position` bodies are not edited.
- Order placement is out of scope. `Desk(source=lambda _cid: None)` in `fastapi_app.py`, and the propose, confirm and cancel routes, stay exactly as they are.
- The only VWAP, opening-range and pace maths is `desk/candidate.py` and `desk/indicators.py`. No route or SQL re-derives them.
- A measured field is never preset to a safe value. An input that could not be fetched is unknown and fails closed.
- Circuit-prone is user-answered: `None` (unanswered) rejects on gate 3.
- Gate 4 freshness = measured news evidence AND the user's confirmation.
- Corporate action verified = measured ex-date OR the user's attestation.
- Raw import is capped at 30 symbols per request. The watchlist is capped at 5.
- Desk state is stored in its own sqlite file, layout id `intraday-edge:desk`. Browser storage is never the source of truth.
- Session bars handed to `assemble_candidate` are IST wall-clock strings `YYYY-MM-DDTHH:MM:SS`.
- Run Python tests in place with `.venv/bin/python -m pytest ...` from the repo root. The shared venv is an editable install of the main checkout; a worktree run does not exercise worktree edits (`CLAUDE.md`, standing lesson 1).
- **Uncommitted work.** On 2026-12-18 these files this plan edits already had uncommitted changes: `interfaces/src/tradex_interfaces/fastapi_app.py`, `interfaces/contracts/schema.json`, `vibe-trading/frontend/lib/api.ts`, `vibe-trading/frontend/lib/intradayEdge.ts`, `vibe-trading/frontend/pages/IntradayEdge.tsx`, `vibe-trading/shared/generated/api.ts`. The owner commits or stashes them before task 1. No commit step in this plan may sweep in changes it did not make.

## Review Focus

1. **Unreadable stored state at boot** (corrupt blob, or a newer `v`). Expected: desk routes answer 503 and the file is left untouched; the server never starts empty and overwrites it. Test in Task 4.
2. **A save built from an older candidate list**, sent after an import added candidates. Expected: 409, and the imported candidates survive. Test in Task 7.
3. **Import when today has no session bars** (weekend, holiday, before 09:30). Expected: the candidate is stored with the last session's evidence and its session day; with fewer than two session bars gate 5 fails closed; no exception. Test in Task 6.
4. **A symbol no source recognises** (typo, delisted). Expected: nothing is stored for it and it is reported under `import_errors`; the other symbols in the request still import. Test in Task 7.
5. **Two imports at once** (double click). Expected: one candidate per symbol and no lost update. Test in Task 7.

## File Structure

| File | Responsibility |
|---|---|
| `application/src/tradex_application/desk/types.py` (modify) | add `Attestations` |
| `application/src/tradex_application/desk/workspace.py` (modify) | `effective_candidate`, attestation intents, server-owned status, cap, chasing rule, `roll_trading_day`, banner flag |
| `application/src/tradex_application/desk/state_codec.py` (create) | `DeskState` to and from a JSON blob |
| `domain/src/tradex_domain/universe.py` (modify) | `universe_industries` |
| `interfaces/src/tradex_interfaces/desk_store.py` (create) | durable load and save of desk state |
| `interfaces/src/tradex_interfaces/desk_evidence.py` (create) | gather `CandidateInputs` from market-data services |
| `interfaces/src/tradex_interfaces/routes/restrictions.py` (modify) | extract `restrictions_for` |
| `interfaces/src/tradex_interfaces/routes/desk.py` (modify) | state PUT, import, refresh |
| `interfaces/src/tradex_interfaces/contracts.py` (modify) | request and response models |
| `interfaces/src/tradex_interfaces/fastapi_app.py` (modify) | bind store and sources |
| `vibe-trading/frontend/lib/api.ts`, `lib/intradayEdge.ts`, `pages/IntradayEdge.tsx` (modify) | call the routes |

---

### Task 1: Attestations overlay

**Files:**
- Modify: `application/src/tradex_application/desk/types.py`
- Modify: `application/src/tradex_application/desk/workspace.py` (`HydratableCandidate`, `hydrate_workspace`)
- Modify: `application/src/tradex_application/desk/__init__.py` (export the two new names)
- Test: `application/tests/test_desk_attestations.py`, `application/tests/test_desk_framework_pins.py`

**Interfaces:**
- Produces:
  ```python
  # types.py
  @dataclass(frozen=True, slots=True)
  class Attestations:
      circuit_prone: bool | None = None        # None = unanswered
      catalyst_type: str | None = None         # None = use the measured classification
      catalyst_description: str = ""
      fresh_news_confirmed: bool = False
      corporate_action_verified: bool = False

  # workspace.py
  class HydratableCandidate:  # three new fields, all defaulted
      attest: Attestations = Attestations()
      source: str = ""                          # e.g. "Top Gainers", "Manual"
      evidence: Mapping[str, Any] | None = None # display only; gates never read it

  def effective_candidate(rec: HydratableCandidate) -> Candidate | None
  ```
- `rec.candidate` always holds measured values. `effective_candidate` returns `None` when `rec.candidate` is `None`, otherwise `replace(rec.candidate, ...)` with: `is_circuit_prone = attest.circuit_prone`; `is_fresh_news = candidate.is_fresh_news and attest.fresh_news_confirmed`; `corporate_action_verified = candidate.corporate_action_verified or attest.corporate_action_verified`; `catalyst_type = attest.catalyst_type or candidate.catalyst_type`.
- `hydrate_workspace` evaluates gates, the plan and the no-trade verdict on `effective_candidate(rec)`, and the hydrated record carries the effective candidate.

- [ ] **Step 1: Write the failing tests**

```python
# application/tests/test_desk_attestations.py
from dataclasses import replace

from tradex_application.desk.gates import evaluate_gates
from tradex_application.desk.types import Attestations, Candidate, MarketEvidence
from tradex_application.desk.workspace import HydratableCandidate, effective_candidate

MARKET = MarketEvidence(price=500.0, day_change_pct=2.0, avg_daily_volume=5_200_000,
                        bid_price=500.0, ask_price=500.05, atr14=9.5, beta=1.4)
MEASURED = Candidate(symbol="EXAMPLEBANK", planned_entry=500.0, planned_stop_loss=495.0,
                     planned_quantity=0, is_circuit_prone=None, is_t2t=False,
                     is_low_free_float=False, corporate_action_verified=False,
                     catalyst_type="Quarterly Results", is_fresh_news=True,
                     vwap_status="Above VWAP (Support Holding)",
                     orb_breakout_with_volume=True,
                     relative_strength_vs_nifty="Strong Outperformer")

def rec(**attest):
    return HydratableCandidate("EXAMPLEBANK", "EXAMPLEBANK", "Banking",
                               candidate=MEASURED, market=MARKET,
                               attest=Attestations(**attest))

def test_unanswered_circuit_prone_rejects_on_gate_3():
    gate = evaluate_gates(effective_candidate(rec(fresh_news_confirmed=True)), MARKET)
    assert gate.restrictions_passed is False
    assert "Gate 3: Circuit status unverified (core directory did not say)" in gate.auto_reject_reasons

def test_answering_no_and_confirming_freshness_passes_five_of_five():
    gate = evaluate_gates(effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True)), MARKET)
    assert gate.passed_count == 5 and gate.auto_rejected is False

def test_freshness_needs_measured_news_and_the_confirmation():
    assert effective_candidate(rec(circuit_prone=False)).is_fresh_news is False
    stale = HydratableCandidate("X", "X", "Banking", candidate=replace(MEASURED, is_fresh_news=False),
                                market=MARKET, attest=Attestations(fresh_news_confirmed=True))
    assert effective_candidate(stale).is_fresh_news is False

def test_corporate_action_is_measured_or_attested():
    assert effective_candidate(rec(corporate_action_verified=True)).corporate_action_verified is True
    assert effective_candidate(rec()).corporate_action_verified is False

def test_attested_catalyst_type_overrides_the_measured_one():
    assert effective_candidate(rec(catalyst_type="Sector News")).catalyst_type == "Sector News"
    assert effective_candidate(rec()).catalyst_type == "Quarterly Results"

def test_overlay_is_idempotent():
    once = effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True))
    twice = effective_candidate(replace(rec(circuit_prone=False, fresh_news_confirmed=True), candidate=once))
    assert once == twice

# application/tests/test_desk_framework_pins.py  (existing behaviour the design says must hold;
# these pass before any change and stay as pins)
def test_framework_demo_textile_stock_is_rejected_on_gate_1():
    thin = replace(MARKET, day_change_pct=12.0, avg_daily_volume=25_000)
    gate = evaluate_gates(effective_candidate(rec(circuit_prone=False, fresh_news_confirmed=True)), thin)
    assert gate.liquidity_passed is False and gate.auto_rejected is True
    assert "Gate 1: Low avg daily volume (< 1,00,000 shares)" in gate.auto_reject_reasons

@pytest.mark.parametrize("stop", [495.0, 490.0])
def test_sizer_keeps_risk_plus_charges_inside_the_budget(stop):
    plan = plan_position(Candidate(symbol="X", planned_entry=500.0, planned_stop_loss=stop,
                                   planned_quantity=0, total_capital=100_000, max_risk_pct=1.0), WIDE_LIMITS)
    assert plan.calculated_quantity * plan.risk_per_share + plan.fees_at_stop <= 1000.0
    assert plan.calculated_quantity < 1000.0 / plan.risk_per_share      # fewer than the fee-free 200 / 100

def test_a_wider_stop_about_halves_the_quantity():
    q = lambda stop: plan_position(Candidate(symbol="X", planned_entry=500.0, planned_stop_loss=stop,
                                             planned_quantity=0, total_capital=100_000, max_risk_pct=1.0),
                                   WIDE_LIMITS).calculated_quantity
    assert abs(q(490.0) - q(495.0) / 2) <= 1
```

`WIDE_LIMITS` is a `RiskLimits` with `max_order_value` of 10 crore so the order-value cap does not bind. On the fee schedule of 2026-12-18 the two quantities are 181 and 91.

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest application/tests/test_desk_attestations.py -q`
Expected: FAIL, `ImportError: cannot import name 'Attestations'`

- [ ] **Step 3: Implement `Attestations`, the three `HydratableCandidate` fields and `effective_candidate`; switch `hydrate_workspace` to the effective candidate**

- [ ] **Step 4: Run the desk suite**

Run: `.venv/bin/python -m pytest application/tests -q -k desk`
Expected: PASS, including the pre-existing `test_desk_workspace.py`

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/desk/types.py application/src/tradex_application/desk/workspace.py application/src/tradex_application/desk/__init__.py application/tests/test_desk_attestations.py
git commit -m "feat(desk): user attestations overlay measured gate evidence"
```

---

### Task 2: Intents for attestations; server-owned status; cap; chasing rule

**Files:**
- Modify: `application/src/tradex_application/desk/workspace.py` (`apply_intents`, `_new_candidate_from_put`)
- Test: `application/tests/test_desk_intents.py`

**Interfaces:**
- Consumes: `Attestations`, `effective_candidate` (Task 1).
- Produces:
  ```python
  MAX_WATCHLIST = 5
  CATALYST_TYPES = ("Quarterly Results", "Sector News", "Global Cues", "None")
  class WatchlistCapError(ValueError): ...       # message: "Watchlist is capped at 5 active stocks."
  class ChasingNotConfirmedError(ValueError): ... # message: "<SYMBOL> is up 10% or more: confirm liquidity and setup before adding it to the watchlist."
  def apply_intents(current: DeskState, body: Mapping[str, Any] | None) -> DeskState  # signature unchanged
  ```
- Client shape, per candidate: `"attest": {"circuitProne": true|false|null, "catalystType": <one of CATALYST_TYPES>, "catalystDescription": str, "freshNewsConfirmed": bool, "corporateActionVerified": bool}`. Each key is optional; a wrong type or an unknown catalyst type is ignored. `"catalystType": "None"` stores `None`.
- `ACTIVE_TRADE` is no longer accepted from the client: an existing candidate keeps its server status, a new id starts `RAW`. `order_id`, `cancel_idempotency_key`, `submission_uncertain` stay server-owned (already the case).
- After applying, count candidates whose status is `FINAL_WATCHLIST` or `ACTIVE_TRADE`. More than `MAX_WATCHLIST` raises `WatchlistCapError`.
- A candidate moving to `FINAL_WATCHLIST` in this call, with `market.day_change_pct >= EXTENDED_DAY_CHANGE_PCT` and `candidate.chasing_confirmed` false after the call's own `chasingConfirmed` intent is applied, raises `ChasingNotConfirmedError`.

- [ ] **Step 1: Write the failing tests**

```python
# application/tests/test_desk_intents.py  (helpers: state_with(n_watch, ...) builds a DeskState
# with DeskDay("2026-12-18") and candidates c0..cN carrying MEASURED/MARKET from Task 1's test)
def test_attest_intents_are_stored():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {
        "circuitProne": False, "catalystType": "Sector News", "catalystDescription": "RBI policy",
        "freshNewsConfirmed": True, "corporateActionVerified": True}}]})
    assert out.candidates[0].attest == Attestations(False, "Sector News", "RBI policy", True, True)

def test_circuit_prone_null_clears_the_answer():
    answered = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {"circuitProne": False}}]})
    cleared = apply_intents(answered, {"candidates": [{"id": "c0", "attest": {"circuitProne": None}}]})
    assert cleared.candidates[0].attest.circuit_prone is None

def test_unknown_catalyst_type_is_ignored():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {"catalystType": "Telegram tip"}}]})
    assert out.candidates[0].attest.catalyst_type is None

def test_measured_fields_cannot_be_set_through_attest():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "attest": {"isT2T": False}, "isT2T": False}]})
    assert out.candidates[0].candidate == STATE.candidates[0].candidate

def test_client_cannot_set_active_trade():
    out = apply_intents(STATE, {"candidates": [{"id": "c0", "status": "ACTIVE_TRADE"},
                                               {"id": "new1", "symbol": "NEW1", "status": "ACTIVE_TRADE"}]})
    assert [c.status for c in out.candidates] == ["RAW", "RAW"]

def test_sixth_watchlist_stock_is_refused():
    with pytest.raises(WatchlistCapError, match="capped at 5"):
        apply_intents(state_with(n_watch=5, n_raw=1), {"candidates": [
            *({"id": f"c{i}"} for i in range(5)), {"id": "c5", "status": "FINAL_WATCHLIST"}]})

def test_promoting_an_extended_mover_needs_the_chasing_confirmation():
    hot = state_with(n_raw=1, day_change_pct=12.0, chasing_confirmed=False)
    with pytest.raises(ChasingNotConfirmedError, match="C0 is up 10% or more"):
        apply_intents(hot, {"candidates": [{"id": "c0", "status": "FINAL_WATCHLIST"}]})
    ok = apply_intents(hot, {"candidates": [{"id": "c0", "status": "FINAL_WATCHLIST", "chasingConfirmed": True}]})
    assert ok.candidates[0].status == "FINAL_WATCHLIST"
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest application/tests/test_desk_intents.py -q`
Expected: FAIL, `ImportError: cannot import name 'WatchlistCapError'`

- [ ] **Step 3: Implement the constants, the two errors and the `apply_intents` changes**

- [ ] **Step 4: Run the desk suite**

Run: `.venv/bin/python -m pytest application/tests -q -k desk`
Expected: PASS. If a pre-existing test asserts a client-set `ACTIVE_TRADE`, change that assertion to `RAW` and say so in the commit body.

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/desk/workspace.py application/tests/test_desk_intents.py
git commit -m "feat(desk): attestation intents; status, cap and chasing rule enforced on save"
```

---

### Task 3: Day roll and the no-trade banner flag

**Files:**
- Modify: `application/src/tradex_application/desk/workspace.py`
- Test: `application/tests/test_desk_day_roll.py`

**Interfaces:**
- Produces:
  ```python
  def roll_trading_day(state: DeskState, today: date) -> DeskState
  class HydratedWorkspace:  # one new field
      no_trade_banner: bool
  ```
- `roll_trading_day`: when `state.trading_day is None`, return `replace(state, trading_day=DeskDay(date=today.isoformat()))`. When `today.isoformat() > state.trading_day.date` and `tradex_domain.market_calendar.is_trading_day(today)`: append `ArchivedDay(old_date, symbols of FINAL_WATCHLIST and ACTIVE_TRADE candidates)` to `archived_days` (skip when there are none), keep `journal_entries`, `archived_days`, `revenge_cooldown_active`, `last_loss_symbol`, `sectors`, `active_demo`, and every candidate whose `order_id` is not `None`; drop the other candidates and `news_events`; set a fresh `DeskDay(date=today.isoformat())`. Otherwise return `state` unchanged (the same object).
- `no_trade_banner = is_no_trade_day and (routine_progress.five_point_filter_done or manual_no_trade_override)`.

- [ ] **Step 1: Write the failing tests**

```python
# application/tests/test_desk_day_roll.py
FRI, SAT, MON = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 21)

def test_first_use_starts_a_day():
    assert roll_trading_day(DeskState(), FRI).trading_day == DeskDay(date="2026-12-18")

def test_same_day_and_weekend_do_not_roll():
    s = friday_state()            # 2 watchlist, 3 raw, 1 with order_id="o1", news, journal, cooldown on
    assert roll_trading_day(s, FRI) is s
    assert roll_trading_day(s, SAT) is s

def test_next_trading_day_archives_and_resets():
    out = roll_trading_day(friday_state(), MON)
    assert out.trading_day == DeskDay(date="2026-12-21")
    assert out.archived_days[-1] == ArchivedDay("2026-12-18", ("W1", "W2"))
    assert [c.id for c in out.candidates] == ["HELD"]          # only the one holding an order
    assert out.news_events == ()
    assert out.journal_entries == friday_state().journal_entries
    assert out.revenge_cooldown_active is True

def test_banner_waits_for_step_4():
    ws = hydrate_workspace(state_all_rejected(five_point_filter_done=False), LIMITS)
    assert ws.is_no_trade_day is True and ws.no_trade_banner is False
    ws = hydrate_workspace(state_all_rejected(five_point_filter_done=True), LIMITS)
    assert ws.no_trade_banner is True

def test_manual_override_shows_the_banner_at_once():
    assert hydrate_workspace(state_all_rejected(manual_no_trade_override=True), LIMITS).no_trade_banner is True
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest application/tests/test_desk_day_roll.py -q`
Expected: FAIL, `ImportError: cannot import name 'roll_trading_day'`

- [ ] **Step 3: Implement `roll_trading_day` (reuse `build_blank_fresh_day`) and `no_trade_banner`**

- [ ] **Step 4: Run** `.venv/bin/python -m pytest application/tests -q -k desk` — Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/desk/workspace.py application/tests/test_desk_day_roll.py
git commit -m "feat(desk): daily roll on the next trading day; no-trade banner waits for step 4"
```

---

### Task 4: State codec and durable store

**Files:**
- Create: `application/src/tradex_application/desk/state_codec.py`
- Create: `interfaces/src/tradex_interfaces/desk_store.py`
- Test: `application/tests/test_desk_state_codec.py`, `interfaces/tests/test_desk_store.py`

**Interfaces:**
- Produces:
  ```python
  # state_codec.py
  CODEC_VERSION = 1
  class DeskBlobError(ValueError): ...
  def state_to_blob(state: DeskState) -> dict[str, Any]      # {"v": 1, "state": {...}}; JSON-serialisable
  def state_from_blob(blob: Mapping[str, Any]) -> DeskState  # raises DeskBlobError on a missing or different "v", or a malformed body

  # desk_store.py
  LAYOUT_ID = "intraday-edge:desk"
  class DeskStateStore:
      def __init__(self, db_path: str | Path) -> None        # owns its own WorkspaceStore(db_path)
      def load(self) -> tuple[DeskState, int]                 # (DeskState(), 0) when nothing is stored; raises DeskBlobError
      def save(self, state: DeskState, intent_rev: int) -> None
      def close(self) -> None
  def default_desk_db_path() -> str   # env TRADEX_DESK_DB, else str(default_runtime_dir() / "desk.sqlite")
  ```
- `position_plan` is derived and is not stored; it loads as `None`. `MarketEvidence` non-finite floats are stored as `null` and load as `float("nan")`.
- The stored blob is `{"v": 1, "intent_rev": n, "state": {...}}`. `save` always writes with `force=True`: this process is the only writer, and the client-facing revision is `intent_rev`, not the sqlite row revision (Task 5 explains why).

- [ ] **Step 1: Write the failing tests**

```python
# application/tests/test_desk_state_codec.py
def test_round_trip_keeps_everything_but_the_derived_plan():
    s = rich_state()   # trading day with macro + routine, 2 sectors, 2 candidates (one with attest,
                       # source, evidence, order_id), journal entry, archived day, cooldown, news event
    back = state_from_blob(json.loads(json.dumps(state_to_blob(s))))
    assert back == replace(s, candidates=tuple(replace(c, position_plan=None) for c in s.candidates))

def test_non_finite_market_values_survive():
    back = state_from_blob(json.loads(json.dumps(state_to_blob(state_with_nan_price()))))
    assert math.isnan(back.candidates[0].market.price)

@pytest.mark.parametrize("blob", [{}, {"v": 2, "state": {}}, {"v": 1, "state": {"candidates": "x"}}])
def test_unreadable_blob_raises(blob):
    with pytest.raises(DeskBlobError):
        state_from_blob(blob)

# interfaces/tests/test_desk_store.py
def test_empty_store_loads_a_blank_state(tmp_path):
    assert DeskStateStore(tmp_path / "desk.sqlite").load() == (DeskState(), 0)

def test_state_survives_reopening_the_file(tmp_path):
    a = DeskStateStore(tmp_path / "desk.sqlite"); a.save(rich_state(), 7); a.close()
    state, rev = DeskStateStore(tmp_path / "desk.sqlite").load()
    assert rev == 7 and state.journal_entries == rich_state().journal_entries

def test_unreadable_blob_raises_and_is_left_untouched(tmp_path):
    path = tmp_path / "desk.sqlite"
    WorkspaceStore(path).put(LAYOUT_ID, {"v": 99, "state": {}}, None, True)
    with pytest.raises(DeskBlobError):
        DeskStateStore(path).load()
    assert WorkspaceStore(path).get(LAYOUT_ID)["data"] == {"v": 99, "state": {}}
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest application/tests/test_desk_state_codec.py interfaces/tests/test_desk_store.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'tradex_application.desk.state_codec'`

- [ ] **Step 3: Implement the codec and the store**

Encode with `dataclasses.asdict`; decode by constructing each dataclass explicitly (no `**blob` splat onto a dataclass, so an unexpected key cannot become an attribute). Wrap `KeyError`, `TypeError`, `ValueError` from decoding in `DeskBlobError`.

- [ ] **Step 4: Run** the two test files — Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add application/src/tradex_application/desk/state_codec.py interfaces/src/tradex_interfaces/desk_store.py application/tests/test_desk_state_codec.py interfaces/tests/test_desk_store.py
git commit -m "feat(desk): durable desk state in its own sqlite file"
```

---

### Task 5: Bind the store; `GET` returns the whole workspace; `PUT /api/desk/state`

**Files:**
- Modify: `interfaces/src/tradex_interfaces/contracts.py` (`DeskWorkspaceResponse`, new `DeskStatePutRequest`)
- Modify: `interfaces/src/tradex_interfaces/routes/desk.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (the desk-state block that carries the `shortcut: in memory` comment)
- Test: `interfaces/tests/test_desk_state_routes.py`; update `interfaces/tests/test_desk_state_bound.py`

**Interfaces:**
- Consumes: `DeskStateStore`, `default_desk_db_path`, `DeskBlobError` (Task 4); `roll_trading_day`, `apply_intents`, `WatchlistCapError`, `ChasingNotConfirmedError`, `hydrate_workspace` (Tasks 2, 3).
- Produces:
  ```python
  class DeskStatePutRequest(_Strict):
      revision: int
      state: dict[str, Any]

  class DeskWorkspaceResponse(VersionedResponse):   # new fields, all defaulted
      revision: int = 0
      no_trade_banner: bool = False
      trading_day: dict[str, Any] | None = None
      news_events: list[Any] = Field(default_factory=list)
      journal_entries: list[dict[str, Any]] = Field(default_factory=list)
      archived_days: list[dict[str, Any]] = Field(default_factory=list)
      revenge_cooldown_active: bool = False
      last_loss_symbol: str | None = None
      guardrails: list[dict[str, Any]] = Field(default_factory=list)
      journal_analytics: dict[str, Any] | None = None
      import_errors: dict[str, list[str]] = Field(default_factory=dict)

  # routes/desk.py
  class DeskBinding(Protocol):            # replaces the state_provider/state_sink pair for the desk router
      limits: RiskLimits
      lock: asyncio.Lock                  # every read-modify-write of desk state holds it
      def get(self) -> tuple[DeskState, int]: ...                       # (state, intent_rev)
      def set(self, state: DeskState, *, bump: bool) -> int: ...        # persists; returns intent_rev
  def create_desk_router(desk: Desk | None = None, *, binding: DeskBinding | None = None,
                         evidence: Any | None = None, today: Callable[[], date] = ...) -> APIRouter
  def workspace_response(hydrated: HydratedWorkspace, revision: int, **extra: Any) -> DeskWorkspaceResponse
  ```
- `today` defaults to the IST calendar date (`datetime.now(IST).date()`); tests inject a fixed date.
- `GET /api/desk/state`: under the lock, `roll_trading_day`; when it changed the state, `set(..., bump=True)`; respond with `workspace_response`.
- `PUT /api/desk/state`: under the lock, roll the day (bumping as above); `body.revision != current intent_rev` gives **409** with `detail={"message": "stale revision", "revision": <current>}`; otherwise `apply_intents`, `set(..., bump=True)`, respond like `GET`. `WatchlistCapError` and `ChasingNotConfirmedError` give **422** with the error's message as `detail`; nothing is saved.
- **Why `intent_rev`, not the sqlite revision:** heatmap sync and refresh write measured values every minute or so. If those bumped the revision the browser holds, every user save would 409. `intent_rev` moves only when the candidate set changes or a user save lands.
- `create_desk_router` drops its `state_provider`/`state_sink` parameters; its `/workspace/heatmap` handler uses the binding with `set(state, bump=False)`. `create_market_overview_router` keeps its signature, and `fastapi_app.py` passes it lambdas over the same binding (`bump=False`). `interfaces/tests/test_desk_options_routes.py` constructs the router with `state_provider=lambda: (DeskState(), _LIMITS)`; change that call to pass an in-memory binding. `interfaces/tests/test_phase0_defects.py` passes neither and needs no change.
- `fastapi_app.py`: build `DeskStateStore(default_desk_db_path())` and `load()` it. `DeskBlobError` leaves the binding unbound (routes answer 503, as with a missing risk policy) and logs an error naming the file. Delete the `shortcut: in memory` comment.

- [ ] **Step 1: Write the failing tests**

```python
# interfaces/tests/test_desk_state_routes.py   (fixture `client`: TestClient(create_app()) with the
# _RISK env from test_desk_state_bound.py and TRADEX_DESK_DB=tmp_path/"desk.sqlite")
def test_get_returns_revision_and_todays_trading_day(client):
    body = client.get("/api/desk/state").json()
    assert body["revision"] >= 1 and body["trading_day"]["date"]

def test_put_saves_macro_journal_and_routine(client, reopen):
    rev = client.get("/api/desk/state").json()["revision"]
    r = client.put("/api/desk/state", json={"revision": rev, "state": {
        "tradingDay": {"macroContext": {"usMarketsChangePct": 1.2, "giftNiftyBias": "Positive",
                                        "crudeOilTrend": "Down", "dollarIndexTrend": "Flat"},
                       "routineProgress": {"preMarketPrepDone": True}},
        "journalEntries": [{"id": "jrn_001", "date": "2026-12-18", "symbol": "EXAMPLEBANK",
                            "criteriaScore": "5/5", "entry": 500, "stopLoss": 495,
                            "result": "Profit", "pnl": 2000, "processFollowed": True}]}})
    assert r.status_code == 200 and r.json()["revision"] == rev + 1
    assert r.json()["trading_day"]["macro_context"]["overall_sentiment"] == "Bullish"
    again = reopen().get("/api/desk/state").json()          # a second create_app() on the same file
    assert again["journal_entries"][0]["id"] == "jrn_001"
    assert again["trading_day"]["routine_progress"]["pre_market_prep_done"] is True

def test_stale_revision_is_refused_and_nothing_changes(client):
    rev = client.get("/api/desk/state").json()["revision"]
    client.put("/api/desk/state", json={"revision": rev, "state": {"revengeCooldownActive": True}})
    r = client.put("/api/desk/state", json={"revision": rev, "state": {"revengeCooldownActive": False}})
    assert r.status_code == 409 and r.json()["detail"]["revision"] == rev + 1
    assert client.get("/api/desk/state").json()["revenge_cooldown_active"] is True

def test_heatmap_sync_does_not_move_the_revision(client):
    rev = client.get("/api/desk/state").json()["revision"]
    client.post("/api/desk/workspace/heatmap", json={"as_of": "2026-12-18", "sectors": [{"sector": "IT", "status": "Strong"}]})
    assert client.get("/api/desk/state").json()["revision"] == rev

def test_unreadable_store_leaves_the_desk_unbound_and_the_file_alone(tmp_path, monkeypatch):
    path = tmp_path / "desk.sqlite"
    WorkspaceStore(path).put("intraday-edge:desk", {"v": 99, "state": {}}, None, True)
    monkeypatch.setenv("TRADEX_DESK_DB", str(path))       # plus the _RISK env
    assert TestClient(create_app()).get("/api/desk/state").status_code == 503
    assert WorkspaceStore(path).get("intraday-edge:desk")["data"] == {"v": 99, "state": {}}
```

`US +1.2, GIFT Positive, crude Down, dollar Flat` scores 2 + 1 + 0.5 = 3.5, which `classify_macro_sentiment` calls `Bullish`.

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/test_desk_state_routes.py -q`
Expected: FAIL, 405 on `PUT /api/desk/state`

- [ ] **Step 3: Implement the models, the binding, both handlers and the `fastapi_app.py` wiring**

- [ ] **Step 4: Run the interfaces desk tests**

Run: `.venv/bin/python -m pytest interfaces/tests -q -k "desk and not schema"`
Expected: PASS. `test_desk_state_bound.py` needs `TRADEX_DESK_DB` only if the conftest runtime-dir pin does not already isolate it; its two existing assertions must still hold.

- [ ] **Step 5: Commit** (schema regeneration is Task 8)

```bash
git add interfaces/src/tradex_interfaces/contracts.py interfaces/src/tradex_interfaces/routes/desk.py interfaces/src/tradex_interfaces/fastapi_app.py interfaces/tests/test_desk_state_routes.py interfaces/tests/test_desk_state_bound.py
git commit -m "feat(api): desk state is durable and writable with a revision check"
```

---

### Task 6: Evidence gathering

**Files:**
- Modify: `domain/src/tradex_domain/universe.py`
- Modify: `interfaces/src/tradex_interfaces/routes/restrictions.py`
- Create: `interfaces/src/tradex_interfaces/desk_evidence.py`
- Test: `domain/tests/test_universe_industries.py` (beside the existing universe tests), `interfaces/tests/test_desk_evidence.py`

**Interfaces:**
- Produces:
  ```python
  # universe.py
  def universe_industries(name: str = "nifty500", csv_dir: Path | str | None = None) -> dict[str, str]
  # symbol (upper) -> Industry, cash series only, rows with an empty Industry omitted; uses _parse_rows

  # restrictions.py
  async def restrictions_for(session: Any, exchange: str, symbol: str) -> RestrictionsResponse | None
  # the body of get_restrictions; None when the instrument is unknown. The route calls it and 404s on None.

  # desk_evidence.py
  SOURCE_NAMES = ("daily_bars", "nifty_bars", "intraday_bars", "quote", "depth", "news", "restrictions")

  @dataclass(frozen=True, slots=True)
  class EvidenceSources:
      daily_bars: Callable[[str, int], list[Bar]]         # (symbol, days) -> oldest first; "NIFTY 50" for the index
      intraday_bars: Callable[[str, date], list[Bar]]     # (symbol, as_of) -> 15m bars, IST strings, last 7 calendar days
      quote: Callable[[str], Mapping[str, Any]]           # quote_payload shape
      depth: Callable[[str], Mapping[str, Any]]           # depth_payload shape
      news: Callable[[str], list[Mapping[str, Any]]]      # NewsService "items"
      restrictions: Callable[[str], RestrictionsInput | None]
      sector: Callable[[str], str | None]                 # universe Industry

  def gather_inputs(symbol: str, sources: EvidenceSources, *, now_ist: datetime,
                    sector: str | None = None, existing: ExistingCandidate | None = None,
                    catalyst_type: str | None = None, orb_minutes: int = 15,
                    ) -> tuple[CandidateInputs, tuple[str, ...]]     # (inputs, failed source names)
  def build_sources(app_state: Any, session: Any | None) -> EvidenceSources
  ```
- `gather_inputs` rules:
  - Each source call is wrapped: an exception or an empty result puts its name in the failed tuple and leaves that input at the `CandidateInputs` default. It never raises for a source failure.
  - `sector`: the argument, else `sources.sector(symbol)`, else `"Unknown"` (`assemble_candidate` raises on an empty sector).
  - `daily_bars`: 400 days for the symbol and for `"NIFTY 50"` (a failed index fetch is reported as `nifty_bars`).
  - Intraday: the latest day present in the bars is `session_bars`, the day before it `prior_session_bars`, `session_bar_timeframe="15m"`.
  - `now_minutes_ist`: `min(now_ist.hour * 60 + now_ist.minute, 930)` when `now_ist.date()` equals the session-bar day, else `930` (the stored session is complete).
  - Quote: `CandidateQuote(ltp=q["ltp"], prev_close=q["prev_close"], ts=q["ts"], open=(q.get("ohlc") or {}).get("open"))`.
  - Depth: `bid_price=bids[0][0]`, `bid_depth_qty=bids[0][1]`, `ask_price=asks[0][0]`; a side with no levels fails the source.
  - News: `NewsItem(heading, published_time, summary or "", article_link)` per item, order kept.
- `build_sources` adapters (each a plain function over `app_state`): `daily_bars` is `routes.market_overview.datalake_loader(symbol, days)[0]`; `intraday_bars` is `app_state.history.history(f"NSE:{symbol}", "15m", start, end)` (IST midnight seven days before `as_of` to IST midnight after it) with each candle stamped `c.timestamp.astimezone(IST).replace(tzinfo=None).isoformat(timespec="seconds")` and filtered to 09:15 to 15:30; `quote`, `depth`, `news` are `app_state.quotes.quote`, `app_state.depth.depth`, `app_state.news.news([...])["items"]`; `restrictions` maps `restrictions_for` onto `RestrictionsInput(series, is_t2t, free_float_pct, ex_dates, source)` and returns `None` without a session; `sector` is a dict lookup on `universe_industries()` loaded once.

- [ ] **Step 1: Write the failing tests**

```python
# interfaces/tests/test_desk_evidence.py   (fake_sources(**overrides) returns EvidenceSources of
# lambdas over fixture bars: 60 daily bars to Fri 2026-12-18, 15m bars for Thu 17th and Fri 18th)
SAT_NOON = datetime(2026, 12, 19, 12, 0)
FRI_1000 = datetime(2026, 12, 18, 10, 0)

def test_inputs_are_built_from_every_source():
    inputs, failed = gather_inputs("RELIANCE", fake_sources(), now_ist=FRI_1000)
    assert failed == ()
    assert inputs.sector == "Oil Gas & Consumable Fuels"
    assert {b.time[:10] for b in inputs.session_bars} == {"2026-12-18"}
    assert {b.time[:10] for b in inputs.prior_session_bars} == {"2026-12-17"}
    assert inputs.now_minutes_ist == 600
    assert (inputs.bid_price, inputs.ask_price, inputs.bid_depth_qty) == (500.0, 500.05, 1200.0)
    assert inputs.quote == CandidateQuote(ltp=500.0, prev_close=490.0, ts=1766032200000, open=495.0)

def test_a_failed_source_is_reported_not_raised():
    def boom(_): raise RuntimeError("vendor down")
    inputs, failed = gather_inputs("RELIANCE", fake_sources(news=boom, restrictions=lambda s: None), now_ist=FRI_1000)
    assert failed == ("news", "restrictions")
    assert inputs.news == () and inputs.restrictions is None

def test_weekend_uses_the_last_session_as_complete():
    inputs, failed = gather_inputs("RELIANCE", fake_sources(), now_ist=SAT_NOON)
    assert {b.time[:10] for b in inputs.session_bars} == {"2026-12-18"}
    assert inputs.now_minutes_ist == 930

def test_no_session_bars_assembles_and_fails_gate_5_closed():
    inputs, failed = gather_inputs("RELIANCE", fake_sources(intraday_bars=lambda s, d: []), now_ist=FRI_1000)
    assert "intraday_bars" in failed
    assembled = assemble_candidate(inputs, LIMITS)          # must not raise
    assert assembled.metrics is None
    assert assembled.candidate.orb_breakout_with_volume is False

def test_unknown_symbol_gets_a_non_empty_sector():
    inputs, _ = gather_inputs("NOTREAL", fake_sources(sector=lambda s: None), now_ist=FRI_1000)
    assert inputs.sector == "Unknown"

# domain/tests/test_universe_industries.py
def test_industries_come_from_the_csv(tmp_path):
    (tmp_path / "nifty500_list.csv").write_text(
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Example Bank,Financial Services,EXAMPLEBANK,EQ,INE000A01001\n"
        "No Industry,,BLANK,EQ,INE000A01002\n"
        "A Bond,Financial Services,BOND1,N1,INE000A01003\n", encoding="utf-8")
    assert universe_industries("nifty500", tmp_path) == {"EXAMPLEBANK": "Financial Services"}
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/test_desk_evidence.py domain/tests/test_universe_industries.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'tradex_interfaces.desk_evidence'`

- [ ] **Step 3: Implement `universe_industries`, extract `restrictions_for`, write `desk_evidence.py`**

- [ ] **Step 4: Run** the two test files plus `.venv/bin/python -m pytest interfaces/tests -q -k restrictions` — Expected: PASS

- [ ] **Step 5: Check the real adapters once, by hand**

Run (server not needed; the lake must hold RELIANCE):
```bash
.venv/bin/python -c "
from tradex_interfaces.routes.market_overview import datalake_loader
bars, src = datalake_loader('RELIANCE', 400); print(len(bars), src, bars[-1].time)
bars, src = datalake_loader('NIFTY 50', 400); print(len(bars), src)"
```
Expected: two non-zero counts. If `NIFTY 50` returns 0, find the name `datalake_loader` accepts for the index in `routes/market_overview.py` and use it in `gather_inputs`.

- [ ] **Step 6: Commit**

```bash
git add domain/src/tradex_domain/universe.py domain/tests/test_universe_industries.py interfaces/src/tradex_interfaces/routes/restrictions.py interfaces/src/tradex_interfaces/desk_evidence.py interfaces/tests/test_desk_evidence.py
git commit -m "feat(desk): gather candidate evidence from the market-data services"
```

---

### Task 7: Import and refresh routes

**Files:**
- Modify: `interfaces/src/tradex_interfaces/contracts.py`
- Modify: `interfaces/src/tradex_interfaces/routes/desk.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (pass `evidence=build_sources(app.state, session)`)
- Test: `interfaces/tests/test_desk_import_routes.py`

**Interfaces:**
- Consumes: `gather_inputs`, `EvidenceSources` (Task 6); `DeskBinding`, `workspace_response` (Task 5); `assemble_candidate`, `ExistingCandidate`.
- Produces:
  ```python
  class DeskImportRequest(_Strict):
      symbols: list[str] = Field(min_length=1, max_length=30)
      source: str = Field(min_length=1)          # "Top Gainers" | "Top Losers" | "Volume Shockers" | "Manual" | ...
      sector: str | None = None
      catalyst_type: str | None = None           # one of CATALYST_TYPES
      catalyst_description: str | None = None
      orb_minutes: Literal[15, 30] = 15

  class DeskRefreshRequest(_Strict):
      ids: list[str] | None = None               # None = every stored candidate

  POST /api/desk/candidates/import   -> DeskWorkspaceResponse (with import_errors)
  POST /api/desk/candidates/refresh  -> DeskWorkspaceResponse (with import_errors)
  ```
- Candidate id is the cleaned symbol (upper case, `.NS`/`.BO` and an `NSE:` prefix removed).
- Measuring one symbol: `gather_inputs(...)` then `assemble_candidate(inputs, limits)` in a worker thread (`asyncio.to_thread`), at most 8 at a time (`asyncio.Semaphore(8)`). The record is `HydratableCandidate(id, symbol, sector, status, candidate, market, current_price, day_change_pct, attest, source, evidence)` with `evidence = {"name", "session_day", "gap_pct", "nifty_change_pct", "near_52week_extreme", "metrics": asdict(metrics) or None, "news_headlines": [asdict(h)...], "restriction_source", "failed_sources": [...]}`.
- **All sources failed** (`set(failed) == set(SOURCE_NAMES)`): nothing is stored for that symbol; `import_errors[symbol] = list(failed)`. Otherwise the candidate is stored and `import_errors[symbol]` lists its failed sources when there are any.
- Import, new symbol: status `RAW`, `attest=Attestations(catalyst_type=<valid request value or None>, catalyst_description=<request value or "">)`, `source` from the request.
- Import of a symbol already stored, and every refresh: re-measure with `existing=ExistingCandidate(...)` built from the stored candidate's `chasing_confirmed`, `total_capital`, `max_risk_pct`, `planned_stop_loss`, `planned_target`, `side`, `product_mode`, `key_levels_note` (leave `restrictions=None` so restrictions are re-measured); replace `candidate`, `market`, `current_price`, `day_change_pct`, `evidence`; keep `id`, `status`, `attest`, `source`, `order_id`, `cancel_idempotency_key`, `submission_uncertain`. No candidate is ever removed.
- `assemble_candidate` always sets `planned_entry` to the latest price. For a stored candidate whose status is `FINAL_WATCHLIST` or `ACTIVE_TRADE`, the re-measured candidate takes the stored `planned_entry` back, so a plan locked on the watchlist does not drift with every refresh. A `RAW` or `REJECTED` candidate follows the live price.
- The gather-and-assemble work runs outside the binding lock; the merge into state runs inside it, re-reading the current state first. `set(state, bump=<a new id was added>)`. Refresh never bumps.
- Without `evidence` bound, both routes answer 503 `"desk evidence not bound"`.

- [ ] **Step 1: Write the failing tests**

```python
# interfaces/tests/test_desk_import_routes.py   (fixture `client`: create_desk_router mounted on a
# bare FastAPI app with an in-memory DeskBinding, fake_sources from test_desk_evidence.py, today=FRI)
def test_import_measures_and_stores_raw_candidates(client):
    r = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE", "tcs.ns"], "source": "Top Gainers"})
    body = r.json()
    assert r.status_code == 200 and body["import_errors"] == {}
    rows = {c["record"]["id"]: c for c in body["candidates"]}
    assert set(rows) == {"RELIANCE", "TCS"}
    assert rows["RELIANCE"]["record"]["source"] == "Top Gainers"
    assert rows["RELIANCE"]["record"]["market"]["avg_daily_volume"] > 0
    assert rows["RELIANCE"]["record"]["evidence"]["metrics"]["vwap"] > 0

def test_imported_candidate_is_rejected_until_circuit_prone_is_answered(client):
    body = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"}).json()
    row = body["candidates"][0]
    assert row["record"]["status"] == "REJECTED"
    assert "Gate 3: Circuit status unverified (core directory did not say)" in row["gate_result"]["auto_reject_reasons"]
    assert body["no_trade_banner"] is False            # step 4 not ticked yet

def test_failed_news_is_stored_with_unknowns_and_fails_gate_4(client_with(news=boom)):
    body = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"}).json()
    assert body["import_errors"] == {"RELIANCE": ["news"]}
    assert body["candidates"][0]["gate_result"]["catalyst_passed"] is False

def test_symbol_no_source_recognises_is_not_stored(client_with(all_fail_for="NOTREAL")):
    body = client.post("/api/desk/candidates/import", json={"symbols": ["NOTREAL", "RELIANCE"], "source": "Manual"}).json()
    assert sorted(body["import_errors"]["NOTREAL"]) == sorted(SOURCE_NAMES)
    assert [c["record"]["id"] for c in body["candidates"]] == ["RELIANCE"]

def test_second_import_keeps_answers_status_and_plan(client):
    first = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"}).json()
    client.put("/api/desk/state", json={"revision": first["revision"], "state": {"candidates": [
        {"id": "RELIANCE", "attest": {"circuitProne": False}, "positionPlan": {"plannedStopLoss": 480.0}}]}})
    again = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE", "TCS"], "source": "Volume Shockers"}).json()
    rel = next(c for c in again["candidates"] if c["record"]["id"] == "RELIANCE")
    assert rel["record"]["attest"]["circuit_prone"] is False
    assert rel["record"]["source"] == "Top Gainers"
    assert rel["plan"]["planned_stop_loss"] == 480.0

def test_a_save_from_before_an_import_is_refused(client):
    rev = client.get("/api/desk/state").json()["revision"]
    client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"})
    r = client.put("/api/desk/state", json={"revision": rev, "state": {"candidates": []}})
    assert r.status_code == 409
    assert [c["record"]["id"] for c in client.get("/api/desk/state").json()["candidates"]] == ["RELIANCE"]

def test_refresh_remeasures_without_moving_the_revision(client):
    rev = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"}).json()["revision"]
    r = client.post("/api/desk/candidates/refresh", json={})
    assert r.status_code == 200 and r.json()["revision"] == rev

def test_refresh_keeps_the_planned_entry_of_a_watchlist_stock(client_with(passing=True)):
    # fake sources that clear all five gates once circuit-prone and freshness are answered
    first = client.post("/api/desk/candidates/import", json={"symbols": ["RELIANCE"], "source": "Top Gainers"}).json()
    put = client.put("/api/desk/state", json={"revision": first["revision"], "state": {"candidates": [
        {"id": "RELIANCE", "status": "FINAL_WATCHLIST",
         "attest": {"circuitProne": False, "freshNewsConfirmed": True},
         "positionPlan": {"plannedEntry": 505.0}}]}}).json()
    assert put["candidates"][0]["record"]["status"] == "FINAL_WATCHLIST"
    after = client.post("/api/desk/candidates/refresh", json={}).json()
    assert after["candidates"][0]["plan"]["planned_entry"] == 505.0

def test_two_imports_at_once_store_one_candidate_each(client):
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda s: client.post("/api/desk/candidates/import",
                                            json={"symbols": s, "source": "Top Gainers"}),
                      [["RELIANCE", "TCS"], ["TCS", "INFY"]]))
    ids = [c["record"]["id"] for c in client.get("/api/desk/state").json()["candidates"]]
    assert sorted(ids) == ["INFY", "RELIANCE", "TCS"]

def test_more_than_thirty_symbols_is_refused(client):
    r = client.post("/api/desk/candidates/import", json={"symbols": [f"S{i}" for i in range(31)], "source": "Top Gainers"})
    assert r.status_code == 422
```

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest interfaces/tests/test_desk_import_routes.py -q`
Expected: FAIL, 404 on `/api/desk/candidates/import`

- [ ] **Step 3: Implement the two models, a shared `_measure(symbol, existing, ...)` helper, both handlers, and the `fastapi_app.py` `evidence=` wiring**

- [ ] **Step 4: Run** `.venv/bin/python -m pytest interfaces/tests -q -k "desk and not schema"` — Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add interfaces/src/tradex_interfaces/contracts.py interfaces/src/tradex_interfaces/routes/desk.py interfaces/src/tradex_interfaces/fastapi_app.py interfaces/tests/test_desk_import_routes.py
git commit -m "feat(api): import and refresh desk candidates on measured evidence"
```

---

### Task 8: Contract regeneration, a timed live import, docs

**Files:**
- Modify (generated): `interfaces/contracts/schema.json`, `vibe-trading/shared/generated/api.ts`
- Modify: `CLAUDE.md` (the "Intraday Edge (spec 0006)" paragraph)

- [ ] **Step 1: Regenerate the contract**

Run: `cd vibe-trading && npm run gen:api`
Expected: both generated files change; `git diff --stat` shows only desk additions on top of the owner's earlier changes.

- [ ] **Step 2: Run the schema gate**

Run: `.venv/bin/python -m pytest interfaces/tests/test_schema_snapshot_matches.py -q`
Expected: PASS

- [ ] **Step 3: Time a real 30-symbol import** (this is the number the design left unmeasured)

Start the server the project's usual way, then:
```bash
curl -s -o /dev/null -w '%{http_code} %{time_total}s\n' -X POST localhost:8000/api/desk/candidates/import \
  -H 'content-type: application/json' \
  -d "$(.venv/bin/python -c "import json;from tradex_domain.universe import load_universe;print(json.dumps({'symbols':[e.instrument_id.symbol for e in load_universe('nifty50')][:30],'source':'Top Gainers'}))")"
```
Expected: `200` and a time. Record the time, whether live sync was running, and the count of symbols with `import_errors`, in the commit body. If it exceeds 20 seconds, stop and report: the design's fallback (import in the background, fill cards as they arrive) becomes a task, and it is the owner's call.

- [ ] **Step 4: Update `CLAUDE.md`**

In the Intraday Edge paragraph, add: candidates are imported and measured by `POST /api/desk/candidates/import` (`interfaces/.../desk_evidence.py` feeding `assemble_candidate`); desk state is durable in `desk.sqlite` under the runtime dir (`TRADEX_DESK_DB` overrides) with a revision-checked `PUT /api/desk/state`; circuit-prone, catalyst type, news freshness and corporate-action verification are user attestations applied by `effective_candidate`; order proposals from the desk remain unwired.

- [ ] **Step 5: Commit**

```bash
git add interfaces/contracts/schema.json vibe-trading/shared/generated/api.ts CLAUDE.md
git commit -m "chore(contract): regenerate for desk import, refresh and state routes; docs"
```

---

### Task 9: The page reads and writes the server workspace

**Files:**
- Modify: `vibe-trading/frontend/lib/api.ts`
- Modify: `vibe-trading/frontend/lib/intradayEdge.ts` (`fetchIntradayWorkspace`, `saveIntradayWorkspace`, `importIndianCandidateFromMarket`, `refreshIndianCandidate`, `refreshIndianCandidates`, `deskCandidateToView`)
- Modify: `vibe-trading/frontend/pages/IntradayEdge.tsx` (conflict and 422 handling only)
- Test: `vibe-trading/frontend/lib/__tests__/intradayEdge.workspace.test.ts`

**Interfaces:**
- Consumes: the routes and `DeskWorkspaceResponse` fields from Tasks 5 and 7 (types from `shared/generated/api.ts`).
- Produces:
  ```ts
  // api.ts
  putDeskState(body: { revision: number; state: Record<string, unknown> }): Promise<Record<string, unknown>>
  importDeskCandidates(body: { symbols: string[]; source: string; sector?: string; catalyst_type?: string; catalyst_description?: string; orb_minutes?: 15 | 30 }): Promise<Record<string, unknown>>
  refreshDeskCandidates(body: { ids?: string[] }): Promise<Record<string, unknown>>

  // intradayEdge.ts
  export class WorkspaceConflictError extends Error {}        // thrown on 409
  interface IntradayWorkspacePayload { revision: number; importErrors: Record<string, string[]>; /* existing fields */ }
  function workspaceFromWire(wire: Record<string, unknown>): IntradayWorkspacePayload   // the one mapper; all five functions use it
  ```
- `workspaceFromWire` takes `tradingDay` (date, macro context, routine progress, `isNoTradeDay`), `newsEvents`, `journalEntries`, `archivedDays`, `revengeCooldownActive`, `lastLossSymbol` from the server response instead of the hard-coded defaults `fetchIntradayWorkspace` builds today. `isNoTradeDay` in the view is the server's `no_trade_banner`.
- `deskCandidateToView` additionally maps `record.attest` (the Filter Funnel screen in phase 2 will edit it), `record.source`, and from `record.evidence`: `name`, `gapPct`, `niftyChangePct`, `near52WeekExtreme`, `metrics.volume_pace_ratio` into `filters.liquidity.volumePaceRatio`, and `attest.catalyst_description` into `filters.catalyst.description`.
- `saveIntradayWorkspace(state)` sends `{revision, state}` where `state` is the view state as the server's intent keys expect (`tradingDay.macroContext`, `tradingDay.routineProgress`, `tradingDay.manualNoTradeOverride`, `newsEvents`, `journalEntries`, `archivedDays`, `revengeCooldownActive`, `lastLossSymbol`, `candidates[].{id,symbol,sector,status,chasingConfirmed,positionPlan,attest}`); the revision is the one from the last payload this module returned (module-level variable updated by `workspaceFromWire`). A 409 throws `WorkspaceConflictError`.
- `importIndianCandidateFromMarket` calls `importDeskCandidates({symbols: [symbol], source, sector, catalyst_type, catalyst_description, orb_minutes})`; the local placeholder object is deleted. `refreshIndianCandidate(id)` and `refreshIndianCandidates(ids)` call `refreshDeskCandidates`.
- Page refresh loop: the existing effect commented "Refresh 5m VWAP/ORB metrics on watchlist candidates every 30s" keeps its guards (in-flight, visibility, editing, version) and changes two things: the interval is 60 seconds, and it calls `refreshIndianCandidates(ids)` with only the ids whose status is `FINAL_WATCHLIST` or `ACTIVE_TRADE`, skipping the call when there are none. The screener and heatmap polling above it is not touched.
- Page: on `WorkspaceConflictError`, refetch the workspace and `toast.warning("Workspace changed elsewhere. Reloaded the latest; please redo your last change.")`. On a 422 from a save, show the server's `detail` with `toast.warning` and refetch. No other page change.

- [ ] **Step 1: Write the failing tests**

```ts
// vibe-trading/frontend/lib/__tests__/intradayEdge.workspace.test.ts  (vi.mock("../api"))
const WIRE = { revision: 4, no_trade_banner: false, passing_count: 0, watchlist_count: 0,
  trading_day: { date: "2026-12-18", macro_context: { us_markets_change_pct: 1.2, gift_nifty_bias: "Positive",
    crude_oil_trend: "Down", dollar_index_trend: "Flat", overall_sentiment: "Bullish" },
    routine_progress: { pre_market_prep_done: true, news_scan_done: false, post_open_scan_done: false,
      five_point_filter_done: false, watchlist_finalized: false, position_sizing_done: false } },
  journal_entries: [{ id: "jrn_001", symbol: "EXAMPLEBANK", result: "Profit", pnl: 2000, process_followed: true }],
  candidates: [], sectors: [], import_errors: {} };

it("reads macro, routine and journal from the server, not defaults", async () => {
  vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
  const ws = await fetchIntradayWorkspace();
  expect(ws.revision).toBe(4);
  expect(ws.state.tradingDay.macroContext.overallSentiment).toBe("Bullish");
  expect(ws.state.tradingDay.routineProgress.preMarketPrepDone).toBe(true);
  expect(ws.state.journalEntries[0].id).toBe("jrn_001");
});

it("saves with the last revision it saw", async () => {
  vi.mocked(api.getDeskState).mockResolvedValue(WIRE);
  vi.mocked(api.putDeskState).mockResolvedValue({ ...WIRE, revision: 5 });
  const ws = await fetchIntradayWorkspace();
  const saved = await saveIntradayWorkspace(ws.state);
  expect(vi.mocked(api.putDeskState).mock.calls[0][0].revision).toBe(4);
  expect(saved.revision).toBe(5);
});

it("turns a 409 into WorkspaceConflictError", async () => {
  vi.mocked(api.putDeskState).mockRejectedValue(new ApiError("stale revision", 409, "conflict"));
  await expect(saveIntradayWorkspace(STATE)).rejects.toBeInstanceOf(WorkspaceConflictError);
});

it("imports through the server and returns the measured candidate", async () => {
  vi.mocked(api.importDeskCandidates).mockResolvedValue({ ...WIRE, revision: 5, candidates: [RELIANCE_WIRE] });
  const res = await importIndianCandidateFromMarket({ symbol: "RELIANCE", source: "Top Gainers" });
  expect(vi.mocked(api.importDeskCandidates)).toHaveBeenCalledWith(expect.objectContaining({ symbols: ["RELIANCE"], source: "Top Gainers" }));
  expect(res.candidate.filters.liquidity.avgDailyVolume).toBe(5200000);
  expect(res.candidate.currentPrice).toBe(500);
});
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd vibe-trading && npx vitest run frontend/lib/__tests__/intradayEdge.workspace.test.ts`
Expected: FAIL (`revision` undefined; `putDeskState` is not a function)

- [ ] **Step 3: Implement the three `api.ts` calls, `workspaceFromWire`, and the five function changes; add the two page handlers**

- [ ] **Step 4: Run the frontend checks**

Run: `cd vibe-trading && npm run lint && npm run test:frontend`
Expected: both PASS

- [ ] **Step 5: Verify in the running app**

With the dev stack up, on `/intraday-edge`: add a stock from the Live Desk to the watchlist list; it must show a real price, average volume and ATR %, and a Reject reason naming circuit status. Edit a stop-loss on the Watchlist tab, reload the page, and confirm the edit is still there. Restart the server and confirm it is still there. Capture a screenshot of the candidate card.

- [ ] **Step 6: Commit**

```bash
git add vibe-trading/frontend/lib/api.ts vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/frontend/pages/IntradayEdge.tsx vibe-trading/frontend/lib/__tests__/intradayEdge.workspace.test.ts
git commit -m "feat(intraday-edge): page reads and writes the server workspace"
```

---

## After this plan

- Phase 2 plan: the four screens (Daily Routine, 5-Point Filter Funnel with attestation toggles and the manual add form, Watchlist labels with order controls hidden, disclaimer banner, missing quick filters, the 30-stock "Import raw candidates" action).
- Phase 3 plan: the two demo days.
