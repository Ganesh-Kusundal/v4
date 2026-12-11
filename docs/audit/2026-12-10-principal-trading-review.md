# TradeX v4 — Principal review: architecture, parity and refactor plan

Date: 2026-12-10
Scope: the Python workspace (17 packages) and the TypeScript application in
`vibe-trading/` (backend BFF, shared contracts, React frontend).
Method: source reading and counting only. Nothing was run, built or profiled.
Every claim below names the file and line it came from. Treat numbers as a
snapshot of this commit.

---

## 0. Verdict up front

The Python core is **closer to clean than the brief assumes**. Several of the
faults named in the request are already solved here:

- One order door: `ExecutionEngine.submit()` (`execution/src/tradex_execution/engine.py:1588`).
  `PlaceOrderCommand` is off the bus (`reactive/src/tradex_reactive/bus.py:55`).
- Immutable domain: frozen dataclasses, `Decimal` money, one kernel package.
- Import boundaries are machine-enforced (`tests/test_import_boundaries.py`,
  import-linter contracts in root `pyproject.toml`).
- Typed wire DTOs with a version stamp: `VersionedResponse`,
  `API_SCHEMA_VERSION = "1.0.0"` (`domain/src/tradex_domain/constants.py:208`).
- Stateful indicators already exist behind a protocol (`analytics/src/tradex_analytics/incremental.py:38`).
- One `FillSource` seam swaps simulated, paper and broker fills.
- 397 Python test files, 171 TS test files, and a dedicated `trading/tests/parity/` suite.

So the risk is not "no architecture". The risk is that **a second, unversioned
implementation of the same money and indicator math lives in TypeScript**, and
that the team already knows about eleven mode divergences and has left them
open with `Owner: TBD` in `docs/DIVERGENCE.md`.

That is the finding this review is built around. The rest is consequence.

**Real-money blockers, in order of severity:**

1. Two fee models in TypeScript, plus the Python one. Three sources for one money number.
2. The frontend computes its own indicators, so the chart and the strategy disagree.
3. The sizer's equity source differs by mode (documented: 8,333 vs 7,916 shares,
   `docs/DIVERGENCE.md`). Position size in a backtest is not the size live takes.
4. Backtest permits negative cash; paper and live fail closed (`docs/DIVERGENCE.md`).
5. A filled bar is not frozen; a late tick can revise the bar a decision was made on
   (`runtime/src/tradex_runtime/bar_aggregator.py:331`, no production caller).
6. Wall-clock fallbacks in the fill path (`execution/src/tradex_execution/fill_model.py:104`,
   `runtime/src/tradex_runtime/live_fill_bridge.py:368`).

---

## 1. System audit and gap analysis

### 1.1 Duplicate logic

| ID | Finding | Evidence | Severity |
|---|---|---|---|
| DUP-1 | **Three fee implementations.** `fees.py` (Decimal, schedule-driven) is mirrored by `backend/services/intradayFees.ts` (integer paise, exact rationals) **and** by `backend/services/intradayAnalytics.ts` (binary floats, `round2`). The second TS copy even documents itself as matching `fees.py`. | `execution/src/tradex_execution/fees.py:1-40`; `vibe-trading/backend/services/intradayFees.ts:1-14,50`; `vibe-trading/backend/services/intradayAnalytics.ts:367-425` | **Critical** |
| DUP-2 | **Frontend indicator math.** `calcMA/EMA/BOLL/MACD/RSI/KDJ` run in the browser and feed the chart. The backend has the indicator registry and a golden-parity gate against `openalgo-charts`. | `vibe-trading/frontend/lib/indicators.ts:1-113`; used at `vibe-trading/frontend/components/charts/CandlestickChart.tsx:6`; `analytics/src/tradex_analytics/indicators.py` | **High** |
| DUP-3 | **Domain types declared twice.** `MacroContext`, `PositionPlan`, `CandidateStatus`, `IntradayEdgeState` exist in the BFF and again in the frontend library. Nothing checks that they agree. | `vibe-trading/backend/services/intradayEdge.ts:47,57,95`; `vibe-trading/frontend/lib/intradayEdge.ts:3-70,191-218` | High |
| DUP-4 | **Two "trading day" definitions.** The BFF derives the session day from bars; Python owns `NSETradingCalendar`. | `vibe-trading/backend/services/marketData.ts:339-394`; `domain/src/tradex_domain/market_calendar.py:68` | High |
| DUP-5 | **Ticket economics computed in three layers.** `priceRoundTrip` (BFF), `calculateNseIntradayCharges` (BFF), `calculatePositionPlan` (BFF) — the last one calls the first and the second differently at different call sites. | `backend/services/intradayEdge.ts:16,344`; `intradayAnalytics.ts:376` | High |
| DUP-6 | **Two backtest-style loops.** `BacktestEngine` (1,946 lines) and the live `ExecutionEngine` (2,108 lines) each own a fill, clock and sizing story; `docs/DIVERGENCE.md` lists the consequences. | `replay/src/tradex_replay/backtest.py`; `execution/src/tradex_execution/engine.py` | High |

