import { memo } from "react";
import { AlertTriangle, CheckCircle2, MinusCircle, TrendingDown, TrendingUp } from "lucide-react";
import type { CalendarPeriod, CalendarSummary } from "@/lib/api";
import {
  formatDurationDays,
  formatMetricVal,
  metricTier,
  type MetricTierLevel,
} from "@/lib/formatters";
import { cn } from "@/lib/utils";

export type BacktestSummaryMetrics = Record<string, number | string | null | undefined>;

interface Props {
  metrics: BacktestSummaryMetrics;
  calendarSummary?: CalendarSummary | null;
}

interface CardSpec {
  number: string;
  key: string;
  title: string;
  description: string;
  valueText: (value: number | null, metrics: BacktestSummaryMetrics) => string;
  subtitle?: (metrics: BacktestSummaryMetrics) => string;
}

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"] as const;

const TIER_STYLES: Record<MetricTierLevel, string> = {
  excellent: "border-success/30 bg-success/10 text-success",
  good: "border-warning/30 bg-warning/10 text-warning",
  poor: "border-danger/30 bg-danger/10 text-danger",
  neutral: "border-border bg-muted text-muted-foreground",
};

const TIER_ICON: Record<MetricTierLevel, typeof CheckCircle2> = {
  excellent: CheckCircle2,
  good: TrendingUp,
  poor: AlertTriangle,
  neutral: MinusCircle,
};

const VALUE_TONE: Record<MetricTierLevel, string> = {
  excellent: "text-success",
  good: "text-foreground",
  poor: "text-danger",
  neutral: "text-muted-foreground",
};

function asFiniteNumber(v: number | string | null | undefined): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function asString(v: number | string | null | undefined): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

function formatIsoDate(iso: string | null): string | null {
  if (!iso) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  if (!match) return iso;
  const [, year, monthStr, day] = match;
  const month = SHORT_MONTHS[Number(monthStr) - 1];
  return month ? `${day} ${month} ${year}` : iso;
}

function formatPeriodRange(start: string | null, end: string | null): string {
  const s = formatIsoDate(start);
  const e = formatIsoDate(end);
  if (s && e) return `${s} – ${e}`;
  return s ?? e ?? "—";
}

function formatCalendarPeriod(period: string | null | undefined): string {
  if (!period) return "—";
  const match = /^(\d{4})-(\d{2})$/.exec(period);
  if (!match) return period;
  const [, year, monthStr] = match;
  const month = SHORT_MONTHS[Number(monthStr) - 1];
  return month ? `${month} ${year}` : period;
}

const CARD_SPECS: readonly CardSpec[] = [
  {
    number: "01",
    key: "cagr",
    title: "CAGR",
    description: "Compound Annual Growth Rate",
    valueText: (v) => formatMetricVal("cagr", v),
  },
  {
    number: "02",
    key: "max_drawdown",
    title: "Max Drawdown",
    description: "Peak-to-trough decline",
    valueText: (v) => formatMetricVal("max_drawdown", v),
    subtitle: (m) => {
      const amount = asFiniteNumber(m.max_drawdown_amount);
      return amount != null ? `Peak-to-trough: ${formatMetricVal("max_drawdown_amount", amount)}` : "Peak-to-trough decline";
    },
  },
  {
    number: "03",
    key: "calmar",
    title: "Calmar Ratio",
    description: "CAGR / |Max Drawdown|",
    valueText: (v) => formatMetricVal("calmar", v),
  },
  {
    number: "04",
    key: "sharpe",
    title: "Sharpe Ratio",
    description: "Risk-adjusted return",
    valueText: (v) => formatMetricVal("sharpe", v),
  },
  {
    number: "05",
    key: "sortino",
    title: "Sortino Ratio",
    description: "Downside risk-adjusted return",
    valueText: (v) => formatMetricVal("sortino", v),
  },
  {
    number: "06",
    key: "profit_factor",
    title: "Profit Factor",
    description: "Net wins / |Net losses|",
    valueText: (v) => formatMetricVal("profit_factor", v),
  },
  {
    number: "07",
    key: "expectancy",
    title: "Expectancy",
    description: "Average net P&L per trade",
    valueText: (v) => formatMetricVal("expectancy", v),
  },
  {
    number: "08",
    key: "recovery_factor",
    title: "Recovery Factor",
    description: "Net profit / |Max DD amount|",
    valueText: (v) => formatMetricVal("recovery_factor", v),
  },
  {
    number: "09",
    key: "win_rate",
    title: "Win Rate",
    description: "Winning round trips %",
    valueText: (v) => formatMetricVal("win_rate", v),
  },
  {
    number: "10",
    key: "avg_win_loss_ratio",
    title: "Avg Win/Loss Ratio",
    description: "Avg win / |Avg loss|",
    valueText: (v) => formatMetricVal("avg_win_loss_ratio", v),
  },
  {
    number: "11",
    key: "max_consecutive_losses",
    title: "Max Consecutive Losses",
    description: "Longest losing streak",
    valueText: (v) => formatMetricVal("max_consecutive_losses", v),
  },
  {
    number: "12",
    key: "avg_drawdown_duration_days",
    title: "Avg Drawdown Duration",
    description: "Mean recovery time",
    valueText: (v) => formatDurationDays(v),
    subtitle: (m) => {
      const maxDur = asFiniteNumber(m.max_drawdown_duration_days);
      return maxDur != null ? `Max: ${formatDurationDays(maxDur)}` : "Mean recovery time";
    },
  },
];

