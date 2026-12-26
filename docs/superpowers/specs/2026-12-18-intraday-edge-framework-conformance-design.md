# Intraday Edge: conform to the 5-point selection framework

Date: 2026-12-18. Status: awaiting approval. Parent: `docs/specs/0006-intraday-edge-rebuild/`.
Source framework, as supplied: `2026-12-18-intraday-edge-framework-source.md` (same folder).

## Intent

The Intraday Edge page must follow the stock-selection framework the owner supplied
(the "5-Point Stock Selector & Trade Planner" blueprint): the screener hands over raw
movers, five gates filter them on evidence, and the day ends in a watchlist of 3 to 5
stocks or a deliberate no-trade verdict. Today the page shows movers and stops there.
The owner asked whether the page shows stocks with an edge or just top movers; the
answer was "just top movers", and this design closes that gap.

## What the owner decided

1. The framework is followed strictly.
2. The screener is not re-ranked by gates. The framework's own rule is "screener gives
   candidates, not decisions": 20 to 30 raw movers go into the funnel, the funnel decides.
3. Where the framework conflicts with a stricter rule recorded in spec 0006, the
   stricter rule stays. Four conflicts, all resolved this way:

| Topic | Framework | Stays as built |
|---|---|---|
| Position size | `floor(max risk / risk per share)`: 200 and 100 shares in its two examples | Fee-net sizer (0006 AC-9): 181 and 91 on the same inputs, so risk plus charges fits the budget |
| Unverified large drop | Warning | Gate 3 reject at a day change of -15% or worse with no verified corporate action (AC-8) |
| Circuit-prone, T2T | Plain toggles | Tri-state; unknown rejects on gate 3 (AC-8) |
| Storage | Browser localStorage | Server workspace with a revision check (AC-2) |

4. Placing orders from this page is out of this work. Order proposals are unwired
   today and stay that way; wiring them is a separate piece once the funnel is proven.

## Current state (verified in the tree on 2026-12-18)

- `evaluate_gates` (`application/src/tradex_application/desk/gates.py`) implements the
  five gates. Thresholds match the framework: under 1,00,000 average daily shares
  rejects, a spread above 0.25% of price rejects, gates 1 to 3 auto-reject and gates 4
  and 5 do not. It adds a thin-order-book check to gate 1.
- `assemble_candidate` (`desk/candidate.py`) measures the evidence the gates need
  (session VWAP, opening range, volume pace, ATR, beta, news freshness). It has no
  production caller; only tests call it.
- No route writes candidates. `apply_intents` (`desk/workspace.py`) has no caller
  either. The desk router (`interfaces/.../routes/desk.py`) exposes propose, confirm,
  cancel, evaluate, state and heatmap sync only.
- Desk state is `app.state.desk_state = DeskState()` in
  `interfaces/.../fastapi_app.py`: in memory, lost on restart, marked `shortcut:`.
- In the UI, `importIndianCandidateFromMarket` builds a local placeholder with zero
  prices and every gate failed, and `saveIntradayWorkspace` sends nothing to the
  server (`vibe-trading/frontend/lib/intradayEdge.ts`). Watchlist, journal, macro and
  plan edits live only in the browser tab.
- The page has three tabs (Live Desk, Watchlist, Journal). The framework's Daily
  Routine and 5-Point Filter Funnel screens are gone; the Watchlist tab's link to the
  funnel redirects to Live Desk.
- The Live Desk lists up to 500 screener rows ordered by absolute day change. The
  "Qualified" quick filter is declared and does nothing. There is no Volume or ATR %
  quick filter, no disclaimer banner, no demo switcher and no manual add form.
- `build_blank_fresh_day` (daily reset) has no production caller.
- Server services an import route can use already exist on `app.state`: `history`,
  `quotes`, `depth`, `news`, plus `GET /restrictions/{exchange}:{symbol}` (series, T2T,
  free float, circuit band, ex-dates, tick size).
- `WorkspaceStore` (`interfaces/.../workspace_store.py`) offers `put` with a revision
  and `get`. Its only instance is private to the chart router
  (`interfaces/.../routes/chart.py`), whose generic workspace PUT would bypass
  `apply_intents` if the desk shared its table.
- Order proposals do not work today. `Desk` is constructed with
  `source=lambda _cid: None` (`fastapi_app.py`), so `POST /api/desk/propose` returns
  404 for every candidate, and confirm never writes an order id or `ACTIVE_TRADE`
  into desk state.
- `apply_intents` accepts `ACTIVE_TRADE` as a status from the client.
- The corporate-action store behind the restrictions route is an empty default
  instance; nothing seeds it in production, so "corporate action verified" can never
  be measured true today.
- `assemble_candidate` raises without a sector. Screener rows carry none; the universe
  CSV's `Industry` column does (`domain/src/tradex_domain/universe.py`).
