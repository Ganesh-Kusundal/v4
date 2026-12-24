# Trading Workspace, Release 1 (Chart and Lists) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A read-only `/workspace` page with one live chart, a stock list, a stock header and a top bar, whose layout, watchlist and drawings are saved on the server.

**Architecture:** The backend computes every number: history, indicator values, day change and volume pace. The page draws them with OpenAlgo Charts through one feed adapter over the existing REST client and the one browser stream. Saved state goes through one small class that owns revisions and conflicts, used by the layout, the watchlist and each stock's drawings.

**Tech Stack:** Python 3.13, FastAPI, DuckDB, pandas, pytest; React 19, TypeScript 7, Vite 8, vitest 3, i18next; `openalgo-charts` 2.7.5.

**Spec:** `docs/superpowers/specs/2026-12-24-trading-workspace-design.md` (release 1 in "Order of delivery", plus B6, B9 and the AC-6 change)

## Global Constraints

- Install `openalgo-charts` at exactly `2.7.5`. Leave `openalgo-charts.pin` (v2.3.2, for the indicator goldens) alone.
- Reading only: no order, cancel or kill-switch action anywhere on the page. No dock, right panel or Research mode; they belong to releases 2 to 4.
- Indicator, strategy and money maths stay in the backend packages (CLAUDE.md rule 8). `node frontend/lint-ui.mjs` must pass.
- One FastAPI app under `/api/`, one browser stream at `WS /api/stream`. No `fetch(` or `WebSocket` outside `lib/client.ts` and `lib/stream.ts`.
- Contract changes are additive. After any, run `npm run gen:api` and commit `interfaces/contracts/schema.json` with `vibe-trading/shared/generated/api.ts`.
- Bar times are true UTC epoch seconds, shown in `Asia/Kolkata`.
- History returns at most 5,000 bars a request. A saved blob is at most 1 MiB. The watchlist holds at most 50 stocks; "Unusual volume today" shows at most 10.
- Intervals are 1m, 5m, 15m, 1h and day; 5m by default. First-time indicators are VWAP and RSI.
- NSE cash equity only.
- The library and the workspace load only when the page opens.
- New text goes in all 11 files in `vibe-trading/frontend/i18n/locales/`. Turkish must not repeat the English.
- Every drag has a typed equivalent, and everything works from the keyboard.

## Review Focus

1. **Clicking through stocks quickly:** a slow answer for the previous stock must never draw its bars or drawings under the new name. (Task 9)
2. **A stock that has not traded today** (halted, or before 09:15): the last session's volume must not be called today's; show "—". (Task 10)
3. **The backend is down while someone draws:** say it is not saved, keep the drawing on screen, and save it when the backend returns. (Task 6)
4. **Symbols with special characters** (`M&M`, `BAJAJ-AUTO`): the address, saved drawings and history must all name the same stock. (Tasks 6, 7 and 8)
5. **A saved layout that cannot be read** (older version, damaged): open with the defaults and do not overwrite it until the user says so. (Task 6)

## Decisions this plan adds

- **Trade only.** The Trade/Research switch appears in release 2, when Research has something in it. Until then `mode=research` opens Trade.
- **"Normal" volume** is the average of the previous 20 sessions up to the same minute. The Intraday Edge desk compares with one earlier session, so its number can differ; `pace_method` says which rule was used.
- **The library's own indicators are never offered.** Our picker lists only backend indicators. The chart's own small labels stay in English for now; everything around the chart is translated.
- **An indicator's newest point can trail the price by one bar**, because the backend computes from stored bars.

## Before starting

- [ ] Work in this checkout, not a worktree: the shared `.venv` imports from here (CLAUDE.md, standing lesson 1). Run `git switch -c feat/trading-workspace-r1`.
- [ ] Commit the finished, tested changes already in the tree first, as three commits, so they don't get mixed into this work: result caching (`catalog.py`, `cache.py`, `lake_query.py`, `market_overview.py`, `fastapi_app.py`, their tests); Portfolio totals and mode (`portfolio.py`, contract files, `api.ts`, `Portfolio.tsx`, `Dashboard.tsx`, their tests); the single file open (`parquet_storage.py`, its test).
- [ ] Stage files by name only. The other untracked files are the user's.

## File Structure

| File | Responsibility |
|---|---|
| `market_data/src/tradex_market_data/market_provider.py` | Aggregate stored minutes before building candles (B9) |
| `interfaces/src/tradex_interfaces/routes/lake_query.py` | Volume pace, named stocks, ordering, official day change (B6) |
| `interfaces/src/tradex_interfaces/routes/{surface,market_data}.py`, `contracts.py` | Declared `change_pct`; Nifty 50 list; typed screener row |
| `vibe-trading/frontend/lib/stream.ts` | Counted bar subscriptions that survive a reconnect |
| `vibe-trading/frontend/lib/api.ts` | Five new client calls, fuller indicator type |
| `vibe-trading/frontend/lib/workspace/address.ts` | Address to and from stock and interval |
| `…/lib/workspace/savedDocument.ts` | One saved thing: load, save, conflict, retry |
| `…/lib/workspace/documents.ts` | Shapes, ids and checks for the three saved kinds |
| `…/lib/workspace/drawings.ts` | The library's synchronous drawing store over `SavedDocument` |
| `…/lib/workspace/feed.ts` | The library's `DataFeed` over REST and the stream |
| `…/lib/workspace/indicators.ts` | Backend catalogue to library descriptors |
| `…/hooks/useWorkspaceQuotes.ts` | Live prices, 5 s fallback, open or closed |
| `…/hooks/useStockFacts.ts` | Pace, ATR and 52-week range, for one stock or the unusual list |
| `…/components/workspace/{PriceChart,IndicatorPicker,StockList,StockHeader,WorkspaceTopBar,SavedNotice}.tsx` | One visible part each |
| `…/pages/Workspace.tsx` | Joins them; owns the selected stock |

