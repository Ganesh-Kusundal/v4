import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  formatInrCurrency,
  SYNTHETIC_SOURCE,
  UNAVAILABLE_SOURCE,
} from "../../shared/format.ts";
import { toDisplaySymbol } from "../../shared/symbols.ts";
import { coreHistoryById, coreLakeCorrelation, coreUniverseSymbols } from "./coreClient.ts";
import { getIntradayScreenerLake, getMarketBreadth } from "./duckdbService.ts";
import type {
  GatewayBar,
  GatewayHistoryBatchItem,
  GatewayHistoryPayload,
  GatewayQuotePayload,
} from "./gateway.ts";
import {
  gatewayDepth,
  gatewayFundamentals,
  gatewayHistoryBatch,
  gatewayHistoryById,
  gatewayIndexId,
  gatewayInstrumentsResolve,
  gatewayNews,
  gatewayQuote,
  gatewayQuoteById,
  gatewayQuotesBatch,
  gatewaySourceLabel,
  gatewaySymbol,
  gatewayYahooSymbol,
  INDIAN_INDEX_ALIASES,
  KNOWN_NON_INDIAN_ROOTS,
} from "./gateway.ts";
import {
  computeOlsBeta,
  computeSessionVwapAndOrb,
  type SessionIntradayMetrics,
} from "./intradayAnalytics.ts";
import {
  openingRange as measuredOpeningRange,
  olsBeta as measuredOlsBeta,
  volumePace as measuredVolumePace,
} from "./intradayIndicators.ts";

export interface OhlcvBar {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

const SYMBOL_PROFILES: Record<string, { base: number; drift: number; vol: number; market: string; sector: string }> = {
  "^NSEI": { base: 24350, drift: 0.13, vol: 0.15, market: "in_equity", sector: "NSE Benchmark" },
  "^NSEBANK": { base: 52100, drift: 0.14, vol: 0.19, market: "in_equity", sector: "Banking Index" },
  "^BSESN": { base: 80150, drift: 0.13, vol: 0.15, market: "in_equity", sector: "BSE Benchmark" },
  "^CNXIT": { base: 43200, drift: 0.15, vol: 0.21, market: "in_equity", sector: "IT Services" },
  "^CNXAUTO": { base: 23800, drift: 0.16, vol: 0.20, market: "in_equity", sector: "Automobiles" },
  "^CNXPHARMA": { base: 22400, drift: 0.14, vol: 0.17, market: "in_equity", sector: "Pharmaceuticals" },
  "^CNXFMCG": { base: 57600, drift: 0.09, vol: 0.14, market: "in_equity", sector: "FMCG" },
  "^CNXMETAL": { base: 9200, drift: 0.12, vol: 0.27, market: "in_equity", sector: "Metals & Mining" },
  "^CNXENERGY": { base: 38900, drift: 0.11, vol: 0.21, market: "in_equity", sector: "Energy & Power" },
  "^INDIAVIX": { base: 14.2, drift: 0.0, vol: 0.55, market: "in_vol", sector: "India Volatility" },
  "RELIANCE.NS": { base: 1295, drift: 0.14, vol: 0.24, market: "in_equity", sector: "Energy & Telecom" },
  "TCS.NS": { base: 4140, drift: 0.12, vol: 0.21, market: "in_equity", sector: "IT Services" },
  "HDFCBANK.NS": { base: 1745, drift: 0.13, vol: 0.20, market: "in_equity", sector: "Banking" },
  "ICICIBANK.NS": { base: 1285, drift: 0.16, vol: 0.22, market: "in_equity", sector: "Banking" },
  "INFY.NS": { base: 1860, drift: 0.14, vol: 0.24, market: "in_equity", sector: "IT Services" },
  "SBIN.NS": { base: 825, drift: 0.16, vol: 0.28, market: "in_equity", sector: "PSU Banking" },
  "AXISBANK.NS": { base: 1165, drift: 0.14, vol: 0.25, market: "in_equity", sector: "Banking" },
  "TATAMOTORS.NS": { base: 810, drift: 0.18, vol: 0.32, market: "in_equity", sector: "Automobiles" },
  "ITC.NS": { base: 478, drift: 0.10, vol: 0.18, market: "in_equity", sector: "FMCG" },
  "LT.NS": { base: 3610, drift: 0.15, vol: 0.24, market: "in_equity", sector: "Infrastructure" },
  "SUNPHARMA.NS": { base: 1820, drift: 0.15, vol: 0.21, market: "in_equity", sector: "Pharmaceuticals" },
  "TATASTEEL.NS": { base: 146, drift: 0.12, vol: 0.31, market: "in_equity", sector: "Metals & Mining" },
  "BHARTIARTL.NS": { base: 1620, drift: 0.18, vol: 0.22, market: "in_equity", sector: "Telecom" },
  "BAJFINANCE.NS": { base: 6850, drift: 0.15, vol: 0.26, market: "in_equity", sector: "Financial Services" },
  "KOTAKBANK.NS": { base: 1790, drift: 0.12, vol: 0.21, market: "in_equity", sector: "Banking" },
  "MARUTI.NS": { base: 11850, drift: 0.14, vol: 0.20, market: "in_equity", sector: "Automobiles" },
  "HINDUNILVR.NS": { base: 2490, drift: 0.09, vol: 0.16, market: "in_equity", sector: "FMCG" },
  "WIPRO.NS": { base: 565, drift: 0.12, vol: 0.23, market: "in_equity", sector: "IT Services" },
  "NTPC.NS": { base: 392, drift: 0.15, vol: 0.24, market: "in_equity", sector: "Energy & Power" },
  "TITAN.NS": { base: 3320, drift: 0.16, vol: 0.23, market: "in_equity", sector: "Consumer Discretionary" },
  "CIPLA.NS": { base: 1525, drift: 0.14, vol: 0.19, market: "in_equity", sector: "Pharmaceuticals" },
  "DRREDDY.NS": { base: 1245, drift: 0.13, vol: 0.19, market: "in_equity", sector: "Pharmaceuticals" },
  "HINDALCO.NS": { base: 668, drift: 0.14, vol: 0.28, market: "in_equity", sector: "Metals & Mining" },
  "JSWSTEEL.NS": { base: 965, drift: 0.14, vol: 0.26, market: "in_equity", sector: "Metals & Mining" },
  "DLF.NS": { base: 845, drift: 0.18, vol: 0.30, market: "in_equity", sector: "Realty" },
  "HCLTECH.NS": { base: 1840, drift: 0.15, vol: 0.22, market: "in_equity", sector: "IT Services" },
  "^CNXREALTY": { base: 1015, drift: 0.17, vol: 0.27, market: "in_equity", sector: "Realty" },
  "GOLDBEES.NS": { base: 64.5, drift: 0.12, vol: 0.14, market: "in_equity", sector: "Gold ETF (INR)" },
  "NIFTYBEES.NS": { base: 272, drift: 0.13, vol: 0.15, market: "in_equity", sector: "Nifty 50 ETF" },
  "BANKBEES.NS": { base: 525, drift: 0.14, vol: 0.19, market: "in_equity", sector: "Bank Nifty ETF" },
  "USDINR=X": { base: 84.4, drift: 0.02, vol: 0.045, market: "forex", sector: "INR FX" },
  AAPL: { base: 215, drift: 0.14, vol: 0.24, market: "us_equity", sector: "Information Technology" },
  MSFT: { base: 420, drift: 0.15, vol: 0.22, market: "us_equity", sector: "Information Technology" },
  NVDA: { base: 132, drift: 0.34, vol: 0.44, market: "us_equity", sector: "Semiconductors" },
  GOOGL: { base: 175, drift: 0.16, vol: 0.26, market: "us_equity", sector: "Communication Services" },
  AMZN: { base: 198, drift: 0.18, vol: 0.28, market: "us_equity", sector: "Consumer Discretionary" },
  META: { base: 560, drift: 0.22, vol: 0.32, market: "us_equity", sector: "Communication Services" },
  TSLA: { base: 285, drift: 0.20, vol: 0.52, market: "us_equity", sector: "Consumer Discretionary" },
  SPY: { base: 580, drift: 0.11, vol: 0.15, market: "us_equity", sector: "Broad Market ETF" },
  QQQ: { base: 495, drift: 0.15, vol: 0.20, market: "us_equity", sector: "Tech Index ETF" },
  DIA: { base: 432, drift: 0.09, vol: 0.13, market: "us_equity", sector: "Industrials Index ETF" },
  IWM: { base: 226, drift: 0.10, vol: 0.22, market: "us_equity", sector: "Small Cap Index ETF" },
  TLT: { base: 92, drift: -0.02, vol: 0.14, market: "us_equity", sector: "Fixed Income ETF" },
  GLD: { base: 245, drift: 0.12, vol: 0.14, market: "us_equity", sector: "Commodities ETF" },
  "BTC-USD": { base: 86000, drift: 0.38, vol: 0.58, market: "crypto", sector: "Digital Assets" },
  "BTC/USDT": { base: 86000, drift: 0.38, vol: 0.58, market: "crypto", sector: "Digital Assets" },
  "ETH-USD": { base: 3150, drift: 0.28, vol: 0.64, market: "crypto", sector: "Digital Assets" },
  "ETH/USDT": { base: 3150, drift: 0.28, vol: 0.64, market: "crypto", sector: "Digital Assets" },
  "SOL-USD": { base: 210, drift: 0.42, vol: 0.78, market: "crypto", sector: "Digital Assets" },
  "CL=F": { base: 71, drift: 0.02, vol: 0.32, market: "futures", sector: "Commodities" },
  "BZ=F": { base: 74.5, drift: 0.02, vol: 0.31, market: "futures", sector: "Commodities" },
  "GC=F": { base: 2680, drift: 0.12, vol: 0.15, market: "futures", sector: "Commodities" },
  "DX-Y.NYB": { base: 105.5, drift: 0.01, vol: 0.085, market: "forex", sector: "Currency Index" },
  "EURUSD=X": { base: 1.08, drift: 0.0, vol: 0.07, market: "forex", sector: "FX Rate" },
  "^GSPC": { base: 5890, drift: 0.11, vol: 0.15, market: "us_equity", sector: "US Benchmark" },
  "^IXIC": { base: 18950, drift: 0.15, vol: 0.21, market: "us_equity", sector: "US Tech Index" },
  "^DJI": { base: 43800, drift: 0.09, vol: 0.13, market: "us_equity", sector: "US Blue Chip" },
  "^FTSE": { base: 8250, drift: 0.07, vol: 0.13, market: "eu_equity", sector: "UK Benchmark" },
  "^N225": { base: 38900, drift: 0.10, vol: 0.20, market: "jp_equity", sector: "Japan Benchmark" },
  "^GDAXI": { base: 19400, drift: 0.09, vol: 0.16, market: "eu_equity", sector: "Germany Benchmark" },
  "^VIX": { base: 15.8, drift: 0.0, vol: 0.65, market: "us_vol", sector: "Volatility Index" },
  XLK: { base: 232, drift: 0.16, vol: 0.22, market: "us_equity", sector: "Technology" },
  XLF: { base: 48, drift: 0.12, vol: 0.18, market: "us_equity", sector: "Financials" },
  XLV: { base: 149, drift: 0.09, vol: 0.14, market: "us_equity", sector: "Healthcare" },
  XLE: { base: 92, drift: 0.08, vol: 0.25, market: "us_equity", sector: "Energy" },
  XLY: { base: 210, drift: 0.13, vol: 0.21, market: "us_equity", sector: "Consumer Discretionary" },
  XLI: { base: 138, drift: 0.11, vol: 0.17, market: "us_equity", sector: "Industrials" },
  XLP: { base: 82, drift: 0.07, vol: 0.12, market: "us_equity", sector: "Consumer Staples" },
};

// The index alias table and the non-IN root list live in gateway.ts, next to the
// instrument-id layer that resolves them (GATEWAY_INDEX_IDS).

export function normalizeIndianSymbol(symbol: string): string {
  const s = symbol.trim().toUpperCase();
  if (INDIAN_INDEX_ALIASES[s]) return INDIAN_INDEX_ALIASES[s];
  if (s.startsWith("^") || s.includes(".") || s.includes("=") || s.includes("-") || s.includes("/")) {
    return s;
  }
  if (/^\d{6}$/.test(s)) return s; // 6-digit A-share code handled separately
  if (KNOWN_NON_INDIAN_ROOTS.has(s)) return s;
  return `${s}.NS`;
}

// The INR formatter lives in `shared/format.ts` (one implementation for both
// tiers); re-exported here so existing backend importers keep their path.
export { formatInrCurrency } from "../../shared/format.ts";

function hashSeed(input: string): number {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < input.length; i++) {
    h ^= input.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function normalSample(rng: () => number): number {
  const u1 = Math.max(1e-9, rng());
  const u2 = rng();
  return Math.sqrt(-2 * Math.log(u1)) * Math.cos(2 * Math.PI * u2);
}

export function inferAssetClass(symbol: string): string {
  const s = symbol.trim().toUpperCase();
  if (SYMBOL_PROFILES[s]) return SYMBOL_PROFILES[s].market;
  if (/\.(NS|BO)$/.test(s) || /^\^(NSE|CNX|BSE|INDIA)/.test(s)) return "in_equity";
  if (/^\d{6}\.(SH|SZ|BJ)$/.test(s) || /^\d{6}$/.test(s)) return "a_share";
  if (/\.HK$/.test(s)) return "hk_equity";
  if (/(USDT|USD|BTC|ETH|SOL)/.test(s) && (s.includes("-") || s.includes("/"))) return "crypto";
  if (s.includes("=X")) return "forex";
  if (s.includes("=F")) return "futures";
  return "in_equity";
}

export function inferSector(symbol: string): string {
  const s = symbol.trim().toUpperCase();
  if (SYMBOL_PROFILES[s]) return SYMBOL_PROFILES[s].sector;
  const cls = inferAssetClass(s);
  if (cls === "in_equity") return "Indian Equities (NSE/BSE)";
  if (cls === "crypto") return "Digital Assets";
  if (cls === "a_share") return "CSI Equities";
  if (cls === "hk_equity") return "Hang Seng Equities";
  if (cls === "forex") return "FX Rate";
  if (cls === "futures") return "Commodities";
  return "Equities";
}

function tradingDates(days: number, endDateStr = "2026-11-20"): string[] {
  const out: string[] = [];
  const d = new Date(`${endDateStr}T00:00:00Z`);
  while (out.length < days) {
    const dow = d.getUTCDay();
    if (dow !== 0 && dow !== 6) {
      out.push(d.toISOString().slice(0, 10));
    }
    d.setUTCDate(d.getUTCDate() - 1);
  }
  return out.reverse();
}

const cache = new Map<string, { bars: OhlcvBar[]; source: string; fetchedAt: number }>();

export function resetMarketDataCache(): void {
  cache.clear();
  lakeScreenerCache = null;
  lakeScreenerInFlight = null;
  indianScreenerResponseCache = null;
}

export function generateSyntheticSeries(symbol: string, days: number, endDateStr = "2026-11-20"): OhlcvBar[] {
  const s = symbol.trim().toUpperCase();
  const profile = SYMBOL_PROFILES[s] ?? {
    base: 50 + (hashSeed(s) % 250),
    drift: 0.08 + ((hashSeed(s) % 16) - 6) * 0.015,
    vol: 0.22 + (hashSeed(s) % 20) * 0.012,
    market: inferAssetClass(s),
    sector: inferSector(s),
  };
  const dates = tradingDates(days, endDateStr);
  const marketRng = mulberry32(hashSeed(`market_factor_${profile.market}`));
  const idioRng = mulberry32(hashSeed(`idio_${s}`));
  const dt = 1 / 252;
  const beta = s === "TLT" ? -0.35 : s === "GLD" ? 0.15 : 0.72;
  let price = profile.base * 0.82;
  const bars: OhlcvBar[] = [];

  for (let i = 0; i < dates.length; i++) {
    // Inject a mild stress regime around 60%-72% of the window for realistic correlation clustering
    const inStress = i > Math.floor(dates.length * 0.6) && i < Math.floor(dates.length * 0.72);
    const mShock = normalSample(marketRng) * (inStress ? 1.85 : 1.0);
    const iShock = normalSample(idioRng);
    const z = beta * mShock + Math.sqrt(Math.max(0.05, 1 - beta * beta)) * iShock;
    const ret = (profile.drift - 0.5 * profile.vol * profile.vol) * dt + profile.vol * Math.sqrt(dt) * z - (inStress ? 0.0025 : 0);
    const open = price;
    const close = Math.max(0.5, open * Math.exp(ret));
    const spread = Math.abs(close - open) + open * profile.vol * Math.sqrt(dt) * (0.35 + Math.abs(idioRng()) * 0.5);
    const high = Math.max(open, close) + spread * 0.45;
    const low = Math.max(0.2, Math.min(open, close) - spread * 0.45);
    const volume = Math.round((2_000_000 + (hashSeed(s) % 12_000_000)) * (0.7 + Math.abs(z) * 0.45));
    bars.push({
      time: dates[i],
      open: Number(open.toFixed(4)),
      high: Number(high.toFixed(4)),
      low: Number(low.toFixed(4)),
      close: Number(close.toFixed(4)),
      volume,
    });
    price = close;
  }
  return bars;
}

// The gateway's history window is timestamp-typed: a bare date answers 400
// ("timestamp must include a UTC offset"), so day bounds carry the IST offset.
function gatewayDayIso(isoDate: string, endOfDay = false): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(isoDate)) return isoDate;
  return endOfDay ? `${isoDate}T23:59:59+05:30` : `${isoDate}T00:00:00+05:30`;
}

