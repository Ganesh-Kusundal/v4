import { useRef } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { SectorPerformanceItem } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";
import { isSyntheticMarketRow } from "../../../shared/format.ts";

export type SectorMetricMode = "period" | "5d";

interface SectorPerformanceChartProps {
  sectors: SectorPerformanceItem[];
  metric: SectorMetricMode;
  height?: number;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function SectorPerformanceChart({
  sectors,
  metric,
  height = 256,
}: SectorPerformanceChartProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const liveSectors = sectors.filter((s) => !isSyntheticMarketRow(s));

  useChartLifecycle(
    containerRef,
    (): EChartsCoreOption => {
      const theme = getChartTheme();
      const sorted = [...liveSectors].sort((a, b) => {
        const av = metric === "period" ? a.return_period_pct : a.return_5d_pct;
        const bv = metric === "period" ? b.return_period_pct : b.return_5d_pct;
        return av - bv; // Bottom-to-top in ECharts horizontal bar puts top performer at top
      });

      const values = sorted.map((s) => (metric === "period" ? s.return_period_pct : s.return_5d_pct));
      const maxAbs = Math.max(2, ...values.map((v) => Math.abs(v)));
      const bound = Math.ceil((maxAbs * 1.24) / 2) * 2;

      return {
        animationDuration: 280,
        grid: {
          left: 112,
          right: 60,
          top: 10,
          bottom: 26,
        },
        tooltip: {
          trigger: "axis",
          axisPointer: { type: "shadow" },
          backgroundColor: theme.tooltipBg,
          borderColor: theme.tooltipBorder,
          borderWidth: 1,
          padding: [8, 10],
          textStyle: {
            color: theme.tooltipText,
            fontSize: 12,
          },
          formatter: (params: unknown) => {
            const list = Array.isArray(params) ? params : [];
            const idx = Number((list[0] as { dataIndex?: number })?.dataIndex ?? -1);
            const item = sorted[idx];
            if (!item) return "";
            const pSign = item.return_period_pct >= 0 ? "+" : "";
            const d5Sign = item.return_5d_pct >= 0 ? "+" : "";
            return `<div style="min-width:176px;font-variant-numeric:tabular-nums;">
              <div style="font-weight:600;margin-bottom:4px;">${escapeHtml(item.name)} <span style="opacity:0.65;font-family:'JetBrains Mono',monospace;">${escapeHtml(item.symbol)}</span></div>
              <div style="display:flex;justify-content:space-between;gap:12px;font-size:11px;">
                <span style="opacity:0.75;">Period return</span>
                <span style="font-family:'JetBrains Mono',monospace;font-weight:600;">${pSign}${item.return_period_pct.toFixed(2)}%</span>
              </div>
              <div style="display:flex;justify-content:space-between;gap:12px;font-size:11px;margin-top:2px;">
                <span style="opacity:0.75;">5D return</span>
                <span style="font-family:'JetBrains Mono',monospace;">${d5Sign}${item.return_5d_pct.toFixed(2)}%</span>
              </div>
              <div style="display:flex;justify-content:space-between;gap:12px;font-size:11px;margin-top:2px;">
                <span style="opacity:0.75;">20D Ann. Vol</span>
                <span style="font-family:'JetBrains Mono',monospace;">${item.ann_vol_pct.toFixed(1)}%</span>
              </div>
            </div>`;
          },
        },
        xAxis: {
          type: "value",
          min: -bound,
          max: bound,
          splitLine: {
            lineStyle: { color: theme.gridColor, type: "dashed", opacity: 0.7 },
          },
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            color: theme.textColor,
            fontSize: 10,
            fontFamily: "JetBrains Mono, monospace",
            formatter: (v: number) => `${v > 0 ? "+" : ""}${v}%`,
          },
        },
        yAxis: {
          type: "category",
          data: sorted.map((s) => `${s.name} (${s.symbol})`),
          axisLine: { lineStyle: { color: theme.gridColor } },
          axisTick: { show: false },
          axisLabel: {
            color: theme.textColor,
            fontSize: 11,
            width: 104,
            overflow: "truncate",
          },
        },
        series: [
          {
            type: "bar",
            barMaxWidth: 16,
            data: sorted.map((s) => {
              const val = metric === "period" ? s.return_period_pct : s.return_5d_pct;
              const isPos = val >= 0;
              return {
                value: val,
                itemStyle: {
                  color: isPos ? `${theme.upColor}cc` : `${theme.downColor}cc`,
                  borderRadius: isPos ? [0, 3, 3, 0] : [3, 0, 0, 3],
                },
                label: {
                  show: true,
                  position: isPos ? "right" : "left",
                  distance: 6,
                  formatter: `${isPos ? "+" : ""}${val.toFixed(1)}%`,
                  color: theme.textColor,
                  fontFamily: "JetBrains Mono, monospace",
                  fontSize: 11,
                },
              };
            }),
          },
        ],
      };
    },
    [sectors, metric],
  );

  return (
    <div className="relative w-full" style={{ height }}>
      <div
        ref={containerRef}
        style={{ height }}
        className="w-full"
        role="img"
        aria-label="Indian NSE equity sector performance horizontal bar chart"
      />
      {liveSectors.length === 0 && (
        <div className="absolute inset-0 flex items-center justify-center rounded border border-border/50 bg-card/90 text-xs text-muted-foreground">
          Sector performance data unavailable — gateway did not answer.
        </div>
      )}
    </div>
  );
}
