# TradeX Core: design for a clean rebuild

Date: 25 December 2026. Status: Proposed, waiting for the owner's review.

## 1. What we are building

A new, small trading app in its own folder. It does one job well: help one person run the Intraday Edge routine on NSE stocks, place protected trades, and keep an honest journal.

The current app (v4, about 127,000 lines of Python) stays as it is. Nobody edits it, imports from it, or restarts it. It keeps running on port 8000 while the new app is built. We only read it for rules and copy data out of it.

**Done means:** on a market day you can open the new app, check the market, screen the Nifty 500, bring stocks through the five gates, size a trade, confirm it on paper with a stop and a target, watch it close, and see it in the journal. The numbers agree with the old app or the difference is explained.

### In release 1

1. Market data: history from the lake, daily sync, live prices.
2. Dhan for data, paper for orders. The Dhan order code is built and tested but switched off.
3. One order path with risk checks, kill switch, durable order record and reconciliation.
4. Portfolio and positions.
5. Intraday Edge, complete.
6. Workspace: watchlist, chart, order ticket.
7. Dashboard and Safety pages.

### Left out from the start

Brain Lab, Options Lab, agent chat and MCP, Backtesting Lab and automated strategies, Compare, Correlation, Reports, Research pages, Upstox, a live tick stream, our own Rust code, more than one user.

Left out does not mean forgotten. Section 4 shows where each of these fits later, so release 1 does not block them.

## 2. Problems we are not taking with us

| Old problem | What the new app does |
|---|---|
| 17 Python packages and an install that always imports the main checkout | One package, `tradex`. Each worktree has its own `.venv`. |
| Slow broker calls froze the whole server | Every route handler is a plain `def`, so FastAPI runs it in a thread. A test fails if someone adds `async def`. |
| A timeout was reported as "refused" | A timeout means UNKNOWN. The order is looked up before anything else happens. |
| Several ways to place an order | One function, `OrderService.place_bracket`. Pages, desk and paper all use it. |
| Tests wrote into real runtime data | Every test gets a temp folder. The app refuses to start in a test without one. |
| Huge files and rules nobody enforced | 400 lines per file, complexity 10 per function, layer rules, all in one `check.sh`. |
| Measured values guessed when missing | Missing is `null` on the wire and a dash on screen. Gates fail closed on it. |
| Documents that went stale | One short `CLAUDE.md`, one design, one plan. The API contract is generated from code. |

## 3. Folder and libraries

New folder: `/Users/apple/Downloads/tradex-core`, with its own git repository. It sits outside v4 so workers do not pick up v4's instructions, hooks or virtual environment.

**Backend:** Python 3.13 with `uv`; FastAPI and Pydantic; SQLite from the standard library; Polars over Parquet; the official `dhanhq` SDK 2.3.0; `pyotp`, `tenacity`, `structlog`, `httpx2`; pytest, hypothesis, ruff, mypy and import-linter.

**Python and Rust:** Polars and Pydantic are Rust inside. That gives us the speed without a second language to build and debug. We would only write our own Rust if a measured step were too slow.

**Frontend:** React 19, Vite, TypeScript 5.9, Tailwind 4, shadcn/ui, TanStack Query and Table, react-router, `lightweight-charts` for every chart. TypeScript types are generated from the backend, so the two sides cannot drift apart. Vitest and Playwright for tests.

### Core infra: what we use, and what we checked

Core infra is everything the trading rules stand on. The rule is: Python's own library first, a well known library second, our own code last. We tried these on 25 December 2026 in a throwaway folder, before writing any app code.