const IST_OFFSET_MS = 5.5 * 3600 * 1000;

// Broker feeds mix second- and millisecond-epoch stamps; anything under 1e11
// is seconds.
function toEpochMs(raw: number): number {
  return raw > 1e11 ? raw : raw * 1000;
}

// A broker leg can quote a close without the rest of the candle; null reads as
// 0 and a missing key as NaN, so both fall back rather than drawing a 0-high or
// NaN bar.
function numOr(v: unknown, fallback: number): number {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

// The session a bar belongs to: an ISO stamp is read in its own offset (the
// gateway labels a proxied bar with the day it covers), an epoch stamp is read in
// IST because a broker candle is stamped at session midnight, which is the
// previous day in UTC.
function barSessionDay(t: number | string): string | null {
  if (typeof t === "string") {
    const day = /^(\d{4}-\d{2}-\d{2})/.exec(t.trim());
    if (day) return day[1];
    const ms = Date.parse(t);
    return Number.isFinite(ms) ? new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10) : null;
  }
  const ms = toEpochMs(t);
  return Number.isFinite(ms) && ms > 0 ? new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10) : null;
}

/**
 * The one session-aware baseline rule, shared by the quote summary and the sector
 * heatmap: the newest bar that *closed* before the session being priced. The
 * newest bar of a series is often that very session (a partial candle intraday)
 * and an older one is a holiday, so reading the series positionally measures a
 * two-session move. Null means "no honest baseline" — never 0.
 */
function prevSessionClose(bars: OhlcvBar[], sessionDay: string | null): number | null {
  if (!sessionDay) return null;
  return [...bars].reverse().find((b) => b.time < sessionDay)?.close ?? null;
}

function isWeekendDateIso(isoDate: string): boolean {
  const parts = isoDate.split("-").map(Number);
  if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return false;
  const dow = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2])).getUTCDay();
  return dow === 0 || dow === 6;
}

/**
 * Spec 0006 AC-1 session-day rule, exported for both pricing sites and tests:
 * the newest bar date wins; a quote stamp day is used only when a bar exists
 * on that exact date. A stamp on a day with no bar (weekend, holiday, or a
 * series that lagged the live session) never moves the session day, the
 * baseline choice, or `as_of`.
 *
 * The live-lag weekday case is the one deliberate exception handled inside
 * `resolveQuoteSessionDay` below: when the series ends the session before a
 * weekday quote, that quote is genuinely pricing a newer session whose
 * partial bar has not landed yet, and the last bar becomes its baseline via
 * `prevSessionClose`. Weekend stamps never take that path.
 */
export function sessionDayFromBars(bars: OhlcvBar[], quoteTs?: number): string | null {
  const lastBar = bars[bars.length - 1];
  const barDay = lastBar ? barSessionDay(lastBar.time) : null;
  if (typeof quoteTs !== "number" || quoteTs <= 0) return barDay;
  const stampDay = barSessionDay(quoteTs);
  if (!stampDay) return barDay;
  return bars.some((b) => b.time === stampDay) ? stampDay : barDay;
}

/**
 * Resolve the true market session YYYY-MM-DD a gateway quote belongs to.
 * Brokers like Upstox stamp REST quotes with the current wall-clock timestamp on
 * weekends/holidays while leaving `prev_close: null` and repeating the last closed
 * daily candle. If `quote.ts` falls on a weekend (or repeats `lastBar` with no
 * `prev_close`), snap `sessionDay` to `lastBar.time` so `prevSessionClose` does
 * not compare Friday's close against itself and report a bogus 0.00% move.
 * Otherwise the AC-1 rule in `sessionDayFromBars` decides, with one live-lag
 * exception: a weekday stamp newer than every bar prices that newer session
 * (its partial daily bar has not landed in the series yet) and the newest bar
 * closes as its baseline.
 */
function resolveQuoteSessionDay(
  quote: GatewayQuotePayload | null | undefined,
  bars: OhlcvBar[],
): string | null {
  const lastBar = bars[bars.length - 1];
  const ts = quote?.ts;
  if (typeof ts !== "number" || ts <= 0) {
    return sessionDayFromBars(bars);
  }
  const quoteDay = barSessionDay(ts);
  if (!quoteDay) {
    return sessionDayFromBars(bars);
  }
  if (lastBar && quoteDay > lastBar.time) {
    const ltp = quote?.ltp;
    const closeMatch =
      typeof ltp === "number" &&
      Number.isFinite(ltp) &&
      Math.abs(ltp - lastBar.close) <= Math.max(0.05, lastBar.close * 0.0002);
    const openMatch =
      typeof quote?.ohlc?.open !== "number" ||
      !Number.isFinite(quote.ohlc.open) ||
      Math.abs(quote.ohlc.open - lastBar.open) <= Math.max(0.05, lastBar.open * 0.0002);
    if (isWeekendDateIso(quoteDay) || (quote?.prev_close == null && closeMatch && openMatch)) {
      return sessionDayFromBars(bars);
    }
    // Live-lag weekday: the quote prices a session with no bar yet. Keep the
    // stamp day only on weekdays; a non-trading stamp day falls back to bars.
    if (!isWeekendDateIso(quoteDay)) return quoteDay;
    return sessionDayFromBars(bars);
  }
  // Stamp day is not newer than every bar. AC-1 decides: the stamp day wins
  // only when a bar exists on that exact date; otherwise the newest bar day
  // stands (a stale stamp from before the series can never date the quote).
  return sessionDayFromBars(bars, ts);
}

function gatewayBarsToOhlcv(bars: GatewayBar[]): OhlcvBar[] {
  const byDay = new Map<string, OhlcvBar>();
  for (const b of bars) {
    const time = barSessionDay(b.t);
    const close = Number(b.c);
    if (!time || !Number.isFinite(close) || close <= 0) continue;
    byDay.set(time, {
      time,
      open: numOr(b.o, close),
      high: numOr(b.h, close),
      low: numOr(b.l, close),
      close,
      volume: Math.round(Number(b.v) || 0),
    });
  }
  return [...byDay.values()].sort((a, b) => a.time.localeCompare(b.time));
}

const SERIES_BUDGET_MS = 1500;
const BATCH_PREFETCH_BUDGET_MS = 8000;

/**
 * How long a cached series may be reused. Real gateway candles earn ten
 * minutes; a `local_sim` series is fabricated, so it is re-tried against the
 * gateway as soon as it can answer instead of serving invented bars for ten
 * minutes after a blip.
 */
function seriesTtlMs(source: string): number {
  return source === SYNTHETIC_SOURCE || source === UNAVAILABLE_SOURCE ? 30_000 : 10 * 60 * 1000;
}

function isLiveSeriesSource(source: string): boolean {
  return source !== SYNTHETIC_SOURCE && source !== UNAVAILABLE_SOURCE;
}

/**
 * Calendar days that hold `sessions` trading sessions, with a margin for
 * holidays. Asking the gateway for exactly `sessions` calendar days returns
 * ~0.7×`sessions` bars, which then gets labelled with the longer period.
 */
function calendarDaysForSessions(sessions: number): number {
  return Math.ceil(sessions * 1.5) + 10;
}

/** The newest `sessions` bars — what the requested window actually means. */
function trimSessions(bars: OhlcvBar[], sessions: number): OhlcvBar[] {
  return bars.length > sessions ? bars.slice(-sessions) : bars;
}

// The gateway's history answers in 4-17s (broker fan-out), so a chart must not
// wait for it: give it a short budget, fall through to the next id when it
// misses, and still adopt the gateway bars into the series cache when they land
// late — the next read inside the TTL is real data without paying the latency
// again.
async function serveGatewaySeries(
  key: string,
  gwCall: Promise<GatewayHistoryPayload | null>,
  source: string,
): Promise<{ bars: OhlcvBar[]; source: string } | null> {
  const adopt = (payload: GatewayHistoryPayload | null) => {
    if (!payload || !Array.isArray(payload.bars)) return null;
    try {
      const bars = gatewayBarsToOhlcv(payload.bars);
      if (bars.length < 5) return null;
      cache.set(key, { bars, source, fetchedAt: Date.now() });
      return { bars, source };
    } catch {
      // This also runs fire-and-forget on the late path, where a throw would
      // surface as an unhandled rejection and take the process with it.
      return null;
    }
  };
  void gwCall.then(adopt, () => null);
  const within = await Promise.race([
    gwCall,
    new Promise<null>((resolve) => setTimeout(() => resolve(null), SERIES_BUDGET_MS)),
  ]);
  return adopt(within);
}

/**
 * Instrument ids to try for an app symbol, in order: the broker id when the
 * token is an Indian equity/F&O symbol, then the gateway's own id for it —
 * `IDX:` for an index, `YH:` for everything else.
 */
export function gatewaySeriesIds(raw: string, includeBrokerId = true): string[] {
  const idx = gatewayIndexId(raw);
  if (idx) return [idx];
  const ids: string[] = [];
  const broker = includeBrokerId ? gatewaySymbol(raw) : null;
  if (broker) ids.push(broker);
  const proxied = gatewayYahooSymbol(raw);
  if (proxied && !ids.includes(proxied)) ids.push(proxied);
  return ids;
}

async function prefetchSeriesBatch(symbols: string[], days: number): Promise<void> {
  const from = gatewayDayIso(
    new Date(Date.now() - calendarDaysForSessions(days) * 86_400_000).toISOString().slice(0, 10),
  );
  const pending: Array<{ cacheKey: string; id: string; sourceLabel: string }> = [];
  const seenIds = new Set<string>();

  for (const rawSym of symbols) {
    const resolved = normalizeIndianSymbol(rawSym);
    const cacheKey = `${resolved}_${days}`;
    const hit = cache.get(cacheKey);
    if (hit && Date.now() - hit.fetchedAt < seriesTtlMs(hit.source) && isLiveSeriesSource(hit.source)) {
      continue;
    }
    const id = gatewaySeriesIds(resolved)[0];
    if (!id || seenIds.has(id)) continue;
    seenIds.add(id);
    pending.push({ cacheKey, id, sourceLabel: gatewaySourceLabel(id) });
  }

  if (pending.length === 0) return;

  // Isolate broker/index calls from Yahoo (`YH:`) so a slow or 429 Yahoo quote
  // never stalls Indian index/equity batches.
  const runBatchGroup = async (group: typeof pending) => {
    if (group.length === 0) return;
    const batchPromise = gatewayHistoryBatch(
      group.map((entry) => ({
        instrument_id: entry.id,
        timeframe: "1d",
        from,
      })),
    );

    const adopt = (items: GatewayHistoryBatchItem[]) => {
      if (!Array.isArray(items) || items.length === 0) return;
      const byId = new Map<string, GatewayHistoryPayload>();
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        if (!item || !("bars" in item) || !Array.isArray(item.bars)) continue;
        const keyId = typeof item.instrument === "string" && item.instrument ? item.instrument : group[i]?.id;
        if (keyId) byId.set(keyId, item);
      }
      for (const entry of group) {
        const payload = byId.get(entry.id);
        if (!payload) continue;
        try {
          const bars = gatewayBarsToOhlcv(payload.bars);
          if (bars.length >= 5) {
            cache.set(entry.cacheKey, { bars, source: entry.sourceLabel, fetchedAt: Date.now() });
          }
        } catch {
          // Ignore malformed batch element on background adopt path
        }
      }
    };

    void batchPromise.then(adopt, () => null);
    const resolved = await Promise.race([
      batchPromise,
      new Promise<GatewayHistoryBatchItem[]>((resolve) => setTimeout(() => resolve([]), BATCH_PREFETCH_BUDGET_MS)),
    ]);
    adopt(resolved);
  };

  const brokerGroup = pending.filter((p) => !p.id.startsWith("YH:"));
  const yahooGroup = pending.filter((p) => p.id.startsWith("YH:"));
  await Promise.all([runBatchGroup(brokerGroup), runBatchGroup(yahooGroup)]);
}