- `assemble_candidate` expects session bars stamped as IST wall-clock strings.
- The lake is filled live during market hours: `market_data/.../live_sync.py` flushes
  completed 1-minute bars to Parquet while the app runs. Today's intraday bars are
  therefore local when live sync is running.
- Nifty daily bars already have a source (lake, then Yahoo) in
  `interfaces/.../routes/market_overview.py`.
- Demo ids `active_banking` and `no_trade` already exist in `DeskState.active_demo`.
- Server-side and already matching the framework: watchlist guardrails for sector
  concentration, low price, extended move and capital allocation; macro sentiment
  classifier; no-trade verdict; journal model and analytics by process followed,
  catalyst and sentiment.

## Goals

- Every raw candidate is evaluated on measured evidence by the existing gate code.
- The page has the framework's four screens and six-step routine.
- Everything the user enters survives a reload and a server restart.
- The framework's two demo days can be loaded without touching the real workspace.

## Non-goals

- Changing gate thresholds or the sizer.
- Order placement. The desk's candidate source stays unwired, the propose, confirm and
  cancel routes are left as they are, and no candidate reaches "Active Trade".
- Ranking or gating all 500 screener rows.
- A separate app; this is the existing page in `vibe-trading/frontend/`.

## Anti-goals

- The screener presenting anything that reads as a buy verdict.
- A measured field preset to a safe value, or an unknown shown as a pass.
- A second implementation of the VWAP, opening-range or pace maths. `candidate.py` is
  the only one.
- Browser storage as the source of truth.

## Approaches considered

1. **Gate the movers through the existing funnel code (chosen).** One server route
   imports raw candidates, measures evidence with `assemble_candidate`, and the gates
   decide. It reuses tested code, matches the framework's order of steps, and fixes
   the empty watchlist placeholder with the same route.
2. **Score all 500 in the screener SQL.** Smaller, but it reflects only the last
   stored session, cannot judge catalyst or restrictions, duplicates the maths in SQL,
   and makes the screener issue decisions, which the framework forbids. Rejected.
3. **Live gates across all 500.** Needs a 500-symbol live feed and 500 news lookups
   per scan. Rejected on cost.

## Design

Three phases, each shippable on its own, in this order.

### Phase 1: the funnel runs on evidence (server)

- **Import route.** `POST /api/desk/candidates/import` takes symbols, a source and
  optional catalyst fields. For each symbol it gathers daily bars, Nifty daily bars,
  session and prior-session intraday bars, quote, top of book, news and restrictions
  from the existing services, calls `assemble_candidate`, and stores the result as a
  `RAW` candidate. A symbol whose inputs fail is still stored, with unknowns, and
  fails closed with reasons (0006 AC-8, AC-12).
- **Refresh route.** `POST /api/desk/candidates/refresh` re-measures one or all
  stored candidates the same way.
- **State write route.** `PUT /api/desk/state` runs `apply_intents` and saves. A stale
  revision returns 409.
- **User attestations.** `apply_intents` currently ignores every restriction and
  catalyst field on purpose. It gains five user-answered intents, stored apart from
  measured values: circuit-prone (yes, no, unanswered), catalyst type, catalyst
  description, "this news is fresh" confirmation, and corporate action verified. T2T
  and free float stay measured only.
- **Persistence.** `DeskState` is saved through `WorkspaceStore` under layout id
  `intraday-edge:<workspace id>` (default `desk`, as 0006 specifies) and loaded at
  boot, replacing the in-memory shortcut. The desk's blob must not be writable through
  the chart router's generic workspace PUT.
- **Server-owned status.** `apply_intents` stops accepting `ACTIVE_TRADE` and order
  linkage from the client; only a confirmed order may set them.
- **Sector.** The import route takes each symbol's sector from the universe list's
  `Industry` column through the existing universe loader.
- **Import lifecycle.** A second import adds symbols not already present and
  re-measures the ones that are. It never removes a candidate and never overwrites an
  attestation, a plan or a status.
- **Refresh cadence.** Raw candidates refresh on demand. Watchlist candidates (at most
  five) refresh on the page's existing loop, once a minute during market hours. The
  30-second screener tick does not call refresh.
- **Daily reset.** The first state read on an IST calendar date that is a later NSE
  trading day than the stored trading day archives the previous watchlist and starts a
  fresh day (framework rule 7). The calendar date is used because steps 1 and 2 happen
  before the first bar exists; market values still take their session day from bars
  (0006 AC-1). The reset keeps the journal, the archive and the revenge cooldown, and
  keeps any candidate that holds an order (none can today, with orders off). It drops other candidates and the news log.
  `build_blank_fresh_day` is extended to do this.
- **No-trade verdict display.** The verdict is computed as today, but the banner shows
  only after step 4 (`fivePointFilterDone`) is ticked or the manual override is set.
  Before that the page says the funnel is in progress. Without this, every import
  would show "no-trade day" at once, because unanswered circuit-prone flags reject.
