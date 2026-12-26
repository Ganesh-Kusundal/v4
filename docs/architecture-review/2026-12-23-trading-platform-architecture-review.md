# Trading platform architecture review and target design

**Date:** 2026-12-23 · **Status:** proposal, waiting for approval. Nothing has been implemented.

**Scope:** the scalper named in the brief (`/Users/apple/Documents/amt-institutional-order-flow-scalper`, "the scalper"), its rewrite (`/Users/apple/Documents/OrderFlowScalper`, "the rewrite"), and TradeX v4 (this repository, "the gateway"), which both use for all broker access.

**Code reviewed:** the v4 working tree on 23 December (branch `fix/topdown-remediation`, HEAD `7cba22e4`, plus 17 modified live-feed files that somebody else has not committed yet), the scalper at `bc10e71` plus its uncommitted changes, and the rewrite as it is on disk (it is not a git repository).

The 14 deliverables in the brief are sections 3 to 16, in the same order.

---

## 0. Verdict

**Keep the current shape and repair it.** One process, the TradeX gateway, owns every broker connection. The apps are its clients. That is the right design, and socket multiplexing already works. The instability comes from defects in how the gateway counts subscriptions, detects dead streams, spends its request budget and reports its health. None of those need Redis, Kafka or microservices.

### The three things you asked to have proven

| Question | Measured answer (23 December) |
|---|---|
| **How many broker WebSockets for how many instruments?** | **2 sockets for about 80 instruments** (Dhan live feed and Dhan 20-level depth). Multiplexing works. There is no socket per instrument. No endpoint or metric reports the number, so I had to read it from the operating system. |
| **How many API calls fetch data that streaming, caching or batching could supply?** | **About 80% of requests to the gateway.** In one run of 18 h 39 min, 34,933 of 43,952 requests were single quotes or depth, which the stream should carry. |
| **Can one tick travel broker → gateway → engine → UI without duplication, loss or delay?** | **It arrives, but not cleanly.** 36% of ticks repeat the previous tick. The feed was silent for about 8% of the session. The 20-level book was missing half the time. The exchange timestamp is lost. The last hop is fast: median 1 ms, 99th percentile 185 ms. |

### The five root causes that matter most

1. **When any quote-only client disconnects, the gateway stops 20-level depth for everyone**, silently. I reproduced this with the real classes, and it matches all ten depth outages before 13:37 on 23 December.
2. **Dhan security ids are looked up without their exchange segment.** 16,020 of 90,247 NSE F&O contracts (18%) resolve to a different instrument. When I ran the real code on an ONGC option order, it came back as a GOLD option. This must be fixed before any live stock-option order.
3. **Failures look like valid data.** An Upstox rate-limit error becomes an empty option chain with no error. The gateway reports "ready" from the wrong feed, and frozen prices carry a fresh timestamp.
4. **Clients poll REST to compensate for a stream they cannot trust**, and two endpoints ignore caches that already exist. That spends the budget that live data needs.
5. **There is no evidence yet that the strategy makes money.** The rewrite's own audit records 16 paper trades and a net loss of ₹98,885. Live execution work should wait for that evidence.

### What I need from you

Section 19 lists the decisions. The two that block work are approval of this design, and which app the client-side work should target. **The named scalper has not run since 18 December. The rewrite is what runs now**, and it already fixes several of the scalper's defects, so I recommend targeting the rewrite.

---

## 1. How far to trust each claim

| Label | Meaning |
|---|---|
| **Measured** | Counted from the running gateway, its log, or the recorded ticks |
| **Reproduced** | I ran the real code offline and saw the failure |
| **Read** | I read the code that does it, but did not run it |
| **Reported** | A code trace found it and I did not check it a second time |
| **Inferred** | The best explanation of the evidence, not directly observed |

Limits and connection rules for Dhan and Upstox come from their official documentation, read on 23 December (links at the end). Every number marked **target** is a proposal, not a measurement.

The tick measurements come from the rewrite's own recording of 23 December (878,175 ticks, 28 instruments, 10:41–15:30 IST), after that app's own merging. The scalper would see something similar because it uses the same gateway stream, but it was not running, so it was not measured.

---

## 2. The measurements in detail

### 2.1 Connections against instruments

At 16:02 IST the gateway process held three outbound connections: `api-feed.dhan.co` (live feed), `depth-api-feed.dhan.co` (20-level depth) and `api.dhan.co` (REST). There was no Upstox WebSocket. The feed log shows up to 81 subscribed instruments that day.

| Broker | Official limit | What the code allows | Used |
|---|---|---|---|
| Dhan live feed | 5 connections per user, 5,000 instruments each | 1 connection, 1,000 instruments | 1 connection, about 80 instruments |
| Dhan 20-level depth | 50 instruments per connection, NSE only | 1 connection, **limit of 50 not enforced** | 1 connection, 5 or more futures |
| Upstox feed V3 | 2 connections per user (5 with Plus), 1,500–2,000 instruments in full mode | 1 market connection, 500 instruments | 0 |

If more than five Dhan sockets open, Dhan drops the **oldest** one. Nothing in the gateway counts sockets, so a second process using the same account could silently kill the live feed.

### 2.2 Requests that should not have been needed

Gateway log, 22 December 17:00 to 23 December 11:39 IST (43,952 requests):

| Request | Count | Should come from |
|---|---:|---|
| Depth, one instrument | 19,733 | The depth stream |
| Quotes, `POST /api/market/quotes` | 15,200 | The quote stream |
| Option chain | 3,193 | A 10-second shared cache that exists but is not used here |
| History | 2,040 | Lake or cache for closed bars |
| Future chain | 1,825 | In-memory master (costs no broker call) |

- One client that polls quotes every 5 seconds makes about 13,400 calls in that time. The rewrite has exactly such a timer, so it probably accounts for most of the 15,200 (**inferred**; the log does not name the client).
- Depth polling is mostly a fallback for a dead depth stream. It ran at 158–699 calls per half hour until 13:30, then fell to 2 in the half hour after the depth stream stayed up (**measured**).
- That run also returned 1,238 "service unavailable" responses, all between 10:10 and 11:30 IST. The likely cause is that the gateway counted its own rate limiter's refusals as broker failures. Commits from today address that.

### 2.3 One tick, end to end

| Property | Result |
|---|---|
| Duplicates | 318,749 of 878,175 ticks (36%) are identical to the one before. `IDX:NIFTY` receives 4.4 times as many ticks as the NIFTY future, because the client copies future ticks onto the index. |
| Silence | 101 silences longer than 5 s, 1,428 s in total, about 8% of the recorded session. The longest was 127 s. |
| Cause of the long silences | Of the twelve that lasted 20 s or more, eight overlap a Dhan socket failure and three overlap a gateway restart. |
| 20-level book | Present 50% of the time. 24% of the time it had 5 levels from REST, and 26% of the time it had one level with zero quantity. |
| Lost fields | The frame carries no exchange time, receive time, volume, open interest or previous close for quotes. |
| Latency | Gateway send to app receive: median 1 ms, p90 41 ms, p99 185 ms, maximum 43 s. **Exchange to gateway could not be measured**, because the exchange time is dropped. |
| UI delivery | The rewrite sends its full engine state (228 KB) about 390 times a minute: 92 MB per minute to one browser, after market close. |

I did not attach my own client to the gateway stream. It refuses connections without the UI's origin header, and I did not forge one.

### 2.4 The depth outages and their cause

Every outage of the 20-level book on 23 December before 13:37 fits the same sequence:

1. A client's quote socket drops and reconnects as a new stream, because the app sends no stream id.
2. The old stream is kept for a 120-second grace period, then removed.
3. Removing it subtracts a depth reference for every instrument, even though that stream only held quotes (`market_data/src/tradex_market_data/feed/service.py:980`).
4. The depth count reaches zero, so the gateway calls `stop_depth()` for everyone. It writes no log line and sends no message.

All ten stops came 110–142 seconds after a new stream was accepted. Two isolated cases came at exactly 120 seconds. The chance of all ten matching by accident is about 5 in 10 billion. I also reproduced the count error with the real class. I have not watched it happen live, because nothing logs it. The book survived several new streams after 13:37; I don't know which client opened those.

---

## 3. Current state architecture

