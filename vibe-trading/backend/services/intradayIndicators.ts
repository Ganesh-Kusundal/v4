/**
 * Pure intraday indicator math over `IntradayBar` (spec 0006 Task 3).
 *
 * No fetch and no wall clock: every time-dependent input (pace needs
 * `nowMinutesIST`) is an argument so tests are deterministic. Definitions
 * mirror the Python sources named per function; parity fixtures live in
 * `backend/__tests__/intradayIndicators.test.ts`.
 */
import type { IntradayBar } from "./marketData.ts";

const SESSION_OPEN_MINUTES = 555; // 09:15 IST
const SESSION_MINUTES = 375; // 09:15-15:30 IST

function barDate(time: string): string {
  return time.slice(0, 10);
}

function barMinutesOfDay(time: string): number {
  const hours = Number(time.slice(11, 13));
  const minutes = Number(time.slice(14, 16));
  return hours * 60 + minutes;
}

function round4(n: number): number {
  return Number(n.toFixed(4));
}

/**
 * Session VWAP aligned with the input bars: typical price
 * (high+low+close)/3 times volume, accumulated per IST session day and
 * reset when the bar date changes. Null while cumulative session volume
 * is zero. Matches `_fn_vwap` with anchor=session in
 * `tradex_analytics/indicators.py` (`vwap_session`).
 */
export function sessionVwap(bars: IntradayBar[]): Array<number | null> {
  const out: Array<number | null> = [];
  let currentDay: string | null = null;
  let cumVolume = 0;
  let cumTypicalVolume = 0;
  for (const bar of bars) {
    const day = barDate(bar.time);
    if (day !== currentDay) {
      currentDay = day;
      cumVolume = 0;
      cumTypicalVolume = 0;
    }
    const volume = Math.max(0, Number(bar.volume) || 0);
    const typical = (bar.high + bar.low + bar.close) / 3;
    cumVolume += volume;
    cumTypicalVolume += typical * volume;
    out.push(cumVolume > 0 ? round4(cumTypicalVolume / cumVolume) : null);
  }
  return out;
}

/**
 * Opening range from the first fifteen session minutes. 15m bars: the first
 * bar only, and only when it starts at 09:15:00. 5m bars: the first three
 * bars at 09:15/09:20/09:25. `complete` is false when a needed bar is
 * missing or the first bar starts after 09:15 (for example Dhan dropped the
 * open bar) — the range is then unknown (null), never silently shifted.
 */
export function openingRange(
  bars: IntradayBar[],
  timeframe: "5m" | "15m",
): { high: number | null; low: number | null; complete: boolean } {
  const incomplete = { high: null, low: null, complete: false };
  if (bars.length === 0) return incomplete;
  const first = bars[0];
  if (barMinutesOfDay(first.time) !== SESSION_OPEN_MINUTES) return incomplete;
  if (timeframe === "15m") {
    return { high: first.high, low: first.low, complete: true };
  }
  const needed = [SESSION_OPEN_MINUTES, SESSION_OPEN_MINUTES + 5, SESSION_OPEN_MINUTES + 10];
  const window: IntradayBar[] = [];
  for (const minute of needed) {
    const found = bars.find((b) => barMinutesOfDay(b.time) === minute);
    if (!found) return incomplete;
    window.push(found);
  }
  return {
    high: Math.max(...window.map((b) => b.high)),
    low: Math.min(...window.map((b) => b.low)),
    complete: true,
  };
}

/**
 * Last Wilder ATR value: seed is the simple average of the first `period`
 * true ranges, then prev = (prev*(period-1)+tr)/period. Matches `atr` at
 * `tradex_analytics/indicators.py:474`. Null with fewer than `period` bars.
 */
