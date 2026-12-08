# 0006 flows: Intraday Edge from architecture to request flows

This file is the flow companion to [index.md](index.md). The index holds the contract (requirements, data model, API table, build plan). This file holds the motion: for each user action, who calls whom, in what order, what is stored, what is computed, and what happens when a feed misses.

Legend used in every flow:

- **[S]** stored write. Only user decisions and evidence are stored. Measured market values are never stored as truth.
- **[C]** computed value. Rebuilt from named sources on each read and shown with source and session day.
- **[E]** external call. Browsers call only the Node layer on port 3090. The Node layer calls the gateway (8100) and the core (8000) with server side config.
- **Unknown** means null on the wire and a dash in the browser. Unknown fails the gate it belongs to, except spread, where an unobserved book leaves the volume leg decisive and marks the tile.

## 1. Architecture in one picture

```mermaid
flowchart LR
    subgraph desk["Trader desk"]
        BR["Browser<br/>React tabs on 3090"]
    end
    subgraph node["Node layer :3090 (thin)"]
        BFF["Express routes<br/>shaping, proposals, journal math"]
        LS["Browser draft cache<br/>localStorage (outage cache only)"]
    end
    subgraph gw["Gateway :8100 (live feeds)"]
        GH["History 15m / 5m / 1d<br/>batch history"]
        GQ["Quotes, depth, news<br/>resolve, fundamentals"]
    end
    subgraph core["Core :8000 (tradex_interfaces)"]
        CH["Chart history<br/>indicators compute"]
        WS["Workspace blob store<br/>SQLite + revision"]
        RS["Restrictions route (new)"]
        SC["Scanner run"]
        ORD["Orders bracket<br/>risk + idempotency"]
    end
    BR --> BFF
    BFF -. "draft fallback when core is down" .-> LS
    BFF -->|"live session bars, quotes, news, depth"| GH
    BFF --> GQ
    BFF -->|"lake history, workspace, orders"| CH
    BFF --> WS
    BFF --> RS
    BFF --> SC
    BFF --> ORD
    GH --> BRK["Brokers + Yahoo proxy"]
    CH --> LAKE[("Parquet lake<br/>v4/data/ohlcv")]
    WS --> DB[("SQLite")]
    ORD -->|"paper or live per session mode"| BRK
```

Rules that the flows below obey:

1. Live session bars exist only at the gateway during market hours. The lake is the after close record. Gate 5 therefore reads the gateway first.
2. Tokens and broker keys never reach the browser. The Node layer holds `GATEWAY_URL`, `CORE_API_URL`, and `CORE_SERVICE_TOKEN` on the server.
3. Every market value carries a source label and a session day. A value with no session correct source is unknown, never zero and never invented.
4. The session day always comes from bars in IST. It never comes from the wall clock day of a quote stamp alone (flow F14).

## 2. Flow catalogue

| ID | Flow | Trigger | Stored writes | Main sources |
|---|---|---|---|---|
| F1 | Page load and workspace hydrate | Open or reload the page | none on read | Core workspace blob, then computed overlay |
| F2 | Heatmap sync | Press Sync Live NSE Sectors | sector snapshot, trading day session date | Gateway batch quotes, daily bars |
| F3 | Screener load | Open the filter tab or press Refresh NSE | none | Universe list, batch quotes, batch 15m history for top movers |
| F4 | Import candidate from symbol | Pick a screener row or a heatmap peer | candidate decisions plus news evidence | Quote, daily bars, 15m bars, news, depth, resolve, restrictions |
| F5 | Add candidate by hand | Submit the add form | candidate decisions, operator typed gate inputs marked manual | none until refresh |
| F6 | Candidate refresh | Interval timer in session, or manual refresh | none except evidence refresh on news | Same sources as F4, read again |
| F7 | Gate evaluation | Every read, after compute | none (pure function) | Computed blocks from F4 and F6 |
| F8 | Promote to watchlist | Press Promote to Watchlist | candidate status | Server gate check plus cap plus revision |
| F9 | Position sizing | Any plan input change | plan inputs only | Tick size, fee schedule, plan inputs |
| F10 | Propose, confirm, release, cancel | Press Trade or Release buttons | proposal token (memory), receipt on confirm | Core bracket endpoint |
| F11 | Journal entry and cooldown | Save journal entry, confirm reset checklist | journal entry, cooldown flags | Stored entries only |
| F12 | Macro inputs and news log | Type macro fields, log or paste a headline | macro inputs, news events | User typing, dashboard news wire |
| F13 | Save with revision conflict | Any mutation while two tabs are open | workspace blob when revision matches | Core workspace store |
| F14 | Session day derivation (sub flow) | Inside F1, F2, F3, F4, F6 | none | Daily bar dates, quote stamp as hint only |

