# Trading workspace — design

Date: 2026-12-24. Status: **approved by the user on 2026-12-24.** Nothing in it
has been built.

How to read it: **[user]** marks what the user decided. **[my call]** marks a
choice the author made that the user has not confirmed. Anything unmarked is a
fact about the code as it stood on 2026-12-24 (branch
`fix/phase-1b-silent-losses`), found by reading the code, calling the running
backend, or running the chart library in a throwaway page.

## Intent

The web app (`vibe-trading/`) has twelve separate tools and no place to work on
one stock. To act on an idea you find a stock on one page, read its chart on
another, test a rule on a third, and there is no screen that shows an order or
says why it was refused. The user's words: the workflows, layouts, charts and
tools are "too bad", and they want a product with a proper workflow, better
tools, better chart libraries and better analysis libraries.

The backend is well ahead of the screens. No page uses its bracket orders, order
book, volume profile, saved chart layouts, scanner runs or instrument search,
and it offers 102 indicators. (Intraday Edge has propose and confirm buttons for
a bracket order, but the running app gives them no candidates, so they cannot
succeed.) So most of this is a new screen over things that exist, plus a short
list of backend repairs without which the screen would mislead.

## Goals

1. **One screen for one stock.** Chart, watchlist and selected stock are shared
   by two modes, Trade and Research. Switching mode keeps the stock. **[user]**
2. **Trade and research are equally important** at first release. **[user]**
3. **Trade:** find a stock, see its levels, size the trade by the rupees you
   will risk, place it with a stop and a target, manage it, and find it written
   up in a journal.
4. **Research:** test a rule on the stock you are looking at, see its trades on
   the same chart, judge whether the result deserves trust, compare rules, and
   carry the setup into Trade.
5. **A real charting tool:** drawings, indicators, and orders you can drag, on
   OpenAlgo Charts. **[user: chose the option built on this library]**
6. **The screen never implies something untrue.** It says when prices are old,
   when an order is refused and why, and when a stop is not being watched.

## Non-goals

- Live trading. The workspace is built and tested with paper orders and adds no
  way to arm live ones. If the session is live, Trade mode still shows prices,
  charts and positions, but the ticket, stop editing and "Close now" are off,
  with "This ticket is for paper trading only". Live stops sit at the broker, so
  B1, B2 and B4 would each need a second version. **[my call]**
- Holding manual trades overnight. Trade mode is for intraday trades **[user]**,
  so every order from it uses the intraday product. See "One trading day".
- Options, futures and indices as tradable instruments. NSE cash equity only,
  because that is what the lake holds. The options page stays.
- New strategies, a strategy editor, parameter optimisation, or running a rule
  automatically from this screen. Rule-set files already do the last one.
- A second backtest engine or a new analysis library. **[my call]** The backend
  already computes more than any screen shows; the gap is display.
- Paper orders that wait for a price. Paper fills at the current price or
  refuses, as today.
- Implementing the Intraday Edge framework. That is
  `2026-12-18-intraday-edge-framework-conformance-design.md`, still awaiting
  approval. Its page is untouched.
- A phone layout. **[my call]** See "Narrow screens".

## Anti-goals

It has failed, even if every feature works, if:

- A user believes a stop protects them and it does not.
- The chart, ticket, position list and journal disagree about a price, a
  quantity or a trade.
- A number on screen was computed in the browser and differs from the backend's.
- A backtest looks better here than the evidence supports.
- The old pages break or disappear before their replacement does their job.

## Constraints

- **Indicator, strategy and money maths stay in the backend** (CLAUDE.md, rule
  8). The browser formats and draws. `frontend/lint-ui.mjs` enforces much of
  this and must pass. The mockup computes sizes and round trips in the page;
  the product must not.
- **The kill switch and every risk gate stay in force.** The screen never works
  around a refusal; it shows the reason.