```mermaid
flowchart LR
  subgraph Brokers
    DWS[Dhan live feed WS]
    DDP[Dhan depth WS]
    DR[Dhan REST]
    UR[Upstox REST]
    UWS[Upstox feed WS, used on failover]
  end
  subgraph GW[TradeX gateway, one Python process on port 8000]
    AD[Broker adapters]
    RL[Rate limiter and breaker, one per broker instance]
    FS[FeedService and FeedRegistry]
    MON[Feed monitor, recovery, integrity]
    BUS[In-process event bus]
    QS[QuoteService and ChainService]
    IM[Instrument registry]
    LAKE[(Parquet lake)]
    API[REST and /api/stream]
  end
  subgraph Apps
    RW[Rewrite, port 3101]
    SC[Named scalper, not running]
    VT[Vibe-trading UI, port 3090]
  end
  DWS --> AD
  DDP --> AD
  UWS --> AD
  AD --> FS --> BUS --> API
  MON --- FS
  DR --- RL
  UR --- RL
  RL --- QS --> API
  IM --> API
  LAKE --> API
  API -->|quote WS, depth WS, three REST pollers| RW
  API -.-> SC
  API --> VT
  RW -->|SSE| B[Browser]
```

### 3.1 How it runs

The gateway runs as a macOS service with **paper orders and live data** (`serve --orders paper --data auto`). Live quotes, depth and option chain come from Dhan. Quotes over REST and history come from Upstox first. Orders go to a paper broker, and no broker order socket is open. Both scalpers are paper-only, simulate their own fills and never send an order to the gateway.

### 3.2 What each part really does

| Area | State | Notes |
|---|---|---|
| Broker login and token refresh | Works, with a weak point | A failed refresh blocks every request for that broker, even while the old token is still valid (**reported**) |
| WebSocket connect and reconnect | Works | 5 s × 10, then doubling to 300 s, with jitter. Subscriptions are replayed on reconnect |
| Multiplexing | Works | One socket per purpose. No second socket when a limit is reached: the whole request is refused |
| Subscription reference counting | **Defective** | Stops depth for everyone (section 2.4). A re-sent subscribe leaks references |
| Feed failover | Partial | Only with two data brokers, so not in live trading mode. Only during NSE hours, so an evening MCX outage never fails over |
| Gap recovery | **Disconnected** | Recovery reads 1-minute bars from the lake; when no history handler is attached it logs a warning and discards them. Ticks and depth are never refilled |
| Instrument master and F&O | Works, with wrong edges | Correct for NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY and RELIANCE futures. See section 9 for the errors |
| History | Works | Automatic chunking (Dhan 90 days, Upstox 30 days). A request that ends "now" is never cached |
| Rate limiter | Works per broker instance | Not shared between instances or processes, and no priority |
| Option chain cache (`ChainService`) | **Built, not used by the HTTP route** | 10 s cache and request merging. Only the assistant's tools use it |
| Derivatives storage in the lake | **Built, not used** | `write_derivatives` and `read_derivatives` have no production caller |
| Tick recorder in v4 | **Built, off by default** | Needs `TRADEX_RECORD_TAPE=1`. The rewrite has its own recorder, which is on |
| Health endpoint | **Misleading** | `/health/ready` and the stream's own status read the paper broker's feed, not the Dhan feed (**read**) |
| Order management, reconciliation | Exists in v4 | Not used by either scalper |
| Backtester in v4 | Works for equities | No F&O fees, no real tick data |
| Strategy replay | Named scalper: weak. Rewrite: good base | The scalper replays 1-minute bars of the underlying without its own fill or sizing rules. The rewrite records every engine input and can replay them |

### 3.3 The named scalper and its rewrite

The scalper is a TypeScript app with one strategy and four playbooks, an event journal, paper fills, and a React UI. It has no broker code of its own.

| | Named scalper | Rewrite |
|---|---|---|
| Last ran | 18 December | Running now |
| REST retry | None | Two retries with exponential delay |
| Front-month futures roll for NSE | Only on restart or mode change | Every hour |
| Exit when the option leg goes silent | No working stop (**read**) | Fixed according to its audit, which adds that no real trade has tested it yet |
| Failed journal write | Blocks every exit until restart (**read**) | Fixed (**read**): it cuts off the broken line, so the next exit can be saved. Exits stay blocked only if that clean-up also fails |
| Restart after manual disarm | Undoes the disarm (**read**) | Fixed, according to its audit |
| Repeated subscribe requests | Re-sends everything 120 ms after each depth request | Asks once per connection |
| Still shared by both | Two gateway sockets, three REST pollers, full state pushed to the UI, no stream resume | Same |

---

## 4. Gap analysis

| Requirement | Today | Gap | Severity |
|---|---|---|---|
| One upstream subscription per instrument, however many consumers | Yes | Depth and quote references are mixed; re-sent requests leak | High |
| Connections spread when limits are reached | No | Refuses the request. Not needed at 80 instruments, but the depth limit of 50 must be enforced | Medium |
| Reconnect and restore subscriptions | Yes | A failed restore is only logged | Medium |
| Detect missing data per instrument | Computed inside the gateway | Never sent to clients. Dead depth is not detected at all | High |
| Broker failover | Partial | None in live mode, none outside NSE hours, never switches back | Medium |
| Canonical tick with event time, receive time, source, quality | Partial | Quote time defaults to "now" when the broker sends none, so stale looks fresh | High |
| Instrument identity across brokers | Yes | Dhan ids are looked up without the segment | **Critical before live** |
| F&O discovery without hardcoded tokens | Mostly | Bare `CRUDEOIL` and `GOLD` resolve to an NSE option. Expired contracts are not filtered. The Upstox master is loaded once and never refreshed | High |
| Rate policy per broker | Yes | Per instance, not per account. No priority between live data and background history | High |
| Caching and request merging | Built | Bypassed by `POST /quotes`, the option chain route, and history ending "now" | High |
| Errors are not hidden | No | Empty chain, chain without prices, price 0, short history with HTTP 200 | High |
| Same strategy in paper, live, backtest | Rewrite: paper and replay share the engine | No live path. The named scalper's replay does not share fills or sizing | Medium |
| Order lifecycle with partial fills | v4: yes. Scalpers: always full fills | The apps need partial fills before live | Medium |
| Safety on disconnect | Partial | In v4, a depth-socket reconnect blocks **all** live orders, exits included | **Critical before live** |
| Daily loss limit | Realised loss, plus open risk at entry | Open positions are not marked against the limit | High |
| F&O backtest with real costs | No | v4 fees cover equities only. The rewrite has its own F&O charges | Medium |
| Metrics | 12 series besides HTTP | None for connections, subscriptions, budget, 429s or drops. `feed_gaps_total` counts mostly duplicates | High |

---

## 5. Root cause analysis

Each symptom from the brief, with its cause. The last column is the phase that fixes it (section 14).

| Symptom | Root cause | Evidence | Phase |
|---|---|---|---|
| **Streaming unstable** | (a) Dhan sockets drop on keepalive timeouts, in clusters. The clusters coincide with a UI reconnect loop that opened one stream 37,428 times in four hours, up to 513 a minute, which probably starved the gateway's event loop. The loop was fixed at 12:27 but old tabs probably kept it going until 14:16. (b) A recovery loop ran every 30 s when nothing was traded, 1,255 of 1,622 recoveries returned zero bars. The working tree already fixes this, uncommitted. (c) Six gateway starts during the day. | Measured; the starvation link is inferred | 1b, 3 |
| **Ticks missing** | The 8% silence comes from those drops. The gateway sends a gap message, but recovered bars are discarded and nothing refills ticks. | Measured, read | 3, 4 |
| **Ticks delayed** | The app-side hop is fast. True delay is unknown because the exchange time is dropped. | Measured | 4 |
| **Depth missing** | A quote-only client leaving stops depth for everyone. | Reproduced, matched to the live log | 1b |
| **Inconsistent subscription handling** | Depth and quote references share one count. Re-sent requests add references that are never released: six requests and one release left five. A failed subscribe also drops instruments the client already held. | Reproduced, read | 1b, 3 |
| **Duplicate subscriptions** | Not at the broker. Duplicates are inside the apps: two gateway sockets each, and future ticks copied onto the index. | Read, measured | 4 |
| **Excessive API calls** | Clients poll quotes every 5 s and depth every 15 s because the stream omits fields and dies silently. `POST /quotes` and the chain route bypass existing caches. | Measured, read | 4, 6 |
| **History rate limiting** | Background sync, UI history and live fallback all draw on one Upstox window with no priority. The command-line sync builds its own limiter for the same account. About 20 recoveries failed because the local budget was spent. | Measured, read | 6 |
| **Data does not reach components** | Per-instrument stale and gap events stay inside the gateway. Rejected instruments are ignored by the scalper. Health is read from the paper feed. | Read | 1b, 3 |
| **Poor recovery** | The apps reconnect without a stream id, so the gateway cannot resume and later removes the old stream, which triggers the depth defect. | Read, measured | 1b, 3 |
| **Wrong instrument (not in your list)** | Lookup by bare Dhan id, for orders, positions and depth. 370 of 545 RELIANCE contracts are affected; NIFTY, FINNIFTY and all 687 futures are not. | Reproduced | 2 |
| **Empty or wrong data with a success code (not in your list)** | Error bodies are parsed as results. Dhan chain failures fall back to a list without prices, 23 times in the log. | Reproduced, measured | 2 |

