/* Payloads in exactly the shape of .superpowers/sdd/2026-12-17-strategy-brain/api-contract.md. */
import type { BrainCycle, BrainJob, BrainRun, BrainRunSummary, BrainTried, RuleSetDto } from "@/lib/brain";

export const V1: RuleSetDto = {
  strategy_id: "sma_cross", params: { fast: 5, slow: 20 }, side: "both", regime_filter: "off", vwap_side: "off",
  entry_window: ["09:15", "15:00"], gap_max_pct: null, min_rel_volume: null, loss_cooldown_bars: 0,
  time_exit_bars: 0, risk_fraction: "0.01", version: 1,
};
export const V2: RuleSetDto = { ...V1, params: { fast: 8, slow: 20 }, vwap_side: "with", version: 2 };

export const SUMMARY: BrainRunSummary = {
  run_id: "run-b", strategy_id: "sma_cross", state: "finished", started_at: 1766000000,
  cycles: 2, current_version: 2, promotable: false, error: null,
};

export const RUN: BrainRun = {
  run_id: "run-b", strategy_id: "sma_cross", state: "finished",
  started_at: 1766000000, finished_at: 1766000900, wall_seconds: 900.0,
  config: {
    symbols: ["RELIANCE", "TCS"], timeframe: "5m", start: "2024-01-01", end: "2026-12-17",
    train_days: 365, slice_days: 95, holdout_days: 180, min_round_trips: 30, max_proposals: 2,
  },
  hard_rails: { capital: 1000000, max_drawdown: 0.2, costs: "fees + slippage on", square_off: "15:00" },
  versions: [
    { version: 1, rule_hash: "h1", rule_set: V1 },
    { version: 2, rule_hash: "h2", rule_set: V2 },
  ],
  equity: [{ time: 1735669800, value: 1000000.0 }],
  holdout_used: false,
  final_report: null,
  survivorship_note: "universe is today's index membership; earlier years are flattered",
  error: null,
};

/** The same run while it is still walking forward: the only state the actions accept. */
export const RUNNING: BrainRun = { ...RUN, state: "running", finished_at: null };

export const job = (state: BrainJob["state"], over: Partial<BrainJob> = {}): BrainJob => ({
  job_id: "j1", kind: "run_slice", run_id: "run-b", state, error: null,
  created_at: "2026-12-17T10:00:00Z", finished_at: state === "done" || state === "failed" ? "2026-12-17T10:01:00Z" : null,
  ...over,
});

const SCORE = {
  net_pnl: -1200.5, max_drawdown_pct: -3.2, win_rate: 0.41, expectancy: -8.1,
  profit_factor: 0.8, round_trips: 148, fees: 5321.0,
};

export const CYCLES: BrainCycle[] = [
  {
    cycle_id: "c0", index: 0, window: { start: "2025-01-01", end: "2025-04-05" }, version: 1,
    scorecard: SCORE,
    rows: [{ dimension: "trend", bucket: "up", n: 40, wins: 22, net_pnl: 300.0, avg_win: 120.0, avg_loss: -70.0, fees: 800.0, worst_mae: 400.0 }],
    skipped_by_reason: {}, equity_end: 998799.5, drawdown: 0.012, proposals: [],
  },
  {
    cycle_id: "c1", index: 1, window: { start: "2025-04-06", end: "2025-07-10" }, version: 2,
    scorecard: { ...SCORE, max_drawdown_pct: -3.2145678901234 },
    rows: [
      { dimension: "trend", bucket: "chop", n: 12, wins: 3, net_pnl: -900.0, avg_win: 110.0, avg_loss: -85.0, fees: 1400.0, worst_mae: 620.1234567 },
      { dimension: "trend", bucket: "up", n: 40, wins: 22, net_pnl: 300.0, avg_win: null, avg_loss: null, fees: 800.0, worst_mae: null },
    ],
    skipped_by_reason: { vwap_side: 12 },
    equity_end: 997000.0, drawdown: 0.02,
    proposals: [
      {
        proposal_id: "p1", source: "model",
        diagnosis: "Losses cluster in choppy trend buckets",
        hypothesis: "Trading with VWAP avoids chop entries",
        diff: { vwap_side: "with" }, status: "rejected", reason: "net P&L not higher",
        trial: { scorecard: { ...SCORE, net_pnl: -1500.0 }, stress_scorecard: { ...SCORE, net_pnl: -2500.0 }, sharpe: 0.4 },
      },
      {
        proposal_id: "p2", source: "neighbour", diagnosis: "", hypothesis: "",
        diff: null, status: "invalid", reason: "field not in menu", trial: null,
      },
      {
        proposal_id: "p3", source: "neighbour", diagnosis: "Few winners after 14:00",
        hypothesis: "A shorter entry window keeps the edge", diff: { entry_window: ["09:30", "14:00"] },
        status: "proposed", reason: "", trial: null,
      },
    ],
  },
];

export const TRIED: BrainTried = {
  tried: [
    { cycle: null, rule_hash: "h1", diff: null, status: "seed", reason: "", net_pnl: null },
    { cycle: 0, rule_hash: "h9", diff: { side: "long" }, status: "rejected", reason: "net P&L not higher", net_pnl: -2100.0 },
    { cycle: 1, rule_hash: "h2", diff: { "params.fast": 8 }, status: "adopted", reason: "", net_pnl: 400.0 },
  ],
};