### 1.2 Dead, unused and commented logic

| ID | Finding | Evidence |
|---|---|---|
| DEAD-1 | `PlaceOrderCommand` survives for read-compat only, yet the architecture diagrams still draw it as the live order path. A new engineer reads the diagram and reintroduces the AC-22 hole. | `domain/src/tradex_domain/events.py:105`; `execution/src/tradex_execution/sqlite_event_store.py:62,103`; `docs/diagrams/architecture.json:34`; `docs/diagrams/target-order-flow.sequence.json:26` |
| DEAD-2 | `StrategyContext.positions` and `.balance` are declared, documented as "never populated", and kept "slated for removal". | `domain/src/tradex_domain/strategy.py:62-66` |
| DEAD-3 | `RiskManager.check_order()` is used only by tests. It reads `_last_deny_reason` outside `self._lock`, so the reason it returns can belong to another thread's decision. | `execution/src/tradex_execution/risk.py:1238-1246,178`; `trading/tests/execution/test_risk_reservations.py:137,192` |
| DEAD-4 | `SessionBarAggregator.mark_filled()` — the traded-bar freeze — has no production caller. Unit tests cover it; production never invokes it. | `runtime/src/tradex_runtime/bar_aggregator.py:331,620,1274`; `docs/DIVERGENCE.md` row 2 |
| DEAD-5 | Half the HTTP surface has no response model: **28 `response_model=` for 58 route decorators**. Those routes return dicts, so nothing pins their shape. | `interfaces/src/tradex_interfaces/routes/` (counted) |
| DEAD-6 | Documentation drift is structural. `CLAUDE.md` says the chart UI was removed on 2026-09-29; `vibe-trading/frontend` is 55,435 lines of TS/TSX today. `CLAUDE.md` itself records that stale paths have already misled agents. | `CLAUDE.md` "Indicator parity goldens" vs `vibe-trading/frontend` |
| DEAD-7 | Four `xfail(strict=True)` tests encode "the contract we want but do not have": traded-bar freeze, live analytics wiring, explicit pending-expiry policy, explicit cost-model policy. | `trading/tests/parity/test_mode_clock_and_timestamps.py:186,293,343,377` |

### 1.3 SOLID and separation-of-concerns violations

| ID | Finding | Evidence |
|---|---|---|
| SOLID-1 | **Composition root is a god function.** `startup.py` is 2,123 lines and `_boot_tail` alone builds risk, engine, recovery, reconciliation, feed, strategies, scanner and mark-to-market. Every new feature edits it (OCP). | `runtime/src/tradex_runtime/startup.py:1177-1300` |
| SOLID-2 | **Execution engine has too many reasons to change**: kill switch, idempotency, risk call, fee gate, dispatch, fill booking, OMS transition, event append, metrics. | `execution/src/tradex_execution/engine.py` (2,108 lines) |
| SOLID-3 | **Route modules are services.** `lake_query.py` (2,180), `chart.py` (1,454), `stream.py` (1,347) contain fetch, transform and response shaping in one file. | `interfaces/src/tradex_interfaces/routes/` |
| SOLID-4 | **One TS module is the whole trading product.** `backend/services/intradayEdge.ts` (2,126 lines) holds types, sizing, fees, persistence, demo data and order proposals. | `vibe-trading/backend/services/intradayEdge.ts` |
| SOLID-5 | **The BFF is a second application layer.** It re-derives fees, session day, screener metrics and plans that Python already owns, with no shared test. This is tight coupling by copy. | `vibe-trading/backend/services/*` |
| SOLID-6 | **`interfaces` knows package internals** — route modules pull from `runtime`, `analytics`, `market_data`, `execution` directly. Interfaces should speak DTOs and an application facade. | `interfaces/src/tradex_interfaces/routes/chart.py`, `lake_simulator.py` |

### 1.4 Frontend implementing backend logic

| ID | What the UI computes | Should own it |
|---|---|---|
| FE-1 | MA/EMA/BOLL/MACD/RSI/KDJ series for the chart | `tradex_analytics` |
| FE-2 | A second copy of the intraday domain types | `shared/`, generated from one schema |
| FE-3 | Risk-state labels and tone from broker flags (`deriveRiskState`) | backend: return a risk state, UI maps to text only |
| FE-4 | Watchlist size/guardrail edits before proposal | backend `calculatePositionPlan` only; UI sends intent |
| FE-5 | Client-side economics at all | nothing — money is backend-only |