### Problems that matter only for live trading

These do no damage today because everything is paper. They block go-live.

| Problem | Effect | Evidence |
|---|---|---|
| Any reconnect of the depth socket moves the whole feed to "resynchronising", and the engine then rejects every order, exits included (`common/base.py` `set_reconnect_hook`, `engine.py` around line 1127) | You cannot close a position during a depth blip | Read |
| One rate-limit response on any Dhan order call blocks new orders **and cancels** for 130 s (`common/rate_table.py:18`) | You cannot cancel for two minutes | Read |
| A failed token refresh blocks every request for that broker for 120 s (Dhan) or 600 s (Upstox) | You cannot trade with a token that still works | Reported |
| One unknown security id makes the whole Dhan order book fail to load | Reconciliation stops | Reported |

---

## 6. Target architecture

### 6.1 Principles

1. **One owner per broker account.** Only the gateway opens broker sockets or calls broker REST. Everything else asks the gateway.
2. **Stream first, cache second, REST last.** A REST call for data that a healthy stream carries is a defect.
3. **Missing data is visible.** Every value has a time, a source and a quality. An error is never an empty list or a zero.
4. **Exits always work.** No feed state, rate limit or background job may block closing a position.
5. **One strategy implementation**, used for paper, replay and live.
6. **No new infrastructure without a measured need.** Each rejected option below has a trigger that would reopen it.

### 6.2 Target shape

```mermaid
flowchart TB
  subgraph Venue
    D[Dhan]
    U[Upstox]
  end
  subgraph GW[TradeX gateway, one process]
    A[Broker adapters. Ids always carry their segment]
    CM[Connection manager. Counts sockets per account, plans shards]
    SM[Subscription registry. One reference per client, instrument and channel]
    N[Normaliser. Event time, receive time, quality, duplicate filter]
    BUS[Event bus]
    BUD[Account budget. One limiter per broker account, with priority]
    SNAP[Snapshots and chain cache]
    INS[Instrument directory]
    ST[(Parquet lake, SQLite)]
    OUT[Stream and REST. Resume by stream id]
    OMS[OMS and risk. Live orders only]
  end
  subgraph APP[Scalper app, one process]
    MF[Market feed]
    ENG[Engine. Strategy, sizing, risk]
    EX[Execution port. Paper, replay, live]
    J[(Journal and tick tape)]
    UI[Browser. State changes only]
  end
  D <--> A
  U <--> A
  A <--> CM
  CM --- SM
  A --> N --> BUS --> OUT
  BUS --> SNAP --> OUT
  A <--> BUD
  BUD --- SNAP
  INS --- A
  ST --- OUT
  OUT -->|one socket, quotes and depth| MF --> ENG --> EX
  EX -.->|live, later phase| OMS --> BUD
  ENG --> J
  ENG --> UI
```

The boxes marked connection manager, normaliser and account budget are **changes to existing code**, not new services: `feed/service.py`, the broker stream backends, and `common/resilience.py`.

### 6.3 Options compared

**Overall shape**

| Option | For | Against | Verdict |
|---|---|---|---|
| **A. Keep the gateway as sole broker owner and repair it** | Multiplexing, failover, limits, master and OMS exist. Smallest change. One place counts sockets and quota. | Gateway stays a single point of failure | **Recommended** |
| B. Put broker clients in the TypeScript app | One process fewer on the path | Rebuilds two adapters, login, masters and limits. Two processes then compete for Dhan's five sockets and Upstox's two | Rejected |
| C. Split into services with a broker such as Redis or Kafka | Independent scaling and restart | More to run and more ways to fail, on one machine with about 51 ticks a second | Rejected |

**Moving ticks to the apps.** Latencies for the products not in use are general expectations, not measured here.

| Option | Latency | Reliability | Throughput | Operations | Cost | Verdict |
|---|---|---|---|---|---|---|
| **In-process bus and WebSocket** | Median 1 ms measured | One process. Resume buffer of 8,192 frames exists | 51 ticks/s average is far below any limit seen. The ceiling is not measured; phase 9 measures it | None added | None | **Keep** |
| Redis pub/sub or streams | About 1 ms more | Pub/sub loses messages for absent readers; streams keep them | Far above need | One more server | Low | Reopen when a **second gateway process or host** must share ticks |
| NATS | Similar to Redis | JetStream adds durability | Far above need | One more server | Low | Same trigger |
| Kafka | Higher, because it batches | Durable log | Far above need | Heavy | High | No foreseeable trigger |

**Storage**

| Option | For | Against | Verdict |
|---|---|---|---|
| **Parquet for bars, DuckDB to query, SQLite for orders and events, compressed files for tick tapes** | All in use now, no server | Single writer | **Keep** |
| TimescaleDB or ClickHouse | Concurrent writers, fast tick queries | A database server to run and back up | Reopen when two hosts must write, or tape queries take minutes |

**One gateway process or two.** The strongest case for a split is isolating the broker feed from UI load, because the reconnect loop probably stalled it. First limit reconnects per stream (phase 3), which is a few lines. If the phase 9 load test still shows keepalive timeouts under UI load, move the feed to its own process.

---

## 7. Broker abstraction specification

The interface exists: `BrokerAdapter` and the stream ports in `domain/src/tradex_domain/protocols.py`. It already covers connection, quotes, depth, history, option chain, orders, positions, holdings, funds, streaming and master refresh. **Do not build a second one.** Tighten this one with five rules.

**Rule 1. An id is always (segment, security id).** Every reverse lookup takes both. Calling the lookup with a bare id is removed for Dhan. Affected: `dhan/client.py:329` (orders), `:418` (positions), `dhan/ws_streams.py:594` (depth), `dhan/adapter.py:228` (registration).

**Rule 2. Limits are data.** `common/capabilities.py` gains the fields below. The connection manager and limiter read them; no other code holds a broker number.

| Field | Dhan | Upstox (basic plan) |
|---|---|---|
| Feed connections per account | 5, shared across processes | 2 (5 with Plus) |
| Instruments per feed connection, official | 5,000 | 2,000 full mode alone, 1,500 combined |
| Instruments per feed connection, used | 1,000 until a larger number is tested | 500 until a larger number is tested |
| Instruments per message | 100 | Not documented |
| Depth beyond 5 levels | 20 levels, 50 instruments per connection, NSE only. 200 levels, 1 instrument per connection | 30 levels, Plus only, 50 instruments |
| Change of mode in place | No; subscribe again | Yes (`change_mode`) |
| Keepalive | Server pings about every 10 s, closes after 4 misses | Handled by protocol ping |
| Option chain | 1 unique request per 3 s and 10 unique names per 8 s. Expiry and Greeks included | Prices, OI, IV and Greeks. **Not available for MCX** |
| Intraday history per request | 90 days, active contracts only | 1 month |
| Expired options | Rolling option endpoint, last 5 years | Plus only |
| Order placement | Needs a registered static IP | Standard login |

Dhan's documents do not say whether depth sockets count toward the same five. Until a test proves otherwise, assume they do.

**Rule 3. A result is data or an error, never a disguise.**

| Today | Required |
|---|---|
| Upstox error body → empty option chain | Raise the same rate-limit error every other call raises (`upstox/_marketdata.py:402`, and the same pattern at 564, 583 and 613) |
| Dhan chain fails → list of strikes without prices | Return it only with `source: "master"` and `priced: false`, or return an error |
| Missing quote row → price 0 | Leave the instrument out and list it in `missing` |
| History ends early → HTTP 200 | Keep `coverage.complete=false`; clients must treat it as a gap |

**Rule 4. Every broker passes the same contract tests.** One suite runs against Dhan, Upstox and Paper with recorded responses: subscribe and restore, segment-qualified ids, error mapping, 429 handling, partial data.

**Rule 5. Strategies never see a broker.** They see canonical ids and quality. Already true in the rewrite; keep it so with an import check.

---

## 8. Market data architecture

### 8.1 Connections

