# 0006. Rebuild Intraday Edge on the gateway and core planes

**Date**: 2026-12-06
**Status**: Implemented (2026-12-08)

## Summary

The Intraday Edge page works today as a teaching checklist with four tabs. Its market numbers come from daily bars only, and three of its five gate checks guess the answer from the daily percent move instead of measuring the trading session. This spec keeps the same four tabs, the same routine, and the same screens. It changes where the numbers come from, where the workspace is stored, and how a trade gets placed, so every gate reads measured session data, every save survives a restart, and no order moves without a confirmation step and an idempotency key. The work follows the three plane decision in spec 0004: the gateway owns live feeds, the Python core owns history, quant engines, stored state, and order execution, and the Node layer between the browser and those services stays thin.

## Requirements

**User stories**:
- As a trader opening the page before the market, I want the heatmap, the screener, and each candidate to describe the last finished session correctly, so I never plan a day around a Sunday label or a flat zero that means nothing.
- As a trader at 09:20 IST, I want VWAP, the opening range, and volume pace measured from the minutes traded so far today, so Gate 5 passes or fails on the session in front of me.
- As a trader with a browser tab open all week, I want my watchlist and journal to survive a server restart and to stop two open tabs from silently overwriting each other.
- As an operator of this desk, I want a triggered trade to go through the same confirmation, risk, and idempotency path as every other order in the system, and I want the page to say plainly when the core refuses.

**Acceptance criteria** (the contract, each criterion is IDed and independently checkable):
- **AC-1**: Session day correctness. On a weekend or holiday, with a quote stamp on the non trading day and bars ending on the prior session, the heatmap and quote summary report the prior session as the session day and price the move of that session, or report the move as unknown. A wall clock day with no bars is never reported as the session day, and an unknown move renders as unknown, never as a flat zero invented from the price of the same bar.
- **AC-2**: Durable workspace with conflict detection. The workspace (trading day, candidates, journal, archived days) is stored outside process memory, survives a restart of the Node service, is keyed by workspace id so clients do not share one global state, and a save made with a stale revision is refused with a conflict response that the browser turns into a visible resync. A core outage degrades to the browser draft with a visible stale banner and never resets the user to demo data.
- **AC-3**: Measured intraday technicals. Importing or refreshing a candidate computes session VWAP from 5m or 15m bars (typical price times volume, accumulators reset each IST session day), opening range high and low from the first fifteen minutes of the session (09:15 to 09:30 IST), and ATR(14) on 15m bars with Wilder smoothing seeded by the simple average of the first fourteen true ranges, matching `tradex_analytics.indicators.atr`. Gate 5 passes only from these measured values. No daily percent threshold sets VWAP status, opening range breakout, or freshness anywhere in the new code path.
- **AC-4**: Volume pace. Opening range breakout with volume compares the volume traded in and after the opening range with the expected volume for the same elapsed minutes, estimated from prior sessions of the same symbol. The candidate stores the pace ratio and the minutes elapsed it used, so the gate result can be explained on screen.
- **AC-5**: Fresh catalyst with evidence. Gate 4 passes only when a news item from the gateway names the symbol or its sector, was published after the prior session close, and is stored on the candidate with headline, publisher, published time, and link. A price move alone never sets freshness.
- **AC-6**: Computed beta. Beta is the slope of an ordinary least squares fit of symbol daily returns on Nifty 50 daily returns over the aligned last 252 sessions, computed from bars already loaded for the candidate. When the fit cannot be computed, beta is unknown and renders as such. No constant fallback beta exists in the import or screener path.
- **AC-7**: Full universe screener. The Indian screener covers the Nifty 500 universe from the universe list, enriches candidates with batch quotes, and reports volume pace for the elapsed part of the session instead of a full day volume ratio. Sectors, names, and buckets come from the universe and quote data, not from a hardcoded list of eighteen symbols.
- **AC-8**: Sourced restrictions, tri-state. Circuit prone, trade to trade, free float, tick size, lot size, and corporate action ex dates come from the core restrictions endpoint (instrument directory plus corporate action store), with tick and lot merged from gateway resolve in the BFF. Each flag is true, false, or unknown (null). Circuit unknown and trade to trade unknown fail Gate 3 closed with unverified reasons. Free float unknown warns only and does not block. Corporate action unverified fails Gate 3 only on an abnormal drop (day change at or below −15 percent with no ex date within three calendar days of the session). No restriction field is preset to a safe value on import.
- **AC-9**: Costed position sizer. Quantity respects the rupee risk limit after round trip NSE intraday charges computed from the schedule in `tradex_execution.fees` (brokerage, sell side securities transaction tax, exchange charge, SEBI charge, stamp duty, GST on brokerage plus exchange plus SEBI, each leg capped as the Python schedule caps it), with parity tests against Python vectors. Entry and stop are rounded to the instrument tick size from the resolve endpoint. The plan carries a side and a target price, shows the breakeven price after costs, and flags deployment above the capital guardrails that exist today.
- **AC-10**: Guarded execution. `Mark Strategy Triggered` is replaced by a propose and confirm flow. Confirm sends the bracket (entry, stop, target, side, quantity, product) to core `POST /orders/bracket` with an `Idempotency-Key`, only after gate checks pass on the server, the cap holds, and no revenge cooldown is active. The candidate becomes an active trade only on a core receipt, and the receipt id and mode (paper or live) are stored. A core refusal (session missing, broker capability, risk refusal) is shown verbatim and the candidate stays in monitor state. Releasing a trade in the page does not cancel the broker order; cancellation is a separate explicit action through core.
- **AC-11**: Live refresh with staleness shown. During the session, candidate prices, VWAP, and gate results refresh from gateway bars and quotes without a manual reimport, each value carrying its session day and source. When the feed is older than the refresh budget allows, the value shows a stale marker instead of a fresh looking number.
- **AC-12**: Honest unknowns. Every market value that has no session correct source renders as unknown (null on the wire, a dash in the browser), including benchmark day changes, sector changes, beta, and book spread when no book was observed. The heatmap header and the sector tiles read from one response, so they cannot disagree on the same tab.
- **AC-13**: Journal analytics that match their labels. The journal computes expectancy inputs (average win, average loss, payoff ratio) and a cumulative profit and loss curve ordered by entry date, from stored entries, and a logged loss also blocks order proposals until the reset checklist is confirmed, not only the journal form.

