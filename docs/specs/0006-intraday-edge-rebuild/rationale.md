# 0006 rationale: audit of the current Intraday Edge build

## Context

The page at `http://localhost:3090/intraday-edge` is a four tab manual workflow (Daily Routine, 5-Point Filter Funnel, Watchlist and Position Sizer, Process and Trade Journal) built in the `vibe-trading` React and Express workspace. A review of the page was checked against the code and against the live servers on 2026-12-06. This file records what the current build actually does, which findings were verified, and what contracts already exist in the gateway and the core, because the rebuild in `index.md` should reuse real contracts instead of inventing new ones. Spec 0004 already decided the shape of travel between these processes (gateway on 8100 for feeds, core on 8000 for history, quant, stored state, and execution, Node layer on 3090 as the thin layer in front of the browser). This spec is a child of that decision, not a rival to it. Spec 0004 names Intraday Edge directly in its AC-4 (provenance rules for the intraday routes) and AC-8 (order actions from Intraday Edge pass through confirmation and idempotency before reaching core).

## Current build evidence

| Layer | File | What it does today | Shape problem |
|---|---|---|---|
| Page shell | `vibe-trading/frontend/pages/IntradayEdge.tsx` | Owns workspace state, optimistic commits, demo loading, cooldown trigger on journal loss | Reasonable shell. Several handlers write derived decisions into stored state, which the server then has to undo |
| Tabs | `frontend/components/intraday/*.tsx` | Routine checklist with manual macro inputs and a real news wire section, five gate cards with editable fields, sizer inputs, journal form and chart | Gate fields are user editable numbers with no source shown, so a typed value and a measured value look the same |
| Browser client | `frontend/lib/intradayEdge.ts` | Types duplicated from the backend, fetch helpers, localStorage key `vibe-trading:intraday-edge:v2` | Types are maintained in two places (browser copy and backend service) instead of one shared module |
| Routes | `vibe-trading/backend/routes/intradayRoutes.ts` | Thin Express routes for state, demo, evaluate, heatmap sync, candidate import, macro volatility | Fine shape. The missing routes are refresh, propose, and confirm |
| Backend service | `vibe-trading/backend/services/intradayEdge.ts` | Gate evaluation, position plan, demo scenarios, journal analytics, in memory server state, candidate creation from market data | Holds quant judgement as thresholds on daily percent, stores derived values as state, and keeps the one global workspace in a module variable (line 1177) |
| Market data | `vibe-trading/backend/services/marketData.ts` | Daily bar loading with gateway first and core lake second, quote summary, heatmap, eighteen symbol screener, macro volatility, candidate assembly with ATR, beta default, depth and quote budgets | Daily only by construction. The loader cache key carries no timeframe, so it cannot serve intraday bars without a new path. Beta falls back to 1.2. The screener universe is a hardcoded constant |
| Gateway client | `vibe-trading/backend/services/gateway.ts` | Batch quotes, batch history, single history with a timeframe parameter, depth, news, fundamentals, instrument search | Already offers almost every call the rebuild needs. The intraday feature uses only daily history, one quote, one depth call, and fundamentals for a sector label |
| Core client | `vibe-trading/backend/services/coreClient.ts` | Health probe and parquet history fallback on port 8000 | The history reader collapses bars to one per day (lines 141 to 160), which destroys intraday shape. No workspace or order calls exist yet |
| Tests | `vibe-trading/backend/__tests__/intradayEdge.liquidity.book.test.ts` plus gateway and market data suites | Liquidity gate behaviour with an observed and unobserved book, gateway client shapes, heatmap and depth behaviour with mocked fetch | No test covers VWAP, opening range, beta, session day selection, fee math, or state persistence for this page |

## Verified findings

Each finding was checked in code on 2026-12-06, and the heatmap finding was reproduced live the same day.