| Purpose | Plan | Why |
|---|---|---|
| Dhan quotes | 1 socket, up to 1,000 instruments | Current need is about 80. Seven underlyings with ATM ±4 strikes, both sides, is 126 option legs |
| Dhan depth | 1 socket per 50 instruments. The second opens only when the 51st instrument arrives | Official limit |
| Dhan orders | 1 socket, live mode only | |
| Spare | At least 1 slot free, so a reconnect never pushes out a healthy socket | Dhan drops the oldest socket above five |
| Upstox | 1 market socket when failover needs it, 1 portfolio socket in live mode | The basic plan allows two |

Connection rules: close before opening, count sockets per account in one place, refuse a sixth with a clear error, and expose the count as a metric. Instruments keep their connection when others join or leave.

### 8.2 Subscription manager

Extend `FeedRegistry`. It already holds reference counts and permanent boot references. Change the key.

| | Today | Target |
|---|---|---|
| Reference | Count per instrument, with depth counted on the side | Set of `(client, instrument, channel)`, where channel is quote or depth |
| Subscribe twice | Adds a reference | No change |
| Client leaves | Subtracts depth from every instrument | Removes only what that client held |
| Upstream action | On count | When the first reference appears or the last one goes |
| Depth stops or starts | Silent | Logged, counted, and sent to every client that holds depth |
| Partial failure | Drops everything in the request | Accepts what worked, names what did not |

Seven consumers of the NIFTY future then hold seven references and cause one broker subscription.

**When a limit is reached**, instruments are kept in this order: open positions, active signals, front futures, option legs being scanned, UI-only charts. The lowest class is refused first, with a message. The scalper's 40-entry depth list, which can evict a held position, goes away.

### 8.3 Canonical tick

Extend `Quote` and `Depth` in `domain/src/tradex_domain/market.py`, and add the same fields to the stream frame. All additions are optional, so existing clients keep working.

| Field | Meaning | Today |
|---|---|---|
| `instrument_id` | Canonical id, for example `NFO:NIFTY:20261229:FUT` | Present |
| `provider_ref` | Segment and security id at the source | Logged only |
| `event_time` | Exchange time. **Null when the broker sends none, never "now"** | `timestamp` defaults to now |
| `received_time` | Gateway receive time | Missing |
| `seq` | Per-stream sequence. A dropped frame leaves a hole | Drops leave no hole |
| `source` | Broker, and stream or REST | Provider only |
| `quality` | `live`, `stale`, `snapshot`, `estimated` | Missing |
| `ltp`, `bid`, `ask`, `volume`, `open_interest`, `prev_close`, `ohlc` | Prices | In the model, but volume, OI and previous close are missing from the frame |
| `depth`, `depth_levels` | Book, and how many levels are real | Level count missing |

Raw broker payloads are kept only by the tape recorder, in files that rotate daily. Dhan sends no time with depth, so its `event_time` stays null.

### 8.4 Distribution

- **Duplicates.** The normaliser drops a tick identical to the last one for that instrument, but still updates its "last heard" time. That removes about 36% of traffic.
- **Engines get every change. Browsers get the latest value.** The gateway merges by instrument for UI clients only. Merging changes volume-based features, so it must never apply to an engine.
- **One socket per app**, carrying quotes and depth, with a fixed stream id and resume from the last sequence. Both exist in the gateway; the apps do not use them.
- **Index and future stay separate.** The app stops copying future ticks onto the index. Where a strategy needs the future's volume, it asks for the future.
- **Browser state.** The app sends changes, with a full snapshot on connect. Today's 228 KB snapshots stop repeating.

### 8.5 Freshness and recovery

One global timeout cannot work: futures tick many times a second, while RELIANCE options have a 95th-percentile gap of about 42 seconds.

| Level | Rule | Action |
|---|---|---|
| Whole feed | No tick at all for 5 s in market hours (**target**) | Mark every quote stale. Reconnect at the existing 30 s limit |
| Instrument | Silent for longer than 3 times its own usual 95th-percentile gap (**target**) | Mark it stale, tell the clients that hold it, take one REST snapshot |
| Depth | Quotes arrive but the book has not changed for 10 s on a liquid future (**target**) | Mark depth stale, resubscribe that instrument only |
| Reconnect | Any | Restore subscriptions, take one batch snapshot, send a gap message with start and end, fill 1-minute bars from history |

Lost ticks cannot be recovered from either broker. The engine must therefore treat a gap as a gap: no new entries on that instrument until its features are valid again. Both apps already hold signals after a gap.

**Market hours** come from one calendar covering NSE and MCX, including holidays. Failover, staleness and recovery all use it.

**Failover** needs a minimum time on the backup before switching back, so the feed cannot flap as it did on 14 December (about 850 switches each way).

---

## 9. Instrument management specification

### 9.1 What works

The directory loads 230,057 Dhan and 142,208 Upstox rows into memory in about 7 seconds and answers with no broker call. Canonical ids carry exchange, underlying, expiry, strike and type. No instrument token is hardcoded in the apps. Checked live: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY and RELIANCE each return their three correct futures.

### 9.2 What must change

| Problem | Evidence | Rule |
|---|---|---|
| Dhan id without segment | Reproduced | Section 7, rule 1 |
| `CRUDEOIL`, `GOLD`, `GOLDM` and `SILVERM` resolve to an NSE commodity option, and return HTTP 200 with zero futures. `MCX:CRUDEOIL` works | Measured | A bare name that matches several instruments returns the candidates and an error. It never guesses |
| The Upstox master loads once and is never refreshed while the service runs. A failed Dhan refresh only raises a counter | Reported | Refresh both before 09:00 IST every trading day. Failure raises an alert and blocks new F&O entries, because expiries may be wrong |
| Expired contracts stay in chains | Reported | Filter by expiry against the exchange date |
| Lot size depends on which broker answers: `MCX:CRUDEOIL` is 1 on Dhan and 100 on Upstox | Reported | Orders use the lot and tick of the broker that executes. Both values are shown when they differ |
| Three fallback index ids in code disagree with the master: 26000, 26009 and 26037, where the master has 13, 25 and 27 (`dhan/adapter.py:46`). They are used only when the master has no index rows | Read | Remove them. A master without index rows is an error |
| Upstox tick size is dropped | Reported | Keep it |

### 9.3 Futures

`near`, `next` and `far` are computed from the live expiry list, never stored. The roll happens on a schedule: the app checks hourly (the rewrite does this now) and moves new entries to the next contract at a set time before expiry. An open position stays on its contract until it closes. The roll writes a journal event, so replay repeats it.

### 9.4 Options

1. Take the expiry list from the directory. Drop anything expired.
2. Take the reference price from the **future**, streamed. No REST call.
3. ATM is the nearest listed strike to that price. ITM and OTM follow from side and strike.
4. Subscribe ATM ±4 strikes, both sides, for prices. This replaces the 50-leg REST batch. Move the window when ATM moves by one strike, with one strike of tolerance so it does not flap.
5. Take OI, IV and Greeks from the chain cache, refreshed on the broker's schedule (Dhan: one chain per 3 s, so three indices need at least 18 s because each also asks for expiries; caching the expiry list halves that).
6. Reject a leg whose quote is stale, whose spread is too wide, or whose Greeks are older than a limit (**target** 60 s; the scalper accepts 4 minutes today).

FINNIFTY is missing from the scalper's universe. Adding it is one configuration line plus validation, because discovery already works.

---

## 10. Rate limit management design

### 10.1 One budget per broker account

The limiter in `common/resilience.py` is sound: token bucket, minimum spacing, rolling windows and cool-down. Two things change.

**Shared.** The limiter is keyed by broker and account, so every adapter instance in the process shares it. The command-line sync hands its job to the running gateway, which already has an in-process sync job. If the gateway is down, the command runs alone.

**Prioritised.** Each class may use only part of a window, so higher classes always find room.

| Class | Work | Share of each window (**target**) |
|---|---|---:|
| 1 | Cancels and exits | 100% |
| 2 | New orders and changes | 70% of the order window |
| 3 | Live data fallback: snapshot after a gap, stale leg | 100% of the data window |
| 4 | Option chain refresh, account and positions | 80% |
| 5 | History that a user is waiting for | 70% |
| 6 | Background sync and backfill | 50% |

This is a ceiling check inside the existing limiter. It needs no queue or scheduler. Your six request types map to these classes. Streaming uses no REST budget. The master uses class 4 before the market opens.

### 10.2 Broker policies