## Decision

**Chosen option**: Option 3: thin Node layer rebuild on the existing gateway and core contracts, as a child of spec 0004.

The rebuild keeps every route shape the browser already uses, adds three routes (refresh, propose, confirm) and one core endpoint (restrictions), moves stored state into the core workspace blob store with revision checks, measures Gate 5 and Gate 4 from gateway session data, and routes execution through the core bracket endpoint behind the proposal flow that spec 0004 already requires.

**Implementation skills**: `codebase-design` (`local`, `/Users/apple/.gemini/config/skills/codebase-design/SKILL.md`)

## Feature design

**Data model sketch**:

Stored state (one JSON blob in the core workspace store, layout id `intraday-edge:<workspaceId>`, default workspace id `desk`, guarded by optimistic revision):

- `activeDemo`, `tradingDay` (date is an IST session day, macro inputs typed by the user, routine progress flags, manual no trade override), `newsEvents[]` (manual log entries with category, headline, sector, logged time, optional link and published time), `sectors[]` (last synced snapshot: sector, index symbol, index level, change percent or null, status word, source, session day), `archivedDays[]` (date plus symbols, capped at fourteen entries as today), `revengeCooldownActive`, `lastLossSymbol`.
- `candidates[]` stores only what the user or the import decided: id, symbol, name, sector, source, status (`RAW`, `FINAL_WATCHLIST`, `ACTIVE_TRADE`), chasing confirmed flag, catalyst type and description plus evidence (headline, publisher, published time, link) when news supplied it, manual restriction acknowledgements, and position plan inputs (total capital, max risk percent, side, planned entry, planned stop, target price, key levels note).
- `journalEntries[]` stores the manual log as today, plus an optional order id when the entry came from a confirmed bracket.

Computed state (rebuilt on every read, never stored as truth): current price, day change, gap, Nifty change, liquidity block (twenty session average volume, volume pace ratio, bid, ask, spread percent, top bid quantity, book observed flag), volatility block (15m ATR(14), daily ATR(14), ATR percent on the 15m value, beta plus beta window sessions), technical block (last VWAP, VWAP status word derived from price against VWAP, opening range high and low, breakout flag with pace ratio and minutes elapsed, relative strength percent against Nifty), gate results with reasons, position plan outputs (quantity, round trip fees, breakeven price, capital deployed), emergency guardrails, and journal analytics. Rejected is a computed display state when Gates 1 to 3 fail; it is not a stored status, so a candidate can never be stuck in a stored rejected state that hydrate has to undo.