1. **Weekend heatmap bug, reproduced live.** `GET /api/intraday/heatmap` returned session day 2026-12-06 (a Sunday) with Nifty 50 at 25698.9 and change 0, Sensex at 83796.94 and change 0, and every sector tile at 0 with status Mixed. The screener at the same moment reported session day 2026-12-04 with real Friday moves (HCLTECH +4.37 percent). Mechanism: the heatmap takes its session day from the quote stamp (`sessionDayOf`, marketData.ts lines 1504 to 1509), the broker stamps a weekend quote with the wall clock day, and `prevSessionClose` (lines 290 to 293) then picks the Friday bar as the baseline for a Friday priced quote, giving zero. The quote summary has the same stamp pattern for its `asOf` value (line 1162). The code comments in both places already state the right rule (unknown baseline is null, never zero); the session day derivation breaks it.
2. **Gate 5 is guessed.** In `createIndianCandidateInWorkspace` (intradayEdge.ts lines 1315 to 1331), VWAP status comes from the daily percent move (at or above +0.75 percent reads Above VWAP, at or below −0.75 percent reads Below VWAP), the opening range breakout flag is the absolute daily move at or above 1.0 percent, and relative strength is the daily move minus the Nifty move. No intraday bar is fetched anywhere in the feature. The manual add form presets the same fields (FivePointFilterTab.tsx lines 239 and 256).
3. **Gate 4 freshness is guessed.** `isFreshNews` is the daily move at or above 0.75 percent or the absolute gap at or above 1.0 percent (intradayEdge.ts line 1312). No news call is made during candidate creation, even though the same backend already calls gateway news for the dashboard wire and for the news section inside Daily Routine.
4. **Screener is eighteen symbols on daily bars.** `INDIAN_SCREENER_UNIVERSE` holds eighteen large caps with hardcoded beta constants (marketData.ts lines 1622 to 1647). `getIndianIntradayScreener` loads 252 daily bars per symbol and never calls batch quotes. The volume ratio is the last daily bar volume over the average of the prior twenty daily bars, a full day ratio that cannot pace a live session. The browser shows at most ten rows.
5. **Beta falls back to a constant.** Any symbol outside the eighteen gets beta 1.2 (marketData.ts line 1908). The manual form also presets 1.2. Beta is not gated today; it only produces a warning below 1.0.
6. **ATR is always daily, restrictions are preset.** Imported candidates store the daily ATR(14) with timeframe Daily (intradayEdge.ts line 1291) and restriction flags all safe with corporate actions verified (lines 1296 to 1302). The timeframe selector in the gate card relabels the same number and switches the pass band, which is worse than a wrong label. The Python ATR uses Wilder smoothing seeded by a simple average; the TypeScript `computeAtr14` uses a plain mean of the last fourteen true ranges, so even the daily value drifts from the core definition.
7. **Depth budget and synthetic tick.** Depth is budgeted at 1200 ms (marketData.ts line 1784). On a miss the import synthesizes a bid and ask from the price (tick 0.05 under 1000 rupees, 0.10 at or above), marks the book unobserved, and the liquidity gate then skips the spread leg by design (intradayEdge.ts lines 299 to 301). The underlying fill keeps running and warms the gateway cache, so a retry often succeeds. The vibe depth client clamps levels to twenty (gateway.ts line 741) although the gateway route allows thirty.
8. **Sizer has no costs, no side, no tick.** `calculatePositionPlan` (intradayEdge.ts lines 247 to 278) is risk amount divided by entry minus stop distance, floored. The screen labels deployed capital as excluding brokerage. There is no target price, no LONG or SHORT side, no tick rounding, and no margin concept. `Mark Strategy Triggered` flips a status string (IntradayEdge.tsx lines 376 to 385) and places nothing.
9. **State lives in one module variable.** `serverIntradayState` starts as demo one (intradayEdge.ts line 1177). Every client shares it. Restarts lose it, and recovery depends on a browser tab reuploading yesterday local state, which only happens when the stored date equals today (UTC date, IntradayEdge.tsx lines 53 to 95). The five name watchlist cap is enforced in the browser only. The sync heatmap handler writes the heatmap session day into the trading day date (intradayEdge.ts line 1212), so the Sunday bug propagates into stored state.
10. **Journal labels overstate the math.** `computeJournalAnalytics` returns win rates and profit grouped by process, catalyst, and sentiment. There is no expectancy and no cumulative curve, and the revenge cooldown blocks only the journal form, not promotion or trade toggling in other tabs.
11. **Two smaller correctness notes.** The heatmap header in the browser comes from a separate heatmap fetch while the sector tiles come from stored state, so header and tiles can disagree until the user presses sync. The macro volatility series is real when feeds answer, but its dollar index alignment falls back to positional indexing when dates misalign (marketData.ts lines 1370 to 1373), which the rebuild leaves alone except for carrying the session day rule into it.

## Contracts that already exist

Verified in code, and the two read calls below were probed live on 2026-12-06.

**Gateway (port 8100).**

- `GET /v1/history/{instrument_id}` takes a `timeframe` string and `fill_gaps`. The domain registry covers 1m, 5m, 15m, 30m, 1h, 1d, and 1w, with one hole: Dhan has no native 30m interval, so 30m needs Upstox or resampling from 15m bars. Live probe: `NSE:TCS` at timeframe 15m for Friday 2026-12-04 returned broker bars from Upstox with volumes, starting at the 09:15 IST bar. Today's session bars live here during market hours; the parquet lake is an after the close record, which is why Gate 5 must read the gateway.
- `POST /v1/history/batch`, `POST /v1/quotes` (batch client caps at 500 ids), `GET /v1/quote/{id}`, `GET /v1/depth/{id}` (route allows 1 to 30 levels; delivered levels depend on broker capability), `GET /v1/news?instruments=...&page_size=` (Upstox backed, up to 50; live probe for `NSE:TCS` returned market wrap and sector articles tagged with the instrument, so relevance filtering by mention is mandatory), `GET /v1/instruments/resolve` (returns tick size and per broker lot sizes), `GET /v1/fundamentals/{id}`.
- The vibe client already wraps all of the above (`gatewayHistoryById` with timeframe parameter at gateway.ts line 503, `gatewayNews` at line 588, `gatewayQuotesBatch` at line 437). The rebuild needs no new gateway client surface.

