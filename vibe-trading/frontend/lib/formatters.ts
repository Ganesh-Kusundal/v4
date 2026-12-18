import i18n from '@/i18n';

const METRIC_LABELS_EN: Record<string, string> = {
  total_return: "Total Return",
  annual_return: "Annual",
  sharpe: "Sharpe",
  max_drawdown: "Max DD",
  win_rate: "Win Rate",
  trade_count: "Trades",
  final_value: "Final Value",
  calmar: "Calmar",
  sortino: "Sortino",
  profit_loss_ratio: "P/L Ratio",
  max_consecutive_loss: "Max Consec. Loss",
  avg_holding_days: "Avg Hold Days",
  benchmark_return: "Benchmark",
  excess_return: "Excess Return",
  information_ratio: "IR",
};

const METRIC_LABELS_ZH: Record<string, string> = {
  total_return: "总收益率",
  annual_return: "年化",
  sharpe: "夏普比率",
  max_drawdown: "最大回撤",
  win_rate: "胜率",
  trade_count: "交易次数",
  final_value: "最终净值",
  calmar: "卡尔马",
  sortino: "索提诺",
  profit_loss_ratio: "盈亏比",
  max_consecutive_loss: "最大连续亏损",
  avg_holding_days: "平均持仓天数",
  benchmark_return: "基准收益",
  excess_return: "超额收益",
  information_ratio: "IR",
};

// Canonical metric key set (English labels). Kept exported so consumers and
// tests have a stable label map; localized lookups go through getMetricLabel.
export const METRIC_LABELS = METRIC_LABELS_EN;

// Keys the server's standard backtest report adds. Kept apart from METRIC_LABELS so the
// chat/Reports card order (DISPLAY_ORDER) is unchanged; getMetricLabel reads both.
// Per-trip figures (win rate, profit factor, expectancy, win/loss sizes) are net of fees.
const LAB_METRIC_LABELS: Record<string, string> = {
  net_profit: "Net P&L",
  cagr: "CAGR",
  volatility: "Volatility",
  exposure: "Exposure",
  num_trades: "Fills",
  num_round_trips: "Round Trips",
  win_rate: "Win Rate",
  profit_factor: "Profit Factor",
  expectancy: "Expectancy",
  avg_win: "Avg Win",
  avg_loss: "Avg Loss",
  avg_win_loss_ratio: "Avg Win/Loss Ratio",
  largest_win: "Largest Win",
  largest_loss: "Largest Loss",
  avg_holding_minutes: "Avg Hold",
  max_consecutive_losses: "Max Consec. Losses",
  recovery_factor: "Recovery Factor",
  avg_drawdown_duration_days: "Avg DD Duration",
  max_drawdown_duration_days: "Max DD Duration",
  max_drawdown_amount: "Max Drawdown Amount",
  initial_capital: "Initial Capital",
  total_days: "Total Days",
  total_fees: "Total Fees",
  num_rejected: "Rejected Orders",
  num_unfilled: "Unfilled Orders",
  open_at_day_end: "Open at Day End",
  square_off_unfilled: "Square-off Unfilled",
  square_off_missing_bar: "Square-off No Bar",
};

/** `lab`: the research lab's labels win (per-trip figures are net of fees). */
export function getMetricLabel(k: string, lab = false): string {
  if (lab && LAB_METRIC_LABELS[k]) return LAB_METRIC_LABELS[k];
  const lang = i18n.language;
  if (lang.startsWith('zh')) return METRIC_LABELS_ZH[k] || METRIC_LABELS_EN[k] || LAB_METRIC_LABELS[k] || k;
  return METRIC_LABELS_EN[k] || LAB_METRIC_LABELS[k] || k;
}

export const LAB_METRIC_GROUPS: Record<"Returns" | "Risk" | "Trades" | "Costs", string[]> = {
  Returns: ["total_return", "net_profit", "benchmark_return", "cagr"],
  Risk: ["sharpe", "sortino", "calmar", "max_drawdown", "volatility", "exposure"],
  Trades: [
    "num_round_trips", "win_rate", "profit_factor", "expectancy", "avg_win", "avg_loss",
    "largest_win", "largest_loss", "avg_holding_minutes", "max_consecutive_losses", "num_trades",
  ],
  Costs: [
    "total_fees", "num_rejected", "num_unfilled", "open_at_day_end",
    "square_off_unfilled", "square_off_missing_bar",
  ],
};