export function wilderAtr(bars: IntradayBar[], period = 14): number | null {
  if (!Number.isFinite(period) || period <= 0 || bars.length < period) return null;
  const trs = bars.map((b, i) =>
    i === 0
      ? b.high - b.low
      : Math.max(
          b.high - b.low,
          Math.abs(b.high - bars[i - 1].close),
          Math.abs(b.low - bars[i - 1].close),
        ),
  );
  let prev = trs.slice(0, period).reduce((sum, v) => sum + v, 0) / period;
  for (let i = period; i < trs.length; i++) {
    prev = (prev * (period - 1) + trs[i]) / period;
  }
  return prev;
}

/**
 * Volume pace for the elapsed part of the session. Elapsed minutes run from
 * 09:15 (555) to `nowMinutesIST`, clamped to the 375-minute session. The
 * same-minutes method sums prior-session bars whose start falls inside
 * today's elapsed window and compares like for like; with no prior
 * intraday bars it falls back to avgDailyVolume scaled by elapsed/375.
 * Ratio is null when the expected volume is zero — unknown, never 0.
 */
export function volumePace(args: {
  todayBars: IntradayBar[];
  priorSessions: IntradayBar[][];
  avgDailyVolume: number;
  nowMinutesIST: number;
}): { ratio: number | null; method: "same-minutes" | "elapsed-fraction"; elapsedMinutes: number } {
  const elapsedMinutes = Math.max(
    0,
    Math.min(SESSION_MINUTES, args.nowMinutesIST - SESSION_OPEN_MINUTES),
  );
  const tradedToday = args.todayBars.reduce(
    (sum, b) => sum + Math.max(0, Number(b.volume) || 0),
    0,
  );
  const windowEnd = SESSION_OPEN_MINUTES + elapsedMinutes;
  let priorWindowVolume = 0;
  let priorBarCount = 0;
  for (const session of args.priorSessions) {
    for (const bar of session) {
      const minute = barMinutesOfDay(bar.time);
      if (minute >= SESSION_OPEN_MINUTES && minute < windowEnd) {
        priorWindowVolume += Math.max(0, Number(bar.volume) || 0);
        priorBarCount += 1;
      }
    }
  }
  if (priorBarCount > 0) {
    return {
      ratio: priorWindowVolume > 0 ? tradedToday / priorWindowVolume : null,
      method: "same-minutes",
      elapsedMinutes,
    };
  }
  const expected = (Math.max(0, Number(args.avgDailyVolume) || 0) * elapsedMinutes) / SESSION_MINUTES;
  return {
    ratio: expected > 0 ? tradedToday / expected : null,
    method: "elapsed-fraction",
    elapsedMinutes,
  };
}

/**
 * OLS beta of stock daily returns on benchmark daily returns over aligned
 * equal-length close arrays. Null when fewer than 30 return pairs exist or
 * benchmark variance is zero. `sessions` reports the return-pair count.
 */
export function olsBeta(
  stockCloses: number[],
  benchCloses: number[],
): { beta: number | null; sessions: number } {
  const n = Math.min(stockCloses.length, benchCloses.length);
  const stockReturns: number[] = [];
  const benchReturns: number[] = [];
  for (let i = 1; i < n; i++) {
    const prevStock = stockCloses[i - 1];
    const prevBench = benchCloses[i - 1];
    if (!(prevStock > 0) || !(prevBench > 0)) continue;
    stockReturns.push((stockCloses[i] - prevStock) / prevStock);
    benchReturns.push((benchCloses[i] - prevBench) / prevBench);
  }
  const sessions = stockReturns.length;
  if (sessions < 30) return { beta: null, sessions };
  const meanStock = stockReturns.reduce((s, v) => s + v, 0) / sessions;
  const meanBench = benchReturns.reduce((s, v) => s + v, 0) / sessions;
  let covariance = 0;
  let benchVariance = 0;
  for (let i = 0; i < sessions; i++) {
    const benchDeviation = benchReturns[i] - meanBench;
    covariance += (stockReturns[i] - meanStock) * benchDeviation;
    benchVariance += benchDeviation * benchDeviation;
  }
  if (!(benchVariance > 0) || !Number.isFinite(benchVariance)) return { beta: null, sessions };
  const beta = covariance / benchVariance;
  return { beta: Number.isFinite(beta) ? beta : null, sessions };
}