Paths starting with `…/` are under `vibe-trading/frontend/`. Run npm commands in `vibe-trading/`, pytest from the repository root with `.venv/bin/python -m pytest`.

---

### Task 1: Install the chart library and prove it

**Files:**
- Modify: `vibe-trading/package.json`, `vibe-trading/package-lock.json` (through npm only)
- Create: `…/lib/workspace/__tests__/chartLibrary.test.ts`
- Temporary, deleted in step 6: `vibe-trading/proof-chart.html`, `vibe-trading/frontend/proof-chart.ts`
- Modify: this plan, "Task 1 results"

**Interfaces:**
- Produces: `openalgo-charts` 2.7.5, with `createWidget`, `RAIL_GROUPS`, `stripView` from `openalgo-charts/widget`, `createTier2Indicator` from `openalgo-charts/indicators`, `instrumentDrawingsKey` from `openalgo-charts/draw`, `registerIndicator` from `openalgo-charts`.

- [ ] **Step 1: Write the failing test**

```ts
it("pins the exact library version", () => {
  expect(pkg.dependencies["openalgo-charts"]).toBe("2.7.5");
});
it("still has the names the workspace relies on", () => {
  expect(typeof createWidget).toBe("function");
  expect(typeof createTier2Indicator).toBe("function");
  expect(instrumentDrawingsKey({ symbol: "M&M", exchange: "NSE" })).toBe("NSE:M%26M");
  const tools = RAIL_GROUPS.flatMap((g) => g.items ?? []).map((i) => i.tool);
  expect(tools).toEqual(expect.arrayContaining(["anchored-vwap", "fixed-range-volume-profile"]));
});
```

- [ ] **Step 2: Run it.** `npx vitest run frontend/lib/workspace` → FAIL, module not found.
- [ ] **Step 3: Install.** `npm install --save-exact --ignore-scripts openalgo-charts@2.7.5`. If a permission rule blocks the lock file change, stop and tell the user. Run step 2 again → PASS.
- [ ] **Step 4: Build the proof page.** One widget on `GET /api/market/history` with `getBarsPage`, two indicators from `POST /api/analytics/indicators/compute`, ten drawings, and a button that feeds made-up ticks to `onBar`. Start from `.superpowers/brainstorm/72155-1798097075/content/trial-chart.html`. Open `http://127.0.0.1:3090/proof-chart.html` in the Browser pane, with the pane visible (a hidden page gives false timings).
- [ ] **Step 5: Check and record each result**

| # | Check | Passes when |
|---|---|---|
| 1 | Live price | A tick with the last bar's time changes that bar and the bar count stays; a later time adds exactly one bar |
| 2 | Older bars | Dragging back loads three more pages; times strictly increase; the bars on screen don't jump |
| 3 | Smooth panning | 5,000 bars, 10 s of panning: 95% of frames within 33 ms, none over 100 ms |
| 4 | Dates | The day bar carries the same date as the API's; the first 5m bar reads 09:15 |
| 5 | Same bar times | The stream's `bar` frame and history give the same `time` for the same 5m bar and day bar. Needs an open market: NSE is shut on 25 December, so Monday 28 December 2026 at the earliest |
| 6 | Hidden picker | With `indicators: false`, neither the right-click menu nor any shortcut opens the library's own list. If one does, pass `keyboardRoute` or block the menu row, and record which |
| 7 | Restore | `getState()`, destroy, create again, `restoreState()` gives `applied: true` and makes no second history request |

**If 1, 2 or 3 fails, stop and go back to the user.** Check 5 may wait for the next session, but Task 12 cannot finish without it.

- [ ] **Step 6: Delete the two proof files. Commit** `feat(workspace): add openalgo-charts 2.7.5`.

---

### Task 2: Daily bars in under a second (B9)

The provider turns every stored minute into a `Candle` before resampling. For RELIANCE over a year that is 91,939 objects and about 2.1 of the 2.6 seconds measured.

**Files:**
- Modify: `market_data/src/tradex_market_data/market_provider.py:244-287`
- Create: `market_data/tests/test_market_provider.py`

**Interfaces:**
- Consumes: `bucket_wall_seconds(wall, seconds)` and `bucket_start(ts, seconds)` from `tradex_domain.timeframe`.
- Produces: no signature change to `ParquetMarketProvider.history`.

- [ ] **Step 1: Write the failing tests.** Seed a temporary lake with six sessions across a weekend. One session starts at 09:17; one minute is missing mid-session.

