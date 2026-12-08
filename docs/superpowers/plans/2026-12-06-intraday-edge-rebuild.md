# Intraday Edge Rebuild Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Status (2026-12-08):** Landed in d9dc0660..7cd85216 (Tasks 1, 2, 3, 4, 5, 8, 10, 11); Tasks 6, 7, 9 landed earlier in ad5ce3f8 under equivalent names (restrictions route, `coreWorkspaceGet`/`coreWorkspacePut` blob sync in `intradayEdge.ts`, `proposeOrder`/`confirmOrder` over `orderProposals.ts`). All 55 step checkboxes checked 2026-12-08. Spec 0006 Status stays Proposed pending user ratification; see `docs/superpowers/plans/2026-12-08-pending-replan.md`.

**Goal:** Rebuild `/intraday-edge` so every gate reads measured session data (gateway 15m bars, gateway news, core restrictions), the workspace survives restarts with revision checks, the sizer prices real NSE intraday costs, and trades execute through core `POST /orders/bracket` behind a proposal token.

**Architecture:** Spec 0006 three plane shape. Browser talks only to the Node layer on 3090. Node reads live session data from gateway 8100, lake history and stored state and execution from core 8000, and computes VWAP, opening range, pace, ATR, and beta from fetched bars with parity tests against the Python definitions. Stored state holds user decisions and evidence only; measured blocks compute on read. One new core route (restrictions) is added; everything else reuses existing contracts.

**Tech Stack:** TypeScript (Express BFF, React frontend, `node:test` via tsx), Python 3.13 (FastAPI core in `tradex_interfaces`, pytest slots under `trading/tests/interface/`).

**Spec:** `docs/specs/0006-intraday-edge-rebuild/index.md` plus `flows.md` and `rationale.md` in the same directory. Tasks below cite AC and F ids from those files.

## Global Constraints

- The session day always comes from bar dates in IST. A quote stamp on a day with no bar never moves the session day, the baseline choice, or `as_of` (spec AC-1, flow F14).
- Unknown baselines, beta, book spread, and restrictions render as unknown (null on the wire, dash in the browser), never as fabricated 0, never as preset safe flags (AC-8 as amended by Task 6 tri-state, AC-12).
- Stored state holds user decisions and evidence only. Measured market values are computed on read and never written back as truth.
- Browser calls only port 3090. `GATEWAY_URL`, `CORE_API_URL`, and `CORE_SERVICE_TOKEN` stay server side in `vibe-trading/backend/services/config.ts`.
- No new quant definitions in TypeScript without a parity test against the Python source named in the task (VWAP and ATR against `tradex_analytics.indicators`, fees against `tradex_execution.fees`).
- A bracket is a pair: propose refuses a lone stop or target and any pair that does not bracket the entry on the traded side (`is_valid_bracket`, `tradex_strategy/core/brackets.py:105`).
- Every money moving core call carries an `Idempotency-Key` generated at propose time; the same key is reused only by retries of that same confirm.
- Test commands, verified in this repo: TypeScript tests run as `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/<file>.ts` (the existing liquidity suite passes 7 of 7 this way). Lint is `cd vibe-trading && npm run lint`. Python tests run from the repo root as `uv run pytest -c pyproject.toml <paths> -q`, never bare pytest. Never run `python trading/scripts/...` from `trading/` as cwd.
- Work in the main checkout on branch `feat/intraday-edge-rebuild`. Do not use a git worktree for Python tasks: the editable venv `.pth` files point at the main checkout, so worktree Python edits are silently not imported (CLAUDE.md lesson 1).
- Scope is NSE cash intraday only. No BSE fee table exists in `tradex_execution.fees` today.
- Live probes used while building stay read only against `:8100` and `:3090`. POST import probes mutate the running `:3090` server state (today in memory, after Task 7 in core SQLite), so snapshot state with `GET /api/intraday/state` first and restore it with the matching PUT after probing.

## Review Focus

Inputs the spec implies but no happy path test exercises, most likely to bite first. Each line is pinned by a test in the owning task.

- A quote stamped on a Sunday or holiday with bars ending Friday: expect the Friday session day and the Friday move (or unknown), never a Sunday `as_of` with a fabricated flat zero. Pinned in Task 1.
- Import at 09:20 IST, before the opening range completes: expect breakout false with reason "range forming", VWAP from the single formed bar, no gate pass on technicals. Pinned in Task 3.
- First 15m bar stamped 09:30 because the broker dropped the 09:15 bar (Dhan drops the open bar when a request starts exactly at 09:15, CLAUDE.md): expect `complete: false` on the opening range and the flag visible in the candidate payload, never a silently shifted range. Pinned in Task 3 (loader widens the window start one minute early; if the first bar is still late, complete is false).
- Weekend depth payload with zero priced levels (probed 2026-12-06 against `NSE:TCS`: bids all `[0.0, 0.0]`): expect bookObserved false and spread unknown, never spread 0 passing Gate 1. Pinned in Task 4.
- Abnormal drop of −15 percent or worse on a symbol with no corporate action evidence (the production `CorporateActionStore` starts empty, `market_data/.../corporate_actions.py:30`): expect Gate 3 to fail closed with an unverified corporate action reason. Pinned in Task 6.

## File Structure

New files:

- `vibe-trading/backend/services/intradayIndicators.ts` — session VWAP, opening range, Wilder ATR, volume pace, OLS beta. Pure functions over `IntradayBar`.
- `vibe-trading/backend/services/intradayFees.ts` — TypeScript port of the `INTRADAY_SCHEDULE` arithmetic, legs and round trip.
- `vibe-trading/backend/__tests__/intradayIndicators.test.ts`, `intradayFees.test.ts`, `intradayImport.measured.test.ts`, `intradayOrders.test.ts`, `intradayWorkspace.test.ts` — suites named in tasks below.
- `interfaces/src/tradex_interfaces/routes/restrictions.py` — the one new core route.
- `trading/tests/interface/test_intraday_restrictions.py` — core route tests.

Modified files, by task below. Nothing else changes shape: route paths in `intradayRoutes.ts` keep their names, tab components keep their files, shared types in `frontend/lib/intradayEdge.ts` gain fields additively.

---

### Task 1: Session day from bars at both sites

**Files:**
- Modify: `vibe-trading/backend/services/marketData.ts` (heatmap `sessionDayOf` lines 1504 to 1509, quote summary `asOf` line 1162)
- Test: `vibe-trading/backend/__tests__/marketData.heatmap.gateway.test.ts` (extend), `vibe-trading/backend/__tests__/marketData.changepct.gateway.test.ts` (extend)