| Bucket | Official | Gateway setting | Change |
|---|---|---|---|
| Dhan orders | 10/s, 7,000/day | 10/s, 250/min, 1,000/h, 7,000/day. 130 s lock after a 429 | Shorter, growing lock (2, 4, 8… up to 30 s). Cancels may probe during a lock. Reads leave this bucket if Dhan counts them as non-trading |
| Dhan data | 5/s, 100,000/day | History 4/s | Add the daily count |
| Dhan quotes | 1/s, 1,000 instruments per request | 0.8/s | Merge waiting requests into one batch |
| Dhan option chain | 1 unique request per 3 s, and 10 names per 8 s | 1 per 3 s | Cache the expiry list for the day |
| Upstox standard | 50/s, 500/min, 2,000 per 30 min | 475/min and 1,900 per 30 min for quotes and history | Put the option chain and admin calls inside the same windows |
| Upstox orders | 10/s, 500/min, 2,000 per 30 min | Same | None |

### 10.3 Asking less

| Change | Effect |
|---|---|
| The option chain route uses `ChainService` | One broker call per underlying and expiry per 10 s, for any number of clients |
| `POST /quotes` reads the streamed snapshot first and asks the broker only for what is missing or old | Removes most of 15,200 calls |
| Stream frames carry volume, OI and previous close | The 5-second quote poller can go |
| Depth staleness is detected and repaired in the gateway | The 15-second depth poller can go |
| History ending "now" is split: closed bars from cache or lake, only the current bar from the stream | Repeated chart loads cost nothing |
| Identical requests in flight are merged | One call |

### 10.4 When a limit is hit anyway

- Honour the broker's `Retry-After`; it is discarded today.
- Retry reads with exponential delay and jitter, at most three attempts. Never retry an order whose outcome is unknown; look it up first. The gateway already does this.
- The breaker opens on broker failures only, never on the gateway's own refusals (fixed today).
- `/api/system/status` already shows a budget. Add used and remaining per window, by class, as metrics, with an alert at 80%.
- After a restart the Upstox 30-minute window is forgotten. There were six starts on 23 December, so save the counters in the runtime folder and load them at start.

---

## 11. Trading engine design

### 11.1 Where the strategy lives

| Option | For | Against | Verdict |
|---|---|---|---|
| **Keep it in TypeScript, in the rewrite** | Works now, has replay, one implementation | v4's OMS is reached over HTTP | **Recommended** |
| Port it to Python inside v4 | One language, direct OMS access | Two implementations during a long port, and every difference is a new bug | Reopen only after an edge is proven |
| Keep both | None | Two strategies drift apart | Rejected |

### 11.2 Layers

| Layer | Owns | Must not |
|---|---|---|
| Market feed | Latest tick, bars, quality | Decide anything |
| Strategy | Signals from data and a clock passed in | Import a broker, the gateway, files or the system clock |
| Sizing and risk | Quantity, exposure, loss limits, session limits | Know the broker |
| Execution port | Turning an intent into fills | Contain strategy rules |
| Position manager | Stops, targets, trailing, partial exits | Depend on one instrument's ticks alone |
| Journal | The only record of truth | Block an exit when a write fails |

The rewrite has these layers and ports (`src/shared/contracts/ports.ts`). Its `FillPort` returns "filled" or "rejected" for the whole quantity. Live needs a wider port:

```ts
interface ExecutionPort {
  submit(intent: OrderIntent): Promise<Ack>;      // intent.id is the idempotency key
  cancel(orderId: string): Promise<Ack>;
  onExecution(cb: (e: ExecutionEvent) => void): () => void;  // partial fills arrive here
  openOrders(): Promise<OrderState[]>;            // for reconciliation
  positions(): Promise<PositionState[]>;
}
```

It has three implementations: **paper** (today's fill model), **replay** (the same model on recorded data), and **live** (the gateway's order API, phase 7, gated). The strategy and risk code do not change between them.

### 11.3 Order lifecycle

`Created → RiskApproved → Submitted → Acknowledged → PartiallyFilled → Filled`, with exits to `Rejected`, `Cancelled`, `Expired` and `Unknown`. `Unknown` means the send timed out. It blocks new orders on that instrument, and the order is looked up by its id before anything is sent again. v4 already works this way (`OrderSubmissionUnknownError`).

### 11.4 Safety rules

1. **Exits are never blocked by feed state.** In v4 the feed gate applies only to orders that increase risk. A depth reconnect no longer marks the quote feed unready.
2. **A live position has a stop at the broker.** The app may be disconnected when the market moves. v4 has a bracket order path to reuse; if the broker rejects the stop, the position is closed.
3. **An exit needs a price, not a perfect one.** If the option leg is silent, use the last good quote, then an estimate from the future and delta, and label it.
4. **The daily loss limit counts open positions at market**, and is checked on a timer as well as at entry. Breaching it stops entries and closes positions.
5. **On feed loss with an open position:** stop entries at once, take REST snapshots with class 3 priority, and flatten after a set time (**target** 60 s).
6. **Reconcile** against the broker at start and every 30 s. Any difference stops new entries and raises an alert.
7. **A manual disarm survives a restart.**
8. Prices are rounded to the instrument's tick, and quantity is split at the exchange freeze limit.

v4's OMS enforces account limits as a second check. The app decides; the OMS can only refuse.

### 11.5 Gates before live orders

All of these, in order: the id fix (phase 2), the exit rule and order lock fixes (phases 3 and 6), token fallback, a static IP registered with Dhan, 20 sessions of paper trading through the live order path in dry-run, and **a measured edge**. The rewrite's audit asks for about 180 trades; it has 16.

---

## 12. Backtesting architecture

### 12.1 Design

```mermaid
flowchart LR
  T[(Tick tapes)] --> RP
  O[(Option and future minutes)] --> RP
  L[(Equity lake)] --> RP
  RP[Replay source. Orders by event time, owns the clock] --> MF[Same MarketFeed]
  MF --> E[Same engine, risk and sizing]
  E --> X[Same execution port, simulated]
  X --> P[Positions and costs]
  P --> R[Report]
  X --> E
```

Only the source, the clock and the execution port differ from live. The rewrite's recorder already saves ticks **and** every other engine input, and its replay feeds them back. Build on that.

### 12.2 Three levels of evidence

| Level | Data | Good for | Not good for |
|---|---|---|---|
| **1. Tick tape** | The rewrite's recordings, growing by one session a day | Order-flow signals, fills against real depth | Long history. A tape made while depth was dead is incomplete and must be marked so |
| **2. Minutes** | Dhan rolling options (5 years, ATM ±10, with IV, OI and spot), future bars | Direction, costs, expiry behaviour, regimes | Order-flow signals and intrabar order |
| **3. Underlying only** | Equity lake | Trend filters | Anything about option profit |

Every report states its level. A strategy built on order flow can only be proven at level 1, so **recording clean tapes is the most valuable thing to start now.** Every day with broken depth is lost evidence.

The Dhan rolling series follows the money, not a fixed strike. Rebuilding one contract's path from it must be tested before anyone relies on it. The endpoint returns one day per call: about 1,250 calls for each option series over five years, inside the 100,000 daily limit, run as class 6.

### 12.3 Preventing false results

| Risk | Rule |
|---|---|
| Look-ahead | The replay clock is the only clock. A bar is visible only after it closes. An order fills on data after the decision, plus a measured delay |
| Survivorship | Use the contracts and lot sizes listed on that date. Store the master daily; the gateway already writes a dated copy |
| Unrealistic fills | Fill against the recorded book, take only visible quantity, allow partial fills, no fill on a stale quote. When stop and target both fall in one bar, the stop wins |
| Costs | Brokerage, STT, exchange fees, GST, stamp duty and SEBI fee by date. The rewrite has F&O charges; v4 has none and refuses them. Keep one table, tested against a real contract note |
| Overfitting | Fixed split by date, walk-forward with a gap between training and test, the number of tried settings recorded, and one untouched final period |

### 12.4 Report

Trades, win rate, average R, profit factor, net profit after costs, maximum drawdown, Sharpe and Sortino from daily returns, exposure, slippage against the mid price, and results by playbook, instrument, hour and expiry distance. Include a confidence interval on average R: with 16 trades it will span zero, and the report should say so. v4 has tested metric functions; one shared fixture checks that both give the same numbers.

### 12.5 The parity check

Each night, replay the day's tape and compare its trades with the journal. Same decisions, or a listed reason for each difference. The rewrite has the comparison function (`diffRuns` in `src/backend/replay/report.ts`). This proves that paper and replay share logic.

---

## 13. Sequence diagrams (target)

### 13.1 Broker connection