`deriveRiskState` (`frontend/pages/Runtime.tsx:529-566`) is presentation-safe in
isolation, but it is a *second* risk-state machine: the UI decides "active",
"idle", "dormant", "halted" from three booleans that the backend also
interprets. Two interpretations of one safety state is a drift risk, not a
cosmetic one.

### 1.5 Replay / paper / live divergence

`docs/DIVERGENCE.md` is the authoritative ledger. Eleven rows, **all with
`Owner: TBD (user)`**, and an expiry of 90 days from 2026-11-06 — about
2027-02-04. The ledger is good practice. An unowned ledger is a to-do list that
expires without consequence.

| Row | Consequence for real money |
|---|---|
| Indicator path fork (paper/live boot with `analytics=None`, strategies read hand-rolled `_closes`) | Same strategy yields different numbers live than in backtest |
| Traded-bar freeze unwired | A decision made on bar *N* can be invalidated by a later revision of bar *N* |
| Wall-clock leaks (`PaperBroker._default_clock`, `PaperBookFillSource`, `TradingSession.paper()`) | Non-reproducible runs; a replay cannot prove what happened |
| Pending expiry: backtest 0 (immortal) vs paper/live 3 bars | Backtest fills orders live would have cancelled |
| Cash gating: backtest allows negative cash, paper/live fail closed | Backtest profits on orders it could not fund |
| Sizer equity source: fixed capital vs broker cash (8,333 vs 7,916 shares) | Backtest size is not live size |
| Timezone mixing: live tz-aware IST vs backtest UTC/naive | Off-by-one session boundaries |
| Costs: backtest nets fees only if the caller passes `FeeCalculator` | Gross-edge backtests that are net-negative |
| Fill timestamps fall back to `now()` | Two runs of one tape disagree |
| `ReplayController` never trades | Replay cannot falsify live behaviour |
| Session-state gate: paper refuses fills outside 09:15–15:30, backtest has no gate | Trades at times the venue would reject |

Additionally, the whole `trading/tests/parity/` suite exists to pin these. That
is the right instinct. The missing step is a **gate**: a test that fails when a
divergence row passes its expiry while still open.

### 1.6 Trading-correctness defects to call out explicitly

1. **A fill does not freeze its bar.** The freeze exists and is tested, but no
   production path calls it. A strategy can act on a bar that later changes.
   Fix: give the engine a `mark_filled(frame)` call at fill booking, or delete
   the capability and state that revisions are impossible in live.
2. **Position size depends on the mode.** The ledger records 8,333 vs 7,916
   shares for one setup. A backtest is therefore not evidence for live sizing.
   Fix: one `AccountEquitySource` port; backtest binds `InitialCapital`,
   paper/live bind broker cash; a parity test asserts the port is the only source.
3. **The backtest can spend cash it does not have.** Fix: bind the same
   fail-closed cash gate in backtest, or make `allow_negative_cash` explicit
   config with a warning when set.
4. **The backtest keeps working orders forever.** Fix: one `PendingExpiryPolicy`
   value object, defaulted per mode, and required in config.
5. **The chart's RSI is not the strategy's RSI.** Fix: delete the frontend math.
6. **Fees are modelled three times in two languages.** Any rate change is a
   three-file edit with one test suite. Fix: one schedule, served over the API,
   and a parity fixture generated from Python with a test that fails when the TS
   constant diverges.
7. **`check_order()` reports a reason it may not own.** Fix: return
   `RiskCheckResult` from `check()` under the lock; delete `check_order`.
---

## 2. Domain model re-design

Principle: **one model, three sources of truth swapped at the edges**. Mode is a
set of ports, never a subclass of the model.

```
                 ┌─────────────── tradex_domain (kernel) ───────────────┐
                 │ Candle  BarRevision  Indicator  Signal  Order  Fill  │
                 │ Position  Portfolio  RiskParameters  TradingDay      │
                 └──────────────────────────────────────────────────────┘
        ↑ Clock        ↑ BarSource        ↑ FillSource        ↑ CashSource
   SystemClock      LiveFeed           BrokerFill         BrokerCash
   ReplayClock      TapeReplay         SimulatedFill      InitialCapital
```

### 2.1 Candle and bar revision

Keep `Candle(instrument, timeframe, ohlc, volume, timestamp)`
(`domain/src/tradex_domain/market.py:158`). Add, in the same module:

```
Bar         = a Candle with status SEALED | FORMING
BarRevision = (instrument, timeframe, timestamp, ohlc, seq)   # replaces BarRevised
```

Rule: a strategy receives only `SEALED` bars. A revision is a first-class event
with a monotonically increasing `seq`, and the engine freezes the traded bar on
fill. This closes DEAD-4 and the `BarRevised` ambiguity in one move.

### 2.2 Indicator

Keep `StatefulIndicator.update(value)` (`analytics/src/tradex_analytics/incremental.py:38`).
Add two members so replay can seek without recomputation:

```
class StatefulIndicator(Protocol):
    def update(self, value: float) -> float | None: ...
    def snapshot(self) -> dict: ...
    def restore(self, state: dict) -> None: ...
```

Consequence: warm-up is O(1) after a snapshot, and replay can jump to any
timestamp by restoring the nearest snapshot. No from-scratch recompute per candle.

### 2.3 Signal

Keep `Signal` (`domain/src/tradex_domain/strategy.py:17`). Remove the ambiguity
that already cost a bug: `strength` is quality, `quantity` is size. Add:

```
intent: SignalIntent = OPEN | INCREASE | REDUCE | CLOSE | FLATTEN
```

`protective_request()` already declares the stop/target pair. The intent makes
"never block a flatten" a property of the model instead of a rule each gate
re-derives.

### 2.4 Order, Fill, Position, Trade

Keep `Order` (`domain/src/tradex_domain/execution.py:145`) and `Position`
(`:315`). They are already free of UI fields. Broker identity must not enter
them: put `broker_order_ref`, `venue_status_raw`, `reject_text` on an
adapter-side `VenueOrder` record in `tradex_brokers`. Today `Order` carries no
broker id — keep it that way.

`Trade` — do not add it. A round trip is a *derived view* over fills. The
codebase already has one definition in `analytics`. Adding a `Trade` entity
would create a fourth definition of a round trip.

### 2.5 Risk parameters

Replace the scattered reads of `RiskConfig`, `RiskBudget` and live cash with one
immutable value computed per request:

```
RiskParameters(
    max_order_value, max_position_value, max_orders_per_minute,
    max_daily_loss_amt, max_drawdown_pct,
    max_gross_exposure, max_net_exposure,
    allow_short, require_fresh_marks, max_mark_age_seconds,
    budget_id, equity,   # resolved, not looked up
)
```

`RiskManager.check(request, params)` then reads a value, not a config object
with optional fields. This removes `_active_budget` from the hot path and makes
every denial reproducible from one row of data.

### 2.6 Session and trading day

One aggregate:

```
TradingDay(date, open_at, close_at, is_holiday, is_muhurat)
Session(id, trading_day, state, strategy_set, feed_tape, opened_at, closed_at)
SessionState = NEW | READY | RUNNING | CLOSING | CLOSED | HALTED
```

Owners today: `NSETradingCalendar` (`domain/src/tradex_domain/market_calendar.py:68`),
`SessionCloseFlush` (`runtime/src/tradex_runtime/session_close.py`),
`PaperBroker`'s session check, and the BFF's `sessionDayFromBars`. Collapse to
`TradingDay` + `Session`. The BFF deletes its copy and reads the day off the API.

### 2.7 What must not appear in the domain

- No `schema_version`, `ui_*`, `color`, `label`, `tooltip` fields.
- No `broker`, `dhan_*`, `upstox_*`, `order_ref` fields.
- No floats for money. `strength` is the one float, and it is not money.
- No `datetime.now()` inside a domain method. Time enters as `Clock`.

---

## 3. Architecture re-design

### 3.1 Layers and their one job

```
┌──────────────────────────────────────────────────────────────────────┐
│ Presentation — React (vibe-trading/frontend)                         │
│ renders state; sends intent; owns zero arithmetic                    │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ typed DTOs + WS events (schema_version)
┌───────────────────────────────┴──────────────────────────────────────┐
│ Interface — tradex_interfaces (FastAPI/WS) + BFF (thin, no math)      │
│ auth, validation, mapping DTO ↔ application calls                    │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ commands / queries
┌───────────────────────────────┴──────────────────────────────────────┐
│ Application — tradex_application + tradex_runtime                    │
│ use cases: boot, run session, submit, cancel, replay, report         │
│ composition root; no business rules                                  │
└───────────────────────────────▲──────────────────────────────────────┘
┌───────────────────────────────┴──────────────────────────────────────┐
│ Model — tradex_domain, tradex_strategy, tradex_execution,            │
│ tradex_analytics, tradex_replay (one loop, three adapters)           │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ ports
┌───────────────────────────────┴──────────────────────────────────────┐
│ Infrastructure — tradex_brokers, tradex_market_data, sqlite stores,  │
│ observability, tradex_http                                           │
└──────────────────────────────────────────────────────────────────────┘
```