## 3. F1 Page load and workspace hydrate

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BFF as Node :3090
    participant CORE as Core :8000 workspace
    participant GW as Gateway :8100

    BR->>BFF: GET /api/intraday/state
    BFF->>CORE: GET /api/charts/workspace/intraday-edge:desk
    alt core answers with a blob
        CORE-->>BFF: state + revision
        BFF->>BFF: compute overlay (prices, gates, plans, analytics) [C]
        BFF-->>BR: payload + revision
        BR->>BR: save draft copy to localStorage
    else core down or no blob yet
        BFF-->>BR: browser draft when present, else blank fresh day<br/>degraded flag set, never demo reset
        BR->>BR: show stale banner
    end
    BR->>BFF: GET /api/market/indian-heatmap (header benchmarks)
    Note over BR,BFF: header and tiles come from one heatmap response<br/>after this build (AC-12)
```

Steps:

1. **[E]** Browser asks the Node layer for state. The Node layer asks core for layout id `intraday-edge:<workspaceId>`.
2. **[S]** The blob holds stored state only (see data model in index.md). The Node layer computes the overlay: latest quote or bar price per candidate, gate results, position outputs, watchlist guardrails, journal analytics. **[C]**
3. Browser saves a draft copy in localStorage. The draft is an outage cache, not a source of truth.
4. If the stored trading day is not today in IST, the page archives the prior watchlist into `archivedDays` **[S]** and starts a fresh day, matching current behaviour but on IST dates instead of UTC dates.
5. Failure branch: core down means degraded payload plus banner. A missing blob on a new desk means blank fresh day. Demo scenarios load only when the user presses a demo button.

## 4. F2 Heatmap sync

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BFF as Node :3090
    participant GW as Gateway :8100
    participant CORE as Core :8000

    BR->>BFF: POST /api/intraday/sync-heatmap
    BFF->>GW: batch quotes for Nifty, Sensex, 8 sector indices [E]
    BFF->>GW: daily bars (30 sessions) per index [E]
    BFF->>BFF: session day per index from bars (F14) [C]
    BFF->>BFF: level from quote, baseline = last bar<br/>before session day, else quote open, else unknown [C]
    BFF-->>BR: heatmap + workspace with sector snapshot [S]
```

Steps:

1. **[E]** Batch quotes for the ten indices, daily bars for thirty sessions per index (prefetch batch, then cache hits). Budgets stay as today (series race 1500 ms, late answers still land in cache).
2. **[C]** Per index: session day from the newest bar date (F14). Level from the batch quote when it carries a usable last price, else the last bar close. Baseline for the day change: broker previous close when present, else the newest bar that closed before the session day, else the session open from the quote, else unknown. Sector status word from the change: at or above +0.65 percent Strong, at or below −0.65 percent Weak, else Mixed, and unknown stays Mixed with a dash.
3. **[S]** The synced snapshot (sector, index symbol, level, change or null, status, source, session day) replaces `sectors` in stored state, and `tradingDay.date` takes the Nifty session day. This is the write that today propagates the Sunday stamp; with F14 it can only write a bar backed session day.
4. **[C]** The header benchmarks render from this same response object. The separate header fetch the page does at load returns identical shaping, so header and tiles cannot disagree after the first sync (AC-12).