```python
@pytest.mark.parametrize("tf", [Timeframe.M5, Timeframe.H1, Timeframe.D1, Timeframe.W1])
def test_same_candles_as_resampling_minutes(provider, tf):
    fast = provider.history(INST, tf, START, END)
    slow = provider.history(INST, Timeframe.M1, START, END).resample(tf)
    assert fast.candles == slow.candles
    assert (fast.start, fast.end) == (slow.start, slow.end)

def test_builds_one_candle_per_day_not_per_minute(provider, monkeypatch):
    rows = []
    original = provider._to_candles
    monkeypatch.setattr(provider, "_to_candles", lambda i, df: rows.append(len(df)) or original(i, df))
    provider.history(INST, Timeframe.D1, START, END)
    assert rows == [6]

def test_no_stored_bars_keeps_the_requested_window(provider):
    series = provider.history(Equity.of("NSE", "NOSUCH"), Timeframe.D1, START, END)
    assert list(series.candles) == []
```

- [ ] **Step 2: Run** `market_data/tests/test_market_provider.py` → the second test FAILS with the minute count.
- [ ] **Step 3: Implement `_aggregate_rows(df: pd.DataFrame, timeframe: Timeframe) -> pd.DataFrame`** and call it before `_to_candles` when `timeframe` is not M1. First open, highest high, lowest low, last close, summed volume; stamped at the bucket start in naive IST. Take the bucket from the domain functions above, over the distinct timestamps. Do not write a second copy of the grid.
- [ ] **Step 4: Run** `market_data/tests` → PASS, apart from the one test that needs the internet.
- [ ] **Step 5: Time it.** Time `provider.history` for RELIANCE and JUBLINGREA, one year, D1, in a fresh process → each under 1 second. Record both.
- [ ] **Step 6: Commit** `perf(market-data): aggregate stored minutes before building candles`.

---

### Task 3: Volume against normal, and facts for named stocks (B6)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py` (request model line 71, `_run_intraday_screener` line 744, route line 2073)
- Test: `interfaces/tests/test_w1e_followup.py`, `interfaces/tests/test_route_caches.py`

**Interfaces:**
- Produces: request fields `symbols: list[str] | None = None` (1 to 50 names) and `order_by: Literal["rank", "pace"] = "rank"`; row fields `pace_ratio: float | None` and `pace_method: "same-minutes-avg" | None`; `_run_intraday_screener(limit, min_price, min_avg_volume, *, symbols=None, order_by="rank")`.

- [ ] **Step 1: Write the failing tests**, with a minute-level helper beside `_seed_intraday_lake`:

```python
def test_pace_compares_the_same_minutes(...):
    # 20 earlier sessions: 100 a minute to 10:00, 10,000 a minute after. Today: 200 a minute to 10:00.
    assert row["pace_ratio"] == pytest.approx(2.0)
    assert row["pace_method"] == "same-minutes-avg"

def test_pace_uses_each_stocks_own_last_minute(...):
    # AAA is stored to 10:00 and BBB to 09:45, both at their normal rate.
    assert rows["AAA"]["pace_ratio"] == pytest.approx(1.0)
    assert rows["BBB"]["pace_ratio"] == pytest.approx(1.0)

def test_pace_is_none_without_earlier_volume(...):
    assert row["pace_ratio"] is None and row["pace_method"] is None

def test_named_stocks_skip_the_list_filters(...):
    # THIN is under min_avg_volume, NEW has 5 sessions, NOSUCH is not stored.
    result = _run_intraday_screener(10, 5, 50_000, symbols=["THIN", "NEW", "NOSUCH"])
    assert {r["symbol"] for r in result["rows"]} == {"THIN", "NEW"}
    assert by_symbol["NEW"]["atr14"] is None

def test_order_by_pace_puts_the_highest_first_and_unknown_last(...):
    assert [r["symbol"] for r in result["rows"]] == ["FAST", "SLOW", "UNKNOWN"]

def test_cache_keeps_different_requests_apart(...):
    # Two route calls that differ only in symbols, then only in order_by, each compute.
    assert calls == 3
```

- [ ] **Step 2: Run them** → FAIL. The existing CCC, AAA, BBB order test still passes.
- [ ] **Step 3: Implement.** A stock's cut-off is its own last stored minute on its latest day. `pace_ratio` is that day's volume divided by the average volume up to the same minute over its previous 20 sessions, or fewer if fewer are stored. With `symbols`, read only those files (`_recent_parquet_files(symbols=…)`), ignore `limit`, and drop the price, volume and `bar_count >= 16` filters. Add both new fields to the cache key. The default order does not change.
- [ ] **Step 4: Run** `interfaces/tests/test_w1e_followup.py interfaces/tests/test_route_caches.py` → PASS. Time the uncached default call before and after → no more than a quarter slower.
- [ ] **Step 5: Commit** `feat(screener): compare volume with the same time of day`.

---

### Task 4: One day change, the Nifty 50 list, and the contract (B6)

**Files:**
- Modify: `interfaces/src/tradex_interfaces/routes/lake_query.py`, `interfaces/src/tradex_interfaces/routes/surface.py:34` (`MarketQuote`), `interfaces/src/tradex_interfaces/routes/market_data.py:29` (list endpoint beside the search), `interfaces/src/tradex_interfaces/contracts.py:473`
- Regenerate: `interfaces/contracts/schema.json`, `vibe-trading/shared/generated/api.ts`
- Test: `interfaces/tests/test_market_data_routes.py`, `interfaces/tests/test_w1e_followup.py`