function overallGrade(tiers: MetricTierLevel[]): { label: string; tier: MetricTierLevel; summary: string } {
  const scored = tiers.filter((t) => t !== "neutral");
  if (scored.length < 4) return { label: "N/A", tier: "neutral", summary: "Insufficient metrics" };
  const points = scored.reduce((sum, t) => sum + (t === "excellent" ? 2 : t === "good" ? 1 : 0), 0);
  const ratio = points / (scored.length * 2);
  const excellentCount = scored.filter((t) => t === "excellent").length;
  if (ratio >= 0.75) {
    return { label: "EXCELLENT", tier: "excellent", summary: `${excellentCount}/${scored.length} excellent` };
  }
  if (ratio >= 0.45) {
    return { label: "GOOD", tier: "good", summary: `${excellentCount}/${scored.length} excellent` };
  }
  return { label: "POOR", tier: "poor", summary: `${excellentCount}/${scored.length} excellent` };
}

function PnlValue({ value, className }: { value: number | null; className?: string }) {
  const formatted = formatMetricVal("net_profit", value);
  if (value == null) return <span className={cn("font-mono tabular-nums text-muted-foreground", className)}>—</span>;
  const rounded = Math.round(value * 100) / 100;
  const positive = rounded > 0;
  const negative = rounded < 0;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 font-mono font-semibold tabular-nums",
        positive ? "text-success" : negative ? "text-danger" : "text-foreground",
        className,
      )}
    >
      {positive ? (
        <TrendingUp className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      ) : negative ? (
        <TrendingDown className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      ) : null}
      <span>{formatted}</span>
      {positive ? (
        <span className="sr-only"> (profit)</span>
      ) : negative ? (
        <span className="sr-only"> (loss)</span>
      ) : null}
    </span>
  );
}

function CalendarCell({ label, entry }: { label: string; entry: CalendarPeriod | null | undefined }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      {entry ? (
        <div className="mt-0.5 flex flex-wrap items-baseline gap-x-2">
          <span className="text-xs font-medium text-foreground">{formatCalendarPeriod(entry.period)}</span>
          <PnlValue value={asFiniteNumber(entry.pnl)} className="text-xs" />
        </div>
      ) : (
        <p className="mt-0.5 font-mono text-xs text-muted-foreground">—</p>
      )}
    </div>
  );
}