export async function loadMarketSeries(
  symbol: string,
  days = 180,
  opts: { allowSyntheticFallback?: boolean } = {},
): Promise<{ bars: OhlcvBar[]; source: string }> {
  const allowSynthetic = Boolean(opts.allowSyntheticFallback);
  const resolved = normalizeIndianSymbol(symbol);
  const key = `${resolved}_${days}`;
  const hit = cache.get(key);
  if (hit && Date.now() - hit.fetchedAt < seriesTtlMs(hit.source)) {
    if (
      isLiveSeriesSource(hit.source) ||
      (hit.source === SYNTHETIC_SOURCE && allowSynthetic) ||
      (hit.source === UNAVAILABLE_SOURCE && !allowSynthetic)
    ) {
      return { bars: trimSessions(hit.bars, days), source: hit.source };
    }
  }
  // Gateway-first: broker/index gateway leg first, then Core's Parquet
  // datalake for Indian equities, then Yahoo (`YH:`) only if neither answered,
  // and finally unavailable (or local_sim when explicitly opted-in).
  const from = gatewayDayIso(
    new Date(Date.now() - calendarDaysForSessions(days) * 86_400_000).toISOString().slice(0, 10),
  );
  const ids = gatewaySeriesIds(resolved);
  for (const id of ids.filter((cand) => !cand.startsWith("YH:"))) {
    const gw = await serveGatewaySeries(key, gatewayHistoryById(id, "1d", from), gatewaySourceLabel(id));
    if (gw) return { bars: trimSessions(gw.bars, days), source: gw.source };
  }

  const coreId = gatewaySymbol(resolved);
  if (coreId) {
    const core = await coreHistoryById(coreId, "1D", from.slice(0, 10));
    if (core && core.bars.length >= 5) {
      const trimmed = trimSessions(core.bars, days);
      cache.set(key, { bars: trimmed, source: core.source, fetchedAt: Date.now() });
      return { bars: trimmed, source: core.source };
    }
  }

  for (const id of ids.filter((cand) => cand.startsWith("YH:"))) {
    const gw = await serveGatewaySeries(key, gatewayHistoryById(id, "1d", from), gatewaySourceLabel(id));
    if (gw) return { bars: trimSessions(gw.bars, days), source: gw.source };
  }

  if (allowSynthetic) {
    const synth = generateSyntheticSeries(resolved, days);
    cache.set(key, { bars: synth, source: SYNTHETIC_SOURCE, fetchedAt: Date.now() });
    return { bars: trimSessions(synth, days), source: SYNTHETIC_SOURCE };
  }

  cache.set(key, { bars: [], source: UNAVAILABLE_SOURCE, fetchedAt: Date.now() });
  return { bars: [], source: UNAVAILABLE_SOURCE };
}

export interface IntradayBar {
  time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

/** IST wall-clock ISO (`2026-12-04T09:15:00`) for an epoch stamp. */
function epochMsToIstIso(ms: number): string | null {
  if (!Number.isFinite(ms) || ms <= 0) return null;
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 19);
}

/**
 * Session intraday bars for one IST session day (spec 0006 Task 2). The
 * request window starts one minute before 09:15 IST because Dhan drops the
 * 09:15 bar when a request starts exactly at 09:15. Bars are filtered to
 * sessionDay 09:15:00-15:30:00 inclusive of bar starts, sorted ascending,
 * and deduped by stamp keeping the last sample. No daily-cache entry is
 * written under the daily key. A gateway miss returns empty bars with the
 * unavailable source — never fabricated candles.
 */
export async function loadIntradayBars(
  symbol: string,
  timeframe: "5m" | "15m",
  sessionDay: string,
): Promise<{ bars: IntradayBar[]; source: string }> {
  const from = `${sessionDay}T09:14:00+05:30`;
  const to = `${sessionDay}T15:30:00+05:30`;
  const sessionStart = `${sessionDay}T09:15:00`;
  const sessionEnd = `${sessionDay}T15:30:00`;
  for (const id of gatewaySeriesIds(symbol)) {
    const payload = await gatewayHistoryById(id, timeframe, from, to).catch(() => null);
    if (!payload || !Array.isArray(payload.bars)) continue;
    const byTime = new Map<string, IntradayBar>();
    for (const b of payload.bars) {
      // Gateway intraday stamps are epoch (ms or s); an ISO string stamp is
      // parsed as-is. Both read as IST wall clock below.
      const ms =
        typeof b.t === "string"
          ? Date.parse(b.t)
          : Number.isFinite(Number(b.t)) && Number(b.t) > 0
            ? toEpochMs(Number(b.t))
            : NaN;
      const time = epochMsToIstIso(ms);
      const close = Number(b.c);
      if (!time || !Number.isFinite(close) || close <= 0) continue;
      if (time < sessionStart || time > sessionEnd) continue;
      byTime.set(time, {
        time,
        open: numOr(b.o, close),
        high: numOr(b.h, close),
        low: numOr(b.l, close),
        close,
        volume: Math.round(Number(b.v) || 0),
      });
    }
    const bars = [...byTime.values()].sort((a, b) => a.time.localeCompare(b.time));
    if (bars.length > 0) return { bars, source: gatewaySourceLabel(id) };
  }
  return { bars: [], source: UNAVAILABLE_SOURCE };
}

export async function loadMarketSeriesByDateRange(
  symbol: string,
  startDate: string,
  endDate: string,
  warmupTradingDays = 60,
  opts: { allowSyntheticFallback?: boolean } = {},
): Promise<{ bars: OhlcvBar[]; source: string }> {
  const allowSynthetic = Boolean(opts.allowSyntheticFallback);
  const normalized = normalizeIndianSymbol(symbol);
  const key = `${symbol.trim().toUpperCase()}_${startDate}_${endDate}_${warmupTradingDays}`;
  const hit = cache.get(key);
  if (hit && Date.now() - hit.fetchedAt < seriesTtlMs(hit.source)) {
    if (
      isLiveSeriesSource(hit.source) ||
      (hit.source === SYNTHETIC_SOURCE && allowSynthetic) ||
      (hit.source === UNAVAILABLE_SOURCE && !allowSynthetic)
    ) {
      return { bars: hit.bars, source: hit.source };
    }
  }

  for (const id of gatewaySeriesIds(symbol)) {
    const gw = await serveGatewaySeries(
      key,
      gatewayHistoryById(id, "1d", gatewayDayIso(startDate), gatewayDayIso(endDate, true)),
      gatewaySourceLabel(id),
    );
    if (gw) return gw;
  }

  const coreId = gatewaySymbol(normalized);
  if (coreId) {
    const core = await coreHistoryById(coreId, "1D", startDate, endDate);
    if (core && core.bars.length >= 5) {
      cache.set(key, { bars: core.bars, source: core.source, fetchedAt: Date.now() });
      return core;
    }
  }

  if (allowSynthetic) {
    const startMs = Date.parse(`${startDate}T00:00:00Z`);
    const endMs = Date.parse(`${endDate}T00:00:00Z`);
    const calendarDays = Math.max(10, Math.round((endMs - startMs) / (86400 * 1000)));
    const approxTradingDays = Math.min(2600, Math.ceil(calendarDays * 0.72) + warmupTradingDays + 10);
    const synth = generateSyntheticSeries(symbol, approxTradingDays, endDate);
    cache.set(key, { bars: synth, source: SYNTHETIC_SOURCE, fetchedAt: Date.now() });
    return { bars: synth, source: SYNTHETIC_SOURCE };
  }

  cache.set(key, { bars: [], source: UNAVAILABLE_SOURCE, fetchedAt: Date.now() });
  return { bars: [], source: UNAVAILABLE_SOURCE };
}

function rankArray(values: number[]): number[] {
  const indexed = values.map((v, i) => ({ v, i })).sort((a, b) => a.v - b.v);
  const ranks = new Array<number>(values.length);
  for (let i = 0; i < indexed.length; ) {
    let j = i;
    while (j + 1 < indexed.length && indexed[j + 1].v === indexed[i].v) j++;
    const avgRank = (i + j) / 2 + 1;
    for (let k = i; k <= j; k++) ranks[indexed[k].i] = avgRank;
    i = j + 1;
  }
  return ranks;
}

export function computeCorr(x: number[], y: number[], method: "pearson" | "spearman" = "pearson"): number | null {
  if (x.length !== y.length || x.length < 3) return null;
  const a = method === "spearman" ? rankArray(x) : x;
  const b = method === "spearman" ? rankArray(y) : y;
  const n = a.length;
  const meanA = a.reduce((s, v) => s + v, 0) / n;
  const meanB = b.reduce((s, v) => s + v, 0) / n;
  let num = 0;
  let denA = 0;
  let denB = 0;
  for (let i = 0; i < n; i++) {
    const da = a[i] - meanA;
    const db = b[i] - meanB;
    num += da * db;
    denA += da * da;
    denB += db * db;
  }
  if (denA <= 1e-14 || denB <= 1e-14) return null;
  return Number(Math.max(-1, Math.min(1, num / Math.sqrt(denA * denB))).toFixed(4));
}

export async function computeCorrelationAnalysis(
  codesRaw: string,
  days = 180,
  method: "pearson" | "spearman" = "pearson",
  includeRegime = true,
) {
  const requested = codesRaw
    .split(/[,\s]+/)
    .map((c) => c.trim().toUpperCase())
    .filter(Boolean);
  const uniqueCodes = Array.from(new Set(requested));
  const seriesMap = new Map<string, OhlcvBar[]>();
  const diagnostics: Record<
    string,
    { symbol: string; market: string; source: string | null; attempts: Array<{ source: string; reason: "source_unavailable" | "fetch_failed" | "no_data" }> }
  > = {};

  // Fast path: Core computes correlation directly over the DuckDB Parquet datalake.
  // Only fall back to per-symbol gateway diagnostics for symbols absent from Core.
  const coreResult = await coreLakeCorrelation({
    codes: uniqueCodes,
    days,
    method,
    include_regime: includeRegime,
  }, 45_000).catch(() => null);

  const coreCoverage = (coreResult?.coverage ?? {}) as Record<string, unknown>;
  const coreMissing = new Set(((coreCoverage.missing as string[] | undefined) ?? []));
  const missing: string[] = [];

  if (coreResult) {
    for (const sym of uniqueCodes) {
      const isMissing = coreMissing.has(sym);
      if (isMissing) missing.push(sym);
      diagnostics[sym] = {
        symbol: sym,
        market: inferAssetClass(sym),
        source: isMissing ? null : "datalake",
        attempts: isMissing
          ? [{ source: "datalake", reason: "no_data" as const }]
          : [],
      };
    }
    return {
      correlation: coreResult.correlation as { labels: string[]; matrix: (number | null)[][] },
      regime: (coreResult.regime ?? null) as Record<string, unknown> | null,
      errors: {},
      coverage: {
        requested: uniqueCodes,
        missing,
        observations: Number(coreCoverage.observations ?? 0),
        first_date: (coreCoverage.first_date as string | null) ?? null,
        last_date: (coreCoverage.last_date as string | null) ?? null,
        diagnostics,
      },
    };
  }

  await Promise.all(
    uniqueCodes.map(async (sym) => {
      const { bars, source } = await loadMarketSeries(sym, Math.max(40, days));
      seriesMap.set(sym, bars);
      const isUnavailable = source === UNAVAILABLE_SOURCE || source === SYNTHETIC_SOURCE || bars.length < 2;
      if (isUnavailable) missing.push(sym);
      const failed = isUnavailable
        ? gatewaySeriesIds(normalizeIndianSymbol(sym)).map((id) => ({
            source: gatewaySourceLabel(id),
            reason: "source_unavailable" as const,
          }))
        : [];
      diagnostics[sym] = {
        symbol: sym,
        market: inferAssetClass(sym),
        source: isUnavailable ? null : source,
        attempts: failed,
      };
    }),
  );

  // P2: no local correlation math. Without a core result the matrix is
  // honestly unavailable (nulls) while diagnostics still explain why.
  return {
    correlation: {
      labels: uniqueCodes,
      matrix: uniqueCodes.map(() => uniqueCodes.map(() => null)),
    },
    regime: null,
    errors: {},
    coverage: {
      requested: uniqueCodes,
      missing,
      observations: 0,
      first_date: null,
      last_date: null,
      diagnostics,
    },
  };
}


export type OverviewRange = "1M" | "3M" | "6M" | "1Y";

const RANGE_DAYS: Record<OverviewRange, number> = {
  "1M": 22,
  "3M": 65,
  "6M": 130,
  "1Y": 252,
};

const BENCHMARK_SPECS = [
  { symbol: "NIFTY", name: "Nifty 50", category: "NSE Benchmark", unit: "pts", color: "#2563eb" },
  { symbol: "BANKNIFTY", name: "Bank Nifty", category: "Banking Index", unit: "pts", color: "#0f766e" },
  { symbol: "SENSEX", name: "BSE Sensex", category: "BSE Benchmark", unit: "pts", color: "#6366f1" },
  { symbol: "NIFTY IT", name: "Nifty IT", category: "IT Services", unit: "pts", color: "#0891b2" },
  { symbol: "GOLDBEES", name: "Gold BeES (INR)", category: "Commodities", unit: "INR", color: "#d97706" },
  { symbol: "USDINR=X", name: "USD / INR", category: "FX Rate", unit: "INR", color: "#64748b" },
  { symbol: "INDIAVIX", name: "India VIX", category: "Volatility Index", unit: "pts", color: "#ea580c" },
] as const;

const SECTOR_SPECS = [
  { symbol: "BANKNIFTY", name: "Nifty Bank" },
  { symbol: "NIFTY IT", name: "Nifty IT" },
  { symbol: "NIFTY AUTO", name: "Nifty Auto" },
  { symbol: "NIFTY PHARMA", name: "Nifty Pharma" },
  { symbol: "NIFTY FMCG", name: "Nifty FMCG" },
  { symbol: "NIFTY METAL", name: "Nifty Metal" },
  { symbol: "NIFTY ENERGY", name: "Nifty Energy" },
] as const;

const GLOBAL_BENCHMARK_SPECS = [
  { symbol: "^GSPC", name: "S&P 500", category: "US Benchmark", unit: "pts", color: "#2563eb" },
  { symbol: "^IXIC", name: "Nasdaq Composite", category: "US Tech", unit: "pts", color: "#0f766e" },
  { symbol: "^DJI", name: "Dow Jones 30", category: "US Blue Chip", unit: "pts", color: "#6366f1" },
  { symbol: "^FTSE", name: "FTSE 100", category: "UK Benchmark", unit: "pts", color: "#0891b2" },
  { symbol: "^N225", name: "Nikkei 225", category: "Japan Benchmark", unit: "pts", color: "#14b8a6" },
  { symbol: "GC=F", name: "Gold Futures", category: "Commodities", unit: "USD", color: "#d97706" },
  { symbol: "CL=F", name: "WTI Crude Oil", category: "Commodities", unit: "USD", color: "#64748b" },
  { symbol: "^VIX", name: "CBOE VIX", category: "Volatility Index", unit: "pts", color: "#ea580c" },
] as const;

const GLOBAL_SECTOR_SPECS = [
  { symbol: "XLK", name: "Technology (XLK)" },
  { symbol: "XLF", name: "Financials (XLF)" },
  { symbol: "XLV", name: "Healthcare (XLV)" },
  { symbol: "XLE", name: "Energy (XLE)" },
  { symbol: "XLY", name: "Cons. Disc (XLY)" },
  { symbol: "XLI", name: "Industrials (XLI)" },
  { symbol: "XLP", name: "Cons. Staples (XLP)" },
] as const;

function calcAnnualizedVol(closes: number[], window = 20): number {
  const slice = closes.slice(-Math.max(5, window + 1));
  if (slice.length < 3) return 0;
  const rets: number[] = [];
  for (let i = 1; i < slice.length; i++) {
    rets.push((slice[i] - slice[i - 1]) / Math.max(1e-9, slice[i - 1]));
  }
  const mean = rets.reduce((a, b) => a + b, 0) / rets.length;
  const variance = rets.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, rets.length - 1);
  return Number((Math.sqrt(variance * 252) * 100).toFixed(2));
}

function calcRollingVol(closes: number[], window = 20): Array<number | null> {
  const out: Array<number | null> = [];
  const rets: number[] = [0];
  for (let i = 1; i < closes.length; i++) {
    rets.push((closes[i] - closes[i - 1]) / Math.max(1e-9, closes[i - 1]));
  }
  for (let i = 0; i < closes.length; i++) {
    if (i < window) {
      out.push(null);
      continue;
    }
    const win = rets.slice(i - window + 1, i + 1);
    const mean = win.reduce((a, b) => a + b, 0) / win.length;
    const variance = win.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, win.length - 1);
    out.push(Number((Math.sqrt(variance * 252) * 100).toFixed(2)));
  }
  return out;
}

