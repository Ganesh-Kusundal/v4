import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { formatDurationDays, formatMetricVal, getMetricLabel, metricTier } from "@/lib/formatters";
import { BacktestPerformanceSummary } from "../BacktestPerformanceSummary";

const FULL_METRICS = {
  cagr: 0.2648,
  max_drawdown: -0.0821,
  max_drawdown_amount: 82100,
  calmar: 3.23,
  sharpe: 1.85,
  sortino: 2.64,
  profit_factor: 1.92,
  expectancy: 1487.32,
  recovery_factor: 6.72,
  win_rate: 0.564,
  avg_win_loss_ratio: 1.68,
  max_consecutive_losses: 4,
  avg_drawdown_duration_days: 84,
  max_drawdown_duration_days: 132,
  net_profit: 1820679.25,
  num_round_trips: 1224,
  num_trades: 2448,
  total_days: 762,
  initial_capital: 1000000,
  period_start: "2024-01-01",
  period_end: "2026-01-31",
};

const FULL_CALENDAR = {
  best_year: { period: "2024", pnl: 910450.5 },
  best_month: { period: "2024-01", pnl: 215300 },
  worst_month: { period: "2026-01", pnl: -64200.25 },
};

const EXPECTED_CARD_HEADINGS = [
  "CAGR",
  "Max Drawdown",
  "Calmar Ratio",
  "Sharpe Ratio",
  "Sortino Ratio",
  "Profit Factor",
  "Expectancy",
  "Recovery Factor",
  "Win Rate",
  "Avg Win/Loss Ratio",
  "Max Consecutive Losses",
  "Avg Drawdown Duration",
];

describe("formatDurationDays", () => {
  it("formats durations under 45 days in Days and 45+ days in Months", () => {
    expect(formatDurationDays(0)).toBe("0 Days");
    expect(formatDurationDays(44)).toBe("44 Days");
    expect(formatDurationDays(45)).toBe("1.5 Months");
    expect(formatDurationDays(84)).toBe("2.8 Months");
    expect(formatDurationDays(null)).toBe("—");
    expect(formatDurationDays(undefined)).toBe("—");
    expect(formatDurationDays(Number.NaN)).toBe("—");
  });
});

describe("metricTier", () => {
  it("grades all 12 performance metrics with clear non-color-only labels", () => {
    expect(metricTier("cagr", 0.25)).toEqual({ label: "Excellent (>20%)", tier: "excellent" });
    expect(metricTier("cagr", 0.15)).toEqual({ label: "Good (10% - 20%)", tier: "good" });
    expect(metricTier("cagr", 0.05)).toEqual({ label: "Poor (<=10%)", tier: "poor" });

    expect(metricTier("max_drawdown", -0.0821)).toEqual({ label: "Excellent (<10%)", tier: "excellent" });
    expect(metricTier("max_drawdown", -0.15)).toEqual({ label: "Good (10% - 20%)", tier: "good" });
    expect(metricTier("max_drawdown", -0.25)).toEqual({ label: "Poor (>=20%)", tier: "poor" });

    expect(metricTier("calmar", 2.5)).toEqual({ label: "Excellent (>2.0)", tier: "excellent" });
    expect(metricTier("calmar", 1.2)).toEqual({ label: "Good (1.0 - 2.0)", tier: "good" });
    expect(metricTier("calmar", 0.5)).toEqual({ label: "Poor (<1.0)", tier: "poor" });

    expect(metricTier("sharpe", 1.8)).toEqual({ label: "Excellent (>1.5)", tier: "excellent" });
    expect(metricTier("sharpe", 1.1)).toEqual({ label: "Good (1.0 - 1.5)", tier: "good" });
    expect(metricTier("sharpe", 0.4)).toEqual({ label: "Poor (<1.0)", tier: "poor" });

    expect(metricTier("sortino", 2.4)).toEqual({ label: "Excellent (>2.0)", tier: "excellent" });
    expect(metricTier("sortino", 1.5)).toEqual({ label: "Good (1.0 - 2.0)", tier: "good" });
    expect(metricTier("sortino", 0.8)).toEqual({ label: "Poor (<1.0)", tier: "poor" });

    expect(metricTier("profit_factor", 1.9)).toEqual({ label: "Excellent (>1.7)", tier: "excellent" });
    expect(metricTier("profit_factor", 1.4)).toEqual({ label: "Good (1.2 - 1.7)", tier: "good" });
    expect(metricTier("profit_factor", 0.9)).toEqual({ label: "Poor (<1.2)", tier: "poor" });

    expect(metricTier("expectancy", 1487.32)).toEqual({ label: "Positive (>0)", tier: "excellent" });
    expect(metricTier("expectancy", 0)).toEqual({ label: "Breakeven (0)", tier: "neutral" });
    expect(metricTier("expectancy", -50)).toEqual({ label: "Negative (<0)", tier: "poor" });

    expect(metricTier("recovery_factor", 6.72)).toEqual({ label: "Excellent (>4.0)", tier: "excellent" });
    expect(metricTier("recovery_factor", 3.0)).toEqual({ label: "Good (2.0 - 4.0)", tier: "good" });
    expect(metricTier("recovery_factor", 1.2)).toEqual({ label: "Poor (<2.0)", tier: "poor" });

    expect(metricTier("win_rate", 0.65)).toEqual({ label: "Excellent (>60%)", tier: "excellent" });
    expect(metricTier("win_rate", 0.564)).toEqual({ label: "Good (50% - 60%)", tier: "good" });
    expect(metricTier("win_rate", 0.42)).toEqual({ label: "Poor (<50%)", tier: "poor" });

    expect(metricTier("avg_win_loss_ratio", 1.68)).toEqual({ label: "Excellent (>1.5)", tier: "excellent" });
    expect(metricTier("avg_win_loss_ratio", 1.2)).toEqual({ label: "Good (1.0 - 1.5)", tier: "good" });
    expect(metricTier("avg_win_loss_ratio", 0.8)).toEqual({ label: "Poor (<1.0)", tier: "poor" });

    expect(metricTier("max_consecutive_losses", 4)).toEqual({ label: "Excellent (<5)", tier: "excellent" });
    expect(metricTier("max_consecutive_losses", 6)).toEqual({ label: "Good (5 - 8)", tier: "good" });
    expect(metricTier("max_consecutive_losses", 10)).toEqual({ label: "Poor (>8)", tier: "poor" });

    expect(metricTier("avg_drawdown_duration_days", 84)).toEqual({ label: "Excellent (<3 Months)", tier: "excellent" });
    expect(metricTier("avg_drawdown_duration_days", 120)).toEqual({ label: "Good (3 - 6 Months)", tier: "good" });
    expect(metricTier("avg_drawdown_duration_days", 200)).toEqual({ label: "Poor (>6 Months)", tier: "poor" });

    expect(metricTier("cagr", null)).toEqual({ label: "N/A", tier: "neutral" });
    expect(metricTier("calmar", Number.POSITIVE_INFINITY)).toEqual({ label: "N/A", tier: "neutral" });
  });
});