export const BacktestPerformanceSummary = memo(function BacktestPerformanceSummary({
  metrics,
  calendarSummary,
}: Props) {
  const cardData = CARD_SPECS.map((spec) => {
    const numValue = asFiniteNumber(metrics[spec.key]);
    const tierInfo = metricTier(spec.key, numValue);
    return { spec, numValue, tierInfo };
  });

  const overall = overallGrade(cardData.map((c) => c.tierInfo.tier));
  const OverallIcon = TIER_ICON[overall.tier];

  const periodRange = formatPeriodRange(asString(metrics.period_start), asString(metrics.period_end));
  const totalTrades = formatMetricVal("num_round_trips", asFiniteNumber(metrics.num_round_trips));
  const totalDays = formatMetricVal("total_days", asFiniteNumber(metrics.total_days));
  const initialCapital = formatMetricVal("initial_capital", asFiniteNumber(metrics.initial_capital));
  const netProfit = asFiniteNumber(metrics.net_profit);

  return (
    <section
      aria-label="Backtest Performance Summary"
      className="overflow-hidden rounded-xl border bg-card shadow-sm"
    >
      <div
        data-testid="perf-summary-header"
        className="flex flex-col gap-3 border-b bg-muted/30 px-5 py-4 lg:flex-row lg:items-center lg:justify-between"
      >
        <div>
          <h2 className="text-base font-semibold tracking-tight text-foreground">
            Backtest Performance Summary
          </h2>
          <p className="text-xs text-muted-foreground">
            12-metric net-of-fees report card graded against target thresholds
          </p>
        </div>

        <dl className="grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-4">
          <div>
            <dt className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Period</dt>
            <dd className="font-mono text-xs font-medium tabular-nums text-foreground">{periodRange}</dd>
          </div>
          <div>
            <dt className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Total Trades</dt>
            <dd className="font-mono text-xs font-semibold tabular-nums text-foreground">{totalTrades}</dd>
          </div>
          <div>
            <dt className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Total Days</dt>
            <dd className="font-mono text-xs font-semibold tabular-nums text-foreground">{totalDays}</dd>
          </div>
          <div>
            <dt className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Capital</dt>
            <dd className="font-mono text-xs font-semibold tabular-nums text-foreground">{initialCapital}</dd>
          </div>
        </dl>
      </div>

      <div className="grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {cardData.map(({ spec, numValue, tierInfo }) => {
          const TierIcon = TIER_ICON[tierInfo.tier];
          const subtitle = spec.subtitle ? spec.subtitle(metrics) : spec.description;
          return (
            <article
              key={spec.key}
              data-metric-key={spec.key}
              className="flex flex-col justify-between rounded-lg border border-border/70 bg-background/60 p-3.5"
            >
              <div className="flex items-start justify-between gap-2">
                <h3 className="text-xs font-semibold text-foreground">{spec.title}</h3>
                <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted-foreground">
                  {spec.number}
                </span>
              </div>

              <p
                className={cn(
                  "mt-2 font-mono text-xl font-bold tracking-tight tabular-nums",
                  VALUE_TONE[tierInfo.tier],
                )}
              >
                {spec.valueText(numValue, metrics)}
              </p>

              <p className="mt-1 text-[11px] text-muted-foreground">{subtitle}</p>

              <div className="mt-3">
                <span
                  className={cn(
                    "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
                    TIER_STYLES[tierInfo.tier],
                  )}
                >
                  <TierIcon className="h-3 w-3 shrink-0" aria-hidden="true" />
                  <span>{tierInfo.label}</span>
                </span>
              </div>
            </article>
          );
        })}
      </div>

      <div
        data-testid="perf-summary-footer"
        className="grid grid-cols-1 gap-4 border-t bg-muted/20 px-5 py-3.5 sm:grid-cols-2 lg:grid-cols-5 lg:items-center"
      >
        <div>
          <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            Combined Total PnL
          </p>
          <div className="mt-0.5">
            <PnlValue value={netProfit} className="text-sm" />
          </div>
        </div>

        <CalendarCell label="Best Year" entry={calendarSummary?.best_year} />
        <CalendarCell label="Best Month" entry={calendarSummary?.best_month} />
        <CalendarCell label="Worst Month" entry={calendarSummary?.worst_month} />

        <div className="lg:text-right">
          <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            Overall Performance
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-2 lg:justify-end">
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-bold tracking-wide",
                TIER_STYLES[overall.tier],
              )}
            >
              <OverallIcon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{overall.label}</span>
            </span>
            <span className="text-[11px] text-muted-foreground">{overall.summary}</span>
          </div>
        </div>
      </div>
    </section>
  );
});