| Need | We use | What the check showed |
|---|---|---|
| Web server and API | FastAPI, Uvicorn, Pydantic | A route that waits 2 seconds does not hold up `/health` when handlers are plain `def`. Foreign Host and Origin are refused. |
| Settings and secrets | `pydantic-settings` | Secrets stay hidden when printed. A missing limit is `None`, not a guess. |
| Durable state | `sqlite3` (Python's own), WAL mode | Two threads wrote 100 rows with no lost update. A failed write leaves nothing behind. |
| Only one server at a time | `fcntl.flock` (Python's own) | A second process is refused. The lock is freed when the first one is killed. |
| Background work | `threading` (Python's own) | One poller thread. No job queue needed. |
| Command line | `argparse` (Python's own) | Three commands: `serve`, `doctor`, `sync`. Not tried, it is plain Python. |
| Price history | Polars over Parquet | 20 day average volume for all 511 symbols in 1.4 seconds. One month of 1 minute bars for all of them in 0.2 seconds. |
| Broker | `dhanhq` SDK | It hides timeouts. Replacing its one request method fixes that (section 5). |
| Retry and logs | `tenacity`, `structlog` | Installed only. |
| News fetch and test client | `httpx2` | The current FastAPI test client asks for it. It works with warnings turned into errors. |
| Layer rules | `import-linter` | Clean code passes and a wrong import is caught. |
| Frontend types | `openapi-typescript` | A wrong field type fails the build. |

Three choices changed because of these checks:

* **DuckDB is out.** Polars gave the same answers in about the same time (1.36 seconds against 1.12). One library is enough. It can come back with a research module.
* **TypeScript stays on 5.9.** The type generator does not accept version 7 yet.
* **Pages load when you open them.** All pages in one file passed the size where Vite warns.

All the backend libraries install together, and so do all the frontend ones. Not tried yet: shadcn/ui, Playwright browsers, and any real call to Dhan.

## 4. How it fits together

```
browser ──HTTP──> api ──> edge ──> orders ──> market ──> broker ──> core
                                                          │
                                              Dhan (data)  paper (orders)
```

Imports only go left to right. `import-linter` checks it. We build in the opposite direction, from `core` up, so every layer stands on something that already works.

| Layer | Owns |
|---|---|
| `core` | settings, shared models, IST clock and holidays, rounding, fees, SQLite, lock file, logs, errors |
| `broker` | the two broker interfaces, Dhan, paper, a sample data source for tests |
| `market` | instruments, universe, lake, sync, indicators, quote poller, charts |
| `orders` | order record, risk checks, kill switch, order service, reconciliation, portfolio |
| `edge` | gates, sizing, evidence, screener, news, desk state, proposals, journal |
| `api` | routes and startup, no rules of its own |

One server process on `127.0.0.1:8200`. A lock file stops a second copy from starting, because two copies would both poll and both trade. In production the backend also serves the built frontend. Requests with a foreign Host or Origin are refused, because there is no login.

### The full app on the same layers

This is where every later module goes. Nothing here needs a new base. A later module either adds to a layer or sits beside `edge`.

```
top       api routes, pages          + websocket, agent chat, MCP
modules   edge                       + backtest, strategies, research, options, brain
          ------------------------------------------------------------
orders    one order path             + option and multi leg orders
market    quotes, lake, charts       + tick stream, option chain, more indicators
broker    Dhan, paper, sample        + Dhan tick stream, Upstox
core      settings, clock, money, SQLite, lock, logs, errors
```

| After release 1, in this order | Where it goes | What it needs first |
|---|---|---|
| 1 Live tick stream | `broker` source, feeds the same `QuoteBook`; websocket route in `api` | release 1 |
| 2 Backtesting | new module `backtest`, beside `edge` | lake, indicators, fees |
| 3 Automated strategies | new module `strategies`, sends through `OrderService.place_bracket` | backtest, tick stream |
| 4 Research and reports (compare, correlation, season patterns) | new module `research` | lake |
| 5 Options | option chain in `market`, option orders in `orders`, new module `options` | tick stream |
| 6 Brain | new module `brain` | backtest |
| 7 Agent chat and MCP | another front door beside `api`, calling the same services | the modules it talks about |
| Any time | Upstox in `broker` | only if Dhan's data limits hurt |

Two rules keep this clean. Modules do not import each other, except `strategies` and `brain`, which may use `backtest`. And every module sends orders through the one order path, so the kill switch and risk checks always apply.

Each of these gets its own short design and plan when you want it. The Dhan SDK already has calls for tick data, option chains and margins. `scipy`, `statsmodels`, `mcp` and `anthropic` can be installed next to our set (we checked the versions, we did not use them).

**NautilusTrader** (open source trading engine, Rust inside, used from Python) is not used in release 1. It is the first thing to try when we design backtesting, module 2. We checked it on 25 December 2026. Version 1.231.0 installs next to our set, and ran 90,438 one minute bars with 241 bracket trades in 3.2 seconds. What stops us using it as the base:

* It has no official Dhan, Upstox or Zerodha connection, so we would write and maintain the Dhan one.
* It has no pages, screener or desk. Its makers say dashboards are out of scope.
* It brings its own order, risk and position system. We keep one order path, which is `OrderService`.
* Version 2 is still a release candidate and changes the Python interface. We wait for the stable version 2 before we build on it.

If we use it later, it stays inside `backtest` and no other module imports it.

### Live prices

There is no websocket in release 1. One background thread asks Dhan for quotes. One request can cover up to 1,000 instruments and returns price, day range, volume, book and circuit limits.

* Watched symbols (watchlist, candidates, positions, NIFTY, BANKNIFTY): about every 2.5 seconds.
* The whole Nifty 500 plus the watched symbols: about every 30 seconds. This one snapshot feeds the screener and the heatmap.
* Market closed: every 5 minutes.

The browser asks our own server every 2 seconds. Prices are therefore 2 to 5 seconds old. That is fine for a desk run by hand and too slow for scalping. A tick stream can be added later behind the same `QuoteBook`.

### Lake

We copy the lake (4.7 GB) with an instant APFS clone. The new app only writes to its own copy, with the same columns and folders. Timestamps are IST without a timezone. Daily sync uses Dhan only. Today's bars are not in the lake yet, so charts and evidence ask Dhan for them, at most once a minute per symbol, and join them to the lake. If Dhan fails, you see the lake's bars marked stale. The 52 week high and low come from the lake. Dhan's 1 minute history stops at 15:14, so a full session is 360 bars, 09:15 to 15:14.

The old files are not all alike. Files from before December 2026 lack the `provisional` and `source` columns, and in December those columns are empty in most files and filled in 11. A plain read of the mix fails. The new reader uses one fixed list of columns and skips the bars marked provisional (142 today, in the 10 indices and GOLDBEES). We ran it on November and December for all 511 symbols and it works.

### Storage

One SQLite file holds orders, order events, paper fills, desk state, journal, proposals, news and sync notes. Money is rounded only through two helpers.

## 5. Orders and safety

These rules matter more than any feature.

1. **Every entry is a bracket.** A stop and a target are required. There is no way to send a naked entry. The entry is a limit order at the planned price, so you never pay more than the size was worked out on.
2. **Write first, send second.** The order is saved with its key before the broker is called. The same key never sends twice.
3. **Three outcomes, never mixed up:** accepted, refused (with the broker's own words), or unknown. Timeouts, dropped connections and server errors are unknown. Unknown turns the kill switch on, and the app looks the order up by its key until it knows.
4. **A restart is an unknown.** An order saved but not confirmed when the app stopped is looked up at startup, never sent again.
5. **The kill switch blocks new entries only.** Cancel and exit always work.
6. **Exit is safe.** Cancel the remaining legs, wait for that to be confirmed, then send a market order that can only reduce the position. The exit is saved before it is sent, looked up by its own key like an entry, and never sent twice, not even from a second tab or after a restart. If any of that fails, the position shows as UNPROTECTED in red on every page. So does any position whose stop or target is missing at the broker.
7. **A part fill is a position.** If only some of the quantity filled, it is protected, counted and exited like a full one.
8. **Fresh price or no trade.** A price older than 60 seconds refuses the order.
9. **No built in limits.** If a risk limit is missing from the settings, the app refuses to trade and says which one.
10. **In live mode the kill switch is on after every start.** You turn it off by hand.

Order states: `SENDING`, `OPEN`, `FILLED` (position on, stop and target working), `CLOSED`, `CANCELLED`, `REFUSED`, `UNKNOWN`, `NOT_PLACED` (looked up and the broker never had it).

Risk checks, each with a named reason: kill switch, market closed, missing limits, order value, position value, daily loss (closed plus open), orders per minute, stale price, stop or target on the wrong side, quantity below 1, symbol already has an order or position, price off tick, price outside circuit limits. Starting values, taken from the old README: order value ₹1,00,000, position value ₹5,00,000, daily loss ₹5,000, 10 orders per minute.

**Paper trading** fills only on real quotes. A buy fills at the ask and a sell at the bid when the book is known, otherwise at the last price. A stop fills at the worse of the trigger and the last price. A target fills at its price. Paper positions survive a restart and are squared off on the first quote at or after 15:15. One left over from the day before is squared off on the next morning's first quote.

**The Dhan SDK hides errors.** It turns every failure into a normal looking reply. Our client replaces that one method so timeouts and refusals stay different things. This gets its own tests and a review by the stronger model.

**Both apps share one Dhan account.** They share its rate limits and possibly its login. So the new app stays on paper until the old one is stopped, and syncs at a different time of day.

## 6. Intraday Edge

The framework text (`2026-12-18-intraday-edge-framework-source.md`) is the rule book. Spec 0006 wins where it is stricter. All rules run on the server. The browser only shows results.

**The five gates.** A stock needs all five to be proposed.

| Gate | Passes when |
|---|---|
| 1 Liquidity | average daily volume at least 1,00,000; spread at most 0.25%; best bid holds at least 3 times the planned quantity; no order book means it does not pass |
| 2 Volatility | ATR(14) between 0.35% and 2.5% of price on 15m, or 1.0% and 5.5% on daily |
| 3 Restrictions | not circuit prone, not trade to trade, not low free float; a fall of 15% or more needs the corporate action box ticked |
| 4 Catalyst | a real catalyst with a stored news item (headline, publisher, time, link) published after the prior close, whose headline names the stock, its company or its industry, and your tick that the news is new and not already in the price |
| 5 Technical | clear of VWAP, opening range broken with volume, stronger or weaker than NIFTY by 0.65%, **and all three agree with the trade side** |

Four of these are changes from the old app, so please check them:

* **Circuit prone is measured** from the broker's limits: a band of 5% or less, or a price within 1% of a limit. The old app asked you.
* **T2T is measured** from the NSE series (EQ is normal, BE and BZ are T2T).
* **Gate 5 must agree with the side.** The old gate would pass a long on a stock breaking down.
* **No order book, no pass.** If we cannot see a bid and an ask, Gate 1 is unknown and the stock cannot be proposed. The old app skipped the spread check.

Your answers can add a restriction, never remove a measured one. They are stored apart from measured values. Capital and risk percent are stored with each candidate, so the size you see is the size that is checked and sent. A cooldown that is still running at the close carries over to the next day.

**Flow.** Raw candidate, then watchlist (at most 5, all five gates must pass), then propose (a token that works once, for 5 minutes), then confirm. Confirm checks gates, price age and a 0.5% drift limit again. A candidate becomes an active trade only when the broker accepts the order. Releasing it does not cancel the order.

**Sizing.** Quantity is the largest whole number whose loss at the stop, with all charges, stays inside your risk budget. With ₹1,00,000, 1% risk, entry 500 and stop 495, that is 183 shares. (The old app says 181 because it steps down 5% at a time.)

**Guardrails.** All eight from the framework. The serious one is enforced by the server: after a logged loss, no proposals until you complete the reset checklist.

**Journal.** Date, stock, reason, gate scorecard, entry, stop, outcome, and "Did I follow my process?" It shows win rate, average win and loss, payoff ratio and a running profit curve, split by process followed, catalyst and market mood.

The two demo days from the framework run on the sample data source, so they never touch your real desk.

## 7. Pages

Dashboard, Workspace, Intraday Edge (Routine, Screener, Desk, Journal), Portfolio, Safety. A strip on every page shows paper or live, market open or closed, price age, kill switch, and any UNPROTECTED or UNKNOWN order. Every page has a loading, empty, error and stale state. Dark mode works. English only.

## 8. How we build it: core infra first, then a team in parallel

The base is built first, in order. After that, one task writes every agreed shape into code: the names, the types, the routes and the empty services. From then on, workers can build against those shapes at the same time without waiting for each other.

| Part | Builds | Steps | You can do this when it is done |
|---|---|---|---|
| 1 Core infra | folder and checks, `core`, app base, contracts in code, page frame | 1 to 4 | `tradex serve` opens a page with a live status strip. A second copy is refused. `./check.sh` passes. |
| 2 Broker data and market | sample source, Dhan login and data, instruments, lake, indicators, quotes, charts, sync, Workspace page | 2, 5, 6 | See the watchlist and chart on sample data, then (with your yes) on real Dhan prices. |
| 3 Orders and safety | paper broker, Dhan orders (off), order service, risk checks, kill switch, reconciliation, ticket, Portfolio and Safety pages | 5 to 7 | Place a paper trade by hand, restart, still see it, exit it. |
| 4 Intraday Edge | gates, sizing, evidence, screener, news, desk, journal, proposals, their pages, Dashboard | 5 to 8 | Run the whole routine from screener to journal. |
| 5 Whole app check | browser tests, demo days, comparison with the old app, a paper session on a market day | 9, 10 | Decide if it replaces the old app for your routine. |

How the work runs:

1. **Ten steps, 25 tasks.** Tasks in one step run side by side, up to eight at once. A step starts only when the one before it is merged and checked.
2. **No two tasks in a step touch the same file.** Each worker has its own worktree and its own list of files.
3. **Sonnet does the work and the reviews.** Every task gets failing tests first, then code, then a fresh reviewer. Money and order tasks also get a review by the stronger model, which also does all the merging.
4. **One check command.** `./check.sh` runs everything, needs no network, and should finish in under two minutes.
5. **Every step ends joined up.** The app is started and looked at in the browser before the next step starts.

What this costs: some pages are built on made up answers before the real routes exist. Both sides use the same generated types, so a different shape fails the check. A wrong meaning does not, which is why each page is opened again on the real routes in the step where they land.

The plan is in `docs/superpowers/plans/2026-12-25-tradex-core-from-scratch.md`.

## 9. What only you can do or decide

* Allow the new folder to be created, and place your own `.env` in it. Workers never see your keys.
* Approve the first real Dhan login, in step 6, at the end of the market part. It comes early on purpose, because Dhan is the part we know least about. We do not know yet whether a new login ends the old app's login. If it does, the new app uses a token you paste instead of making its own.
* Run a paper session on a market day. The next one is Monday 28 December 2026.
* Decide on live trading later. Before that we must check Dhan's static IP rule, how its stop leg fills, and stop the old app.

**A plain warning.** The strategy itself is unproven: the old app's 16 paper trades lost ₹98,885. A cleaner app will show you the truth faster. It will not make the strategy profitable.