const PCT_KEYS = ["total_return", "annual_return", "win_rate", "max_drawdown", "benchmark_return", "excess_return", "cagr"];
const PLAIN_PCT_KEYS = ["volatility", "exposure"]; // a level, not a gain or loss: no "+"
const RATIO_KEYS = ["sharpe", "calmar", "sortino", "profit_loss_ratio", "information_ratio"];
const INT_KEYS = [
  "trade_count", "max_consecutive_loss", "max_consecutive_losses", "num_trades", "num_round_trips",
  "total_days", "num_rejected", "num_unfilled", "open_at_day_end", "square_off_unfilled", "square_off_missing_bar",
];
const MONEY_KEYS = [
  "net_profit", "total_fees", "expectancy", "avg_win", "avg_loss", "largest_win", "largest_loss",
  "max_drawdown_amount", "initial_capital",
];
const UNSIGNED_RATIO_KEYS = new Set(["profit_factor", "recovery_factor", "avg_win_loss_ratio"]);
const DURATION_DAY_KEYS = new Set(["avg_drawdown_duration_days", "max_drawdown_duration_days"]);
const NEUTRAL_KEYS = new Set([
  "trade_count", "avg_holding_days", "final_value", "num_trades", "num_round_trips", "num_rejected",
  "num_unfilled", "total_fees", "avg_holding_minutes", "volatility", "exposure", "open_at_day_end",
  "square_off_unfilled", "square_off_missing_bar", "initial_capital", "total_days", "max_drawdown_amount",
]);

const EM_DASH = "—";

export type MetricTierLevel = "excellent" | "good" | "poor" | "neutral";

export interface MetricTier {
  label: string;
  tier: MetricTierLevel;
}

export function formatDurationDays(days: number | null | undefined): string {
  if (days == null || !Number.isFinite(days)) return EM_DASH;
  return days >= 45 ? `${(days / 30).toFixed(1)} Months` : `${Math.round(days)} Days`;
}