```mermaid
sequenceDiagram
  participant S as Startup
  participant CM as Connection manager
  participant T as Token lifecycle
  participant B as Broker WS
  participant SM as Subscription registry
  participant C as Clients
  S->>CM: open quote feed
  CM->>CM: sockets in use below the account limit?
  CM->>T: get token
  T-->>CM: valid token, refreshed early if near expiry
  CM->>B: connect
  B-->>CM: open
  CM->>SM: what is subscribed?
  SM-->>CM: instruments by channel
  CM->>B: subscribe in batches of 100
  B-->>CM: first ticks
  CM->>C: status ready
  Note over CM,B: Connection drops
  CM->>C: gap started
  CM->>CM: close old socket, wait with jitter
  CM->>B: connect and restore
  CM->>C: gap closed, with its start and finish time
```

### 13.2 Instrument subscription

```mermaid
sequenceDiagram
  participant E as Engine client
  participant U as UI client
  participant SM as Subscription registry
  participant CM as Connection manager
  participant B as Broker WS
  E->>SM: NIFTY future, quote and depth
  SM->>SM: first quote and first depth reference
  SM->>CM: subscribe both channels
  CM->>B: subscribe
  SM-->>E: accepted
  U->>SM: NIFTY future, quote
  SM->>SM: second quote reference, nothing upstream
  SM-->>U: accepted, plus last snapshot
  U->>SM: disconnect
  SM->>SM: remove only the quote reference held by U
  Note over SM,B: Depth keeps running for the engine
  E->>SM: disconnect
  SM->>CM: last references gone
  CM->>B: unsubscribe where the broker supports it
```

### 13.3 Tick distribution

```mermaid
sequenceDiagram
  participant B as Broker WS
  participant A as Adapter
  participant N as Normaliser
  participant BUS as Event bus
  participant ST as Snapshot store
  participant EN as Engine
  participant UI as Browser
  B->>A: binary packet with segment and id
  A->>N: tick, exchange time, receive time
  alt same as the last tick
    N->>N: update last heard, stop
  else changed
    N->>BUS: canonical tick
    BUS->>ST: latest value
    BUS->>EN: every change, in order
    EN->>EN: features, signal, risk
    EN-->>UI: changed fields only
  end
```

### 13.4 Option selection

```mermaid
sequenceDiagram
  participant S as Strategy
  participant O as Option scanner
  participant D as Instrument directory
  participant F as Market feed
  participant C as Chain cache
  participant R as Broker REST
  S->>O: signal on NIFTY, buy side
  O->>D: valid expiries, strikes, lot, tick
  D-->>O: from memory
  O->>F: future price
  F-->>O: streamed price and age
  O->>O: ATM, then candidates on the call side
  O->>C: OI, IV and Greeks
  alt cached within limit
    C-->>O: cached chain
  else too old
    C->>R: one shared request
    R-->>C: chain
    C-->>O: fresh chain
  end
  O->>F: bid, ask and depth for candidates
  F-->>O: streamed quotes and ages
  O->>O: reject stale or wide, rank the rest
  O-->>S: contract, or no trade with a reason
```

### 13.5 Order execution

```mermaid
sequenceDiagram
  participant S as Strategy
  participant R as Risk
  participant J as Journal
  participant X as Execution port
  participant G as Gateway OMS
  participant B as Broker
  S->>R: signal
  R->>R: size, loss limit, exposure, session
  R->>J: intent with unique id
  R->>X: submit intent
  alt paper or replay
    X->>X: fill against the recorded or live book
    X-->>J: partial or full fill, with costs
  else live
    X->>G: order with intent id
    G->>G: account limits, duplicate check
    G->>B: place order and protective stop
    B-->>G: acknowledged
    G-->>X: fills as they happen
    X-->>J: each fill
    Note over X,G: On timeout the state is Unknown. Look it up, never resend
  end
  J->>S: position updated
```

### 13.6 Backtesting

```mermaid
sequenceDiagram
  participant U as User
  participant RP as Replay runner
  participant D as Tape or minute data
  participant E as Engine
  participant X as Simulated execution
  participant R as Report
  U->>RP: dates, strategy version, settings
  RP->>D: check coverage and depth quality
  D-->>RP: evidence level and gaps
  loop each event in time order
    RP->>E: advance clock, deliver event
    E->>X: intent
    X->>X: wait the modelled delay, fill on later data
    X-->>E: fill with slippage and costs
  end
  RP->>R: trades and equity
  R-->>U: metrics, evidence level, confidence interval
  R->>R: compare with the live journal for that day
```

---

## 14. Implementation roadmap

Phases follow your list. I made one change: **phase 1 ends with a short set of urgent fixes (1b)**, because depth loss destroys test evidence every day it continues.

**Paths.** `md/` is `market_data/src/tradex_market_data/`, `br/` is `brokers/src/tradex_brokers/`, `if/` is `interfaces/src/tradex_interfaces/`, `rt/` is `runtime/src/tradex_runtime/`, all in this repository. `rw/` is `src/` in the rewrite.

**Rules for every phase.** Write a failing test first. One concern per commit. Run the package's existing tests and the live check in section 15 before moving on. Wire changes only add fields. Rollback is a revert of the phase's commits plus a gateway restart, unless the phase says otherwise.

**Precondition.** The 17 uncommitted live-feed files overlap phases 1b, 3 and 4. Their author must commit or shelve them first.

```mermaid
flowchart LR
  P1b[1b Urgent fixes] --> P2[2 Broker interface]
  P1b --> P3[3 Connections]
  P2 --> P5[5 Instruments]
  P3 --> P4[4 Normalise and distribute]
  P4 --> P6[6 History and limits]
  P5 --> P6
  P4 --> P8[8 Backtest]
  P5 --> P8
  P6 --> P7[7 Live execution, gated]
  P8 --> P7
  P1b -.-> P9[9 Monitoring, grows with each phase]
  P7 --> P9
```

Phase 8 comes before phase 7, because it produces the evidence that decides whether phase 7 is worth doing.

### Phase 1 — Assessment

Done: this document. Exit: your approval and the decisions in section 19.

### Phase 1b — Stop the silent losses

| | |
|---|---|
| **Goal** | Depth survives other clients leaving. The gateway tells the truth about itself |
| **Components** | Subscription registry, stream route, health, metrics |
| **Files** | `md/feed/service.py`, `if/routes/stream.py`, `if/_helpers.py`, `rt/startup.py`, and in the rewrite `rw/backend/feed/FeedNormalizer.ts`, `rw/backend/feed/GatewayStreamClient.ts` |
| **New modules** | None |
| **Depends on** | The precondition above |
| **Tasks** | 1. Track which client holds depth, and release only that. 2. Log, count and broadcast every depth start and stop. 3. Read health from the data broker's feed. 4. Write a client name into the stream log lines, with a timestamp. 5. Add metrics for broker sockets, subscriptions by channel, and stream clients. 6. The app sends a fixed stream id and resumes by sequence |
| **Tests** | Two clients, one with depth: the other leaves, depth continues. The same after the 120 s grace period. Re-sent subscribe, one release, zero references. Health is not ready when the data feed is down and the paper feed is up |
| **Acceptance** | One full NSE session with at least ten client reconnects: 20-level book present for 99% or more of the time on the five futures (50% today). Every depth stop has a log line |
| **Risks** | Other clients may depend on the current leaked references to stay subscribed. Check with the new metric before and after |
| **Rollback** | Revert and restart |
| **Size** | Small |

### Phase 2 — Common broker interface

| | |
|---|---|
| **Goal** | The right instrument every time, and errors that look like errors |
| **Files** | `br/dhan/client.py`, `br/dhan/ws_streams.py`, `br/dhan/adapter.py`, `br/dhan/_orders.py`, `br/dhan/_marketdata.py`, `br/upstox/_marketdata.py`, `br/upstox/adapter.py`, `br/common/capabilities.py`, `rt/live_fill_bridge.py` |
| **New modules** | One shared contract test file in `brokers/tests/` |
| **Depends on** | 1b for the live check only |
| **Tasks** | 1. Look up by segment and id everywhere. 2. Remove the bare-id registration. 3. An unknown id in an order book row is reported and skipped, not fatal. 4. Validate the Upstox chain and expired-contract responses. 5. Mark price-less chains. 6. Leave out missing quotes instead of returning 0. 7. Move limits into capabilities. 8. Keep using a valid token when refresh fails |
| **Tests** | Today's master as a fixture sample: every NFO, MCX and NSE_COMM row maps back to itself. Orders, positions and depth resolve correctly for ids 121601 (an ONGC option) and 132639 (a RELIANCE option). A recorded 429 body raises an error |
| **Acceptance** | 0 of 90,247 NFO rows resolve wrongly (16,020 today). The contract suite passes for all three brokers |
| **Risks** | Something may rely on the bare id. Removal makes that fail loudly in tests instead of booking the wrong contract |
| **Rollback** | Revert. No stored data changes |
| **Size** | Medium |

