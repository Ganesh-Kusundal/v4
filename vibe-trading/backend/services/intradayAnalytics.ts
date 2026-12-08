import type { GatewayBar } from "./gateway.ts";

export interface IntradayOhlcvBar {
  timestampMs: number;
  sessionDate: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export type ComputedVwapStatus =
  | "Above VWAP (Support Holding)"
  | "Below VWAP (Resistance Rejecting)"
  | "Choppy Around VWAP";

export type OrbDirection = "BULLISH" | "BEARISH" | "INSIDE";

export interface SessionIntradayMetrics {
  sessionDate: string;
  barCount5m: number;
  lastClose: number;
  vwap: number;
  vwapUpper1: number;
  vwapLower1: number;
  vwapStatus: ComputedVwapStatus;
  orb15High: number;
  orb15Low: number;
  orb30High: number;
  orb30Low: number;
  orbDirection: OrbDirection;
  orbBreakoutWithVolume: boolean;
  breakoutVolumeMultiple: number;
  atr15m: number;
  atr15mPct: number;
  /** Spec 0006: opening range completeness from measured bars (Task 4 sets it). */
  orComplete?: boolean;
  /** Spec 0006: volume pace ratio for the elapsed session window. */
  volumePaceRatio?: number | null;
  volumePaceMethod?: "same-minutes" | "elapsed-fraction" | null;
}

const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000;

function toEpochMs(t: number | string): number | null {
  if (typeof t === "number") {
    if (!Number.isFinite(t) || t <= 0) return null;
    return t < 1e12 ? t * 1000 : t;
  }
  const ms = Date.parse(String(t));
  return Number.isFinite(ms) ? ms : null;
}

function toIstSessionDate(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10);
}

function toIstMinutesOfDay(ms: number): number {
  const d = new Date(ms + IST_OFFSET_MS);
  return d.getUTCHours() * 60 + d.getUTCMinutes();
}

function round2(n: number): number {
  return Number(n.toFixed(2));
}

function median(values: number[]): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1
    ? sorted[mid]
    : (sorted[mid - 1] + sorted[mid]) / 2;
}

/**
 * Wilder-smoothed ATR matching `tradex_analytics.indicators.atr`: TR[0] is
 * high-low, the seed is the simple average of the first `period` true ranges
 * landing at index period-1, then prev = (prev*(period-1)+TR)/period.
 * Returns null until one full period of bars exists.
 */
export function wilderAtr(
  bars: Array<{ high: number; low: number; close: number }>,
  period = 14,
): number | null {
  if (!Number.isFinite(period) || period <= 0 || bars.length < period) return null;
  const trs = bars.map((b, i) =>
    i === 0
      ? b.high - b.low
      : Math.max(b.high - b.low, Math.abs(b.high - bars[i - 1].close), Math.abs(b.low - bars[i - 1].close)),
  );
  let prev = trs.slice(0, period).reduce((s, v) => s + v, 0) / period;
  for (let i = period; i < trs.length; i++) {
    prev = (prev * (period - 1) + trs[i]) / period;
  }
  return prev;
}

/**
 * Compute session-anchored VWAP (+1σ/-1σ bands), 15m/30m Opening Range Breakout
 * (09:15–09:30 / 09:15–09:45 IST), volume-confirmed breakout status, and
 * 15-minute ATR(14) from 5m gateway candles.
 */