### 3.2 Ports that make the modes one program

| Port | Live | Paper | Backtest / Replay |
|---|---|---|---|
| `Clock` | `SystemClock(UTC)` | `SystemClock(UTC)` | `ReplayClock(t)` |
| `BarSource` | `MarketFeed` + `BarAggregator` | same | `TapeReader` → same `BarAggregator` |
| `FillSource` | `BrokerFillSource` | `PaperFillSource` | `SimulatedFillSource` |
| `CashSource` | broker funds | same | `InitialCapital` |
| `OrderSink` | broker adapter | paper adapter | recording adapter |
| `RiskParameters` | config + live equity | same | config + `InitialCapital` |

Everything above the ports is identical. Any `if mode ==` above the ports is a
defect.

### 3.3 Frontend vs backend: the line

**Backend owns** every number a trade depends on: prices, indicators, fees,
sizing, P&L, risk state, session day, order state, replay position.

**Frontend owns** layout, formatting, interaction, local view state (tab,
zoom), optimistic UI with rollback.

**Shared (in `shared/`)** only: transport DTO types, symbol display mapping,
formatting helpers, colour tokens.

**Forbidden in frontend:** indicator formulas, fee formulas, position sizing,
P&L arithmetic, session-day derivation, risk-state derivation from broker
booleans, any order construction. The UI sends an intent
(`{candidateId, side, entry, stop, target, capital, riskPct}`); the backend
returns the plan and the proposal.

### 3.4 Component responsibilities

| Component | Owns | Must not |
|---|---|---|
| `tradex_domain` | value objects, events, invariants, calendar | I/O, config, broker names |
| `tradex_analytics` | incremental indicators, round trips, reports | order placement |
| `tradex_strategy` | signal generation, sizer, protective pair | risk limits, broker calls |
| `tradex_execution` | risk gate, OMS, fills, event log, fees | market data fetch, UI shapes |
| `tradex_replay` | simulation loop, tape replay, walk-forward | its own risk or fee rules |
| `tradex_runtime` | composition, session lifecycle, feed supervision | trading rules |
| `tradex_interfaces` | DTOs, auth, routes, WS framing | business logic |
| `tradex_gateway` | read-only data plane | order flow |
| `tradex_brokers` | auth, adapters, streams, venue mapping | domain decisions |
| `vibe-trading/backend` | BFF transport, persistence of UI state | fees, sizing, indicators |
| `vibe-trading/frontend` | render, input, navigation | any math above |

---

## 4. Trading pipeline

```
Bar/Quote → Aggregate → Seal bar → Indicators (incremental) → Strategy
   → Signal → Sizer → protective_request → OrderRequest
   → RiskParameters → RiskManager.check → ExecutionEngine.submit
   → FillSource → Fill → Position/Fill update → Events → (API/WS) → UI
```

One loop, one order of stages, for all three modes.

### 4.1 What changes

1. **One `TradingLoop`.** Move the body of `BacktestEngine.run()`
   (`replay/src/tradex_replay/backtest.py:638`) and the reactive path into one
   function that consumes `BarSource` and drives the stages. `BacktestEngine`
   becomes a thin orchestration over it. This ends DUP-6.
2. **Bar sealing.** Strategies see only sealed bars. The engine calls
   `mark_filled` when a fill books on the current bar. Closes DEAD-4.
3. **Indicators never recompute.** `AnalyticsRuntime` holds indicator state per
   `(instrument, timeframe)`; seek = restore the nearest snapshot. Partly true
   already (`analytics/src/tradex_analytics/views.py:191`).
4. **Time is an argument.** Every stage takes `now` from `Clock`. Ban
   `datetime.now()` in `execution` and `strategy`. Fix the two offenders in
   `fill_model.py:104` and `live_fill_bridge.py:368`.
5. **Sizing reads equity once.** `AccountEquitySource` port; the sizer never
   reads `initial_capital` directly.
6. **Replay controls move time only.** `replay_start/pause/resume/speed/stop`
   set the clock and the cursor. They must not switch code paths. The
   `ReplayController` already does not trade; make that a stated invariant with
   a negative test, not an accident.

### 4.2 Determinism checklist

- Same tape + same config + same seed ⇒ byte-identical event log.
- No `now()` inside the loop; all timestamps from the clock or the bar.
- One `Decimal` rounding policy (`q2`, ROUND_HALF_UP) for money, everywhere.
- Rate-limiter window reset per run is explicit (`reset_rate_window`), not a
  shared-manager side effect.