- **Orders that add risk need a price under 5 seconds old, for the stock being
  ordered and for every stock already held**
  (`execution/src/tradex_execution/risk.py`). This stays unless B5 shows it
  refusing healthy orders. One held stock that trades rarely can therefore block
  a new trade in any other, so the refusal must name the stock whose price is
  old. **[my call]**
- **Contract changes are additive.** After any, regenerate
  `interfaces/contracts/schema.json` and `vibe-trading/shared/generated/api.ts`
  (`npm run gen:api` in `vibe-trading/`).
- One FastAPI app under `/api/`, one browser stream at `WS /api/stream`.
- `Idempotency-Key` is mandatory on order placement.
- Chart times are true UTC epoch seconds, shown in `Asia/Kolkata`. The library's
  `TradingTrade.timestamp` is the exception: milliseconds.
- History returns at most 5,000 bars a request.
- The app has 11 languages with English as the fallback. New text goes through
  i18next in all 11 files; a test rejects English copied into Turkish.
- **This replaces part of an older decision.** Spec 0007, AC-6, says "ECharts
  for trading charts, Recharts for simple bars, no new chart dependency". This
  design makes OpenAlgo Charts the library for price charts, keeps ECharts for
  statistics, and removes Recharts once the two files using it
  (`ProcessJournalTab.tsx`, `BacktestCharts.tsx`) have moved. Amend AC-6 in the
  first release so the two documents do not contradict each other.

## Approaches considered

- **A. A new workspace inside this app (chosen by the user).** Both modes on
  OpenAlgo Charts; current pages keep working until each is replaced. The cost
  is old and new screens side by side for a while.
- **B. Improve the current pages.** Quickest visible gains and least risk, but
  still separate tools, and drawing tools would need an add-on.
- **C. A new app from scratch.** The cleanest design, but it rebuilds parts
  worth keeping (assistant, Brain Lab, options) and means running two apps
  meanwhile.

**Chart library.** OpenAlgo Charts has drawing tools, order and position lines
you can drag, movable panes and volume profiles, under Apache-2.0. Lightweight
Charts, already installed, has no built-in drawing tools. TradingView Advanced
Charts is not offered for personal or private use. A trial with the user's own
bars passed: ready in under 60 ms with 5,000 one-minute bars, with dragging,
the right-click order menu and drawings saved per symbol all working. **Not
tried:** live updates, loading older bars, and smoothness while panning.
Release 1 has to prove those before anything is built on top.

## The screen

The user accepted a clickable mockup as the layout to build from. **[user]** It
is at `.superpowers/brainstorm/72155-1798097075/content/workspace-mockup-v1.html`,
which is not in git and is throwaway: use it for layout and wording, never as a
code source. This section is the lasting record.

```
┌ [Trade|Research]  search stock      Nifty · up/down · VIX   prices as of   paper cash   ! Orders blocked ┐
├──────────────┬────────────────────────────────────────────────────────────┬──────────────────────────────┤
│ LEFT LIST    │ STOCK HEADER  name · price · day change · key facts        │ RIGHT PANEL                  │
│ Trade:       ├────────────────────────────────────────────────────────────┤ Trade: ticket or position,   │
│ unusual      │ CHART (OpenAlgo Charts)                                    │ before-you-trade checks,     │
│ volume,      │ intervals, drawings, indicators, order lines               │ order book                   │
│ watchlist    │                                                            │ Research: rule, settings,    │
│ Research:    ├────────────────────────────────────────────────────────────┤ test details, Run test,      │
│ rule's       │ DOCK  Trade:    Positions · Orders · Fills · Journal       │ Trade this setup             │
│ return per   │       Research: Summary · Trades · Compare rules · History │                              │
│ stock        │                                                   [Hide]   │                              │
└──────────────┴────────────────────────────────────────────────────────────┴──────────────────────────────┘
```

### Shared parts

- **Address.** `/workspace?mode=trade&symbol=NSE:RELIANCE&tf=5m`. The address
  wins over saved state, so other pages can link straight to a stock and the
  back button works. **[my call]**