**Interfaces:**
- Consumes: `request.app.state.quotes.quotes(instrument_ids, max_age_seconds=900) -> {"quotes": …, "errors": …}`; `load_universe(name)`.
- Produces: `_with_official_change(rows: list[dict[str, Any]], quotes: dict[str, dict[str, Any]], today: date) -> list[dict[str, Any]]`; row field `change_basis: "official" | "last_bar"`; `MarketQuote.change_pct: float | None = None`; `GET /api/market/universe/{name}` → `list[SearchResultItem]`, the shape `/api/market/instruments` returns, 404 for an unknown name; `LakeIntradayScreenerRow` (every field optional except `symbol`, extras allowed) as the type of the response's `rows`, so the page gets generated types.

- [ ] **Step 1: Write the failing tests**

```python
def test_official_close_replaces_the_last_bar():
    # last_close 990, last_open 1005, prev_close 1003.3; the quote says prev_close 1000.
    [row] = _with_official_change([lake_row], quotes, TODAY)
    assert row["prev_close"] == 1000
    assert row["day_change_pct"] == pytest.approx(-1.0)
    assert row["gap_pct"] == pytest.approx(0.5)
    assert row["change_basis"] == "official"
    assert lake_row["prev_close"] == 1003.3      # the cached row is not touched

def test_a_row_from_an_earlier_day_keeps_its_own_change(): ...   # change_basis == "last_bar"
def test_a_missing_or_zero_official_close_keeps_the_row(): ...   # change_basis == "last_bar"
def test_screener_answers_when_the_quote_service_fails(client): ...  # 200, every row "last_bar"
def test_quote_declares_change_pct(client): ...   # equals round((ltp - prev_close) / prev_close * 100, 4)
def test_universe_lists_nifty50(client): ...      # 50 ids starting "NSE:"; /nosuch gives 404
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement.** The route gains `request: Request`. Apply the official close after the cached call and outside the cache, in the same worker thread. If the quote service is absent or raises, log a warning and return the rows as they were.
- [ ] **Step 4: Regenerate** with `npm_config_cache="$TMPDIR/npm-cache" npm run gen:api`. The contract diff must only add.
- [ ] **Step 5: Run** `interfaces/tests` → only the 2 failures that were there before. `npm run lint` → clean.
- [ ] **Step 6: Commit** `fix(market): use the official previous close for every day change`.

---

### Task 5: Bar subscriptions that survive a reconnect

**Files:**
- Modify: `…/lib/stream.ts:224-260`, `…/components/intraday/IntradayChartSidecar.tsx:160`
- Test: `…/lib/__tests__/stream.subscriptions.test.ts`

**Interfaces:**
- Produces:

```ts
export type SeedBar = Pick<StreamBar, "open" | "high" | "low" | "close" | "volume"> & { time: number };
export type BarSeed = { lastClosed?: SeedBar; currentBucket?: SeedBar };
export type BarSubscription = { instrument: string; interval: string; seed?: () => BarSeed | undefined };
subscribeBars(bars: BarSubscription[]): void;
unsubscribeBars(bars: Array<{ instrument: string; interval: string }>): void;
```

- [ ] **Step 1: Write the failing tests** with the file's `FakeWS`:

```ts
it("sends one subscribe_bars when asked before the socket opens")
it("keeps a bar stream until its last holder leaves, then sends unsubscribe_bars")
it("re-sends bar streams with a fresh seed after stream_opened resumed:false")
  // seed() returns a different bar the second time; the second frame carries the second bar
it("does not re-send bar streams after stream_opened resumed:true")
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement** `wantedBars`, counted like `wanted` and keyed `instrument|interval`, and include it in `resubscribe()`. Call `seed()` each time a frame is sent. Make the Intraday chart unsubscribe in its cleanup; otherwise its bars are now re-sent for ever.
- [ ] **Step 4: Run** `npx vitest run frontend/lib frontend/components/intraday` → PASS. **Commit** `fix(stream): keep bar subscriptions across a reconnect`.

---

### Task 6: Saved layout, watchlist and drawings

**Files:**
- Modify: `…/lib/api.ts`
- Create: `…/lib/workspace/savedDocument.ts`, `documents.ts`, `drawings.ts`, `…/components/workspace/SavedNotice.tsx`
- Test: `…/lib/workspace/__tests__/{savedDocument,documents,drawings}.test.ts`, `…/lib/__tests__/api.contract.test.ts`

**Interfaces:**
- Produces, in `api`:

```ts
getSavedWorkspace(layoutId: string, signal?: AbortSignal): Promise<{ data: unknown; revision: number } | null>; // 404 → null
putSavedWorkspace(layoutId: string, body: { data: unknown; revision: number | null; force: boolean }): Promise<{ revision: number }>;
searchInstruments(q: string, signal?: AbortSignal): Promise<InstrumentMatch[]>;   // the generated schema type
getUniverse(name: string, signal?: AbortSignal): Promise<InstrumentMatch[]>;
getStockFacts(body: { symbols?: string[]; order_by?: "rank" | "pace"; limit?: number }, signal?: AbortSignal): Promise<StockFacts[]>;   // StockFacts = the generated LakeIntradayScreenerRow
```

- Produces, in `lib/workspace/`:

```ts
export type SavedStatus = "loading" | "ready" | "conflict" | "unreadable" | "notSaved";
export class SavedDocument<T> {
  constructor(id: string, parse: (raw: unknown) => T | null, fallback: T);
  readonly snapshot: { status: SavedStatus; value: T };
  load(): Promise<T>;
  set(value: T): void;          // saves 1 s after the last change
  flush(): Promise<void>;
  loadTheirs(): Promise<void>;
  keepMine(): Promise<void>;    // also "Replace it" for an unreadable one
  subscribe(listener: () => void): () => void;
}
// documents.ts
export type LayoutDoc = { v: 1; symbol: string; interval: Interval; listWidth: number; widget: WidgetState | null; shownAgainst: { symbol: string; interval: Interval; lastTime: number } | null };
export type WatchlistDoc = { v: 1; symbols: string[] };                 // "NSE:RELIANCE"
export const LAYOUT_ID = "workspace:layout", WATCHLIST_ID = "workspace:watchlist";
export const drawingsId = (key: string): string => `workspace:drawings:${key}`;
export function parseLayout(raw: unknown): LayoutDoc | null;
export function parseWatchlist(raw: unknown): WatchlistDoc | null;
// drawings.ts
export class WorkspaceDrawings implements DrawingDocumentStore {
  prime(key: string): Promise<void>;                                    // before the chart shows the stock
  document(key: string): SavedDocument<DrawingsDocument | null>;
}
```

- `SavedNotice({ document }: { document: SavedDocument<unknown> })` shows one line and its buttons.

- [ ] **Step 1: Write the failing tests** (mock `api`, fake timers)