describe("new formatter entries", () => {
  it("formats new report metrics and drops stale (gross) lab labels", () => {
    expect(formatMetricVal("avg_win_loss_ratio", 1.68)).toBe("1.68");
    expect(formatMetricVal("recovery_factor", 6.72)).toBe("6.72");
    expect(formatMetricVal("avg_drawdown_duration_days", 84)).toBe("2.8 Months");
    expect(getMetricLabel("avg_win_loss_ratio", true)).toBe("Avg Win/Loss Ratio");
    expect(getMetricLabel("recovery_factor", true)).toBe("Recovery Factor");
    expect(getMetricLabel("avg_drawdown_duration_days", true)).toBe("Avg DD Duration");
    expect(getMetricLabel("win_rate", true)).toBe("Win Rate");
    expect(getMetricLabel("profit_factor", true)).toBe("Profit Factor");
    expect(getMetricLabel("expectancy", true)).toBe("Expectancy");
  });
});

describe("BacktestPerformanceSummary", () => {
  it("renders all 12 performance cards, header stats, and footer calendar summary", () => {
    render(<BacktestPerformanceSummary metrics={FULL_METRICS} calendarSummary={FULL_CALENDAR} />);

    // Header stats
    const header = screen.getByTestId("perf-summary-header");
    expect(within(header).getByText("01 Jan 2024 – 31 Jan 2026")).toBeInTheDocument();
    expect(within(header).getByText("1224")).toBeInTheDocument();
    expect(within(header).getByText("762")).toBeInTheDocument();
    expect(within(header).getByText("₹10,00,000.00")).toBeInTheDocument();

    // All 12 card headings
    for (const heading of EXPECTED_CARD_HEADINGS) {
      expect(screen.getByRole("heading", { level: 3, name: heading })).toBeInTheDocument();
    }

    // Card values and non-color-only tier badges
    expect(screen.getByText("+26.48%")).toBeInTheDocument();
    expect(screen.getByText("-8.21%")).toBeInTheDocument();
    expect(screen.getByText("Peak-to-trough: ₹82,100.00")).toBeInTheDocument();
    expect(screen.getByText("₹1,487.32")).toBeInTheDocument();
    expect(screen.getByText("6.72")).toBeInTheDocument();
    expect(screen.getByText("2.8 Months")).toBeInTheDocument();
    expect(screen.getByText("Max: 4.4 Months")).toBeInTheDocument();
    expect(screen.getByText("Excellent (>20%)")).toBeInTheDocument();
    expect(screen.getByText("Good (50% - 60%)")).toBeInTheDocument();

    // Footer calendar summary and overall rating
    const footer = screen.getByTestId("perf-summary-footer");
    expect(within(footer).getByText("₹18,20,679.25")).toBeInTheDocument();
    expect(within(footer).getByText("2024")).toBeInTheDocument();
    expect(within(footer).getByText("Jan 2024")).toBeInTheDocument();
    expect(within(footer).getByText("Jan 2026")).toBeInTheDocument();
    expect(within(footer).getByText("₹9,10,450.50")).toBeInTheDocument();
    expect(within(footer).getByText("₹2,15,300.00")).toBeInTheDocument();
    expect(within(footer).getByText("-₹64,200.25")).toBeInTheDocument();
    expect(within(footer).getByText("EXCELLENT")).toBeInTheDocument();
  });

  it("renders em-dash and neutral tier for undefined intraday/zero-drawdown metrics", () => {
    const { container } = render(
      <BacktestPerformanceSummary
        metrics={{
          cagr: null,
          max_drawdown: 0,
          calmar: null,
          sharpe: null,
          sortino: null,
          profit_factor: null,
          expectancy: null,
          recovery_factor: null,
          win_rate: null,
          avg_win_loss_ratio: null,
          max_consecutive_losses: null,
          avg_drawdown_duration_days: null,
          net_profit: 0,
          num_round_trips: 0,
          total_days: 1,
          initial_capital: 100000,
          period_start: null,
          period_end: null,
        }}
        calendarSummary={{ best_year: null, best_month: null, worst_month: null }}
      />,
    );

    expect(container.textContent).not.toMatch(/NaN|Infinity/);
    const cagrCard = screen.getByRole("heading", { level: 3, name: "CAGR" }).closest("[data-metric-key='cagr']")!;
    expect(within(cagrCard as HTMLElement).getByText("—")).toBeInTheDocument();
    expect(within(cagrCard as HTMLElement).getByText("N/A")).toBeInTheDocument();

    const calmarCard = screen.getByRole("heading", { level: 3, name: "Calmar Ratio" }).closest("[data-metric-key='calmar']")!;
    expect(within(calmarCard as HTMLElement).getByText("—")).toBeInTheDocument();

    const recoveryCard = screen.getByRole("heading", { level: 3, name: "Recovery Factor" }).closest("[data-metric-key='recovery_factor']")!;
    expect(within(recoveryCard as HTMLElement).getByText("—")).toBeInTheDocument();

    const ddDurCard = screen.getByRole("heading", { level: 3, name: "Avg Drawdown Duration" }).closest("[data-metric-key='avg_drawdown_duration_days']")!;
    expect(within(ddDurCard as HTMLElement).getByText("—")).toBeInTheDocument();
    expect(within(ddDurCard as HTMLElement).getByText("N/A")).toBeInTheDocument();

    // Only max_drawdown: 0 is scored (< 4 scored metrics), so overall grade must stay N/A.
    const footer = screen.getByTestId("perf-summary-footer");
    expect(within(footer).getByText("N/A")).toBeInTheDocument();
    expect(within(footer).getByText("Insufficient metrics")).toBeInTheDocument();
  });

  it("grades overall performance as POOR when metrics miss thresholds and N/A when all are undefined", () => {
    const { rerender } = render(
      <BacktestPerformanceSummary
        metrics={{
          cagr: 0.02,
          max_drawdown: -0.35,
          calmar: 0.06,
          sharpe: 0.2,
          sortino: 0.3,
          profit_factor: 0.8,
          expectancy: -120,
          recovery_factor: 0.3,
          win_rate: 0.35,
          avg_win_loss_ratio: 0.7,
          max_consecutive_losses: 12,
          avg_drawdown_duration_days: 240,
        }}
      />,
    );
    expect(within(screen.getByTestId("perf-summary-footer")).getByText("POOR")).toBeInTheDocument();

    rerender(<BacktestPerformanceSummary metrics={{}} />);
    expect(within(screen.getByTestId("perf-summary-footer")).getByText("N/A")).toBeInTheDocument();
  });

  it("treats sub-paisa rounding dust as neutral rather than a loss", () => {
    render(<BacktestPerformanceSummary metrics={{ net_profit: -0.001 }} />);
    const footer = screen.getByTestId("perf-summary-footer");
    const valueEl = within(footer).getByText("₹0.00");
    expect(valueEl).toBeInTheDocument();
    expect(footer.textContent).not.toContain("(loss)");
    expect(valueEl.parentElement).toHaveClass("text-foreground");
    expect(valueEl.parentElement).not.toHaveClass("text-danger");
  });
});