- **Top bar.** Mode switch, stock search (`GET /api/market/instruments`), market
  strip, "Prices as of HH:MM:SS", paper or live label, cash, and an orders chip.
  The chip reads "Orders allowed" or "! Orders blocked"; clicking it gives the
  reason in words and a link to the halt control on `/runtime`. The workspace
  has no switch of its own. **[my call]**
- **Stock header.** Trade: price, day change, today's volume against normal for
  this time of day, ATR, 52-week range. Research: a key to the buy and sell
  marks, or the prices of the picked trade.
- **Chart.** Intervals 1m, 5m, 15m, 1h and day; 5m by default. First-time
  indicators are VWAP and RSI. Every indicator value comes from
  `POST /api/analytics/indicators/compute`, drawn through the library's
  `createTier2Indicator`. That function lives in the library's own indicator
  bundle, so the bundle is loaded, but its built-in indicators are never offered.
  Drawing tools that compute from volume (anchored VWAP, volume profile) are
  hidden unless fed by the backend. **[my call, following rule 8]**
- **Dock.** Can be hidden to give the chart the height.
- **Every drag has a typed equivalent.** Stop and target are also number boxes,
  and everything works from the keyboard.

### One trading day

Trade and Research must describe the same trade, or "Trade this setup" offers
something the test never measured.

- **Trade:** any manual position still open at 15:00 is closed by the backend.
  The ticket says so, the workspace reminds you from 14:45, and it takes no new
  trades from 15:00. 15:00 is the time backtests and rule sets here already use.
  **[my call]**
- **Research on 1m to 1h bars:** every test closes its positions at 15:00
  (`square_off_time`), so results match what Trade can do. **[my call]**
- **Research on day bars:** positions are held for days, so the test charges
  delivery rates and does not sell short, because shares cannot be held short
  overnight in the cash market. "Trade this setup" is not offered for these.
  **[my call]**

### Trade mode

1. **Left list.** "Unusual volume today" (the screener, at most 10) and
   "Watchlist". A row shows price, day change and "Held". An empty watchlist
   offers "Add a stock" and "Use Nifty 50"; up to 50 stocks. **[my call]**