---

## 5. Frontend refactor plan

1. **Delete `frontend/lib/indicators.ts`.** The chart asks
   `POST /api/charts/indicators/compute` for the visible window and overlays the
   returned series. One formula, one place.
2. **Delete client-side economics.** Every fee, breakeven, R:R and net-P&L
   number comes from the backend plan endpoint. UI formats only.
3. **One generated client.** Replace the 2,414-line `frontend/lib/api.ts` with a
   generated typed client (OpenAPI → TS). Hand-written fetch wrappers per area,
   generated types, one error envelope.
4. **Generate shared types.** Move `shared/schemas.ts` to the single source:
   zod → JSON Schema → Python models, or OpenAPI → zod. `frontend/lib/intradayEdge.ts`
   shrinks to imports plus UI-only view state.
5. **`deriveRiskState` becomes a label map.** Backend returns
   `risk_state: "active" | "idle" | "dormant" | "halted"`. The UI maps state to
   text and colour. No boolean interpretation.
6. **Session day from the API.** Delete `sessionDayFromBars` usage in the UI;
   the backend returns `trading_day`.
7. **Replay controls are transport.** Buttons call
   `/replay/{start,pause,resume,speed,stop}`. The UI keeps no cursor of its own
   beyond an optimistic echo.
8. **Order flow unchanged in shape:** propose → confirm → `POST /orders/bracket`.
   The UI never builds an `OrderRequest`.

Success test: grep the frontend for `* 0.0003`, `calcRSI`, and fee caps. The only
hit must be formatting.

---

## 6. Backend refactor plan

1. **Broker-agnostic OMS.** Keep `OrderManager` over `TradingCache`. Move every
   venue field into `VenueOrder` in `tradex_brokers`. Add an adapter contract
   test suite run against Dhan, Upstox and Paper.
2. **Split `ExecutionEngine`.** Extract `IdempotencyGuard`, `RiskGate`,
   `FeeGate`, `Dispatcher`, `FillBooker`, `OmsUpdater` — the stages the pipeline
   already documents (`engine.py:665`). The engine becomes an orchestrator under
   ~600 lines.
3. **Split the composition root.** `startup.py` becomes `boot.py` +
   `compose/{risk,engine,feed,strategies,durability,scanner}.py`. Each returns
   one object; `boot()` only sequences them.
4. **One simulation engine.** `tradex_replay` keeps tape reading, fill models
   and reports; the loop moves to a shared `TradingLoop`.
5. **Session lifecycle.** One `SessionManager` owning `TradingDay`, the 15:30
   flush, the halt switch and the next-day roll. Today's split between
   `session_close.py`, `session_impl.py` and `PaperBroker` collapses.
6. **Delete, do not deprecate.** `PlaceOrderCommand`, `check_order`,
   `StrategyContext.positions/balance`, `BarRevised`, and the diagram edges that
   show them.
7. **Fee schedule served once.** Expose `GET /api/fees/schedule` with rates and
   rounding policy; the TS layer consumes it or is deleted.

---

## 7. API and contracts

### 7.1 Current state

- Typed DTOs with `extra="forbid"` and `schema_version` exist
  (`interfaces/src/tradex_interfaces/contracts.py:65,73`).
- Coverage is partial: 28 of 58 routes declare a response model.
- The BFF consumes core payloads with zod **passthrough**
  (`vibe-trading/shared/schemas.ts:1-13`), so a missing money field can reach a
  component as `undefined` and be summed as `NaN`.
- No event schema document for WS beyond the Pydantic models and TS types.

### 7.2 Target

1. **Every route returns `VersionedResponse` or a documented exception.** The 30
   untyped routes are either typed or moved behind the application facade.
2. **Money is a string on the wire.** `"1234.56"`, never a JSON number. Pydantic
   `Decimal` already does this; zod must match (`z.string()` with a decimal
   regex).
3. **One event envelope** for WS and internal publication:

```json
{ "schema_version": "1.0.0", "type": "OrderFilled", "seq": 1841,
  "occurred_at": "2026-12-10T09:31:02.114Z", "session": "2026-12-10",
  "payload": { } }
```

4. **Event schemas for** `Candle`, `BarRevision`, `Signal`, `OrderPlaced`,
   `OrderFilled`, `OrderRejected`, `PositionUpdated`, `PnlUpdated`,
   `RiskStateChanged`, `ReplayProgress`. One file per event, generated to TS.