export async function getMarketOverview(rangeInput = "3M", marketInput = "IN") {
  const range: OverviewRange =
    rangeInput === "1M" || rangeInput === "3M" || rangeInput === "6M" || rangeInput === "1Y" ? rangeInput : "3M";
  const market: "IN" | "GLOBAL" =
    String(marketInput).trim().toUpperCase() === "GLOBAL" ? "GLOBAL" : "IN";
  const targetDays = RANGE_DAYS[range];
  const fetchDays = targetDays + 25; // extra warmup for 20D rolling volatility

  const benchmarkSpecs = market === "GLOBAL" ? GLOBAL_BENCHMARK_SPECS : BENCHMARK_SPECS;
  const sectorSpecs = market === "GLOBAL" ? GLOBAL_SECTOR_SPECS : SECTOR_SPECS;
  const anchorSymbol = market === "GLOBAL" ? "^GSPC" : "NIFTY";
  const secondaryVolSymbol = market === "GLOBAL" ? "^IXIC" : "BANKNIFTY";
  const vixSymbol = market === "GLOBAL" ? "^VIX" : "INDIAVIX";

  const allSymbols = Array.from(new Set([...benchmarkSpecs.map((b) => b.symbol), ...sectorSpecs.map((s) => s.symbol)]));
  const loaded = new Map<string, { bars: OhlcvBar[]; source: string }>();

  const quoteIds =
    market === "IN"
      ? Array.from(
          new Set(
            allSymbols
              .map((sym) => gatewayIndexId(sym) ?? gatewaySymbol(sym))
              .filter((id): id is string => id !== null),
          ),
        )
      : [];

  const [, batchQuotes] = await Promise.all([
    prefetchSeriesBatch(allSymbols, fetchDays),
    quoteIds.length > 0
      ? gatewayQuotesBatch(quoteIds, { timeoutMs: 8_000 }).catch(() => ({ quotes: {} as Record<string, GatewayQuotePayload>, errors: {} }))
      : Promise.resolve({ quotes: {} as Record<string, GatewayQuotePayload>, errors: {} }),
  ]);

  const quoteForOverviewSym = (sym: string): GatewayQuotePayload | null => {
    const id = gatewayIndexId(sym) ?? gatewaySymbol(sym);
    return id ? (batchQuotes.quotes[id] ?? null) : null;
  };

  await Promise.all(
    allSymbols.map(async (sym) => {
      const res = await loadMarketSeries(sym, fetchDays);
      loaded.set(sym, res);
    }),
  );

  // Use primary index's tail dates (or first available benchmark) as reference timeline
  const anchorCandidate = loaded.get(anchorSymbol)?.bars ?? [];
  const anchorFull =
    anchorCandidate.length > 0
      ? anchorCandidate
      : benchmarkSpecs.map((b) => loaded.get(b.symbol)?.bars ?? []).find((bars) => bars.length > 0) ?? [];
  const refBars = anchorFull.slice(-targetDays);
  const dates = refBars.map((b) => b.time);
  const asOf = dates[dates.length - 1] ?? new Date().toISOString().slice(0, 10);

  const performanceSeries: Record<string, { return_pct: number[]; rebased_100: number[]; close: number[] }> = {};
  const indices = benchmarkSpecs.map((spec) => {
    const entry = loaded.get(spec.symbol) ?? { bars: [], source: UNAVAILABLE_SOURCE };
    const fullBars = entry.bars;
    const liveQ = quoteForOverviewSym(spec.symbol);
    const liveLtp = typeof liveQ?.ltp === "number" && liveQ.ltp > 0 && Number.isFinite(liveQ.ltp) ? liveQ.ltp : null;

    if (fullBars.length === 0 || dates.length === 0) {
      if (liveLtp !== null) {
        const livePrev =
          typeof liveQ?.prev_close === "number" && liveQ.prev_close > 0
            ? liveQ.prev_close
            : typeof liveQ?.ohlc?.open === "number" && liveQ.ohlc.open > 0
              ? liveQ.ohlc.open
              : liveLtp;
        const chg = livePrev > 0 ? ((liveLtp - livePrev) / livePrev) * 100 : 0;
        return {
          symbol: spec.symbol,
          name: spec.name,
          category: spec.category,
          unit: spec.unit,
          color: spec.color,
          last: Number(liveLtp.toFixed(2)),
          prev_close: Number(livePrev.toFixed(2)),
          change_1d_pct: Number(chg.toFixed(2)),
          change_period_pct: Number(chg.toFixed(2)),
          high: Number(liveLtp.toFixed(2)),
          low: Number(liveLtp.toFixed(2)),
          ann_vol_pct: 0,
          source: "gateway",
          sparkline: [] as Array<{ time: string; close: number }>,
        };
      }
      return {
        symbol: spec.symbol,
        name: spec.name,
        category: spec.category,
        unit: spec.unit,
        color: spec.color,
        last: 0,
        prev_close: 0,
        change_1d_pct: 0,
        change_period_pct: 0,
        high: 0,
        low: 0,
        ann_vol_pct: 0,
        source: fullBars.length === 0 ? UNAVAILABLE_SOURCE : entry.source,
        sparkline: [] as Array<{ time: string; close: number }>,
      };
    }

    const windowBars = fullBars.slice(-dates.length);
    const byDate = new Map(fullBars.map((b) => [b.time, b.close]));

    let carry = windowBars[0]?.close ?? 0;
    const alignedCloses = dates.map((d, idx) => {
      const exact = byDate.get(d);
      if (exact !== undefined) {
        carry = exact;
        return exact;
      }
      if (windowBars[idx]) {
        carry = windowBars[idx].close;
        return carry;
      }
      return carry;
    });

    if (liveLtp !== null && alignedCloses.length > 0) {
      alignedCloses[alignedCloses.length - 1] = liveLtp;
    }

    const first = Math.max(1e-9, alignedCloses[0] ?? 1);
    const last = liveLtp ?? alignedCloses[alignedCloses.length - 1] ?? first;
    const sessionDay = resolveQuoteSessionDay(liveQ, fullBars);
    const liveBaseline = dayBaselinePct(last, fullBars, liveQ, sessionDay);
    const prev = alignedCloses[alignedCloses.length - 2] ?? last;
    const change1d = liveBaseline !== null ? liveBaseline : ((last - prev) / Math.max(1e-9, prev)) * 100;
    const changePeriod = ((last - first) / first) * 100;
    const high = Math.max(...alignedCloses, last);
    const low = Math.min(...alignedCloses, last);
    const annVol = calcAnnualizedVol(fullBars.map((b) => b.close), 20);

    performanceSeries[spec.symbol] = {
      close: alignedCloses.map((c) => Number(c.toFixed(2))),
      return_pct: alignedCloses.map((c) => Number((((c - first) / first) * 100).toFixed(2))),
      rebased_100: alignedCloses.map((c) => Number(((c / first) * 100).toFixed(2))),
    };

    const sparkStep = Math.max(1, Math.floor(alignedCloses.length / 28));
    const sparkline: Array<{ time: string; close: number }> = [];
    for (let i = 0; i < alignedCloses.length; i += sparkStep) {
      sparkline.push({ time: dates[i], close: Number(alignedCloses[i].toFixed(2)) });
    }
    if (sparkline[sparkline.length - 1]?.time !== dates[dates.length - 1]) {
      sparkline.push({ time: dates[dates.length - 1], close: Number(last.toFixed(2)) });
    }

    return {
      symbol: spec.symbol,
      name: spec.name,
      category: spec.category,
      unit: spec.unit,
      color: spec.color,
      last: Number(last.toFixed(2)),
      prev_close: Number(prev.toFixed(2)),
      change_1d_pct: Number(change1d.toFixed(2)),
      change_period_pct: Number(changePeriod.toFixed(2)),
      high: Number(high.toFixed(2)),
      low: Number(low.toFixed(2)),
      ann_vol_pct: annVol,
      source: entry.source,
      sparkline,
    };
  });

  const sectors = sectorSpecs
    .map((spec) => {
      const entry = loaded.get(spec.symbol) ?? { bars: [], source: UNAVAILABLE_SOURCE };
      const bars = entry.bars.slice(-targetDays);
      const liveQ = quoteForOverviewSym(spec.symbol);
      const liveLtp = typeof liveQ?.ltp === "number" && liveQ.ltp > 0 && Number.isFinite(liveQ.ltp) ? liveQ.ltp : null;
      if (bars.length === 0) {
        if (liveLtp !== null) {
          const livePrev =
            typeof liveQ?.prev_close === "number" && liveQ.prev_close > 0
              ? liveQ.prev_close
              : typeof liveQ?.ohlc?.open === "number" && liveQ.ohlc.open > 0
                ? liveQ.ohlc.open
                : liveLtp;
          const chg = livePrev > 0 ? Number((((liveLtp - livePrev) / livePrev) * 100).toFixed(2)) : 0;
          return {
            symbol: spec.symbol,
            name: spec.name,
            last: Number(liveLtp.toFixed(2)),
            return_period_pct: chg,
            return_5d_pct: chg,
            ann_vol_pct: 0,
            source: "gateway",
          };
        }
        return {
          symbol: spec.symbol,
          name: spec.name,
          last: 0,
          return_period_pct: 0,
          return_5d_pct: 0,
          ann_vol_pct: 0,
          source: UNAVAILABLE_SOURCE,
        };
      }
      const closes = bars.map((b) => b.close);
      const first = Math.max(1e-9, closes[0] ?? 1);
      const last = liveLtp ?? closes[closes.length - 1] ?? first;
      const prev5 = Math.max(1e-9, closes[Math.max(0, closes.length - 6)] ?? first);
      return {
        symbol: spec.symbol,
        name: spec.name,
        last: Number(last.toFixed(2)),
        return_period_pct: Number((((last - first) / first) * 100).toFixed(2)),
        return_5d_pct: Number((((last - prev5) / prev5) * 100).toFixed(2)),
        ann_vol_pct: calcAnnualizedVol(entry.bars.map((b) => b.close), 20),
        source: liveLtp !== null && entry.source === UNAVAILABLE_SOURCE ? "gateway" : entry.source,
      };
    })
    .sort((a, b) => {
      const aLive = isLiveSeriesSource(a.source);
      const bLive = isLiveSeriesSource(b.source);
      if (aLive !== bLive) return aLive ? -1 : 1;
      return b.return_period_pct - a.return_period_pct;
    });

  // Rolling 20D annualized volatility for primary & secondary benchmarks over the selected range
  const primaryVolFull = calcRollingVol(anchorFull.map((b) => b.close), 20);
  const secondaryFull = loaded.get(secondaryVolSymbol)?.bars ?? [];
  const secondaryVolFull = calcRollingVol(secondaryFull.map((b) => b.close), 20);
  const primaryVolWindow = dates.length ? primaryVolFull.slice(-dates.length) : [];
  const secondaryVolWindow = dates.length ? secondaryVolFull.slice(-dates.length) : [];
  const validPrimaryVols = primaryVolWindow.filter((v): v is number => v !== null).sort((a, b) => a - b);
  const medianVol = validPrimaryVols.length ? validPrimaryVols[Math.floor(validPrimaryVols.length / 2)] : 0;

  const excludedSymbols = new Set([vixSymbol, "USDINR=X"]);
  const liveEquityIndices = indices.filter(
    (x) => !excludedSymbols.has(x.symbol) && isLiveSeriesSource(x.source),
  );
  const liveSectors = sectors.filter((x) => isLiveSeriesSource(x.source));
  const equityTracked = [...liveEquityIndices, ...liveSectors];
  const advancers = equityTracked.filter((x) => ("change_period_pct" in x ? x.change_period_pct : x.return_period_pct) > 0).length;
  const totalTracked = equityTracked.length;
  // W1C T5: missing volatility/anchor data is null, never a fabricated
  // default (VIX 14, regime "Balanced", vol 0 shown as measured data).
  const avgVol = liveEquityIndices.length
    ? Number((liveEquityIndices.reduce((s, x) => s + x.ann_vol_pct, 0) / liveEquityIndices.length).toFixed(2))
    : null;
  const anchorItem = indices.find((i) => i.symbol === anchorSymbol);
  const vixItem = indices.find((i) => i.symbol === vixSymbol);
  const hasAnchor = Boolean(anchorItem && isLiveSeriesSource(anchorItem.source));
  const vixLevel =
    vixItem && isLiveSeriesSource(vixItem.source) && vixItem.last > 0 ? vixItem.last : null;
  const regime: "Risk-On" | "Balanced" | "Defensive" | null =
    !hasAnchor || vixLevel === null
      ? null
      : (anchorItem?.change_period_pct ?? 0) > 2 && vixLevel < 18
        ? "Risk-On"
        : (anchorItem?.change_period_pct ?? 0) < -2 || vixLevel >= 21
          ? "Defensive"
          : "Balanced";

  const sortedByPerf = [...liveEquityIndices].sort((a, b) => b.change_period_pct - a.change_period_pct);

  return {
    as_of: asOf,
    range,
    market,
    currency: market === "GLOBAL" ? ("USD" as const) : ("INR" as const),
    indices,
    performance_series: {
      dates,
      series: performanceSeries,
    },
    sectors,
    volatility_series: {
      dates,
      primary_label: market === "GLOBAL" ? "S&P 500 20D Vol" : "Nifty 50 20D Vol",
      secondary_label: market === "GLOBAL" ? "Nasdaq 20D Vol" : "Bank Nifty 20D Vol",
      nifty_vol_20d: primaryVolWindow,
      banknifty_vol_20d: secondaryVolWindow,
      median_vol: validPrimaryVols.length ? Number(medianVol.toFixed(2)) : null,
    },
    breadth: {
      advancers,
      decliners: totalTracked - advancers,
      total: totalTracked,
      avg_vol_pct: avgVol,
      vix_level: vixLevel,
      regime,
      // The best and worst *benchmark* of the tracked set — not sectors. The
      // sector panel's leader/laggard line ranks `sectors` (see
      // `rankSectorExtremes` in `shared/marketView.ts`); reading these two for a
      // sector claim is how a gold ETF printed as "Laggard" under a Nifty-sectoral
      // heading.
      top_performer: {
        symbol: sortedByPerf[0]?.symbol ?? anchorSymbol,
        name: sortedByPerf[0]?.name ?? (market === "GLOBAL" ? "S&P 500" : "Nifty 50"),
        return_pct: sortedByPerf[0]?.change_period_pct ?? 0,
      },
      laggard: {
        symbol: sortedByPerf[sortedByPerf.length - 1]?.symbol ?? "",
        name: sortedByPerf[sortedByPerf.length - 1]?.name ?? "Unavailable",
        return_pct: sortedByPerf[sortedByPerf.length - 1]?.change_period_pct ?? 0,
      },
    },
  };
}