Failure branch: gateway and lake both miss for an index means level unknown, change unknown, tile marked unavailable. No tile ever shows a fabricated zero.

## 5. F3 Screener load

Steps:

1. **[E]** Universe symbols. Primary source is core `GET /api/charts/symbols?source=universe&universe=nifty500`. Fallback is the checked in universe list file with a degraded marker. The eighteen symbol constant leaves the live path.
2. **[E]** Batch quotes for the universe (gateway batch client caps at 500 ids, which fits Nifty 500). Day change and gap come from the quote previous close rule (same session pair or last two daily bars, as F4 step 3).
3. **[C]** Rank by absolute day change. Take the top movers (build budget: first 50 rows) and fetch today 15m bars for those symbols in one batch history call. **[E]**
4. **[C]** Pace per symbol: today volume so far from the 15m bars, expected volume for the same elapsed minutes from prior sessions (method named in the row payload, see value sourcing in index.md). Bucket by the same rules as today (volume pace at or above the shocker threshold, gap at or above 1.2 percent, near 52 week extreme from 252 daily bars), with pace replacing the full day volume ratio.
5. Rows carry source per row (gateway batch quote, gateway history). A row whose quote missed shows unknown change and sorts last, never with a fake price.

Failure branch: batch history for pace exceeds budget means rows return with pace unknown and a partial marker. The list itself does not block on enrichment.

## 6. F4 Import candidate from symbol

This is the central flow. One symbol in, measured candidate out.

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BFF as Node :3090
    participant GW as Gateway :8100
    participant CORE as Core :8000

    BR->>BFF: POST /api/intraday/candidates/from-symbol {symbol}
    BFF->>GW: quote + depth(5) start in parallel [E]
    BFF->>GW: daily bars 252 + Nifty daily 30 [E]
    BFF->>GW: 15m bars today + yesterday tail [E]
    BFF->>GW: news for symbol [E]
    BFF->>CORE: restrictions + resolve (tick, lot) [E]
    BFF->>BFF: price rule, day change, beta, ATRs,<br/>VWAP, opening range, pace, spread [C]
    BFF->>CORE: PUT workspace (candidate appended) [S]
    BFF-->>BR: workspace + candidate with evidence
