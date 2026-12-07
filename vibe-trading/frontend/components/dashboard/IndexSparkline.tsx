import { useEffect, useRef } from "react";
import { echarts } from "@/lib/echarts";
import { getChartTheme } from "@/lib/chart-theme";
import { useThemeDark } from "@/lib/theme-store";

interface IndexSparklineProps {
  points: Array<{ time: string; close: number }>;
  positive: boolean;
  height?: number;
}

export function IndexSparkline({ points, positive, height = 44 }: IndexSparklineProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const dark = useThemeDark();

  useEffect(() => {
    const el = containerRef.current;
    if (!el || points.length < 2) return;

    const chart = echarts.init(el);
    const theme = getChartTheme();
    const strokeColor = positive ? theme.upColor : theme.downColor;
    const values = points.map((p) => p.close);

    chart.setOption({
      animation: false,
      grid: { left: 2, right: 2, top: 4, bottom: 4 },
      xAxis: {
        type: "category",
        show: false,
        boundaryGap: false,
        data: points.map((p) => p.time),
      },
      yAxis: {
        type: "value",
        show: false,
        scale: true,
      },
      tooltip: { show: false },
      series: [
        {
          type: "line",
          data: values,
          showSymbol: false,
          smooth: 0.25,
          silent: true,
          lineStyle: {
            width: 1.75,
            color: strokeColor,
          },
          areaStyle: {
            color: {
              type: "linear",
              x: 0,
              y: 0,
              x2: 0,
              y2: 1,
              colorStops: [
                { offset: 0, color: `${strokeColor}2e` },
                { offset: 1, color: `${strokeColor}00` },
              ],
            },
          },
        },
      ],
    });

    let frame: number | null = null;
    const observer = new ResizeObserver(() => {
      if (frame !== null) cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        frame = null;
        chart.resize();
      });
    });
    observer.observe(el);

    return () => {
      observer.disconnect();
      if (frame !== null) cancelAnimationFrame(frame);
      chart.dispose();
    };
  }, [points, positive, dark]);

  return <div ref={containerRef} style={{ height }} className="w-full" aria-hidden="true" />;
}
