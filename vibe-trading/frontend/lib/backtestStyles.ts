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
  universe: string[];
  initialCapital?: number;
  fillModel?: string;
  sizing?: Record<string, unknown>;
  risk?: Record<string, unknown>;
}

type PlanBody = Parameters<typeof api.submitRun>[0];

export function planFor(style: LabStyle, form: LabForm): PlanBody {
  const p = STYLE_PRESETS[style];
  const params = { ...form.params, ...(p.squareOff ? { square_off_time: p.squareOff } : {}) };
  return {
    interval: p.interval,
    window_days: p.windowDays,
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

/** Distinct session days (YYYY-MM-DD) in epoch-second stamps; stamps are IST wall clock read as UTC. */
export function tradingDaysOf(times: number[]): string[] {
  return [...new Set(times.map((t) => new Date(t * 1000).toISOString().slice(0, 10)))].sort();
}