**State transitions**:

- `RAW` to `FINAL_WATCHLIST`: server confirms all five gates pass, the watchlist holds fewer than five names, and the save revision matches.
- `FINAL_WATCHLIST` to `ACTIVE_TRADE`: only on a core bracket receipt from the confirm step. The receipt order id and session mode are stored with the candidate.
- `ACTIVE_TRADE` to `FINAL_WATCHLIST`: an explicit release action in the page. Release changes page state only and says so; cancelling the broker order is a separate core call with its own confirmation.
- Any status back to `RAW`: when a refresh makes a gate fail, computed state demotes the candidate and the page shows the failing reason. Nothing is silently rewritten in stored state.

**API surface**:

| Endpoint | Method | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `/api/intraday/state` | GET | `refresh` flag optional | stored state, computed payload, revision | none in browser, service token forwarded to core | 200 with degraded flag when core is down |
| `/api/intraday/state` | PUT | stored state, revision | hydrated payload, new revision | service token forwarded to core | 409 stale revision, 400 invalid payload |
| `/api/intraday/demo` | POST | mode | payload after load | as above | 400 unknown mode |
| `/api/intraday/candidates/from-symbol` | POST | symbol, sector optional, source, catalyst type optional | workspace, candidate with measured blocks and evidence, alreadyExists | none | 400 missing symbol, 502 with per field unknowns when feeds miss |
| `/api/intraday/candidates/refresh` | POST | candidate ids optional (empty means all) | workspace with recomputed blocks, per candidate error notes | none | 200 partial data is reported per candidate |
| `/api/intraday/sync-heatmap` | POST | none | workspace, heatmap, one shared session day | none | 502 when gateway and lake both miss |
| `/api/intraday/heatmap`, `/api/market/indian-heatmap` | GET | none | benchmarks plus sectors, change or null | none | 200 degraded tiles render unknown |
| `/api/market/indian-screener` | GET | universe optional, limit optional | Nifty 500 items with pace, benchmarks | none | 200 partial items with source per row |
| `/api/intraday/macro-volatility` | GET | days | crude and dollar index volatility series (unchanged contract) | none | as today |
| `/api/intraday/orders/propose` | POST | candidateId | proposal id, confirmation token, expires at, order summary | none in browser, token held on server | 409 a gate fails or cap reached, 422 stop and target do not bracket the entry, 423 cooldown active |
| `/api/intraday/orders/confirm` | POST | token | core receipt order id and status, workspace | token single use | 403 unknown or expired token, 409 token already used, 422 core refusal reason passed through |
| `/api/intraday/restrictions/{exchange}:{symbol}` (core) | GET | exchange, symbol | series, tick size, lot sizes, trade to trade flag, free float percent or null, corporate action ex dates, source | core auth pattern, fail open only when no key is configured | 404 unknown instrument, 422 bad id |

Core endpoints this design calls and does not change: `GET /api/charts/history/{exchange}:{symbol}` with `interval` 15m, 5m, or 1D for lake history; `GET` and `PUT /api/charts/workspace/{layout_id}` for the blob store; `POST /orders/bracket` for execution; `POST /api/charts/indicators/compute` only as a parity cross check in tests. Gateway endpoints this design calls: `GET /v1/history/{id}` and `POST /v1/history/batch` with 15m, 5m, and 1d timeframes, `POST /v1/quotes`, `GET /v1/quote/{id}`, `GET /v1/depth/{id}`, `GET /v1/news`, `GET /v1/instruments/resolve`, `GET /v1/fundamentals/{id}` for the sector label only.

**Value sourcing**:

| Action | Value produced or displayed | Source |
|---|---|---|
| Session day for heatmap, quote summary, and tiles | the IST session day being priced | the newest daily bar date, or a quote stamp only when a bar exists on that day; never the wall clock day alone |
| Heatmap level and day change | last price, change percent or null | gateway batch quote for level, `prevSessionClose` over daily bars against the session day for the baseline |
| Candidate price, day change, gap | last price, change, gap | gateway quote only when it carries both last price and previous close for the same session, else the last daily bar and its prior bar |
| VWAP status, opening range, breakout | last VWAP, range high and low, breakout flag | today 5m or 15m bars from the gateway history endpoint, filtered to the session in IST, typical price times volume accumulation reset per session day |
| Volume pace | pace ratio, minutes elapsed | today intraday bars summed to now, against the same elapsed minutes summed over prior sessions of the symbol from daily 1m history or the first bars of prior days when available, else against full day average scaled by elapsed fraction of 375 session minutes, with the method named in the payload |
| ATR values | daily ATR(14), 15m ATR(14) | daily bars and 15m bars respectively, Wilder smoothing as in `tradex_analytics.indicators.atr` |
| Beta | beta or unknown | ordinary least squares over aligned daily returns, symbol against Nifty 50, last 252 sessions |
| Fresh news and evidence | headline, publisher, published time, link, fresh flag | gateway news items filtered to mentions of the symbol, its name, or its sector index, published after the prior session close |
| Restrictions, tick, lot | flags, tick size, lot sizes, ex dates | core restrictions endpoint (instrument directory plus corporate action store) |
| Position quantity, fees, breakeven | quantity, fee breakup, breakeven price | plan inputs plus the fee schedule ported from `tradex_execution.fees` with parity tests; tick size from the resolve endpoint |
| Workspace revision | revision per save | core workspace blob store put and get |
| Order receipt | order id, status, mode | core bracket endpoint receipt |
| Journal expectancy and curve | average win, average loss, payoff ratio, cumulative points | computed from stored journal entries ordered by date |

**Key invariants**:

- Stored state holds user decisions and evidence. Measured values are computed on read from named sources and are never written back as truth, so a refresh can correct a stale gate result without rewriting history.
- The session day always comes from bars. A quote stamp on a day with no bar can move a price tile, but it can never move the session day, the baseline choice, or `as_of`.
- Unknown is a first class outcome. Missing baseline, missing beta, missing book, and missing restriction data render as unknown and fail the gate they belong to, except spread, where an unobserved book keeps the volume leg decisive and marks the tile clearly.
- Gate failures 1 to 3 reject with reasons, failures 4 and 5 leave the candidate raw and not tradable. Promotion checks run on the server inside the save, including the five name cap and the cooldown block on proposals.
- A bracket is a pair. The propose step refuses a lone stop or a lone target and refuses any pair that does not bracket the entry on the traded side, matching the rule in `tradex_strategy.core.brackets`.
- Every money moving call carries an idempotency key generated at propose time and reused only by the confirm retry of that same proposal.

**Security model**:

The browser talks only to the Node layer on port 3090. Gateway and core base URLs and the core service token stay on the server in the existing config module and are never serialized to the browser. Core workspace writes ride the core auth pattern through that token. Proposal tokens are single use, expire quickly, and live only in server memory, so a restart invalidates outstanding proposals safely. Paper mode is the default path because the core session decides the mode; live submission additionally requires the core live orders switch and broker bracket capability, and any refusal surfaces to the user unchanged.

**Configuration required**:

- `GATEWAY_URL`: gateway base URL (default `http://127.0.0.1:8100`), already present.
- `CORE_API_URL`: core base URL (default `http://127.0.0.1:8000`), already present.
- `CORE_SERVICE_TOKEN`: bearer token for protected core routes, already present.
- `INTRADAY_WORKSPACE_ID`: workspace key suffix for the blob store (default `desk`). New, optional.
- One ops check, no new variable: the core process must be booted with a file backed workspace database path, not the in memory default in the chart router factory, or AC-2 cannot hold. The build plan verifies this at boot.

