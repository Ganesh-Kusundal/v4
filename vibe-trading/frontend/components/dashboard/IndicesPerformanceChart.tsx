import { useRef } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { MarketIndexSummary } from "@/lib/api";
import { getChartTheme } from "@/lib/chart-theme";
import { isSyntheticMarketRow } from "../../../shared/format.ts";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";

export type PerformanceScaleMode = "return_pct" | "rebased_100";

interface IndicesPerformanceChartProps {
  dates: string[];
  series: Record<string, { return_pct: number[]; rebased_100: number[]; close: number[] }>;
  indices: MarketIndexSummary[];
  activeSymbols: string[];
  scaleMode: PerformanceScaleMode;
  focusedSymbol: string | null;
  height?: number;
}

function formatAxisDate(dateStr: string): string {
  const parts = dateStr.split("-");
  if (parts.length !== 3) return dateStr;
  return `${parts[1]}/${parts[2]}`;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function IndicesPerformanceChart({
  dates,
  series,
  indices,
  activeSymbols,
  scaleMode,
  focusedSymbol,
  height = 356,
}: IndicesPerformanceChartProps) {
  const containerRef = useRef<HTMLDivElement>(null);

  useChartLifecycle(
    containerRef,
    (): EChartsCoreOption => {
      const theme = getChartTheme();
      const indexMap = new Map(indices.map((item) => [item.symbol, item]));
      // A synthetic series is the app's own filler and is not drawn: a plausible
      // line is the most convincing way to dress a made-up number as live. The
      // benchmark table lists the same symbol as "unavailable", which is the
      // reader's explanation for the missing line.
      const visibleSymbols = activeSymbols.filter(
        (sym) => Boolean(series[sym]) && !isSyntheticMarketRow(indexMap.get(sym)),
      );
      const baseline = scaleMode === "return_pct" ? 0 : 100;

      const chartSeries = visibleSymbols.map((sym, idx) => {
        const meta = indexMap.get(sym);
        const color = meta?.color || theme.infoColor;
        const entry = series[sym];
        const values = scaleMode === "return_pct" ? entry.return_pct : entry.rebased_100;
        const isFocused = focusedSymbol === sym;
        const isDimmed = focusedSymbol !== null && focusedSymbol !== sym;

        return {
          name: sym,
          type: "line",
          data: values,
          showSymbol: false,
          symbol: "circle",
          symbolSize: 5,
          smooth: 0.15,
          z: isFocused ? 10 : 3,
          lineStyle: {
            width: isFocused ? 2.6 : isDimmed ? 1.2 : 1.9,
            color,
            opacity: isDimmed ? 0.28 : 1,
          },
          itemStyle: {
            color,
            opacity: isDimmed ? 0.35 : 1,
          },
          emphasis: {
            focus: "series",
            lineStyle: { width: 2.6 },
          },
          markLine:
            idx === 0
              ? {
                  silent: true,
                  symbol: "none",
                  lineStyle: {
                    type: "dashed",
                    color: theme.axisColor,
                    opacity: 0.45,
                    width: 1,
                  },
                  label: {
                    show: true,
                    position: "insideEndTop",
                    formatter: scaleMode === "return_pct" ? "0.0%" : "100",
                    color: theme.textColor,
                    fontFamily: "JetBrains Mono, monospace",
                    fontSize: 10,
                  },
                  data: [{ yAxis: baseline }],
                }
              : undefined,
        };
      });

      return {
        animationDuration: 320,
        grid: {
          left: 56,
          right: 18,
          top: 16,
          bottom: 54,
        },
        tooltip: {
          trigger: "axis",
          backgroundColor: theme.tooltipBg,
          borderColor: theme.tooltipBorder,
          borderWidth: 1,
          padding: [10, 12],
          textStyle: {
            color: theme.tooltipText,
            fontSize: 12,
            fontFamily: "Inter, system-ui, sans-serif",
          },
          axisPointer: {
            type: "cross",
            lineStyle: { color: theme.axisColor, width: 1, type: "dashed" },
            crossStyle: { color: theme.axisColor, width: 1 },
            label: {
              backgroundColor: theme.tooltipBorder,
              color: theme.tooltipText,
              fontFamily: "JetBrains Mono, monospace",
              fontSize: 10,
            },
          },
          formatter: (params: unknown) => {
            const list = Array.isArray(params) ? params : [];
            if (!list.length) return "";
            const dateLabel = String((list[0] as { axisValueLabel?: string }).axisValueLabel ?? "");
            const dataIndex = Number((list[0] as { dataIndex?: number }).dataIndex ?? 0);

            const sorted = [...list].sort((a, b) => {
              const av = typeof a.value === "number" ? a.value : -Infinity;
              const bv = typeof b.value === "number" ? b.value : -Infinity;
              return bv - av;
            });

            const rows = sorted
              .map((item) => {
                const sym = String(item.seriesName ?? "");
                const meta = indexMap.get(sym);
                const val = typeof item.value === "number" ? item.value : 0;
                const closeVal = series[sym]?.close?.[dataIndex];
                const formattedVal =
                  scaleMode === "return_pct"
                    ? `${val >= 0 ? "+" : ""}${val.toFixed(2)}%`
                    : val.toFixed(2);
                const closeText =
                  typeof closeVal === "number"
                    ? `${meta?.unit === "INR" ? "₹" : ""}${closeVal.toLocaleString("en-IN", {
                        minimumFractionDigits: closeVal >= 1000 ? 0 : 2,
                        maximumFractionDigits: closeVal >= 1000 ? 0 : 2,
                      })}`
                    : "";
                const color = String(item.color ?? theme.infoColor);
                const nameText = meta ? `${sym} · ${meta.name}` : sym;

                return `<div style="display:flex;align-items:center;justify-content:space-between;gap:16px;margin-top:4px;font-variant-numeric:tabular-nums;">
                  <span style="display:inline-flex;align-items:center;gap:6px;min-width:0;">
                    <span style="width:8px;height:8px;border-radius:9999px;background:${escapeHtml(color)};flex-shrink:0;"></span>
                    <span style="font-weight:600;">${escapeHtml(nameText)}</span>
                  </span>
                  <span style="font-family:'JetBrains Mono',monospace;text-align:right;white-space:nowrap;">
                    <span style="font-weight:600;">${escapeHtml(formattedVal)}</span>
                    ${closeText ? `<span style="opacity:0.65;margin-left:8px;font-size:11px;">${escapeHtml(closeText)}</span>` : ""}
                  </span>
                </div>`;
              })
              .join("");

            return `<div style="min-width:220px;">
              <div style="font-family:'JetBrains Mono',monospace;font-size:11px;opacity:0.75;margin-bottom:6px;border-bottom:1px solid ${escapeHtml(theme.tooltipBorder)};padding-bottom:4px;">${escapeHtml(dateLabel)}</div>
              ${rows}
            </div>`;
          },
        },
        xAxis: {
          type: "category",
          data: dates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: theme.gridColor } },
          axisTick: { show: false },
          axisLabel: {
            color: theme.textColor,
            fontSize: 11,
            fontFamily: "JetBrains Mono, monospace",
            formatter: formatAxisDate,
            margin: 10,
          },
        },
        yAxis: {
          type: "value",
          scale: true,
          splitLine: {
            lineStyle: { color: theme.gridColor, type: "dashed", opacity: 0.7 },
          },
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            color: theme.textColor,
            fontSize: 11,
            fontFamily: "JetBrains Mono, monospace",
            formatter: (v: number) =>
              scaleMode === "return_pct" ? `${v > 0 ? "+" : ""}${v.toFixed(0)}%` : `${v.toFixed(0)}`,
          },
        },
        dataZoom: [
          {
            type: "inside",
            xAxisIndex: 0,
            filterMode: "none",
          },
          {
            type: "slider",
            xAxisIndex: 0,
            height: 18,
            bottom: 8,
            borderColor: theme.gridColor,
            backgroundColor: "transparent",
            fillerColor: `${theme.infoColor}22`,
            handleSize: "90%",
            handleStyle: {
              color: theme.infoColor,
              borderColor: theme.infoColor,
            },
            dataBackground: {
              lineStyle: { color: theme.axisColor, opacity: 0.35 },
              areaStyle: { color: theme.gridColor, opacity: 0.35 },
            },
            textStyle: {
              color: theme.textColor,
              fontFamily: "JetBrains Mono, monospace",
              fontSize: 10,
            },
          },
        ],
        series: chartSeries,
      };
    },
    [dates, series, indices, activeSymbols, scaleMode, focusedSymbol],
  );

  return (
    <div
      ref={containerRef}
      style={{ height }}
      className="w-full"
      role="img"
      aria-label="Major market indices performance comparison chart"
    />
  );
}