**Core (port 8000, `tradex_interfaces`).**

- `GET /api/charts/history/{exchange}:{symbol}` with `interval` in the registry spellings, lake first and broker fallback second, closed bars only with `last_closed_time`. The vibe reader must gain a raw mode; today it collapses by day.
- `POST /api/charts/indicators/compute` with body `{exchange, symbol, interval, from, to, id, params}` and auth dependency that fails open only when no key is configured. The VWAP implementation (`_fn_vwap`, indicators.py lines 824 to 867) anchors per session day, uses typical price times volume, and returns bands when requested. `vwap_session` returns the value column only.
- `POST /api/charts/scanner/run` with body `{id, window_days}` runs a registered `ScannerDefinition` over its universe through `ScannerEngine` with a bulk lake prefetch on a worker thread. The shipped `nifty500_technical` definition checks only close above 100 and a positive 10 bar rate of change, so a gate shaped definition is new work, listed as follow up rather than a blocker.
- `GET`, `PUT`, and `DELETE /api/charts/workspace/{layout_id}` over `WorkspaceStore` (SQLite, one lock, optimistic revision with conflict response, blob size guard, layout id length check only). Writes carry auth and CSRF dependencies with the same fail open in dev rule. This is the persistence home for AC-2, with one boot condition: the chart router factory defaults the database path to in memory, so the deployment must pass a file path.
- `POST /orders/bracket` (mounted at the app root, no prefix) takes the DTO in `contracts.py` lines 89 to 92 (`side`, `quantity`, `price`, `stop_loss_price`, `target_price`, `trailing_jump`, `product` on top of the plain order fields), requires an `Idempotency-Key` header, a bound session, and the trading mode guard, checks live enablement and broker bracket capability, and runs the engine pipeline (idempotency, risk, fill, record). The strategy side builder `protective_request` (`tradex_strategy.core.brackets`) is a separate path for signals and backtests; the HTTP DTO builder is the one this feature must call.
- Fees: `INTRADAY_SCHEDULE` in `tradex_execution.fees` lines 176 to 187 (brokerage 0.03 percent capped at 20 rupees per order, sell side STT 0.025 percent, exchange 0.00345 percent, SEBI 0.0002 percent, stamp duty 0.003 percent on both sides marked conservative in the module docstring, GST 18 percent on brokerage plus exchange plus SEBI). No HTTP endpoint exposes fee pricing, so the sizer ports the schedule and pins it with parity vectors. The module also states what it does not price (DP charges, IPF, research fund, clearing charges, any BSE table), which matches an NSE intraday scope.
- Pure library pieces with no route today: `ScreeningPipeline` and filters over plain dicts (`analytics/screening.py`), `advance_decline`, `breadth_indicator`, and `trin` over return lists (`analytics/breadth.py`), `imbalance` and `cvd_from_quotes` (`analytics/orderflow.py`), `Footprint` (`analytics/footprint.py`), and `CorporateActionStore` (`market_data/corporate_actions.py`, no gateway or core route found). The rebuild uses breadth aggregation over screener rows in the Node layer, adds the one small restrictions route, and leaves footprint and orderflow to follow up because no tick tape reaches the Node layer today.

**Spec 0004 status.** In Progress. Its phase 1 items (gateway client completion, core history fallback, honest provenance) are visible in the current code. The order proposal pattern exists in `toolRegistry.ts` (single use token, see the agent orchestrator test). The `/ws/ticks` relay from its phase 3 was not found in the backend, so this rebuild uses a refresh interval first and treats streaming as a follow up on that relay or on core `/ws/stream` (`subscribe_bars` messages in `stream.py`).

## Options considered

### Option 1: Patch the heuristics in place

Keep daily bars and in memory state. Fix the weekend session day, tune the percent thresholds, and persist the Node variable to a JSON file.

**Pros**:

- Smallest diff. No core dependency. Ships in days.

**Cons**:

- Gate 5 stays a guess dressed as a measurement, which is the central defect.
- Keeps two quant dialects (TypeScript thresholds here, Python definitions in core), the exact drift spec 0004 was written to end.
- Still shares one global workspace unless the file store grows revision handling, at which point the savings are gone.

