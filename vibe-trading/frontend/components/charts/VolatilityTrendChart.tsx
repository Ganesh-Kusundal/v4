import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, RefreshCw } from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { getChartTheme } from "@/lib/chart-theme";
import {
  fetchMacroVolatility,
  type MacroVolatilityPoint,
  type MacroVolatilityResponse,
} from "@/lib/intradayEdge";
import { useThemeDark } from "@/lib/theme-store";
import { cn } from "@/lib/utils";
import { provenanceLabel } from "../../../shared/format.ts";

export interface VolatilityTrendChartProps {
  days?: number;
  embedded?: boolean;
  className?: string;
  onDataLoaded?: (data: MacroVolatilityResponse) => void;
}

function formatShortDate(dateStr: string): string {
  const parts = dateStr.split("-");
  if (parts.length !== 3) return dateStr;
  return `${parts[1]}/${parts[2]}`;
}

function stabilityToneClass(tone: "success" | "warning" | "danger"): string {
  if (tone === "danger") return "text-danger";
  if (tone === "success") return "text-success";
  return "text-warning";
}

export function VolatilityTrendChart({
  days = 30,
  embedded = false,
  className,
  onDataLoaded,
}: VolatilityTrendChartProps) {
  const dark = useThemeDark();
  const theme = useMemo(() => getChartTheme(), [dark]);

  const [data, setData] = useState<MacroVolatilityResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showCrude, setShowCrude] = useState(true);
  const [showDxy, setShowDxy] = useState(true);
  const [showMeanLine, setShowMeanLine] = useState(true);

  const loadSeries = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await fetchMacroVolatility(days);
      setData(response);
      onDataLoaded?.(response);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load volatility trend data");
    } finally {
      setLoading(false);
    }
  }, [days, onDataLoaded]);

  useEffect(() => {
    void loadSeries();
  }, [loadSeries]);

  const stability = data?.stability ?? null;

  const toggleSeries = (which: "crude" | "dxy") => {
    if (which === "crude") {
      if (showCrude && !showDxy) return;
      setShowCrude((v) => !v);
    } else {
      if (showDxy && !showCrude) return;
      setShowDxy((v) => !v);
    }
  };

  return (
    <div
      className={cn(
        embedded
          ? "border-t border-border/60 pt-3.5 space-y-3"
          : "space-y-3",
        className,
      )}
      aria-label="Volatility History"
    >
      {/* Header & Interactive Controls */}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 font-semibold text-foreground">
              <Activity className="h-3.5 w-3.5 text-primary shrink-0" aria-hidden="true" />
              <span>Volatility History</span>
            </span>
            {stability && (
              <>
                <span className="text-border" aria-hidden="true">
                  ·
                </span>
                <span className="text-[11px] text-muted-foreground">
                  Stability:{" "}
                  <strong className={cn("font-semibold", stabilityToneClass(stability.tone))}>
                    {stability.regime}
                  </strong>
                </span>
              </>
            )}
          </div>
          <p className="mt-0.5 text-[11px] text-muted-foreground">
            {data
              ? `${data.window_days}-day ${data.vol_window}D annualized volatility · Crude Oil & US Dollar Index · ${provenanceLabel(data.crude.source)}`
              : `${days}-day historical volatility trend for Crude Oil and US Dollar Index`}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => toggleSeries("crude")}
            aria-pressed={showCrude}
            className={cn(
              "inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[10px] transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              showCrude
                ? "border-warning/45 bg-warning/10 text-foreground"
                : "border-border/60 bg-card text-muted-foreground opacity-60",
            )}
          >
            <span
              className="h-2 w-2 rounded-full shrink-0"
              style={{ backgroundColor: theme.warningColor }}
              aria-hidden="true"
            />
            <span>Crude Oil</span>
            {data && (
              <strong className="tabular-nums">{data.crude.current_vol_pct.toFixed(1)}%</strong>
            )}
          </button>

          <button
            type="button"
            onClick={() => toggleSeries("dxy")}
            aria-pressed={showDxy}
            className={cn(
              "inline-flex items-center gap-1.5 rounded border px-2 py-0.5 font-mono text-[10px] transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              showDxy
                ? "border-info/45 bg-info/10 text-foreground"
                : "border-border/60 bg-card text-muted-foreground opacity-60",
            )}
          >
            <span
              className="h-2 w-2 rounded-full shrink-0"
              style={{ backgroundColor: theme.infoColor }}
              aria-hidden="true"
            />
            <span>US Dollar Index</span>
            {data && (
              <strong className="tabular-nums">{data.dxy.current_vol_pct.toFixed(1)}%</strong>
            )}
          </button>

          <button
            type="button"
            onClick={() => setShowMeanLine((v) => !v)}
            aria-pressed={showMeanLine}
            title="Toggle 30-day average volatility baseline"
            className={cn(
              "rounded border px-2 py-0.5 font-mono text-[10px] transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              showMeanLine
                ? "border-primary/40 bg-primary/10 text-foreground"
                : "border-border/60 bg-card text-muted-foreground opacity-70",
            )}
          >
            30D Avg
          </button>

          <button
            type="button"
            onClick={() => void loadSeries()}
            disabled={loading}
            aria-label="Refresh volatility history"
            className="rounded border border-border/60 bg-card p-1 text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
            title="Refresh 30-day volatility history"
          >
            <RefreshCw className={cn("h-3 w-3", loading && "animate-spin")} aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Recharts 30-Day Trend Line Chart */}
      {error ? (
        <div className="flex h-[184px] flex-col items-center justify-center gap-2 text-xs text-muted-foreground">
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void loadSeries()}
            className="rounded border border-border bg-card px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            Retry
          </button>
        </div>
      ) : loading && !data ? (
        <div className="h-[184px] animate-pulse rounded bg-muted/40" />
      ) : data && data.points.length > 0 ? (
        <>
          <div
            className="h-[184px] w-full"
            role="img"
            aria-label="30-day historical volatility trend line chart for Crude Oil and US Dollar Index"
          >
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data.points} margin={{ top: 8, right: 12, left: -10, bottom: 0 }}>
                <CartesianGrid stroke={theme.gridColor} strokeDasharray="3 3" vertical={false} />
                <XAxis
                  dataKey="date"
                  tickFormatter={formatShortDate}
                  tick={{
                    fill: theme.textColor,
                    fontSize: 10,
                    fontFamily: "JetBrains Mono, monospace",
                  }}
                  axisLine={{ stroke: theme.gridColor }}
                  tickLine={false}
                  minTickGap={22}
                />
                <YAxis
                  tickFormatter={(v: number) => `${v.toFixed(0)}%`}
                  tick={{
                    fill: theme.textColor,
                    fontSize: 10,
                    fontFamily: "JetBrains Mono, monospace",
                  }}
                  axisLine={false}
                  tickLine={false}
                  width={42}
                  domain={["auto", "auto"]}
                />
                <Tooltip
                  content={({ active, payload, label }) => {
                    if (!active || !payload || payload.length === 0) return null;
                    const point = payload[0]?.payload as MacroVolatilityPoint | undefined;
                    if (!point) return null;
                    const crudeSpread = point.crudeVolPct - data.crude.avg_vol_pct;
                    const dxySpread = point.dxyVolPct - data.dxy.avg_vol_pct;
                    return (
                      <div className="rounded-md border border-border bg-card/95 px-2.5 py-2 text-[11px] shadow-md backdrop-blur-sm">
                        <div className="mb-1 border-b border-border/60 pb-1 font-mono text-[10px] text-muted-foreground">
                          {String(label)}
                        </div>
                        <div className="space-y-1 font-mono tabular-nums">
                          {showCrude && (
                            <div className="flex items-center justify-between gap-4">
                              <span className="flex items-center gap-1.5 text-muted-foreground">
                                <span
                                  className="h-2 w-2 rounded-full"
                                  style={{ backgroundColor: theme.warningColor }}
                                />
                                Crude Oil
                              </span>
                              <span className="font-semibold text-foreground">
                                {point.crudeVolPct.toFixed(2)}%{" "}
                                <span className="font-normal text-muted-foreground">
                                  ({crudeSpread >= 0 ? "+" : ""}
                                  {crudeSpread.toFixed(1)}% vs avg · ${point.crudePrice.toFixed(2)})
                                </span>
                              </span>
                            </div>
                          )}
                          {showDxy && (
                            <div className="flex items-center justify-between gap-4">
                              <span className="flex items-center gap-1.5 text-muted-foreground">
                                <span
                                  className="h-2 w-2 rounded-full"
                                  style={{ backgroundColor: theme.infoColor }}
                                />
                                US Dollar Index
                              </span>
                              <span className="font-semibold text-foreground">
                                {point.dxyVolPct.toFixed(2)}%{" "}
                                <span className="font-normal text-muted-foreground">
                                  ({dxySpread >= 0 ? "+" : ""}
                                  {dxySpread.toFixed(1)}% vs avg · {point.dxyPrice.toFixed(2)})
                                </span>
                              </span>
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  }}
                />
                {showMeanLine && showCrude && (
                  <ReferenceLine
                    y={data.crude.avg_vol_pct}
                    stroke={theme.warningColor}
                    strokeOpacity={0.45}
                    strokeDasharray="4 4"
                  />
                )}
                {showMeanLine && showDxy && (
                  <ReferenceLine
                    y={data.dxy.avg_vol_pct}
                    stroke={theme.infoColor}
                    strokeOpacity={0.45}
                    strokeDasharray="4 4"
                  />
                )}
                {showCrude && (
                  <Line
                    type="monotone"
                    dataKey="crudeVolPct"
                    name="Crude Oil (WTI)"
                    stroke={theme.warningColor}
                    strokeWidth={2}
                    dot={false}
                    activeDot={{ r: 3.5, strokeWidth: 0 }}
                  />
                )}
                {showDxy && (
                  <Line
                    type="monotone"
                    dataKey="dxyVolPct"
                    name="US Dollar Index (DXY)"
                    stroke={theme.infoColor}
                    strokeWidth={2}
                    dot={false}
                    activeDot={{ r: 3.5, strokeWidth: 0 }}
                  />
                )}
              </LineChart>
            </ResponsiveContainer>
          </div>

          {/* Stability Context + Compact 30-Day Summary Strip */}
          <div className="space-y-1.5 border-t border-border/50 pt-2">
            {stability && <p className="text-[11px] text-muted-foreground">{stability.summary}</p>}
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 font-mono text-[10px] tabular-nums text-muted-foreground">
              <span>
                Crude <strong className="text-foreground">${data.crude.last_price.toFixed(2)}</strong>{" "}
                <span className={data.crude.change_30d_pct >= 0 ? "text-danger" : "text-success"}>
                  ({data.crude.change_30d_pct >= 0 ? "+" : ""}
                  {data.crude.change_30d_pct.toFixed(1)}%)
                </span>{" "}
                · Avg {data.crude.avg_vol_pct.toFixed(1)}% · Range {data.crude.min_vol_pct.toFixed(0)}–
                {data.crude.max_vol_pct.toFixed(0)}%
              </span>
              <span>
                DXY <strong className="text-foreground">{data.dxy.last_price.toFixed(2)}</strong>{" "}
                <span className={data.dxy.change_30d_pct >= 0 ? "text-danger" : "text-success"}>
                  ({data.dxy.change_30d_pct >= 0 ? "+" : ""}
                  {data.dxy.change_30d_pct.toFixed(1)}%)
                </span>{" "}
                · Avg {data.dxy.avg_vol_pct.toFixed(1)}% · Range {data.dxy.min_vol_pct.toFixed(1)}–
                {data.dxy.max_vol_pct.toFixed(1)}%
              </span>
            </div>
          </div>
        </>
      ) : data ? (
        <div className="flex h-[184px] flex-col items-center justify-center gap-2 rounded border border-border/50 bg-muted/20 text-xs text-muted-foreground">
          <span>Macro volatility series unavailable ({provenanceLabel(data.crude.source)}).</span>
          <button
            type="button"
            onClick={() => void loadSeries()}
            className="rounded border border-border bg-card px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            Retry
          </button>
        </div>
      ) : null}
    </div>
  );
}