export async function getGatewayQuoteSummary(symbolInput: string, marketScope: "IN" | "GLOBAL" = "GLOBAL") {
  const raw = symbolInput.trim().toUpperCase();
  if (!raw) throw new Error("Symbol is required");
  const isExplicitSuffix =
    raw.startsWith("^") || raw.includes(".") || raw.includes("=") || raw.includes("-") || raw.includes("/");
  const targetSym = isExplicitSuffix
    ? raw
    : INDIAN_INDEX_ALIASES[raw]
      ? INDIAN_INDEX_ALIASES[raw]
      : marketScope === "IN" && !KNOWN_NON_INDIAN_ROOTS.has(raw)
        ? `${raw}.NS`
        : raw;

  // One id chain for both halves of the summary. A broker id is only worth
  // probing for an Indian-scope token — a US root would burn a gateway quote
  // call per broker before the proxied id answers it anyway.
  const ids = gatewaySeriesIds(targetSym, marketScope === "IN");

  const key = `quote_${targetSym}`;
  const hit = cache.get(key);
  let bars: OhlcvBar[];
  let source: string;
  if (hit && Date.now() - hit.fetchedAt < seriesTtlMs(hit.source)) {
    bars = hit.bars;
    source = hit.source;
  } else {
    // Gateway-first series -> Core Parquet datalake -> unavailable.
    const from = gatewayDayIso(
      new Date(Date.now() - calendarDaysForSessions(90) * 86_400_000).toISOString().slice(0, 10),
    );
    let picked: { bars: OhlcvBar[]; source: string } | null = null;
    for (const id of ids) {
      const gw = await serveGatewaySeries(key, gatewayHistoryById(id, "1d", from), gatewaySourceLabel(id));
      if (gw) {
        picked = gw;
        break;
      }
    }
    if (!picked && marketScope === "IN") {
      const coreId = gatewaySymbol(targetSym);
      if (coreId) {
        const core = await coreHistoryById(coreId, "1D", from.slice(0, 10));
        if (core && core.bars.length >= 5) {
          picked = core;
          cache.set(key, { bars: core.bars, source: core.source, fetchedAt: Date.now() });
        }
      }
    }
    if (picked) {
      bars = picked.bars;
      source = picked.source;
    } else {
      bars = [];
      source = UNAVAILABLE_SOURCE;
      cache.set(key, { bars: [], source: UNAVAILABLE_SOURCE, fetchedAt: Date.now() });
    }
  }

  const lastBar = bars[bars.length - 1];
  const firstBar = bars[0] ?? lastBar;
  let last = lastBar ? Number(lastBar.close.toFixed(2)) : 0;
  const first = firstBar ? Number(firstBar.close.toFixed(2)) : 0;
  let asOf = lastBar?.time ?? new Date().toISOString().slice(0, 10);
  let provenance = source;
  // Gateway-first: the live LTP (and its feed timestamp) overlays the
  // series-derived price; sparkline/volatility stay on the 90-day series. A
  // null gateway result (down, 503 cooldown, no answer for the id) changes
  // nothing. Each probe is budgeted like the rest of the quote path, so a
  // hanging gateway cannot stack two 4 s aborts into an 8 s response.
  let gw: GatewayQuotePayload | null = null;
  let quoteId: string | null = null;
  for (const id of ids) {
    const q = await budgeted(gatewayQuoteById(id), QUOTE_BUDGET_MS);
    if (q) {
      gw = q;
      quoteId = id;
      break;
    }
  }
  const brokerLtp = typeof gw?.ltp === "number" && gw.ltp > 0 && Number.isFinite(gw.ltp) ? gw.ltp : null;
  const brokerPrev =
    typeof gw?.prev_close === "number" && gw.prev_close > 0 && Number.isFinite(gw.prev_close)
      ? gw.prev_close
      : null;
  const quoteOpen =
    typeof gw?.ohlc?.open === "number" && gw.ohlc.open > 0 && Number.isFinite(gw.ohlc.open)
      ? gw.ohlc.open
      : null;
  if (brokerLtp !== null) {
    last = Number(brokerLtp.toFixed(2));
    provenance = quoteId ? gatewaySourceLabel(quoteId) : "gateway";
    // The UI prints this verbatim ("As of <value>"), so the broker feed
    // timestamp is rendered in the same YYYY-MM-DD shape the series uses.
    asOf = resolveQuoteSessionDay(gw, bars) ?? asOf;
  }
  // A day move means nothing unless both sides describe the same session, so a
  // gateway price is priced against the broker's own prev close. Indices carry
  // `prev_close: null`, so the series stands in through the shared session rule,
  // and with neither the session's own `ohlc.open` from the quote is the last
  // honest baseline. With none of the three the move is unknown: null, not a 0%
  // that reads as a flat session.
  const seriesPrev = prevSessionClose(bars, asOf);
  const prev =
    brokerLtp !== null ? brokerPrev ?? seriesPrev ?? quoteOpen : seriesPrev;
  const isInr = /\.(NS|BO)$/i.test(targetSym) || /^\^(NSE|CNX|BSESN|INDIA)/i.test(targetSym) || targetSym === "USDINR=X";
  const unit = targetSym.startsWith("^") ? "pts" : isInr ? "INR" : "USD";

  return {
    symbol: targetSym,
    name: SYMBOL_PROFILES[targetSym]?.sector ? `${targetSym} · ${SYMBOL_PROFILES[targetSym].sector}` : targetSym,
    market: inferAssetClass(targetSym),
    unit,
    last,
    change_1d_pct:
      prev === null || prev <= 0 ? null : Number((((last - prev) / prev) * 100).toFixed(2)),
    change_period_pct: first > 0 && last > 0 ? Number((((last - first) / first) * 100).toFixed(2)) : 0,
    ann_vol_pct: calcAnnualizedVol(bars.map((b) => b.close), 20),
    as_of: asOf,
    source: provenance,
    sparkline: bars.slice(-28).map((b) => ({ time: b.time, close: Number(b.close.toFixed(2)) })),
  };
}

export interface MacroVolatilityInstrumentSummary {
  symbol: string;
  label: string;
  unit: string;
  last_price: number;
  change_30d_pct: number;
  current_vol_pct: number;
  avg_vol_pct: number;
  min_vol_pct: number;
  max_vol_pct: number;
  source: string;
}

export interface MacroVolatilityPoint {
  date: string;
  crudeVolPct: number;
  dxyVolPct: number;
  crudePrice: number;
  dxyPrice: number;
}

export interface MacroStabilityAssessment {
  regime: "Calm" | "Moderate" | "Elevated";
  tone: "success" | "warning" | "danger";
  summary: string;
}

export interface MacroVolatilityResponse {
  as_of: string;
  window_days: number;
  vol_window: number;
  stability: MacroStabilityAssessment;
  crude: MacroVolatilityInstrumentSummary;
  dxy: MacroVolatilityInstrumentSummary;
  points: MacroVolatilityPoint[];
}

function summarizeMacroVolInstrument(
  symbol: string,
  label: string,
  unit: string,
  source: string,
  prices: number[],
  vols: number[],
): MacroVolatilityInstrumentSummary {
  if (prices.length === 0) {
    return {
      symbol,
      label,
      unit,
      last_price: 0,
      change_30d_pct: 0,
      current_vol_pct: 0,
      avg_vol_pct: 0,
      min_vol_pct: 0,
      max_vol_pct: 0,
      source,
    };
  }
  const firstPrice = Math.max(1e-9, prices[0]);
  const lastPrice = prices[prices.length - 1];
  const change30d = ((lastPrice - firstPrice) / firstPrice) * 100;
  const currentVol = vols[vols.length - 1] ?? 0;
  const avgVol = vols.length ? vols.reduce((sum, v) => sum + v, 0) / vols.length : 0;
  const minVol = vols.length ? Math.min(...vols) : 0;
  const maxVol = vols.length ? Math.max(...vols) : 0;

  return {
    symbol,
    label,
    unit,
    last_price: Number(lastPrice.toFixed(2)),
    change_30d_pct: Number(change30d.toFixed(2)),
    current_vol_pct: Number(currentVol.toFixed(2)),
    avg_vol_pct: Number(avgVol.toFixed(2)),
    min_vol_pct: Number(minVol.toFixed(2)),
    max_vol_pct: Number(maxVol.toFixed(2)),
    source,
  };
}

function assessMacroStability(
  crude: MacroVolatilityInstrumentSummary,
  dxy: MacroVolatilityInstrumentSummary,
): MacroStabilityAssessment {
  const crudeRatio = crude.avg_vol_pct > 0 ? crude.current_vol_pct / crude.avg_vol_pct : 1;
  const dxyRatio = dxy.avg_vol_pct > 0 ? dxy.current_vol_pct / dxy.avg_vol_pct : 1;

  if (
    crudeRatio >= 1.2 ||
    dxyRatio >= 1.2 ||
    crude.current_vol_pct >= 50 ||
    dxy.current_vol_pct >= 10
  ) {
    return {
      regime: "Elevated",
      tone: "danger",
      summary:
        "Elevated Crude & DXY volatility signals imported-inflation and FII flow risk for Nifty/Bank Nifty — tighten position sizing.",
    };
  }

  if (
    crudeRatio <= 1.02 &&
    dxyRatio <= 1.05 &&
    crude.current_vol_pct < 42 &&
    dxy.current_vol_pct < 8
  ) {
    return {
      regime: "Calm",
      tone: "success",
      summary:
        "Contained Crude Oil & DXY volatility supports steady USD/INR, supportive FII flows, and cleaner NSE intraday setups.",
    };
  }

  return {
    regime: "Moderate",
    tone: "warning",
    summary:
      "Cross-asset macro volatility sits near its 30D mean — wait for 15m ORB & VWAP confirmation after NSE open.",
  };
}

export async function getMacroVolatilitySeries(daysInput = 30): Promise<MacroVolatilityResponse> {
  const windowDays = Math.max(7, Math.min(90, Math.round(Number(daysInput) || 30)));
  const volWindow = 14;
  const fetchDays = windowDays + volWindow + 10;

  const [crudeLoaded, dxyLoaded] = await Promise.all([
    loadMarketSeries("CL=F", fetchDays),
    loadMarketSeries("DX-Y.NYB", fetchDays),
  ]);

  const crudeBars = crudeLoaded.bars;
  const dxyBars = dxyLoaded.bars;

  const crudeVolsAll = calcRollingVol(
    crudeBars.map((b) => b.close),
    volWindow,
  );
  const dxyVolsAll = calcRollingVol(
    dxyBars.map((b) => b.close),
    volWindow,
  );

  const dxyByDate = new Map<string, { close: number; vol: number }>();
  let lastValidDxyVol = dxyVolsAll.find((v): v is number => v !== null) ?? 8.0;
  for (let i = 0; i < dxyBars.length; i++) {
    const v = dxyVolsAll[i];
    if (v !== null) lastValidDxyVol = v;
    dxyByDate.set(dxyBars[i].time, {
      close: dxyBars[i].close,
      vol: v ?? lastValidDxyVol,
    });
  }

  const validCrudeEntries: Array<{ date: string; close: number; vol: number }> = [];
  for (let i = 0; i < crudeBars.length; i++) {
    const vol = crudeVolsAll[i];
    if (vol !== null) {
      validCrudeEntries.push({
        date: crudeBars[i].time,
        close: crudeBars[i].close,
        vol,
      });
    }
  }
  const tailCrude = validCrudeEntries.slice(-windowDays);

  let carryDxyClose = dxyBars[Math.max(0, dxyBars.length - windowDays)]?.close ?? 105;
  let carryDxyVol = lastValidDxyVol;

  const points: MacroVolatilityPoint[] = tailCrude.map((c, idx) => {
    const matched = dxyByDate.get(c.date);
    if (matched) {
      carryDxyClose = matched.close;
      carryDxyVol = matched.vol;
    } else if (dxyBars[idx]) {
      carryDxyClose = dxyBars[idx].close;
      const fallbackVol = dxyVolsAll[idx];
      if (fallbackVol !== null) carryDxyVol = fallbackVol;
    }
    return {
      date: c.date,
      crudeVolPct: Number(c.vol.toFixed(2)),
      dxyVolPct: Number(carryDxyVol.toFixed(2)),
      crudePrice: Number(c.close.toFixed(2)),
      dxyPrice: Number(carryDxyClose.toFixed(2)),
    };
  });

  const asOf = points[points.length - 1]?.date ?? new Date().toISOString().slice(0, 10);
  const crudeSummary = summarizeMacroVolInstrument(
    "CL=F",
    "Crude Oil (WTI)",
    "$/bbl",
    crudeLoaded.source,
    points.map((p) => p.crudePrice),
    points.map((p) => p.crudeVolPct),
  );
  const dxySummary = summarizeMacroVolInstrument(
    "DX-Y.NYB",
    "US Dollar Index (DXY)",
    "pts",
    dxyLoaded.source,
    points.map((p) => p.dxyPrice),
    points.map((p) => p.dxyVolPct),
  );

  return {
    as_of: asOf,
    window_days: points.length || windowDays,
    vol_window: volWindow,
    stability: assessMacroStability(crudeSummary, dxySummary),
    crude: crudeSummary,
    dxy: dxySummary,
    points,
  };
}

// --- Indian Market Prioritized Heatmap & Intraday Screener ---

export interface IndianSectorHeatmapEntry {
  sector: string;
  indexSymbol: string;
  indexLevel: number;
  /** Null when no session-correct baseline exists; 0 means a flat session. */
  changePct: number | null;
  change5dPct: number | null;
  status: "Strong" | "Mixed" | "Weak";
  currency: "INR";
  source: string;
  liquidPeers: string[];
}

export interface IndianMarketHeatmapResponse {
  as_of: string;
  market: "IN";
  currency: "INR";
  benchmarks: {
    nifty50: { symbol: string; name: string; last: number; changePct: number | null; source: string };
    sensex: { symbol: string; name: string; last: number; changePct: number | null; source: string };
  };
  sectors: IndianSectorHeatmapEntry[];
}

const INDIAN_HEATMAP_SECTORS: Array<{
  sector: string;
  indexSymbol: string;
  liquidPeers: string[];
}> = [
  { sector: "Banking", indexSymbol: "^NSEBANK", liquidPeers: ["SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK"] },
  { sector: "IT", indexSymbol: "^CNXIT", liquidPeers: ["INFY", "TCS", "WIPRO", "HCLTECH"] },
  { sector: "Pharma", indexSymbol: "^CNXPHARMA", liquidPeers: ["SUNPHARMA", "CIPLA", "DRREDDY"] },
  { sector: "Auto", indexSymbol: "^CNXAUTO", liquidPeers: ["TATAMOTORS", "MARUTI"] },
  { sector: "FMCG", indexSymbol: "^CNXFMCG", liquidPeers: ["ITC", "HINDUNILVR"] },
  { sector: "Metals", indexSymbol: "^CNXMETAL", liquidPeers: ["TATASTEEL", "HINDALCO", "JSWSTEEL"] },
  { sector: "Energy", indexSymbol: "^CNXENERGY", liquidPeers: ["RELIANCE", "NTPC", "LT"] },
  { sector: "Realty", indexSymbol: "^CNXREALTY", liquidPeers: ["DLF"] },
];

function proxiedIdFor(raw: string): string | null {
  return gatewayIndexId(raw) ?? gatewayYahooSymbol(raw);
}

/**
 * Broker index quotes carry `prev_close: null`, so a day change falls back to the
 * previous daily bar and only then to the session's own open. The rule is the one
 * `getGatewayQuoteSummary` uses: `prevSessionClose`, so a history that ends one
 * session behind the live quote cannot be read as a two-session move. An unknown
 * baseline is null, never 0 — a flat session has to stay distinguishable from an
 * unpriceable tile.
 */