function formatRupees(v: number): string {
  const body = Math.abs(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${v < 0 && body !== "0.00" ? "-" : ""}₹${body}`;
}

function formatHolding(minutes: number): string {
  const m = Math.round(minutes);
  if (m >= 1440) return `${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h`;
  return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
}

export function formatMetricVal(k: string, v: number | null | undefined): string {
  // A metric the server could not define is null; showing 0 there would be a number nobody computed.
  if (v == null || !Number.isFinite(v)) return EM_DASH;
  if (MONEY_KEYS.includes(k)) return formatRupees(v);
  if (k === "avg_holding_minutes") return formatHolding(v);
  if (DURATION_DAY_KEYS.has(k)) return formatDurationDays(v);
  if (UNSIGNED_RATIO_KEYS.has(k)) return v.toFixed(2);
  if (PLAIN_PCT_KEYS.includes(k)) return `${(v * 100).toFixed(2)}%`;
  if (PCT_KEYS.includes(k)) {
    const sign = v > 0 ? "+" : "";
    return `${sign}${(v * 100).toFixed(2)}%`;
  }
  if (RATIO_KEYS.includes(k)) {
    const sign = v > 0 ? "+" : "";
    return `${sign}${v.toFixed(2)}`;
  }
  if (INT_KEYS.includes(k)) return String(Math.round(v));
  // Pinned locale: backtest metrics must render identically on every operator
  // machine. The ambient locale (en-IN groups as 12,34,567) is a display
  // preference, not a data format, and made this gate machine-dependent.
  if (k === "final_value") return v.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (k === "avg_holding_days") return v.toFixed(1);
  return v.toFixed(4);
}

export function metricSentiment(k: string, v: number | null | undefined): "positive" | "neutral" | "negative" {
  if (v == null || NEUTRAL_KEYS.has(k)) return "neutral";
  if (k === "max_drawdown") return v > -0.05 ? "positive" : v > -0.2 ? "neutral" : "negative";
  if (k === "max_consecutive_loss" || k === "max_consecutive_losses") return v <= 3 ? "positive" : v <= 6 ? "neutral" : "negative";
  if (k === "win_rate") return v >= 0.5 ? "positive" : v >= 0.35 ? "neutral" : "negative";
  if (k === "sharpe" || k === "calmar" || k === "sortino") return v >= 1.0 ? "positive" : v >= 0.3 ? "neutral" : "negative";
  if (k === "profit_factor") return v > 1 ? "positive" : v === 1 ? "neutral" : "negative";
  if (k === "recovery_factor") return v > 4 ? "positive" : v >= 2 ? "neutral" : "negative";
  if (k === "avg_win_loss_ratio") return v > 1.5 ? "positive" : v >= 1 ? "neutral" : "negative";
  if (k === "avg_drawdown_duration_days" || k === "max_drawdown_duration_days") {
    return v < 90 ? "positive" : v <= 180 ? "neutral" : "negative";
  }
  if (k === "information_ratio") return v >= 0.5 ? "positive" : v >= 0 ? "neutral" : "negative";
  return v > 0 ? "positive" : v === 0 ? "neutral" : "negative";
}

export function metricTier(key: string, value: number | null | undefined): MetricTier {
  if (value == null || !Number.isFinite(value)) return { label: "N/A", tier: "neutral" };
  switch (key) {
    case "cagr":
      if (value > 0.2) return { label: "Excellent (>20%)", tier: "excellent" };
      if (value > 0.1) return { label: "Good (10% - 20%)", tier: "good" };
      return { label: "Poor (<=10%)", tier: "poor" };
    case "max_drawdown": {
      const dd = Math.abs(value);
      if (dd < 0.1) return { label: "Excellent (<10%)", tier: "excellent" };
      if (dd < 0.2) return { label: "Good (10% - 20%)", tier: "good" };
      return { label: "Poor (>=20%)", tier: "poor" };
    }
    case "calmar":
      if (value > 2) return { label: "Excellent (>2.0)", tier: "excellent" };
      if (value >= 1) return { label: "Good (1.0 - 2.0)", tier: "good" };
      return { label: "Poor (<1.0)", tier: "poor" };
    case "sharpe":
      if (value > 1.5) return { label: "Excellent (>1.5)", tier: "excellent" };
      if (value >= 1) return { label: "Good (1.0 - 1.5)", tier: "good" };
      return { label: "Poor (<1.0)", tier: "poor" };
    case "sortino":
      if (value > 2) return { label: "Excellent (>2.0)", tier: "excellent" };
      if (value >= 1) return { label: "Good (1.0 - 2.0)", tier: "good" };
      return { label: "Poor (<1.0)", tier: "poor" };
    case "profit_factor":
      if (value > 1.7) return { label: "Excellent (>1.7)", tier: "excellent" };
      if (value >= 1.2) return { label: "Good (1.2 - 1.7)", tier: "good" };
      return { label: "Poor (<1.2)", tier: "poor" };
    case "expectancy":
      if (value > 0) return { label: "Positive (>0)", tier: "excellent" };
      if (value === 0) return { label: "Breakeven (0)", tier: "neutral" };
      return { label: "Negative (<0)", tier: "poor" };
    case "recovery_factor":
      if (value > 4) return { label: "Excellent (>4.0)", tier: "excellent" };
      if (value >= 2) return { label: "Good (2.0 - 4.0)", tier: "good" };
      return { label: "Poor (<2.0)", tier: "poor" };
    case "win_rate":
      if (value > 0.6) return { label: "Excellent (>60%)", tier: "excellent" };
      if (value >= 0.5) return { label: "Good (50% - 60%)", tier: "good" };
      return { label: "Poor (<50%)", tier: "poor" };
    case "avg_win_loss_ratio":
      if (value > 1.5) return { label: "Excellent (>1.5)", tier: "excellent" };
      if (value >= 1) return { label: "Good (1.0 - 1.5)", tier: "good" };
      return { label: "Poor (<1.0)", tier: "poor" };
    case "max_consecutive_losses":
      if (value < 5) return { label: "Excellent (<5)", tier: "excellent" };
      if (value <= 8) return { label: "Good (5 - 8)", tier: "good" };
      return { label: "Poor (>8)", tier: "poor" };
    case "avg_drawdown_duration_days":
      if (value < 90) return { label: "Excellent (<3 Months)", tier: "excellent" };
      if (value <= 180) return { label: "Good (3 - 6 Months)", tier: "good" };
      return { label: "Poor (>6 Months)", tier: "poor" };
    default:
      return { label: EM_DASH, tier: "neutral" };
  }
}

export const DISPLAY_ORDER = [
  "total_return", "annual_return", "sharpe", "max_drawdown", "win_rate", "trade_count",
  "calmar", "sortino", "profit_loss_ratio", "max_consecutive_loss",
  "benchmark_return", "excess_return", "information_ratio", "final_value", "avg_holding_days",
];

export function formatTimestamp(ts: number): string {
  const d = new Date(ts);
  return `${d.getHours().toString().padStart(2, "0")}:${d.getMinutes().toString().padStart(2, "0")}`;
}

const IST_DATETIME = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

/** True UTC epoch seconds (the run result's basis) on the IST wall clock, e.g. "23 Sept 2026, 11:00". */
export function formatIstTime(sec: number): string {
  return IST_DATETIME.format(sec * 1000);
}

export function abbreviateNum(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 1e9) return (v / 1e9).toFixed(1) + "B";
  if (abs >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (abs >= 1e4) return (v / 1e3).toFixed(0) + "K";
  return v.toLocaleString();
}

export { pctToFraction, fractionToPct } from "./pct";