export function computeSessionVwapAndOrb(
  rawBars5m: GatewayBar[],
  opts: {
    orbMinutes?: 15 | 30;
    livePrice?: number | null;
    targetSessionDate?: string | null;
  } = {},
): SessionIntradayMetrics | null {
  const normalized: IntradayOhlcvBar[] = [];
  for (const b of rawBars5m) {
    const ms = toEpochMs(b.t);
    const close = Number(b.c);
    if (ms === null || !Number.isFinite(close) || close <= 0) continue;
    const open = Number.isFinite(Number(b.o)) && Number(b.o) > 0 ? Number(b.o) : close;
    const high = Number.isFinite(Number(b.h)) && Number(b.h) > 0 ? Number(b.h) : close;
    const low = Number.isFinite(Number(b.l)) && Number(b.l) > 0 ? Number(b.l) : close;
    const volume = Math.max(0, Number(b.v) || 0);
    // Regular NSE continuous session runs 09:15 (555m) through 15:30 (930m)
    const minOfDay = toIstMinutesOfDay(ms);
    if (minOfDay < 555 || minOfDay > 930) continue;
    normalized.push({
      timestampMs: ms,
      sessionDate: toIstSessionDate(ms),
      open,
      high,
      low,
      close,
      volume,
    });
  }

  if (normalized.length < 3) return null;
  normalized.sort((a, b) => a.timestampMs - b.timestampMs);

  // Deduplicate identical bar timestamps, keeping the latest sample
  const dedup = new Map<number, IntradayOhlcvBar>();
  for (const bar of normalized) dedup.set(bar.timestampMs, bar);
  const allBars = [...dedup.values()];

  const sessions = [...new Set(allBars.map((b) => b.sessionDate))].sort();
  if (sessions.length === 0) return null;

  let chosenSession = sessions[sessions.length - 1];
  if (opts.targetSessionDate && sessions.includes(opts.targetSessionDate)) {
    chosenSession = opts.targetSessionDate;
  }

  const sessionBars = allBars.filter((b) => b.sessionDate === chosenSession);
  if (sessionBars.length < 3) return null;

  // Session-anchored VWAP + variance (mirrors tradex_analytics/indicators.py)
  let cumVol = 0;
  let cumTpVol = 0;
  let cumTp2Vol = 0;
  const vwapSeries: number[] = [];

  for (const bar of sessionBars) {
    const tp = (bar.high + bar.low + bar.close) / 3;
    const vol = bar.volume > 0 ? bar.volume : 1;
    cumVol += vol;
    cumTpVol += tp * vol;
    cumTp2Vol += tp * tp * vol;
    vwapSeries.push(cumTpVol / cumVol);
  }

  const vwap = vwapSeries[vwapSeries.length - 1];
  const variance = Math.max(0, cumTp2Vol / cumVol - vwap * vwap);
  const sigma = Math.sqrt(variance);
  const vwapUpper1 = vwap + sigma;
  const vwapLower1 = Math.max(0.05, vwap - sigma);

  const lastBar = sessionBars[sessionBars.length - 1];
  const effectivePrice =
    typeof opts.livePrice === "number" && Number.isFinite(opts.livePrice) && opts.livePrice > 0
      ? opts.livePrice
      : lastBar.close;

  // Check last up to 3 bars vs VWAP so a single noisy tick doesn't flip bias
  const tailCount = Math.min(3, sessionBars.length);
  const tailBars = sessionBars.slice(-tailCount);
  const tailVwaps = vwapSeries.slice(-tailCount);
  const closesAbove = tailBars.filter((b, idx) => b.close > tailVwaps[idx]).length;
  const closesBelow = tailBars.filter((b, idx) => b.close < tailVwaps[idx]).length;

  const distPct = vwap > 0 ? ((effectivePrice - vwap) / vwap) * 100 : 0;
  let vwapStatus: ComputedVwapStatus = "Choppy Around VWAP";
  if (effectivePrice > vwap && (distPct >= 0.08 || closesAbove >= Math.ceil(tailCount * 0.67))) {
    vwapStatus = "Above VWAP (Support Holding)";
  } else if (
    effectivePrice < vwap &&
    (distPct <= -0.08 || closesBelow >= Math.ceil(tailCount * 0.67))
  ) {
    vwapStatus = "Below VWAP (Resistance Rejecting)";
  }

  // Opening Range: 15m = 09:15..09:29 IST (first 3x 5m bars), 30m = 09:15..09:44 IST (first 6x 5m bars)
  const orb15Bars = sessionBars.filter((b) => {
    const m = toIstMinutesOfDay(b.timestampMs);
    return m >= 555 && m < 570;
  });
  const orb15Seed = orb15Bars.length > 0 ? orb15Bars : sessionBars.slice(0, 3);
  const orb15High = Math.max(...orb15Seed.map((b) => b.high));
  const orb15Low = Math.min(...orb15Seed.map((b) => b.low));

  const orb30Bars = sessionBars.filter((b) => {
    const m = toIstMinutesOfDay(b.timestampMs);
    return m >= 555 && m < 585;
  });
  const orb30Seed = orb30Bars.length > 0 ? orb30Bars : sessionBars.slice(0, Math.min(6, sessionBars.length));
  const orb30High = Math.max(...orb30Seed.map((b) => b.high));
  const orb30Low = Math.min(...orb30Seed.map((b) => b.low));

  const use30m = opts.orbMinutes === 30 && sessionBars.length > 6;
  const refHigh = use30m ? orb30High : orb15High;
  const refLow = use30m ? orb30Low : orb15Low;
  const postOrbBars = sessionBars.slice(use30m ? 6 : 3);

  let orbDirection: OrbDirection = "INSIDE";
  if (effectivePrice > refHigh) {
    orbDirection = "BULLISH";
  } else if (effectivePrice < refLow) {
    orbDirection = "BEARISH";
  }

  // Breakout volume check: median 5m bar volume across the session
  const positiveVols = sessionBars.map((b) => b.volume).filter((v) => v > 0);
  const medVol = median(positiveVols);

  let breakoutMultiple = 0;
  if (postOrbBars.length > 0 && medVol > 0) {
    const breakoutBars = postOrbBars.filter((b) =>
      orbDirection === "BULLISH"
        ? b.close > refHigh || b.high > refHigh
        : orbDirection === "BEARISH"
          ? b.close < refLow || b.low < refLow
          : false,
    );
    const maxBreakoutVol = breakoutBars.length
      ? Math.max(...breakoutBars.slice(-6).map((b) => b.volume))
      : lastBar.volume;
    breakoutMultiple = maxBreakoutVol / medVol;
  }

  const orbBreakoutWithVolume =
    orbDirection !== "INSIDE" && (medVol === 0 ? true : breakoutMultiple >= 1.2);

  // Aggregate 5m -> 15m candles across all loaded sessions to compute real 15m ATR(14)
  const buckets15m = new Map<number, IntradayOhlcvBar>();
  for (const bar of allBars) {
    const m = toIstMinutesOfDay(bar.timestampMs);
    const bucketOffset = Math.floor((m - 555) / 15) * 15;
    const midnightMs = bar.timestampMs - ((bar.timestampMs + IST_OFFSET_MS) % 86_400_000);
    const bucketKey = midnightMs + (555 + bucketOffset) * 60_000;
    const prev = buckets15m.get(bucketKey);
    if (!prev) {
      buckets15m.set(bucketKey, { ...bar, timestampMs: bucketKey });
    } else {
      prev.high = Math.max(prev.high, bar.high);
      prev.low = Math.min(prev.low, bar.low);
      prev.close = bar.close;
      prev.volume += bar.volume;
    }
  }
  const bars15m = [...buckets15m.values()].sort((a, b) => a.timestampMs - b.timestampMs);
  // Wilder recurrence once a full 14-bucket period exists (Python parity);
  // before that, the mean of available true ranges as a warmup estimate.
  let atr15m = wilderAtr(bars15m, 14) ?? 0;
  if (atr15m === 0 && bars15m.length >= 2) {
    const slice = bars15m.slice(-15);
    const trs: number[] = [];
    for (let i = 1; i < slice.length; i++) {
      const cur = slice[i];
      const prevC = slice[i - 1].close;
      trs.push(Math.max(cur.high - cur.low, Math.abs(cur.high - prevC), Math.abs(cur.low - prevC)));
    }
    if (trs.length > 0) {
      atr15m = trs.reduce((s, v) => s + v, 0) / trs.length;
    }
  }
  const atr15mPct = effectivePrice > 0 && atr15m > 0 ? (atr15m / effectivePrice) * 100 : 0;

  return {
    sessionDate: chosenSession,
    barCount5m: sessionBars.length,
    lastClose: round2(effectivePrice),
    vwap: round2(vwap),
    vwapUpper1: round2(vwapUpper1),
    vwapLower1: round2(vwapLower1),
    vwapStatus,
    orb15High: round2(orb15High),
    orb15Low: round2(orb15Low),
    orb30High: round2(orb30High),
    orb30Low: round2(orb30Low),
    orbDirection,
    orbBreakoutWithVolume,
    breakoutVolumeMultiple: round2(breakoutMultiple),
    atr15m: round2(atr15m),
    atr15mPct: round2(atr15mPct),
  };
}