```ts
it("saves once, 1 s after the last of several changes, with the loaded revision")
it("sends revision null for a document that was never saved")
it("never has two saves in flight; a change during a save goes out after it, with the new revision")
it("stops saving on a 409 and shows conflict, keeping my value")
it("loadTheirs replaces my value and adopts their revision")
it("keepMine saves mine with force and adopts the returned revision")
it("keeps the value when the backend is down, shows notSaved, retries every 10 s and then shows ready")
it("opens an unreadable document with the fallback and does not save changes until keepMine")
it("keeps at most 50 stocks, without repeats, and rejects a watchlist that is not a list of strings")
it("get returns null before prime, and the stored document after it")
it("stores M&M under workspace:drawings:NSE:M%26M and requests it URL-encoded")
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement.** Use `flush()` when the page becomes hidden. A 413 counts as `notSaved`, without the retry. `WorkspaceDrawings.set` returns `true` at once and saves in the background.
- [ ] **Step 4: Run** `npx vitest run frontend/lib`, `npm run lint`, `node frontend/lint-ui.mjs` → PASS. **Commit** `feat(workspace): save layout, watchlist and drawings on the server`.

---

### Task 7: Address, route, menu and wording

**Files:**
- Create: `…/lib/workspace/address.ts`, `…/pages/Workspace.tsx` (frame only)
- Modify: `…/router.tsx`, `…/components/layout/navigation.ts`, `…/components/layout/PageHelp.tsx:10`, the 11 locale files, `docs/specs/0007-vibe-trading-full-app-blueprint/index.md:24`
- Test: `…/lib/workspace/__tests__/address.test.ts`, `…/components/layout/__tests__/Navigation.test.tsx`

**Interfaces:**
- Produces: `INTERVALS = ["1m", "5m", "15m", "1h", "1d"] as const`; `type Interval`; `parseAddress(search: URLSearchParams): { symbol: string | null; interval: Interval | null; rejected: string | null }`; `toSearch(symbol: string, interval: Interval): string`; `Workspace` page export; the `workspace.*` wording below.

- [ ] **Step 1: Write the failing tests**

```ts
expect(parse("?mode=trade&symbol=NSE:RELIANCE&tf=5m")).toEqual({ symbol: "NSE:RELIANCE", interval: "5m", rejected: null });
expect(toSearch("NSE:M&M", "1d")).toBe("?mode=trade&symbol=NSE%3AM%26M&tf=1d");
expect(parse(toSearch("NSE:M&M", "1d")).symbol).toBe("NSE:M&M");
expect(parse("?symbol=nse:bajaj-auto").symbol).toBe("NSE:BAJAJ-AUTO");
expect(parse("?symbol=NFO:NIFTY26DECFUT")).toEqual({ symbol: null, interval: null, rejected: "NFO:NIFTY26DECFUT" });
expect(parse("?tf=3m").interval).toBeNull();
```

The menu test expects 13 links, with `/workspace` first in the research group.

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement.** Lazy route `{ path: "/workspace", element: wrap(Workspace) }`; menu id `workspace` with the `PanelsTopLeft` icon; no page help for it. The page frame has labelled regions for the top bar, stock list, header and chart. Home does not change.
- [ ] **Step 4: Add the wording** to all 11 files, translated. Keys are under `workspace`, except `layout.workspace` = "Workspace". Words in `{{ }}` stay as they are.

| Key | English |
|---|---|
| `unusualVolume` / `watchlist` | Unusual volume today / Watchlist |
| `addStock` / `useNifty50` / `remove` | Add a stock / Use Nifty 50 / Remove {{symbol}} |
| `watchlistFull` | The watchlist holds 50 stocks. Remove one to add another. |
| `held` / `stocks` / `search` | Held / Stocks / Search stocks |
| `up` / `down` / `vix` | {{count}} up / {{count}} down / VIX |
| `pricesAsOf` / `delayed` | Prices as of {{time}} / Delayed prices, as of {{time}} |
| `marketClosed` | Market closed. Last price {{time}}. |
| `paper` / `live` / `cash` | Paper trading / Live trading / Cash {{amount}} |
| `ordersAllowed` / `ordersBlocked` / `ordersUnknown` | Orders allowed / Orders blocked / Order status unknown |
| `ordersLink` | Change this on Trading status |
| `pace` / `atr` / `range52w` | Volume {{ratio}}× normal for this time / ATR / 52-week range |
| `noHistory` / `nseOnly` | No price history for {{symbol}} / {{symbol}} can't be shown. The workspace covers NSE shares only. |
| `chartFailed` / `listFailed` / `unusualEmpty` | Couldn't load prices for {{symbol}} / Couldn't load this list / Nothing unusual yet today |
| `indicators` / `addIndicator` / `removeIndicator` | Indicators / Add an indicator / Remove {{name}} |
| `indicatorFailed` / `retry` | {{name}} couldn't be loaded / Try again |
| `conflict` / `loadTheirs` / `keepMine` | Changed in another tab / Load theirs / Keep mine |
| `notSaved` | Not saved. Trying again. |
| `unreadable` / `replaceIt` | The saved version couldn't be read, so this is the default. / Replace it |
| `tooNarrow` | The workspace needs a wider screen. / links to Portfolio and Dashboard reuse `layout.*` |

- [ ] **Step 5: Amend AC-6.** Replace its last sentence with: "Chart library choice (amended 2026-12-24 for the trading workspace): OpenAlgo Charts draws price charts, ECharts stays for statistics, and Recharts goes once `ProcessJournalTab.tsx` and `BacktestCharts.tsx` have moved. No other chart dependency."
- [ ] **Step 6: Run** `npm run test:frontend` → only the 2 failures that were there before. **Commit** `feat(workspace): add the route, menu entry and wording`.

---

### Task 8: Price feed and backend indicators for the library

**Files:**
- Modify: `…/lib/api.ts:241` (`IndicatorCatalogueEntry` gains `category`, `params`, `plots`, `levels` from the generated or catalogue shape)
- Create: `…/lib/workspace/feed.ts`, `…/lib/workspace/indicators.ts`
- Test: `…/lib/workspace/__tests__/{feed,indicators}.test.ts`

**Interfaces:**
- Consumes: Task 5 `subscribeBars` / `unsubscribeBars`; `api.getChartHistory`, `api.computeIndicator`.
- Produces:

```ts
export const instrumentId = (symbol: string, exchange: string): string => `${exchange}:${symbol}`;
export function historyWindow(interval: string, before: number, countBack: number): { from: number; to: number };
export function createFeed(options: { client: StreamClient; onFirstLoad(instrument: string, interval: string, bars: Bar[]): void }): DataFeed;
export const DEFAULT_INDICATORS = ["server:vwap", "server:rsi"] as const;
export function registerServerIndicators(catalogue: IndicatorCatalogueEntry[]): void;   // safe to call twice
```

- [ ] **Step 1: Write the failing feed tests**

```ts
it("asks for enough calendar days")      // 5m × 375 bars = 5 trading days → 12 calendar days before `before`, to = before - 1
it("pages back past a holiday gap")      // an empty page returns hasMore true and nextBefore = from; the second empty page in a row returns hasMore false
it("never returns bars at or after `before`, or a repeated time")
it("seeds the forming bar from the last history bar")   // still open → currentBucket; already closed → lastClosed
it("ignores bar frames for another stock or interval")
it("passes provisional through to onBar")
it("calls onResync after stream_opened resumed:false and after resync_required")
it("unsubscribes when the library lets go")
it("asks for M&M as NSE:M%26M and subscribes to it as NSE:M&M")
```

- [ ] **Step 2: Write the failing indicator tests**

```ts
it("maps overlay to onchart and pane to pane")
it("drops vwap's `value` plot, which repeats `vwap`, and starts VWAP without bands")
it("shows RSI levels at 70 and 30")
it("starts the request at IST midnight, 300 bars earlier than the first bar, and drops the extra points")
  // a session VWAP that starts mid-session, or an RSI without warm-up, is a wrong number
it("fetches again when a bar closes, and pushes only new or changed points")
it("rejects when the backend rejects, so the chart can offer a retry")
```

- [ ] **Step 3: Run them** → FAIL.
- [ ] **Step 4: Implement.** `historyWindow`: trading days = ⌈countBack × interval minutes ÷ 375⌉, calendar days = ⌈trading days × 7 ÷ 5⌉ + 5; for `1d`, one trading day a bar. Always send both `from` and `to` in UTC seconds. Use the stock and interval in `ctx.dataContext`, not page state. Import only `createTier2Indicator` from `openalgo-charts/indicators`. Give each plot a colour from one fixed list that is readable on both themes (check it with the `dataviz` skill's validator).
- [ ] **Step 5: Run** `npx vitest run frontend/lib/workspace`, `npm run lint`, `node frontend/lint-ui.mjs` → PASS. **Commit** `feat(workspace): feed the chart from the TradeX backend`.

---

### Task 9: The chart and the indicator picker

**Files:**
- Create: `…/components/workspace/PriceChart.tsx`, `…/components/workspace/IndicatorPicker.tsx`
- Test: `…/components/workspace/__tests__/{PriceChart,IndicatorPicker}.test.tsx` (mock `openalgo-charts/widget`)

**Interfaces:**
- Consumes: `createFeed`, `registerServerIndicators`, `DEFAULT_INDICATORS`, `WorkspaceDrawings`, `LayoutDoc`.
- Produces:

```ts
export function PriceChart(props: {
  symbol: string; interval: Interval; layout: LayoutDoc; drawings: WorkspaceDrawings; dark: boolean;
  onInterval(interval: Interval): void;
  onLayout(change: Pick<LayoutDoc, "widget" | "shownAgainst">): void;
}): JSX.Element;
export function IndicatorPicker(props: {
  catalogue: IndicatorCatalogueEntry[]; active: { instanceId: string; name: string }[];
  onAdd(id: string): void; onRemove(instanceId: string): void;
}): JSX.Element;
```

- [ ] **Step 1: Write the failing tests**

```ts
it("creates the chart once, with the saved stock, after its drawings are loaded")
it("adds VWAP and RSI only when there is no saved layout")
it("restores the visible range only when stock, interval and last bar time match; otherwise restores the rest")
it("shows the last stock clicked when an earlier one answers later")
  // prime() for TCS resolves after prime() for INFY: setSymbol is called once, with INFY
