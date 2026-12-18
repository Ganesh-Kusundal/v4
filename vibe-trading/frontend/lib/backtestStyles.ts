import type { api } from "./api";

export type LabStyle = "intraday" | "swing" | "positional";

export interface StylePreset {
  interval: string;
  intervals: string[];
  /** Calendar days the run window looks back. */
  windowDays: number;
  /** Flatten-by time ("HH:MM", IST) or null when positions are carried. */
  squareOff: string | null;
}

export const STYLE_PRESETS: Record<LabStyle, StylePreset> = {
  intraday: { interval: "5m", intervals: ["1m", "5m", "15m"], windowDays: 7, squareOff: "15:00" },
  swing: { interval: "D", intervals: ["D"], windowDays: 183, squareOff: null },
  positional: { interval: "D", intervals: ["D"], windowDays: 730, squareOff: null },
};

export interface LabForm {
  strategyId: string;
  params?: Record<string, unknown>;
  /** One of the style's `intervals`; anything else falls back to the preset. */
  interval?: string;
  /** Run window, UTC epoch seconds; default the style's lookback ending now. */
  from?: number;
  to?: number;
  universe: string[];
  initialCapital?: number;
  fillModel?: string;
  sizing?: Record<string, unknown>;
  risk?: Record<string, unknown>;
}

type PlanBody = Parameters<typeof api.submitRun>[0];

// A backtested run takes its window from `from`/`to` (UTC epoch seconds); the server reads
// `window_days` only for a screened run (routes/research.py `_effective_spec`), so it is inert here.
export function planFor(style: LabStyle, form: LabForm, now: number = Date.now()): PlanBody {
  const p = STYLE_PRESETS[style];
  const params = { ...form.params, ...(p.squareOff ? { square_off_time: p.squareOff } : {}) };
  const to = form.to ?? Math.floor(now / 1000);
  return {
    interval: form.interval && p.intervals.includes(form.interval) ? form.interval : p.interval,
    window_days: p.windowDays,
    from: form.from ?? to - p.windowDays * 86400,
    to,
    fill_model: form.fillModel ?? "simulated",
    universe: form.universe,
    strategy: { id: form.strategyId, params },
    ...(form.initialCapital != null ? { initial_capital: form.initialCapital } : {}),
    ...(form.sizing ? { sizing: form.sizing } : {}),
    ...(form.risk ? { risk: form.risk } : {}),
  };
}

/** Replay clock filter: what had happened by `clock` (epoch seconds), in input order. */
export function revealUpTo<T extends { time: number }>(items: readonly T[], clock: number): T[] {
  return items.filter((i) => i.time <= clock);
}

/** Distinct IST session days (YYYY-MM-DD) in true UTC epoch-second stamps (a 00:00 IST daily bar is 18:30Z the day before). */
export function tradingDaysOf(times: number[]): string[] {
  return [...new Set(times.map((t) => new Date((t + 19800) * 1000).toISOString().slice(0, 10)))].sort();
}