/**
 * Compute empirical OLS Beta vs benchmark (e.g. Nifty 50) using aligned daily
 * simple returns over up to `maxBars` sessions. Returns `null` when fewer than
 * 15 overlapping return pairs exist.
 */
export function computeOlsBeta(
  stockBars: Array<{ time: string; close: number }>,
  benchmarkBars: Array<{ time: string; close: number }>,
  maxBars = 65,
): number | null {
  const benchByDate = new Map<string, number>();
  for (const b of benchmarkBars.slice(-maxBars)) {
    if (b.close > 0) benchByDate.set(b.time, b.close);
  }
  const aligned: Array<{ s: number; m: number }> = [];
  for (const sb of stockBars.slice(-maxBars)) {
    const mc = benchByDate.get(sb.time);
    if (typeof mc === "number" && mc > 0 && sb.close > 0) {
      aligned.push({ s: sb.close, m: mc });
    }
  }
  if (aligned.length < 16) return null;

  const rs: number[] = [];
  const rm: number[] = [];
  for (let i = 1; i < aligned.length; i++) {
    rs.push((aligned[i].s - aligned[i - 1].s) / aligned[i - 1].s);
    rm.push((aligned[i].m - aligned[i - 1].m) / aligned[i - 1].m);
  }

  const n = rs.length;
  const meanS = rs.reduce((a, b) => a + b, 0) / n;
  const meanM = rm.reduce((a, b) => a + b, 0) / n;

  let cov = 0;
  let varM = 0;
  for (let i = 0; i < n; i++) {
    const dm = rm[i] - meanM;
    cov += (rs[i] - meanS) * dm;
    varM += dm * dm;
  }
  if (varM <= 1e-12) return null;
  const rawBeta = cov / varM;
  if (!Number.isFinite(rawBeta)) return null;
  return Number(Math.min(3.5, Math.max(0.1, rawBeta)).toFixed(2));
}