**Critical test scenarios** (each maps to an acceptance criterion in ## Requirements):

- Happy path: import TCS on a Friday fixture session, VWAP, opening range, pace, beta, news evidence, and all five gates compute from measured inputs, verifies **AC-3**, **AC-4**, **AC-5**, **AC-6**
- Session day edge: quote stamp on Sunday with bars ending Friday, heatmap reports Friday and the Friday move, verifies **AC-1**, **AC-12**
- Persistence: save a workspace, restart the Node service, reload, state intact; save from a second tab with an old revision and receive a conflict, verifies **AC-2**
- Failure case: gateway down during import, candidate carries unknowns and fails closed with reasons instead of preset safe flags, verifies **AC-8**, **AC-12**
- Money case: sample fills priced by the TypeScript fee port match Python `FeeCalculator` vectors to the paisa, quantity never exceeds the rupee risk limit after costs, verifies **AC-9**
- Execution case: propose with a lone stop is refused, confirm twice with one token submits once, core refusal leaves the candidate in monitor state, verifies **AC-10**, **AC-13**
- Universe case: screener returns Nifty 500 rows sorted by absolute day move with pace values and per row source, verifies **AC-7**

## Flows

[flows.md](flows.md) holds the request level design: one flow per user action (page load, heatmap sync, screener load, candidate import, manual add, refresh, gate evaluation, promotion, sizing, propose and confirm, journal and cooldown, macro and news log, revision conflicts, session day derivation), each step marked stored, computed, or external call, with failure branches and sequence diagrams for the flows that cross processes.

## Build plan

Ordered as thin slices through every layer first, then thickening, matching the approach spec 0004 already uses.

1. Session day fix in `vibe-trading/backend/services/marketData.ts` at both sites (`sessionDayOf` in the heatmap and the quote summary `asOf`), with a Sunday stamp fixture test in `marketData.heatmap.gateway.test.ts`, satisfies **AC-1**, **AC-12**
2. Timeframe aware intraday loader. Add `loadIntradayBars` beside `loadMarketSeries` (the daily loader cache key has no timeframe and must not be reused for intraday bars), parse gateway bar epoch stamps to IST, keep only the requested session 09:15 to 15:30, sort and dedupe. Add a raw bars reader in `coreClient.ts` that returns intraday timestamps without collapsing by day (the current history reader collapses to one bar per day and would destroy intraday shape). Add `coreWorkspaceGet` and `coreWorkspacePut` in the same module. Satisfies **AC-3**, **AC-11**
3. Indicator module `vibe-trading/backend/services/intradayIndicators.ts`: session VWAP (typical price), opening range from the first 15m bar or the first three 5m bars, Wilder ATR(14) matching `tradex_analytics.indicators.atr`, opening volume pace, and `olsBeta` over aligned daily returns. Parity tests against the checked in `vwap` golden fixture values for a fixed bar set. Satisfies **AC-3**, **AC-4**, **AC-6**
4. Candidate import and refresh rewrite. `buildIndianCandidateFromMarket` returns measured blocks (quote with same session previous close rule, 15m bars, VWAP, range, pace, ATR values, beta, depth with observed flag), news evidence filtered by mention and publish time through the existing `gatewayNews` client, and tick size. `createIndianCandidateInWorkspace` stores decisions and evidence only. Gate evaluation reads measured blocks. Manual add form stops presetting VWAP status, beta, and freshness. Satisfies **AC-3**, **AC-4**, **AC-5**, **AC-6**
5. Screener rebuild. Universe symbols from the core symbols endpoint with `source=universe` and `universe=nifty500` (fallback to the checked in universe list with a degraded marker), batch quotes for day change, batch 15m history for the top movers to compute pace, sector from universe or fundamentals label. Remove the eighteen symbol constant from the live path. Satisfies **AC-7**, **AC-12**
6. Core restrictions endpoint in `tradex_interfaces` (new small router, instrument directory plus `CorporateActionStore`, response shape in the API table), BFF client for it, Gate 3 fail closed on unknown. Satisfies **AC-8**
7. Persistence through the core workspace blob store. Layout id `intraday-edge:<INTRADAY_WORKSPACE_ID>`, revision carried in `GET` and `PUT /api/intraday/state`, localStorage becomes a draft cache only and never the source of a reset to demo. Cap and gate promotion checks move into the save path on the server. Boot check that the core workspace database path is file backed. Satisfies **AC-2**
8. Sizer v2. Add side and target to the plan, port the intraday fee schedule from `tradex_execution.fees` (including the per order brokerage cap per leg and GST on brokerage plus exchange plus SEBI), parity vectors from Python, tick rounding from the resolve endpoint with a per symbol cache, breakeven display. Satisfies **AC-9**
9. Execution flow. Propose route reusing the order proposal pattern already in `toolRegistry.ts` (single use token, short expiry), confirm route calling core `POST /orders/bracket` with a generated `Idempotency-Key` and the bracket DTO fields (`side`, `quantity`, `price`, `stop_loss_price`, `target_price`, `trailing_jump`, `product`), receipt stored on the candidate, release and cancel actions separated. Cooldown blocks propose. Satisfies **AC-10**, **AC-13**
10. Refresh loop and journal honesty. Browser refreshes candidates on an interval during the session with stale markers from the computed `asOf` session and source fields. Journal analytics gain expectancy inputs and the cumulative curve. Satisfies **AC-11**, **AC-13**
11. Docs and handbook. Update the Intraday Edge paragraphs in `CLAUDE.md` (paths are load bearing in this repo) and link this spec from spec 0004 follow up. Satisfies **AC-12** (provenance rules stay written where the next reader will find them)

## Migration plan

**Strategy**: strangler inside the page. Route paths and tab structure stay. Computed fields are additive on the wire during transition. Demo scenarios keep working because they seed stored state only.

**Phases**:

1. Correctness slices that need only the gateway (build plan steps 1 to 5). The page stays on in memory state.
2. Core slices (steps 6, 7, and 9). The restrictions route and the workspace blob store are additive on the core. The browser draft migrates on first load: stored v2 local state is uploaded once with its revision, later saves carry revisions.
3. Execution last, because it needs a booted core session and the proposal flow from spec 0004 phase 5.

**Rollback**: revert the Node commits per slice. Core changes are new additive routes and can stay in place unused. The localStorage v2 draft remains readable by the old build until the migration upload runs, and the upload is a copy, not a move, so rollback after step 7 still finds the draft.

**Risks**: the core workspace database default is in memory in the router factory, so step 7 must verify the boot path passes a file path. Gateway 15m history for symbols outside the broker set may return Yahoo bars with thinner volume, which the evidence fields must show. Batch history for the screener top movers can exceed the interactive budget, so enrichment is capped and partial results carry per row source.

## Consequences

**Positive**:

- Every gate result can be explained from stored evidence plus named sources, and the weekend class of bug has a regression test at both sites.
- One workspace per id with revision checks ends the shared global state and the silent overwrite between tabs.
- The page stops duplicating quant judgement in heuristics. VWAP, ATR, and beta follow the Python definitions, and heavy screening stays available through core when a scanner definition is added later.
- Execution inherits the core risk pipeline, idempotency, and broker capability checks instead of inventing a second path.

**Negative / tradeoffs**:

- The 15m math lives in TypeScript while the canonical indicators live in Python. Parity tests pin the formulas, but a future change to the Python VWAP or ATR must land in both places or the parity test must fail loudly first.
- Live session bars come from the gateway, so a gateway outage degrades Gate 5 to unknown where today it guesses. The page will show more unknowns during outages by design.
- Three processes must run for the full build (gateway, core, Node). Steps 1 to 5 work with gateway plus Node only, which keeps the early slices shippable before core boot discipline exists.

**Neutral**:

- The browser draft in localStorage remains as an outage cache, which is a behaviour change users may notice as a stale banner where today the tab quietly carries on.
- The demo scenarios stay, and now seed stored state only, so demo candidates show computed unknowns until a refresh measures them. That is more honest and slightly less pretty in screenshots.

## Follow up

- [ ] Live streaming of bars and indicator pushes through core `/ws/stream` or the `/ws/ticks` relay planned in spec 0004 phase 3, replacing the refresh interval when that relay lands.
- [ ] Footprint and orderflow scoring (`tradex_analytics.orderflow`, `footprint`) once a tick tape reaches the Node layer. Needs tick plumbing that does not exist today, so it is not in this build.
- [ ] A core scanner definition for premarket screening over the lake, using `ScannerEngine` and the bulk prefetch provider, to complement the live batch screener.
- [ ] Corporate action endpoint review: if the directory master later carries free float and circuit fields directly, simplify the restrictions endpoint to a passthrough.
- [ ] BSE symbols stay out of scope until a BSE fee table exists (`tradex_execution.fees` prices NSE cash only today).

## Rationale

See [rationale.md](rationale.md) for the audit of the current build, the options record, and the contract inventory this design rests on.