- **Contract.** `interfaces/contracts/schema.json` and
  `vibe-trading/shared/generated/api.ts` are regenerated.

### Phase 2: the page becomes the framework's four screens

- **Daily Routine** (today's Live Desk, extended): six-step timeline bound to
  `routineProgress`; the four macro inputs with the server's sentiment tag; a news and
  event log; the sector heatmap; the movers screener with Volume and ATR % quick
  filters added and the dead "Qualified" filter removed; an "Import raw candidates"
  action; the imported list labelled "Raw Candidates: Do Not Trade Yet". The screener
  stays ordered by movement.
- **5-Point Filter Funnel** (new): one card per candidate showing each gate, the
  measured values behind it, the reject reasons and a Pass or Reject badge; the
  attestation toggles; a manual add form that requires a source and warns against
  unverified tips (rule 1); cards ordered by gates passed with auto-rejected last; the
  "Cash Is a Position: No-Trade Day" banner when the server verdict says so.
- **Watchlist and Sizer** (existing): add the "Monitor Only (Wait for Strategy)" label
  and a side-by-side showing how a wider stop reduces quantity. Quantities are labelled
  as after charges. The Propose, Confirm and Cancel controls are hidden, with a note
  that order placement from this page is not enabled. The "Active Trade" section stays
  in the layout, empty, so the framework's separation of monitor-only from active is
  still visible.
- **Journal** (existing): unchanged apart from now persisting.
- A persistent disclaimer banner: educational and process tool, not a recommendation,
  trading carries market risk.
- The local placeholder import and the no-op save are deleted and replaced by calls to
  the phase 1 routes.

### Phase 3: demo days

- Two server fixtures matching the framework's walkthroughs: the active banking day
  (a 5 of 5 private bank, two banking peers, and a +12% textile stock with 25,000
  average volume rejected on gate 1) and the flat no-trade day.
- A "Load Demo Day" switcher. Demo is a separate view: it never overwrites the stored
  workspace (0006 AC-2).

## Calls made by the designer (not yet confirmed by the owner)

- **Raw candidate set:** 30 symbols, the top 10 gainers, top 10 losers and top 10
  volume shockers from the existing screener, de-duplicated and refilled to 30.
- **Circuit-prone is a must-answer attestation.** Unanswered still rejects. This is
  how the "no data source for circuit-prone" gap in `candidate.py` is closed.
- **Gate 4 needs both** news evidence (0006 AC-5) and the user's freshness
  confirmation (framework). The catalyst type is pre-filled from
  `classify_headline_catalyst` and editable.
- **Gate 2 bands are unchanged** (1.0 to 5.5% daily, 0.35 to 2.5% on 15-minute bars).
  The UI highlights the framework's 1.5 to 2% sweet spot.
- **Tab mapping:** the movers screener lives on Daily Routine as step 3 rather than on
  a screen of its own.
- **Demo is view-only** as described in phase 3.
- **Corporate action verified** is true when either the store shows an ex-date near
  the session or the user ticks the attestation. The reject still fires by default
  until one of them is true. The store is empty in production today, so requiring it
  alone would mean no stock down 15% could ever pass.
- **Daily reset, import lifecycle, refresh cadence and the no-trade banner rule** are
  as written in phase 1.
- **Client cannot set Active Trade.**

## Tests

- Gate engine against the framework's two demo days: the bank passes 5 of 5, the
  textile stock is rejected on gate 1, the flat day yields the no-trade verdict.
- Sizer on the framework's two sizing examples: risk plus charges stays within ₹1,000
  and the wider stop gives about half the quantity (181 and 91 on current fees).
- Import route: a symbol with a failed news or restrictions fetch is stored with
  unknowns and rejected with reasons, not preset to safe values.
- State route: a save with a stale revision returns 409; state survives a restart.
- Attestations: an unanswered circuit-prone flag rejects; answering "no" clears it.

## Left to the builder

- Exact request and response shapes, and how `DeskState` is serialised for the store.
- How the 30-symbol import is parallelised. Use the existing history service or
  `ParallelHistoryFetcher`; do not write a new fetch loop.
- Component breakdown of the two new screens.
- Updating the Intraday Edge paragraph in `CLAUDE.md` when paths change.

## Risks and things not verified

- Import time for 30 symbols has not been measured. With live sync running, bars are
  read from the lake; without it, today's intraday bars come through the history
  service's broker fallback, which was not exercised here. If import is slow, run it
  in the background and fill cards in as they arrive.
- Each raw candidate needs the user's circuit-prone answer before it can pass, up to
  30 answers a day. The funnel should ask only for candidates that otherwise clear
  gates 1 and 2.
- News coverage for smaller NSE symbols is unknown; with stricter gate 4, a stock with
  no matching news item cannot pass.
- This repo's shared virtualenv is an editable install pointing at the main checkout.
  Tests must run in place, not from a worktree (see `CLAUDE.md`, standing lesson 1).