```

Steps:

1. **[E]** Resolve the symbol to a gateway id (`gatewaySymbol`, else proxied Yahoo id) and to core form `NSE:<symbol>`. Existing candidate for the symbol short circuits with `alreadyExists` as today.
2. **[E]** In parallel, each behind its budget: quote (1200 ms), depth 5 levels (1200 ms, fill keeps warming cache after a miss), daily bars 252 sessions for the symbol and 30 for Nifty (series budget pattern as today), 15m bars for today plus the prior session tail (for pace and ATR warmup), news for the symbol (page size 10), fundamentals only when no sector label exists yet, restrictions and resolve from core.
3. **[C]** Price rule. When the quote carries both last price and previous close, price and day change come from the quote pair. Else the last daily bar close against its prior bar. Gap is session open against the same previous close. A mixed pair (live price over a series previous close from a different session) is never formed.
4. **[C]** Volatility block. Daily ATR(14) Wilder over daily bars. 15m ATR(14) Wilder over 15m bars ending now. ATR percent shown for the 15m value, gate band 0.35 to 2.5 percent for 15m and 1.0 to 5.5 percent for daily, evaluated on the timeframe actually fetched. Beta by least squares over aligned daily returns against Nifty 50, last 252 sessions, unknown when alignment or variance fails.
5. **[C]** Technical block (AC-3, AC-4). Filter 15m bars to today IST 09:15 to 15:30. Typical price is (high plus low plus close) divided by 3 per bar, matching `vwap_session`. VWAP accumulates typical price times volume over cumulative volume from 09:15, resetting each session day, last value at the newest bar. Opening range high and low are the first 15m bar (09:15 to 09:30) extremes; with 5m bars they are the first three bars. Breakout flag: last price beyond the range extreme on the traded side and pace (step 6) at or above 1.0. VWAP status: above VWAP, below VWAP, or within a small band around it reads Choppy. Relative strength is day change minus Nifty day change, with the same 0.65 percent words as today.
6. **[C]** Pace. Today volume is the sum of today 15m bar volumes. Expected volume for the elapsed minutes is the sum over prior sessions of the volume in the same minute buckets, taken from the fetched tail when present. When prior intraday bars are not available, expected volume falls back to the twenty session average full day volume scaled by elapsed minutes over 375, and the payload names which method was used. Pace ratio is today volume over expected volume. Before 09:30 IST the range is still forming, so breakout reads false with reason range forming.
7. **[C]** Liquidity block. Average daily volume from the twenty daily bars before the last. Bid and ask from depth when observed; spread percent against price. Top bid quantity travels with the payload for the thin book leg (top bid below three times planned quantity fails). When the book was not observed, spread is unknown and the spread leg is skipped with a visible marker (current rule kept).
8. **[E][C]** Catalyst block. News items are filtered: published time after the prior session close (15:30 IST of the last trading day before today), and heading or summary mentions the symbol, the company name, or the sector index name. The first matching item becomes evidence (headline, publisher, published time, link) **[S]**. Fresh flag derives from the evidence only. No match means fresh false and catalyst type from the caller still stores as a label with no evidence, so Gate 4 fails visibly.
9. **[E][C]** Restrictions block from core (AC-8). Series and trade to trade flag, free float percent or unknown, corporate action ex dates near today, tick size and lot size for the sizer. Unknown restriction values store as unknown and fail Gate 3 closed.
10. **[S]** Assemble and store. Stored candidate: identity fields, source, catalyst label plus evidence, restriction acknowledgements (none preset), plan inputs (capital 100000, risk 1 percent defaults as today, side default LONG for an opening range long setup and editable, entry at price, stop from half the 15m ATR in the first build, target empty until the user sets it). Measured blocks from steps 3 to 9 return in the response and on every later read, but are not written into the blob.
11. **[C]** Gate evaluation (F7) runs over the assembled candidate before the response, so the card the user sees already shows pass or fail with reasons.

Failure branches: each external miss degrades only its block to unknown with a note (feed, pace method, book, news, restrictions). Import still succeeds unless the symbol cannot be resolved or no price source answers at all, in which case the route returns an error and the browser shows it. Nothing in the assembled candidate is preset to a safe value to paper over a miss.

## 7. F5 Add candidate by hand

1. The form still blocks Telegram and WhatsApp sources and requires the chasing acknowledgement at or above +10 percent, as today.
2. **[S]** Stored candidate carries operator typed price, day change, gap, average volume, ATR value as manual inputs, each labelled manual in the payload. No VWAP status, beta, or freshness is preset. Those blocks start unknown.
3. **[C]** Gates evaluate over what exists: manual values participate where present, unknown blocks fail their gates with unverified reasons. The trigger to measure is refresh (F6), which fills the measured blocks from the same symbol. This keeps hand entry useful for watchlist building after hours without letting typed guesses pass gates.

## 8. F6 Candidate refresh

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BFF as Node :3090
    participant GW as Gateway :8100

    loop every 30 seconds in session, or on demand
        BR->>BFF: POST /api/intraday/candidates/refresh
        BFF->>GW: batch quotes + 15m bars per candidate [E]
        BFF->>BFF: recompute blocks, gates [C]
        BFF-->>BR: workspace, per candidate error notes
    end
```

Steps:

1. **[E]** Batch quotes for all candidate symbols, then 15m bars today per candidate through batch history (candidate counts are small by design, watchlist capped at five, funnel typically under twenty).
2. **[C]** Recompute blocks exactly as F4 steps 3 to 8, reusing the same functions. News is rechecked so evidence can arrive after import (a result published at 10:00 can turn Gate 4 true at 10:01 refresh).
3. **[C]** Status effects are display level: a watchlist candidate whose gate now fails shows RAW behaviour in computed payload with the failing reason, and ACTIVE_TRADE candidates keep their stored status because a broker order exists. Stored state is not rewritten by a refresh.
4. **[C]** Staleness marker: each block carries the newest bar time used. Blocks older than two refresh intervals show stale in the browser (AC-11). Outside market hours the newest bar is the close of the last session and the page says so through the session day.

## 9. F7 Gate evaluation (pure function)

Input is one candidate with computed blocks. Output is per gate pass flags, auto reject reasons, warnings, and the pass count. Rules, with the changes from today marked:

| Gate | Pass rule | Fail behaviour |
|---|---|---|
| 1 Liquidity | twenty session average volume at or above 100000, and spread percent at or below 0.25 when book observed, and top bid quantity at least three times planned quantity when reported | auto reject |
| 2 Volatility | 15m ATR percent inside 0.35 to 2.5 (daily band retained for after hours display only) | auto reject |
| 3 Restrictions | no circuit prone, no trade to trade, no low free float flag, corporate action state known, abnormal drop at or below −15 percent only passes when ex date data verifies it | auto reject, unknown fails closed |
| 4 Catalyst | type is not None and evidence based fresh flag is true (F4 step 8) | stays raw, not tradable |
| 5 Technicals | VWAP status is not Choppy, breakout flag true with pace at or above 1.0 and range complete, relative strength is not In-Line | stays raw, not tradable |

Warnings stay: price under 50 rupees, day move at or above +10 percent without chasing confirmation, beta below 1.0, beta unknown.

## 10. F8 Promote to watchlist

1. Browser posts a state mutation ending in status `FINAL_WATCHLIST` for one candidate, with the current revision (F13).
2. **[C]** Server recomputes gates for that candidate from the payload blocks are not trusted from the browser; the server refresh path (F6 functions) supplies measured blocks, then checks: all five gates pass, watchlist count below five, candidate not already rejected by Gates 1 to 3.
3. **[S]** Only then does the status write land in the blob. Any failed check returns the reason and the stored status is unchanged. This moves the cap and gate checks to the server (today they live only in the browser).

## 11. F9 Position sizing

Inputs **[S]**: side, total capital, max risk percent, planned entry, planned stop, target price, trailing jump (optional, rupees, blank means none), note. Tick size comes from resolve **[E]**, cached per symbol in the Node layer for the session.

Steps, all **[C]** on read:

1. Round entry and stop to the tick grid (round entry toward the risk side, stop away from entry, so rounding can only widen risk).
2. Risk per share is the absolute entry minus stop distance after rounding. Raw quantity is floor of (capital times risk percent over 100) over risk per share.
3. Fee check by iteration from the top: price the round trip for quantity q (buy leg at entry, sell leg at stop for the loss case), each leg through the ported schedule (brokerage 0.03 percent capped at 20 rupees per leg order, exchange 0.00345 percent, SEBI 0.0002 percent, stamp 0.003 percent both legs, sell side STT 0.025 percent on the sell leg, GST 18 percent on brokerage plus exchange plus SEBI per leg). While fees plus q times risk per share exceed the rupee risk limit, reduce q by one share steps in blocks (divide first, then trim). Quantity zero is a valid answer and shows why.
4. Breakeven price solves entry plus round trip fees per share for the long side (mirror for short side), tick rounded up for long and down for short.
5. Outputs: quantity, risk amount consumed, round trip fees at entry and at stop, breakeven, capital deployed (quantity times entry), allocation percent. Guardrails as today: single name at or above 99.5 percent of capital, combined deployment above 1.5 times reference capital.

