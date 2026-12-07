import { useRef } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { getChartTheme } from "@/lib/chart-theme";
import { useChartLifecycle } from "@/hooks/useChartLifecycle";

interface VolatilityRegimeChartProps {
  dates: string[];
  niftyVol: Array<number | null>;
  bankNiftyVol: Array<number | null>;
  medianVol: number;
  primaryLabel?: string;
  secondaryLabel?: string;
  height?: number;
}

function formatAxisDate(dateStr: string): string {
  const parts = dateStr.split("-");
  if (parts.length !== 3) return dateStr;
  return `${parts[1]}/${parts[2]}`;
}

export function VolatilityRegimeChart({
  dates,
  niftyVol,
  bankNiftyVol,
  medianVol,
  primaryLabel = "Nifty 50 20D Vol",
  secondaryLabel = "Bank Nifty 20D Vol",
  height = 256,
}: VolatilityRegimeChartProps) {
  const containerRef = useRef<HTMLDivElement>(null);

  useChartLifecycle(
    containerRef,
    (): EChartsCoreOption => {
      const theme = getChartTheme();
      const niftyColor = theme.infoColor;
      const bankNiftyColor = theme.warningColor;

      return {
        animationDuration: 280,
        grid: {
          left: 46,
          right: 16,
          top: 28,
          bottom: 26,
        },
        legend: {
          top: 0,
          right: 8,
          itemWidth: 10,
          itemHeight: 3,
          icon: "rect",
          textStyle: {
            color: theme.textColor,
            fontSize: 11,
          },
        },
        tooltip: {
          trigger: "axis",
          backgroundColor: theme.tooltipBg,
          borderColor: theme.tooltipBorder,
          borderWidth: 1,
          padding: [8, 10],
          textStyle: {
            color: theme.tooltipText,
            fontSize: 12,
          },
          valueFormatter: (val: unknown) => (typeof val === "number" ? `${val.toFixed(1)}%` : "—"),
        },
        xAxis: {
          type: "category",
          data: dates,
          boundaryGap: false,
          axisLine: { lineStyle: { color: theme.gridColor } },
          axisTick: { show: false },
          axisLabel: {
            color: theme.textColor,
            fontSize: 10,
            fontFamily: "JetBrains Mono, monospace",
            formatter: formatAxisDate,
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
            fontSize: 10,
            fontFamily: "JetBrains Mono, monospace",
            formatter: (v: number) => `${v.toFixed(0)}%`,
          },
        },
        series: [
          {
            name: primaryLabel,
            type: "line",
            data: niftyVol,
            showSymbol: false,
            smooth: 0.2,
            connectNulls: true,
            lineStyle: { width: 1.9, color: niftyColor },
            itemStyle: { color: niftyColor },
            areaStyle: {
              color: {
                type: "linear",
                x: 0,
                y: 0,
                x2: 0,
                y2: 1,
                colorStops: [
                  { offset: 0, color: `${niftyColor}28` },
                  { offset: 1, color: `${niftyColor}00` },
                ],
              },
            },
            markLine: {
              silent: true,
              symbol: "none",
              lineStyle: {
                type: "dashed",
                color: theme.axisColor,
                opacity: 0.55,
                width: 1,
              },
              label: {
                show: true,
                position: "insideEndTop",
                formatter: `Median ${medianVol.toFixed(1)}%`,
                color: theme.textColor,
                fontFamily: "JetBrains Mono, monospace",
                fontSize: 10,
              },
              data: [{ yAxis: medianVol }],
            },
          },
          {
            name: secondaryLabel,
            type: "line",
            data: bankNiftyVol,
            showSymbol: false,
            smooth: 0.2,
            connectNulls: true,
            lineStyle: { width: 1.6, color: bankNiftyColor },
            itemStyle: { color: bankNiftyColor },
          },
        ],
      };
    },
    [dates, niftyVol, bankNiftyVol, medianVol, primaryLabel, secondaryLabel],
  );

  return (
    <div
      ref={containerRef}
      style={{ height }}
      className="w-full"
      role="img"
      aria-label={`20-day rolling annualized realized volatility chart for ${primaryLabel} and ${secondaryLabel}`}
    />
  );
}