### Option 2: Browser calls gateway and core directly

Skip most of the Node layer for market reads and let the React app call ports 8100 and 8000 itself.

**Pros**:

- Fewer hops for chart shaped reads.

**Cons**:

- Breaks the security model in spec 0004: service tokens and broker keys would have to reach the browser, and core auth would need a browser story that does not exist.
- Duplicates shaping logic per client and leaves chat tools with no shared server side path.
- CORS and mixed origin handling become permanent tax on every screen.

### Option 3: Thin Node layer rebuild on existing contracts (chosen)

Keep the browser on port 3090. Read live session data from the gateway, lake history and stored state and execution from the core, and do shaping, proposal tokens, and journal math in the Node layer. Add exactly one core route (restrictions) and reuse the workspace blob store and the bracket endpoint as they are.

**Pros**:

- Matches the spec 0004 decision, so this page stops being the counter example to it.
- Live Gate 5 data comes from the only place live session bars exist during market hours.
- Persistence and execution reuse tested core machinery (revision conflicts, idempotency, risk pipeline, broker capability checks).
- Early slices (session day, intraday loader, indicators, import, screener) need only gateway plus Node, so value lands before core boot discipline matters.

**Cons**:

- Three processes for the full build, with the file backed workspace database as a boot condition to verify.
- VWAP and ATR formulas will exist in TypeScript as well as Python, pinned by parity tests instead of by a single implementation.

### Option 4: Port the Python quant stack into Node

Reimplement indicators, screening, fees, and stores in TypeScript inside `vibe-trading/backend`.

**Pros**:

- One backend process besides the gateway.

**Cons**:

- Spec 0004 already rejected this: it duplicates tested Python logic, needs heavy native bindings for parquet in Node, and breaks the zero discrepancy rule between web numbers and core reports.

## Rationale

The current build fails in one main way: it stores guesses where measurements belong. Stored gate inputs (VWAP status, freshness, restriction flags, beta) are written at import time from daily percent thresholds and then treated as facts by every later read, while the systems that can actually measure the session (gateway intraday history, gateway news, core indicators and lake, core instrument directory) sit unused next door. Option 3 inverts that split, and the stored against computed model in `index.md` is the mechanism: user decisions and evidence persist, measured values recompute from named sources on every read. Two findings shaped the sequencing. First, live session bars exist only at the gateway during market hours, since the lake is written after the close, so Gate 5 belongs on gateway reads with the core as history fallback, not the other way round. Second, the core already solved the two hard state problems this page reinvents badly (revision checked blob storage in `WorkspaceStore`, idempotent risk checked bracket submission in the orders pipeline), and spec 0004 AC-8 already promises that Intraday Edge orders will pass through confirmation and idempotency. Building those pieces again in Node would fight both the code and the recorded decision. The one real trade off is the TypeScript copies of VWAP, ATR, beta, and fees. Those four are small, closed form, and testable against Python vectors and goldens, which is a fair price for keeping live session math next to the live session feed. Everything heavy (scanning five hundred symbols against the lake, backtests, footprint) stays in Python.

## References

**Project sources** (verifiable, in this repo):

- `docs/specs/0004-vibe-trading-unification.md`, the three plane decision and AC-4 and AC-8 rules this spec implements for one page
- `CLAUDE.md`, standard broker interfaces, datalake facts, and the protective levels path
- `vibe-trading/backend/services/marketData.ts` and `intradayEdge.ts`, the current build audited above
- `vibe-trading/backend/services/gateway.ts`, `coreClient.ts`, and `toolRegistry.ts`, the clients and proposal pattern reused
- `gateway/src/tradex_gateway/routes/history.py`, `news.py`, `instruments.py`, and `depth.py`, the feed contracts
- `interfaces/src/tradex_interfaces/routes/chart.py`, `orders.py`, `contracts.py`, and `workspace_store.py`, the core contracts
- `analytics/src/tradex_analytics/indicators.py` (`atr`, `_fn_vwap`, `vwap_session`), `execution/src/tradex_execution/fees.py` (`INTRADAY_SCHEDULE`), `strategy/src/tradex_strategy/core/brackets.py` (`protective_request` pair rule)
- Live probes on 2026-12-06: `:3090/api/intraday/heatmap` and `:3090/api/market/indian-screener` outputs quoted in finding 1, `:8100/v1/history/NSE:TCS?timeframe=15m` and `:8100/v1/news?instruments=NSE:TCS` responses

**Practices and standards**:

- Idempotency keys for money moving calls, single use confirmation tokens for order proposals (spec 0004 security model)
- Optimistic revision checks on shared stored state (core `WorkspaceStore` pattern)
- Session anchored bar grids from the one registry in `tradex_domain.timeframe` (09:15 IST anchor, `bucket_start`)