### Phase 3 — Connection manager and multiplexing

| | |
|---|---|
| **Goal** | Known socket count, isolated failures, stable recovery |
| **Files** | `md/feed/service.py`, `md/feed/monitor.py`, `md/feed/readiness.py`, `md/feed/recovery.py`, `br/common/base.py`, `br/common/ws_reconnect.py`, `br/dhan/ws_streams.py`, `br/upstox/ws_streams.py`, `if/routes/stream.py`, `if/routes/stream_registry.py`, `execution/src/tradex_execution/engine.py` |
| **New modules** | `md/feed/connections.py`: socket count per account and the depth partitioner. Nothing else |
| **Depends on** | 1b, and the limits from phase 2 |
| **Tasks** | 1. References by client, instrument and channel; subscribing twice changes nothing. 2. Count sockets per account, close before open, refuse a sixth. 3. Split depth at 50 instruments. 4. Separate quote and depth readiness, so a depth reconnect no longer marks the feed unready. 5. The order gate never blocks an exit. 6. Per-instrument stale and gap messages to clients. 7. One exchange calendar for failover, staleness and recovery. 8. Failover in live mode, with a minimum dwell time. 9. Limit reconnects per stream id. 10. Partial success for subscribe |
| **Tests** | Simulated socket: drop during subscribe, drop during restore, depth-only drop, 51 depth instruments, two clients interleaving. Exit order accepted while depth resynchronises. MCX evening outage fails over |
| **Acceptance** | Socket metric equals the operating system's count. After a forced disconnect, all subscriptions are back within 10 s (**target**). Whole-feed silence below 1% of a session (8% today, **target**) |
| **Risks** | The most delicate phase. The engine change affects live safety and needs a second reviewer |
| **Rollback** | Commit the reference change, the depth split and the readiness split separately, so each can be reverted alone |
| **Size** | Large |

### Phase 4 — Normalisation and distribution

| | |
|---|---|
| **Goal** | Each tick carries its own truth, and nothing repeats it |
| **Files** | `domain/src/tradex_domain/market.py`, `br/dhan/tick_parser.py`, `br/dhan/client.py`, `br/upstox/client.py`, `br/common/ws_shared.py`, `md/feed/integrity.py`, `if/routes/stream.py`, `if/routes/stream_serializer.py`, and in the rewrite `rw/backend/feed/*`, `rw/backend/composition/stateBroadcast.ts` |
| **New modules** | None |
| **Depends on** | 3 |
| **Tasks** | 1. Add event time, receive time, quality, source and level count. 2. Stop replacing a missing time with "now". 3. Add volume, OI and previous close to the frame. 4. Drop identical ticks. 5. Leave a hole in the sequence when a frame is dropped. 6. Merge for UI clients only. 7. One socket per app. 8. Remove the three pollers, one at a time, each after its stream replacement has run for a session. 9. Send state changes to the browser |
| **Tests** | Replay the 23 December tape with and without duplicates: same decisions, or each difference explained. A frozen price turns stale. Old clients accept new frames |
| **Acceptance** | Identical repeats below 1% (36% today). Quote and depth REST calls from the app down by 90% or more. Browser traffic below 5 MB a minute (92 today, **target**). Exchange-to-engine latency reported at p50 and p99 for the first time |
| **Risks** | Features that count ticks may have been tuned on duplicates. The replay test decides, before the filter goes live |
| **Rollback** | The duplicate filter and each poller removal have a switch until one week passes, then the switch is deleted |
| **Size** | Large |

### Phase 5 — Instruments and F&O

| | |
|---|---|
| **Goal** | Correct contracts, always current |
| **Files** | `br/common/base.py`, `br/common/instrument_loader.py`, `br/common/instruments.py`, `domain/src/tradex_domain/wire.py`, `br/dhan/adapter.py`, `md/directory.py`, `rt/master_lifecycle.py`, `rt/startup.py`, `if/routes/market_data.py`, and in the rewrite `rw/backend/broker/OptionsScanner.ts`, `rw/backend/broker/Contracts.ts` |
| **New modules** | None |
| **Depends on** | 2 |
| **Tasks** | 1. Ambiguous names return candidates. 2. Refresh both masters before 09:00 IST, alert on failure. 3. Filter expired contracts. 4. Near, next and far labels. 5. Lot and tick by executing broker. 6. Remove the three index ids. 7. Stream option candidates instead of polling. 8. Optional: add FINNIFTY |
| **Tests** | Bare `CRUDEOIL` never returns an option. Rolling across a real expiry date with a fixed clock. Chain on expiry day after close |
| **Acceptance** | Both masters dated today by 09:00 on five trading days in a row. No expired contract in any chain |
| **Risks** | Clients that send bare commodity names will get an error instead of an empty list. The rewrite sends `MCX:` names; check the UI |
| **Rollback** | Revert |
| **Size** | Medium |

### Phase 6 — History and rate limits

| | |
|---|---|
| **Goal** | Background work can never starve live data or orders |
| **Files** | `br/common/resilience.py`, `br/common/rate_table.py`, `br/common/provider_client.py`, `md/quotes.py`, `md/history.py`, `md/live_sync.py`, `if/routes/surface.py`, `if/routes/market_data.py`, `if/cli.py`, `if/cli_lake.py`, `rt/live.py` |
| **New modules** | None |
| **Depends on** | 4 and 5 |
| **Tasks** | 1. One limiter per account in the process. 2. Class ceilings. 3. Graded order lock, cancels may probe. 4. `ChainService` behind the chain route. 5. Snapshot first in `POST /quotes`. 6. Split history at the last closed bar. 7. Honour `Retry-After`. 8. Command-line sync hands over to the running gateway. 9. Save window counters across restarts. 10. Budget metrics |
| **Tests** | Background history at full load: a class 3 request waits less than 1 s, and a cancel is never refused. Ten equal chain requests make one broker call. A limiter refusal does not open the breaker |
| **Acceptance** | A full session with sync running: zero live requests refused by the local budget, zero broker 429s |
| **Risks** | A ceiling set too low slows the evening backfill. The ceilings apply only in market hours |
| **Rollback** | Ceilings at 100% restore today's behaviour |
| **Size** | Large |

### Phase 7 — Trading engine, risk and live execution (gated)

| | |
|---|---|
| **Goal** | The same strategy can trade live, safely |
| **Files** | `rw/shared/contracts/ports.ts`, `rw/backend/execution/*`, `rw/backend/engine/{PositionManager,RiskManager,SizingAndRouting}.ts`, `execution/src/tradex_execution/engine.py`, `if/routes/` order routes |
| **New modules** | `rw/backend/execution/GatewayExecution.ts`, only after the gates in section 11.5 |
| **Depends on** | 2, 3, 6 and 8 |
| **Tasks** | Paper first: 1. Partial fills in the port and the journal. 2. Loss limit on open positions. 3. Exit pricing when a leg is silent. 4. Tick rounding and order splitting. Then live, after the gates: 5. Gateway execution in dry-run. 6. Broker-side stops. 7. Reconciliation. 8. One lot, one instrument. Before task 5, also close the findings that the rewrite's audit still lists as open (11–13 and 15–20), such as trading contracts right up to expiry |
| **Tests** | Partial fill then cancel. Timeout then lookup finds the order. Restart with an open position. Feed loss with an open position. Duplicate intent sent twice places one order |
| **Acceptance** | 20 dry-run sessions with no unexplained difference between intended and simulated orders. A written kill-switch drill |
| **Risks** | Real money. Every step needs your explicit approval |
| **Rollback** | Configuration returns to paper. Open positions are closed by hand from the broker's app |
| **Size** | Large |

### Phase 8 — Unified backtest and replay

| | |
|---|---|
| **Goal** | Know whether the strategy has an edge |
| **Files** | `rw/backend/replay/*`, `rw/shared/domain/charges.ts`, `md/derivatives.py`, `br/dhan/` for the rolling option call, `execution/src/tradex_execution/fees.py` |
| **New modules** | One minute-data source in `rw/backend/replay/`, one backfill command for derivatives |
| **Depends on** | 1b for clean tapes, 4 for times, 5 for contracts |
| **Tasks** | 1. Mark each tape with coverage and depth quality. 2. Nightly parity check. 3. Fill delay and partial fills from the book. 4. Full report with confidence interval. 5. Date splits and walk-forward. 6. Import Dhan minute options and test the strike rebuild. 7. One fee table checked against a contract note |
| **Tests** | A strategy that peeks one bar ahead must fail the look-ahead test. A known trade list gives known metrics, equal to v4's |
| **Acceptance** | Parity on five sessions in a row. A report at evidence level 1 with enough trades to judge (about 180), or a plain statement that there are not enough yet |
| **Risks** | The answer may be that there is no edge. That is a useful result and it stops phase 7 |
| **Rollback** | Offline only. Nothing to roll back |
| **Size** | Large |