it("shows 'No price history for X' when there are no bars, and 'Couldn't load prices for X' with Try again when the request fails")
it("passes no anchored-vwap or fixed-range-volume-profile tool")
it("shows '{{name}} couldn't be loaded' with Try again when an indicator fails")
it("destroys the chart and its subscriptions on unmount")
it("adds and removes an indicator with the keyboard alone")
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement** with these options and no others that change behaviour: `timezone: "Asia/Kolkata"`, `intervals: INTERVALS`, `chartType` default, `theme` from the app, `drawingScope: "instrument"`, `drawingStore`, `rail: { tools }` filtered from `RAIL_GROUPS`, `indicators: false`, `symbolSearch: false`, `watchlist: false`, `news: false`, `persist: false`, `loading: { refreshOnBarClose: true, refreshOnGap: true, maxBars: 20000 }`, plus whatever Task 1 check 6 needed. Load every library module with a dynamic import inside the lazy page. "Load theirs" on a layout or drawings builds the chart again.
- [ ] **Step 4: Run** `npx vitest run frontend/components/workspace`, `npm run build` → PASS, and the library is in its own chunk, not in the main one. **Commit** `feat(workspace): add the chart`.

---

### Task 10: Live prices, stock list and stock header

**Files:**
- Create: `…/hooks/useWorkspaceQuotes.ts`, `…/hooks/useStockFacts.ts`, `…/components/workspace/StockList.tsx`, `…/components/workspace/StockHeader.tsx`
- Test: `…/hooks/__tests__/useWorkspaceQuotes.test.ts`, `…/components/workspace/__tests__/{StockList,StockHeader}.test.tsx`

**Interfaces:**
- Consumes: `useLiveQuotes`, `useSmartPolling`, `isNseMarketHours`, `api.getBatchQuotes`; Tasks 3, 4 and 6.
- Produces:

```ts
export type PriceState = "live" | "delayed" | "closed" | "none";
export function useWorkspaceQuotes(instruments: string[]): { quotes: Record<string, LiveQuote>; state: PriceState; asOf: number | null };
export type FactsState = { rows: StockFacts[]; status: "loading" | "ready" | "failed"; retry(): void };
export function useStockFacts(request: { symbols: string[] } | { unusual: 10 }): FactsState;   // reads again every 60 s while the market is open
export function StockList(props: { selected: string; onSelect(id: string): void; watchlist: SavedDocument<WatchlistDoc>; held: Set<string>; unusual: FactsState; quotes: Record<string, LiveQuote> }): JSX.Element;
export function StockHeader(props: { symbol: string; quote: LiveQuote | null; facts: StockFacts | null }): JSX.Element;
```

- [ ] **Step 1: Write the failing tests**