export interface NseIntradayChargeBreakdown {
  buyTurnover: number;
  sellTurnover: number;
  brokerage: number;
  stt: number;
  exchangeTxn: number;
  sebi: number;
  stampDuty: number;
  gst: number;
  totalCharges: number;
  breakevenMovePct: number;
}

/**
 * Exact NSE Equity Cash INTRADAY (MIS) statutory & brokerage fee model matching
 * `v4/execution/src/tradex_execution/fees.py`:
 *  - Brokerage: 0.03% capped at ₹20 per executed leg (buy + sell)
 *  - STT (Intraday): 0.025% on SELL leg only
 *  - NSE Exchange Txn: 0.00345% on both legs
 *  - SEBI Turnover: 0.0002% (₹20/crore) on both legs
 *  - Stamp Duty: 0.003% on BUY leg (and matching conservative schedule)
 *  - GST: 18% on (brokerage + exchangeTxn + SEBI)
 */
export function calculateNseIntradayCharges(
  quantity: number,
  entryPrice: number,
  exitPrice = entryPrice,
  productMode: "MIS" | "CNC" = "MIS",
): NseIntradayChargeBreakdown {
  const qty = Math.max(0, Math.floor(quantity));
  const entry = Math.max(0, entryPrice);
  const exit = Math.max(0, exitPrice);

  if (qty <= 0 || entry <= 0) {
    return {
      buyTurnover: 0,
      sellTurnover: 0,
      brokerage: 0,
      stt: 0,
      exchangeTxn: 0,
      sebi: 0,
      stampDuty: 0,
      gst: 0,
      totalCharges: 0,
      breakevenMovePct: 0,
    };
  }

  const buyTurnover = qty * entry;
  const sellTurnover = qty * (exit > 0 ? exit : entry);
  const totalTurnover = buyTurnover + sellTurnover;

  const buyBrok = Math.min(buyTurnover * 0.0003, 20);
  const sellBrok = Math.min(sellTurnover * 0.0003, 20);
  const brokerage = round2(buyBrok + sellBrok);

  const stt = round2(
    productMode === "CNC" ? totalTurnover * 0.001 : sellTurnover * 0.00025,
  );
  const exchangeTxn = round2(totalTurnover * 0.0000345);
  const sebi = round2(totalTurnover * 0.000002);
  const stampDuty = round2(totalTurnover * 0.00003);
  const gst = round2((brokerage + exchangeTxn + sebi) * 0.18);
  const totalCharges = round2(brokerage + stt + exchangeTxn + sebi + stampDuty + gst);
  const breakevenMovePct = buyTurnover > 0 ? Number(((totalCharges / buyTurnover) * 100).toFixed(3)) : 0;

  return {
    buyTurnover: round2(buyTurnover),
    sellTurnover: round2(sellTurnover),
    brokerage,
    stt,
    exchangeTxn,
    sebi,
    stampDuty,
    gst,
    totalCharges,
    breakevenMovePct,
  };
}

export function roundToTick(price: number, tickSize = 0.05): number {
  const tick = Number.isFinite(tickSize) && tickSize > 0 ? tickSize : 0.05;
  return Number((Math.round(price / tick) * tick).toFixed(2));
}
