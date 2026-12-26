# Intraday Edge: the source framework

Supplied by the owner on 2026-12-18 as the framework Intraday Edge must follow
strictly. It is reproduced as supplied. The companion design,
`2026-12-18-intraday-edge-framework-conformance-design.md`, records where a stricter
rule from spec 0006 overrides it. Section 5 (the build prompt for another tool) is
read as requirements for the existing page, not as an instruction to build a
separate app.

---

This specification extracts the complete intraday stock selection framework from **Trading with Groww — "How to find Stocks for Intraday Trading?"** ([http://www.youtube.com/watch?v=PhLJqqOP2gY](http://www.youtube.com/watch?v=PhLJqqOP2gY)) and structures it as a build-ready application blueprint for Gemini Studio.

---

## 1. Application Overview & Core Philosophy

*   **App Concept:** A process-driven **Intraday Stock Selection, Filtering, and Pre-Trade Planning App** for retail and beginner traders.
*   **Core Problem Solved:** Two traders with identical capital (e.g., ₹50,000), strategy, stop-loss, targets, and indicators can end the day with opposite outcomes (e.g., +₹3,500 profit vs. -₹4,200 loss) purely due to stock selection [[00:00](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=0)]. A strategy cannot work in a stagnant stock (e.g., a ₹500 stock moving only between ₹499 and ₹501) or an illiquid stock where exiting is difficult [[03:18](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=198)].
*   **Core Design Principle:** *"Screener gives candidates, not decisions"* [[17:47](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1067)] and *"First choose the right stock, then run your strategy"* [[28:34](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1714)]. The app guides users from the broad market down to a focused, dynamic **3–5 stock watchlist** (or a deliberate **"No-Trade / Cash Day"** verdict) before any trade is taken [[19:47](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1187)].
*   **Mandatory Compliance Banner:** Include a persistent disclaimer stating the tool is for educational and process-structuring purposes only, does not provide buy/sell recommendations, and that equity/intraday trading involves market risk [[27:49](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1669)].

---

## 2. Functional Modules & Feature Specifications

### Module A: Daily Routine Workflow Engine (6-Step Guided Timeline)
A structured daily checklist designed to take **30–40 minutes** for beginners and **20–25 minutes** once practiced [[18:07](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1087)].

1.  **Step 1 — Pre-Market Macro Prep (30–45 mins before market open):** Log overnight US market performance, GIFT Nifty indication, Crude Oil movement, and US Dollar Index to classify overall market sentiment (Bullish, Mildly Positive, Flat, Bearish) [[18:20](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1100)].
2.  **Step 2 — News & Event Scanner (~10 mins pre-market):** Log scheduled quarterly earnings, RBI policy updates, inflation data, global macro events, and sector-specific news [[18:39](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1119)]. Goal is spotting unusual activity, not predicting direction [[18:53](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1133)].
3.  **Step 3 — Post-Open Candidate Discovery (15–20 mins after market open):** Import or enter **20–30 raw candidates** from Top Gainers, Top Losers, and Volume Shockers [[18:59](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1139)]. Lock these as "Raw Candidates — Do Not Trade Yet" [[19:12](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1152)].
4.  **Step 4 — 5-Point Filter Funnel:** Run every raw candidate through the 5-point qualification matrix (Module B) [[19:17](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1157)].
5.  **Step 5 — Final Watchlist Cap (3–5 Stocks Max):** Narrow down from 10–15 shortlisted ideas [[01:51](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=111)] to a strict maximum of **3–5 stocks** [[19:47](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1187)]. Require users to mark key price levels, planned entry, and stop-loss [[20:06](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1206)].
6.  **Step 6 — Pre-Trade Position Sizing:** Lock in max risk, stop-loss distance, and share quantity *before* any setup triggers to eliminate emotional sizing [[20:13](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1213)].

---

### Module B: The 5-Point Stock Qualification Engine
Every candidate stock must be evaluated against five sequential gates. A failure on Gate 1, Gate 2, or Gate 3 should trigger an automatic **Reject** badge.

| Gate | Metric / Check | Pass Logic & Benchmarks | Rejection / Warning Trigger |
| :--- | :--- | :--- | :--- |
| **1. Liquidity** [[04:17](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=257)] | Trading Volume & Bid-Ask Spread | Regularly appears in Most Active / Top Volume screeners [[05:37](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=337)]. Tight bid-ask spread (e.g., Bid ₹500 / Ask ₹500.05 = 5 paise spread) [[05:48](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=348)]. | Low volume (e.g., 25,000 avg daily shares -> instant reject even if up 12%) [[22:20](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1340)]. Wide spread (e.g., ₹500 bid / ₹502 ask = ₹2 spread) or high slippage risk (e.g., ₹250 target filling at ₹253) [[05:00](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=300)]. |
| **2. Volatility** [[06:14](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=374)] | ATR (14-period) & Beta | **ATR % of Price** roughly **1.5% to 2%** (e.g., ₹1,000 stock with ₹15–₹20 ATR) [[08:03](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=483)]. Timeframe-aware: Daily ATR = avg of last 14 daily candles; 15-min ATR = avg of last 14 15-min candles [[06:58](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=418)]. **Beta** above 1.0 (e.g., 1.5) indicates higher historical movement than Nifty [[08:25](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=505)]. | Dead/stagnant stocks (e.g., ₹500 stock with ₹2 ATR) [[07:26](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=446)]. Extreme volatility that cannot be managed within the user's stop-loss and position size [[08:48](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=528)]. |
| **3. Risk Restrictions (Avoid List)** [[09:01](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=541)] | Segment, Circuit Limits, Free Float, Corporate Actions | Normal intraday-eligible segment, ample public free float, no active corporate-action distortion. | **Auto-Reject:** Circuit-prone stocks (upper/lower circuit exit traps) [[09:01](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=541)], **T2T (Trade-to-Trade)** delivery-only stocks [[09:23](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=563)], **Low Free-Float** stocks [[09:40](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=580)]. **Warning:** Unverified corporate actions (stock splits/bonuses causing artificial 20% drops) [[25:27](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1527)]. |
| **4. Catalyst** [[10:29](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=629)] | Event Trigger & Freshness | Genuine driver: **Quarterly Results** surprise (e.g., ₹280 Cr actual vs. ₹200 Cr expected) [[10:47](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=647)], **Sector News** (e.g., RBI policy) [[11:07](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=667)], or **Global Cues** [[11:31](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=691)]. | **Freshness Check:** Prompt user: *"Is this information actually new, or has the stock already priced it in?"* [[12:08](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=728)]. Reject/downgrade if stale. |
| **5. Technical Setup** [[12:33](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=753)] | VWAP, ORB, Relative Strength | **VWAP:** Price holding above VWAP on pullbacks (e.g., VWAP ₹455, price ₹460 dips to ₹457 and bounces to ₹463 = bullish) or rejected below VWAP (bearish) [[12:54](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=774)].<br>**ORB (Opening Range Breakout):** First 15-min or 30-min High/Low broken with rising volume [[13:38](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=818)].<br>**Relative Strength:** Outperforming/underperforming Nifty (e.g., Nifty +0.5% vs. Stock +1.5% to 2%, or Nifty flat vs. Stock -2%) [[14:10](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=850)]. | Breakout without volume confirmation [[14:10](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=850)], or blind combination of indicators without checking overall market context and the user's own trading strategy [[15:01](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=901)]. |

---

### Module C: Risk-First Position Sizing & Capital Allocator
Prevents the beginner habit of picking arbitrary share quantities based on available capital [[15:22](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=922)].

*   **Core Inputs:**
    *   `totalCapital` (e.g., ₹1,00,000)
    *   `riskPercentPerTrade` (default: 1%)
    *   `entryPrice` (e.g., ₹500)
    *   `stopLossPrice` (e.g., ₹495)
*   **Core Formulas:**
    *   $$\text{Max Planned Risk} = \text{Total Capital} \times \frac{\text{Risk \%}}{100}$$
    *   $$\text{Risk Per Share} = |\text{Entry Price} - \text{Stop Loss Price}|$$
    *   $$\text{Position Quantity} = \left\lfloor \frac{\text{Max Planned Risk}}{\text{Risk Per Share}} \right\rfloor$$
    *   $$\text{Capital Deployed} = \text{Position Quantity} \times \text{Entry Price}$$
*   **Dynamic Volatility Scaling Verification (Unit Tests for the App):**
    *   *Scenario 1 (Tight SL):* ₹1,00,000 capital, 1% risk (₹1,000), Entry ₹500, SL ₹495 (₹5/share risk) = **200 shares** (₹1,00,000 deployed, ₹1,000 planned risk excluding charges) [[15:34](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=934)].
    *   *Scenario 2 (Wide SL / High Volatility):* Same ₹1,000 max risk, SL ₹10 away = **100 shares** (automatically halves quantity to keep rupee risk constant) [[16:31](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=991)].
*   **Allocation Guardrail:** Warn the user if a single trade deploys 100% of capital or if capital is not split sensibly across the 3–4 shortlisted stocks [[16:46](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1006)].

---

### Module D: Screener & Market Context Hub
A dashboard layout mirroring the filtering workflow described in the video [[17:16](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1036)]:
*   **Quick Filter Tabs:** Volume Filter, ATR % Filter, Gap-Up / Gap-Down, Volume Shockers, and 52-Week High/Low [[17:29](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1049)].
*   **Sector Heatmap Widget:** Color-coded sector performance view to quickly spot relatively strong or weak sectors and pick 2–3 liquid peers when a sector catalyst hits [[17:42](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1062)].
*   **Status Separation:** Visually separate **"Watchlist (Monitor Only)"** from **"Active Trade (Strategy Triggered)"** so users remember that being on the watchlist is not a buy signal [[21:58](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1318)].

---

### Module E: Behavioral Guardrails (8 Mistake-Prevention Rules)
Encode the video's 8 beginner mistakes as automated UI validations, pop-up warnings, or friction checks:

1.  **Tip-Blocker Check:** When adding a stock manually, require selecting a valid Catalyst/Filter source—explicitly warn against unverified Telegram/WhatsApp tips [[23:57](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1437)].
2.  **Watchlist Cap Lock:** Hard-limit the final active watchlist to **5 stocks** (recommended **3–5**); show an attention-overload warning if users try to track 15–20 stocks simultaneously [[24:23](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1463)].
3.  **Low-Price Illusion Alert:** If a user enters a low-priced stock (e.g., ₹8 or ₹50), display a reminder that low share price does not mean low risk—risk is governed by volatility, stop-loss, and position size [[10:04](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=604)], [[24:36](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1476)].
4.  **Chasing-Move Friction:** If a candidate is already up 10–12% (especially small-caps), trigger a mandatory Liquidity + Setup confirmation before allowing it into the watchlist [[24:56](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1496)].
5.  **Revenge-Trading Cooldown:** If the user logs a losing trade in the journal, trigger a **"Pause & Reset"** modal requiring them to re-run the 5-point filter before logging another trade [[25:14](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1514)].
6.  **Corporate Action Check:** If a stock shows an abnormal price drop (e.g., ~20% overnight), prompt the user to verify whether a stock split or bonus adjustment occurred [[25:27](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1527)].
7.  **Daily Dynamic Reset:** Automatically archive the previous day's watchlist every morning so users do not trade a static list of 5 "favorite" stocks across changing market regimes [[25:46](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1546)].
8.  **Sector Concentration Warning:** Flag a warning if 100% of active watchlist stocks belong to the same sector (e.g., all banking stocks), noting that one negative sector headline can hit all positions simultaneously [[26:05](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1565)].

---

### Module F: "No-Trade Day" Decision Engine
If macro cues are flat, no major news/results exist, market opens in a narrow range (1%–1.5% normal moves), sector heatmap is mixed, and zero stocks pass all 5 filters, the app must prominently display a **"Cash Is a Position — No-Trade Day"** status badge rather than forcing a stock recommendation [[22:52](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1372)], [[23:23](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1403)].

---

### Module G: Daily Trade & Process Journal
Tracks both P&L and discipline over multiple weeks so users can discover which stock types and market conditions suit their setup [[27:19](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1639)]:
*   **Required Fields:** Date, Shortlisted Stocks, Selection Reason, Criteria Passed (5-point scorecard), Entry Price, Stop-Loss, Outcome/Result (Profit/Loss/No-Trade), and a mandatory boolean/rating: **"Did I follow my stock selection process?"** [[27:25](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1645)].
*   **Analytics View:** Win rate and P&L grouped by *Process Followed (Yes vs. No)*, *Catalyst Type*, and *Market Sentiment*.

---

## 3. Data Schema (JSON State Architecture for Gemini Studio)

```json
{
  "tradingDay": {
    "date": "YYYY-MM-DD",
    "macroContext": {
      "usMarketsChangePct": 1.2,
      "giftNiftyBias": "Positive",
      "crudeOilTrend": "Down",
      "dollarIndexTrend": "Flat",
      "overallSentiment": "Mildly Positive"
    },
    "routineProgress": {
      "preMarketPrepDone": true,
      "newsScanDone": true,
      "postOpenScanDone": true,
      "fivePointFilterDone": true,
      "watchlistFinalized": true,
      "positionSizingDone": true
    },
    "isNoTradeDay": false
  },
  "candidates": [
    {
      "symbol": "EXAMPLEBANK",
      "sector": "Banking",
      "currentPrice": 500,
      "gapPct": 4.0,
      "niftyChangePct": 0.3,
      "filters": {
        "liquidity": {
          "avgDailyVolume": 5200000,
          "bidPrice": 500.00,
          "askPrice": 500.05,
          "spread": 0.05,
          "passed": true
        },
        "volatility": {
          "atr14": 9.5,
          "atrTimeframe": "Daily",
          "atrPctOfPrice": 1.9,
          "beta": 1.4,
          "passed": true
        },
        "restrictions": {
          "isCircuitProne": false,
          "isT2T": false,
          "isLowFreeFloat": false,
          "corporateActionVerified": true,
          "passed": true
        },
        "catalyst": {
          "type": "Quarterly Results",
          "description": "Profit beat expectations",
          "isFreshNews": true,
          "passed": true
        },
        "technicalSetup": {
          "vwapStatus": "Above VWAP (Support Holding)",
          "orbTimeframe": "15m",
          "orbBreakoutWithVolume": true,
          "relativeStrengthVsNifty": "Strong Outperformer",
          "passed": true
        }
      },
      "status": "FINAL_WATCHLIST",
      "positionPlan": {
        "totalCapital": 100000,
        "maxRiskPct": 1.0,
        "maxRiskAmount": 1000,
        "plannedEntry": 500,
        "plannedStopLoss": 495,
        "riskPerShare": 5,
        "calculatedQuantity": 200
      }
    }
  ],
  "journalEntries": [
    {
      "id": "jrn_001",
      "date": "YYYY-MM-DD",
      "symbol": "EXAMPLEBANK",
      "criteriaScore": "5/5",
      "entry": 500,
      "stopLoss": 495,
      "result": "Profit",
      "pnl": 2000,
      "processFollowed": true,
      "notes": "Waited for 15-min ORB + volume confirmation above VWAP."
    }
  ]
}
```

---

## 4. Built-In Demo Scenarios (Seed Data for Testing)

Include a **"Load Demo Day"** toggle in the app with the two exact walkthroughs from the video so users can test the workflow immediately:

1.  **Demo 1 — Active Trading Day (Result + Sector Momentum):** US markets +1.2%, crude down, GIFT Nifty positive, private bank beats quarterly results and gaps up +4% with high volume, breaks ORB high above VWAP while Nifty is +0.3% (passes 5/5) [[20:40](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1240)]. Sector heatmap adds 2 liquid banking peers [[22:10](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1330)]. Simultaneously includes a +12% small-cap textile stock with only 25,000 average daily volume that gets **Auto-Rejected** on Gate 1 [[22:20](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1340)].
2.  **Demo 2 — Flat / No-Trade Day:** Flat global cues, no major results/news, narrow open, 1%–1.5% moves, mixed sector heatmap, no stock passes Gates 4 and 5 -> triggers the **"Stay in Cash — No-Trade Day"** banner [[22:52](https://www.youtube.com/watch?v=PhLJqqOP2gY&t=1372)].

---

## 5. Ready-to-Paste Build Prompt for Gemini Studio

Copy and paste the block below directly into Gemini Studio to generate the interactive application:

```text
Build a responsive React + Tailwind CSS web application called "Intraday Edge — 5-Point Stock Selector & Trade Planner" for Indian equity intraday traders (currency in ₹ / INR).

Core Architecture & Screens:
1. Top Navigation & Persistent Educational Disclaimer Banner (not investment advice; trading involves market risk). Include a "Load Demo Day" switcher with two pre-built datasets: "Active Banking Momentum Day" and "Flat No-Trade Day".
2. Tab 1 — Daily Routine Dashboard:
   - Interactive 6-step timeline: (1) Pre-Market Macro Prep (US markets, GIFT Nifty, Crude, Dollar Index -> auto sentiment tag), (2) News & Catalyst Scan, (3) Post-Open Candidate Import (Top Gainers/Losers/Volume Shockers), (4) 5-Point Filter Funnel, (5) Final 3-5 Stock Watchlist, (6) Pre-Trade Position Sizing.
   - Sector Heatmap grid showing Strong/Weak/Mixed sectors.
3. Tab 2 — 5-Point Stock Filter & Candidate Funnel:
   - Add new candidate form + interactive 5-gate evaluation card per stock:
     * Gate 1 (Liquidity): Avg Daily Volume input (auto-reject if < 100,000 shares, e.g., 25,000) & Bid-Ask Spread calculator (flag tight vs wide spread).
     * Gate 2 (Volatility): Price, ATR(14), ATR timeframe selector (Daily/15m), auto-calculated ATR % of Price (highlight 1.5%–2% sweet spot), and Beta.
     * Gate 3 (Avoid List): Toggles for Circuit-Prone, T2T (Trade-to-Trade), Low Free-Float (any true = Auto-Reject), and Corporate Action check (splits/bonuses).
     * Gate 4 (Catalyst): Catalyst type (Quarterly Results, Sector News, Global Cues, None) + mandatory "Is this news fresh / not already priced in?" toggle.
     * Gate 5 (Technical Setup): VWAP behavior, 15m/30m ORB breakout + volume confirmation, and Relative Strength vs Nifty %.
   - Automatic Pass/Reject badge. If zero stocks pass all 5 gates, display a prominent "Cash Is a Position — No-Trade Day" state.
4. Tab 3 — Dynamic Watchlist (Hard Cap: 3–5 Stocks) & Position Sizer:
   - Strictly caps active watchlist at 5 stocks with a "Monitor Only (Wait for Strategy)" label.
   - Daily Reset button (prevents static watchlists).
   - Live Risk-First Position Size Calculator per stock: inputs for Total Capital, Max Risk % (default 1%), Entry Price, Stop-Loss Price -> outputs Max Planned Risk (₹), Risk/Share (₹), Exact Quantity = floor(Max Risk / |Entry - SL|), and Capital Deployed. Show a live visual comparison of how a wider SL automatically reduces quantity.
   - Smart Behavioral Guardrail Alerts: trigger contextual warnings for (a) single-sector over-concentration, (b) low-price stock illusion (< ₹50), (c) chasing > 10% extended moves, (d) allocating > 100% capital to one trade.
5. Tab 4 — Process & Trade Journal:
   - Log completed trades or no-trade days with: Date, Stock, Criteria Passed, Entry, SL, P&L, and a mandatory "Process Followed? (Yes/No)" toggle.
   - If a loss is logged, trigger a "Pause & Reset — Avoid Revenge Trading" modal before allowing the next trade entry.
   - Summary stats comparing win rate when Process Followed = Yes vs No.

Persist all state in localStorage. Use clean, modern dark-mode financial UI styling with clear color coding (emerald for pass/strong, amber for warnings/guardrails, rose for reject/risk).
```