5. **Versioning.** Major = breaking shape, new required field, enum value
   removed → bump `API_SCHEMA_VERSION` and keep the old major path for one
   release. Minor = additive only. WS carries the same version; a client that
   does not understand the major must refuse to render trading data.
6. **Replay and live stream identically.** Same endpoints, same envelope, one
   difference: `source: "live" | "replay"`. The UI must not branch on transport.

---

## 8. Test strategy

Current: 397 Python test files, 171 TS test files, a parity suite, golden
fixtures, hypothesis available. The gaps are gates, not counts.

| Layer | Test | Gate it creates |
|---|---|---|
| Indicators | Unit + golden parity against `openalgo-charts` fixtures | A formula change fails until fixtures are regenerated on purpose |
| Indicators | Property: window length, NaN handling, warm-up | No silent `None` in a series |
| Fees | Golden vectors from Python → TS, one shared fixture | A rate edit in one language fails in the other |
| Sizing | Property: `qty * riskPerShare <= capital * riskPct`, tick rounding, cap | No over-risk size |
| Position math | Property: `sum(fills) == position`, idempotent replay | No double count |
| Domain | Invariant: no illegal FSM edge; `Decimal` only | No float money |
| Risk | Table-driven: each gate denies its reason; fail-closed cases | Every deny reason has one test |
| Brokers | Adapter contract suite for Dhan, Upstox, Paper | A new broker passes the same cases |
| Parity | Tape → backtest; tape → paper; tape → replay; compare event logs | One byte-level result |
| Parity | Sizer equity, cash gate, pending expiry, costs, timezone | Each ledger row pinned |
| E2E | Boot paper → feed tape → fills → reconciliation → report | One full session |
| Regression | Golden event log per scenario, hash-compared | Drift is a visible diff |
| Meta | **Debt gate**: fail CI when a `DIVERGENCE.md` row is past expiry and open | The ledger cannot rot |

The last row matters most. The repo already has the ledger and the xfails; what
it lacks is a consequence for leaving them open.

---

## 9. Refactoring roadmap

### Phase 1 — Safety (1–2 weeks). Stop the bleeding.

- **Change:** add the debt gate; add the fee parity fixture (Python → TS); add
  sizer-equity and cash-gate parity tests; assign an owner and a date to every
  `DIVERGENCE.md` row.
- **Delete:** nothing yet.
- **Do not touch:** the execution pipeline, broker adapters, event-store schema.
- **Validation:** CI fails on an expired divergence; fee parity green; the sizer
  returns the same size for the same inputs in backtest and paper.

### Phase 2 — Domain cleanup (2–3 weeks)

- **Change:** `BarRevision` replaces `BarRevised`; `RiskParameters` value;
  `TradingDay`/`Session` aggregate; `SignalIntent`.
- **Delete:** `StrategyContext.positions/balance`; `RiskManager.check_order`;
  `PlaceOrderCommand` from domain, event-store read-compat and the diagrams.
- **Do not touch:** `tradex_brokers`, the event-store schema (read-compat first).
- **Validation:** import boundaries green; replaying an old session still
  reconstructs the OMS; grep for the deleted names returns only a migration note.

### Phase 3 — Architecture realignment (3–4 weeks)

- **Change:** extract `TradingLoop`; split `ExecutionEngine`; split
  `startup.py`; one `AccountEquitySource`; wire `mark_filled`.
- **Delete:** the duplicated loop in `BacktestEngine`; mode branches inside the
  engine; wall-clock fallbacks.
- **Do not touch:** route paths, DTO field names, the WS envelope.
- **Validation:** tape → backtest and tape → paper produce identical event logs;
  the traded-bar `xfail` is replaced by a passing wiring test.

### Phase 4 — Frontend/backend separation (3–4 weeks)

- **Change:** generated client; generated shared types; indicators from the API;
  risk state from the API; session day from the API; BFF reduced to transport.
- **Delete:** `frontend/lib/indicators.ts`; client fee math;
  `calculateNseIntradayCharges`; `sessionDayFromBars` in the UI;
  `frontend/lib/intradayEdge.ts` duplicates.
- **Do not touch:** page layout and navigation; the propose/confirm flow.
- **Validation:** grep the frontend for money/indicator formulas finds only
  formatting; chart and strategy show the same RSI for the same tape in an E2E
  check; the BFF has no arithmetic.

### Phase 5 — Performance and observability (2–3 weeks)

- **Change:** back-pressure on the bus; snapshot/restore for indicators;
  per-stage latency metrics; reconciliation SLOs; one dashboard from the metrics
  registry.
- **Delete:** ad-hoc timing prints and duplicate counters.
- **Do not touch:** risk thresholds; order FSM.
- **Validation:** a one-year 1-minute replay completes with a stated throughput;
  p99 submit latency is measured and alertable; every deny reason has a counter.