### Phase 9 — Monitoring and hardening

| | |
|---|---|
| **Goal** | You hear about a problem before the strategy does |
| **Files** | `if/fastapi_app.py`, `md/feed/integrity.py`, `deploy/`, runbooks in `docs/` |
| **New modules** | None. The metrics endpoint exists |
| **Depends on** | Runs alongside every phase, and closes last |
| **Tasks** | 1. Complete the metric list below. 2. Split `feed_gaps_total` by kind. 3. Alerts. 4. Log rotation, with a time on every line (the log is over 66 MB). 5. One trace id from tick to order. 6. Load test with twice the instruments and a reconnect storm. 7. Failure drills |
| **Tests** | Each alert fires in a drill |
| **Acceptance** | Ten sessions meeting every target in section 16 |
| **Risks** | Too many alerts. Start with six |
| **Rollback** | Revert |
| **Size** | Medium |

**Metrics to add:** sockets by broker and purpose, subscriptions by channel, ticks per second, duplicates and drops, age by instrument class, exchange-to-gateway and gateway-to-engine latency, reconnects by cause, budget used by broker, bucket and class, 429s, breaker state, depth starts and stops, stream clients, master date, order acknowledgement time, reconciliation differences, open profit and loss.

**First six alerts:** whole feed silent for 10 s, depth stale while a position is open, budget above 80%, master not from today at 09:00, reconciliation difference, loss limit at 70%.

---

## 15. Test strategy

| Level | What | Where |
|---|---|---|
| Unit | Reference counts, limiter classes, id lookup, ATM selection, fees, fill rules | Existing pytest and Vitest suites |
| Contract | One suite against Dhan, Upstox and Paper with recorded responses. Frame schema shared between gateway and app | `brokers/tests/`, `interfaces/tests/`, the rewrite's `tests/` |
| Simulated broker | A local WebSocket that drops, delays, repeats and reorders. It must run without network | Gateway tests |
| Replay | The 23 December tape as the standard regression. Every feature change states whether decisions changed | The rewrite |
| Load | Twice today's instruments, five clients, 500 reconnects a minute | Phase 9 |
| Failure drills | Kill the socket, expire the token, return 429, restart with a position, fill the disk, change the clock | Paper mode, outside market hours first |
| Live check | One paper session per phase, with the numbers in this document measured again | Manual, with a script |

Three rules follow from what went wrong here:

1. **Test the wired system, not only the class.** The cache, the recorder and the recovery handler all pass their own tests, and none of them is connected.
2. **Run v4 tests in the main checkout.** The virtual environment always imports from there, so tests in a git worktree check the wrong code (see `CLAUDE.md`).
3. **Compare like with like.** Re-measure on a full session. A quiet afternoon proves nothing.

---

## 16. Production readiness checklist

| # | Condition | Target | Today |
|---|---|---|---|
| 1 | Whole-feed silence in a session | Below 1% | 8% |
| 2 | 20-level book present on subscribed futures | 99% | 50% |
| 3 | Identical repeated ticks | Below 1% | 36% |
| 4 | Exchange-to-engine latency, p99 | Measured, then agreed | Unknown |
| 5 | Sockets per account counted and limited | Yes | No |
| 6 | F&O ids that resolve wrongly | 0 | 16,020 |
| 7 | Broker 429s in a session | 0 | 22 HTTP 429 answers from the gateway in one run |
| 8 | Live requests refused by the local budget | 0 | About 20 recoveries failed this way |
| 9 | Health reflects the feed in use | Yes | No |
| 10 | Errors never returned as data | Yes | No |
| 11 | Masters refreshed daily, with an alert | Both brokers | Dhan only, no alert |
| 12 | Exits work during any feed state | Yes | No (v4 live mode) |
| 13 | Cancels work after a rate-limit response | Yes | No (130 s lock) |
| 14 | Stop at the broker for each live position | Yes | Not built for the apps |
| 15 | Loss limit counts open positions | Yes | No |
| 16 | Positions reconcile after a restart | Yes | v4 only |
| 17 | Partial fills handled | Yes | v4 only |
| 18 | Replay matches the live journal | 5 sessions in a row | Not yet run |
| 19 | Strategy edge after costs | Confidence interval above zero | 16 trades, −₹98,885 |
| 20 | MCX holiday calendar for 2027 | Loaded | Not published when checked. The rewrite takes no MCX entries from 1 January until it is added |
| 21 | Static IP registered with Dhan for orders | Yes | Not checked |
| 22 | Alerts, log rotation, runbook, kill-switch drill | Done | No |
| 23 | Automatic restart of the gateway | Yes | Yes (launchd) |

---

## 17. How this fits the plans you already have

| Document | Relation |
|---|---|
| Gateway live-feed review, 9 December | Same direction: explicit feed states, socket budget, one table of timeouts. It reviewed the `tradex_gateway` package, which no longer exists. This review re-checks its points against the current code |
| `docs/specs/0008` and `0009` | This review keeps their rule: no new engine, queue or service. It covers the "gateway lane" tasks T35–T40, which need new file paths for the same reason. The task about teardown references looks done in the working tree. The depth count is a separate defect that neither spec lists |
| Live quote and catch-up stability plan, 23 December | Mostly committed today. It fixed the reconnect loop and the breaker. It left open the quote budget reservation and remembering the budget across restarts. Phase 6 covers both |
| Zero-drift execution and backtest parity plans | They cover v4's own strategies. Phases 7 and 8 here cover the scalper's |

---

## 18. What I could not establish

- **Exchange-to-gateway latency.** The time is dropped, and the stream refused my client.
- **Whether Dhan's depth sockets share the limit of five.** The documents don't say. Test it with one extra socket outside market hours.
- **Which client opened the streams after 14:15 on 23 December**, and why depth survived them.
- **Whether your Upstox account has Plus.** It changes the connection, depth and expired-data limits.
- **Requests per client.** The log does not name them.
- **Whether features behave the same with 5 and 20 levels.** Average book imbalance on the RELIANCE future was 0.23 with 5 levels and 0.11 with 20, so switching mid-session may change signals.
- **Why bare `CRUDEOIL` and `GOLD` map to an NSE option.** Probably the last row loaded wins.
- I ran no test suite. Test counts for the rewrite, and "fixed" claims not marked **read**, come from its own audit.
- One day of ticks from one client is a small sample. 23 December also had six gateway starts and active development.

---

## 19. Decisions needed

| # | Decision | My recommendation |
|---|---|---|
| 1 | Approve the target architecture: one gateway, repaired in place, no new infrastructure | Approve |
| 2 | Which app gets the client-side work | The rewrite. It is what runs, and it already has replay, retries and the exit fixes |
| 3 | Who commits the 17 modified live-feed files, and when | Their author, before phase 1b starts |
| 4 | Backtest before live execution | Yes. Phase 8 before phase 7 |
| 5 | Upstox Plus | Not now. Revisit if Dhan's 20-level depth stays unreliable after phase 3 |

---

## Sources

Broker limits, read on 23 December 2026:

- [Dhan rate limits](https://docs.dhanhq.co/api/v2/rate-limits) · [Dhan documentation export](https://docs.dhanhq.co/docs-export.md) · [Dhan live market feed](https://dhanhq.co/docs/v2/live-market-feed/) · [Dhan full market depth](https://dhanhq.co/docs/v2/full-market-depth/) · [Dhan live feed reference](https://github.com/dhan-oss/dhanhq-skills/blob/main/skills/dhanhq/references/live-feed.md)
- [Upstox rate limiting](https://upstox.com/developer/api-documentation/rate-limiting/) · [Upstox market data feed V3](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) · [Upstox historical candles V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) · [Upstox put/call option chain](https://upstox.com/developer/api-documentation/get-pc-option-chain/) · [Upstox expired candles](https://upstox.com/developer/api-documentation/get-expired-historical-candle-data/)

Internal evidence: gateway log 22–23 December, the rewrite's recording of 23 December, today's cached Dhan master, and offline runs of the real v4 classes.