function dayBaselinePct(
  last: number,
  bars: OhlcvBar[],
  quote: GatewayQuotePayload | null,
  sessionDay: string | null,
): number | null {
  const prevClose =
    typeof quote?.prev_close === "number" && quote.prev_close > 0 && Number.isFinite(quote.prev_close)
      ? quote.prev_close
      : null;
  const quoteOpen =
    typeof quote?.ohlc?.open === "number" && quote.ohlc.open > 0 && Number.isFinite(quote.ohlc.open)
      ? quote.ohlc.open
      : null;
  const prev = prevClose ?? prevSessionClose(bars, sessionDay) ?? quoteOpen;
  if (prev === null || prev <= 0) return null;
  return ((last - prev) / prev) * 100;
}

export async function getIndianSectorHeatmap(): Promise<IndianMarketHeatmapResponse> {
  const indexSymbols = ["^NSEI", "^BSESN", ...INDIAN_HEATMAP_SECTORS.map((s) => s.indexSymbol)];
  const idByIdx = indexSymbols.map((sym) => proxiedIdFor(sym));
  const uniqueIds = idByIdx.filter((id): id is string => id !== null);
  const [series, batchQuotes] = await Promise.all([
    prefetchSeriesBatch(indexSymbols, 30).then(() =>
      Promise.all(indexSymbols.map((sym) => loadMarketSeries(sym, 30))),
    ),
    gatewayQuotesBatch(uniqueIds),
  ]);
  const entryAt = (idx: number) => series[idx] ?? { bars: [] as OhlcvBar[], source: UNAVAILABLE_SOURCE };
  const quoteAt = (idx: number) => {
    const id = idByIdx[idx];
    return id ? (batchQuotes.quotes[id] ?? null) : null;
  };
  // The session a tile describes: the quote's own feed day when it prices the
  // tile, otherwise the newest bar's day — the same `barSessionDay` read the
  // quote summary uses. Every baseline and the response's `as_of` are taken
  // against it, so a live LTP is never labelled with yesterday's session.
  const sessionDayOf = (idx: number): string | null => {
    return resolveQuoteSessionDay(quoteAt(idx), entryAt(idx).bars);
  };
  // The gateway quote wins when it has a usable LTP; the series (also gateway
  // served) stands in for level, day change and the 5-day window.
  const levelOf = (idx: number): { last: number; source: string } => {
    const bars = entryAt(idx).bars;
    const seriesLast = bars[bars.length - 1]?.close ?? 0;
    const ltp = quoteAt(idx)?.ltp;
    if (typeof ltp === "number" && ltp > 0 && Number.isFinite(ltp)) {
      const id = proxiedIdFor(indexSymbols[idx]);
      return { last: ltp, source: id ? gatewaySourceLabel(id) : "gateway" };
    }
    return { last: seriesLast, source: entryAt(idx).source };
  };

  const summarizeBench = (symbol: string, name: string, idx: number) => {
    const { last, source } = levelOf(idx);
    const prev = dayBaselinePct(last, entryAt(idx).bars, quoteAt(idx), sessionDayOf(idx));
    return {
      symbol,
      name,
      last: Number(last.toFixed(2)),
      changePct: prev === null ? null : Number(prev.toFixed(2)),
      source,
    };
  };

  const sectors: IndianSectorHeatmapEntry[] = INDIAN_HEATMAP_SECTORS.map((spec, idx) => {
    const at = idx + 2;
    const bars = entryAt(at).bars;
    const { last, source } = levelOf(at);
    const sessionDay = sessionDayOf(at);
    // Five sessions back from the session being priced, counted over bars that
    // closed before it — the same session rule as the day change.
    const prior = sessionDay ? bars.filter((b) => b.time < sessionDay) : bars;
    const prev5 = prior[Math.max(0, prior.length - 5)]?.close ?? null;
    const changePct = dayBaselinePct(last, bars, quoteAt(at), sessionDay);
    const change5dPct =
      prev5 === null || prev5 <= 0 ? null : Number((((last - prev5) / prev5) * 100).toFixed(2));
    // An unknown move is not a Strong or Weak sector; the tile says "Mixed" and
    // the number itself renders as "—".
    const status: "Strong" | "Mixed" | "Weak" =
      changePct === null
        ? "Mixed"
        : changePct >= 0.65
          ? "Strong"
          : changePct <= -0.65
            ? "Weak"
            : "Mixed";

    return {
      sector: spec.sector,
      indexSymbol: spec.indexSymbol,
      indexLevel: Number(last.toFixed(2)),
      changePct: changePct === null ? null : Number(changePct.toFixed(2)),
      change5dPct,
      status,
      currency: "INR",
      source,
      liquidPeers: spec.liquidPeers,
    };
  });

  const asOf =
    sessionDayOf(0) ?? entryAt(0).bars[entryAt(0).bars.length - 1]?.time ?? new Date().toISOString().slice(0, 10);

  return {
    as_of: asOf,
    market: "IN",
    currency: "INR",
    benchmarks: {
      nifty50: summarizeBench("^NSEI", "Nifty 50", 0),
      sensex: summarizeBench("^BSESN", "BSE Sensex", 1),
    },
    sectors,
  };
}

export interface IndianScreenerItem {
  symbol: string;
  yahooSymbol: string;
  name: string;
  sector: string;
  exchange: "NSE";
  currency: "INR";
  lastPrice: number;
  formattedPrice: string;
  prevClose: number;
  dayChangePct: number;
  gapPct: number;
  avgDailyVolume: number;
  latestVolume: number;
  /** Spec 0006 AC-7: elapsed-window pace ratio (was full-day volume ratio). */
  volumeRatio: number;
  /** Spec 0006 AC-7: pace ratio when measured, else null. */
  paceRatio?: number | null;
  paceMethod?: "same-minutes" | "elapsed-fraction" | null;
  atr14: number;
  atrPctOfPrice: number;
  beta: number | null;
  near52WeekExtreme: boolean;
  bucket: "Top Gainers" | "Top Losers" | "Volume Shockers" | "Gap-Up / Gap-Down" | "52W High / Low";
  source: string;
}

export interface IndianScreenerResponse {
  as_of: string;
  market: "IN";
  currency: "INR";
  universeCount?: number;
  evaluatedSymbols?: number;
  benchmarks: {
    // Null means the series carries no session-correct baseline — an
    // unpriceable benchmark must not render as a flat "+0.00%".
    nifty50: { symbol: string; name: string; last: number; changePct: number | null };
    sensex: { symbol: string; name: string; last: number; changePct: number | null };
  };
  items: IndianScreenerItem[];
}

const INDIAN_SCREENER_UNIVERSE: Array<{
  symbol: string;
  yahooSymbol: string;
  name: string;
  sector: string;
}> = [
  { symbol: "SBIN", yahooSymbol: "SBIN.NS", name: "State Bank of India", sector: "Banking" },
  { symbol: "HDFCBANK", yahooSymbol: "HDFCBANK.NS", name: "HDFC Bank Ltd", sector: "Banking" },
  { symbol: "ICICIBANK", yahooSymbol: "ICICIBANK.NS", name: "ICICI Bank Ltd", sector: "Banking" },
  { symbol: "AXISBANK", yahooSymbol: "AXISBANK.NS", name: "Axis Bank Ltd", sector: "Banking" },
  { symbol: "KOTAKBANK", yahooSymbol: "KOTAKBANK.NS", name: "Kotak Mahindra Bank", sector: "Banking" },
  { symbol: "RELIANCE", yahooSymbol: "RELIANCE.NS", name: "Reliance Industries", sector: "Energy" },
  { symbol: "TCS", yahooSymbol: "TCS.NS", name: "Tata Consultancy Services", sector: "IT" },
  { symbol: "INFY", yahooSymbol: "INFY.NS", name: "Infosys Ltd", sector: "IT" },
  { symbol: "HCLTECH", yahooSymbol: "HCLTECH.NS", name: "HCL Technologies", sector: "IT" },
  { symbol: "TATAMOTORS", yahooSymbol: "TATAMOTORS.NS", name: "Tata Motors Ltd", sector: "Auto" },
  { symbol: "MARUTI", yahooSymbol: "MARUTI.NS", name: "Maruti Suzuki India", sector: "Auto" },
  { symbol: "SUNPHARMA", yahooSymbol: "SUNPHARMA.NS", name: "Sun Pharmaceutical", sector: "Pharma" },
  { symbol: "CIPLA", yahooSymbol: "CIPLA.NS", name: "Cipla Ltd", sector: "Pharma" },
  { symbol: "TATASTEEL", yahooSymbol: "TATASTEEL.NS", name: "Tata Steel Ltd", sector: "Metals" },
  { symbol: "HINDALCO", yahooSymbol: "HINDALCO.NS", name: "Hindalco Industries", sector: "Metals" },
  { symbol: "ITC", yahooSymbol: "ITC.NS", name: "ITC Ltd", sector: "FMCG" },
  { symbol: "LT", yahooSymbol: "LT.NS", name: "Larsen & Toubro", sector: "Infrastructure" },
  { symbol: "BHARTIARTL", yahooSymbol: "BHARTIARTL.NS", name: "Bharti Airtel Ltd", sector: "Telecom" },
];

function computeAtr14(bars: OhlcvBar[]): number {
  if (bars.length < 2) return 0;
  const slice = bars.slice(-15);
  const trs: number[] = [];
  for (let i = 1; i < slice.length; i++) {
    const cur = slice[i];
    const prevClose = slice[i - 1].close;
    const tr = Math.max(
      cur.high - cur.low,
      Math.abs(cur.high - prevClose),
      Math.abs(cur.low - prevClose),
    );
    trs.push(tr);
  }
  if (trs.length === 0) return 0;
  return trs.reduce((s, v) => s + v, 0) / trs.length;
}

/**
 * Nifty 500 members from `Dependencies/nifty500_list.csv` (Symbol column).
 * Used only when the core universe route misses; empty on any read failure
 * so the caller falls through to the curated list instead of guessing.
 */
function readNifty500CsvSymbols(): string[] | null {
  try {
    const csvPath = path.resolve(
      path.dirname(fileURLToPath(import.meta.url)),
      "../../../Dependencies/nifty500_list.csv",
    );
    const text = fs.readFileSync(csvPath, "utf-8");
    const lines = text.split(/\r?\n/).filter((l) => l.trim().length > 0);
    if (lines.length < 2) return null;
    const header = lines[0].split(",").map((h) => h.trim().toLowerCase());
    const symbolIdx = header.indexOf("symbol");
    if (symbolIdx < 0) return null;
    const symbols = lines
      .slice(1)
      .map((line) => (line.split(",")[symbolIdx] ?? "").trim().toUpperCase())
      .filter((s) => s.length > 0);
    return symbols.length > 0 ? symbols : null;
  } catch {
    return null;
  }
}

export interface IntradayMarketBreadthSnapshot {
  as_of: string;
  universeCount: number;
  evaluatedSymbols: number;
  advances: number;
  declines: number;
  adRatio: number | null;
  pctAboveSma20: number | null;
  source: "datalake" | "screener" | "unavailable";
}

interface CachedLakeScreener {
  at: number;
  universeCount: number;
  evaluatedSymbols: number;
  advances: number;
  declines: number;
  pctAboveSma20: number | null;
  dataMaxDate: string | null;
  rows: Awaited<ReturnType<typeof getIntradayScreenerLake>>["rows"];
}

let lakeScreenerCache: CachedLakeScreener | null = null;
let lakeScreenerInFlight: Promise<CachedLakeScreener | null> | null = null;
let indianScreenerResponseCache: { at: number; value: IndianScreenerResponse } | null = null;
const LAKE_SCREENER_TTL_MS = 5 * 60 * 1000;
const INDIAN_SCREENER_CACHE_TTL_MS = 15_000;

async function loadCachedLakeScreener(): Promise<CachedLakeScreener | null> {
  if (lakeScreenerCache && Date.now() - lakeScreenerCache.at < LAKE_SCREENER_TTL_MS) {
    return lakeScreenerCache;
  }
  if (!lakeScreenerInFlight) {
    lakeScreenerInFlight = getIntradayScreenerLake({
      limit: 500,
      min_price: 20,
      min_avg_volume: 50_000,
    })
      .then((lake) => {
        if (!lake || !lake.ok || lake.rows.length === 0) return null;
        lakeScreenerCache = {
          at: Date.now(),
          universeCount: lake.universe_count,
          evaluatedSymbols: lake.evaluated_symbols,
          advances: lake.advances,
          declines: lake.declines,
          pctAboveSma20: lake.pct_above_sma20,
          dataMaxDate: lake.data_max_date,
          rows: lake.rows,
        };
        return lakeScreenerCache;
      })
      .catch(() => null)
      .finally(() => {
        lakeScreenerInFlight = null;
      });
  }
  try {
    return await budgeted(lakeScreenerInFlight, 25_000);
  } catch {
    return null;
  }
}

export async function getIntradayMarketBreadth(): Promise<IntradayMarketBreadthSnapshot> {
  const cached = await loadCachedLakeScreener();
  if (cached && cached.evaluatedSymbols > 0) {
    return {
      as_of: cached.dataMaxDate ?? new Date().toISOString().slice(0, 10),
      universeCount: cached.universeCount,
      evaluatedSymbols: cached.evaluatedSymbols,
      advances: cached.advances,
      declines: cached.declines,
      adRatio: cached.declines > 0 ? Number((cached.advances / cached.declines).toFixed(2)) : null,
      pctAboveSma20: cached.pctAboveSma20,
      source: "datalake",
    };
  }
  try {
    const mb = await budgeted(getMarketBreadth({ dma: 20, days: 1 }), 25_000);
    const rows = Array.isArray(mb?.rows) ? (mb.rows as Array<Record<string, unknown>>) : [];
    const top = rows[0];
    if (top) {
      const adv = Number(top.advances ?? 0);
      const dec = Number(top.declines ?? 0);
      return {
        as_of: String(top.date ?? mb?.latest_breadth_date ?? new Date().toISOString().slice(0, 10)),
        universeCount: Number(mb?.universe_count ?? 0),
        evaluatedSymbols: Number(top.total_symbols ?? 0),
        advances: adv,
        declines: dec,
        adRatio: dec > 0 ? Number((adv / dec).toFixed(2)) : null,
        pctAboveSma20: typeof top.pct_above_dma === "number" ? Number(top.pct_above_dma) : null,
        source: "datalake",
      };
    }
  } catch {
    // Fall back below
  }
  return {
    as_of: new Date().toISOString().slice(0, 10),
    universeCount: INDIAN_SCREENER_UNIVERSE.length,
    evaluatedSymbols: 0,
    advances: 0,
    declines: 0,
    adRatio: null,
    pctAboveSma20: null,
    source: "unavailable",
  };
}