---

## 10. Final deliverables

### 10.1 Before vs after

| Area | Before | After |
|---|---|---|
| Fee model | 3 implementations, 2 languages, 1 test suite | 1 schedule, served and generated; parity-pinned |
| Indicators | backend registry + browser copy | backend only; chart consumes series |
| Domain types | Python + BFF + frontend copies | one schema, generated |
| Mode difference | branches + an 11-row ledger | ports and adapters; ledger empty or budgeted |
| Money on the wire | `Decimal` or number, depending on route | always string |
| Order door | one (`submit`), plus a legacy type in docs | one, with no legacy type |
| Composition | 2,123-line `startup.py` | `boot` + 6 `compose/*` modules |
| Engine | 2,108-line class | orchestrator + 6 collaborators |
| Contracts | 28/58 routes typed | 58/58, exceptions documented |
| Trading day | 3 definitions | `TradingDay` |

### 10.2 Anti-patterns found

1. **Copy-parity across a language boundary.** A comment that says "mirrors
   `fees.py`" is a contract with no enforcement.
2. **Unwired safety.** A capability built, tested and never called. Worse than
   absent, because the tests imply coverage.
3. **God composition root.** Every feature edits boot; merge conflicts live there.
4. **Mode by `if`.** Divergence is cheaper to add than to unify, so it accumulates.
5. **Ledger without a consequence.** Documented debt with no expiry gate is a diary.
6. **Two risk-state machines.** UI and backend interpret the same booleans.
7. **Passthrough contracts.** `passthrough()` hides a missing field until it is
   `NaN` in a sum.
8. **Half-typed HTTP surface.** Untyped routes drift silently; the client grows
   defensive code.

### 10.3 Non-negotiable rules

1. **One formula, one place.** A money or indicator formula may exist once in
   the repo. A cross-language copy is allowed only with a generated fixture and
   a test that fails on divergence.
2. **Money is `Decimal` in the backend and a string on the wire.** No floats for
   price, quantity, fees or P&L.
3. **The frontend never computes a trading number.** It formats and renders. If
   a screen needs a number, the backend returns it.
4. **Mode is an adapter, never a branch.** No `if mode ==` above the ports.
5. **Time is injected.** No `datetime.now()` in domain, strategy or execution.
6. **A strategy sees only sealed bars.** A fill freezes its bar.
7. **One order door.** `ExecutionEngine.submit()` only. No bus order intake.
8. **Fail closed on unknown.** Missing mark, cash, limit or config → deny, with
   a typed reason.
9. **Every route is typed and stamped** with `schema_version`; a breaking change
   bumps the major.
10. **Every known divergence has an owner, a test and an expiry**, and CI fails
    when the expiry passes. Deletion is the preferred fix.
11. **A safety capability with no production caller is a bug**, not a feature.
12. **Docs are claims.** A path, command or function named in a doc must be
    re-derived in the same change that moves it.

### 10.4 First five concrete commits

1. Delete `frontend/lib/indicators.ts`; the chart reads
   `/api/charts/indicators/compute`.
2. Delete `calculateNseIntradayCharges`; `priceIntradayLeg` is the only TS fee
   path, with a fixture generated from `fees.py`.
3. Add `scripts/check_divergence_expiry.py` and run it in CI.
4. Bind an `AccountEquitySource` port; make the sizer's source explicit in all
   three modes; add the parity test.
5. Wire `mark_filled` at fill booking, or delete it and remove the claim.

---

## Appendix — files read for this review

`CLAUDE.md`, `README.md`, `docs/DIVERGENCE.md`;
`domain/src/tradex_domain/{market,execution,strategy,risk_budget,market_calendar,constants}.py`;
`analytics/src/tradex_analytics/{incremental,views}.py`;
`execution/src/tradex_execution/{risk,fees,engine,fill_model}.py`;
`runtime/src/tradex_runtime/{startup,bar_aggregator,market_feed}.py`;
`replay/src/tradex_replay/backtest.py`;
`interfaces/src/tradex_interfaces/{contracts,fastapi_app}.py` and the route modules;
`vibe-trading/backend/services/{intradayFees,intradayAnalytics,intradayIndicators,intradayEdge,marketData}.ts`;
`vibe-trading/frontend/{lib/indicators,lib/intradayEdge,lib/api,pages/Runtime,pages/IntradayEdge,components/charts/CandlestickChart,components/intraday/WatchlistSizerTab}`;
`vibe-trading/shared/schemas.ts`;
`trading/tests/parity/test_mode_clock_and_timestamps.py`.