2. **Ticket**, when you do not hold the stock: Buy or Sell short, entry, risk in
   rupees, stop, target. It answers with the number of shares, what limited it
   ("your ₹1,000 risk", "your paper cash" or the account's order limit), loss at
   the stop and gain at the target after charges, reward for each ₹1 risked, and
   the charges. Entry, stop and target are lines on the chart; dragging one
   updates the ticket.
   - Entry follows the current price until you edit it. In paper, a price the
     market has not reached cannot fill, so the ticket says that before you send
     rather than after. **[my call]**
   - The button names the action, for example "Buy 37 HDFCBANK". The first press
     shows a summary in the ticket; the second sends it. **[my call]**
   - Stop and target are both required. Only one manual position per stock:
     holding it replaces the ticket with "Your position". **[my call]**
   - A stock that a running rule set trades cannot be traded by hand. The book
     keeps one net position per stock, so your shares and the rule's could not be
     told apart, and closing yours could clear its stop. The backend refuses with
     the reason. The other way round, a rule set opens nothing in a stock you
     hold by hand until you have closed it; the app still starts, so your stop is
     still watched. **[my call]**
   - "Test a strategy on HDFCBANK first" opens Research on the same stock.
3. **Your position**, when you hold it: quantity, average price, profit or loss,
   stop, target, "Stop to entry", "Close now", and one line saying whether the
   stop is being watched.
4. **Before you trade.** Four checks, each marked good or "take care", with the
   number behind it: price on the right side of VWAP; the market moving your
   way; volume at least normal for this time of day; stop between 0.3 and 1.5
   times ATR. They inform and never block; only the backend's risk gates refuse.
   **[my call on the last part; the four checks were in the mockup]**
5. **Order book.** Five levels, with its age. If the venue has none, it says so.
6. **Dock.**
   - *Positions:* stock, side, quantity, average, price, profit or loss, stop,
     target, watched or not.
   - *Orders:* time, stock, side, quantity, type, price, status, and **Why**, in
     words, for anything refused.
   - *Fills:* time, stock, side, quantity, price, charges, and what caused it
     (you, stop, target).
   - *Journal:* time, stock, side, setup, result, "Against risk" and a note you
     can edit. "Against risk" is the result divided by the loss you accepted at
     the start (1R), using the **original** stop even if you moved it later.

### Research mode

1. **Right panel.** Rule picker and settings, built from
   `GET /api/analytics/strategies` (names, types and defaults come from there),
   plus dates, interval and starting capital. Then "Run test".
2. **Left list.** The chosen rule's return on each watchlist stock. It fills
   when you press "Test on all N stocks", not by itself, because each row is a
   real backtest. **[my call]**
3. **Chart.** The run's buys and sells as B and S marks.
4. **Dock.**
   - *Summary:* net return, buy and hold, worst fall, trades won, profit factor,
     charges paid; return against buy and hold; fall from the best point; and
     **"Can you trust this result?"**
   - *Trades:* one row per round trip, **after charges**. Clicking a row moves
     the chart there and shows the entry and exit prices in the stock header.
   - *Compare rules:* a chart and a table (return, worst fall, trades, won,
     stocks in profit) over the watchlist.
   - *History:* past runs with stock, rule, interval, dates, return and when it
     ran. Reopening one restores its settings and result. **[my call: not in the
     mockup, needed because runs are to survive a restart]**
5. **"Can you trust this result?"** Six checks, decided by the backend:

   | Check | Good when |
   |---|---|
   | Against holding | it beat buying and holding the stock |
   | Other stocks | the same rule, settings, interval and dates made money on more than half of at least 5 other stocks |
   | Falls | the worst fall was smaller than 15% |
   | Open trades | none were still open at the end |
   | Number of trades | at least 30 finished |
   | Unseen dates | it also made money after charges in the weeks held back |

   A check with no data reads "Not tested", never "good". The limits are starting
   points. **[my call]**
6. **Held-back weeks.** Every test leaves out the most recent 20% of the dates
   you chose, including "Test on all N stocks" and "Compare rules". Otherwise
   picking the best rule would already have used the weeks meant to check it.
   "Check on the held-back weeks" runs the same rule and settings on them and
   shows both results. The screen states which dates were used and that the
   check only means something the first time you look. **[my call]**
7. **"Trade this setup"** carries stock, rule name, settings and run id into the
   ticket and later the journal. It does not run the rule. If the test lost
   money, the ticket says so.

### Saved state

- Kept on the server through `GET/PUT /api/charts/workspace/{layout_id}`, not
  `localStorage`. Three kinds, each under a fixed id: the layout (mode, stock,
  interval, indicators, panel sizes), the watchlist, and one per stock for its
  drawings, so no single record nears the 1 MiB limit. **[my call]** Fixed ids
  replace the retired chart UI's "most recently saved is active" rule.
- Two tabs: the losing save gets a 409. The page shows "Changed in another tab"
  with "Load theirs" and "Keep mine", and never overwrites silently.
- Load and check saved state **before** creating the chart, so the right stock
  loads once. Restore the visible range only when the bars match those it was
  saved against.

### Live updates

- One stream, through the existing `getStreamClient()`, `useLiveQuotes` and
  `reduceQuotes`. The chart's forming bar uses `subscribe_bars`; the order book
  subscribes only for the selected stock; orders, fills and positions use the
  existing subscriptions.
- After a reconnect, re-read orders, positions and bars before trusting the
  stream again.
- If the stream is down, poll visible prices every 5 seconds and mark them
  delayed. **[my call]**

### When things are missing or wrong

| Situation | What the user sees |
|---|---|
| Kill switch on | Ticket still sizes; the button is off with the reason |
| Order refused | The backend's reason, in the ticket and in Orders under Why |
| A price older than 5 seconds | "HDFCBANK's price is N seconds old. New trades need fresh prices for this stock and every stock you hold." It names the stock at fault |
| Send times out, result unknown | "Checking whether this order went through". Retry only with the same `Idempotency-Key` |
| Stop not being watched | A red line on the position and in the top bar |
| No bars for a stock | "No price history for X", never an empty chart |
| Backtest fails | The reason, with the settings kept |
| A number that cannot be computed | "—" |
| Market closed | "Market closed. Last price 15:29." |

### Narrow screens

At 1180 px and below the market strip hides. At 1000 px and below the left list
becomes a "Stocks" button. Below 760 px the page says it needs a wider screen
and links to Portfolio and Dashboard.

## What the backend must change

These matter as much as the screen. B1 to B5 come before any Trade release.

**B1. Stops and targets must fire.** Today they never do in the running app.
`ProtectiveExitModel` (`execution/src/tradex_execution/fill_sources.py`) exits
only when a bar reaches the pipeline, and bars reach the session only for
instruments named in `TRADEX_FEED_INSTRUMENTS`, which is empty. The log says "no
bar reaches any strategy". Found by reading the code and the log, not by placing
a trade.
- While a paper position has a stop, feed that instrument's one-minute bars from
  the live feed to the **existing** exit model, on the server, with no browser
  open. Do not write a second exit rule. **[my call: one-minute bars, matching
  the backtest; a stop can therefore act up to a minute late]**
- An instrument already on the named feed must not get the same bar twice, and
  no strategy may receive a bar it did not ask for.
- After a restart, watching resumes from the recorded brackets
  (`recover_from_events` exists). If the price passed the stop meanwhile, the
  next bar in market hours closes the position at the price then available,
  never at the better stop price.
- Each position reports whether it is being watched, and why not. No price for
  two minutes in market hours counts as not watched. **[my call]**
- At 15:00 the same server-side path closes every open manual position. Nothing
  in the running app does this today. If the backend was off at 15:00, it closes
  at the next price available in market hours and the journal says it was late.

**B2. A stop must be movable after the buy fills.** Today `engine.modify`
refuses a filled order and the live stop has no route. Add an operation to change
the stop and target of an open manual position. It rejects a stop on the wrong
side of the current price, cannot leave the position without a stop, is recorded
so it survives a restart, and does not touch brackets belonging to a running
strategy.

**B3. Orders must explain themselves.** `/api/orders` returns only id, status and
an empty message; 49 of 50 listed orders were rejected with no reason. Return
time, instrument, side, quantity, filled quantity, type, price, average price,
stop, target, setup and reason. `Order` holds most of it and `OrderRejected`
holds the reason. Add a list of fills with charges and cause. Positions gain
stop, target, setup and watched state.

**B4. Sizing by route.** `plan_position`
(`application/src/tradex_application/desk/sizing.py`) already sizes net of
charges but has no route, takes risk as a percentage, and ignores cash. Add one
route that takes symbol, side, entry, stop, target, product and risk in rupees
and returns everything the ticket shows, plus the four checks. Cap by the cash
the paper broker will really accept: it demands the full value plus 5%
(`_MARGIN_BUFFER`) and gives no intraday leverage, while the sizer assumes five
times. Extend the function; do not write another.

The account's order-value limit applies to exits as well as entries, and the
sizer goes right up to it at the entry price. A trade sized at the limit would
then have its profit-taking sale refused, and a short its stop, once the price
has moved. Until question 1 is answered, size so that the trade stays inside the
limit at the entry, the stop **and** the target.

**B5. Check the clock on live prices.** Dhan's order-book times came back about
5½ hours behind for four stocks. `brokers/src/tradex_brokers/dhan/tick_parser.py`
subtracts 5½ hours on purpose. If live quotes carry the same error, the
five-second rule refuses every new paper order. Confirm during market hours
first; fix only if confirmed. A second possible cause: the age counts from the
stock's **last trade**, not from when the price arrived, so a stock that trades
less than once in five seconds looks stale on a healthy feed. During the same
session, count how often that happens across the Nifty 500. If it is common,
bring the numbers to the user before release 3, because changing the rule would
reach live trading too.

**B6. One day change.** The quote route and the screener disagree (RELIANCE
−0.78% against −0.33% at the same time). Compute it in one place from the
previous session's official close and use that everywhere. Volume "against
normal" must compare with the same time of day, as the Intraday Edge screener
does, not a part day with full days.

**B7. Research runs that last.** Runs live in memory and vanish on restart, any
number can run at once, and the list omits stock, rule, interval and dates.
- Store runs on disk beside the other runtime databases; keep the latest 500.
  **[my call]**
- Run at most two at a time and queue the rest. **[my call]**
- Add stock, rule, settings, interval and dates to the list.
- Add a comparison request (rules × stocks) that creates the runs and returns
  the table, including the count of stocks in profit, so the browser counts
  nothing. A run is one stock today, so 4 rules on 12 stocks is 48 runs of about
  0.4 seconds.
- Return the trust checks and each round trip's result after charges. The
  per-trade figure today is before charges, while the total is after.
- **Charge overnight trades correctly.** Every backtest order defaults to the
  intraday product, so a trade held overnight pays the intraday tax (0.025% on
  the sale) instead of the delivery one (0.1% on both sides). In the mockup's
  tests 926 of 2,422 trades were held overnight. Correcting only that tax takes
  the best result, mean reversion on JUBLINGREA, from +19.3% to about +9%. Set the
  product where the run is built, by interval, so the Backtesting Lab is
  corrected too. Its earlier daily results will read lower afterwards.
- **No short selling in day-bar tests.** The backtest always allows it today
  (`allow_short=True` in `replay/src/tradex_replay/backtest.py`). Make it a
  setting of the run, off for day bars, and show how many sells were skipped.

**B8. The journal writes itself.** When a manual position closes, the backend
writes the entry, so it works with no browser open. **[my call]** `JournalEntry`
(`application/src/tradex_application/desk/workspace.py`) gains side, quantity,
exit price, setup, run id, original stop, result against risk, and what closed
it. `from_mapping` drops unknown fields, so add them there too. Write through the
revision check so an open Intraday Edge tab gets a 409 rather than erasing the
entry.

**B9. Daily bars are too slow.** RELIANCE took 8.2 s and JUBLINGREA 4.0 s, while
5m took 0.2 to 1.1 s. The cause: every stored minute becomes a `Candle` object
before the minutes are combined into days (91,939 of them for a year of RELIANCE,
about 2.1 of 2.6 s measured in `ParquetMarketProvider.history`). Combine first.
Target: under 1 second.

**Already there, no work expected:** history, indicator values, order book,
instrument search, screener, market overview, saved layouts, bracket orders,
cancel, safety status, strategy list, and the stream.

## Order of delivery

Each release is usable by itself and gets its own plan.

1. **Chart and lists.** The route, top bar, left list, header, chart with
   indicators and drawings, saved state, live updates. Reading only. Prove the
   three untried library behaviours first; if one fails, stop and come back to
   the user. Includes B6, B9 and the AC-6 change.
2. **Research.** B7 and all of Research mode except "Trade this setup".
3. **Safe orders.** B1 to B5, the 15:00 close, the running-rule check, and the
   decision on question 1. No new screen beyond the Orders reason, which can be
   checked on Portfolio.
4. **Trade.** Ticket, position panel, checks, order book, dock, B8 and "Trade
   this setup".
5. **Tidy up.** Day replay in Research, then retire the Backtesting Lab;
   remove Recharts.

Research comes before Trade because it carries no order risk and its backend is
nearly ready, not because it matters more. **[my call]**

**Old pages.** The workspace appears in the menu as "Workspace" from release 1,
first in the list; the home page does not change. The Backtesting Lab goes only
once Research also has the day replay its approved design promised. Intraday Edge,
Portfolio, Dashboard and the rest stay. No page is removed without the user's
word at that time. **[my call]**

## Reuse

- `lib/api.ts`, `lib/stream.ts`, `lib/reducers.ts`, `hooks/useLiveQuotes.ts`,
  `lib/formatters.ts`, `HaltControl`, and the existing cards and tables.
- The retired chart UI: about 6,700 lines of plain TypeScript, readable with
  `git show 9de4c057^:frontend/src/<file>`. Take its logic for feed, chart
  lifecycle, saved layouts, server-fed indicators and order safety. Build the
  panels in React.
- Load the workspace and chart library only when the page opens; together they
  are about 460 KB compressed.
- Install `openalgo-charts` at exactly 2.7.5. `openalgo-charts.pin` (v2.3.2) is
  a different thing, the reference for indicator parity tests. Leave it alone.

Library behaviour that will trip a builder: `setSymbol` and `setInterval` cannot
be awaited; a plain click on a draggable order label also sends a modify event,
so ignore one whose price has not changed; mark labels show only on the "bubble"
style; position lines cannot be dragged, so the stop and target are order lines.

## Testing and how we know it works

- **Backend:** a test for each of B1 to B8 that fails today. B1 needs: a stop
  fires with no browser connected; it fires after a restart; a gap fills at the
  worse price; a bar is not delivered twice; an open manual position closes at
  15:00; a manual order in a stock a rule set trades is refused.
- **Frontend:** component tests for ticket states, refusals, blocked state,
  stale prices, the unknown-result case and the two-tab conflict. The lint gate
  and type check pass.
- **In the running app, in market hours, on paper:** place a trade, move the
  stop, let a stop fire with the browser closed, and find the journal entry.
  Trade is not finished until this has been seen.
- **Targets [my call]:** a sized paper trade on the stock in view in three
  clicks or fewer after typing the stop; a test on the stock in view in two;
  changing stock on 5m bars redraws within 1 second for 19 of 20 changes.

## Left to the builder

Route names and payload shapes, component structure and state handling, table
layouts for stored runs, how bars are routed to the exit model, wording of
messages within the meanings above, exact sizes and colours within the app's
theme, and how work splits inside a release. Strategy line colours already
checked for colour-blind readers on the dark card: `#3987e5`, `#008300`,
`#d55181`, `#c98500`, with buy and hold as a dashed grey line.

## Questions for the user

The user approved the design without answering these separately, after being told
that the suggested answers would then be used. So plan with both suggestions, and
confirm each with the user before the release that needs it, because question 1
also changes live trading.

1. **Should closing a position always be allowed, even when new trades are
   blocked?** Today two things can stop you getting out: the kill switch, which
   blocks everything except cancelling, and the order limits (value of one order,
   orders per minute), which count exits like entries. Either would also stop a
   stop from firing. Suggested: yes, always. These controls would block anything
   that adds risk and never a sale or buy-back that only reduces a position. It
   would apply to live trading too. Until answered: no change; the screen says
   stops are not working while the switch is on, and sizing leaves room under the
   order limit. Needed before release 3.
2. **Should paper trading allow selling short?** The mockup offers "Sell short",
   but `risk.allow_short` is off, so the running app refuses it, while backtests
   allow it. Suggested: allow it in paper; the 15:00 close means a short is never
   carried overnight. Until answered: "Sell short" is not shown, and Research
   marks results that include short trades. Needed before release 4.

## Known gaps

- `/api/safety/report` says startup was refused over one serious mismatch in its
  records check. The cause is unknown. Look into it before release 3.
- Charges come from a schedule the code itself calls "unverified". The ticket
  says "about".
- BOSCHLTD (23 December) and CHOICEIN (18 December) look like splits that were
  not adjusted for, so tests across those dates are wrong until repaired.
- In the mockup's tests, 5 of 44 rule-and-stock pairs made money after charges
  between 11 November and 24 December. Those tests held positions overnight at
  the wrong, lower charges. The same 5 stay above zero with the right tax, but
  one only just (+0.35%), and closing at 15:00 will change them all again. A
  better screen will show weak results more clearly; it will not improve them.