export async function getIndianIntradayScreener(): Promise<IndianScreenerResponse> {
  if (
    !process.env.NODE_TEST_CONTEXT &&
    indianScreenerResponseCache &&
    Date.now() - indianScreenerResponseCache.at < INDIAN_SCREENER_CACHE_TTL_MS &&
    indianScreenerResponseCache.value.items.length >= 200
  ) {
    return indianScreenerResponseCache.value;
  }
  const curatedMap = new Map(INDIAN_SCREENER_UNIVERSE.map((m) => [m.symbol, m]));
  // Spec 0006 AC-7 universe resolution: core Nifty 500 first, then the CSV
  // list shipped in Dependencies/, then the curated leaders as last resort.
  // A symbol with no quote is simply absent from items — never zero-priced.
  const coreSymbols = await coreUniverseSymbols("nifty500").catch(() => null);
  let universeSource = "core-universe";
  let universeSymbols: string[] | null = coreSymbols;
  if (!universeSymbols || universeSymbols.length === 0) {
    universeSource = "csv-universe";
    universeSymbols = readNifty500CsvSymbols();
  }
  if (!universeSymbols || universeSymbols.length === 0) {
    universeSource = "curated";
    universeSymbols = INDIAN_SCREENER_UNIVERSE.map((m) => m.symbol);
  }
  const lakePromise = process.env.NODE_TEST_CONTEXT ? Promise.resolve(null) : loadCachedLakeScreener();

  await prefetchSeriesBatch(
    ["^NSEI", "^BSESN", ...INDIAN_SCREENER_UNIVERSE.map((item) => item.symbol)],
    252,
  );

  const [niftyEntry, sensexEntry, lakeData, benchQuotes, ...curatedEntries] = await Promise.all([
    loadMarketSeries("^NSEI", 252),
    loadMarketSeries("^BSESN", 30),
    lakePromise,
    gatewayQuotesBatch(["IDX:NIFTY", "IDX:SENSEX"], { timeoutMs: 3_500 }).catch(() => ({ quotes: {} as Record<string, GatewayQuotePayload>, errors: {} as Record<string, unknown> })),
    ...INDIAN_SCREENER_UNIVERSE.map((item) => loadMarketSeries(item.symbol, 252)),
  ]);

  const niftyQuote = benchQuotes.quotes["IDX:NIFTY"] ?? null;
  const niftyLastRaw =
    typeof niftyQuote?.ltp === "number" && niftyQuote.ltp > 0 && Number.isFinite(niftyQuote.ltp)
      ? niftyQuote.ltp
      : (niftyEntry.bars[niftyEntry.bars.length - 1]?.close ?? 0);
  const niftySessionDay = resolveQuoteSessionDay(niftyQuote, niftyEntry.bars);
  const niftyChg =
    niftyLastRaw > 0 ? dayBaselinePct(niftyLastRaw, niftyEntry.bars, niftyQuote, niftySessionDay) : null;

  const sensexQuote = benchQuotes.quotes["IDX:SENSEX"] ?? null;
  const sensexLastRaw =
    typeof sensexQuote?.ltp === "number" && sensexQuote.ltp > 0 && Number.isFinite(sensexQuote.ltp)
      ? sensexQuote.ltp
      : (sensexEntry.bars[sensexEntry.bars.length - 1]?.close ?? 0);
  const sensexSessionDay = resolveQuoteSessionDay(sensexQuote, sensexEntry.bars);
  const sensexChg =
    sensexLastRaw > 0 ? dayBaselinePct(sensexLastRaw, sensexEntry.bars, sensexQuote, sensexSessionDay) : null;

  const asOf =
    niftySessionDay ?? niftyEntry.bars[niftyEntry.bars.length - 1]?.time ?? new Date().toISOString().slice(0, 10);

  const lakeBySymbol = new Map((lakeData?.rows ?? []).map((r) => [r.symbol.toUpperCase(), r]));
  const universeSet = new Set(universeSymbols.map((s) => s.toUpperCase()));

  // Extra symbols from the DuckDB lake beyond the resolved universe & curated leaders
  const lakeExtraRows = (lakeData?.rows ?? []).filter(
    (r) => !curatedMap.has(r.symbol.toUpperCase()) && !universeSet.has(r.symbol.toUpperCase()),
  );

  // For full 500-stock coverage without >15s timeouts: symbols already covered by
  // DuckDB lake rows have ATR14 / avgDailyVolume / prev_close / 52W H-L locally;
  // only query `gatewayHistoryBatch` for symbols absent from the DuckDB lake!
  const universeExtraSymbols = universeSymbols.filter((s) => !curatedMap.has(s.toUpperCase()));
  const historyNeededIds =
    lakeData && lakeData.rows.length >= 200
      ? []
      : universeExtraSymbols
          .filter((s) => !lakeBySymbol.has(s.toUpperCase()))
          .map((s) => gatewaySymbol(s))
          .filter((id): id is string => id !== null);

  const allLiveIds = Array.from(
    new Set(
      [
        ...INDIAN_SCREENER_UNIVERSE.map((m) => gatewaySymbol(m.symbol)),
        ...universeExtraSymbols.map((s) => gatewaySymbol(s)),
        ...lakeExtraRows.map((r) => gatewaySymbol(r.symbol)),
      ].filter((id): id is string => id !== null),
    ),
  );

  const endIso = new Date().toISOString();
  const fromIso = new Date(Date.now() - 35 * 86_400_000).toISOString();

  const [extraBatchBars, liveEqQuotes] = await Promise.all([
    historyNeededIds.length > 0
      ? budgeted(
          gatewayHistoryBatch(
            historyNeededIds.map((id) => ({ instrument_id: id, timeframe: "1d", from: fromIso, to: endIso })),
            { timeoutMs: 7_500 },
          ),
          8_000,
        ).then((r) => r ?? [])
      : Promise.resolve([]),
    allLiveIds.length > 0 && !process.env.NODE_TEST_CONTEXT
      ? budgeted(gatewayQuotesBatch(allLiveIds, { timeoutMs: 10_000 }), 10_500).then((r) => r?.quotes ?? {})
      : Promise.resolve({} as Record<string, GatewayQuotePayload>),
  ]);

  const extraBarsById = new Map<string, OhlcvBar[]>();
  for (const item of extraBatchBars) {
    if ("bars" in item && Array.isArray(item.bars) && item.bars.length > 0) {
      extraBarsById.set(item.instrument, gatewayBarsToOhlcv(item.bars));
    }
  }

  const buildScreenerItem = (opts: {
    symbol: string;
    yahooSymbol: string;
    name: string;
    sector: string;
    bars: OhlcvBar[];
    lakeRow?: CachedLakeScreener["rows"][number];
    source: string;
  }): IndianScreenerItem | null => {
    const id = gatewaySymbol(opts.symbol);
    const quote = id ? (liveEqQuotes[id] ?? null) : null;
    const bars = opts.bars;

    if (bars.length === 0 && !opts.lakeRow) return null;

    const sessionDay = bars.length > 0 ? resolveQuoteSessionDay(quote, bars) : (opts.lakeRow?.last_date ?? asOf);

    const lastBar = bars[bars.length - 1];
    const brokerLtp =
      typeof quote?.ltp === "number" && quote.ltp > 0 && Number.isFinite(quote.ltp) ? quote.ltp : null;
    const lastPrice = Number((brokerLtp ?? lastBar?.close ?? opts.lakeRow?.last_close ?? 0).toFixed(2));
    if (lastPrice <= 0) return null;

    const prevFromSeries = bars.length > 0 ? prevSessionClose(bars, sessionDay) : null;
    const prevFromBroker =
      typeof quote?.prev_close === "number" && quote.prev_close > 0 && Number.isFinite(quote.prev_close)
        ? quote.prev_close
        : null;
    const prevClose = Number(
      (prevFromBroker ?? prevFromSeries ?? opts.lakeRow?.prev_close ?? lastBar?.open ?? lastPrice).toFixed(2),
    );
    const dayChangePct =
      prevClose > 0 ? Number((((lastPrice - prevClose) / prevClose) * 100).toFixed(2)) : 0;

    const sessionOpen =
      typeof quote?.ohlc?.open === "number" && quote.ohlc.open > 0 && Number.isFinite(quote.ohlc.open)
        ? quote.ohlc.open
        : (lastBar?.open ?? opts.lakeRow?.last_open ?? lastPrice);
    const gapPct =
      prevClose > 0 ? Number((((sessionOpen - prevClose) / prevClose) * 100).toFixed(2)) : 0;

    const volWindow = bars.slice(-21, -1);
    const avgDailyVolume = Math.round(
      volWindow.length > 0
        ? volWindow.reduce((s, b) => s + b.volume, 0) / volWindow.length
        : (opts.lakeRow?.avg_daily_volume ?? lastBar?.volume ?? 0),
    );
    const latestVolume = Math.round(
      typeof quote?.volume === "number" && quote.volume > 0 ? quote.volume : (lastBar?.volume ?? opts.lakeRow?.latest_volume ?? 0),
    );
    const volumeRatio = avgDailyVolume > 0 ? Number((latestVolume / avgDailyVolume).toFixed(2)) : 1;

    const atr14 = Number(
      Math.max(0.5, bars.length >= 2 ? computeAtr14(bars) : (opts.lakeRow?.atr14 ?? 0.5)).toFixed(2),
    );
    const atrPctOfPrice = lastPrice > 0 ? Number(((atr14 / lastPrice) * 100).toFixed(2)) : 0;

    const highs = bars.slice(-252).map((b) => b.high);
    const lows = bars.slice(-252).map((b) => b.low);
    const high52w = highs.length ? Math.max(...highs) : (opts.lakeRow?.high_52w ?? lastPrice);
    const low52w = lows.length ? Math.min(...lows) : (opts.lakeRow?.low_52w ?? lastPrice);
    const near52WeekExtreme =
      opts.lakeRow?.near_52w_extreme ??
      ((high52w > 0 && (high52w - lastPrice) / high52w <= 0.03) ||
        (low52w > 0 && (lastPrice - low52w) / low52w <= 0.03));

    // Spec 0006 AC-6: prefer the measured unclamped OLS beta (at least 30
    // aligned daily return pairs, closes matched by array position). Short
    // histories fall back to the legacy date-aligned helper, which needs at
    // least 15 return pairs; with less data the beta stays unknown (null),
    // never a constant.
    const measuredBeta = measuredOlsBeta(
      bars.map((b) => b.close),
      niftyEntry.bars.map((b) => b.close),
    );
    const olsBeta =
      measuredBeta.beta !== null ? measuredBeta.beta : computeOlsBeta(bars, niftyEntry.bars);
    const beta = olsBeta;

    let bucket: IndianScreenerItem["bucket"] = dayChangePct >= 0 ? "Top Gainers" : "Top Losers";
    if (volumeRatio >= 1.55) bucket = "Volume Shockers";
    else if (Math.abs(gapPct) >= 1.2) bucket = "Gap-Up / Gap-Down";
    else if (near52WeekExtreme) bucket = "52W High / Low";

    return {
      symbol: opts.symbol,
      yahooSymbol: opts.yahooSymbol,
      name: opts.name,
      sector: opts.sector,
      exchange: "NSE",
      currency: "INR",
      lastPrice,
      formattedPrice: formatInrCurrency(lastPrice, 2),
      prevClose,
      dayChangePct,
      gapPct,
      avgDailyVolume,
      latestVolume,
      volumeRatio,
      atr14,
      atrPctOfPrice,
      beta,
      near52WeekExtreme,
      bucket,
      source: opts.source,
    };
  };

  const curatedItems = INDIAN_SCREENER_UNIVERSE.flatMap((meta, idx) => {
    const entry = curatedEntries[idx];
    const lakeRow = lakeBySymbol.get(meta.symbol.toUpperCase());
    const item = buildScreenerItem({
      symbol: meta.symbol,
      yahooSymbol: meta.symbol,
      name: meta.name,
      sector: meta.sector,
      bars: entry?.bars ?? [],
      lakeRow,
      source: entry?.source !== UNAVAILABLE_SOURCE ? entry.source : (lakeRow ? "datalake" : UNAVAILABLE_SOURCE),
    });
    return item ? [item] : [];
  });

  const extraItems = lakeExtraRows.flatMap((row) => {
    const id = gatewaySymbol(row.symbol);
    const bars = id ? (extraBarsById.get(id) ?? []) : [];
    const clean = toDisplaySymbol(row.symbol);
    const item = buildScreenerItem({
      symbol: clean,
      yahooSymbol: clean,
      name: `${clean} (NSE)`,
      sector: inferSector(`${clean}.NS`),
      bars,
      lakeRow: row,
      source: bars.length > 0 ? "datalake+gateway" : "datalake",
    });
    return item ? [item] : [];
  });

  const universeItems = universeExtraSymbols.flatMap((symbol) => {
    const clean = toDisplaySymbol(symbol);
    const id = gatewaySymbol(clean);
    const bars = id ? (extraBarsById.get(id) ?? []) : [];
    const lakeRow = lakeBySymbol.get(clean.toUpperCase());
    const item = buildScreenerItem({
      symbol: clean,
      yahooSymbol: clean,
      name: `${clean} (NSE)`,
      sector: inferSector(`${clean}.NS`),
      bars,
      lakeRow,
      source: bars.length > 0 ? `datalake+gateway:${universeSource}` : (lakeRow ? "datalake" : universeSource),
    });
    // A universe symbol with no quote, no bars, and no lakeRow is absent, never zero-priced.
    return item ? [item] : [];
  });

  const items = [...curatedItems, ...extraItems, ...universeItems].sort(
    (a, b) => Math.abs(b.dayChangePct) - Math.abs(a.dayChangePct),
  );

  // Spec 0006 AC-7 pace enrichment: top movers get elapsed-window pace from
  // session 15m bars under a bounded budget so 500-stock scans never time out.
  const istNow = new Date(Date.now() + IST_OFFSET_MS);
  const nowMinutesIST = istNow.getUTCHours() * 60 + istNow.getUTCMinutes();
  const paceTargets = items.slice(0, 20);
  await budgeted(
    Promise.all(
      paceTargets.map(async (item) => {
        const bars15m = await loadIntradayBars(item.symbol, "15m", asOf).catch(() => ({ bars: [], source: "" }));
        if (bars15m.bars.length === 0) {
          item.paceRatio = null;
          item.paceMethod = null;
          return;
        }
        const pace = measuredVolumePace({
          todayBars: bars15m.bars,
          priorSessions: [],
          avgDailyVolume: item.avgDailyVolume,
          nowMinutesIST,
        });
        item.paceRatio = pace.ratio === null ? null : Number(pace.ratio.toFixed(2));
        item.paceMethod = pace.method;
        if (item.paceRatio !== null) item.volumeRatio = item.paceRatio;
      }),
    ),
    3_000,
  );
  items.sort((a, b) => Math.abs(b.dayChangePct) - Math.abs(a.dayChangePct));

  const response: IndianScreenerResponse = {
    as_of: asOf,
    market: "IN",
    currency: "INR",
    universeCount: lakeData?.universeCount ?? universeSymbols.length,
    evaluatedSymbols: items.length,
    benchmarks: {
      nifty50: {
        symbol: "NIFTY",
        name: "Nifty 50",
        last: Number(niftyLastRaw.toFixed(2)),
        changePct: niftyChg === null ? null : Number(niftyChg.toFixed(2)),
      },
      sensex: {
        symbol: "SENSEX",
        name: "BSE Sensex",
        last: Number(sensexLastRaw.toFixed(2)),
        changePct: sensexChg === null ? null : Number(sensexChg.toFixed(2)),
      },
    },
    items,
  };
  if (items.length > 0) {
    indianScreenerResponseCache = { at: Date.now(), value: response };
  }
  return response;
}

// A cold fundamentals/depth read is a live provider fill at the gateway (5-7s
// measured); the interactive budget stays short so the candidate opens now, and
// the fill timeout is long enough for the background request to warm the cache.
const GATEWAY_FILL_TIMEOUT_MS = 9_000;
const FUND_BUDGET_MS = 1_200;
const DEPTH_BUDGET_MS = 1_200;
const QUOTE_BUDGET_MS = 1_200;
const INTRADAY_BUDGET_MS = 2_800;
const NEWS_BUDGET_MS = 1_500;
const RESOLVE_BUDGET_MS = 1_200;

