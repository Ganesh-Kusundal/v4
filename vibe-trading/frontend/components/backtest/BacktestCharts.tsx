import { useMemo } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { BacktestCurvePoint, BacktestMonthlyReturn } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { useThemeDark } from "@/lib/theme-store";

function formatShortDate(dateStr: string): string {
  const parts = dateStr.split("-");
  if (parts.length !== 3) return dateStr;
  return `${parts[1]}/${parts[2]}`;
}

function formatMonthLabel(monthStr: string): string {
  const [yr, mo] = monthStr.split("-");
  if (!yr || !mo) return monthStr;
  return `${mo}/${yr.slice(2)}`;
}

function formatCurrency(val: number): string {
  if (!Number.isFinite(val)) return "—";
  return val.toLocaleString("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  });
}

function formatSignedPct(val: number, decimals = 2): string {
  if (!Number.isFinite(val)) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toFixed(decimals)}%`;
}

export type EquityDisplayMode = "return_pct" | "equity";

interface EquityCurveRechartProps {
  data: BacktestCurvePoint[];
  mode: EquityDisplayMode;
  initialCapital: number;
  symbol: string;
  height?: number;
}

export function EquityCurveRechart({
  data,
  mode,
  initialCapital,
  symbol,
  height = 310,
}: EquityCurveRechartProps) {
  const dark = useThemeDark();
  const theme = useMemo(() => getChartTheme(), [dark]);

  const stratKey = mode === "return_pct" ? "strategy_return_pct" : "strategy_equity";
  const benchKey = mode === "return_pct" ? "benchmark_return_pct" : "benchmark_equity";
  const baseline = mode === "return_pct" ? 0 : initialCapital;

  return (
    <div style={{ height }} className="w-full" role="img" aria-label="Strategy equity curve vs benchmark">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 10, right: 14, left: 6, bottom: 4 }}>
          <defs>
            <linearGradient id="btStrategyFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={theme.infoColor} stopOpacity={0.24} />
              <stop offset="100%" stopColor={theme.infoColor} stopOpacity={0.01} />
            </linearGradient>
          </defs>
          <CartesianGrid stroke={theme.gridColor} strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="date"
            tickFormatter={formatShortDate}
            tick={{ fill: theme.textColor, fontSize: 11, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: theme.gridColor }}
            tickLine={false}
            minTickGap={34}
          />
          <YAxis
            tickFormatter={(v: number) =>
              mode === "return_pct"
                ? `${v > 0 ? "+" : ""}${v.toFixed(0)}%`
                : Math.abs(v) >= 100000
                  ? `₹${(v / 100000).toFixed(1)}L`
                  : `₹${(v / 1000).toFixed(0)}k`
            }
            tick={{ fill: theme.textColor, fontSize: 11, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={false}
            tickLine={false}
            width={58}
            domain={["auto", "auto"]}
          />
          <ReferenceLine
            y={baseline}
            stroke={theme.axisColor}
            strokeDasharray="4 4"
            strokeOpacity={0.5}
          />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload || payload.length === 0) return null;
              const point = payload[0]?.payload as BacktestCurvePoint | undefined;
              if (!point) return null;
              const spread = point.strategy_return_pct - point.benchmark_return_pct;
              return (
                <div className="rounded-md border border-border bg-card/95 px-3 py-2 text-xs shadow-md backdrop-blur-sm">
                  <div className="mb-1.5 border-b border-border/60 pb-1 font-mono text-[11px] text-muted-foreground">
                    {String(label)}
                  </div>
                  <div className="space-y-1 font-mono tabular-nums">
                    <div className="flex items-center justify-between gap-5">
                      <span className="inline-flex items-center gap-1.5 font-sans text-foreground">
                        <span
                          className="h-2 w-2 rounded-full"
                          style={{ backgroundColor: theme.infoColor }}
                        />
                        Strategy
                      </span>
                      <span className="font-semibold text-foreground">
                        {formatCurrency(point.strategy_equity)}{" "}
                        <span className="text-muted-foreground font-normal">
                          ({formatSignedPct(point.strategy_return_pct)})
                        </span>
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-5">
                      <span className="inline-flex items-center gap-1.5 font-sans text-muted-foreground">
                        <span
                          className="h-2 w-2 rounded-full"
                          style={{ backgroundColor: theme.warningColor }}
                        />
                        Buy &amp; Hold ({symbol})
                      </span>
                      <span className="text-muted-foreground">
                        {formatCurrency(point.benchmark_equity)}{" "}
                        <span>({formatSignedPct(point.benchmark_return_pct)})</span>
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-5 border-t border-border/50 pt-1 text-[11px]">
                      <span className="font-sans text-muted-foreground">Active Alpha</span>
                      <span className={spread >= 0 ? "text-success font-medium" : "text-danger font-medium"}>
                        {formatSignedPct(spread)}
                      </span>
                    </div>
                  </div>
                </div>
              );
            }}
          />
          <Area
            type="monotone"
            dataKey={stratKey}
            name="Strategy"
            stroke={theme.infoColor}
            strokeWidth={2}
            fill="url(#btStrategyFill)"
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey={benchKey}
            name={`Buy & Hold (${symbol})`}
            stroke={theme.warningColor}
            strokeWidth={1.6}
            strokeDasharray="4 3"
            dot={false}
            isAnimationActive={false}
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

interface DrawdownRechartProps {
  data: BacktestCurvePoint[];
  symbol: string;
  height?: number;
}

export function DrawdownRechart({ data, symbol, height = 228 }: DrawdownRechartProps) {
  const dark = useThemeDark();
  const theme = useMemo(() => getChartTheme(), [dark]);

  return (
    <div style={{ height }} className="w-full" role="img" aria-label="Underwater drawdown chart">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 8, right: 12, left: 2, bottom: 4 }}>
          <defs>
            <linearGradient id="btDrawdownFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={theme.downColor} stopOpacity={0.05} />
              <stop offset="100%" stopColor={theme.downColor} stopOpacity={0.28} />
            </linearGradient>
          </defs>
          <CartesianGrid stroke={theme.gridColor} strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="date"
            tickFormatter={formatShortDate}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: theme.gridColor }}
            tickLine={false}
            minTickGap={38}
          />
          <YAxis
            tickFormatter={(v: number) => `${v.toFixed(0)}%`}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={false}
            tickLine={false}
            width={44}
            domain={["auto", 0]}
          />
          <ReferenceLine y={0} stroke={theme.axisColor} strokeOpacity={0.5} />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload || payload.length === 0) return null;
              const point = payload[0]?.payload as BacktestCurvePoint | undefined;
              if (!point) return null;
              return (
                <div className="rounded-md border border-border bg-card/95 px-2.5 py-2 text-xs shadow-md">
                  <div className="mb-1 font-mono text-[11px] text-muted-foreground">{String(label)}</div>
                  <div className="space-y-0.5 font-mono tabular-nums">
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-sans text-foreground">Strategy DD</span>
                      <span className="font-semibold text-danger">
                        {formatSignedPct(point.strategy_drawdown_pct)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-sans text-muted-foreground">{symbol} DD</span>
                      <span className="text-muted-foreground">
                        {formatSignedPct(point.benchmark_drawdown_pct)}
                      </span>
                    </div>
                  </div>
                </div>
              );
            }}
          />
          <Area
            type="monotone"
            dataKey="strategy_drawdown_pct"
            name="Strategy Drawdown"
            stroke={theme.downColor}
            strokeWidth={1.8}
            fill="url(#btDrawdownFill)"
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="benchmark_drawdown_pct"
            name={`${symbol} Drawdown`}
            stroke={theme.textColor}
            strokeWidth={1.3}
            strokeDasharray="3 3"
            dot={false}
            isAnimationActive={false}
          />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}

interface MonthlyReturnsRechartProps {
  data: BacktestMonthlyReturn[];
  symbol: string;
  height?: number;
}

export function MonthlyReturnsRechart({ data, symbol, height = 228 }: MonthlyReturnsRechartProps) {
  const dark = useThemeDark();
  const theme = useMemo(() => getChartTheme(), [dark]);

  return (
    <div style={{ height }} className="w-full" role="img" aria-label="Monthly strategy returns bar chart">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 12, left: 2, bottom: 4 }} barGap={2}>
          <CartesianGrid stroke={theme.gridColor} strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="month"
            tickFormatter={formatMonthLabel}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: theme.gridColor }}
            tickLine={false}
          />
          <YAxis
            tickFormatter={(v: number) => `${v > 0 ? "+" : ""}${v.toFixed(0)}%`}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={false}
            tickLine={false}
            width={44}
          />
          <ReferenceLine y={0} stroke={theme.axisColor} strokeOpacity={0.5} />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload || payload.length === 0) return null;
              const row = payload[0]?.payload as BacktestMonthlyReturn | undefined;
              if (!row) return null;
              return (
                <div className="rounded-md border border-border bg-card/95 px-2.5 py-2 text-xs shadow-md">
                  <div className="mb-1 font-mono text-[11px] text-muted-foreground">{String(label)}</div>
                  <div className="space-y-0.5 font-mono tabular-nums">
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-sans text-foreground">Strategy</span>
                      <span
                        className={
                          row.strategy_return_pct >= 0
                            ? "font-semibold text-success"
                            : "font-semibold text-danger"
                        }
                      >
                        {formatSignedPct(row.strategy_return_pct)}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-sans text-muted-foreground">{symbol}</span>
                      <span className="text-muted-foreground">
                        {formatSignedPct(row.benchmark_return_pct)}
                      </span>
                    </div>
                  </div>
                </div>
              );
            }}
          />
          <Bar dataKey="strategy_return_pct" name="Strategy" radius={[2, 2, 0, 0]} maxBarSize={18} isAnimationActive={false}>
            {data.map((entry) => (
              <Cell
                key={entry.month}
                fill={entry.strategy_return_pct >= 0 ? theme.upColor : theme.downColor}
                fillOpacity={0.85}
              />
            ))}
          </Bar>
          <Bar
            dataKey="benchmark_return_pct"
            name={symbol}
            fill={theme.textColor}
            fillOpacity={0.32}
            radius={[2, 2, 0, 0]}
            maxBarSize={12}
            isAnimationActive={false}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

interface RollingSharpeRechartProps {
  data: BacktestCurvePoint[];
  height?: number;
}

export function RollingSharpeRechart({ data, height = 228 }: RollingSharpeRechartProps) {
  const dark = useThemeDark();
  const theme = useMemo(() => getChartTheme(), [dark]);
  const valid = useMemo(() => data.filter((d) => d.rolling_sharpe !== null), [data]);

  return (
    <div style={{ height }} className="w-full" role="img" aria-label="20-day rolling Sharpe ratio chart">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={valid} margin={{ top: 8, right: 12, left: 2, bottom: 4 }}>
          <CartesianGrid stroke={theme.gridColor} strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="date"
            tickFormatter={formatShortDate}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={{ stroke: theme.gridColor }}
            tickLine={false}
            minTickGap={38}
          />
          <YAxis
            tickFormatter={(v: number) => v.toFixed(1)}
            tick={{ fill: theme.textColor, fontSize: 10, fontFamily: "JetBrains Mono, monospace" }}
            axisLine={false}
            tickLine={false}
            width={40}
            domain={["auto", "auto"]}
          />
          <ReferenceLine y={0} stroke={theme.axisColor} strokeOpacity={0.6} />
          <ReferenceLine y={1} stroke={theme.upColor} strokeDasharray="3 3" strokeOpacity={0.5} />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload || payload.length === 0) return null;
              const val = payload[0]?.value;
              const num = typeof val === "number" ? val : 0;
              return (
                <div className="rounded-md border border-border bg-card/95 px-2.5 py-2 text-xs shadow-md">
                  <div className="mb-1 font-mono text-[11px] text-muted-foreground">{String(label)}</div>
                  <div className="flex items-center justify-between gap-4 font-mono tabular-nums">
                    <span className="font-sans text-foreground">20D Rolling Sharpe</span>
                    <span className={num >= 0 ? "font-semibold text-success" : "font-semibold text-danger"}>
                      {num.toFixed(2)}
                    </span>
                  </div>
                </div>
              );
            }}
          />
          <Line
            type="monotone"
            dataKey="rolling_sharpe"
            name="20D Sharpe"
            stroke={theme.infoColor}
            strokeWidth={1.8}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