Parity rule: the TypeScript port is tested against vectors generated by Python `FeeCalculator` for buy and sell fills at several prices and quantities, including the cap boundary (turnover where 0.03 percent crosses 20 rupees). A vector mismatch fails the build.

## 12. F10 Propose, confirm, release, cancel

```mermaid
sequenceDiagram
    participant BR as Browser
    participant BFF as Node :3090
    participant CORE as Core :8000 orders
    participant BRK as Broker (via core session)

    BR->>BFF: POST /api/intraday/orders/propose {candidateId, revision}
    BFF->>BFF: refresh candidate, check gates, cap,<br/>cooldown, pair brackets entry [C]
    BFF->>BFF: store proposal {token, expiry, idempotency key} [S memory]
    BFF-->>BR: token + order summary (side, qty, entry, stop, target)
    BR->>BFF: POST /api/intraday/orders/confirm {token}
    BFF->>CORE: POST /orders/bracket + Idempotency-Key [E]
    alt receipt
        CORE-->>BFF: order id + status
        BFF->>CORE: PUT workspace (status ACTIVE_TRADE + receipt) [S]
        BFF-->>BR: workspace, active trade badge with order id
    else refusal
        CORE-->>BFF: 422 reason (capability, risk, session, mode)
        BFF-->>BR: reason verbatim, candidate stays monitor only
    end
```

Steps:

1. Propose **[C]**: server refreshes the candidate (F6 functions), runs F7, then checks watchlist cap, cooldown (F11), planned quantity above zero (F9), and the pair rule: stop and target both present and bracketing the entry on the traded side (stop below entry below target for LONG, reverse for SHORT), matching `is_valid_bracket` in `tradex_strategy.core.brackets`. Any failure returns its reason and no token is issued.
2. **[S]** Proposal stored in server memory: token (random, single use), candidate id, order payload summary, idempotency key, expiry (five minutes). Server memory is deliberate: a restart invalidating proposals is a safe failure.
3. Confirm **[E]**: token lookup and expiry check, then core bracket call with DTO fields `side`, `quantity`, `price` (entry), `stop_loss_price`, `target_price`, `trailing_jump` (the optional plan input from F9, omitted when blank), `product` MIS for intraday, `symbol` and `exchange` NSE. The idempotency key from propose goes in the header, so a browser retry after a network miss replays the same core submission instead of placing a second order.
4. Receipt handling **[S]**: on success the candidate status becomes `ACTIVE_TRADE` in stored state with order id and session mode from the receipt context. On refusal the token is consumed, the reason is shown, and status is unchanged. Reusing a consumed token returns conflict (AC-10 test scenario).
5. Release: page only. Stored status returns to `FINAL_WATCHLIST` with a note that the broker order remains open. Cancel is a separate button that calls core cancel for the stored order id with a fresh idempotency key, and only a core success clears the active marker.

Failure branches: core session missing returns the core no session reason; paper mode places through the paper broker in core and labels the badge PAPER; live mode without live enablement or without broker bracket capability returns the core refusal text. The page never falls back to a pretend success.

## 13. F11 Journal entry and cooldown

1. **[S]** Journal form save appends the entry as today. Result Loss sets `revengeCooldownActive` and `lastLossSymbol` in stored state (current behaviour kept).
2. While cooldown is active: the journal form refuses saves (current behaviour), and propose (F10 step 1) refuses with a cooldown reason (new, AC-13). Promotion and sizing edits remain available so the user can prepare, but no new risk can be proposed.
3. Unlock requires the three reset confirmations in the page, then clears the flags **[S]**.
4. **[C]** Analytics on read: win rate overall and by process, catalyst, sentiment as today, plus average win, average loss, payoff ratio (average win over absolute average loss), expectancy per trade (win rate times average win minus loss rate times average loss), and cumulative profit and loss ordered by entry date for the curve. No-Trade days count separately and carry zero profit.