/**
 * Wait at most `ms` for a gateway read. A budget miss returns null and leaves
 * the request running: it lands in the gateway client's cache, so the next
 * read of the same symbol is real data without paying the fill again.
 */
function budgeted<T>(call: Promise<T>, ms: number): Promise<T | null> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), ms);
    call.then((value) => resolve(value), () => resolve(null)).finally(() => clearTimeout(timer));
  });
}

export interface IndianCandidateNewsHeadline {
  title: string;
  publishedAt: string;
  url?: string;
}

export async function buildIndianCandidateFromMarket(
  symbolInput: string,
  overrideSector?: string,
  orbMinutes: 15 | 30 = 15,
) {
  const cleanDisplay = symbolInput.trim().toUpperCase().replace(/\.(NS|BO)$/i, "");
  const yahooSym = normalizeIndianSymbol(symbolInput);
  const gwId = gatewaySymbol(cleanDisplay) ?? gatewaySymbol(yahooSym);
  const meta = INDIAN_SCREENER_UNIVERSE.find(
    (m) => m.symbol === cleanDisplay || m.yahooSymbol === yahooSym,
  );

  const end5mIso = new Date().toISOString();
  const from5mIso = new Date(Date.now() - 4 * 86_400_000).toISOString();
  // Session day for the widened loader: the daily series decides it, but the
  // series load races the intraday read, so the loader call starts after the
  // daily bars land (below). The raw 5m window stays as the fallback source.

  // Fundamentals are only worth a request when nothing curated already names the sector.
  const fundCall =
    overrideSector || meta?.sector ? null : gatewayFundamentals(yahooSym, GATEWAY_FILL_TIMEOUT_MS);
  const depthCall = gatewayDepth(yahooSym, 5, GATEWAY_FILL_TIMEOUT_MS);
  const intradayCall = gwId ? gatewayHistoryById(gwId, "5m", from5mIso, end5mIso) : Promise.resolve(null);
  const newsCall = gatewayNews([cleanDisplay], 5);
  const resolveCall = gwId ? gatewayInstrumentsResolve(gwId) : Promise.resolve(null);

  const [stockEntry, niftyEntry, fundamentals, book, quote, history5m, newsRes, resolvedInst] =
    await Promise.all([
      loadMarketSeries(yahooSym, 252),
      loadMarketSeries("^NSEI", 90),
      fundCall ? budgeted(fundCall, FUND_BUDGET_MS) : Promise.resolve(null),
      budgeted(depthCall, DEPTH_BUDGET_MS),
      budgeted(gatewayQuote(yahooSym), QUOTE_BUDGET_MS),
      budgeted(intradayCall, INTRADAY_BUDGET_MS),
      budgeted(newsCall, NEWS_BUDGET_MS),
      budgeted(resolveCall, RESOLVE_BUDGET_MS),
    ]);

  const fundFields = (fundamentals?.fields ?? {}) as Record<string, unknown>;
  const fundSector =
    typeof fundFields.sector === "string" && fundFields.sector.trim() ? fundFields.sector.trim() : undefined;
  const fundIndustry =
    typeof fundFields.industry === "string" && fundFields.industry.trim()
      ? fundFields.industry.trim()
      : undefined;

  const bars = stockEntry.bars;
  const lastBar = bars[bars.length - 1];
  const sessionDay = resolveQuoteSessionDay(quote, bars);

  const brokerLtp =
    typeof quote?.ltp === "number" && quote.ltp > 0 && Number.isFinite(quote.ltp) ? quote.ltp : null;
  const brokerPrev =
    typeof quote?.prev_close === "number" && quote.prev_close > 0 && Number.isFinite(quote.prev_close)
      ? quote.prev_close
      : null;
  const usableQuote = brokerLtp !== null && brokerPrev !== null;

  const lastPrice = usableQuote
    ? Number(brokerLtp.toFixed(2))
    : lastBar
      ? Number(lastBar.close.toFixed(2))
      : 0;

  const prevClose = Number(
    (usableQuote ? brokerPrev : (bars.length >= 2 ? bars[bars.length - 2].close : lastPrice)).toFixed(2),
  );
  const dayChangePct = prevClose > 0 ? Number((((lastPrice - prevClose) / prevClose) * 100).toFixed(2)) : 0;

  const quoteOpen = usableQuote ? quote?.ohlc?.open : undefined;
  const sessionOpen =
    typeof quoteOpen === "number" && quoteOpen > 0 && Number.isFinite(quoteOpen)
      ? quoteOpen
      : lastBar?.open;
  const gapPct =
    prevClose > 0 && typeof sessionOpen === "number" && Number.isFinite(sessionOpen)
      ? Number((((sessionOpen - prevClose) / prevClose) * 100).toFixed(2))
      : 0;

  const niftyLast = niftyEntry.bars[niftyEntry.bars.length - 1]?.close ?? 0;
  const niftySessionDay = niftyEntry.bars.length
    ? barSessionDay(niftyEntry.bars[niftyEntry.bars.length - 1].time)
    : null;
  const niftyChg =
    niftyLast > 0 ? dayBaselinePct(niftyLast, niftyEntry.bars, null, niftySessionDay) : null;
  const niftyChangePct = niftyChg === null ? 0 : Number(niftyChg.toFixed(2));

  const volSlice = bars.slice(-21, -1);
  const avgDailyVolume = Math.round(
    volSlice.length > 0
      ? volSlice.reduce((s, b) => s + b.volume, 0) / volSlice.length
      : (lastBar?.volume ?? 0),
  );
  const dailyAtr14 = bars.length >= 2 ? Number(Math.max(0.5, computeAtr14(bars)).toFixed(2)) : 0;
  const dailyAtrPct = lastPrice > 0 && dailyAtr14 > 0 ? Number(((dailyAtr14 / lastPrice) * 100).toFixed(2)) : 0;

  const highs = bars.slice(-252).map((b) => b.high);
  const lows = bars.slice(-252).map((b) => b.low);
  const high52w = highs.length ? Math.max(...highs) : lastPrice;
  const low52w = lows.length ? Math.min(...lows) : lastPrice;
  const near52WeekExtreme =
    (high52w > 0 && (high52w - lastPrice) / high52w <= 0.03) ||
    (low52w > 0 && (lastPrice - low52w) / low52w <= 0.03);

  // Real 5m intraday VWAP, 15m/30m ORB & 15m ATR(14). Spec 0006 Task 4:
  // prefer session 15m bars through the widened loader; fall back to the raw
  // 5m window when 15m yields fewer than 2 bars. Prior-session 15m bars feed
  // the same-minutes pace comparison when available.
  let measuredPace: ReturnType<typeof measuredVolumePace> | null = null;
  let measuredOrComplete = false;
  let measured15mBarCount = 0;
  let intradayMetrics: SessionIntradayMetrics | null = null;
  if (sessionDay) {
    const bars15m = await loadIntradayBars(yahooSym, "15m", sessionDay).catch(() => ({ bars: [], source: "" }));
    measured15mBarCount = bars15m.bars.length;
    const priorDay = ((): string => {
      const base = Date.parse(`${sessionDay}T00:00:00Z`);
      const d = new Date(base);
      d.setUTCDate(d.getUTCDate() - 1);
      while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
      return d.toISOString().slice(0, 10);
    })();
    const prior15m = await loadIntradayBars(yahooSym, "15m", priorDay).catch(() => ({ bars: [], source: "" }));
    const istNow = new Date(Date.now() + IST_OFFSET_MS);
    const nowMinutesIST = istNow.getUTCHours() * 60 + istNow.getUTCMinutes();
    const sessionBars15m = bars15m.bars;
    measuredPace = measuredVolumePace({
      todayBars: sessionBars15m,
      priorSessions: prior15m.bars.length > 0 ? [prior15m.bars] : [],
      avgDailyVolume,
      nowMinutesIST,
    });
    if (sessionBars15m.length >= 2) {
      const range = measuredOpeningRange(sessionBars15m, "15m");
      measuredOrComplete = range.complete;
      const gatewayBars15m = sessionBars15m.map((b) => ({
        t: Date.parse(`${b.time}+05:30`),
        o: b.open,
        h: b.high,
        l: b.low,
        c: b.close,
        v: b.volume,
      }));
      intradayMetrics = computeSessionVwapAndOrb(gatewayBars15m, {
        orbMinutes,
        livePrice: lastPrice,
        targetSessionDate: sessionDay,
      });
      // Pace gate honesty: a breakout on an incomplete opening range (late
      // first bar) must not pass as volume-confirmed.
      if (intradayMetrics && !range.complete) {
        intradayMetrics = { ...intradayMetrics, orbBreakoutWithVolume: false };
      }
    }
  }
  if (!intradayMetrics && history5m?.bars?.length) {
    intradayMetrics = computeSessionVwapAndOrb(history5m.bars, {
      orbMinutes,
      livePrice: lastPrice,
      targetSessionDate: sessionDay,
    });
    // 5m fallback pace: elapsed-fraction over the session's 5m bars. Without
    // it a 5m-only feed would report pace unknown despite real traded volume.
    // Runs whenever the 15m loader yielded no bars (pace over an empty 15m
    // set is not a measurement), so the guard keys on bar presence.
    if (intradayMetrics && sessionDay && (measuredPace === null || measured15mBarCount === 0)) {
      const istNow = new Date(Date.now() + IST_OFFSET_MS);
      const nowMinutesIST = istNow.getUTCHours() * 60 + istNow.getUTCMinutes();
      const bars5mSession = history5m.bars
        .map((b) => {
          const ms = typeof b.t === "string" ? Date.parse(b.t) : Number(b.t) > 1e11 ? Number(b.t) : Number(b.t) * 1000;
          if (!Number.isFinite(ms)) return null;
          const iso = new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 19);
          return { time: iso, open: Number(b.o) || 0, high: Number(b.h) || 0, low: Number(b.l) || 0, close: Number(b.c) || 0, volume: Math.max(0, Number(b.v) || 0) };
        })
        .filter((b): b is NonNullable<typeof b> => b !== null && b.time.startsWith(sessionDay));
      if (bars5mSession.length > 0) {
        measuredPace = measuredVolumePace({
          todayBars: bars5mSession,
          priorSessions: [],
          avgDailyVolume,
          nowMinutesIST,
        });
        measuredOrComplete = measuredOpeningRange(
          bars5mSession.map((b) => ({ ...b, time: b.time })),
          "5m",
        ).complete;
      }
    }
    if (intradayMetrics && sessionDay && !measuredOrComplete && measuredPace === null) {
      const fallback15m = await loadIntradayBars(yahooSym, "15m", sessionDay).catch(() => ({ bars: [], source: "" }));
      if (fallback15m.bars.length >= 2) {
        measuredOrComplete = measuredOpeningRange(fallback15m.bars, "15m").complete;
      }
    }
  }
  if (intradayMetrics) {
    intradayMetrics = {
      ...intradayMetrics,
      orComplete: measuredOrComplete || intradayMetrics.orComplete === true,
      volumePaceRatio: measuredPace?.ratio ?? intradayMetrics.volumePaceRatio ?? null,
      volumePaceMethod: measuredPace?.method ?? intradayMetrics.volumePaceMethod ?? null,
    };
  }

  // Real OLS Beta vs Nifty 50 over daily returns. Spec 0006 AC-6: aligned
  // daily closes, at least 30 return pairs, unclamped slope; below that the
  // beta is unknown (null), never a constant. The legacy clamped helper
  // remains for the screener path until Task 5 rewires it.
  const measuredBeta = measuredOlsBeta(
    bars.map((b) => b.close),
    niftyEntry.bars.map((b) => b.close),
  );
  const olsBeta = measuredBeta.beta !== null ? measuredBeta.beta : computeOlsBeta(bars, niftyEntry.bars);
  const beta = olsBeta;

  // Freshness = published after the prior session close AND the headline
  // mentions this symbol, its company name, or its sector. A recent generic
  // market headline tagged with the instrument never counts (spec 0006 AC-5).
  const newsItems = Array.isArray(newsRes?.items) ? newsRes.items : [];
  const sectorLabel = overrideSector || meta?.sector || fundSector || inferSector(yahooSym);
  const mentionNeedles = [cleanDisplay, meta?.name ?? "", sectorLabel]
    .map((n) => n.trim().toUpperCase())
    .filter((n) => n.length >= 3);
  const priorCloseMs = ((): number | null => {
    if (!sessionDay) return null;
    const base = Date.parse(`${sessionDay}T00:00:00Z`);
    if (!Number.isFinite(base)) return null;
    const d = new Date(base);
    d.setUTCDate(d.getUTCDate() - 1);
    while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
    // 15:30 IST is 10:00 UTC on the prior trading weekday.
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), 10, 0, 0);
  })();
  const newsHeadlines: IndianCandidateNewsHeadline[] = [];
  let isFreshNews = false;
  for (const item of newsItems.slice(0, 3)) {
    const title = typeof item.heading === "string" ? item.heading.trim() : "";
    if (!title) continue;
    const pubMs =
      typeof item.published_time === "number" && item.published_time > 0
        ? toEpochMs(item.published_time)
        : 0;
    const pubIso = pubMs > 0 ? new Date(pubMs + IST_OFFSET_MS).toISOString().slice(0, 10) : "";
    const summaryText =
      typeof (item as { summary?: unknown }).summary === "string"
        ? String((item as { summary?: unknown }).summary)
        : "";
    const mentions =
      mentionNeedles.some((n) => `${title} ${summaryText}`.toUpperCase().includes(n));
    if (pubMs > 0 && priorCloseMs !== null && pubMs > priorCloseMs && mentions) {
      isFreshNews = true;
    }
    newsHeadlines.push({
      title,
      publishedAt: pubIso || sessionDay || "",
      url: typeof item.article_link === "string" ? item.article_link : undefined,
    });
  }

  // Real tick size from gateway instruments/resolve
  const rawTick = typeof resolvedInst?.tick_size === "number" ? resolvedInst.tick_size : null;
  const tickSize = rawTick && Number.isFinite(rawTick) && rawTick > 0 ? rawTick : 0.05;

  // Broker depth top-of-book
  const topBid = book?.bids?.[0]?.[0];
  const topAsk = book?.asks?.[0]?.[0];
  const bidReal = typeof topBid === "number" && topBid > 0;
  const askReal = typeof topAsk === "number" && topAsk > 0;
  const hasBook = bidReal && askReal;
  const topBidQty = book?.bids?.[0]?.[1];
  const bidDepthQty = bidReal && typeof topBidQty === "number" && topBidQty > 0 ? Math.round(topBidQty) : null;

  return {
    symbol: cleanDisplay,
    yahooSymbol: yahooSym,
    name: meta?.name ?? `${cleanDisplay} (NSE)`,
    sector: overrideSector || meta?.sector || fundSector || inferSector(yahooSym),
    industry: fundIndustry,
    bidPrice: bidReal ? topBid : null,
    askPrice: askReal ? topAsk : null,
    spread: hasBook ? Number((topAsk - topBid).toFixed(2)) : null,
    bidDepthQty,
    tickSize,
    currency: "INR" as const,
    currentPrice: lastPrice,
    dayChangePct,
    gapPct,
    niftyChangePct,
    avgDailyVolume,
    atr14: dailyAtr14,
    atrPctOfPrice: dailyAtrPct,
    olsBeta,
    beta,
    near52WeekExtreme,
    intradayMetrics,
    isFreshNews,
    newsHeadlines,
    sessionDate: sessionDay,
    source: stockEntry.source,
  };
}