**Interfaces:**
- Consumes: existing `barSessionDay(t)` (marketData.ts:272), `prevSessionClose(bars, sessionDay)` (marketData.ts:290)
- Produces: helper `sessionDayFromBars(bars: OhlcvBar[], quoteTs?: number): string | null` exported from `marketData.ts`. Rule: the newest bar date wins; a quote stamp day is used only when a bar exists on that exact date; otherwise null from the stamp and the bar date stands. Both the heatmap and `getGatewayQuoteSummary` call it.

- [x] **Step 1: Write the failing tests**

In the heatmap suite, add a case: mocked batch quotes return `ts` on Sunday 2026-12-06 with `ltp` equal to the Friday close, daily bars end Friday 2026-12-04. Assert response `as_of === "2026-12-04"` and Nifty `changePct` equals the Friday move computed from the last two bars (fixture values chosen so the move is +0.20, matching the screener's live Friday number shape). In the changepct suite, add the quote summary twin: gateway quote `ts` Sunday, `prev_close` null, series ending Friday. Assert `as_of` is the Friday bar date, not the Sunday stamp.

- [x] **Step 2: Run tests to verify they fail**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.heatmap.gateway.test.ts backend/__tests__/marketData.changepct.gateway.test.ts`
Expected: FAIL, `as_of` is 2026-12-06 and change is 0.

- [x] **Step 3: Implement `sessionDayFromBars` and use it at both sites**

In `getIndianSectorHeatmap`, replace the `sessionDayOf` body: compute `barDay` from the newest bar, compute `stampDay` from the quote ts, return `stampDay` only when `bars.some(b => b.time === stampDay)`, else `barDay`. In `getGatewayQuoteSummary`, replace the `asOf` assignment from `gw.ts` (line 1162) with the same helper over the loaded `bars`. Baseline selection already flows through `prevSessionClose(bars, asOf)`, so no other change is needed. Keep the existing comments that state the unknown-is-null rule.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.heatmap.gateway.test.ts backend/__tests__/marketData.changepct.gateway.test.ts`
Expected: PASS, including the pre-existing cases in both files.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/marketData.ts vibe-trading/backend/__tests__/marketData.heatmap.gateway.test.ts vibe-trading/backend/__tests__/marketData.changepct.gateway.test.ts
git commit -m "fix(intraday): derive heatmap session day from bars, not quote stamp"
```

### Task 2: Intraday bar loader and core raw history plus workspace clients

**Files:**
- Modify: `vibe-trading/backend/services/marketData.ts` (add loader beside `loadMarketSeries`, do not touch its cache key)
- Modify: `vibe-trading/backend/services/coreClient.ts` (add three exported functions)
- Test: `vibe-trading/backend/__tests__/marketData.intradaybars.test.ts` (new), `vibe-trading/backend/__tests__/coreClient.workspace.test.ts` (new)

**Interfaces:**
- Consumes: `gatewayHistoryById(instrumentId, timeframe, from?, to?, outcome?)` (gateway.ts:503), `gatewaySeriesIds(raw)` (marketData.ts:379), `getCoreApiUrl()` and `coreHeaders()` (coreClient.ts:21)
- Produces:
  - `export interface IntradayBar { time: string; open: number; high: number; low: number; close: number; volume: number }` where `time` is IST naive ISO seconds, for example `"2026-12-04T09:15:00"`.
  - `loadIntradayBars(symbol: string, timeframe: "5m" | "15m", sessionDay: string): Promise<{ bars: IntradayBar[]; source: string }>` in marketData.ts. Requests window start one minute before 09:15 IST (Dhan drops the 09:15 bar when the request starts exactly at 09:15), filters to sessionDay IST 09:15:00 to 15:30:00 inclusive of bar starts, sorts ascending, dedupes by time keeping the last bar.
  - `coreIntradayBars(instrumentId: string, timeframe: string, fromIso: string, toIso: string): Promise<{ bars: IntradayBar[]; source: string } | null>` in coreClient.ts. Calls `/api/charts/history/{exchange}:{symbol}` and maps epoch-second bar times to IST ISO without collapsing by day.
  - `coreWorkspaceGet(layoutId: string): Promise<{ data: Record<string, unknown>; revision: number; updatedAt: string | null } | null>`
  - `coreWorkspacePut(layoutId: string, data: Record<string, unknown>, revision: number | null): Promise<{ ok: true; revision: number } | { ok: false; conflict: true; storedRevision: number }>` forwarding the 409 body shape from chart.py lines 1243 to 1247.

- [x] **Step 1: Write the failing tests**

`marketData.intradaybars.test.ts`: mock `globalThis.fetch` routing by URL. Gateway history for `NSE:TCS` timeframe 15m returns bars including one stamped before 09:15, the 09:15 bar, a duplicate 09:30 bar, and a bar on the next day. Assert `loadIntradayBars("TCS.NS", "15m", "2026-12-04")` returns only the session bars sorted, deduped, with IST ISO times (epoch ms `1796355900000` maps to `"2026-12-04T09:15:00"`). `coreClient.workspace.test.ts`: mock fetch to a core base set through `process.env.CORE_API_URL` before dynamic import; assert GET path `/api/charts/workspace/intraday-edge%3Adesk`, PUT body `{data, revision}`, and the 409 mapping to `{ok:false, conflict:true}`.

- [x] **Step 2: Run tests to verify they fail**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.intradaybars.test.ts backend/__tests__/coreClient.workspace.test.ts`
Expected: FAIL with module exports not found.

- [x] **Step 3: Implement the loader and core clients**

`loadIntradayBars`: resolve ids through `gatewaySeriesIds`, call `gatewayHistoryById(id, timeframe, fromIsoWithOffset, toIsoWithOffset)` using the existing `gatewayDayIso` helper for bounds, convert each `GatewayBar` with `barSessionDay` plus time-of-day in IST (epoch ms to IST wall clock), filter, sort, dedupe. No cache entry under the daily key. `coreIntradayBars`: parse `NSE:SYM` like `coreHistoryById` does, call the chart history route, map `time` epoch seconds through IST offset (reuse the pattern in `epochSecondsToIstDate` but keep full datetime, not only the date). Workspace functions: plain fetch with `coreHeaders()`, abort timeout 3000 ms like existing core calls, 409 parsed from the JSON detail body.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.intradaybars.test.ts backend/__tests__/coreClient.workspace.test.ts backend/__tests__/marketData.series.gateway.test.ts`
Expected: PASS all three files (daily loader behaviour unchanged).

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/marketData.ts vibe-trading/backend/services/coreClient.ts vibe-trading/backend/__tests__/marketData.intradaybars.test.ts vibe-trading/backend/__tests__/coreClient.workspace.test.ts
git commit -m "feat(intraday): timeframe aware intraday bar loader and core workspace clients"
```

### Task 3: Intraday indicator module with Python parity

**Files:**
- Create: `vibe-trading/backend/services/intradayIndicators.ts`
- Test: `vibe-trading/backend/__tests__/intradayIndicators.test.ts`

**Interfaces:**
- Consumes: `IntradayBar` from Task 2 (marketData.ts)
- Produces, all exported from `intradayIndicators.ts`:
  - `sessionVwap(bars: IntradayBar[]): Array<number | null>` — aligned with input, typical price (high plus low plus close over 3) times volume accumulated, reset when the IST date of `bar.time` changes, null while cumulative volume is zero. Matches `_fn_vwap` with anchor session in `tradex_analytics/indicators.py:824`.
  - `openingRange(bars: IntradayBar[], timeframe: "5m" | "15m"): { high: number | null; low: number | null; complete: boolean }` — 15m: first bar only, needs its time at 09:15:00. 5m: first three bars at 09:15, 09:20, 09:25. `complete` false when the needed bars are missing or the first bar starts after 09:15.
  - `wilderAtr(bars: IntradayBar[], period?: number): number | null` — last Wilder value: seed is the simple average of the first `period` true ranges, then `prev = (prev * (period - 1) + tr) / period`, matching `atr` at indicators.py:474. Null when fewer than `period` bars.
  - `volumePace(args: { todayBars: IntradayBar[]; priorSessions: IntradayBar[][]; avgDailyVolume: number; nowMinutesIST: number }): { ratio: number | null; method: "same-minutes" | "elapsed-fraction"; elapsedMinutes: number }` — elapsed minutes is `nowMinutesIST` minus 555 (09:15), clamped 0 to 375. Same-minutes method sums prior session bars with start time inside today elapsed window; falls back to elapsed fraction of 375 times avgDailyVolume when no prior intraday bars exist. Ratio null when expected volume is 0.
  - `olsBeta(stockCloses: number[], benchCloses: number[]): { beta: number | null; sessions: number }` — aligned equal length arrays of daily closes, returns from consecutive closes, slope formula, null when fewer than 30 return pairs or bench variance is 0.

- [x] **Step 1: Generate parity vectors from Python**

Run from repo root: `uv run python -c "from tradex_domain... "` is not needed; instead run a small script through the analytics package: build the fixture bars below as candle shims is awkward outside tests, so generate vectors inside the test task by running `uv run pytest -c pyproject.toml trading/tests/analytics -q -k vwap` first to confirm the golden exists at `trading/tests/analytics/goldens/vwap.json`, then write a throwaway generation command in the commit message of the test file only if needed. The committed TypeScript test carries its own fixture with hand-checkable numbers:

Fixture bars (15m, `2026-12-04`): 09:15 O100 H110 L90 C100 V1000; 09:30 O100 H120 L95 C115 V2000; 09:45 O115 H115 L100 C105 V1000. Expected: typical prices 100, 110, 106.666667. Session VWAP series: 100, 106.666667, 106.666667. Opening range: high 110, low 90, complete true. Wilder ATR(14) on a 20 bar ramp fixture in the test: true ranges 1,2,3,...,20 gives seed average of 1..14 = 7.5 at bar 14, then iterate; assert the final value computed by the Wilder recurrence in the test comment.

- [x] **Step 2: Write the failing test file**

`intradayIndicators.test.ts` with the fixture above, plus: empty bars return nulls and empty array; all-zero volume VWAP all null; opening range incomplete when first bar is 09:30 (Review Focus case); pace same-minutes with one prior session of known volumes; pace elapsed-fraction fallback; beta on perfectly correlated closes [100,110,121] against [100,105,110.25] returns 2 within 1e-9 (returns 0.10 and 0.10 against 0.05 and 0.05); beta null on constant bench closes.

- [x] **Step 3: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayIndicators.test.ts`
Expected: FAIL module not found.

- [x] **Step 4: Implement the five functions**

Pure functions, no fetch, no Date.now (pace takes `nowMinutesIST` as an argument so tests are deterministic). Round outputs only at presentation boundaries in later tasks; keep full precision here except VWAP values rounded to 4 decimals to match gateway bar conventions.

- [x] **Step 5: Run test to verify it passes, plus lint**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayIndicators.test.ts && npm run lint`
Expected: PASS and tsc clean.

- [x] **Step 6: Commit**

```bash
git add vibe-trading/backend/services/intradayIndicators.ts vibe-trading/backend/__tests__/intradayIndicators.test.ts
git commit -m "feat(intraday): session VWAP, opening range, Wilder ATR, pace, and OLS beta with parity fixtures"
```

### Task 4: Measured candidate import and gate inputs

**Files:**
- Modify: `vibe-trading/backend/services/marketData.ts` (`buildIndianCandidateFromMarket` lines 1799 to 1912, add `gatewayResolve` consumption and news filtering helpers)
- Modify: `vibe-trading/backend/services/gateway.ts` (add `gatewayResolve` near `gatewayInstrumentsSearch` line 753)
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (`createIndianCandidateInWorkspace` lines 1220 to 1351, `evaluateCandidateFilters` lines 311 to 431 for Gate 4 and 5 inputs)
- Test: `vibe-trading/backend/__tests__/intradayImport.measured.test.ts` (new)

**Interfaces:**
- Consumes: `loadIntradayBars` (Task 2), `sessionVwap`, `openingRange`, `wilderAtr`, `volumePace`, `olsBeta` (Task 3), `gatewayNews(symbols, pageSize, outcome?)` (gateway.ts:588), `gatewayDepth` (gateway.ts:734)
- Produces:
  - `gatewayResolve(symbol: string): Promise<{ instrumentId: string; tickSize: number; lotSize: number; lotSizeByBroker: Record<string, number> } | null>` calling `GET /v1/instruments/resolve?q=<encoded NSE:SYM>`. Probed shape on 2026-12-06 for TCS: `tick_size` 0.1, `lot_size` 1, `lot_size_by_broker` per broker.
  - Extended candidate blocks on `StockCandidate.filters` (additive, frontend copies gain the same optional fields later): `volatility.atr15m14: number | null`, `technicalSetup.vwapLast: number | null`, `technicalSetup.orHigh: number | null`, `technicalSetup.orLow: number | null`, `technicalSetup.orComplete: boolean`, `technicalSetup.volumePaceRatio: number | null`, `catalyst.evidence: { headline: string; publisher: string; publishedAt: string; url: string } | null`, `liquidity.volumePaceRatio: number | null`. `beta` becomes `number | null` with the frontend type updated in the same commit (`frontend/lib/intradayEdge.ts`).
  - `buildIndianCandidateFromMarket` additionally returns `measured: { vwapLast, orHigh, orLow, orComplete, atr15m14, beta, betaSessions, volumePace, paceMethod, tickSize, lotSize, dayChangePct, niftyChangePct }` and `newsEvidence` (first matching item or null). Freshness rule: item `published_time` (epoch ms) after prior session close 15:30 IST of the last trading day before today, and heading or summary contains the symbol, the company name token, or the sector index name; store the matched item.

- [x] **Step 1: Write the failing test**

Mock fetch router keyed by URL substring: `/v1/quote/` returns ltp and prev_close for TCS; `/v1/history/` returns daily bars when timeframe is 1d and 15m bars when timeframe is 15m (fixture from Task 3 extended to a full morning); `/v1/depth/` returns zero priced weekend levels in one case and a real book in another; `/v1/news` returns one item published after prior close mentioning TCS and one stale item; `/v1/instruments/resolve` returns the probed TCS shape. Assert: imported candidate (via `createIndianCandidateInWorkspace` against a fresh server state) has `vwapStatus` derived from price against measured `vwapLast`, `orbBreakoutWithVolume` true only when price crosses the range with pace at or above 1.0, `isFreshNews` true with evidence stored, beta from `olsBeta` not 1.2, tickSize 0.1. Second case: zero book payload yields `bookObserved === false` and spread unknown handling (Review Focus).

- [x] **Step 2: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayImport.measured.test.ts`
Expected: FAIL, technicalSetup still derived from daily percent.

- [x] **Step 3: Rewrite the measured assembly**

In `buildIndianCandidateFromMarket`: after daily bars load, call `loadIntradayBars(symbol, "15m", sessionDay)` and, when that returns fewer than 2 bars, retry with `"5m"`. Compute the Task 3 functions. Prior session bars for pace come from the same 15m call widened to yesterday (second `loadIntradayBars` call for the prior bar date when available). News: call `gatewayNews([yahooSym], 10)`, apply the freshness and mention filter, return the first match. Keep every existing budget (`DEPTH_BUDGET_MS`, `QUOTE_BUDGET_MS`) and the same-session price pair rule. Zero priced depth levels count as unobserved: treat a top level with price 0 or quantity 0 as no book on that side. In `createIndianCandidateInWorkspace`: delete the daily percent derivations for VWAP status, ORB flag, and freshness; populate blocks from `measured` and `newsEvidence`; restriction fields stay preset only until Task 6 lands, and the code comment must say Task 6 owns them (the preset is removed there, not here). In `evaluateCandidateFilters`: Gate 5 reads the measured fields (vwapStatus from block, breakout flag plus pace plus orComplete), Gate 4 reads evidence presence; manual candidates without measured blocks fail Gates 4 and 5 with unverified reasons.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayImport.measured.test.ts backend/__tests__/intradayEdge.liquidity.book.test.ts && npm run lint`
Expected: PASS (update the liquidity suite fixture only where the extended optional fields require it).

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/marketData.ts vibe-trading/backend/services/gateway.ts vibe-trading/backend/services/intradayEdge.ts vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/backend/__tests__/intradayImport.measured.test.ts vibe-trading/backend/__tests__/intradayEdge.liquidity.book.test.ts
git commit -m "feat(intraday): measured VWAP, range, pace, beta, and news evidence on candidate import"
```

### Task 5: Nifty 500 screener with paced volume

**Files:**
- Modify: `vibe-trading/backend/services/coreClient.ts` (add `coreUniverseSymbols`)
- Modify: `vibe-trading/backend/services/marketData.ts` (`getIndianIntradayScreener` lines 1667 to 1777)
- Test: `vibe-trading/backend/__tests__/marketData.screener.test.ts` (new)

**Interfaces:**
- Consumes: `gatewayQuotesBatch(ids, opts?)` (gateway.ts:437, caps at 500 ids), `gatewayHistoryBatch` (gateway.ts:526), `loadIntradayBars` (Task 2), `volumePace` (Task 3)
- Produces: `coreUniverseSymbols(universe: string): Promise<string[] | null>` calling core `GET /api/charts/symbols?source=universe&universe=<name>` and mapping `symbols[].symbol`. Screener response shape unchanged on the wire (`IndianScreenerResponse`), with `volumeRatio` now meaning pace ratio and a new per item `paceMethod` field.

- [x] **Step 1: Write the failing test**

Mock fetch: core symbols returns 500 generated symbols (assert the screener requests batch quotes once with the full id list, capped by the client at 500), quote batch returns day moves for a subset, 15m batch history returns morning bars for the top movers. Assert: response items are sorted by absolute day change, the top mover carries pace ratio from `volumePace` with method named, symbols outside the old eighteen appear, and a symbol with no quote is absent rather than zero priced.

- [x] **Step 2: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.screener.test.ts`
Expected: FAIL, screener still reads the eighteen symbol constant.

- [x] **Step 3: Rewrite `getIndianIntradayScreener`**

Universe resolution order: `coreUniverseSymbols("nifty500")`, else read `Dependencies/nifty500_list.csv` resolved as `new URL("../../../Dependencies/nifty500_list.csv", import.meta.url)` from the services directory, with degraded source label on the response. Batch quotes for all universe ids through `gatewayQuotesBatch`. Daily bars are loaded only for enrichment of the top 50 movers by absolute day change (52 week extreme, daily ATR) plus batch 15m history for the same 50 for pace. Beta per item: compute `olsBeta` only for enriched rows when both series loaded, else null (never the old per symbol constants; delete the beta field from the universe constant and the constant itself when no other caller remains — check with grep in this step). Benchmarks keep the Task 1 session day rule.

- [x] **Step 4: Run tests to verify they pass**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/marketData.screener.test.ts backend/__tests__/marketData.series.gateway.test.ts && npm run lint`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/marketData.ts vibe-trading/backend/services/coreClient.ts vibe-trading/backend/__tests__/marketData.screener.test.ts
git commit -m "feat(intraday): Nifty 500 screener with batch quotes and paced volume"
```

### Task 6: Core restrictions endpoint and tri-state Gate 3

**Files:**
- Create: `interfaces/src/tradex_interfaces/routes/restrictions.py`
- Modify: `interfaces/src/tradex_interfaces/fastapi_app.py` (mount near the chart router include at line 330)
- Modify: `vibe-trading/backend/services/coreClient.ts` (add `coreRestrictions`)
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (Gate 3 tri-state), `vibe-trading/backend/services/marketData.ts` (import fills restriction block from core client)
- Test: `trading/tests/interface/test_intraday_restrictions.py` (new), `vibe-trading/backend/__tests__/intradayRestrictions.test.ts` (new)

**Interfaces:**
- Consumes: instrument directory on `app.state.directory` (search and resolve used by `routes/instruments.py` in the gateway is a different app; in core, read whatever `session.broker` directory the app already exposes — discovery step below decides the exact attribute), `CorporateActionStore.get_typed(instrument, action_type)` returning records with `ex_date` (corporate_actions.py:77)
- Produces:
  - `GET /api/intraday/restrictions/{exchange}:{symbol}` returning `{symbol, exchange, series: string | null, isT2T: "yes" | "no" | "unknown", freeFloatPct: number | null, circuitBandPct: number | null, exDates: string[], tickSize: number | null, lotSize: number | null, source: string}`. Auth dependency `require_auth` matching the compute POST pattern (chart.py:533). Unknown instrument returns 404.
  - `coreRestrictions(exchange: string, symbol: string): Promise<Restrictions | null>` in coreClient.ts.
  - TypeScript restriction fields become tri-state: `isCircuitProne: boolean | null`, `isT2T: boolean | null`, `isLowFreeFloat: boolean | null` where null means unknown. Gate 3 rule (amends spec AC-8, also amend the spec text in Step 5): circuit unknown or T2T unknown fails closed; free float unknown warns only; corporate action unverified fails only when day change is at or below −15 percent and no ex date within 3 sessions supports the drop.

- [x] **Step 1: Discovery, recorded in the commit body**

Run: `uv run python -c "import tradex_gateway.directory"` is the wrong app; instead inspect core directory fields with `grep -n "def search\|def resolve\|class InstrumentDirectory" interfaces/src/tradex_interfaces -r` and print the meta keys for `NSE:TCS` through the gateway resolve probe already done (tick 0.1, lot 1, no series field). Record which of series, segment, circuit band the core directory instruments carry. If a field does not exist, the endpoint returns null for it. This decides `isT2T` mapping: series based trade to trade series values map to `"yes"`, equity series EQ and BE map to `"no"`, anything else `"unknown"`.

- [x] **Step 2: Write the failing tests**

Python: build the app via the existing test patterns in `trading/tests/interface/test_chart_history.py` (read its fixture style first), stub `app.state.directory` with a fake whose search returns one instrument with known series and tick, seed a `CorporateActionStore` with one typed SPLIT at a fixed ex date, attach that store where the route reads it. Assert the JSON shape above, the 404 case, and 401 when an api key is configured and no credential is sent (follow `test_t13_compute_auth.py` pattern). TypeScript: mocked core fetch returns tri-state payloads; assert Gate 3 fails on circuit unknown, passes with warning on free float unknown, and fails on −18 percent day change with no ex date (Review Focus case).

- [x] **Step 3: Run tests to verify they fail**

Run: `uv run pytest -c pyproject.toml trading/tests/interface/test_intraday_restrictions.py -q` and `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayRestrictions.test.ts`
Expected: FAIL route not found, Gate 3 still boolean presets.

- [x] **Step 4: Implement the endpoint and wiring**

Route reads directory instrument for series and segment fields found in Step 1, tick and lot from the directory tick accessor when present (gateway directory has `tick_size(instrument_id)`; core equivalent per Step 1 findings, else null and the BFF keeps the gateway resolve value from Task 4). `freeFloatPct` and `circuitBandPct` return null unless the directory record carries them (name the source string accordingly). `exDates` from the injected store `get_typed` filtered to SPLIT, BONUS, DIVIDEND within ±3 sessions of today IST. Mount in `fastapi_app.py` next to the chart router with the same rate limit dependency the orders router uses (line 394 pattern). The store injection point: module level `corporate_action_store = CorporateActionStore()` instance in the route module with a setter for tests, documented as empty in production until backfill seeding lands (follow up in spec).

- [x] **Step 5: Amend spec AC-8 text, run all tests, commit**

Edit `docs/specs/0006-intraday-edge-rebuild/index.md` AC-8 to the tri-state rule in Interfaces above. Run: `uv run pytest -c pyproject.toml trading/tests/interface/test_intraday_restrictions.py -q`, `uv run ruff check interfaces/src/tradex_interfaces/routes/restrictions.py interfaces/src/tradex_interfaces/fastapi_app.py trading/tests/interface/test_intraday_restrictions.py`, `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayRestrictions.test.ts backend/__tests__/intradayImport.measured.test.ts`.
Commit message: `feat(intraday): core restrictions endpoint with tri-state gate flags`.

### Task 7: Durable workspace through the core blob store

**Files:**
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (replace module variable state at line 1177 with a store backed by Task 2 workspace clients)
- Modify: `vibe-trading/backend/routes/intradayRoutes.ts` (`GET` and `PUT /api/intraday/state` carry revision, cap and gate checks in the save path)
- Modify: `vibe-trading/frontend/lib/intradayEdge.ts` (`saveIntradayWorkspace` sends revision, returns conflict shape), `vibe-trading/frontend/pages/IntradayEdge.tsx` (conflict banner, no demo reset on core outage)
- Test: `vibe-trading/backend/__tests__/intradayWorkspace.test.ts` (new)

**Interfaces:**
- Consumes: `coreWorkspaceGet`, `coreWorkspacePut` (Task 2), layout id `intraday-edge:<workspaceId>` where workspaceId is `process.env.INTRADAY_WORKSPACE_ID ?? "desk"`
- Produces: server functions `loadWorkspace(): Promise<{ state: IntradayEdgeState; revision: number; degraded: boolean }>` and `saveWorkspace(state: IntradayEdgeState, revision: number): Promise<{ ok: true; revision: number } | { ok: false; conflict: true; storedRevision: number }>` in intradayEdge.ts. Every existing synchronous caller of `getServerIntradayWorkspace` and `setServerIntradayState` becomes awaited; list them with grep in Step 3 before editing. Promotion inside save: status writes to `FINAL_WATCHLIST` are validated against computed gates and the watchlist cap of 5 in `saveWorkspace` before the core put; violations return 422 with reasons through the route.

- [x] **Step 1: Write the failing test**

Mock core fetch implementing the blob store semantics in memory (PUT with matching revision increments, stale revision returns the chart.py 409 body). Assert: save then simulated restart (fresh module import via cache busting query parameter is not available under tsx for relative imports, so instead assert `loadWorkspace` re-reads through the mock after `saveWorkspace` mutates the in-memory fallback — the test proves the read path goes to core by changing the mock store externally and observing the new data). Assert stale revision save returns conflict. Assert promotion over cap 5 is refused by `saveWorkspace` validation. Assert core fetch failure returns degraded load with the last saved in memory state, not demo state.

- [x] **Step 2: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayWorkspace.test.ts`
Expected: FAIL functions not found.

- [x] **Step 3: Implement store-backed state**

Grep callers first: `grep -n "getServerIntradayWorkspace\|setServerIntradayState\|serverIntradayState" vibe-trading/backend -r`. Replace the variable with `let memoryFallback: { state; revision } | null` used only when core calls fail. `loadWorkspace` tries core GET, on null blob seeds demo one through one PUT and returns it, on fetch failure returns the fallback or demo with `degraded: true`. Routes become async handlers. `PUT` requires `body.revision` (400 when missing and a revision is known), forwards conflict as 409 with stored revision. Frontend: `saveIntradayWorkspace(state, revision)` signature change, `IntradayEdge.tsx` keeps `revision` in a ref, conflict sets a banner state with Reload action that re-fetches and replaces local state while keeping the localStorage draft copy. Boot verification step (manual, recorded in commit body): with core running, `curl -X PUT localhost:8000/api/charts/workspace/intraday-edge:desk-probe -d '{"data":{"probe":1},"revision":null}'` then GET returns revision 1; confirm `runtime/workspace.sqlite` exists or `TRADEX_WORKSPACE_DB` points at a file (fastapi_app.py:320 defaults to a file under the runtime dir, so this should pass without action).

- [x] **Step 4: Run tests to verify they pass**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayWorkspace.test.ts backend/__tests__/intradayImport.measured.test.ts backend/__tests__/intradayEdge.liquidity.book.test.ts && npm run lint`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/intradayEdge.ts vibe-trading/backend/routes/intradayRoutes.ts vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/frontend/pages/IntradayEdge.tsx vibe-trading/backend/__tests__/intradayWorkspace.test.ts
git commit -m "feat(intraday): workspace persisted in core blob store with revision conflicts"
```

### Task 8: Costed sizer with tick rounding and parity vectors

**Files:**
- Create: `vibe-trading/backend/services/intradayFees.ts`
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (`calculatePositionPlan` replacement, call sites in hydrate and routes), `vibe-trading/frontend/lib/intradayEdge.ts` (PositionPlan fields), `vibe-trading/frontend/components/intraday/WatchlistSizerTab.tsx` (side, target, trailing, breakeven, fee display)
- Test: `vibe-trading/backend/__tests__/intradayFees.test.ts` (new)

**Interfaces:**
- Consumes: `INTRADAY_SCHEDULE` arithmetic at `execution/src/tradex_execution/fees.py:149` (`breakdown`) and constants at fees.py:75 to 82; tick size from `gatewayResolve` (Task 4) via a per symbol cache in intradayEdge.ts
- Produces:
  - `priceIntradayLeg(side: "BUY" | "SELL", price: number, quantity: number): { brokerage: number; exchange: number; sebi: number; stampDuty: number; stt: number; gst: number; total: number }` — Decimal semantics mirrored with integer paise arithmetic: each component rounded half up to 2 decimals, brokerage `min(turnover * 0.0003, 20)`, exchange `turnover * 0.0000345`, sebi `turnover * 0.000002`, stamp `turnover * 0.00003`, stt sell only `turnover * 0.00025`, gst 18 percent on brokerage plus exchange plus sebi.
  - `calculatePositionPlanV2(input: { totalCapital: number; maxRiskPct: number; side: "LONG" | "SHORT"; plannedEntry: number; plannedStopLoss: number; targetPrice: number | null; trailingJump: number | null; tickSize: number }): PositionPlanV2` where the output carries the existing fields plus `side`, `targetPrice`, `trailingJump`, `feesAtStop: number`, `feesAtTarget: number | null`, `breakevenPrice: number | null`, `quantity` net of fees. Quantity loop: start from floor(risk over riskPerShare), then while `qty * riskPerShare + roundTripFeesAtStop(qty) > riskAmount` and qty > 0, decrement by `max(1, floor(qty * 0.05))` then single steps for the tail.
  - Frontend `PositionPlan` gains `side`, `targetPrice`, `trailingJump`, `feesAtStop`, `breakevenPrice`; old saved plans without side default to LONG on load in hydrate.

- [x] **Step 1: Generate parity vectors from Python**

Run from repo root (adjust import path by reading `trading/tests/parity/test_golden_all_costs_parity.py` header for the canonical import style before running):

```bash
uv run python - <<'PY'
from decimal import Decimal
from tradex_execution.fees import INTRADAY_SCHEDULE
from tradex_domain.enums import OrderSide
for side, price, qty in [("BUY", 500, 100), ("SELL", 490, 100), ("BUY", 2500, 40), ("SELL", 2540, 37)]:
    b = INTRADAY_SCHEDULE.breakdown(side=OrderSide.BUY if side == "BUY" else OrderSide.SELL, price=Decimal(str(price)), quantity=Decimal(qty))
    print(side, price, qty, b.broker_fee, b.exchange_fee, b.sebi_fee, b.stamp_duty, b.stt, b.gst, b.total)
PY
```

Paste the four output rows into the TypeScript test as expected constants. If the import path differs, fix the command from the parity test file and record the working command in the test file header comment.

- [x] **Step 2: Write the failing test, run it**

`intradayFees.test.ts` asserts the four vectors to 2 decimals, plus sizer cases: entry 500 stop 490 capital 100000 risk 1 percent tick 0.05 gives quantity reduced by fees versus the fee-free floor (100000 * 0.01 / 10 = 100 fee-free; fees at stop for 100 shares are positive, so quantity must be below 100 and risk plus fees at stop at or below 1000). Breakeven for LONG is above entry, SHORT below entry. Lone target null yields `feesAtTarget: null` and quantity still computed from stop risk.

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayFees.test.ts` — Expected: FAIL module not found.

- [x] **Step 3: Implement fees module and sizer v2**

Integer paise: convert rates to exact fractions (brokerage 3 basis points of turnover as `turnover * 3 / 10000`) and round half up per component with a `q2` helper mirroring `tradex_domain.utils.q2`. Replace `calculatePositionPlan` body with v2 logic keeping the exported name plus new parameters object; update all call sites found by grep (`hydrateIntradayWorkspace`, `/api/intraday/evaluate` route, candidate creation). Demo scenario seeds gain side LONG and a target so demo plans render fees. WatchlistSizerTab: add side select, target input, trailing input, fee and breakeven readouts; label deployed capital as is today.

- [x] **Step 4: Run tests and lint**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayFees.test.ts backend/__tests__/intradayEdge.liquidity.book.test.ts && npm run lint`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/intradayFees.ts vibe-trading/backend/services/intradayEdge.ts vibe-trading/backend/routes/intradayRoutes.ts vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/frontend/components/intraday/WatchlistSizerTab.tsx vibe-trading/backend/__tests__/intradayFees.test.ts
git commit -m "feat(intraday): costed sizer with NSE intraday fees, tick rounding, and breakeven"
```

### Task 9: Propose and confirm bracket execution

**Files:**
- Modify: `vibe-trading/backend/services/coreClient.ts` (add `coreSubmitBracket`, `coreCancelOrder`)
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (proposal store, pair rule, ACTIVE_TRADE on receipt)
- Modify: `vibe-trading/backend/routes/intradayRoutes.ts` (propose and confirm routes)
- Modify: `vibe-trading/frontend/components/intraday/WatchlistSizerTab.tsx` (confirm panel replacing the status toggle button)
- Test: `vibe-trading/backend/__tests__/intradayOrders.test.ts` (new)

**Interfaces:**
- Consumes: core `POST /orders/bracket` with DTO fields from `interfaces/src/tradex_interfaces/contracts.py:89` (`side`, `order_type`, `quantity`, `price`, `stop_loss_price`, `target_price`, `trailing_jump`, `product`, `symbol`, `exchange`), the order proposal token pattern in `toolRegistry.ts` (around line 935), `PositionPlanV2` (Task 8)
- Produces:
  - `coreSubmitBracket(dto: BracketDto, idempotencyKey: string): Promise<{ ok: true; orderId: string; status: string } | { ok: false; status: number; detail: string }>` posting to `${CORE_API_URL}/orders/bracket` with `Idempotency-Key` header and service token headers. `BracketDto` is `{ symbol: string; exchange: string; side: "BUY" | "SELL"; order_type: "MARKET"; quantity: number; price: number | null; stop_loss_price: number; target_price: number; trailing_jump: number | null; product: "MIS" }`.
  - `proposeOrder(candidateId: string): Promise<{ token: string; expiresAt: string; summary: {...} } | { error: string; code: number }>` and `confirmOrder(token: string)` in intradayEdge.ts. Proposal map in module memory: token to `{ candidateId, idempotencyKey, dto, expiresAt }`, TTL 5 minutes, single use delete on confirm attempt regardless of outcome.
  - Routes `POST /api/intraday/orders/propose` body `{candidateId}` and `POST /api/intraday/orders/confirm` body `{token}` per the spec API table error codes.

- [x] **Step 1: Write the failing tests**

Mock core fetch for `/orders/bracket`: success case returns `{order_id: "ord_1", status: "OPEN"}` (match the core `OrderResponse` shape used by `_map_receipt` in orders.py; read it before writing the mock). Cases: propose refuses when stop or target missing (422 in route terms, error code from propose), refuses when pair does not bracket entry for LONG, refuses while `revengeCooldownActive` true, confirm success marks candidate ACTIVE_TRADE with order id stored, second confirm with same token returns conflict, core 422 refusal leaves status FINAL_WATCHLIST and surfaces detail text.

- [x] **Step 2: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayOrders.test.ts`
Expected: FAIL routes not found.

- [x] **Step 3: Implement clients, proposal store, routes, and button flow**

Refresh the candidate server side before propose checks (call the Task 4 measured assembly for that symbol; reuse is mandatory, no second assembly path). Side mapping: LONG becomes BUY with stop below entry below target, SHORT becomes SELL with target below entry below stop. Quantity from `calculatePositionPlanV2` output; quantity 0 refuses propose. Confirm: consume token, call `coreSubmitBracket` with the stored idempotency key, on success save workspace with status ACTIVE_TRADE and `orderId` on the candidate through Task 7 `saveWorkspace` with the current revision, on refusal return the core detail. Release button: page status only plus the broker order still open note. Cancel button on active trade: `coreCancelOrder(orderId, freshKey)` to core cancel route (orders.py `cancel_order`, confirm its method and path from the router registration at line 422 while implementing), clear active marker only on core success. WatchlistSizerTab: replace `Mark Strategy Triggered` toggle with Propose button opening an inline confirm panel showing side, quantity, entry, stop, target, fees at stop, token expiry countdown text, Confirm and Cancel actions.

- [x] **Step 4: Run tests and lint**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayOrders.test.ts backend/__tests__/intradayFees.test.ts && npm run lint`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/services/coreClient.ts vibe-trading/backend/services/intradayEdge.ts vibe-trading/backend/routes/intradayRoutes.ts vibe-trading/frontend/components/intraday/WatchlistSizerTab.tsx vibe-trading/backend/__tests__/intradayOrders.test.ts
git commit -m "feat(intraday): proposal-gated bracket execution through core with idempotency"
```

### Task 10: Refresh loop, journal expectancy and curve

**Files:**
- Modify: `vibe-trading/backend/routes/intradayRoutes.ts` (add `POST /api/intraday/candidates/refresh`)
- Modify: `vibe-trading/backend/services/intradayEdge.ts` (`computeJournalAnalytics` extension, refresh orchestration reusing Task 4 assembly)
- Modify: `vibe-trading/frontend/pages/IntradayEdge.tsx` (30 second interval during session), `vibe-trading/frontend/components/intraday/ProcessJournalTab.tsx` (expectancy tiles, cumulative curve), `vibe-trading/frontend/lib/intradayEdge.ts` (client helper)
- Test: `vibe-trading/backend/__tests__/intradayJournalAnalytics.test.ts` (new)

**Interfaces:**
- Consumes: measured assembly from Task 4, proposal block from Task 9 (cooldown check already wired there; this task adds the journal side of the same flag, no new route state)
- Produces: `JournalAnalytics` gains `avgWin: number`, `avgLoss: number`, `payoffRatio: number | null`, `expectancyPerTrade: number`, `equityCurve: Array<{ date: string; cumulativePnl: number }>`. Refresh route body `{candidateIds?: string[]}` returns the workspace payload plus `errors: Record<string, string>` per candidate that failed to refresh.

- [x] **Step 1: Write the failing test**

Entries fixture: wins 3000, 1000; losses −1000, −3000; one Breakeven excluded from trades; one No-Trade excluded from curve. Assert avgWin 2000, avgLoss −2000, payoff 1.0, expectancy 0, curve points ordered by date with cumulative sums, win rate unchanged at 50 percent of trades. Refresh route test with mocked gateway: one candidate refreshes, one symbol fetch fails, response carries the good candidate recomputed and an errors entry for the failed one, stored state unchanged.

- [x] **Step 2: Run test to verify it fails**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayJournalAnalytics.test.ts`
Expected: FAIL fields missing.

- [x] **Step 3: Implement analytics, refresh route, interval, and chart**

Analytics: compute over trades only (`result !== "No-Trade"`), Breakeven counts as a trade with pnl 0 for win rate (existing behaviour) and contributes a flat curve point. Curve ordered by entry date string, stable for equal dates by insertion order. Refresh route: for each candidate id (default all), call the Task 4 assembly for its symbol inside try/catch per candidate, rebuild computed payload through `hydrateIntradayWorkspace` equivalents without writing measured blocks to stored state. Frontend interval: `useEffect` in IntradayEdge.tsx sets a 30 second timer only while `document.visibilityState === "visible"` and workspace is loaded; timer calls refresh and merges returned workspace, preserving in-progress form focus by skipping merge while the journal form or gate inputs are focused (track via existing latestReqRef pattern). ProcessJournalTab: add expectancy and payoff tiles, add a recharts `LineChart` for the curve under the existing bar chart.

- [x] **Step 4: Run tests and lint**

Run: `cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/intradayJournalAnalytics.test.ts backend/__tests__/intradayEdge.liquidity.book.test.ts && npm run lint`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add vibe-trading/backend/routes/intradayRoutes.ts vibe-trading/backend/services/intradayEdge.ts vibe-trading/frontend/pages/IntradayEdge.tsx vibe-trading/frontend/components/intraday/ProcessJournalTab.tsx vibe-trading/frontend/lib/intradayEdge.ts vibe-trading/backend/__tests__/intradayJournalAnalytics.test.ts
git commit -m "feat(intraday): candidate refresh loop and journal expectancy with equity curve"
```

### Task 11: Handbook sync and full verification

**Files:**
- Modify: `CLAUDE.md` (Intraday Edge paragraphs only, where they describe market data and state behaviour)
- Modify: `docs/specs/0004-vibe-trading-unification.md` (add follow up link to spec 0006, one line)
- Modify: `docs/specs/0006-intraday-edge-rebuild/index.md` (status line only when the user ratifies completion)

**Interfaces:**
- Consumes: all prior tasks
- Produces: no code. A verified branch ready for review.

- [x] **Step 1: Update the handbook pointers**

In `CLAUDE.md`, correct any line that describes intraday state storage, screener universe, or gate data sources to the new reality with exact file paths, and grep the file for the old claims (`serverIntradayState`, eighteen symbol universe, daily ATR gate wording) to confirm none remain. One line in spec 0004 follow up area: `Intraday Edge rebuild tracked in docs/specs/0006-intraday-edge-rebuild/`.

- [x] **Step 2: Run the full verification battery**

```bash
cd vibe-trading && ./node_modules/.bin/tsx --test backend/__tests__/*.test.ts
cd vibe-trading && npm run lint
uv run pytest -c pyproject.toml trading/tests/interface/test_intraday_restrictions.py trading/tests/interface/test_workspace_persistence.py trading/tests/interface/test_bracket_order.py -q
uv run ruff check interfaces/src/tradex_interfaces/routes/restrictions.py interfaces/src/tradex_interfaces/fastapi_app.py trading/tests/interface/test_intraday_restrictions.py
```

Expected: all green. Any pre-existing failure must be reproduced on the base branch (`git stash` is not needed; use `git worktree` only for the JS side comparison, and for Python compare against `git stash` in the main checkout per the Global Constraints note) and recorded as pre-existing with evidence before proceeding.

- [x] **Step 3: Live smoke against the running stack**

With gateway on 8100, core on 8000, and the rebuilt Node layer on 3090: snapshot state, then `curl localhost:3090/api/intraday/heatmap` (session day equals last trading day, changes match the screener Friday shape), `curl localhost:3090/api/market/indian-screener` (rows beyond the old eighteen, pace present), POST one import for TCS and confirm measured blocks and evidence fields, then restore the snapshot state. Record outputs in the PR description.

- [x] **Step 4: Commit**

```bash
git add CLAUDE.md docs/specs/0004-vibe-trading-unification.md docs/specs/0006-intraday-edge-rebuild/index.md
git commit -m "docs(intraday): sync handbook with rebuilt data sources and state"
```

## Self-review notes

- Spec coverage: AC-1 Task 1, AC-2 Task 7, AC-3 Tasks 3 and 4, AC-4 Tasks 3 and 4, AC-5 Task 4, AC-6 Tasks 3 and 4, AC-7 Task 5, AC-8 Task 6 (tri-state amendment included), AC-9 Task 8, AC-10 Task 9, AC-11 Tasks 2 and 10, AC-12 Tasks 1, 4, and 5, AC-13 Tasks 9 and 10. Flows F1 to F14 map to the same tasks (F14 is Task 1, F13 is Task 7, F10 is Task 9, F11 is Tasks 9 and 10, F12 needs no change beyond Task 4 keeping the log shape).
- Interface consistency: `IntradayBar` (Task 2) is the only bar shape used by Tasks 3, 4, 5, and 10. `calculatePositionPlanV2` (Task 8) is the only sizer after its commit; Task 4 keeps the old function alive until Task 8 replaces it, and Task 9 consumes v2 outputs only. `coreWorkspaceGet` and `coreWorkspacePut` (Task 2) return the exact shapes Task 7 consumes.
- Review Focus coverage: weekend stamp Task 1, forming range and missing first bar Task 3, zero book Task 4, empty corporate store Task 6.
- Known spec amendment inside the plan: AC-8 tri-state wording lands in Task 6 Step 5 so the spec and code never disagree.