```ts
it("polls every 5 s while the stream is down, says delayed, and stops when it is live again")
it("says closed outside market hours, and on a holiday when the newest price is from an earlier day")
it("lists at most 10 unusual stocks, in the order the backend gave; says so when there are none, and offers Try again when it fails")
it("offers 'Add a stock' and 'Use Nifty 50' on an empty watchlist; Nifty 50 adds 50")
it("refuses a 51st stock with the full message")
it("moves through the list with the arrow keys and selects with Enter")
it("marks a held stock 'Held'")
it("shows '—', never 0, for a price, change or ATR that is missing")
it("shows no volume figure for a stock whose last_date is not today")
it("shows the day change from the live quote, and the header and list agree")
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement.** The unusual list asks for `order_by: "pace", limit: 10` and shows only rows whose `last_date` is today. The header's facts are `symbols: [selected]`. The page holds both hooks and asks for the quotes of every listed stock in one call. Day change is the quote's `changePct`; the screener row's `day_change_pct` only fills in until a quote arrives. Removing a stock is a button, not only a drag.
- [ ] **Step 4: Run** the new test files, `npm run lint`, `node frontend/lint-ui.mjs` → PASS. **Commit** `feat(workspace): add the stock list and header`.

---

### Task 11: Top bar, narrow screens and the joined page

**Files:**
- Create: `…/components/workspace/WorkspaceTopBar.tsx`
- Modify: `…/pages/Workspace.tsx`
- Test: `…/components/workspace/__tests__/WorkspaceTopBar.test.tsx`, `…/pages/__tests__/Workspace.test.tsx`

**Interfaces:**
- Consumes: everything above; `api.getSafety`, `api.getPortfolio`, `api.getMarketOverview`, `overlayLiveIndex`, `GATEWAY_LIVE_INDEX_IDS`.
- Produces: the finished page.

- [ ] **Step 1: Write the failing tests**

```ts
// top bar
it("shows 'Orders allowed', and '! Orders blocked' with the reason in words and a link to /runtime")
it("shows 'Order status unknown' when orders_allowed is null or the request fails, never 'Orders allowed'")
it("shows Paper trading, Live trading or neither, from the portfolio mode")
it("says 'Prices as of', 'Delayed prices' or 'Market closed' with the time, for the three price states")
it("has no control that sends an order or changes the kill switch")
it("searches as you type; arrows and Enter pick a stock; a slow earlier answer is ignored; futures, options and other exchanges are left out")
// page
it("opens the stock in the address over the saved one, and creates the chart once")
it("puts the chosen stock and interval in the address, and Back returns to the previous stock")
it("says 'NSE shares only' for a rejected address and opens the saved stock")
it("shows 'Changed in another tab' with both choices when a save gets a 409")
it("hides the market strip at 1180 px, turns the list into a Stocks button at 1000 px, and shows only the message and two links under 760 px")
```

- [ ] **Step 2: Run them** → FAIL.
- [ ] **Step 3: Implement.** Load the saved layout before creating the chart, with nothing drawn from a default first. With no saved layout and no address, open `NSE:RELIANCE` at 5m. Under 760 px do not load the chart library at all. The list's width can be dragged or changed with the arrow keys on its divider. Poll the safety status every 15 s and the portfolio every 30 s.
- [ ] **Step 4: Run** `npm run test:frontend`, `npm run lint`, `node frontend/lint-ui.mjs`, `npm run build` → only the 2 failures that were there before. **Commit** `feat(workspace): join the workspace page`.

---

### Task 12: Check it in the running app

**Files:** none, apart from "Task 1 results" and fixes for what this finds.

- [ ] **Step 1: Ask the user before restarting the backend**, and do it outside market hours. It runs from this checkout and serves the old code until then.
- [ ] **Step 2: Compare the numbers.** For RELIANCE and four others, `GET /api/market/quotes`, the screener row, the list and the header show the same day change. Compare ATR and the 52-week range with the screener row.
- [ ] **Step 3: Time it.** 20 stock changes at 5m, from click to redraw → at least 19 within 1 second. `GET /api/market/history/NSE:RELIANCE?timeframe=1d` for a year → under 1 second.
- [ ] **Step 4: Use it** in light and dark, at 1440, 1100, 900 and 700 px, and once with the keyboard alone. Draw on one stock, change stock, come back, reload. Open two tabs and cause a conflict; try both buttons.
- [ ] **Step 5: In an open market** (Monday 28 December 2026 at the earliest): the forming bar moves; Task 1 check 5 passes; after the stream drops for a minute, the bars match history with no hole and prices say "Delayed" meanwhile.
- [ ] **Step 6: Run everything once more.** `interfaces/tests`, `market_data/tests`, `npm run test:frontend`, `npm run lint`, `node frontend/lint-ui.mjs`. Report results and anything unchecked.

## Task 1 results

Measured on 24 December 2026 with `openalgo-charts` 2.7.5 and real RELIANCE history, in the desktop app's Browser pane. The stop rule was not triggered.

| # | Check | Result | Measured |
|---|---|---|---|
| 1 | Live price | Pass | Made-up ticks. Same time: still 300 bars, close 1,227.90 to 1,229.40. Next time: 301 bars |
| 2 | Older bars | Pass | 300 to 1,950 to 3,525 to 5,175 bars, times strictly increasing, bars on screen moved 0 px each time |
| 3 | Smooth panning | Pass | 5,175 bars, 10 s: 100% of frames within 33 ms, slowest 9.4 ms, load about 8. An earlier run at load 21.6 (78.68%, slowest 42.6 ms) was not judged |
| 4 | Dates | Pass | Day bars show the API's dates (22 and 24 December). First 5m bar reads 09:15 |
| 5 | Same bar times | Waiting for an open market | Monday 28 December 2026 at the earliest |
| 6 | Hidden picker | Pass with a block | See below |
| 7 | Restore | Pass | `applied: true`, one history request in total, state identical after the restore |

**Check 6.** With `indicators: false`, the right-click menu still has an "Indicators..." row that opens the library's own list, and no option removes it. No shortcut tried opens the list (547 key presses), so `keyboardRoute` is not needed. The block that worked is a capture-phase `click` listener on the chart's host element: for `[data-act="chart-indicators"]`, call `stopPropagation()`, close the menu by sending Escape to the row, and open our own picker. That attribute is not a documented name, so cover it with a test.

**For Tasks 8 and 9:**

- Every live tick makes the library fetch every server indicator again. Limit this in the feed.
- The library reloads the first window each time the page is shown again, and its time-out is 15 s. Don't queue history behind indicator requests.
- Make the chart with the saved symbol and interval. Restoring to another interval costs a second history request.
- `lookbackBars` counts clock time: 1,500 five-minute bars gave 300.
- `widget.ready` can resolve before the first bars arrive.
- Keep `timezone: "Asia/Kolkata"`: day bars are stamped midnight IST.