## 14. F12 Macro inputs and news log

1. Macro fields (overnight US percent, GIFT Nifty bias, crude trend, dollar trend) are **[S]** user inputs. Sentiment classification runs the existing scoring function on read **[C]**, unchanged.
2. The news wire section is the existing dashboard feed (gateway news under the hood in the market news service). Pressing Log on a headline appends a `newsEvents` entry **[S]** with publisher, title, time, link, and sets `newsScanDone` as today.
3. Manual news entries follow the same shape with operator typed headline and sector.
4. Note the boundary: F12 logging feeds the routine checklist only. Gate 4 evidence comes from F4 step 8 per symbol. A logged headline can be attached to a candidate by choosing it in the catalyst description, but freshness still requires the evidence test in F7.

## 15. F13 Save and revision conflict

```mermaid
sequenceDiagram
    participant BR as Browser tab
    participant BFF as Node :3090
    participant CORE as Core workspace store

    BR->>BFF: PUT /api/intraday/state {state, revision: 7}
    BFF->>CORE: PUT /api/charts/workspace/intraday-edge:desk {data, revision: 7}
    alt revision matches
        CORE-->>BFF: revision 8
        BFF-->>BR: hydrated payload revision 8
    else revision stale
        CORE-->>BFF: 409 stale revision, stored revision 9
        BFF-->>BR: 409 with stored revision
        BR->>BR: banner: another tab saved first<br/>offer reload, keep local draft copy
    end
```

1. Every browser mutation carries the last seen revision. Optimistic local updates still render instantly, as today, but the server answer decides the stored revision.
2. **[S]** Core `WorkspaceStore.put` checks the revision under its lock and refuses stale writes with the stored revision in the response. The Node layer forwards the conflict instead of overwriting.
3. The browser keeps its localStorage draft, shows the conflict banner, and resyncs on user action. A force save is a deliberate user choice in a later slice, never the default (the store supports a force flag; the page does not use it in this build).
4. Core down during save: the mutation stays in the browser draft, the stale banner shows, and the next successful save pushes the draft with the last known revision. If that revision is now stale, step 2 applies. No path resets to demo data.

## 16. F14 Session day derivation (sub flow)

Used by F1, F2, F3, F4, and F6 whenever a value needs the session it describes.

1. Load daily bars for the symbol or index (existing series path with cache).
2. Candidate session day starts as the date of the newest bar, read in IST by the existing bar session day rule.
3. A quote stamp may move the session day forward only when a bar exists on the stamp day. A stamp on a day with no bar (weekend, holiday, pre open) is treated as a price observation for the newest bar session, never as a new session.
4. Baselines always pick the newest bar strictly before the session day (`prevSessionClose`). Unknown baseline renders unknown.
5. The response `as_of` is the session day from step 2. Intraday blocks add the newest bar time used, so a live 15m block at 10:15 shows session day today plus bar time 10:15 IST.

Regression fixture for AC-1: bars ending Friday 2026-12-04, quote stamp Sunday 2026-12-06 at the Friday close price. Expected: session day 2026-12-04, day change equals the Friday move (last bar against prior bar), and sector status from that move. The same fixture with no bar on Friday either must render unknown, not zero.

## 17. What does not change

- Tab structure, routine steps, demo scenarios, journal form fields, and guardrail warnings keep their current behaviour unless a flow above says otherwise.
- Macro volatility series contract stays. Its date alignment fallback is noted in the rationale as a known roughness, out of scope here.
- Heatmap peers, screener buckets, and the five name cap keep today's meanings. Only their data sources change.
- Streaming stays out of this build. F6 refresh is the live mechanism until the spec 0004 relay or core `/ws/stream` indicator push lands, tracked in index follow up.
